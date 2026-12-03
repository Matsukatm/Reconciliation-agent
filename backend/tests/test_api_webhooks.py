import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app import db
from app.api import public_api
from app.models import ApiKey, WebhookDelivery, WebhookEndpoint
from app.services import webhooks
from tests.conftest import Api, sysdb
from tests.test_workflow import BANK, LEDGER, loaded, mk_sources, upload  # noqa: F401


def mk_key(a, scopes=("transactions:read", "exceptions:read", "matches:read", "dashboard:read", "imports:write"), name="k"):
    r = a.post("/api/api-keys", json={"name": name, "scopes": list(scopes)})
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()


def bearer(app, key):
    c = Api(app)
    return lambda url, **kw: c.get(url, headers={"Authorization": "Bearer " + key}, **kw)


# ------------------------------------------------------------------ API keys
def test_key_shown_once_hashed_and_works(app, loaded):
    k = mk_key(loaded)
    assert k["key"].startswith("rak_") and k["notice"]
    listing = loaded.get("/api/api-keys").get_json()
    assert "key" not in json.dumps(listing) and listing["items"][0]["prefix"] == k["prefix"]
    secret = k["key"].split("_", 2)[2]
    with sysdb() as s:
        row = s.execute(select(ApiKey).where(ApiKey.prefix == k["prefix"])).scalar_one()
        assert secret not in (row.key_hash, row.prefix) and len(row.key_hash) == 64
    get = bearer(app, k["key"])
    loaded.post("/api/reconciliation/run")
    r = get("/api/v1/transactions?per_page=5")
    assert r.status_code == 200 and len(r.get_json()["data"]) == 5 and r.get_json()["pagination"]["total"] == 17
    assert get("/api/v1/exceptions").get_json()["pagination"]["total"] == 5
    assert get("/api/v1/dashboard").get_json()["data"]["totals"]["matched"] == 11
    assert get("/api/v1/matches?status=confirmed").status_code == 200
    assert get("/api/v1/me").get_json()["key"]["scopes"]
    assert loaded.get("/api/api-keys").get_json()["items"][0]["last_used_at"] is not None


