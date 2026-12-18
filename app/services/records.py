"""Field writes with audit, per-field verification and kept-not-resolved conflicts."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation

from sqlalchemy import Boolean, Date, Integer, Numeric, select
from sqlalchemy.orm import Session

from app.models import ENTITIES, AuditLog, Conflict, FieldState, User, now


def ser(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def audit(db: Session, user: User | None, action: str, entity_type=None, entity_id=None,
          before=None, after=None, note=None) -> None:
    db.add(AuditLog(
        user_id=user.id if user else None, action=action, entity_type=entity_type,
        entity_id=entity_id, before=before, after=after, note=note,
    ))


def coerce(model, field: str, raw):
    """Turn form/import text into the column's Python type. Empty means None."""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return None
    t = model.__table__.c[field].type
    if isinstance(t, Boolean):
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("1", "true", "yes", "y", "on")
    if isinstance(t, Date):
        if isinstance(raw, dt.datetime):
            return raw.date()
        if isinstance(raw, dt.date):
            return raw
        return dt.date.fromisoformat(str(raw).strip()[:10])
    if isinstance(t, Numeric):
        try:
            return Decimal(str(raw).replace("$", "").replace(",", "").strip())
        except InvalidOperation as e:
            raise ValueError(f"{field}: not a number: {raw!r}") from e
    if isinstance(t, Integer):
        return int(float(str(raw).strip()))
    return str(raw).strip()


def get_state(db: Session, et: str, eid: int, field: str, create=False) -> FieldState | None:
    st = db.scalar(select(FieldState).where(
        FieldState.entity_type == et, FieldState.entity_id == eid, FieldState.field == field))
    if st is None and create:
        st = FieldState(entity_type=et, entity_id=eid, field=field, verified=False)
        db.add(st)
    return st


def is_verified(db: Session, et: str, eid: int, field: str) -> bool:
    st = get_state(db, et, eid, field)
    return bool(st and st.verified)


def update_obj(db: Session, user, et: str, obj, changes: dict, action="update", note=None) -> bool:
    """Plain (untracked) field update with before/after audit. Returns True if anything changed."""
    model = ENTITIES[et]
    before, after = {}, {}
    for f, raw in changes.items():
        new = coerce(model, f, raw)
        old = getattr(obj, f)
        if old != new:
            before[f], after[f] = ser(old), ser(new)
            setattr(obj, f, new)
    if after or action != "update":
        db.flush()
        audit(db, user, action, et, obj.id, before, after, note)
    return bool(after)


def set_field(db: Session, user, et: str, obj, field: str, value, source: str, verify=False) -> None:
    """Write a verification-tracked field. A manual write is unverified unless verify=True."""
    model = ENTITIES[et]
    new = coerce(model, field, value)
    old = getattr(obj, field)
    setattr(obj, field, new)
    db.flush()
    st = get_state(db, et, obj.id, field, create=True)
    st.source = source
    st.verified = bool(verify)
    st.verified_by_id = user.id if (verify and user) else None
    st.verified_at = now() if verify else None
    audit(db, user, "set_field", et, obj.id, {field: ser(old)}, {field: ser(new), "verified": bool(verify)})


def verify_field(db: Session, user, et: str, obj, field: str) -> None:
    st = get_state(db, et, obj.id, field, create=True)
    before = {"verified": bool(st.verified)}
    st.verified = True
    st.verified_by_id = user.id
    st.verified_at = now()
    audit(db, user, "verify", et, obj.id, before, {"field": field, "verified": True})


def source_kind(source: str | None) -> str:
    return (source or "").split(":", 1)[0]


def add_conflict(db: Session, et: str, obj, field: str, val_a, src_a, val_b, src_b, customer_id=None) -> bool:
    """Record two disagreeing values. Skips if the same open conflict already exists."""
    a, b = ser(val_a), ser(val_b)
    a, b = (None if a is None else str(a)), (None if b is None else str(b))
    existing = db.scalars(select(Conflict).where(
        Conflict.entity_type == et, Conflict.entity_id == obj.id,
        Conflict.field == field, Conflict.resolved_at.is_(None))).all()
    for c in existing:
        if {c.value_a, c.value_b} == {a, b}:
            return False
    db.add(Conflict(entity_type=et, entity_id=obj.id, customer_id=customer_id, field=field,
                    value_a=a, source_a=src_a, value_b=b, source_b=src_b))
    return True


def record_incoming(db: Session, user, et: str, obj, field: str, new_raw, source: str,
                    customer_id=None) -> str:
    """Apply an imported value to a tracked field.

    Returns 'same', 'set', 'refreshed' or 'conflict'. A verified value is never overwritten;
    a value from a different kind of source than the stored one becomes a conflict.
    """
    model = ENTITIES[et]
    new = coerce(model, field, new_raw)
    if new is None:
        return "same"
    old = getattr(obj, field)
    if old is not None and old == new:
        return "same"
    st = get_state(db, et, obj.id, field)
    if old is None:
        set_field(db, user, et, obj, field, new, source, verify=False)
        return "set"
    if st and st.verified:
        add_conflict(db, et, obj, field, old, st.source, new, source, customer_id)
        return "conflict"
    if st and source_kind(st.source) != source_kind(source):
        add_conflict(db, et, obj, field, old, st.source, new, source, customer_id)
        return "conflict"
    set_field(db, user, et, obj, field, new, source, verify=False)
    return "refreshed"


def resolve_conflict(db: Session, user, conflict: Conflict, choice: str) -> None:
    if choice not in ("a", "b"):
        raise ValueError("choice must be 'a' or 'b'")
    value = conflict.value_a if choice == "a" else conflict.value_b
    source = conflict.source_a if choice == "a" else conflict.source_b
    obj = db.get(ENTITIES[conflict.entity_type], conflict.entity_id)
    set_field(db, user, conflict.entity_type, obj, conflict.field, value, source, verify=True)
    conflict.resolved_at = now()
    conflict.resolved_by_id = user.id
    audit(db, user, "resolve_conflict", conflict.entity_type, conflict.entity_id,
          {"a": conflict.value_a, "b": conflict.value_b}, {"chosen": value})
