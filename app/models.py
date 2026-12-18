from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

Money = Numeric(14, 2)


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    display_name: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # admin|editor|sales|viewer
    sees_all: Mapped[bool] = mapped_column(Boolean, default=False)  # admin widens the sales role
    can_edit_migration: Mapped[bool] = mapped_column(Boolean, default=False)  # Matt Buchan
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    pw_hash: Mapped[str | None] = mapped_column(String(255))
    invite_hash: Mapped[str | None] = mapped_column(String(64))
    invite_expires: Mapped[dt.datetime | None] = mapped_column(DateTime)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    scope: Mapped[str] = mapped_column(String(12), default="undecided")  # in|out|undecided
    scope_reason: Mapped[str | None] = mapped_column(Text)
    tier: Mapped[str | None] = mapped_column(String(20))  # personal|meeting|standard_email
    path: Mapped[str | None] = mapped_column(String(30))
    triage_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    triage_note: Mapped[str | None] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(String(20), default="not_started")
    outcome: Mapped[str | None] = mapped_column(String(20))
    outcome_data: Mapped[dict] = mapped_column(JSON, default=dict)
    hold: Mapped[bool] = mapped_column(Boolean, default=False)
    hold_reason: Mapped[str | None] = mapped_column(Text)
    sales_rep: Mapped[str | None] = mapped_column(String(255))  # verification tracked
    pm: Mapped[str | None] = mapped_column(String(255))  # verification tracked
    support_owner: Mapped[str | None] = mapped_column(String(255))
    handling_level: Mapped[str] = mapped_column(String(10), default="customer")
    notes: Mapped[str | None] = mapped_column(Text)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    next_step: Mapped[str | None] = mapped_column(Text)
    next_step_owner: Mapped[str | None] = mapped_column(String(255))
    next_step_due: Mapped[dt.date | None] = mapped_column(Date)
    sales_briefed_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now, onupdate=now)

    sites: Mapped[list[Site]] = relationship(back_populates="customer", cascade="all, delete-orphan")
    projects: Mapped[list[Project]] = relationship(back_populates="customer", order_by="Project.project_number")
    agreements: Mapped[list[Agreement]] = relationship(back_populates="customer", cascade="all, delete-orphan")
    contacts: Mapped[list[Contact]] = relationship(back_populates="customer", cascade="all, delete-orphan")
    activities: Mapped[list[Activity]] = relationship(
        back_populates="customer", order_by="Activity.date.desc(), Activity.id.desc()"
    )
    plans: Mapped[list[Plan]] = relationship(back_populates="customer")
    communications: Mapped[list[Communication]] = relationship(back_populates="customer")
    freshdesk: Mapped[FreshdeskStatus | None] = relationship(back_populates="customer", uselist=False)


class Site(Base):
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    name: Mapped[str] = mapped_column(String(255))
    po: Mapped[str | None] = mapped_column(String(100))
    stage: Mapped[str | None] = mapped_column(String(20))
    customer: Mapped[Customer] = relationship(back_populates="sites")


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_number: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str | None] = mapped_column(String(500))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"))
    type: Mapped[str | None] = mapped_column(String(100))
    department: Mapped[str | None] = mapped_column(String(100))
    billing_type: Mapped[str | None] = mapped_column(String(100))  # as labeled in NetSuite
    status: Mapped[str | None] = mapped_column(String(100))
    start_date: Mapped[dt.date | None] = mapped_column(Date)
    end_date: Mapped[dt.date | None] = mapped_column(Date)
    contract_value: Mapped[Decimal | None] = mapped_column(Money)
    pm: Mapped[str | None] = mapped_column(String(255))
    rep: Mapped[str | None] = mapped_column(String(255))
    disposition: Mapped[str | None] = mapped_column(String(30))  # converted|po_exhausted|credited|cancelled
    closeout: Mapped[dict] = mapped_column(JSON, default=dict)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    customer: Mapped[Customer] = relationship(back_populates="projects")


class Agreement(Base):
    __tablename__ = "agreements"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"))
    po_number: Mapped[str | None] = mapped_column(String(100))
    doc_ref: Mapped[str | None] = mapped_column(String(255))
    value: Mapped[Decimal | None] = mapped_column(Money)
    remaining_balance: Mapped[Decimal | None] = mapped_column(Money)  # tracked
    balance_as_of: Mapped[dt.date | None] = mapped_column(Date)
    hourly_rate: Mapped[Decimal | None] = mapped_column(Money)  # tracked
    rate_year: Mapped[int | None] = mapped_column(Integer)
    renewal_date: Mapped[dt.date | None] = mapped_column(Date)  # tracked
    active: Mapped[bool | None] = mapped_column(Boolean)  # tracked
    terms_notes: Mapped[str | None] = mapped_column(Text)
    customer: Mapped[Customer] = relationship(back_populates="agreements")


class Contact(Base):
    __tablename__ = "contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    name: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(12), default="user")  # user|commercial|executive
    source: Mapped[str | None] = mapped_column(String(255))
    freshdesk_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    primary: Mapped[bool] = mapped_column(Boolean, default=False)
    customer: Mapped[Customer] = relationship(back_populates="contacts")


