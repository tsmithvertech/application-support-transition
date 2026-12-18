# Support Conversion Tracker

Internal app that holds one record per T&M support customer and drives each to a recorded end state
(converted, running out a legacy PO, referred, or closed out). Working name; standalone from Vertelligence.
Build spec: *Support Conversion Tracker build spec.md*.

## Status

| Phase | State |
| --- | --- |
| 1. Records and tracking | Code written. **Never run**: it was authored on a machine without Python. Expect first-run fixes. |
| 2. Math and generation | `app/offer_math.py` and its tests are written. Settings for the price book and policies exist. Claude drafting, post-generation checks and the approval flow are **not built**. |
| 3. Sales and burndown | Not started (My accounts, burndown, exceptions workflow, bulk generation). |
| 4. Integrations | Not started. |

## First run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest -q                                   # run this first and fix whatever it finds
python -m app.cli seed                      # fictional customers + users; prints one-time setup links
python -m app.cli create-admin you@example.com "Your Name"
uvicorn app.main:app --reload
```

Open the printed `/set-password/<token>` link on `http://127.0.0.1:8000` to set a password, then sign in.
Locally the app uses SQLite at `data/app.db` and creates tables on start.

## Environment variables

| Name | Purpose |
| --- | --- |
| `ENV` | `production` turns on secure cookies and Alembic-only schema. Default `development`. |
| `SECRET_KEY` | Session signing. **The app refuses to start in production without it.** |
| `DATABASE_URL` | Postgres in production (`postgres://` from Railway is rewritten for psycopg 3). SQLite if unset. |
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Phase 2 drafting. Without the key, generate buttons stay disabled. |
| `UPLOAD_DIR` | Where import files are kept. Default `data/uploads`. |

## Deploy (Railway)

1. New private Railway project from this repo; add the Postgres plugin.
2. Set `ENV=production`, `SECRET_KEY` (long random), and `DATABASE_URL` (from the plugin).
3. **Before the first deploy, generate the initial migration** (none is committed because nothing could be run when this was written):
   `alembic revision --autogenerate -m "initial schema"` against an empty Postgres, review it, commit it.
   The Dockerfile runs `alembic upgrade head` on start.
4. Create the first admin: `railway run python -m app.cli create-admin you@example.com "Your Name"`.
5. Mount a volume at `/srv/data` if you want uploaded import files to survive redeploys.

## Imports

Imports screen: upload (.xlsx, .csv, or the Freshdesk `.zip`), pick sheet and header row, map columns, review the
dry run, commit. A dry run executes the real import and rolls it back, so the preview cannot differ from the commit.
Verified fields are never overwritten; differing values become conflicts in the review queue.

## Layout

```
app/models.py            tables          app/offer_math.py      pure offer math
app/services/records.py  audit, verification, conflicts
app/services/importers.py  readers, mapping, loaders      app/services/gates.py  stage gates (pure)
app/routers/*            web routes      app/templates/*        Jinja pages
tests/                   pytest          app/cli.py             create-admin, seed
```

## Known gaps and decisions

- CSRF: cookies are `SameSite=Lax` and HTTP-only; there are no per-form CSRF tokens yet.
- Sales visibility matches the user's *display name* to the customer's rep or PM text (case-insensitive).
  Set display names to match NetSuite names exactly, or an admin ticks "sees all".
- "Validated" needs a verified active-agreement flag, so a customer with no agreement row needs one created
  (active = no, verified) before it can validate.
- The customer-workspace Contacts tab puts a `<form>` inside table rows; browsers cope, but move to `form="id"` attributes if it misbehaves.
- Stage moves are cumulative: entering a stage requires the gates of every earlier stage.
