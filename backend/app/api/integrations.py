"""API-key and webhook management (F19). Raw secrets are returned exactly once."""
import hashlib
import secrets
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify
from sqlalchemy import select

from .. import audit, db
from ..models import ApiKey, WebhookAttempt, WebhookDelivery, WebhookEndpoint, utcnow
from ..security import ApiError, actor, get_or_404, json_body, paginate, require, require_fields
from ..services import webhooks
from ..utils import decrypt_secret, encrypt_secret

bp = Blueprint("integrations", __name__, url_prefix="/api")
SCOPES = ("transactions:read", "exceptions:read", "matches:read", "dashboard:read", "imports:write")


def _key(k):
    return {"id": k.id, "name": k.name, "prefix": k.prefix, "scopes": k.scopes, "expires_at": k.expires_at.isoformat() if k.expires_at else None,
            "revoked_at": k.revoked_at.isoformat() if k.revoked_at else None,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None, "created_at": k.created_at.isoformat()}


@bp.get("/api-keys")
@require("apikeys:manage")
def list_keys():
    rows = db.session.execute(select(ApiKey).where(ApiKey.org_id == g.org_id).order_by(ApiKey.id.desc())).scalars()
    return jsonify({"items": [_key(k) for k in rows], "available_scopes": list(SCOPES)})


