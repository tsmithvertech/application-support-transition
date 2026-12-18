import datetime as dt
from decimal import Decimal

from sqlalchemy import select

from app.models import Conflict, Contact, Customer, FreshdeskStatus, Project, Unmatched
from app.services import importers, records
from app.services.importers import normalize_name

TODAY = dt.date(2026, 12, 18)
MAP = {"project_number": "Project", "customer": "Customer", "name": "Name", "type": "Type",
       "department": "Dept", "status": "Status", "end_date": "End", "contract_value": "Value",
       "pm": "PM", "rep": "Rep"}


def row(num, cust, **kw):
    base = {"Project": num, "Customer": cust, "Name": f"Project {num}", "Type": "Support", "Dept": "Svc",
            "Status": "In Progress", "End": "2027-06-30", "Value": "$10,000.00", "PM": "Pat", "Rep": "Rae"}
    base.update(kw)
    return base


def run(db, admin, rows, source="projects: a.xlsx 2026-12-18"):
    rep = importers.import_projects(db, admin, rows, MAP, source, today=TODAY)
    db.commit()
    return rep


def test_normalize_name():
    assert normalize_name("Acme, Inc.") == normalize_name("ACME INC") == normalize_name("acme")
    assert normalize_name("Smith & Sons LLC") == normalize_name("Smith and Sons")
    assert normalize_name("Acme Corp Inc") == "acme"


def test_projects_roll_up_to_customers(db, admin):
    rep = run(db, admin, [row("P1", "Acme Inc"), row("P2", "ACME, Inc."), row("P3", "Globex")])
    assert len(db.scalars(select(Customer)).all()) == 2
    acme = db.scalar(select(Customer).where(Customer.name_key == "acme"))
    assert len(acme.projects) == 2
    assert acme.scope == "undecided"
    assert "name_appears_two_ways" in acme.flags
    assert rep.counts()["added"] == 5  # 2 customers + 3 projects


def test_known_data_flags(db, admin):
    run(db, admin, [
        row("P1", "Acme", End="2026-01-31"),             # ended, still in progress
        row("P2", "Acme", Rep="Sam", Dept="Eng"),        # different rep and department
        row("P3", "Acme", PM="", Type="", Value=""),     # missing PM, type, value
    ])
    acme = db.scalar(select(Customer))
    p = {x.project_number: x for x in acme.projects}
    assert "end_date_passed_still_in_progress" in p["P1"].flags
    assert {"missing_pm", "missing_type", "missing_contract_value"} <= set(p["P3"].flags)
    assert {"mixed_reps", "mixed_departments", "project_data_issues"} <= set(acme.flags)


def test_development_only_customer_imported_out_of_scope(db, admin):
    run(db, admin, [row("P1", "DevCo", Type="Development"), row("P2", "DevCo", Type="Software Development")])
    c = db.scalar(select(Customer))
    assert c.scope == "out" and "development" in c.scope_reason.lower()
    assert "development_only" in c.flags


def test_dry_run_rolls_back(db, admin):
    importers.import_projects(db, admin, [row("P1", "Acme")], MAP, "projects: a", today=TODAY)
    db.rollback()
    assert db.scalars(select(Customer)).all() == []


def test_reimport_updates_unverified_but_never_verified_fields(db, admin):
    run(db, admin, [row("P1", "Acme", Rep="Rae")])
    acme = db.scalar(select(Customer))
    assert acme.sales_rep == "Rae"
    assert not records.is_verified(db, "customer", acme.id, "sales_rep")

    # Unverified value from the same kind of source is simply refreshed.
    run(db, admin, [row("P1", "Acme", Rep="Rae2")], source="projects: b.xlsx 2026-12-19")
    db.refresh(acme)
    assert acme.sales_rep == "Rae2"

    # Verify it; a re-import must now keep it and record a conflict.
    records.verify_field(db, admin, "customer", acme, "sales_rep")
    db.commit()
    rep = run(db, admin, [row("P1", "Acme", Rep="Other")], source="projects: c.xlsx 2026-12-20")
    db.refresh(acme)
    assert acme.sales_rep == "Rae2"
    assert records.is_verified(db, "customer", acme.id, "sales_rep")
    conflicts = db.scalars(select(Conflict)).all()
    assert len(conflicts) == 1 and {conflicts[0].value_a, conflicts[0].value_b} == {"Rae2", "Other"}
    assert rep.counts()["conflicts"] == 1

    # Same disagreement again does not pile up duplicate conflicts.
    run(db, admin, [row("P1", "Acme", Rep="Other")], source="projects: d.xlsx 2026-12-21")
    assert len(db.scalars(select(Conflict)).all()) == 1


