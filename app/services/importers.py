"""File importers: sheet reading, column mapping, dry run, and the three loaders.

A dry run is the real import followed by a rollback by the caller, so the preview can never
differ from what a commit does.
"""
from __future__ import annotations

import datetime as dt
import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Contact, Customer, FreshdeskStatus, Project, Unmatched
from app.services import records

# ---------------------------------------------------------------- names

_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
             "lp", "llp", "plc", "gmbh", "sa", "ag", "pllc", "pc"}


def normalize_name(s: str | None) -> str:
    """Case, punctuation and legal suffixes removed."""
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    toks = s.split()
    while toks and toks[-1] in _SUFFIXES:
        toks.pop()
    return " ".join(toks)


# ---------------------------------------------------------------- targets and mapping

PROJECT_TARGETS = [
    ("project_number", "Project number", True), ("customer", "Customer", True),
    ("name", "Project name", False), ("type", "Type", False), ("department", "Department", False),
    ("billing_type", "Billing type", False), ("status", "Status", False),
    ("start_date", "Start date", False), ("end_date", "End date", False),
    ("contract_value", "Contract value", False), ("pm", "Project manager", False),
    ("rep", "Sales rep", False),
]
CONTACT_TARGETS = [
    ("company", "Company", True), ("name", "Name", False), ("email", "Email", False),
    ("title", "Title", False), ("phone", "Phone", False),
]
AGENT_TARGETS = [("company", "Company", True), ("email", "Email", False), ("name", "Name", False)]
SOURCES = {
    "projects": ("Projects (draft customer list or NetSuite export)", PROJECT_TARGETS),
    "contacts": ("Freshdesk contacts export", CONTACT_TARGETS),
    "agents": ("Freshdesk agents export", AGENT_TARGETS),
}

_SYNONYMS = {
    "project_number": ["projectnumber", "projectid", "project", "number", "id"],
    "customer": ["customer", "customername", "endcustomer", "client", "company", "entity"],
    "name": ["projectname", "name", "fullname", "contactname", "agentname"],
    "type": ["projecttype", "type"], "department": ["department", "dept"],
    "billing_type": ["billingtype", "billing"], "status": ["status", "projectstatus"],
    "start_date": ["startdate", "start"], "end_date": ["enddate", "end", "projectedenddate"],
    "contract_value": ["contractvalue", "value", "amount", "projectvalue"],
    "pm": ["projectmanager", "pm", "manager"], "rep": ["salesrep", "rep", "salesperson", "accountmanager"],
    "company": ["company", "companyname", "customer", "organization", "account"],
    "email": ["email", "emailaddress", "workemail"], "title": ["jobtitle", "title"],
    "phone": ["workphone", "phone", "phonenumber", "mobile"],
}


