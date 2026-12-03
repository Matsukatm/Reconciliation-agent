"""F19 outbound webhooks.

* Payload signed with HMAC-SHA256 over "<timestamp>.<body>" using a per-endpoint secret (shown once at creation,
  stored Fernet-encrypted). Header: X-Recon-Signature: t=<unix>,v1=<hex>. Receivers should reject |now - t| > 5 min
  (replay window) and de-duplicate on X-Recon-Event-Id.
* SSRF: URL scheme/host validated on creation AND re-resolved at every delivery; loopback, private, link-local,
  reserved, multicast and unspecified addresses are refused; redirects are never followed.
  Residual risk (DNS rebinding between check and connect) must be closed by an egress firewall - see docs/SECURITY.md.
* Delivery attempts are persisted; bounded retries with exponential backoff; manual retry for admins.
"""
import hashlib
import hmac
import ipaddress
import json
import socket
import time
import uuid
from datetime import timedelta
from urllib.parse import urlparse

import requests
from flask import current_app
from sqlalchemy import select

from .. import db
from ..models import WebhookAttempt, WebhookDelivery, WebhookEndpoint, utcnow
from ..security import ApiError
from ..utils import decrypt_secret

MAX_ATTEMPTS = 6
BASE_DELAY_S = 30
EVENT_TYPES = ("import.completed", "exception.created", "exception.status_changed", "match.confirmed",
               "sla.breached", "test.ping")


def _blocked_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or (isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10")))


def validate_url(url):
    """Raise ApiError(422) for unsafe destinations. Returns the parsed URL."""
    cfg = current_app.config
    if not isinstance(url, str) or len(url) > 500:
        raise ApiError("validation_error", "Invalid URL", 422)
    u = urlparse(url)
    allowed = ("https", "http") if cfg["ALLOW_INSECURE_WEBHOOKS"] else ("https",)
    if u.scheme not in allowed:
        raise ApiError("unsafe_url", "Webhook URL must use https", 422)
    if not u.hostname or u.username or u.password:
        raise ApiError("unsafe_url", "Webhook URL must have a host and no embedded credentials", 422)
    if u.port and u.port in (22, 23, 25, 110, 143, 3306, 5432, 6379, 11211, 27017):
        raise ApiError("unsafe_url", "Destination port not allowed", 422)
    if cfg["ALLOW_PRIVATE_WEBHOOK_TARGETS"]:
        return u
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ApiError("unsafe_url", "Webhook host cannot be resolved", 422)
    for info in infos:
        if _blocked_ip(ipaddress.ip_address(info[4][0])):
            raise ApiError("unsafe_url", "Webhook destination resolves to a private or reserved address", 422)
    return u


def sign(secret, ts, body):
    return hmac.new(secret.encode(), ("%d." % ts).encode() + body, hashlib.sha256).hexdigest()


def signature_header(secret, body, ts=None):
    ts = int(ts if ts is not None else time.time())
    return "t=%d,v1=%s" % (ts, sign(secret, ts, body))


def verify_signature(secret, header, body, tolerance=300, now=None):
    """Receiver-side helper (also used in tests / documented for integrators)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts, sig = int(parts["t"]), parts["v1"]
    except Exception:
        return False
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        return False
    return hmac.compare_digest(sig, sign(secret, ts, body))


def emit(org_id, event_type, data):
    """Queue deliveries for all active, subscribed endpoints (inside the caller's transaction)."""
    eps = db.session.execute(select(WebhookEndpoint).where(
        WebhookEndpoint.org_id == org_id, WebhookEndpoint.is_active.is_(True))).scalars().all()
    n = 0
    for ep in eps:
        if ep.events and event_type not in ep.events:
            continue
        eid = str(uuid.uuid4())
        payload = {"id": eid, "type": event_type, "created": utcnow().isoformat(), "data": data}
        db.session.add(WebhookDelivery(org_id=org_id, endpoint_id=ep.id, event_id=eid, event_type=event_type,
                                       payload_json=payload, status="pending", next_attempt_at=utcnow()))
        n += 1
    return n


def _default_http(url, data, headers, timeout):
    return requests.post(url, data=data, headers=headers, timeout=timeout, allow_redirects=False)


def deliver(delivery, now=None, http=None):
    """Perform ONE delivery attempt. Caller must have tenant context set. Returns the delivery."""
    http = http or _default_http
    now = now or utcnow()
    ep = db.session.get(WebhookEndpoint, delivery.endpoint_id)
    delivery.attempts += 1
    status_code, error, ok, fatal = None, "", False, False
    try:
        if not ep or not ep.is_active:
            raise ApiError("inactive", "endpoint inactive or deleted", 410)
        validate_url(ep.url)
        secret = decrypt_secret(ep.secret_enc, current_app.config["APP_ENCRYPTION_KEY"])
        body = json.dumps(delivery.payload_json, separators=(",", ":"), sort_keys=True).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "ReconciliationAgent-Webhook/2",
                   "X-Recon-Event-Id": delivery.event_id, "X-Recon-Event-Type": delivery.event_type,
                   "X-Recon-Signature": signature_header(secret, body, int(now.timestamp()))}
        resp = http(ep.url, body, headers, 10)
        status_code = resp.status_code
        if 200 <= status_code < 300:
            ok = True
        elif 300 <= status_code < 400:
            error = "redirect not followed (HTTP %d)" % status_code
        else:
            error = "HTTP %d" % status_code
    except ApiError as e:
        error, fatal = "blocked: %s" % e.message, True
    except Exception as e:  # network errors, timeouts - never include payload/secret
        error = "%s" % type(e).__name__
    db.session.add(WebhookAttempt(org_id=delivery.org_id, delivery_id=delivery.id, status_code=status_code,
                                  error=error[:500], created_at=now))
    delivery.last_status_code, delivery.last_error = status_code, error[:500]
    if ok:
        delivery.status = "delivered"
    elif fatal or delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = "exhausted"
    else:
        delivery.status = "failed"
        delivery.next_attempt_at = now + timedelta(seconds=min(BASE_DELAY_S * 2 ** (delivery.attempts - 1), 6 * 3600))
    return delivery


def process_due(now=None, http=None, limit=200):
    """System job: deliver everything due, per tenant. Returns number of attempts made."""
    now = now or utcnow()
    with db.system_context():
        rows = db.session.execute(select(WebhookDelivery.id, WebhookDelivery.org_id).where(
            WebhookDelivery.status.in_(("pending", "failed")), WebhookDelivery.next_attempt_at <= now)
            .order_by(WebhookDelivery.id).limit(limit)).all()
    n = 0
    for did, org_id in rows:
        with db.tenant_context(org_id):
            d = db.session.execute(select(WebhookDelivery).where(WebhookDelivery.id == did)
                                   .with_for_update(skip_locked=True)).scalar_one_or_none()
            if d is None or d.status not in ("pending", "failed"):
                db.session.rollback()
                continue
            deliver(d, now=now, http=http)
            db.session.commit()
            n += 1
    return n


def retry_manual(delivery, now=None, http=None):
    delivery.status = "failed"
    delivery.next_attempt_at = now or utcnow()
    delivery.attempts = min(delivery.attempts, MAX_ATTEMPTS - 1)  # always grants one more attempt
    return deliver(delivery, now=now, http=http)
