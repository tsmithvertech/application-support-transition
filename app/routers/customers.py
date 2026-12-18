import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import (TRACKED_FIELDS, Activity, Agreement, Conflict, Contact, Customer, FreshdeskStatus,
                        Project, User, now)
from app.services import access, app_settings, records, triage
from app.services.gates import (CLOSEOUT_ITEMS, OUTCOMES, STAGE_KEYS, check_outcome, check_stage)
from app.services.importers import normalize_name
from app.services.queries import (build_snapshot, is_open_project, stage_history, unverified_fields, vset_for)
from app.web import current_user, flash, redirect, render, require_editor

router = APIRouter(prefix="/customers")
TABS = ["overview", "projects", "contacts", "agreements", "plan", "communications", "activity", "closeout"]
AGREEMENT_PLAIN = ["po_number", "doc_ref", "value", "balance_as_of", "rate_year", "terms_notes"]
CONTACT_PLAIN = ["title", "email", "phone", "role", "primary"]


def _load(db: Session, user: User, cid: int) -> Customer:
    c = db.get(Customer, cid)
    if c is None or not access.can_view_customer(user, c):
        raise HTTPException(404, "Customer not found")  # same answer for hidden and missing
    return c


def _src(user: User) -> str:
    return f"manual: {user.display_name} {dt.date.today().isoformat()}"


