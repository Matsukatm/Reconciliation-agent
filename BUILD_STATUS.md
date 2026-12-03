# BUILD STATUS

Last verified: 2026-12-02 (build environment: Ubuntu 24, Python 3.12, Node 22.23, PostgreSQL 16.15, Redis 7).
This document describes what was **actually executed**. Anything not listed as executed is NOT VERIFIED.

## Project origin
The build workspace contained only the Development Plan PDF — no prior source, checkpoints, README or nested duplicate tree
existed. The system was therefore built from the plan (greenfield), not recovered. The plan's "known defects" concerned that
earlier, unavailable code; they are designed out and regression-tested (see REQUIREMENTS_TRACEABILITY.md). The original
`01_Reconciliation_Agent_v2.pdf` was not available; F1–F20 were implemented from the plan's §4 table.

## Verification results (executed)
| Check | Command | Result |
|---|---|---|
| Backend tests (real PostgreSQL 16, app connects as non-owner `recon_app`, RLS active) | `cd backend && python -m pytest tests -q` | **116 passed**, 0 failed (21 auth/RBAC/RLS/audit · 27 workflow · 20 AI+Daraja · 13 notify/reports/check-off · 25 API-keys/webhooks · 10 onboarding/demo) |
| Alembic migrations | `alembic upgrade head` on empty DB; `downgrade 0001` → 0 policies; `upgrade head` → 32 policies | OK (0001 schema, 0002 RLS/triggers/grants) |
| Frontend type-check | `npx tsc --noEmit` | exit 0 |
| Frontend lint | `npx next lint` | no warnings or errors |
| Frontend unit tests | `npx vitest run` | 7 passed |
| Frontend production build | `npx next build` (Next 15.5.29, React 19) | success, 14 routes |
| Live end-to-end | `python scripts/e2e_smoke.py http://localhost:3000` against gunicorn + Next standalone server + PostgreSQL | **31/31 checks passed** (signup → import → idempotent re-import → reconcile → maker-checker → audit chain → exports → RBAC → API key → demo sandbox/reset isolation) |
| Celery + Beat with real Redis | `celery -A app.celery_app.celery worker -B` | Beat scheduled and worker executed `recon.deliver_notifications` / `recon.deliver_webhooks`; queued notification moved pending → failed (attempt 1, "SMTP is not configured") as designed |
| Production config guard | `APP_ENV=production` with default secrets | refuses to start |
| DB role script | `docker/postgres-init/01-app-role.sh` against local PostgreSQL | creates NOSUPERUSER, NOBYPASSRLS login role |
| docker-compose.yml | YAML parse | parses; 7 services |
| **Archive verification** | unzip `reconciliation_agent_v2_complete.zip` into a clean directory; backend tests in a fresh venv built from `backend/requirements.txt`; frontend `npm ci` + tsc + lint + vitest + `next build` | **116 passed**; tsc exit 0; lint clean; 7 passed; build success (15/15 pages) |
| ZIP integrity | `zipfile.ZipFile(...).testzip()` | `None`; single top-level dir; no `.env`, `node_modules`, caches, `.git`, nested copies; secret-pattern scan: no hits |

## NOT VERIFIED (be aware)
- **Docker**: Docker is not available in the build environment. Dockerfiles / `docker compose up` were **never executed**. The
  steps they perform (alembic as owner, app as `recon_app`, gunicorn, Celery, Next standalone) were each run manually.
- **Real third-party services**: SMTP server, Meta WhatsApp Cloud API, OpenAI, Safaricom Daraja sandbox were not contacted
  (no credentials). Their logic is tested with stubs; failure paths (unconfigured → error) are exercised for real.
- **Browser UI**: no browser-based/visual testing was possible. The UI compiles, lints, builds and every API it calls is covered
  by the e2e script, but layouts, responsiveness and accessibility need your manual review.
- **Load / concurrency / performance** testing; parallel-thread approval races (protected by row locks + unique constraints).
- **Penetration test / formal security review.**

## Requirement status
All 20 requirements are implemented. 16 are "Tested"; F13, F15, F16 (delivery), F18 are "Tested (simulated external)". See
REQUIREMENTS_TRACEABILITY.md for per-requirement files, endpoints, tests and gaps.

## Known limitations & defects
1. Imports run synchronously in the request (limits: 10 MB, 100,000 rows) — not a Celery job.
2. Audit chain cannot detect deletion of the most recent entries without anchoring the head hash externally. `GET /audit/verify`
   itself appends an audit entry.
3. Webhook SSRF guard re-resolves DNS at delivery but cannot fully close a DNS-rebinding window — use an egress firewall.
4. Daraja has no payload signature; authenticity relies on the secret callback URL, shortcode match and optional IP allow-list.
5. Next.js 15.5.x bundles a PostCSS version flagged by `npm audit` (build-time CSS processing of our own stylesheets only);
   upgrade to Next 16 when you are ready.
6. Rate limiting falls back to per-process memory if Redis is unreachable.
7. Password reset is admin-initiated only (no e-mail "forgot password" flow); e-mail addresses are globally unique; signup
   returns 409 for an existing e-mail (account enumeration is possible on that public endpoint).
8. Check-off variance is employer-level. Fuzzy/alias learning covers counterparty aliases and reference equivalences only.
9. Many-to-many matching is not supported (one-to-many and many-to-one are).
10. Sample/demo data import is intentionally refused in real organisations (use the separate demo sandbox).
11. Next.js `rewrites` are baked at build time (`BACKEND_URL` build arg).

## Checkpoints
CP1a core/auth/RLS · CP2 reconciliation core · CP3 all services · CP4 frontend + e2e · final archive
`reconciliation_agent_v2_complete.zip` (see delivery report for size/hash).
