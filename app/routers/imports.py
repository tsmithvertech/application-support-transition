import datetime as dt
import json
import shutil
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.db import get_db
from app.models import ImportRun, Setting, User
from app.services import importers, records
from app.web import flash, redirect, render, require_editor

router = APIRouter(prefix="/imports")


def _run(db: Session, rid: int) -> ImportRun:
    r = db.get(ImportRun, rid)
    if not r:
        raise HTTPException(404)
    return r


def _dir(run: ImportRun):
    return config.UPLOAD_DIR / run.upload_id


@router.get("")
def index(request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    runs = db.scalars(select(ImportRun).order_by(ImportRun.id.desc()).limit(50)).all()
    return render(request, "imports.html", user=user, runs=runs, sources=importers.SOURCES)


@router.post("/upload")
async def upload(request: Request, source: str = Form(...), file: UploadFile = File(...),
                 db: Session = Depends(get_db), user: User = Depends(require_editor)):
    if source not in importers.SOURCES:
        raise HTTPException(400, "Unknown source")
    data = await file.read(config.MAX_UPLOAD_BYTES + 1)
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large")
    upload_id = uuid.uuid4().hex
    try:
        importers.save_upload(config.UPLOAD_DIR / upload_id, file.filename or "upload", data, config.MAX_UPLOAD_BYTES)
    except (ValueError, Exception) as e:  # bad zip, wrong type
        shutil.rmtree(config.UPLOAD_DIR / upload_id, ignore_errors=True)
        flash(request, f"Could not read the upload: {e}", "error")
        return redirect("/imports")
    run = ImportRun(source=source, file_name=file.filename or "upload", upload_id=upload_id, user_id=user.id)
    db.add(run)
    db.commit()
    return redirect(f"/imports/{run.id}/map")


@router.get("/{rid}/map")
def map_form(rid: int, request: Request, sheet: str = "", header_row: int = 1,
             db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run = _run(db, rid)
    sheets = importers.list_sheets(_dir(run))
    sheet = sheet or run.sheet or sheets[0]
    headers, rows = importers.read_rows(_dir(run), sheet, header_row)
    targets = importers.SOURCES[run.source][1]
    saved = db.get(Setting, f"mapping:{run.source}")
    mapping = importers.guess_mapping(headers, targets)
    if saved and saved.value:
        sm = json.loads(saved.value)
        mapping.update({k: v for k, v in sm.items() if v in headers})
    return render(request, "import_map.html", user=user, run=run, sheets=sheets, sheet=sheet,
                  header_row=header_row, headers=headers, targets=targets, mapping=mapping,
                  sample=rows[:5])


@router.post("/{rid}/map")
async def map_save(rid: int, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_editor)):
    run = _run(db, rid)
    form = await request.form()
    targets = importers.SOURCES[run.source][1]
    mapping = {f: str(form.get(f"map_{f}")) for f, _, _ in targets if form.get(f"map_{f}")}
    missing = [label for f, label, req in targets if req and f not in mapping]
    if missing:
        flash(request, "Map the required columns: " + ", ".join(missing), "error")
        return redirect(f"/imports/{rid}/map")
    run.sheet, run.header_row = str(form.get("sheet")), int(form.get("header_row") or 1)
    run.mapping, run.status = mapping, "mapped"
    saved = db.get(Setting, f"mapping:{run.source}")
    if saved:
        saved.value = json.dumps(mapping)
    else:
        db.add(Setting(key=f"mapping:{run.source}", value=json.dumps(mapping)))
    db.commit()
    return redirect(f"/imports/{rid}/preview")


def _execute(db: Session, run: ImportRun, user: User) -> importers.Report:
    _, rows = importers.read_rows(_dir(run), run.sheet, run.header_row)
    source_label = f"{run.source}: {run.file_name} {dt.date.today().isoformat()}"
    if run.source == "projects":
        return importers.import_projects(db, user, rows, run.mapping, source_label)
    return importers.RUNNERS[run.source](db, user, rows, run.mapping, source_label, run_id=run.id)


@router.get("/{rid}/preview")
def preview(rid: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run = _run(db, rid)
    if run.status == "uploaded":
        return redirect(f"/imports/{rid}/map")
    try:
        report = _execute(db, run, user)  # dry run: executed, then rolled back
    finally:
        db.rollback()
    return render(request, "import_preview.html", user=user, run=run, report=report,
                  counts=report.counts())


@router.post("/{rid}/commit")
def commit(rid: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run = _run(db, rid)
    if run.status == "committed":
        flash(request, "This run was already committed.", "error")
        return redirect("/imports")
    report = _execute(db, run, user)
    run.status, run.counts, run.errors = "committed", report.counts(), report.errors
    records.audit(db, user, "import_commit", "import_run", run.id, None, run.counts, run.file_name)
    db.commit()
    flash(request, f"Import committed: {report.counts()}")
    return redirect("/review")


@router.get("/{rid}/errors.csv")
def errors_csv(rid: int, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run = _run(db, rid)
    lines = ["row,error"] + [f'{e.get("row")},"{str(e.get("error")).replace(chr(34), chr(39))}"' for e in run.errors or []]
    return Response("\n".join(lines), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="import_{rid}_errors.csv"'})
