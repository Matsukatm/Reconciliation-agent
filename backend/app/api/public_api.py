"""Versioned public API (/api/v1) authenticated with scoped API keys (F19). Read-mostly, tenant-bound, rate-limited."""
import hashlib
import hmac
from datetime import timedelta
from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from .. import db, ratelimit
from ..models import ApiKey, ExceptionRecord, MatchGroup, Organisation, Source, Transaction, utcnow
from ..security import ApiError, get_or_404, paginate
from ..serialize import EXC_F, TXN_F, ser
from ..services import dashboard, ingestion

bp = Blueprint("public_api", __name__, url_prefix="/api/v1")
RATE_LIMIT_PER_MIN = 120


def _extract():
    h = request.headers.get("Authorization", "")
    raw = h[7:].strip() if h.lower().startswith("bearer ") else request.headers.get("X-API-Key", "")
    parts = raw.split("_", 2)
    if len(parts) != 3 or parts[0] != "rak" or not parts[1] or not parts[2]:
        raise ApiError("unauthorized", "Valid API key required (Authorization: Bearer rak_...)", 401)
    return "rak_" + parts[1], parts[2]


def api_scope(scope):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            prefix, secret = _extract()
            with db.system_context():
                key = db.session.execute(select(ApiKey).where(ApiKey.prefix == prefix)).scalar_one_or_none()
            digest = hashlib.sha256(secret.encode()).hexdigest()
            if key is None or not hmac.compare_digest(key.key_hash, digest):
                raise ApiError("unauthorized", "Invalid API key", 401)
            now = utcnow()
            if key.revoked_at is not None or (key.expires_at and key.expires_at <= now):
                raise ApiError("unauthorized", "API key revoked or expired", 401)
            cfg = current_app.config
            ok, remaining = ratelimit.hit("apikey:%d" % key.id, RATE_LIMIT_PER_MIN, 60, cfg["REDIS_URL"], cfg["RATELIMIT_ENABLED"])
            if not ok:
                e = ApiError("rate_limited", "Rate limit exceeded (%d/min)" % RATE_LIMIT_PER_MIN, 429)
                raise e
            if scope not in key.scopes:
                raise ApiError("forbidden", "API key lacks required scope: %s" % scope, 403)
            db.set_context(org_id=key.org_id)
            if key.last_used_at is None or now - key.last_used_at > timedelta(minutes=1):
                key.last_used_at = now
            g.org_id, g.api_key = key.org_id, key
            g.org = db.session.get(Organisation, key.org_id)
            return fn(*a, **kw)
        return wrapper
    return deco


@bp.get("/me")
@api_scope("dashboard:read")
def me():
    return jsonify({"organisation": {"id": g.org.id, "name": g.org.name, "currency": g.org.currency},
                    "key": {"prefix": g.api_key.prefix, "scopes": g.api_key.scopes}})


@bp.get("/transactions")
@api_scope("transactions:read")
def transactions():
    from .imports import _txn_query
    rows, meta = paginate(_txn_query(g.org_id))
    return jsonify({"data": [ser(t, *TXN_F) for t in rows], "pagination": meta})


@bp.get("/transactions/<int:tid>")
@api_scope("transactions:read")
def transaction(tid):
    return jsonify({"data": ser(get_or_404(Transaction, tid), *TXN_F)})


@bp.get("/exceptions")
@api_scope("exceptions:read")
def exceptions():
    q = select(ExceptionRecord).where(ExceptionRecord.org_id == g.org_id).order_by(ExceptionRecord.id.desc())
    if request.args.get("status"):
        q = q.where(ExceptionRecord.status == request.args["status"])
    if request.args.get("type"):
        q = q.where(ExceptionRecord.type == request.args["type"])
    rows, meta = paginate(q)
    return jsonify({"data": [ser(e, *EXC_F) for e in rows], "pagination": meta})


@bp.get("/exceptions/<int:eid>")
@api_scope("exceptions:read")
def exception(eid):
    return jsonify({"data": ser(get_or_404(ExceptionRecord, eid), *EXC_F)})


@bp.get("/matches")
@api_scope("matches:read")
def matches():
    q = select(MatchGroup).where(MatchGroup.org_id == g.org_id).order_by(MatchGroup.id.desc())
    if request.args.get("status"):
        q = q.where(MatchGroup.status == request.args["status"])
    rows, meta = paginate(q)
    return jsonify({"data": [{"id": m.id, "stage": m.stage, "rule_id": m.rule_id, "match_type": m.match_type, "score": m.score,
                              "status": m.status, "transaction_ids": [l.transaction_id for l in m.legs]} for m in rows],
                    "pagination": meta})


@bp.get("/dashboard")
@api_scope("dashboard:read")
def dash():
    return jsonify({"data": dashboard.summary(g.org)})


@bp.post("/imports")
@api_scope("imports:write")
def create_import():
    """Idempotent by file content hash: re-sending the same file returns the original batch (HTTP 200)."""
    f = request.files.get("file")
    try:
        sid = int(request.form.get("source_id", ""))
    except ValueError:
        sid = None
    if f is None or sid is None:
        raise ApiError("validation_error", "multipart fields 'file' and 'source_id' are required", 422)
    source = get_or_404(Source, sid)
    s = ingestion.import_file(g.org_id, source, None, f.filename or "upload", f.read(), is_demo=g.org.is_demo,
                              actor_email="apikey:%s" % g.api_key.prefix)
    return jsonify({"data": s}), (200 if s["duplicate_file"] else 201)
