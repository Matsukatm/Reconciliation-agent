"""Daraja C2B configuration (admin) and callback endpoints (public, tokenised) - F15."""
import secrets

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select

from .. import audit, db, ratelimit
from ..models import DarajaCallback, DarajaConfig, Source
from ..security import ApiError, actor, get_or_404, json_body, paginate, require, require_fields
from ..services import daraja
from ..utils import sha256_hex

bp = Blueprint("daraja_api", __name__, url_prefix="/api/daraja")


def _urls(token):
    base = current_app.config["PUBLIC_BASE_URL"].rstrip("/")
    return {"validation_url": "%s/api/daraja/c2b/%s/validation" % (base, token),
            "confirmation_url": "%s/api/daraja/c2b/%s/confirmation" % (base, token)}


def _cfg_dict(c):
    return {"shortcode": c.shortcode, "source_id": c.source_id, "enabled": c.enabled, "allowed_ips": c.allowed_ips,
            "created_at": c.created_at.isoformat()}


@bp.get("/config")
@require("daraja:admin")
def get_config():
    c = db.session.execute(select(DarajaConfig).where(DarajaConfig.org_id == g.org_id)).scalar_one_or_none()
    return jsonify({"configured": bool(c), "config": _cfg_dict(c) if c else None})


@bp.post("/config")
@require("daraja:admin")
def set_config():
    """Create or rotate. The callback token is returned ONCE; only its hash is stored."""
    d = json_body()
    require_fields(d, "shortcode", "source_id")
    shortcode = str(d["shortcode"]).strip()
    if not shortcode.isdigit() or not 5 <= len(shortcode) <= 7:
        raise ApiError("validation_error", "shortcode must be 5-7 digits", 422)
    src = get_or_404(Source, int(d["source_id"]))
    if src.source_type != "mpesa":
        raise ApiError("validation_error", "source must be of type mpesa", 422)
    ips = d.get("allowed_ips", [])
    if not isinstance(ips, list) or not all(isinstance(i, str) and len(i) < 46 for i in ips):
        raise ApiError("validation_error", "allowed_ips must be a list of IP strings", 422)
    token = secrets.token_urlsafe(32)
    c = db.session.execute(select(DarajaConfig).where(DarajaConfig.org_id == g.org_id)).scalar_one_or_none()
    if c is None:
        c = DarajaConfig(org_id=g.org_id, shortcode=shortcode, source_id=src.id, token_hash=sha256_hex(token),
                         allowed_ips=ips, enabled=True)
        db.session.add(c)
    else:
        c.shortcode, c.source_id, c.token_hash, c.allowed_ips = shortcode, src.id, sha256_hex(token), ips
    db.session.flush()
    audit.log(g.org_id, "daraja.configured", "daraja_config", c.id, after={"shortcode": shortcode, "source_id": src.id},
              **actor())
    return jsonify({"config": _cfg_dict(c), "callback_urls": _urls(token),
                    "notice": "Store these URLs now; the token cannot be shown again."}), 201


@bp.patch("/config")
@require("daraja:admin")
def patch_config():
    c = db.session.execute(select(DarajaConfig).where(DarajaConfig.org_id == g.org_id)).scalar_one_or_none()
    if c is None:
        raise ApiError("not_found", "Daraja is not configured", 404)
    d = json_body()
    if "enabled" in d:
        if not isinstance(d["enabled"], bool):
            raise ApiError("validation_error", "enabled must be boolean", 422)
        c.enabled = d["enabled"]
    if "allowed_ips" in d:
        if not isinstance(d["allowed_ips"], list) or not all(isinstance(i, str) for i in d["allowed_ips"]):
            raise ApiError("validation_error", "allowed_ips must be a list of strings", 422)
        c.allowed_ips = d["allowed_ips"]
    audit.log(g.org_id, "daraja.updated", "daraja_config", c.id, after=_cfg_dict(c), **actor())
    return jsonify(_cfg_dict(c))


@bp.get("/callbacks")
@require("daraja:admin")
def callbacks():
    q = select(DarajaCallback).where(DarajaCallback.org_id == g.org_id).order_by(DarajaCallback.id.desc())
    rows, meta = paginate(q)
    return jsonify({"items": [{"id": r.id, "trans_id": r.trans_id, "status": r.status, "duplicate_count": r.duplicate_count,
                               "txn_id": r.txn_id, "received_at": r.received_at.isoformat(), "payload": r.payload_json}
                              for r in rows], **meta})


# ---------------------------------------------------------------- public callbacks (no session auth)
def _resolve(token):
    cfgv = current_app.config
    ok, _ = ratelimit.hit("daraja:%s" % sha256_hex(token)[:16], 600, 60, cfgv["REDIS_URL"], cfgv["RATELIMIT_ENABLED"])
    if not ok:
        raise ApiError("rate_limited", "Too many requests", 429)
    with db.system_context():
        c = db.session.execute(select(DarajaConfig).where(DarajaConfig.token_hash == sha256_hex(token))).scalar_one_or_none()
    if c is None or not c.enabled:
        raise ApiError("not_found", "Not found", 404)
    db.set_context(org_id=c.org_id)
    return c


def _ip():
    if current_app.config["DARAJA_TRUSTED_PROXY"] and request.headers.get("X-Forwarded-For"):
        return request.headers["X-Forwarded-For"].split(",")[0].strip()
    return request.remote_addr


@bp.post("/c2b/<token>/validation")
def validation(token):
    c = _resolve(token)
    return jsonify(daraja.validate_request(c, request.get_json(silent=True)))


@bp.post("/c2b/<token>/confirmation")
def confirmation(token):
    c = _resolve(token)
    status, body = daraja.process_confirmation(c, request.get_json(silent=True), _ip())
    db.session.commit()  # persist the callback audit trail even when the response is an error status
    resp = jsonify(body)
    resp.status_code = status
    return resp
