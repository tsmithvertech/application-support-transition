"""Stage gates and outcome requirements (spec section 9). Pure: no database access."""
from __future__ import annotations

from dataclasses import dataclass

STAGES = [
    ("not_started", "Not started"),
    ("validated", "Validated"),
    ("triaged", "Triaged"),
    ("plan_drafted", "Plan drafted"),
    ("plan_approved", "Plan approved"),
    ("sales_briefed", "Sales briefed"),
    ("outreach_sent", "Outreach sent"),
    ("in_discussion", "In discussion"),
]
STAGE_KEYS = [k for k, _ in STAGES]
STAGE_LABELS = dict(STAGES)

CLOSEOUT_ITEMS = [
    ("disposition", "Disposition recorded"),
    ("customer_told", "Customer told in writing what replaces this project"),
    ("balance_settled", "Remaining PO balance settled: used, credited or released"),
    ("netsuite_closed", "NetSuite project closed (date entered by the person who closed it)"),
    ("contacts_migrated", "Freshdesk contacts migrated to the new portal or removed"),
    ("agent_access_removed", "Customer agent access removed, where it existed"),
    ("portal_retired", "Old portal URL and support email address redirected or retired"),
]

OUTCOMES = {
    "converted": ("Converted", ["subscription_type", "start_date", "annual_value", "doc_ref"]),
    "legacy_po": ("Running out legacy PO", ["expected_exhaustion", "recontact_date"]),
    "referred_mssp": ("Referred to OT MSSP", ["handoff_owner"]),
    "closed_out": ("Closed out", ["reason"]),
}


@dataclass
class Snapshot:
    scope: str = "undecided"
    active_flag_verified: bool = False
    user_contact_verified: bool = False
    commercial_contact_verified: bool = False
    rep_verified: bool = False
    pm_verified: bool = False
    tier: str | None = None
    path: str | None = None
    triage_confirmed: bool = False
    has_plan: bool = False
    has_approved_plan: bool = False
    sales_briefed: bool = False
    hold: bool = False
    has_sent_communication: bool = False
    has_logged_conversation: bool = False
    has_reply_or_meeting: bool = False
    next_step: str | None = None
    next_step_due: object | None = None
    projects_without_disposition: int = 0
    projects_closeout_incomplete: int = 0


def _stage_missing(s: Snapshot, stage: str) -> list[str]:
    m: list[str] = []
    if stage == "validated":
        if s.scope == "undecided":
            m.append("scope is not decided")
        if not s.active_flag_verified:
            m.append("active-agreement flag is not verified")
        if not s.user_contact_verified:
            m.append("no verified user contact")
        if not s.commercial_contact_verified:
            m.append("no verified commercial contact")
        if not s.rep_verified:
            m.append("sales rep is not verified")
        if not s.pm_verified:
            m.append("PM is not verified")
    elif stage == "triaged":
        if not (s.tier and s.path and s.triage_confirmed):
            m.append("tier and path must be set and confirmed by a person")
    elif stage == "plan_drafted":
        if not s.has_plan:
            m.append("no plan version exists")
    elif stage == "plan_approved":
        if not s.has_approved_plan:
            m.append("no plan has been approved")
    elif stage == "sales_briefed":
        if not s.sales_briefed:
            m.append("rep or PM has not acknowledged the brief")
    elif stage == "outreach_sent":
        if s.hold:
            m.append("customer is on hold")
        if not (s.has_sent_communication or s.has_logged_conversation):
            m.append("no communication marked sent and no conversation logged")
    elif stage == "in_discussion":
        if s.hold:
            m.append("customer is on hold")
        if not s.has_reply_or_meeting:
            m.append("no reply or meeting logged")
        if not s.next_step or not s.next_step_due:
            m.append("next step and due date are required")
    return m


def check_stage(s: Snapshot, target: str) -> list[str]:
    """Everything missing to enter `target`. Stages are sequential, so earlier gates count too."""
    idx = STAGE_KEYS.index(target)
    out: list[str] = []
    for st in STAGE_KEYS[1 : idx + 1]:
        out += [f"{STAGE_LABELS[st]}: {msg}" for msg in _stage_missing(s, st)]
    return out


def check_outcome(outcome: str, data: dict, s: Snapshot) -> list[str]:
    if outcome not in OUTCOMES:
        return [f"unknown outcome {outcome!r}"]
    _, required = OUTCOMES[outcome]
    m = [f"{f.replace('_', ' ')} is required" for f in required if not str(data.get(f) or "").strip()]
    if outcome != "legacy_po" and s.projects_without_disposition:
        m.append(f"{s.projects_without_disposition} project(s) have no recorded disposition")
    if outcome == "closed_out" and s.projects_closeout_incomplete:
        m.append(f"closeout checklist incomplete on {s.projects_closeout_incomplete} project(s)")
    return m


def closeout_complete(closeout: dict | None) -> bool:
    c = closeout or {}
    return all((c.get(k) or {}).get("done") for k, _ in CLOSEOUT_ITEMS)


def can_mark_sent(go_live_set: bool, migration_complete_set: bool) -> bool:
    """No customer communication may be marked sent until both dates are set."""
    return go_live_set and migration_complete_set
