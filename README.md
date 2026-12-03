# Reconciliation Agent v2

Multi-tenant financial reconciliation and exception-management platform (bank / M-Pesa / ledger / employer check-offs):
import → normalise → match → investigate → approve (maker-checker) → audit → report. AI output is advisory only.

Stack: Python 3.11+ · Flask · SQLAlchemy 2 · Alembic · PostgreSQL 15+ (Row-Level Security) · Redis · Celery + Beat ·
Next.js 15 / React 19 / TypeScript / Tailwind · Docker Compose.
**Read BUILD_STATUS.md first**: it states exactly what was tested and what was not (notably: Docker images and real
SMTP/WhatsApp/OpenAI/Daraja were not exercised in the build environment).

## Repository layout
```
backend/            Flask app (app/api, app/services, app/models.py), migrations/, db/rls_policies.sql, tests/
frontend/           Next.js app (src/app, components, context, lib, types)
docker/             PostgreSQL init (creates the restricted runtime role)
scripts/            e2e_smoke.py, setup_test_db.sh, gen_api_docs.py
docs/               ARCHITECTURE.md, SECURITY.md, ACCEPTANCE_CHECKLIST.md, API.md (generated)
docker-compose.yml  .env.example  README.md  BUILD_STATUS.md  DEVELOPMENT_LOG.md  REQUIREMENTS_TRACEABILITY.md
```

## Quick start — Docker Compose (not executed in the build environment; first run may need small fixes)
```bash
cp .env.example .env            # edit: passwords + SECRET_KEY + APP_ENCRYPTION_KEY (generate with python -c "import secrets;print(secrets.token_urlsafe(48))")
docker compose up --build       # db → migrate (alembic as owner) → backend/worker/beat → frontend
open http://localhost:3000/signup
```
Services: `db` (Postgres 16; init script creates role `recon_app`), `redis`, `migrate` (one-shot), `backend` (:5000),
`worker`, `beat`, `frontend` (:3000, proxies `/api/*` to the backend). Health: `GET :5000/api/health`.
For production: `APP_ENV=production`, `COOKIE_SECURE=true`, TLS in front, set `PUBLIC_BASE_URL` to your HTTPS URL.

## Quick start — without Docker (this is how it was verified)
Prerequisites: Python 3.11+, Node 20+, PostgreSQL 15+, Redis.
```bash
# 1. database: owner role (migrations) + restricted app role (runtime; RLS applies to it)
createdb recon
psql -c "CREATE ROLE recon_owner LOGIN SUPERUSER PASSWORD 'ownerpass'" -c "CREATE ROLE recon_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD 'apppass'"
psql -c "ALTER DATABASE recon OWNER TO recon_owner"

# 2. backend
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
export MIGRATION_DATABASE_URL=postgresql+psycopg2://recon_owner:ownerpass@localhost/recon
export DATABASE_URL=postgresql+psycopg2://recon_app:apppass@localhost/recon
alembic upgrade head                                   # migrations (as OWNER)
gunicorn -b 127.0.0.1:5000 -w 2 wsgi:app               # or: flask --app wsgi run
# workers (optional but needed for e-mail/WhatsApp/webhook delivery and schedules)
export CELERY_BROKER_URL=redis://localhost:6379/0 REDIS_URL=redis://localhost:6379/0
celery -A app.celery_app.celery worker -B -l info

# 3. frontend
cd ../frontend && npm ci && BACKEND_URL=http://localhost:5000 npm run build
PORT=3000 node .next/standalone/server.js              # after: cp -r .next/static .next/standalone/.next/ && cp -r public .next/standalone/
#   (dev mode: BACKEND_URL=http://localhost:5000 npm run dev)
```

## Environment variables
See `.env.example` (every variable documented). Essentials: `DATABASE_URL` (runtime, restricted role),
`MIGRATION_DATABASE_URL` (owner), `SECRET_KEY`, `APP_ENCRYPTION_KEY`, `REDIS_URL`, `COOKIE_SECURE`, `PUBLIC_BASE_URL`,
`ALLOWED_ORIGINS`; optional: `AI_*`/`OPENAI_*`, `SMTP_*`, `WHATSAPP_*`, `DARAJA_TRUSTED_PROXY`, `ALLOW_SELF_SIGNUP`.

