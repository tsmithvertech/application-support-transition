from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Conflict, Customer, Unmatched, User
from app.services import records
from app.services.importers import normalize_name
from app.services.queries import review_queue
from app.web import current_user, flash, redirect, render, require_editor

router = APIRouter()


@router.get("/review")
def review(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    return render(request, "review.html", user=user, q=review_queue(db, user))


@router.post("/review/conflicts/{cid}")
def resolve_conflict(cid: int, request: Request, choice: str = Form(...), db: Session = Depends(get_db),
                     user: User = Depends(require_editor)):
    c = db.get(Conflict, cid)
    if not c or c.resolved_at:
        raise HTTPException(404)
    records.resolve_conflict(db, user, c, choice)
    db.commit()
    flash(request, "Conflict resolved and the chosen value marked verified.")
    return redirect("/review")


@router.post("/review/unmatched/{uid}")
def resolve_unmatched(uid: int, request: Request, customer_id: int = Form(...),
                      db: Session = Depends(get_db), user: User = Depends(require_editor)):
    u, cust = db.get(Unmatched, uid), db.get(Customer, customer_id)
    if not u or not cust:
        raise HTTPException(404)
    if normalize_name(u.raw_name) != cust.name_key and u.raw_name not in (cust.aliases or []):
        cust.aliases = [*(cust.aliases or []), u.raw_name]
    u.resolved = True
    records.audit(db, user, "map_alias", "customer", cust.id, None, {"alias": u.raw_name})
    db.commit()
    flash(request, f"“{u.raw_name}” is now an alias of {cust.name}. Re-run the import to load its rows.")
    return redirect("/review")


@router.post("/review/unmatched/{uid}/dismiss")
def dismiss_unmatched(uid: int, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    u = db.get(Unmatched, uid)
    if u:
        u.resolved = True
        records.audit(db, user, "dismiss_unmatched", "unmatched", u.id, None, {"name": u.raw_name})
        db.commit()
    return redirect("/review")


@router.post("/review/scope/{cid}")
def set_scope(cid: int, scope: str = Form(...), reason: str = Form(""), db: Session = Depends(get_db),
              user: User = Depends(require_editor)):
    c = db.get(Customer, cid)
    if not c or scope not in ("in", "out", "undecided"):
        raise HTTPException(404)
    records.update_obj(db, user, "customer", c, {"scope": scope, "scope_reason": reason})
    db.commit()
    return redirect("/review")
