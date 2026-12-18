import datetime as dt

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import new_token
from app.services import app_settings, records
from app.web import flash, redirect, render, require_admin

router = APIRouter(prefix="/settings")
ROLES = ("admin", "editor", "sales", "viewer")


@router.get("")
def settings_page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    values = {k: app_settings.get(db, k) for k, _, _ in app_settings.SETTING_DEFS}
    users = db.scalars(select(User).order_by(User.display_name)).all()
    return render(request, "settings.html", user=user, defs=app_settings.SETTING_DEFS, values=values,
                  users=users, roles=ROLES)


@router.post("")
async def save_settings(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    form = await request.form()
    changed = {}
    for key, _, _ in app_settings.SETTING_DEFS:
        if key in form:
            new = str(form[key]).strip()
            if new != app_settings.get(db, key):
                changed[key] = new
                app_settings.put(db, key, new)
    for key in ("freshdesk_go_live", "migration_complete", "incentive_expiry"):
        v = changed.get(key)
        if v:
            try:
                dt.date.fromisoformat(v)
            except ValueError:
                db.rollback()
                flash(request, f"{key} must be YYYY-MM-DD", "error")
                return redirect("/settings")
    if changed:
        records.audit(db, user, "settings", "settings", None, None, changed)
    db.commit()
    flash(request, "Settings saved.")
    return redirect("/settings")


def _invite(db: Session, target: User) -> str:
    token, h = new_token()
    target.invite_hash = h
    target.invite_expires = dt.datetime.utcnow() + dt.timedelta(days=3)
    return token


@router.post("/users")
def create_user(request: Request, email: str = Form(...), display_name: str = Form(...),
                role: str = Form(...), db: Session = Depends(get_db), user: User = Depends(require_admin)):
    email = email.strip().lower()
    if role not in ROLES or db.scalar(select(User).where(User.email == email)):
        flash(request, "Invalid role or the email already exists.", "error")
        return redirect("/settings")
    u = User(email=email, display_name=display_name.strip(), role=role)
    db.add(u)
    db.flush()
    token = _invite(db, u)
    records.audit(db, user, "create_user", "user", u.id, None, {"email": email, "role": role})
    db.commit()
    # Shown once to the admin to pass on; the app never emails credentials.
    flash(request, f"One-time setup link for {display_name} (valid 3 days): "
                   f"{request.base_url}set-password/{token}")
    return redirect("/settings")


@router.post("/users/{uid}")
def update_user(uid: int, request: Request, role: str = Form(...), sees_all: str = Form(""),
                can_edit_migration: str = Form(""), active: str = Form(""), reset_link: str = Form(""),
                db: Session = Depends(get_db), user: User = Depends(require_admin)):
    u = db.get(User, uid)
    if not u or role not in ROLES:
        raise HTTPException(404)
    if u.id == user.id and (role != "admin" or not active):
        flash(request, "You cannot demote or deactivate yourself.", "error")
        return redirect("/settings")
    before = {"role": u.role, "sees_all": u.sees_all, "can_edit_migration": u.can_edit_migration, "active": u.active}
    u.role, u.sees_all = role, bool(sees_all)
    u.can_edit_migration, u.active = bool(can_edit_migration), bool(active)
    records.audit(db, user, "update_user", "user", u.id, before,
                  {"role": u.role, "sees_all": u.sees_all, "can_edit_migration": u.can_edit_migration,
                   "active": u.active})
    if reset_link:
        token = _invite(db, u)
        flash(request, f"New one-time link for {u.display_name}: {request.base_url}set-password/{token}")
    db.commit()
    return redirect("/settings")
