import datetime as dt
import time

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, now
from app.security import MIN_PASSWORD_LENGTH, hash_password, hash_token, verify_password
from app.services import records
from app.web import current_user, flash, redirect, render

router = APIRouter()
_FAILS: dict[str, list[float]] = {}  # naive in-memory throttle: 5 failures per 15 minutes per email
_WINDOW, _LIMIT = 15 * 60, 5


def _throttled(email: str) -> bool:
    t = time.time()
    _FAILS[email] = [x for x in _FAILS.get(email, []) if t - x < _WINDOW]
    return len(_FAILS[email]) >= _LIMIT


@router.get("/login")
def login_form(request: Request):
    return render(request, "login.html", user=None)


@router.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip().lower()
    if _throttled(email):
        flash(request, "Too many failed attempts. Try again in 15 minutes.", "error")
        return redirect("/login")
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not user.active or not verify_password(password, user.pw_hash):
        _FAILS.setdefault(email, []).append(time.time())
        flash(request, "Wrong email or password.", "error")
        return redirect("/login")
    request.session.clear()
    request.session["uid"] = user.id
    records.audit(db, user, "login", "user", user.id)
    db.commit()
    return redirect("/")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


def _user_for_token(db: Session, token: str) -> User:
    user = db.scalar(select(User).where(User.invite_hash == hash_token(token)))
    if user is None or user.invite_expires is None or user.invite_expires < now():
        raise HTTPException(404, "This link is invalid or has expired. Ask an admin for a new one.")
    return user


@router.get("/set-password/{token}")
def set_password_form(token: str, request: Request, db: Session = Depends(get_db)):
    user = _user_for_token(db, token)
    return render(request, "set_password.html", user=None, token=token, target=user,
                  min_len=MIN_PASSWORD_LENGTH)


@router.post("/set-password/{token}")
def set_password(token: str, request: Request, password: str = Form(...), confirm: str = Form(...),
                 db: Session = Depends(get_db)):
    user = _user_for_token(db, token)
    if password != confirm or len(password) < MIN_PASSWORD_LENGTH:
        flash(request, f"Passwords must match and be at least {MIN_PASSWORD_LENGTH} characters.", "error")
        return redirect(f"/set-password/{token}")
    user.pw_hash = hash_password(password)
    user.invite_hash, user.invite_expires = None, None
    records.audit(db, user, "set_password", "user", user.id)
    db.commit()
    flash(request, "Password set. Sign in.", "info")
    return redirect("/login")


@router.get("/")
def home(user: User = Depends(current_user)):
    return redirect("/portfolio")