@bp.post("/api-keys")
@require("apikeys:manage")
def create_key():
    d = json_body()
    require_fields(d, "name", "scopes")
    if not isinstance(d["scopes"], list) or not d["scopes"] or not set(d["scopes"]) <= set(SCOPES):
        raise ApiError("validation_error", "scopes must be a non-empty subset of %s" % list(SCOPES), 422)
    exp = None
    if d.get("expires_at"):
        try:
            exp = datetime.fromisoformat(str(d["expires_at"]).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
        except ValueError:
            raise ApiError("validation_error", "expires_at must be ISO-8601", 422)
        if exp <= utcnow():
            raise ApiError("validation_error", "expires_at must be in the future", 422)
    prefix = "rak_" + secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    k = ApiKey(org_id=g.org_id, name=str(d["name"])[:120], prefix=prefix, key_hash=hashlib.sha256(secret.encode()).hexdigest(),
               scopes=sorted(set(d["scopes"])), expires_at=exp, created_by=g.user.id)
    db.session.add(k)
    db.session.flush()
    audit.log(g.org_id, "apikey.created", "api_key", k.id, after={"prefix": prefix, "scopes": k.scopes}, **actor())
    out = _key(k)
    out["key"] = "%s_%s" % (prefix, secret)
    out["notice"] = "Copy this key now; it cannot be shown again."
    return jsonify(out), 201


@bp.post("/api-keys/<int:kid>/revoke")
@require("apikeys:manage")
def revoke_key(kid):
    k = get_or_404(ApiKey, kid)
    if k.revoked_at is None:
        k.revoked_at = utcnow()
        audit.log(g.org_id, "apikey.revoked", "api_key", k.id, after={"prefix": k.prefix}, **actor())
    return jsonify(_key(k))


# ------------------------------------------------------------------ webhooks
def _ep(e):
    return {"id": e.id, "url": e.url, "events": e.events, "is_active": e.is_active, "created_at": e.created_at.isoformat()}


def _events(v):
    if v is None:
        return []
    if not isinstance(v, list) or not set(v) <= set(webhooks.EVENT_TYPES):
        raise ApiError("validation_error", "events must be a subset of %s" % list(webhooks.EVENT_TYPES), 422)
    return v


@bp.get("/webhooks")
@require("webhooks:manage")
def list_webhooks():
    rows = db.session.execute(select(WebhookEndpoint).where(WebhookEndpoint.org_id == g.org_id).order_by(WebhookEndpoint.id)).scalars()
    return jsonify({"items": [_ep(e) for e in rows], "event_types": list(webhooks.EVENT_TYPES)})


@bp.post("/webhooks")
@require("webhooks:manage")
def create_webhook():
    d = json_body()
    require_fields(d, "url")
    webhooks.validate_url(d["url"])
    secret = "whsec_" + secrets.token_urlsafe(32)
    e = WebhookEndpoint(org_id=g.org_id, url=d["url"], secret_enc=encrypt_secret(secret, current_app.config["APP_ENCRYPTION_KEY"]),
                        events=_events(d.get("events")), is_active=True)
    db.session.add(e)
    db.session.flush()
    audit.log(g.org_id, "webhook.created", "webhook_endpoint", e.id, after={"url": e.url, "events": e.events}, **actor())
    out = _ep(e)
    out["secret"] = secret
    out["notice"] = "Copy the signing secret now; it cannot be shown again."
    return jsonify(out), 201


@bp.patch("/webhooks/<int:wid>")
@require("webhooks:manage")
def update_webhook(wid):
    e = get_or_404(WebhookEndpoint, wid)
    d = json_body()
    if "url" in d:
        webhooks.validate_url(d["url"])
        e.url = d["url"]
    if "events" in d:
        e.events = _events(d["events"])
    if "is_active" in d:
        if not isinstance(d["is_active"], bool):
            raise ApiError("validation_error", "is_active must be boolean", 422)
        e.is_active = d["is_active"]
    audit.log(g.org_id, "webhook.updated", "webhook_endpoint", e.id, after=_ep(e), **actor())
    return jsonify(_ep(e))


@bp.delete("/webhooks/<int:wid>")
@require("webhooks:manage")
def delete_webhook(wid):
    e = get_or_404(WebhookEndpoint, wid)
    audit.log(g.org_id, "webhook.deleted", "webhook_endpoint", e.id, before=_ep(e), **actor())
    db.session.delete(e)
    return jsonify({"ok": True})


@bp.get("/webhooks/<int:wid>/deliveries")
@require("webhooks:manage")
def deliveries(wid):
    get_or_404(WebhookEndpoint, wid)
    q = select(WebhookDelivery).where(WebhookDelivery.org_id == g.org_id, WebhookDelivery.endpoint_id == wid).order_by(WebhookDelivery.id.desc())
    rows, meta = paginate(q, default=25)
    items = []
    for d in rows:
        att = db.session.execute(select(WebhookAttempt).where(WebhookAttempt.delivery_id == d.id, WebhookAttempt.org_id == g.org_id)
                                 .order_by(WebhookAttempt.id)).scalars().all()
        items.append({"id": d.id, "event_id": d.event_id, "event_type": d.event_type, "status": d.status, "attempts": d.attempts,
                      "last_status_code": d.last_status_code, "last_error": d.last_error,
                      "next_attempt_at": d.next_attempt_at.isoformat(), "created_at": d.created_at.isoformat(),
                      "history": [{"status_code": a.status_code, "error": a.error, "at": a.created_at.isoformat()} for a in att]})
    return jsonify({"items": items, **meta})


@bp.post("/webhooks/deliveries/<int:did>/retry")
@require("webhooks:manage")
def retry_delivery(did):
    d = get_or_404(WebhookDelivery, did)
    if d.status == "delivered":
        raise ApiError("invalid_state", "Delivery already succeeded", 409)
    webhooks.retry_manual(d)
    audit.log(g.org_id, "webhook.manual_retry", "webhook_delivery", d.id, after={"status": d.status}, **actor())
    return jsonify({"id": d.id, "status": d.status, "attempts": d.attempts, "last_status_code": d.last_status_code, "last_error": d.last_error})


@bp.post("/webhooks/<int:wid>/test")
@require("webhooks:manage")
def test_webhook(wid):
    e = get_or_404(WebhookEndpoint, wid)
    import uuid
    eid = str(uuid.uuid4())
    d = WebhookDelivery(org_id=g.org_id, endpoint_id=e.id, event_id=eid, event_type="test.ping", status="pending",
                        payload_json={"id": eid, "type": "test.ping", "created": utcnow().isoformat(), "data": {"message": "ping"}})
    db.session.add(d)
    db.session.flush()
    webhooks.deliver(d)
    return jsonify({"id": d.id, "status": d.status, "last_status_code": d.last_status_code, "last_error": d.last_error})