def test_resolving_conflict_sets_value_and_verifies(db, admin):
    run(db, admin, [row("P1", "Acme", Rep="Rae")])
    acme = db.scalar(select(Customer))
    records.verify_field(db, admin, "customer", acme, "sales_rep")
    run(db, admin, [row("P1", "Acme", Rep="Other")], source="projects: c.xlsx 2026-12-20")
    c = db.scalar(select(Conflict))
    records.resolve_conflict(db, admin, c, "b")
    db.commit()
    db.refresh(acme)
    assert acme.sales_rep == "Other" and records.is_verified(db, "customer", acme.id, "sales_rep")


def test_rep_disagreement_inside_one_file_is_a_conflict(db, admin):
    run(db, admin, [row("P1", "Acme", Rep="Rae"), row("P2", "Acme", Rep="Sam"), row("P3", "Acme", Rep="Rae")])
    acme = db.scalar(select(Customer))
    assert acme.sales_rep == "Rae"  # most common
    assert len(db.scalars(select(Conflict)).all()) == 1


def test_missing_key_columns_are_errors_not_crashes(db, admin):
    rep = run(db, admin, [row("", "Acme"), row("P1", ""), row("P2", "Acme"), row("P2", "Acme")])
    assert len(rep.errors) == 3
    assert len(db.scalars(select(Project)).all()) == 1


def test_project_change_is_reported_field_by_field(db, admin):
    run(db, admin, [row("P1", "Acme", Value="100")])
    rep = run(db, admin, [row("P1", "Acme", Value="250", Status="Closed")])
    fields = {c["field"]: (c["old"], c["new"]) for c in rep.changes}
    assert fields["contract_value"] == ("100.00", "250") or fields["contract_value"][1] == "250"
    assert fields["status"] == ("In Progress", "Closed")
    assert db.scalar(select(Project)).contract_value == Decimal("250")


CMAP = {"company": "Company", "name": "Name", "email": "Email", "title": "Title"}


def test_contacts_match_on_normalized_name_and_unmatched_go_to_queue(db, admin):
    run(db, admin, [row("P1", "Acme Inc")])
    rows = [
        {"Company": "ACME", "Name": "Jo", "Email": "jo@acme.test", "Title": "Eng"},
        {"Company": "Acme, Inc.", "Name": "Al", "Email": "al@acme.test", "Title": ""},
        {"Company": "Mystery Co", "Name": "Zed", "Email": "z@m.test", "Title": ""},
    ]
    rep = importers.import_contacts(db, admin, rows, CMAP, "contacts: f.csv", run_id=None)
    db.commit()
    assert len(db.scalars(select(Contact)).all()) == 2
    assert db.scalar(select(FreshdeskStatus)).contact_count == 2
    um = db.scalars(select(Unmatched)).all()
    assert [u.raw_name for u in um] == ["Mystery Co"]
    assert rep.counts()["unmatched"] == 1
    # nothing auto-created from an unmatched name
    assert db.scalar(select(Customer).where(Customer.name_key == "mystery")) is None
    # imported contacts start unverified
    c = db.scalars(select(Contact)).first()
    assert not records.is_verified(db, "contact", c.id, "record")


def test_contact_reimport_does_not_duplicate_and_alias_resolves(db, admin):
    run(db, admin, [row("P1", "Acme")])
    rows = [{"Company": "Acme", "Name": "Jo", "Email": "jo@acme.test", "Title": ""}]
    importers.import_contacts(db, admin, rows, CMAP, "contacts: f.csv")
    importers.import_contacts(db, admin, rows, CMAP, "contacts: f.csv")
    db.commit()
    assert len(db.scalars(select(Contact)).all()) == 1

    acme = db.scalar(select(Customer))
    acme.aliases = ["Acme Industrial Holdings"]
    db.commit()
    rows2 = [{"Company": "Acme Industrial Holdings", "Name": "Kay", "Email": "k@acme.test", "Title": ""}]
    importers.import_contacts(db, admin, rows2, CMAP, "contacts: g.csv")
    db.commit()
    assert len(db.scalars(select(Contact)).all()) == 2


def test_agents_set_agent_access(db, admin):
    run(db, admin, [row("P1", "Acme")])
    importers.import_agents(db, admin, [{"Company": "Acme", "Email": "a@acme.test"}],
                            {"company": "Company", "email": "Email"}, "agents: a.csv")
    db.commit()
    assert db.scalar(select(FreshdeskStatus)).has_agent_access is True


def test_guess_mapping():
    m = importers.guess_mapping(["Project Number", "Customer Name", "Project Manager", "Sales Rep", "Status"],
                                importers.PROJECT_TARGETS)
    assert m["project_number"] == "Project Number" and m["customer"] == "Customer Name"
    assert m["pm"] == "Project Manager" and m["rep"] == "Sales Rep" and m["status"] == "Status"
