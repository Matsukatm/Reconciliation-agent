# Architecture

```
Browser ──► Next.js 15 (standalone, :3000)  ── /api/* rewrite ──►  Flask/gunicorn (:5000) ──► PostgreSQL 16 (RLS)
                                                                         │                         ▲
                                                                         └──► Redis ◄── Celery worker + Celery Beat ──┘
```
* **Backend** `backend/app/`: `api/` (thin blueprints) → `services/` (business logic) → `models.py`. Money is signed integer
  minor units + currency; timestamps are tz-aware (stored UTC, shown in the org timezone).
* **Tenancy**: `db.py` sets transaction-local GUCs; RLS policies in `backend/db/rls_policies.sql` (applied by migration 0002).
* **Commit policy**: one transaction per request; committed on <400, rolled back otherwise (`app/__init__.py`).
* **Async**: `celery_app.py` — Beat polls notification (30 s) and webhook (30 s) queues, runs due reports (5 min) and SLA scans (15 min).
  State lives in PostgreSQL (attempts, backoff, dedupe keys), so a worker outage delays but never loses messages.
* **Frontend** `frontend/src/`: `lib/api.ts` (typed client, CSRF, single refresh retry), `context/AuthContext.tsx`,
  `components/AppShell.tsx` (route protection + role-aware nav), pages under `app/(app)/`.

## Matching (services/matching.py)
S0 reference+amount(+timing window, ref-equivalence rules) → S1 amount+local date+counterparty/account → S2 amount tolerance + date
window (best by amount diff, day diff, id; conflicting counterparties excluded) → S3 split/batch (1→N, N→1; first combination by
size then id order) → S4 fuzzy similarity (proposal only). Every match persists rule id, stage, score (0–100 int) and evidence JSON.
A txn can have at most one active leg (partial unique index). Reruns consider only `unmatched` transactions.

## Dashboard definitions (services/dashboard.py)
match rate = matched / (matched+proposed+unmatched) by count and by |value|; value at risk = Σ|amount| of exceptions not yet
posted/closed; age buckets 0-1, 2-3, 4-7, 8-30, 30+ days; daily trend per organisation-local day.

## Exception lifecycle
open → assigned → proposed → approved → posted → closed (reject returns to open/assigned). Maker-checker applies to
adjustment/write_off at or above `maker_checker_threshold_minor`.