def _hk(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


def guess_mapping(headers: list[str], targets) -> dict[str, str]:
    keyed = {h: _hk(h) for h in headers}
    out, used = {}, set()
    for field_, _, _ in targets:
        syn = _SYNONYMS.get(field_, [field_])
        pick = next((h for s in syn for h, k in keyed.items() if k == s and h not in used), None)
        if pick is None:
            pick = next((h for s in syn for h, k in keyed.items() if s in k and h not in used), None)
        if pick:
            out[field_] = pick
            used.add(pick)
    return out


# ---------------------------------------------------------------- reading files

def save_upload(upload_dir: Path, filename: str, data: bytes, max_bytes: int) -> list[str]:
    """Store an upload (extracting csv/xlsx members of a zip). Returns the stored file names."""
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe = Path(filename).name
    stored: list[str] = []
    if safe.lower().endswith(".zip"):
        tmp = upload_dir / "_upload.zip"
        tmp.write_bytes(data)
        with zipfile.ZipFile(tmp) as z:
            total = 0
            for info in z.infolist():
                base = Path(info.filename).name  # basename only: no zip-slip
                if info.is_dir() or not base.lower().endswith((".csv", ".xlsx")):
                    continue
                total += info.file_size
                if total > max_bytes:
                    raise ValueError("zip contents too large")
                (upload_dir / base).write_bytes(z.read(info))
                stored.append(base)
        tmp.unlink()
    elif safe.lower().endswith((".csv", ".xlsx")):
        (upload_dir / safe).write_bytes(data)
        stored.append(safe)
    else:
        raise ValueError("Upload a .xlsx, .csv or .zip file")
    if not stored:
        raise ValueError("No .xlsx or .csv files found in the upload")
    return stored


def list_sheets(upload_dir: Path) -> list[str]:
    """Choices for the sheet picker: 'file.csv' or 'file.xlsx::Sheet'."""
    import pandas as pd

    out = []
    for p in sorted(upload_dir.iterdir()):
        if p.suffix.lower() == ".csv":
            out.append(p.name)
        elif p.suffix.lower() == ".xlsx":
            for s in pd.ExcelFile(p).sheet_names:
                out.append(f"{p.name}::{s}")
    return out


def read_rows(upload_dir: Path, choice: str, header_row: int = 1) -> tuple[list[str], list[dict]]:
    import pandas as pd

    fname, _, sheet = choice.partition("::")
    path = upload_dir / Path(fname).name
    if path.suffix.lower() == ".csv":
        df = pd.read_csv(path, dtype=str, na_filter=False, header=header_row - 1)
    else:
        df = pd.read_excel(path, sheet_name=sheet or 0, header=header_row - 1, dtype=object, na_filter=False)
    df.columns = [str(c).strip() for c in df.columns]
    return list(df.columns), df.to_dict(orient="records")


def _text(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _date(v) -> dt.date | None:
    import pandas as pd

    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    ts = pd.to_datetime(str(v), errors="coerce")
    return None if pd.isna(ts) else ts.date()


def _money(v) -> Decimal | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return Decimal(str(v).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None


# ---------------------------------------------------------------- report

@dataclass
class Report:
    adds: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    unmatched: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    flagged: list = field(default_factory=list)

    def counts(self) -> dict:
        return {"added": len(self.adds), "changed": len(self.changes), "conflicts": len(self.conflicts),
                "unmatched": len(self.unmatched), "errors": len(self.errors), "flagged": len(self.flagged)}


def customer_index(db: Session) -> dict[str, Customer]:
    idx: dict[str, Customer] = {}
    for c in db.scalars(select(Customer)):
        idx[c.name_key] = c
        for a in c.aliases or []:
            idx.setdefault(normalize_name(a), c)
    return idx


# ---------------------------------------------------------------- projects

def project_flags(p: Project, today: dt.date) -> list[str]:
    f = []
    if p.end_date and p.end_date < today and "progress" in (p.status or "").lower():
        f.append("end_date_passed_still_in_progress")
    for attr, code in (("type", "missing_type"), ("pm", "missing_pm"), ("rep", "missing_rep"),
                       ("contract_value", "missing_contract_value")):
        if getattr(p, attr) in (None, ""):
            f.append(code)
    return f


_PROJECT_COMPARE = ["name", "type", "department", "billing_type", "status", "start_date",
                    "end_date", "contract_value", "pm", "rep"]


def import_projects(db: Session, user, rows: list[dict], mapping: dict, source: str,
                    today: dt.date | None = None) -> Report:
    today = today or dt.date.today()
    rep = Report()
    idx = customer_index(db)
    spellings: dict[str, set[str]] = defaultdict(set)
    touched: dict[str, Customer] = {}
    file_reps: dict[str, list[str]] = defaultdict(list)
    file_pms: dict[str, list[str]] = defaultdict(list)
    seen_numbers: set[str] = set()

    def g(row, f):
        col = mapping.get(f)
        return row.get(col) if col else None

    for n, row in enumerate(rows, start=2):
        number, cname = _text(g(row, "project_number")), _text(g(row, "customer"))
        if not number or not cname:
            if any(_text(v) for v in row.values()):
                rep.errors.append({"row": n, "error": "missing project number or customer"})
            continue
        if number in seen_numbers:
            rep.errors.append({"row": n, "error": f"duplicate project number {number} in file; first kept"})
            continue
        seen_numbers.add(number)
        key = normalize_name(cname)
        spellings[key].add(cname)
        cust = idx.get(key)
        if cust is None:
            cust = Customer(name=cname, name_key=key, aliases=[], flags=[])
            db.add(cust)
            db.flush()
            idx[key] = cust
            rep.adds.append({"entity": "customer", "key": cname})
        touched[key] = cust

        vals = {
            "name": _text(g(row, "name")), "type": _text(g(row, "type")),
            "department": _text(g(row, "department")), "billing_type": _text(g(row, "billing_type")),
            "status": _text(g(row, "status")), "start_date": _date(g(row, "start_date")),
            "end_date": _date(g(row, "end_date")), "contract_value": _money(g(row, "contract_value")),
            "pm": _text(g(row, "pm")), "rep": _text(g(row, "rep")),
        }
        if vals["rep"]:
            file_reps[key].append(vals["rep"])
        if vals["pm"]:
            file_pms[key].append(vals["pm"])

        proj = db.scalar(select(Project).where(Project.project_number == number))
        if proj is None:
            proj = Project(project_number=number, customer_id=cust.id, closeout={}, flags=[], **vals)
            db.add(proj)
            db.flush()
            records.audit(db, user, "import_create", "project", proj.id, None, {"project_number": number})
            rep.adds.append({"entity": "project", "key": number, "customer": cname})
        else:
            diff_b, diff_a = {}, {}
            for f in _PROJECT_COMPARE:
                new = vals[f]
                old = getattr(proj, f)
                if new is not None and new != old:
                    diff_b[f], diff_a[f] = records.ser(old), records.ser(new)
                    setattr(proj, f, new)
                    rep.changes.append({"entity": "project", "key": number, "field": f,
                                        "old": records.ser(old), "new": records.ser(new)})
            if proj.customer_id != cust.id:
                rep.changes.append({"entity": "project", "key": number, "field": "customer",
                                    "old": str(proj.customer_id), "new": cname})
                proj.customer_id = cust.id
            if diff_a:
                records.audit(db, user, "import_update", "project", proj.id, diff_b, diff_a, source)
    db.flush()

    # Customer-level work: rep/PM, flags, development-only exclusions.
    for key, cust in touched.items():
        for field_name, collected in (("sales_rep", file_reps[key]), ("pm", file_pms[key])):
            ordered = [v for v, _ in Counter(collected).most_common()]
            if not ordered:
                continue
            outcome = records.record_incoming(db, user, "customer", cust, field_name, ordered[0], source, cust.id)
            if outcome == "conflict":
                rep.conflicts.append({"customer": cust.name, "field": field_name})
            for other in ordered[1:]:
                if records.add_conflict(db, "customer", cust, field_name, ordered[0], source, other, source, cust.id):
                    rep.conflicts.append({"customer": cust.name, "field": field_name})

        db.flush()
        projs = db.scalars(select(Project).where(Project.customer_id == cust.id)).all()
        for p in projs:
            p.flags = project_flags(p, today)
        flags = set()
        if len({(p.rep or "").strip().lower() for p in projs if p.rep}) > 1:
            flags.add("mixed_reps")
        if len({(p.department or "").strip().lower() for p in projs if p.department}) > 1:
            flags.add("mixed_departments")
        if len(spellings[key]) > 1:
            flags.add("name_appears_two_ways")
        if any(p.flags for p in projs):
            flags.add("project_data_issues")
        if projs and all("develop" in (p.type or "").lower() for p in projs):
            flags.add("development_only")
            if cust.scope == "undecided":
                records.update_obj(db, user, "customer", cust,
                                   {"scope": "out",
                                    "scope_reason": "Only development-type projects (excluded from the draft list)"},
                                   action="import_scope", note=source)
        cust.flags = sorted(flags)
        if spellings[key] and len(spellings[key]) > 1:
            names = sorted(spellings[key])
            cust.aliases = sorted(set(cust.aliases or []) | set(names) - {cust.name})
        if cust.flags:
            rep.flagged.append({"customer": cust.name, "flags": cust.flags})
    db.flush()
    return rep


# ---------------------------------------------------------------- freshdesk

def _fd(db: Session, cust: Customer) -> FreshdeskStatus:
    if cust.freshdesk is None:
        cust.freshdesk = FreshdeskStatus(customer_id=cust.id, contact_count=0)
        db.add(cust.freshdesk)
        db.flush()
    return cust.freshdesk


def _unmatched(db: Session, rep: Report, kind: str, raw: str, key: str, sample: dict, run_id) -> None:
    if not db.scalar(select(Unmatched).where(Unmatched.kind == kind, Unmatched.name_key == key,
                                             Unmatched.resolved.is_(False))):
        db.add(Unmatched(kind=kind, raw_name=raw, name_key=key, run_id=run_id,
                         sample={k: str(v) for k, v in sample.items() if v}))
    if raw not in {u["name"] for u in rep.unmatched}:
        rep.unmatched.append({"name": raw})


def import_contacts(db: Session, user, rows: list[dict], mapping: dict, source: str, run_id=None) -> Report:
    rep = Report()
    idx = customer_index(db)
    touched: dict[int, Customer] = {}

    def g(row, f):
        col = mapping.get(f)
        return _text(row.get(col)) if col else None

    for n, row in enumerate(rows, start=2):
        company = g(row, "company")
        email, name = g(row, "email"), g(row, "name")
        if not company:
            if any(_text(v) for v in row.values()):
                rep.errors.append({"row": n, "error": "no company"})
            continue
        if not (email or name):
            rep.errors.append({"row": n, "error": "no name or email"})
            continue
        cust = idx.get(normalize_name(company))
        if cust is None:
            _unmatched(db, rep, "contacts", company, normalize_name(company), row, run_id)
            continue
        touched[cust.id] = cust
        existing = None
        # Query rather than cust.contacts: the relationship may be cached from before earlier rows.
        for c in db.scalars(select(Contact).where(Contact.customer_id == cust.id)):
            if (email and (c.email or "").lower() == email.lower()) or (not email and c.name == name):
                existing = c
                break
        if existing is None:
            c = Contact(customer_id=cust.id, name=name, email=email, title=g(row, "title"),
                        phone=g(row, "phone"), role="user", source=source, freshdesk_contact=True)
            db.add(c)
            db.flush()
            records.get_state(db, "contact", c.id, "record", create=True).source = source
            records.audit(db, user, "import_create", "contact", c.id, None, {"email": email, "name": name})
            rep.adds.append({"entity": "contact", "key": email or name, "customer": cust.name})
        else:
            existing.freshdesk_contact = True
            for f in ("title", "phone", "name"):
                new = g(row, f)
                if new and not getattr(existing, f):
                    setattr(existing, f, new)
                    rep.changes.append({"entity": "contact", "key": email or name, "field": f,
                                        "old": None, "new": new})
    db.flush()
    for cust in touched.values():
        fd = _fd(db, cust)
        fd.contact_count = sum(1 for c in db.scalars(select(Contact).where(
            Contact.customer_id == cust.id, Contact.freshdesk_contact.is_(True))))
    return rep


def import_agents(db: Session, user, rows: list[dict], mapping: dict, source: str, run_id=None) -> Report:
    rep = Report()
    idx = customer_index(db)
    for n, row in enumerate(rows, start=2):
        col = mapping.get("company")
        company = _text(row.get(col)) if col else None
        if not company:
            if any(_text(v) for v in row.values()):
                rep.errors.append({"row": n, "error": "no company"})
            continue
        cust = idx.get(normalize_name(company))
        if cust is None:
            _unmatched(db, rep, "agents", company, normalize_name(company), row, run_id)
            continue
        fd = _fd(db, cust)
        if fd.has_agent_access is not True:
            rep.changes.append({"entity": "freshdesk", "key": cust.name, "field": "has_agent_access",
                                "old": records.ser(fd.has_agent_access), "new": "True"})
            fd.has_agent_access = True
            records.audit(db, user, "import_update", "customer", cust.id, None, {"has_agent_access": True}, source)
    db.flush()
    return rep


RUNNERS = {"projects": import_projects, "contacts": import_contacts, "agents": import_agents}