## Migrations
`cd backend && alembic upgrade head` · `alembic current` · `alembic downgrade 0001` (drops RLS only) ·
new schema change: edit `models.py`, `alembic revision --autogenerate -m "..."`, review, commit. Never edit applied migrations.
Role name for grants: `APP_DB_ROLE` (default `recon_app`). Run migrations as the table owner.

## Tests
```bash
./scripts/setup_test_db.sh                    # roles + empty recon_test DB (needs a PostgreSQL superuser)
cd backend && python -m pytest tests -q       # 116 tests, ~1 min, real PostgreSQL
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
# live end-to-end against a running stack (frontend on :3000):
python scripts/e2e_smoke.py http://localhost:3000
```
Override test DB hosts with `TEST_PG_HOST`, `TEST_OWNER_URL`, `TEST_APP_URL`.

## First use
1. `/signup` — choose "Demo sandbox" for pre-seeded synthetic data, or "Empty organisation".
2. Onboarding → create standard sources → Imports (CSV/XLSX; sample files downloadable) → Dashboard → Run reconciliation.
3. Exceptions → investigate → propose → Approvals (a different user for amounts ≥ the threshold) → post → close.
4. Audit → verify chain / export evidence.
Roles: **admin** everything · **officer** import/reconcile/propose · **approver** approve/post/rules · **auditor** read-only + audit export.

## Public API & webhooks
Admin → API keys: create a key with minimal scopes (shown once). Example:
```bash
curl -H "Authorization: Bearer rak_xxxxxxxx_..." "http://localhost:3000/api/v1/transactions?per_page=50&status=unmatched"
curl -H "Authorization: Bearer rak_..." -F source_id=1 -F file=@statement.csv http://localhost:3000/api/v1/imports   # idempotent by file hash
```
Limits: 120 req/min/key; pagination `page`, `per_page` (≤200). Full endpoint list: `docs/API.md`.
Webhooks (Admin → Webhooks): HTTPS only; verify `X-Recon-Signature: t=<unix>,v1=<hmac_sha256(secret, "<t>.<raw body>")>`,
reject timestamps older than 5 minutes, de-duplicate on `X-Recon-Event-Id`. Python helper: `app.services.webhooks.verify_signature`.
Events: `import.completed`, `exception.created`, `exception.status_changed`, `match.confirmed`, `sla.breached`, `test.ping`.

## Integrations configuration
* **Daraja C2B**: Admin → M-Pesa Daraja → save shortcode + M-Pesa source → copy the two URLs (token shown once) into the Daraja
  portal (register URLs). `PUBLIC_BASE_URL` must be your public HTTPS origin. Optional IP allow-list; set `DARAJA_TRUSTED_PROXY=true`
  only behind a proxy you control. Start in the Safaricom sandbox.
* **SMTP**: set `SMTP_*` then Notifications → Send test. **WhatsApp**: set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_ID` (and an approved
  `WHATSAPP_TEMPLATE` for business-initiated messages).
* **AI**: `AI_ENABLED=true`, `OPENAI_API_KEY`; spend caps via `AI_DAILY_CAP_MICRO_USD`. Without a key the rules-only fallback is used.

## Troubleshooting
* `permission denied` / RLS returns no rows → the app must connect as `recon_app`, and migrations must have run (grants are in 0002).
  If the role was created after migrating: `alembic downgrade 0001 && alembic upgrade head`.
* Backend refuses to start with `APP_ENV=production` → set strong `SECRET_KEY`, `APP_ENCRYPTION_KEY`, `COOKIE_SECURE=true`.
* 403 `csrf_failed` from scripts → send header `X-CSRF-Token` equal to the `csrf_token` cookie.
* Notifications stay `failed` → channel not configured (see Notifications → Channels) or provider error in `last_error`.
* Frontend calls fail → `BACKEND_URL` is compiled at build time; rebuild after changing it.

## Known limitations
See BUILD_STATUS.md §"Known limitations & defects" and docs/SECURITY.md.
