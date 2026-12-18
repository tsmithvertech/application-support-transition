"""Shared web plumbing: templates, auth dependencies, flash messages."""
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.services import access
from app.services.gates import CLOSEOUT_ITEMS, STAGE_LABELS, STAGES
from app.services.triage import PATHS, TIERS

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals.update(
    STAGES=STAGES, STAGE_LABELS=STAGE_LABELS, TIERS=TIERS, PATHS=PATHS, CLOSEOUT_ITEMS=CLOSEOUT_ITEMS,
    is_editor=access.is_editor,
)


def _fmt_money(v):
    return "" if v is None else f"${v:,.2f}"


templates.env.filters["money"] = _fmt_money
templates.env.filters["date"] = lambda v: "" if v is None else v.isoformat()
templates.env.filters["label"] = lambda v: (v or "").replace("_", " ")


class NotAuthenticated(Exception):
    pass


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is None or not user.active:
        request.session.clear()
        raise NotAuthenticated()
    return user


def require_editor(user: User = Depends(current_user)) -> User:
    if not access.is_editor(user):
        raise HTTPException(403, "Editor or admin role required")
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Admin role required")
    return user


def flash(request: Request, msg: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append([kind, msg])


def render(request: Request, name: str, status_code: int = 200, **ctx):
    ctx["flashes"] = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
