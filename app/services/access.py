"""Role rules. Sales sees only its own accounts unless an admin widens it."""
from sqlalchemy import false, func, or_

from app.models import Customer, User


def is_editor(u: User) -> bool:
    return u.role in ("admin", "editor")


def can_log_activity(u: User) -> bool:
    return u.role in ("admin", "editor", "sales")


def can_edit_migration(u: User) -> bool:
    return is_editor(u) or u.can_edit_migration


def can_see_financials(u: User) -> bool:
    # Sales only ever reaches its own accounts, so "own accounts only" is enforced by visibility.
    return u.role in ("admin", "editor", "sales")


def can_view_customer(u: User, c: Customer) -> bool:
    if u.role != "sales" or u.sees_all:
        return True
    n = (u.display_name or "").strip().lower()
    return bool(n) and n in {(c.sales_rep or "").strip().lower(), (c.pm or "").strip().lower()}


def visible_clause(u: User):
    """SQLAlchemy clause limiting Customer rows for this user, or None for no limit."""
    if u.role != "sales" or u.sees_all:
        return None
    n = (u.display_name or "").strip().lower()
    if not n:
        return false()
    return or_(func.lower(Customer.sales_rep) == n, func.lower(Customer.pm) == n)
