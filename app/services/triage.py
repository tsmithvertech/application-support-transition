"""Triage suggestions. Rules are proposed, not approved: a person confirms or overrides."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

TIERS = {"personal": "Personal conversation", "meeting": "Meeting", "standard_email": "Standard email"}
PATHS = {
    "subscribe_at_renewal": "Subscribe at renewal",
    "convert_project": "Convert the open project",
    "run_out_po": "Run out the legacy PO",
    "refer_mssp": "Refer to OT MSSP",
    "close_out": "Close out",
    "fixed_fee_stopgap": "Fixed-fee stopgap (exception)",
}


def suggest_tier(name_key: str, named_keys: set[str], total_value: Decimal | None,
                 meeting_min: Decimal | None) -> tuple[str, str]:
    if name_key in named_keys:
        return "personal", "on the named-accounts list"
    if meeting_min is not None and total_value is not None and total_value >= meeting_min:
        return "meeting", f"total contract value {total_value} is at or above {meeting_min}"
    return "standard_email", "default for everyone else"


def suggest_path(earliest_renewal: dt.date | None, open_projects: int, has_active_agreement: bool,
                 today: dt.date, window_days: int = 180) -> tuple[str | None, str]:
    if earliest_renewal and today <= earliest_renewal <= today + dt.timedelta(days=window_days):
        return "subscribe_at_renewal", f"renewal on {earliest_renewal.isoformat()}"
    if open_projects:
        return "convert_project", f"{open_projects} open project(s), no renewal coming"
    if not has_active_agreement:
        return "close_out", "no open project and no active agreement"
    return None, "no rule matched; choose a path"
