import csv
import io
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Customer, Setting, User
from app.services import access, records
from app.services.queries import portfolio_rows
from app.web import current_user, flash, redirect, render, require_editor

router = APIRouter()
FILTER_KEYS = ["q", "scope", "tier", "path", "stage", "hold", "rep"]

COLUMNS = [
    ("name", "Customer", False), ("scope", "Scope", False), ("tier", "Tier", False), ("path", "Path", False),
    ("stage", "Stage", False), ("hold", "Hold", False), ("rep", "Rep", False), ("pm", "PM", False),
    ("open_tm", "Open T&M projects", False), ("po_balance", "PO balance", True), ("po_asof", "Balance as of", True),
    ("renewal", "Renewal", True), ("migration", "Migration", False), ("next_step", "Next step", False),
    ("next_due", "Due", False), ("unverified", "Unverified fields", False),
]


def _filters(request: Request) -> dict:
    return {k: request.query_params.get(k, "") for k in FILTER_KEYS}


@router.get("/portfolio")
def portfolio(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    f = _filters(request)
    rows = portfolio_rows(db, user, f)
    views = db.scalars(select(Setting).where(Setting.key.like(f"view:{user.id}:%"))).all()
    return render(request, "portfolio.html", user=user, rows=rows, f=f,
                  qs=urlencode({k: v for k, v in f.items() if v}),
                  fin=access.can_see_financials(user), columns=COLUMNS,
                  views=[(v.key.split(":", 2)[2], v.value) for v in views])


@router.post("/portfolio/views")
async def save_view(request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    form = await request.form()
    name = str(form.get("name", "")).strip()[:50]
    if name:
        key = f"view:{user.id}:{name}"
        row = db.get(Setting, key)
        qs = str(form.get("qs", ""))
        if row:
            row.value = qs
        else:
            db.add(Setting(key=key, value=qs))
        db.commit()
    return redirect("/portfolio?" + str(form.get("qs", "")))


@router.post("/portfolio/bulk")
async def bulk_edit(request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids")]
    changes = {k: str(form.get(k)) for k in ("tier", "path", "support_owner") if str(form.get(k, "")).strip()}
    if not ids or not changes:
        flash(request, "Select customers and set at least one field.", "error")
        return redirect("/portfolio")
    n = 0
    for c in db.scalars(select(Customer).where(Customer.id.in_(ids))):
        c_changes = dict(changes)
        if ("tier" in c_changes or "path" in c_changes):
            c.triage_confirmed = False  # a person must reconfirm triage after a bulk change
        if records.update_obj(db, user, "customer", c, c_changes, action="bulk_edit"):
            n += 1
    db.commit()
    flash(request, f"Updated {n} customer(s). Triage must be reconfirmed on each.", "info")
    return redirect("/portfolio")


@router.get("/portfolio/export")
def export(request: Request, fmt: str = "csv", db: Session = Depends(get_db),
           user: User = Depends(current_user)):
    f = _filters(request)
    rows = portfolio_rows(db, user, f)
    fin = access.can_see_financials(user)
    cols = [(k, label) for k, label, is_fin in COLUMNS if fin or not is_fin]
    data = [[("" if r[k] is None else str(r[k])) for k, _ in cols] for r in rows]
    records.audit(db, user, "export", "portfolio", None, None, {"filters": f, "rows": len(rows), "fmt": fmt})
    db.commit()
    header = [label for _, label in cols]
    if fmt == "xlsx":
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(header)
        for r in data:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": 'attachment; filename="portfolio.xlsx"'})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(data)
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="portfolio.csv"'})
