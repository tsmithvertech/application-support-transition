"""Command line: create the first admin and load fictional seed data.

    python -m app.cli create-admin you@example.com "Your Name"
    python -m app.cli seed
"""
import datetime as dt
import sys

from sqlalchemy import select

from app import models  # noqa: F401
from app.db import Base, SessionLocal, engine
from app.models import (Agreement, Contact, Customer, FreshdeskStatus, Project, User)
from app.security import new_token
from app.services import records
from app.services.importers import normalize_name


def _setup_link(db, user: User) -> str:
    token, h = new_token()
    user.invite_hash, user.invite_expires = h, dt.datetime.utcnow() + dt.timedelta(days=3)
    return f"/set-password/{token}"


def create_admin(email: str, name: str) -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.email == email.lower()))
        if u is None:
            u = User(email=email.lower(), display_name=name, role="admin")
            db.add(u)
            db.flush()
        link = _setup_link(db, u)
        records.audit(db, None, "cli_create_admin", "user", u.id)
        db.commit()
    print(f"Open <app base URL>{link} to set the password (valid 3 days).")


FICTIONAL = [
    ("Northwind Robotics", "Sam Seller", "Pat Manager", [("NW-1001", "Line support", "Support"), ("NW-1002", "Vision upgrade", "Support")]),
    ("Contoso Foods", "Rae Rep", "Pat Manager", [("CF-2001", "Packaging line T&M", "Support")]),
    ("Fabrikam Water", "Sam Seller", "Lee Lead", [("FW-3001", "SCADA support", "Support"), ("FW-3002", "New plant build", "Development")]),
    ("Tailspin Dev Only", "Rae Rep", "Lee Lead", [("TD-4001", "Custom build", "Development")]),
]


def seed() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.scalar(select(Customer)):
            print("Database already has customers; seed skipped.")
            return
        for name, rep, pm, projects in FICTIONAL:
            c = Customer(name=name, name_key=normalize_name(name), aliases=[], flags=[])
            db.add(c)
            db.flush()
            records.set_field(db, None, "customer", c, "sales_rep", rep, "seed")
            records.set_field(db, None, "customer", c, "pm", pm, "seed")
            for num, pname, typ in projects:
                db.add(Project(project_number=num, name=pname, customer_id=c.id, type=typ, status="In Progress",
                               end_date=dt.date(2027, 6, 30), contract_value=50000, pm=pm, rep=rep,
                               closeout={}, flags=[]))
            if typ == "Development" and len(projects) == 1:
                c.scope, c.scope_reason = "out", "Only development-type projects"
            a = Agreement(customer_id=c.id, po_number=f"PO-{projects[0][0]}", value=50000)
            db.add(a)
            db.flush()
            records.set_field(db, None, "agreement", a, "remaining_balance", 12000, "seed")
            records.set_field(db, None, "agreement", a, "hourly_rate", 150, "seed")
            k = Contact(customer_id=c.id, name="Taylor Example", email=f"taylor@{normalize_name(name).replace(' ', '')}.example",
                        role="user", source="seed")
            db.add(k)
            db.flush()
            records.get_state(db, "contact", k.id, "record", create=True).source = "seed"
            db.add(FreshdeskStatus(customer_id=c.id, contact_count=1, portal_type="shared"))
        for email, name, role in [("editor@example.test", "Edie Editor", "editor"),
                                  ("sales@example.test", "Sam Seller", "sales"),
                                  ("it@example.test", "Ira IT", "viewer")]:
            u = User(email=email, display_name=name, role=role, can_edit_migration=(role == "viewer"))
            db.add(u)
            db.flush()
            print(f"{role:7} {email}: <app base URL>{_setup_link(db, u)}")
        db.commit()
    print("Seeded fictional data. Create your admin with: python -m app.cli create-admin EMAIL NAME")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["create-admin"] and len(args) == 3:
        create_admin(args[1], args[2])
    elif args[:1] == ["seed"]:
        seed()
    else:
        print(__doc__)
        sys.exit(1)
