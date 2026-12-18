import datetime as dt
from decimal import Decimal

from app.models import Contact, Customer, User, Agreement
from app.services import access, records, triage
from app.services.gates import (Snapshot, can_mark_sent, check_outcome, check_stage, closeout_complete,
                                CLOSEOUT_ITEMS)
from app.services.queries import build_snapshot, portfolio_rows, unverified_fields, vset_for


def validated_snapshot(**over):
    s = Snapshot(scope="in", active_flag_verified=True, user_contact_verified=True,
                 commercial_contact_verified=True, rep_verified=True, pm_verified=True)
    for k, v in over.items():
        setattr(s, k, v)
    return s


def test_cannot_validate_with_undecided_scope_or_unverified_fields():
    m = check_stage(Snapshot(), "validated")
    assert any("scope" in x for x in m) and any("PM" in x for x in m) and len(m) == 6
    assert check_stage(validated_snapshot(), "validated") == []


def test_stages_are_cumulative():
    s = validated_snapshot()
    m = check_stage(s, "plan_drafted")
    assert any("Triaged" in x for x in m) and any("Plan drafted" in x for x in m)
    s2 = validated_snapshot(tier="meeting", path="convert_project", triage_confirmed=True, has_plan=True)
    assert check_stage(s2, "plan_drafted") == []


def test_triage_requires_person_confirmation():
    s = validated_snapshot(tier="meeting", path="convert_project", triage_confirmed=False)
    assert any("confirmed" in x for x in check_stage(s, "triaged"))


def test_hold_blocks_outreach():
    s = validated_snapshot(tier="meeting", path="x", triage_confirmed=True, has_plan=True, has_approved_plan=True,
                           sales_briefed=True, has_sent_communication=True, hold=True)
    assert any("hold" in x for x in check_stage(s, "outreach_sent"))
    s.hold = False
    assert check_stage(s, "outreach_sent") == []


def test_in_discussion_needs_next_step_and_due():
    s = validated_snapshot(tier="meeting", path="x", triage_confirmed=True, has_plan=True, has_approved_plan=True,
                           sales_briefed=True, has_logged_conversation=True, has_reply_or_meeting=True)
    assert any("next step" in x for x in check_stage(s, "in_discussion"))
    s.next_step, s.next_step_due = "Send quote", dt.date(2027, 1, 5)
    assert check_stage(s, "in_discussion") == []


def test_outcome_requirements():
    s = Snapshot()
    assert len(check_outcome("converted", {}, s)) == 4
    ok = {"subscription_type": "Plus", "start_date": "2027-01-01", "annual_value": "30000", "doc_ref": "Q-1"}
    assert check_outcome("converted", ok, s) == []
    assert any("disposition" in x for x in check_outcome("converted", ok, Snapshot(projects_without_disposition=2)))
    assert check_outcome("legacy_po", {"expected_exhaustion": "2027-03-01", "recontact_date": "2027-02-15"},
                         Snapshot(projects_without_disposition=2)) == []
    assert check_outcome("referred_mssp", {}, s) == ["handoff owner is required"]
    assert any("checklist" in x for x in
               check_outcome("closed_out", {"reason": "obsolete"}, Snapshot(projects_closeout_incomplete=1)))


def test_closeout_checklist():
    assert not closeout_complete({})
    assert closeout_complete({k: {"done": True} for k, _ in CLOSEOUT_ITEMS})


def test_sending_blocked_until_both_dates_set():
    assert not can_mark_sent(True, False) and not can_mark_sent(False, True) and can_mark_sent(True, True)


def test_triage_suggestions():
    assert triage.suggest_tier("nvidia", {"nvidia"}, None, None)[0] == "personal"
    assert triage.suggest_tier("x", set(), Decimal("90000"), Decimal("50000"))[0] == "meeting"
    assert triage.suggest_tier("x", set(), Decimal("10"), None)[0] == "standard_email"
    today = dt.date(2026, 12, 18)
    assert triage.suggest_path(dt.date(2027, 2, 1), 1, True, today)[0] == "subscribe_at_renewal"
    assert triage.suggest_path(None, 2, True, today)[0] == "convert_project"
    assert triage.suggest_path(None, 0, False, today)[0] == "close_out"
    assert triage.suggest_path(None, 0, True, today)[0] is None


def _customer(db, name, rep=None, pm=None):
    c = Customer(name=name, name_key=name.lower(), sales_rep=rep, pm=pm, aliases=[], flags=[])
    db.add(c)
    db.commit()
    return c


def test_sales_role_sees_only_own_accounts(db, admin):
    _customer(db, "Mine", rep="Sam Seller")
    _customer(db, "Mine as PM", pm="sam seller")
    _customer(db, "Theirs", rep="Other Rep")
    sam = User(email="s@example.test", display_name="Sam Seller", role="sales")
    db.add(sam)
    db.commit()
    assert sorted(r["name"] for r in portfolio_rows(db, sam, {})) == ["Mine", "Mine as PM"]
    sam.sees_all = True  # admin widens it
    assert len(portfolio_rows(db, sam, {})) == 3
    assert len(portfolio_rows(db, admin, {})) == 3
    theirs = db.query(Customer).filter_by(name="Theirs").one()
    sam.sees_all = False
    assert not access.can_view_customer(sam, theirs)


def test_sales_user_without_display_name_sees_nothing(db):
    _customer(db, "A", rep="x")
    u = User(email="n@example.test", display_name="", role="sales")
    db.add(u)
    db.commit()
    assert portfolio_rows(db, u, {}) == []


def test_viewer_has_no_financials_editor_does():
    assert not access.can_see_financials(User(role="viewer"))
    assert access.can_see_financials(User(role="editor")) and access.can_see_financials(User(role="sales"))
    assert access.can_edit_migration(User(role="viewer", can_edit_migration=True))
    assert not access.is_editor(User(role="sales"))


def test_verification_lifecycle_and_snapshot(db, admin):
    c = _customer(db, "Acme", rep="Rae", pm="Pat")
    a = Agreement(customer_id=c.id, remaining_balance=Decimal("100"))
    k = Contact(customer_id=c.id, name="Jo", role="user")
    db.add_all([a, k])
    db.commit()
    vs = vset_for(db, c)
    labels = [u[3] for u in unverified_fields(c, vs)]
    assert "Sales rep" in labels and "PO balance (agreement %d)" % a.id in labels

    records.verify_field(db, admin, "customer", c, "sales_rep")
    records.verify_field(db, admin, "agreement", a, "remaining_balance")
    db.commit()
    snap = build_snapshot(db, c)
    assert snap.rep_verified and not snap.pm_verified and not snap.user_contact_verified

    # Editing a verified value by hand drops verification and says so in the audit log.
    records.set_field(db, admin, "agreement", a, "remaining_balance", "250", "manual: test")
    db.commit()
    assert not records.is_verified(db, "agreement", a.id, "remaining_balance")
    from app.models import AuditLog
    assert db.query(AuditLog).filter_by(action="verify").count() == 2
    assert db.query(AuditLog).filter_by(action="set_field").count() == 1
