# CLAUDE.md: Support Conversion Tracker

Standalone internal app (FastAPI, SQLAlchemy 2, Jinja2/HTMX/Tailwind). Shares nothing with Vertelligence.
These rules come from spec sections 5 to 7. Keep them true in every change.

## Rules the app enforces
- **No new or extended T&M support.** Requests go through the `exceptions` table; only an admin (Tim) can approve.
- **No customer agent access** is ever offered in any plan or message, for any customer.
- **No temporary portal access** is ever offered in generated text.
- **A commercial path in every customer message.** A communication cannot be approved without stating what the customer can buy or do next.
- **Dates before outreach.** No communication can be marked sent until `freshdesk_go_live` and `migration_complete` settings are both set (`gates.can_mark_sent`).
- **Holds** block moving to Outreach sent; Depcom starts on hold.
- **Scope `undecided`** customers go to the review queue and stay out of the burndown.
- Stage gates are cumulative and live in `app/services/gates.py`. Only an admin can override, with a reason, and it is audited.

## Offer math (`app/offer_math.py`)
- Every figure is computed in Python. The model never calculates or estimates a number.
- Missing input = `not computable` naming the field. Never a default or estimate.
- Each output records its inputs and whether each was verified; unverified inputs add "(confirm)".
- Stale balances (older than the staleness setting, default 60 days) show their as-of date.
- Conflicting inputs are computed once per value and both shown.
- The module has no database, network or clock access. Keep it that way; keep its tests green.

## Generation (Phase 2, not yet built)
- Send only the JSON payload built from the database (facts with verification state, contacts, computed `offer`, policies, migration dates, recent activity).
- Validate structured JSON per output type; reject and allow retry on failure.
- Post-check in code: every number or currency amount in the output must appear in the payload.
- Customer text depending on an unverified fact cannot be approved; conflicting values are shown internally and used in neither customer text.
- Emails open with the purpose; no sender intro, no signature; plain business English.
- Draft → edited → approved; edits are new versions; regenerating never overwrites an approved version.
- Without `ANTHROPIC_API_KEY`, generation is disabled and the rest of the app works. Check current API parameters at docs.claude.com before coding the call.

## Data rules
- Key fields (active flag, PO balance, rate, renewal date, contacts, rep, PM) carry value, source, verified by, verified date (`field_states`). Unverified values show "(confirm)" everywhere.
- A re-import never overwrites a verified field; a differing value is stored as a `conflicts` row. Nothing is auto-created from a fuzzy name match.
- Every create, update, stage change, approval, verification and export writes an `audit_log` row.
- Sales role sees only its own accounts (rep or PM) unless `sees_all`. Financial fields are hidden from viewers.
- `/health` is the only unauthenticated route. Real exports and the database never enter git.
