"""Admin-editable settings. Everything Tim has not decided stays empty."""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.models import Setting

# (key, label, default). Empty default = undecided; the app never invents a value.
SETTING_DEFS = [
    ("freshdesk_go_live", "Freshdesk go-live date (YYYY-MM-DD)", ""),
    ("migration_complete", "Migration-completion date (YYYY-MM-DD)", ""),
    ("new_portal_url", "New portal URL", ""),
    ("new_support_email", "New support email address", ""),
    ("staleness_days", "Balance staleness limit (days)", "60"),
    ("named_accounts", "Named / large accounts: personal-conversation tier (one per line)", ""),
    ("meeting_min_value", "Meeting tier: minimum total contract value (proposed rule, not approved)", ""),
    ("renewal_window_days", "Subscribe-at-renewal: renewal within N days (proposed rule)", "180"),
    ("price_book", 'Subscription price book, JSON list: [{"name","annual_price","min_spend","max_spend","scope","sla"}]', ""),
    ("next_year_rate", "Next-year hourly rate", ""),
    ("legacy_po_allowed", "Legacy PO may run to exhaustion (yes / no; empty = policy (confirm))", ""),
    ("legacy_po_rate", "Legacy PO rate", ""),
    ("balance_credit_on", "Balance credit applies to subscription (yes / no)", "no"),
    ("balance_credit_pct", "Balance credit percentage", ""),
    ("incentive_on", "Early-conversion incentive on (yes / no)", "no"),
    ("incentive_terms", "Incentive terms", ""),
    ("incentive_amount", "Incentive amount", ""),
    ("incentive_expiry", "Incentive expiry date (YYYY-MM-DD)", ""),
]
DEFAULTS = {k: d for k, _, d in SETTING_DEFS}


def get(db: Session, key: str) -> str:
    row = db.get(Setting, key)
    if row is None or row.value is None:
        return DEFAULTS.get(key, "")
    return row.value


def put(db: Session, key: str, value: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def get_date(db: Session, key: str) -> dt.date | None:
    v = get(db, key).strip()
    try:
        return dt.date.fromisoformat(v) if v else None
    except ValueError:
        return None


def get_int(db: Session, key: str, default: int) -> int:
    try:
        return int(get(db, key).strip())
    except ValueError:
        return default


def named_accounts(db: Session) -> list[str]:
    return [ln.strip() for ln in get(db, "named_accounts").splitlines() if ln.strip()]


def dates_set(db: Session) -> bool:
    """Spec section 5: no communication may be marked sent until both dates are set."""
    return get_date(db, "freshdesk_go_live") is not None and get_date(db, "migration_complete") is not None