@router.get("/{cid}")
def workspace(cid: int, request: Request, tab: str = "overview", db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    c = _load(db, user, cid)
    tab = tab if tab in TABS else "overview"
    vs = vset_for(db, c)
    snap = build_snapshot(db, c)
    idx = STAGE_KEYS.index(c.stage)
    next_stage = STAGE_KEYS[idx + 1] if idx + 1 < len(STAGE_KEYS) else None
    today = dt.date.today()

    # Triage suggestion from the (unapproved, editable) rules in settings.
    named = {normalize_name(n) for n in app_settings.named_accounts(db)}
    try:
        mm = Decimal(app_settings.get(db, "meeting_min_value") or "x")
    except Exception:
        mm = None
    total = sum((p.contract_value for p in c.projects if p.contract_value is not None), Decimal(0))
    s_tier = triage.suggest_tier(c.name_key, named, total if c.projects else None, mm)
    ren = [a.renewal_date for a in c.agreements if a.renewal_date]
    s_path = triage.suggest_path(min(ren) if ren else None, sum(1 for p in c.projects if is_open_project(p)),
                                 any(a.active for a in c.agreements), today,
                                 app_settings.get_int(db, "renewal_window_days", 180))
    stale_days = app_settings.get_int(db, "staleness_days", 60)
    conflicts = db.scalars(select(Conflict).where(Conflict.customer_id == c.id, Conflict.resolved_at.is_(None))).all()

    return render(
        request, "customer.html", user=user, c=c, tab=tab, tabs=TABS, vs=vs,
        fin=access.can_see_financials(user), editor=access.is_editor(user),
        can_log=access.can_log_activity(user), can_migration=access.can_edit_migration(user),
        unverified=unverified_fields(c, vs), conflicts=conflicts,
        next_stage=next_stage, missing=check_stage(snap, next_stage) if next_stage else [],
        history=stage_history(db, c.id), s_tier=s_tier, s_path=s_path, outcomes=OUTCOMES,
        outcome_opts=[(k, v[0]) for k, v in OUTCOMES.items()],
        stale_days=stale_days, today=today, tracked=TRACKED_FIELDS,
        dates_set=app_settings.dates_set(db),
    )


def _back(cid: int, tab: str) -> object:
    return redirect(f"/customers/{cid}?tab={tab}")


@router.post("/{cid}/update")
async def update(cid: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    ch = {k: str(f.get(k, "")) for k in ("scope", "scope_reason", "tier", "path", "triage_note", "hold_reason",
                                          "support_owner", "handling_level", "notes", "next_step",
                                          "next_step_owner", "next_step_due")}
    if ch["scope"] not in ("in", "out", "undecided"):
        raise HTTPException(400, "bad scope")
    ch["hold"] = "yes" if f.get("hold") else "no"  # empty would coerce to None, so be explicit
    ch["triage_confirmed"] = "yes" if f.get("triage_confirmed") else "no"
    if ch["triage_confirmed"] == "yes" and not (ch["tier"] and ch["path"]):
        flash(request, "Set a tier and a path before confirming triage.", "error")
        return _back(cid, "overview")
    if ch["path"] == "fixed_fee_stopgap":
        flash(request, "Fixed-fee stopgap is an exception: log it under exceptions for Tim's approval.", "info")
    try:
        records.update_obj(db, user, "customer", c, ch)
        for fld in ("sales_rep", "pm"):
            new = str(f.get(fld, "")).strip()
            if new != (getattr(c, fld) or ""):
                records.set_field(db, user, "customer", c, fld, new or None, _src(user))
    except ValueError as e:
        db.rollback()
        flash(request, str(e), "error")
        return _back(cid, "overview")
    db.commit()
    flash(request, "Saved.")
    return _back(cid, "overview")


@router.post("/{cid}/verify")
async def verify(cid: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    et, eid, field = str(f.get("et")), int(f.get("eid")), str(f.get("field"))
    if field not in TRACKED_FIELDS.get(et, {}):
        raise HTTPException(400, "not a verifiable field")
    owners = {"customer": {c.id}, "agreement": {a.id for a in c.agreements}, "contact": {x.id for x in c.contacts}}
    if eid not in owners[et]:
        raise HTTPException(404)
    obj = {"customer": c, "agreement": db.get(Agreement, eid), "contact": db.get(Contact, eid)}[et]
    records.verify_field(db, user, et, obj, field)
    db.commit()
    return _back(cid, str(f.get("tab", "overview")))


@router.post("/{cid}/stage")
async def change_stage(cid: int, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    target, reason = str(f.get("target")), str(f.get("override_reason", "")).strip()
    if target not in STAGE_KEYS:
        raise HTTPException(400)
    note = None
    if STAGE_KEYS.index(target) > STAGE_KEYS.index(c.stage):
        missing = check_stage(build_snapshot(db, c), target)
        if missing:
            if user.role == "admin" and reason:
                note = f"OVERRIDE: {reason}; missing: {'; '.join(missing)}"
            else:
                flash(request, "Cannot move to this stage. Missing: " + "; ".join(missing), "error")
                return _back(cid, "overview")
    records.update_obj(db, user, "customer", c, {"stage": target}, action="stage_change", note=note)
    db.commit()
    flash(request, f"Stage is now {target.replace('_', ' ')}.")
    return _back(cid, "overview")


@router.post("/{cid}/outcome")
async def set_outcome(cid: int, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    outcome = str(f.get("outcome", ""))
    if not outcome:
        c.outcome, c.outcome_data = None, {}
        records.audit(db, user, "clear_outcome", "customer", c.id)
        db.commit()
        return _back(cid, "overview")
    data = {k: str(v).strip() for k, v in f.items() if k.startswith("o_") and str(v).strip()}
    data = {k[2:]: v for k, v in data.items()}
    missing = check_outcome(outcome, data, build_snapshot(db, c))
    if missing:
        flash(request, "Cannot record outcome. Missing: " + "; ".join(missing), "error")
        return _back(cid, "overview")
    records.update_obj(db, user, "customer", c, {"outcome": outcome}, action="outcome", note=str(data))
    c.outcome_data = data
    db.commit()
    flash(request, "Outcome recorded.")
    return _back(cid, "overview")


@router.post("/{cid}/activity")
async def log_activity(cid: int, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(current_user)):
    c = _load(db, user, cid)
    if not access.can_log_activity(user):
        raise HTTPException(403)
    f = await request.form()
    typ = str(f.get("type"))
    if typ not in ("call", "meeting", "email", "note", "decision"):
        raise HTTPException(400)
    try:
        a = Activity(customer_id=c.id, type=typ, date=records.coerce(Activity, "date", f.get("date")) or dt.date.today(),
                     people=str(f.get("people", "")) or None, summary=str(f.get("summary", "")) or None,
                     next_step=str(f.get("next_step", "")) or None,
                     next_step_owner=str(f.get("next_step_owner", "")) or None,
                     next_step_due=records.coerce(Activity, "next_step_due", f.get("next_step_due")),
                     created_by_id=user.id)
    except ValueError:
        flash(request, "Check the dates.", "error")
        return _back(cid, "activity")
    db.add(a)
    if a.next_step:
        c.next_step, c.next_step_owner, c.next_step_due = a.next_step, a.next_step_owner, a.next_step_due
    db.flush()
    records.audit(db, user, "log_activity", "customer", c.id, None, {"type": typ, "date": a.date.isoformat()})
    db.commit()
    return _back(cid, "activity")


@router.post("/{cid}/ack-brief")
def ack_brief(cid: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    c = _load(db, user, cid)
    c.sales_briefed_at = now()
    records.audit(db, user, "ack_brief", "customer", c.id)
    db.commit()
    return _back(cid, "overview")


@router.post("/{cid}/migration")
async def migration(cid: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    c = _load(db, user, cid)
    if not access.can_edit_migration(user):
        raise HTTPException(403)
    f = await request.form()
    if c.freshdesk is None:
        c.freshdesk = FreshdeskStatus(customer_id=c.id, contact_count=0)
        db.add(c.freshdesk)
        db.flush()
    fd = c.freshdesk
    ch = {k: str(f.get(k, "")) for k in ("portal_type", "migration_status", "invite_date", "old_url_retired")}
    ch["has_agent_access"] = str(f.get("has_agent_access", ""))
    try:
        _fd_update(db, user, fd, ch)
    except ValueError:
        flash(request, "Check the dates.", "error")
        return _back(cid, "overview")
    db.commit()
    return _back(cid, "overview")


def _fd_update(db, user, fd, ch):
    before, after = {}, {}
    for k, raw in ch.items():
        new = records.coerce(FreshdeskStatus, k, raw)
        old = getattr(fd, k)
        if new != old:
            before[k], after[k] = records.ser(old), records.ser(new)
            setattr(fd, k, new)
    if after:
        records.audit(db, user, "update_migration", "customer", fd.customer_id, before, after)


@router.post("/{cid}/agreements/{aid}")
async def save_agreement(cid: int, aid: str, request: Request, db: Session = Depends(get_db),
                         user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    if aid == "new":
        a = Agreement(customer_id=c.id)
        db.add(a)
        db.flush()
        records.audit(db, user, "create", "agreement", a.id, None, {"customer_id": c.id})
    else:
        a = db.get(Agreement, int(aid))
        if a is None or a.customer_id != c.id:
            raise HTTPException(404)
    try:
        records.update_obj(db, user, "agreement", a, {k: str(f.get(k, "")) for k in AGREEMENT_PLAIN})
        for fld in TRACKED_FIELDS["agreement"]:
            raw = str(f.get(fld, "")).strip()
            cur = getattr(a, fld)
            new = records.coerce(Agreement, fld, raw) if raw else None
            if new != cur:
                records.set_field(db, user, "agreement", a, fld, new, _src(user))
    except (ValueError, ArithmeticError) as e:
        db.rollback()
        flash(request, f"Not saved: {e}", "error")
        return _back(cid, "agreements")
    db.commit()
    return _back(cid, "agreements")


@router.post("/{cid}/contacts/{kid}")
async def save_contact(cid: int, kid: str, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    f = await request.form()
    if kid == "new":
        k = Contact(customer_id=c.id, source=_src(user))
        db.add(k)
        db.flush()
        records.get_state(db, "contact", k.id, "record", create=True).source = _src(user)
        records.audit(db, user, "create", "contact", k.id, None, {"customer_id": c.id})
    else:
        k = db.get(Contact, int(kid))
        if k is None or k.customer_id != c.id:
            raise HTTPException(404)
    role = str(f.get("role", "user"))
    if role not in ("user", "commercial", "executive"):
        raise HTTPException(400)
    changes = {"name": str(f.get("name", "")), "role": role, "title": str(f.get("title", "")),
               "email": str(f.get("email", "")), "phone": str(f.get("phone", "")),
               "primary": "yes" if f.get("primary") else "no"}
    if records.update_obj(db, user, "contact", k, changes):
        st = records.get_state(db, "contact", k.id, "record", create=True)
        st.verified, st.verified_by_id, st.verified_at = False, None, None  # edited: needs reconfirming
    db.commit()
    return _back(cid, "contacts")


@router.post("/{cid}/projects/{pid}")
async def save_project(cid: int, pid: int, request: Request, db: Session = Depends(get_db),
                       user: User = Depends(require_editor)):
    c = _load(db, user, cid)
    p = db.get(Project, pid)
    if p is None or p.customer_id != c.id:
        raise HTTPException(404)
    f = await request.form()
    disp = str(f.get("disposition", ""))
    if disp not in ("", "converted", "po_exhausted", "credited", "cancelled"):
        raise HTTPException(400)
    old = dict(p.closeout or {})
    new = {}
    for key, _ in CLOSEOUT_ITEMS:
        was = old.get(key) or {}
        if key == "disposition":
            done = bool(disp)
        else:
            done = bool(f.get(f"c_{key}"))
        if done and was.get("done"):
            new[key] = was
        elif done:
            new[key] = {"done": True, "by": user.display_name, "date": str(f.get(f"d_{key}") or dt.date.today().isoformat())}
        else:
            new[key] = {"done": False}
    before = {"disposition": p.disposition, "closeout": old}
    p.disposition = disp or None
    p.closeout = new
    records.audit(db, user, "closeout", "project", p.id, before, {"disposition": p.disposition, "closeout": new})
    db.commit()
    return _back(cid, "closeout")