class FreshdeskStatus(Base):
    __tablename__ = "freshdesk_status"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), unique=True)
    portal_type: Mapped[str | None] = mapped_column(String(20))  # dedicated|shared|remote_support
    has_agent_access: Mapped[bool | None] = mapped_column(Boolean)
    contact_count: Mapped[int] = mapped_column(Integer, default=0)
    migration_status: Mapped[str | None] = mapped_column(String(50))
    invite_date: Mapped[dt.date | None] = mapped_column(Date)
    old_url_retired: Mapped[dt.date | None] = mapped_column(Date)
    customer: Mapped[Customer] = relationship(back_populates="freshdesk")


class Plan(Base):
    __tablename__ = "plans"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"))
    path: Mapped[str | None] = mapped_column(String(30))
    offer: Mapped[dict] = mapped_column(JSON, default=dict)
    narrative: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft|approved|superseded
    template_version: Mapped[str | None] = mapped_column(String(50))
    generated_by: Mapped[str | None] = mapped_column(String(100))
    edited_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    approved_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    customer: Mapped[Customer] = relationship(back_populates="plans")


class Communication(Base):
    __tablename__ = "communications"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    type: Mapped[str] = mapped_column(String(30))
    subject: Mapped[str | None] = mapped_column(String(500))
    body: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="draft")  # draft|approved|sent|replied
    template_version: Mapped[str | None] = mapped_column(String(50))
    sent_by: Mapped[str | None] = mapped_column(String(255))
    sent_date: Mapped[dt.date | None] = mapped_column(Date)
    recipients: Mapped[str | None] = mapped_column(Text)
    channel: Mapped[str | None] = mapped_column(String(30))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    customer: Mapped[Customer] = relationship(back_populates="communications")


class Activity(Base):
    __tablename__ = "activities"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    type: Mapped[str] = mapped_column(String(12))  # call|meeting|email|note|decision
    date: Mapped[dt.date] = mapped_column(Date)
    people: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    next_step: Mapped[str | None] = mapped_column(Text)
    next_step_owner: Mapped[str | None] = mapped_column(String(255))
    next_step_due: Mapped[dt.date | None] = mapped_column(Date)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)
    customer: Mapped[Customer] = relationship(back_populates="activities")


class ExceptionRequest(Base):
    __tablename__ = "exceptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    requester: Mapped[str | None] = mapped_column(String(255))
    scope: Mapped[str | None] = mapped_column(Text)
    amount: Mapped[Decimal | None] = mapped_column(Money)
    decision: Mapped[str | None] = mapped_column(String(12))  # approved|declined|None=pending
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[dt.date | None] = mapped_column(Date)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime, default=now, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(40))
    entity_type: Mapped[str | None] = mapped_column(String(30), index=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, index=True)
    before: Mapped[dict | None] = mapped_column(JSON)
    after: Mapped[dict | None] = mapped_column(JSON)
    note: Mapped[str | None] = mapped_column(Text)


class ImportRun(Base):
    __tablename__ = "import_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(30))  # projects|contacts|agents
    file_name: Mapped[str] = mapped_column(String(255))
    upload_id: Mapped[str] = mapped_column(String(64))
    sheet: Mapped[str | None] = mapped_column(String(255))
    header_row: Mapped[int] = mapped_column(Integer, default=1)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="uploaded")  # uploaded|mapped|committed
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)


class FieldState(Base):
    """Per-field verification: value lives on the entity; source and verification live here."""

    __tablename__ = "field_states"
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", "field"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int] = mapped_column(Integer)
    field: Mapped[str] = mapped_column(String(50))
    source: Mapped[str | None] = mapped_column(String(255))
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[dt.datetime | None] = mapped_column(DateTime)


class Conflict(Base):
    __tablename__ = "conflicts"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(30))
    entity_id: Mapped[int] = mapped_column(Integer)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"))
    field: Mapped[str] = mapped_column(String(50))
    value_a: Mapped[str | None] = mapped_column(Text)
    source_a: Mapped[str | None] = mapped_column(String(255))
    value_b: Mapped[str | None] = mapped_column(Text)
    source_b: Mapped[str | None] = mapped_column(String(255))
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime)
    resolved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)


class Unmatched(Base):
    """Import names with no customer match. A person maps them; nothing is auto-created."""

    __tablename__ = "unmatched"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    raw_name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    sample: Mapped[dict] = mapped_column(JSON, default=dict)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("import_runs.id"))
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=now)


ENTITIES = {"customer": Customer, "agreement": Agreement, "contact": Contact, "project": Project}

# Fields that carry value + source + verified by + verified date (spec section 3).
TRACKED_FIELDS = {
    "customer": {"sales_rep": "Sales rep", "pm": "PM"},
    "agreement": {
        "active": "Active-agreement flag",
        "remaining_balance": "PO balance",
        "hourly_rate": "Rate",
        "renewal_date": "Renewal date",
    },
    "contact": {"record": "Contact"},
}
