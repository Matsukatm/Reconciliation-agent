# Security model

## Tenant isolation (defence in depth)
1. **Application**: tenant is derived from the authenticated identity (JWT → DB user), never from client input; every query
   filters by `org_id`; `get_or_404` rejects foreign ids with 404 (no existence leak).
2. **PostgreSQL RLS** on all 31 tenant tables + `organisations`: policy `org_id = app_current_org() OR app_is_system()` with
   `WITH CHECK`. GUCs are set per transaction (`SET LOCAL` semantics) so pooled connections cannot leak context.
   The runtime role `recon_app` is NOSUPERUSER, NOBYPASSRLS and does not own the tables (**keep it that way**; run migrations as the owner).
3. `system` mode (`app.system='on'`) exists only for pre-authentication lookups (login, API-key and Daraja-token resolution,
   signup) and Celery cross-tenant scans. A bug that enables it would bypass RLS — it is set in a few audited code paths
   (`db.system_context()`); review any new use.
Tests: separate raw connections as `recon_app` prove zero visibility without context, single-tenant visibility with context,
WITH CHECK blocks cross-tenant inserts, UPDATE/DELETE of foreign rows affect 0 rows.

## Authentication & sessions
Argon2id; 10+ chars with letters+digits; login throttling (10/15 min per IP+e-mail, 60 per IP); uniform error for unknown
user/bad password; access JWT 15 min (HS256, algorithm pinned, `token_version` revocation on role change / deactivation /
password change); refresh token 7 days, stored hashed, rotated on use, **reuse revokes the whole family**; HttpOnly cookies,
`SameSite=Lax`, `Secure` when `COOKIE_SECURE=true`; double-submit CSRF header on cookie-authenticated unsafe requests.

## Authorisation (RBAC)
Matrix in `backend/app/security.py::PERMS` (rendered per endpoint in docs/API.md). admin: all · officer: import, reconcile, work
and propose · approver: approve/reject/post, rules · auditor: read-only incl. audit. Hiding UI items is cosmetic; every request is
checked server-side. No self-demotion/deactivation; last active admin protected.

## Financial controls
Maker-checker (distinct users at/above threshold, enforced server-side); posting idempotent (`UNIQUE(postings.exception_id)` +
status guard + row lock); AI output is advisory only and cannot express an action; demo reset cannot touch real tenants
(application predicate + DB trigger on `exception_events`).

## Audit
Per-tenant SHA-256 hash chain, advisory-locked appends; DB triggers + REVOKE block UPDATE/DELETE/TRUNCATE for the app role.
A privileged DBA can disable triggers — the chain then **detects** edits, reordering and mid-chain deletions. To also detect
tail truncation, periodically record `GET /audit/verify` → `head_hash` somewhere you control.

## Secrets & data
Env-only secrets; production refuses weak `SECRET_KEY`/missing `COOKIE_SECURE`. API keys: random 256-bit, stored as SHA-256 + prefix,
shown once. Webhook signing secrets: Fernet-encrypted (`APP_ENCRYPTION_KEY`), shown once. Integration passwords/tokens are
redacted from logs and stored error text. MSISDN masked before storage; AI payloads masked/tokenised.
Uploads stored `0600` under `UPLOAD_DIR/<org>/` keyed by content hash — back up and apply your retention policy.

## Input handling
ORM/parameterised SQL only; strict JSON validation; file type/size/row limits, zip-bomb guard, filename sanitising; CSV/XLSX
exports neutralise formula injection; PDF text escaped; security headers; CORS allow-list.

## Webhook SSRF
https only (dev override), no credentials in URL, blocked ports, loopback/private/link-local/reserved/multicast/CGNAT refused at
creation **and** at every delivery, redirects never followed. Residual DNS-rebinding window → restrict egress of the backend/worker
containers (firewall/proxy allow-list).

## Operational recommendations (yours to do)
TLS termination + `COOKIE_SECURE=true`; Redis not exposed publicly; DB backups with restore drills; rotate `SECRET_KEY`
(invalidates sessions); egress filtering; log shipping; dependency updates; an independent penetration test before production.
