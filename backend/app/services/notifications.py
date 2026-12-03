"""F18 notifications + SLA alerts (also the delivery layer for F16 reports).

Delivery is idempotent per (org, dedupe_key); status machine pending -> sent | failed(retry w/ backoff) -> dead.
Secrets come from environment config only, never from the database, and are redacted from stored error text.
"""
import smtplib
from datetime import timedelta
from email.message import EmailMessage

import requests
from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .. import audit, db
from ..models import ExceptionRecord, Notification, NotificationSetting, Organisation, utcnow
from . import webhooks

MAX_ATTEMPTS = 5
OPEN = ("open", "assigned", "proposed", "approved")


class SendError(Exception):
    pass


def _redact(msg):
    cfg = current_app.config
    for k in ("SMTP_PASSWORD", "WHATSAPP_TOKEN", "OPENAI_API_KEY"):
        v = cfg.get(k)
        if v:
            msg = msg.replace(v, "[REDACTED]")
    return msg[:400]


def send_email(to, subject, body):
    cfg = current_app.config
    if not cfg["SMTP_HOST"]:
        raise SendError("SMTP is not configured (SMTP_HOST empty)")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = cfg["SMTP_FROM"], to, subject.replace("\n", " ")[:200]
    m.set_content(body)
    try:
        with smtplib.SMTP(cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=15) as s:
            if cfg["SMTP_TLS"]:
                s.starttls()
            if cfg["SMTP_USER"]:
                s.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
            s.send_message(m)
    except Exception as e:
        raise SendError(_redact("%s: %s" % (type(e).__name__, e)))


def send_whatsapp(to, subject, body):
    """Meta WhatsApp Cloud API. Business-initiated messages outside the 24h window need an approved template
    (set WHATSAPP_TEMPLATE; body is passed as its single {{1}} parameter)."""
    cfg = current_app.config
    if not (cfg["WHATSAPP_TOKEN"] and cfg["WHATSAPP_PHONE_ID"]):
        raise SendError("WhatsApp is not configured")
    to = "".join(ch for ch in to if ch.isdigit())
    if not 9 <= len(to) <= 15:
        raise SendError("invalid WhatsApp destination number")
    text = ("%s\n%s" % (subject, body))[:1000]
    if cfg["WHATSAPP_TEMPLATE"]:
        payload = {"messaging_product": "whatsapp", "to": to, "type": "template",
                   "template": {"name": cfg["WHATSAPP_TEMPLATE"], "language": {"code": "en"},
                                "components": [{"type": "body", "parameters": [{"type": "text", "text": text.replace("\n", " ")[:900]}]}]}}
    else:
        payload = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}}
    try:
        r = requests.post("https://graph.facebook.com/%s/%s/messages" % (cfg["WHATSAPP_API_VERSION"], cfg["WHATSAPP_PHONE_ID"]),
                          json=payload, headers={"Authorization": "Bearer " + cfg["WHATSAPP_TOKEN"]}, timeout=15)
    except requests.RequestException as e:
        raise SendError(_redact(type(e).__name__))
    if r.status_code >= 300:
        raise SendError("WhatsApp API HTTP %d" % r.status_code)


SENDERS = {"email": send_email, "whatsapp": send_whatsapp}


def enqueue(org_id, channel, recipient, subject, body, dedupe_key, now=None):
    """Create a pending notification unless one with the same dedupe key exists. Returns the row or None."""
    sp = db.session.begin_nested()
    n = Notification(org_id=org_id, channel=channel, recipient=recipient[:255], subject=subject[:300], body=body,
                     dedupe_key=dedupe_key[:200], status="pending", next_attempt_at=now or utcnow())
    try:
        db.session.add(n)
        db.session.flush()
        sp.commit()
        return n
    except IntegrityError:
        sp.rollback()
        return None


def deliver(n, now=None, senders=None):
    senders = senders or SENDERS
    now = now or utcnow()
    n.attempts += 1
    try:
        senders[n.channel](n.recipient, n.subject, n.body)
        n.status, n.sent_at, n.last_error = "sent", now, ""
    except Exception as e:
        n.last_error = _redact(str(e) or type(e).__name__)
        if n.attempts >= MAX_ATTEMPTS:
            n.status = "dead"
        else:
            n.status = "failed"
            n.next_attempt_at = now + timedelta(seconds=min(60 * 2 ** (n.attempts - 1), 3600))
    return n


def process_pending(now=None, senders=None, limit=200):
    now = now or utcnow()
    with db.system_context():
        rows = db.session.execute(select(Notification.id, Notification.org_id).where(
            Notification.status.in_(("pending", "failed")), Notification.next_attempt_at <= now)
            .order_by(Notification.id).limit(limit)).all()
    done = 0
    for nid, org_id in rows:
        with db.tenant_context(org_id):
            n = db.session.execute(select(Notification).where(Notification.id == nid).with_for_update(skip_locked=True)).scalar_one_or_none()
            if n and n.status in ("pending", "failed"):
                deliver(n, now, senders)
                done += 1
            db.session.commit()
    return done


def sla_scan(org, now=None):
    """Alert once per breached exception per configured recipient (dedupe keys prevent spam on re-scan)."""
    now = now or utcnow()
    settings = db.session.execute(select(NotificationSetting).where(
        NotificationSetting.org_id == org.id, NotificationSetting.enabled.is_(True))).scalars().all()
    settings = [s for s in settings if not s.events or "sla_breach" in s.events]
    breached = db.session.execute(select(ExceptionRecord).where(
        ExceptionRecord.org_id == org.id, ExceptionRecord.status.in_(OPEN), ExceptionRecord.due_at < now,
        ExceptionRecord.sla_alert_sent_at.is_(None)).order_by(ExceptionRecord.id)).scalars().all()
    created = 0
    for e in breached:
        for s in settings:
            n = enqueue(org.id, s.channel, s.recipient, "SLA breach: exception #%d" % e.id,
                        "Exception #%d (%s, %s) breached its SLA (due %s). Status: %s." % (
                            e.id, e.type, e.title, e.due_at.isoformat(timespec="minutes"), e.status),
                        "sla:%d:%s:%s" % (e.id, s.channel, s.recipient), now)
            created += 1 if n else 0
        e.sla_alert_sent_at = now
        webhooks.emit(org.id, "sla.breached", {"exception_id": e.id, "type": e.type})
        audit.log(org.id, "exception.sla_breached", "exception", e.id, after={"due_at": e.due_at.isoformat()})
    return {"breached": len(breached), "notifications": created}


def sla_scan_all(now=None):
    with db.system_context():
        ids = [i for (i,) in db.session.execute(select(Organisation.id)).all()]
    out = {"breached": 0, "notifications": 0}
    for oid in ids:
        with db.tenant_context(oid):
            org = db.session.get(Organisation, oid)
            r = sla_scan(org, now)
            db.session.commit()
            out["breached"] += r["breached"]
            out["notifications"] += r["notifications"]
    return out
