"""Notification settings, delivery log, channel tests and manual retry (F18)."""
import uuid

from flask import Blueprint, current_app, g, jsonify
from sqlalchemy import select

from .. import audit, db
from ..models import Notification, NotificationSetting, utcnow
from ..security import ApiError, actor, get_or_404, json_body, paginate, require, require_fields
from ..services import notifications

bp = Blueprint("notifications_api", __name__, url_prefix="/api/notifications")
EVENTS = ("sla_breach",)


def _set(s):
    return {"id": s.id, "channel": s.channel, "recipient": s.recipient, "events": s.events, "enabled": s.enabled}


def _n(n):
    return {"id": n.id, "channel": n.channel, "recipient": n.recipient, "subject": n.subject, "status": n.status,
            "attempts": n.attempts, "last_error": n.last_error, "created_at": n.created_at.isoformat(),
            "sent_at": n.sent_at.isoformat() if n.sent_at else None}


@bp.get("/channels")
@require("notif:read")
def channels():
    c = current_app.config  # configuration status only; never values
    return jsonify({"email": {"configured": bool(c["SMTP_HOST"]), "from": c["SMTP_FROM"] if c["SMTP_HOST"] else None},
                    "whatsapp": {"configured": bool(c["WHATSAPP_TOKEN"] and c["WHATSAPP_PHONE_ID"])}})


@bp.get("/settings")
@require("notif:read")
def list_settings():
    rows = db.session.execute(select(NotificationSetting).where(NotificationSetting.org_id == g.org_id)
                              .order_by(NotificationSetting.id)).scalars()
    return jsonify({"items": [_set(s) for s in rows]})


@bp.post("/settings")
@require("notif:manage")
def create_setting():
    d = json_body()
    require_fields(d, "channel", "recipient")
    if d["channel"] not in ("email", "whatsapp"):
        raise ApiError("validation_error", "channel must be email or whatsapp", 422)
    rcp = str(d["recipient"]).strip()
    if d["channel"] == "email" and "@" not in rcp:
        raise ApiError("validation_error", "invalid e-mail address", 422)
    events = d.get("events", ["sla_breach"])
    if not isinstance(events, list) or not set(events) <= set(EVENTS):
        raise ApiError("validation_error", "events must be a subset of %s" % list(EVENTS), 422)
    s = NotificationSetting(org_id=g.org_id, channel=d["channel"], recipient=rcp, events=events, enabled=True)
    db.session.add(s)
    db.session.flush()
    audit.log(g.org_id, "notification.setting_created", "notification_setting", s.id, after=_set(s), **actor())
    return jsonify(_set(s)), 201


@bp.patch("/settings/<int:sid>")
@require("notif:manage")
def update_setting(sid):
    s = get_or_404(NotificationSetting, sid)
    d = json_body()
    if "enabled" in d:
        if not isinstance(d["enabled"], bool):
            raise ApiError("validation_error", "enabled must be boolean", 422)
        s.enabled = d["enabled"]
    audit.log(g.org_id, "notification.setting_updated", "notification_setting", s.id, after=_set(s), **actor())
    return jsonify(_set(s))


@bp.delete("/settings/<int:sid>")
@require("notif:manage")
def delete_setting(sid):
    s = get_or_404(NotificationSetting, sid)
    audit.log(g.org_id, "notification.setting_deleted", "notification_setting", s.id, before=_set(s), **actor())
    db.session.delete(s)
    return jsonify({"ok": True})


@bp.get("")
@require("notif:read")
def log():
    q = select(Notification).where(Notification.org_id == g.org_id).order_by(Notification.id.desc())
    rows, meta = paginate(q)
    return jsonify({"items": [_n(n) for n in rows], **meta})


@bp.post("/test")
@require("notif:test")
def test_send():
    d = json_body()
    require_fields(d, "channel", "recipient")
    if d["channel"] not in ("email", "whatsapp"):
        raise ApiError("validation_error", "channel must be email or whatsapp", 422)
    n = notifications.enqueue(g.org_id, d["channel"], str(d["recipient"]).strip(), "Test notification",
                              "This is a test message from Reconciliation Agent.", "test:%s" % uuid.uuid4())
    notifications.deliver(n)
    audit.log(g.org_id, "notification.test_sent", "notification", n.id, after={"channel": n.channel, "status": n.status}, **actor())
    return jsonify(_n(n))


@bp.post("/<int:nid>/retry")
@require("notif:manage")
def retry(nid):
    n = get_or_404(Notification, nid)
    if n.status not in ("failed", "dead"):
        raise ApiError("invalid_state", "Only failed or dead notifications can be retried", 409)
    n.status, n.attempts = "pending", min(n.attempts, notifications.MAX_ATTEMPTS - 1)
    notifications.deliver(n)
    audit.log(g.org_id, "notification.retried", "notification", n.id, after={"status": n.status}, **actor())
    return jsonify(_n(n))