def test_key_auth_failures(app, loaded):
    k = mk_key(loaded)
    c = Api(app)
    assert c.get("/api/v1/transactions").status_code == 401
    assert c.get("/api/v1/transactions", headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert c.get("/api/v1/transactions", headers={"Authorization": "Bearer " + k["key"][:-3] + "xyz"}).status_code == 401
    assert c.get("/api/v1/transactions", headers={"X-API-Key": k["key"]}).status_code == 200
    # a session cookie / JWT is NOT an API credential
    assert loaded.get("/api/v1/transactions").status_code == 401


def test_scopes_enforced_least_privilege(app, loaded):
    k = mk_key(loaded, scopes=["transactions:read"])
    get = bearer(app, k["key"])
    assert get("/api/v1/transactions").status_code == 200
    for url in ("/api/v1/exceptions", "/api/v1/matches", "/api/v1/dashboard", "/api/v1/me"):
        r = get(url)
        assert r.status_code == 403 and r.get_json()["error"]["code"] == "forbidden", url
    led, bank = loaded.sources
    r = Api(app).post("/api/v1/imports", headers={"Authorization": "Bearer " + k["key"]},
                      data={"source_id": str(bank), "file": (io.BytesIO(b"x"), "a.csv")}, content_type="multipart/form-data")
    assert r.status_code == 403
    assert loaded.post("/api/api-keys", json={"name": "x", "scopes": ["admin:everything"]}).status_code == 422
    assert loaded.post("/api/api-keys", json={"name": "x", "scopes": []}).status_code == 422
    assert loaded.post("/api/api-keys", json={"name": "x", "scopes": ["transactions:read"], "expires_at": "2001-01-01T00:00:00Z"}).status_code == 422


def test_revoked_and_expired_keys_rejected(app, loaded):
    k = mk_key(loaded)
    get = bearer(app, k["key"])
    assert get("/api/v1/transactions").status_code == 200
    assert loaded.post("/api/api-keys/%d/revoke" % k["id"]).get_json()["revoked_at"]
    assert get("/api/v1/transactions").status_code == 401
    k2 = mk_key(loaded, name="exp")
    with sysdb() as s:
        s.execute(text("UPDATE api_keys SET expires_at = now() - interval '1 minute' WHERE id=:i"), {"i": k2["id"]})
    assert bearer(app, k2["key"])("/api/v1/transactions").status_code == 401


def test_key_is_tenant_bound(app, loaded, org2):
    other = Api(app)
    other.login(org2["admin_email"])
    k2 = mk_key(other)
    assert bearer(app, k2["key"])("/api/v1/transactions").get_json()["pagination"]["total"] == 0
    k1 = mk_key(loaded)
    tid = loaded.get("/api/transactions").get_json()["items"][0]["id"]
    assert bearer(app, k2["key"])("/api/v1/transactions/%d" % tid).status_code == 404
    assert bearer(app, k1["key"])("/api/v1/transactions/%d" % tid).status_code == 200
    # org2 admin cannot revoke / list org1 keys
    assert other.post("/api/api-keys/%d/revoke" % k1["id"]).status_code == 404
    assert k1["prefix"] not in json.dumps(other.get("/api/api-keys").get_json())


def test_key_management_is_admin_only(app, org1, role_api):
    off = role_api(org1["org_id"], "officer")
    assert off.get("/api/api-keys").status_code == 403
    assert off.post("/api/api-keys", json={"name": "x", "scopes": ["transactions:read"]}).status_code == 403


def test_public_import_idempotent_and_rate_limit(app, loaded, monkeypatch):
    k = mk_key(loaded)
    led, bank = loaded.sources
    extra = BANK + "ZZ9,2026-11-10,,5.00,A,n,\n"
    hdr = {"Authorization": "Bearer " + k["key"]}
    c = Api(app)
    mk = lambda: c.post("/api/v1/imports", headers=hdr, data={"source_id": str(bank), "file": (io.BytesIO(extra.encode()), "a.csv")},
                        content_type="multipart/form-data")
    r1, r2 = mk(), mk()
    assert (r1.status_code, r2.status_code) == (201, 200) and r2.get_json()["data"]["duplicate_file"] is True
    assert r1.get_json()["data"]["accepted"] == 1
    from app import ratelimit
    ratelimit.reset()
    app.config["RATELIMIT_ENABLED"] = True
    monkeypatch.setattr(public_api, "RATE_LIMIT_PER_MIN", 3)
    try:
        codes = [c.get("/api/v1/me", headers=hdr).status_code for _ in range(5)]
        assert codes == [200, 200, 200, 429, 429]
    finally:
        app.config["RATELIMIT_ENABLED"] = False
        ratelimit.reset()


# ------------------------------------------------------------------ webhooks
class FakeHttp:
    def __init__(self, status=200):
        self.status, self.calls = status, []

    def __call__(self, url, data, headers, timeout):
        self.calls.append((url, data, headers))
        if isinstance(self.status, Exception):
            raise self.status
        return SimpleNamespace(status_code=self.status)


@pytest.fixture()
def allow_private(app):
    app.config["ALLOW_PRIVATE_WEBHOOK_TARGETS"] = True
    app.config["ALLOW_INSECURE_WEBHOOKS"] = True
    yield
    app.config["ALLOW_PRIVATE_WEBHOOK_TARGETS"] = False
    app.config["ALLOW_INSECURE_WEBHOOKS"] = False


@pytest.mark.parametrize("url", ["http://example.com/hook", "https://127.0.0.1/x", "https://localhost/x", "https://169.254.169.254/latest",
                                 "https://10.0.0.5/x", "https://192.168.1.10/x", "https://[::1]/x", "https://user:pw@1.2.3.4/x",
                                 "https://0.0.0.0/x", "https://100.64.0.1/x", "ftp://1.2.3.4/x", "https://1.2.3.4:6379/x", "not a url", ""])
def test_ssrf_unsafe_urls_rejected(admin_api, url):
    r = admin_api.post("/api/webhooks", json={"url": url})
    assert r.status_code == 422, (url, r.get_data(as_text=True))


def test_webhook_signature_and_replay_defence(app, admin_api, allow_private):
    r = admin_api.post("/api/webhooks", json={"url": "https://127.0.0.1:9/hook", "events": ["test.ping"]})
    assert r.status_code == 201
    ep = r.get_json()
    assert ep["secret"].startswith("whsec_") and "secret" not in json.dumps(admin_api.get("/api/webhooks").get_json())
    with sysdb() as s:  # secret stored encrypted, never in clear
        assert ep["secret"] not in s.execute(select(WebhookEndpoint.secret_enc).where(WebhookEndpoint.id == ep["id"])).scalar()
    http = FakeHttp(200)
    with app.app_context():
        d = SimpleNamespace()
    admin_api.post("/api/webhooks/%d/test" % ep["id"])  # real network attempt to closed port -> failed, no crash
    dl = admin_api.get("/api/webhooks/%d/deliveries" % ep["id"]).get_json()["items"][0]
    assert dl["status"] == "failed" and dl["attempts"] == 1
    with app.app_context():
        n = webhooks.process_due(datetime.now(timezone.utc) + timedelta(hours=1), http=http)
    assert n == 1 and len(http.calls) == 1
    url, body, headers = http.calls[0]
    ts = int(headers["X-Recon-Signature"].split(",")[0][2:])
    assert webhooks.verify_signature(ep["secret"], headers["X-Recon-Signature"], body, now=ts)
    assert not webhooks.verify_signature(ep["secret"], headers["X-Recon-Signature"], body + b" ", now=ts)  # tampered
    assert not webhooks.verify_signature("whsec_wrong", headers["X-Recon-Signature"], body, now=ts)
    assert not webhooks.verify_signature(ep["secret"], headers["X-Recon-Signature"], body, now=ts + 3600)  # replay window
    assert webhooks.verify_signature(ep["secret"], headers["X-Recon-Signature"], body, now=ts + 60)
    assert headers["X-Recon-Event-Id"] == json.loads(body)["id"] and headers["X-Recon-Event-Type"] == "test.ping"
    assert admin_api.get("/api/webhooks/%d/deliveries" % ep["id"]).get_json()["items"][0]["status"] == "delivered"


def test_retry_backoff_exhaustion_and_manual_retry(app, org1, admin_api, allow_private, role_api):
    ep = admin_api.post("/api/webhooks", json={"url": "https://127.0.0.1:9/hook"}).get_json()
    led, bank = mk_sources(admin_api)
    upload(admin_api, bank, BANK)  # emits import.completed -> pending delivery
    http = FakeHttp(500)
    t = datetime.now(timezone.utc)
    delays = []
    with app.app_context():
        for i in range(webhooks.MAX_ATTEMPTS):
            webhooks.process_due(t, http=http)
            d = admin_api.get("/api/webhooks/%d/deliveries" % ep["id"]).get_json()["items"][0]
            if d["status"] == "failed":
                nxt = datetime.fromisoformat(d["next_attempt_at"])
                delays.append((nxt - t).total_seconds())
                t = nxt + timedelta(seconds=1)
    d = admin_api.get("/api/webhooks/%d/deliveries" % ep["id"]).get_json()["items"][0]
    assert d["status"] == "exhausted" and d["attempts"] == webhooks.MAX_ATTEMPTS and len(d["history"]) == webhooks.MAX_ATTEMPTS
    assert delays == [30, 60, 120, 240, 480]  # exponential backoff
    assert d["last_status_code"] == 500
    # nothing more happens automatically
    with app.app_context():
        assert webhooks.process_due(t + timedelta(days=1), http=http) == 0
    # officer may not retry; admin may (endpoint now healthy)
    assert role_api(org1["org_id"], "officer").post("/api/webhooks/deliveries/%d/retry" % d["id"]).status_code == 403
    webhooks.deliver  # noqa
    app.config["ALLOW_PRIVATE_WEBHOOK_TARGETS"] = True
    r = admin_api.post("/api/webhooks/deliveries/%d/retry" % d["id"])
    assert r.status_code == 200 and r.get_json()["attempts"] >= webhooks.MAX_ATTEMPTS  # real attempt to closed port fails safely


def test_event_filtering_redirects_and_delivery_time_ssrf(app, admin_api, allow_private):
    a = admin_api.post("/api/webhooks", json={"url": "https://127.0.0.1:9/a", "events": ["exception.created"]}).get_json()
    b = admin_api.post("/api/webhooks", json={"url": "https://127.0.0.1:9/b", "events": ["import.completed"]}).get_json()
    led, bank = mk_sources(admin_api)
    upload(admin_api, bank, BANK)
    assert admin_api.get("/api/webhooks/%d/deliveries" % a["id"]).get_json()["total"] == 0
    assert admin_api.get("/api/webhooks/%d/deliveries" % b["id"]).get_json()["total"] == 1
    http = FakeHttp(302)
    with app.app_context():
        webhooks.process_due(datetime.now(timezone.utc) + timedelta(minutes=1), http=http)
    d = admin_api.get("/api/webhooks/%d/deliveries" % b["id"]).get_json()["items"][0]
    assert d["status"] == "failed" and "redirect not followed" in d["last_error"]
    # endpoint re-pointed at a private target AFTER creation (DNS-rebinding style) is blocked at delivery time
    app.config["ALLOW_PRIVATE_WEBHOOK_TARGETS"] = False
    with sysdb() as s:
        s.execute(text("UPDATE webhook_endpoints SET url='https://10.1.2.3/x' WHERE id=:i"), {"i": b["id"]})
    http2 = FakeHttp(200)
    with app.app_context():
        webhooks.process_due(datetime.now(timezone.utc) + timedelta(days=1), http=http2)
    d = admin_api.get("/api/webhooks/%d/deliveries" % b["id"]).get_json()["items"][0]
    assert d["status"] == "exhausted" and "blocked" in d["last_error"] and http2.calls == []


def test_webhook_tenant_isolation_and_permissions(app, org1, org2, admin_api, allow_private, role_api):
    ep = admin_api.post("/api/webhooks", json={"url": "https://127.0.0.1:9/a"}).get_json()
    other = Api(app)
    other.login(org2["admin_email"])
    assert other.get("/api/webhooks").get_json()["items"] == []
    assert other.patch("/api/webhooks/%d" % ep["id"], json={"is_active": False}).status_code == 404
    assert other.delete("/api/webhooks/%d" % ep["id"]).status_code == 404
    assert other.get("/api/webhooks/%d/deliveries" % ep["id"]).status_code == 404
    assert other.post("/api/webhooks/%d/test" % ep["id"]).status_code == 404
    assert role_api(org1["org_id"], "officer").post("/api/webhooks", json={"url": "https://127.0.0.1:9/a"}).status_code == 403
    assert admin_api.patch("/api/webhooks/%d" % ep["id"], json={"events": ["bogus"]}).status_code == 422
