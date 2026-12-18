"""Read-side helpers: verification sets, gate snapshots, portfolio rows, review queue."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (TRACKED_FIELDS, Activity, AuditLog, Communication, Conflict, Customer,
                        ExceptionRequest, FieldState, Plan, Unmatched, User)
from app.services import access, app_settings
from app.services.gates import Snapshot, closeout_complete


def vset_for(db: Session, c: Customer) -> set[tuple]:
    """Verified (entity_type, id, field) keys for a customer and its agreements and contacts."""
    ids = {"customer": [c.id], "agreement": [a.id for a in c.agreements], "contact": [x.id for x in c.contacts]}
    out = set()
    for et, eids in ids.items():
        if not eids:
            continue
        for st in db.scalars(select(FieldState).where(
                FieldState.entity_type == et, FieldState.entity_id.in_(eids), FieldState.verified.is_(True))):
            out.add((et, st.entity_id, st.field))
    return out


def unverified_fields(c: Customer, vs: set[tuple]) -> list[tuple]:
    """(entity_type, id, field, label) for key fields that hold a value but are not verified."""
    out = []
    for f, label in TRACKED_FIELDS["customer"].items():
        if getattr(c, f) and ("customer", c.id, f) not in vs:
            out.append(("customer", c.id, f, label))
    for a in c.agreements:
        for f, label in TRACKED_FIELDS["agreement"].items():
            if getattr(a, f) is not None and ("agreement", a.id, f) not in vs:
                out.append(("agreement", a.id, f, f"{label} ({a.po_number or 'agreement ' + str(a.id)})"))
    for ct in c.contacts:
        if ("contact", ct.id, "record") not in vs:
            out.append(("contact", ct.id, "record", f"Contact {ct.name or ct.email}"))
    return out


def build_snapshot(db: Session, c: Customer) -> Snapshot:
    vs = vset_for(db, c)
    plans = db.scalars(select(Plan).where(Plan.customer_id == c.id)).all()
    comms = db.scalars(select(Communication).where(Communication.customer_id == c.id)).all()
    acts = db.scalars(select(Activity).where(Activity.customer_id == c.id)).all()

    def contact_ok(role):
        return any(x.role == role and ("contact", x.id, "record") in vs for x in c.contacts)

    return Snapshot(
        scope=c.scope,
        active_flag_verified=any(("agreement", a.id, "active") in vs for a in c.agreements),
        user_contact_verified=contact_ok("user"),
        commercial_contact_verified=contact_ok("commercial"),
        rep_verified=("customer", c.id, "sales_rep") in vs,
        pm_verified=("customer", c.id, "pm") in vs,
        tier=c.tier, path=c.path, triage_confirmed=c.triage_confirmed,
        has_plan=any(p.status != "superseded" for p in plans),
        has_approved_plan=any(p.status == "approved" for p in plans),
        sales_briefed=c.sales_briefed_at is not None,
        hold=c.hold,
        has_sent_communication=any(m.status in ("sent", "replied") for m in comms),
        has_logged_conversation=any(a.type in ("call", "meeting") for a in acts),
        has_reply_or_meeting=any(m.status == "replied" for m in comms) or any(a.type in ("call", "meeting") for a in acts),
        next_step=c.next_step, next_step_due=c.next_step_due,
        projects_without_disposition=sum(1 for p in c.projects if not p.disposition),
        projects_closeout_incomplete=sum(1 for p in c.projects if not closeout_complete(p.closeout)),
    )


def stage_history(db: Session, cid: int):
    return db.scalars(select(AuditLog).where(
        AuditLog.entity_type == "customer", AuditLog.entity_id == cid, AuditLog.action == "stage_change"
    ).order_by(AuditLog.at.desc())).all()


def is_open_project(p) -> bool:
    return "progress" in (p.status or "").lower() and not p.disposition


def portfolio_rows(db: Session, user: User, f: dict) -> list[dict]:
    stmt = select(Customer).order_by(Customer.name)
    vc = access.visible_clause(user)
    if vc is not None:
        stmt = stmt.where(vc)
    for k in ("scope", "tier", "path", "stage"):
        if f.get(k):
            stmt = stmt.where(getattr(Customer, k) == f[k])
    if f.get("hold") == "yes":
        stmt = stmt.where(Customer.hold.is_(True))
    elif f.get("hold") == "no":
        stmt = stmt.where(Customer.hold.is_(False))
    if f.get("rep"):
        stmt = stmt.where(Customer.sales_rep.ilike(f"%{f['rep']}%"))
    if f.get("q"):
        stmt = stmt.where(Customer.name.ilike(f"%{f['q']}%"))
    rows = []
    for c in db.scalars(stmt):
        vs = vset_for(db, c)
        bal = [a.remaining_balance for a in c.agreements if a.remaining_balance is not None]
        asof = [a.balance_as_of for a in c.agreements if a.balance_as_of]
        ren = [a.renewal_date for a in c.agreements if a.renewal_date]
        rows.append({
            "id": c.id, "name": c.name, "scope": c.scope, "tier": c.tier, "path": c.path, "stage": c.stage,
            "hold": c.hold, "rep": c.sales_rep, "pm": c.pm,
            "open_tm": sum(1 for p in c.projects if is_open_project(p)),
            "po_balance": sum(bal) if bal else None, "po_asof": min(asof) if asof else None,
            "renewal": min(ren) if ren else None,
            "migration": c.freshdesk.migration_status if c.freshdesk else None,
            "next_step": c.next_step, "next_due": c.next_step_due,
            "unverified": len(unverified_fields(c, vs)), "flags": c.flags or [],
        })
    return rows


def review_queue(db: Session, user: User) -> dict:
    stale_days = app_settings.get_int(db, "staleness_days", 60)
    today = dt.date.today()
    custs = [c for c in db.scalars(select(Customer).order_by(Customer.name))
             if access.can_view_customer(user, c)]
    unverified, stale = [], []
    for c in custs:
        n = len(unverified_fields(c, vset_for(db, c)))
        if n:
            unverified.append((c, n))
        for a in c.agreements:
            if a.remaining_balance is not None and a.balance_as_of and (today - a.balance_as_of).days > stale_days:
                stale.append((c, a))
    visible_ids = {c.id for c in custs}
    conflicts = [x for x in db.scalars(select(Conflict).where(Conflict.resolved_at.is_(None)))
                 if x.customer_id is None or x.customer_id in visible_ids]
    return {
        "unverified": unverified, "stale": stale, "stale_days": stale_days,
        "conflicts": conflicts,
        "unmatched": db.scalars(select(Unmatched).where(Unmatched.resolved.is_(False))).all(),
        "undecided": [c for c in custs if c.scope == "undecided"],
        "exceptions": db.scalars(select(ExceptionRequest).where(ExceptionRequest.decision.is_(None))).all(),
        "customers": {c.id: c for c in custs},
    }
