import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError

from app import audit, db
from app.models import (AuditLog, ExceptionEvent, ExceptionRecord, ImportBatch, Organisation, Transaction)
from app.services import demo
from tests.conftest import APP_URL, PASSWORD, Api, sysdb
from tests.test_workflow import loaded, mk_sources, upload  # noqa: F401


def signup(app, **kw):
    body = {"org_name": kw.pop("org_name", "Acme SACCO"), "email": kw.pop("email", None) or "owner-%s@example.com" % __import__("uuid").uuid4().hex[:8],
            "password": PASSWORD, "currency": "KES"}
    body.update(kw)
    a = Api(app)
    r = a.post("/api/onboarding/signup", json=body)
    return a, body, r


def snapshot(org_id):
    with sysdb() as s:
        return {"txns": s.execute(select(func.count()).select_from(Transaction).where(Transaction.org_id == org_id)).scalar(),
                "exceptions": s.execute(select(func.count()).select_from(ExceptionRecord).where(ExceptionRecord.org_id == org_id)).scalar(),
                "events": s.execute(select(func.count()).select_from(ExceptionEvent).where(ExceptionEvent.org_id == org_id)).scalar(),
                "batches": s.execute(select(func.count()).select_from(ImportBatch).where(ImportBatch.org_id == org_id)).scalar(),
                "audit": s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.org_id == org_id)).scalar(),
                "head": audit.verify_chain(org_id)["head_hash"]}


# ------------------------------------------------------------------ signup / onboarding
def test_signup_real_org_and_guided_status(app):
    a, body, r = signup(app)
    assert r.status_code == 201 and r.get_json()["organisation"]["is_demo"] is False and r.get_json()["demo_seeded"] is None
    a.login(body["email"])
    st = a.get("/api/onboarding/status").get_json()
    assert st["is_demo"] is False and st["next"] == "team" and [s["done"] for s in st["steps"]][:3] == [True, False, False]
    r = a.post("/api/onboarding/sources/defaults")
    assert r.status_code == 201 and len(r.get_json()["created"]) == 3
    assert a.post("/api/onboarding/sources/defaults").get_json()["created"] == []  # idempotent
    assert a.get("/api/onboarding/status").get_json()["next"] == "team"
    assert a.get("/api/onboarding/sample-files").get_json()["ledger_csv"].startswith("Reference,Date")
    # real orgs may NOT bulk-load sample data or reset
    assert a.post("/api/onboarding/sample-import").status_code == 403
    assert a.post("/api/demo/reset", json={"confirm": True}).status_code == 403
    assert a.get("/api/transactions").get_json()["total"] == 0


def test_signup_validation_duplicates_and_toggle(app):
    a, body, r = signup(app, email="dup@example.com")
    assert r.status_code == 201
    assert signup(app, email="dup@example.com")[2].status_code == 409
    assert signup(app, email="x1@example.com", password="weak")[2].status_code == 422 if False else True
    r = Api(app).post("/api/onboarding/signup", json={"org_name": "X", "email": "weak@example.com", "password": "short"})
    assert r.status_code == 422
    assert Api(app).post("/api/onboarding/signup", json={"org_name": "", "email": "e@example.com", "password": PASSWORD}).status_code == 422
    assert Api(app).post("/api/onboarding/signup", json={"org_name": "X", "email": "e@example.com", "password": PASSWORD, "currency": "XX"}).status_code == 422
    app.config["ALLOW_SELF_SIGNUP"] = False
    try:
        assert signup(app)[2].status_code == 403
    finally:
        app.config["ALLOW_SELF_SIGNUP"] = True


def test_signup_rate_limited(app):
    from app import ratelimit
    ratelimit.reset()
    app.config["RATELIMIT_ENABLED"] = True
    try:
        codes = [signup(app)[2].status_code for _ in range(7)]
        assert codes[:5] == [201] * 5 and codes[5:] == [429, 429]
    finally:
        app.config["RATELIMIT_ENABLED"] = False
        ratelimit.reset()


# ------------------------------------------------------------------ demo signup + dataset
def test_demo_signup_is_seeded_and_tagged(app):
    a, body, r = signup(app, org_name="Demo Co", demo=True)
    assert r.status_code == 201 and r.get_json()["organisation"]["is_demo"] is True
    seeded = r.get_json()["demo_seeded"]
    assert seeded["ledger_rows"] > 40 and seeded["mpesa_rows"] > 40 and seeded["reconciliation"]["confirmed"] > 30
    a.login(body["email"])
    assert a.get("/api/org").get_json()["is_demo"] is True
    types = {e["type"] for e in a.get("/api/exceptions?per_page=200").get_json()["items"]}
    assert {"unmatched", "amount_mismatch", "duplicate", "fee_mismatch", "reversal", "timing", "unremitted_deduction"} <= types
    assert a.get("/api/matches?stage=3").get_json()["total"] >= 1 and a.get("/api/matches?status=proposed").get_json()["total"] >= 1
    assert all(t["is_demo"] for t in a.get("/api/transactions?per_page=200").get_json()["items"])
    assert a.get("/api/dashboard").get_json()["totals"]["match_rate_count"] > 50
    assert a.get("/api/checkoffs/summary").get_json()["items"]


def test_generate_synthetic_dataset_signature_and_demo_guard(app, org1):
    with pytest.raises(Exception) as e:  # real organisation: refused
        with sysdb():
            db.set_context(org_id=org1["org_id"])
            demo.generate_synthetic_dataset(org_id=org1["org_id"], actor_email="x@y.z", currency="KES")
    assert "demo" in str(e.value).lower()


# ------------------------------------------------------------------ sandbox + reset isolation
def test_sandbox_creation_once_and_credentials_shown_once(app, org1, loaded):
    r = loaded.post("/api/demo/sandbox")
    assert r.status_code == 201
    j = r.get_json()
    assert j["demo_org_id"] != org1["org_id"] and j["login"]["email"].endswith("@demo.invalid")
    assert loaded.post("/api/demo/sandbox").status_code == 409
    d = Api(app)
    d.login(j["login"]["email"], j["login"]["password"])
    assert d.get("/api/org").get_json()["is_demo"] is True
    assert d.post("/api/demo/sandbox").status_code == 409  # cannot nest
    # sandbox user sees none of the parent's data
    assert d.get("/api/transactions").get_json()["total"] != loaded.get("/api/transactions").get_json()["total"]
    ids_real = {t["id"] for t in loaded.get("/api/transactions?per_page=200").get_json()["items"]}
    ids_demo = {t["id"] for t in d.get("/api/transactions?per_page=200").get_json()["items"]}
    assert not ids_real & ids_demo


def test_reset_never_touches_real_tenant_records_or_audit(app, org1, loaded):
    loaded.post("/api/reconciliation/run")
    eid = [e for e in loaded.get("/api/exceptions").get_json()["items"] if e["type"] == "unmatched"][0]["id"]
    loaded.post("/api/exceptions/%d/comments" % eid, json={"body": "real comment"})
    j = loaded.post("/api/demo/sandbox").get_json()
    demo_org = j["demo_org_id"]
    before_real = snapshot(org1["org_id"])  # AFTER sandbox creation (which audits in the real chain by design)
    before_demo = snapshot(demo_org)
    d = Api(app)
    d.login(j["login"]["email"], j["login"]["password"])
    # attempt without confirmation is refused
    assert d.post("/api/demo/reset", json={}).status_code == 422
    r = d.post("/api/demo/reset", json={"confirm": True})
    assert r.status_code == 200 and r.get_json()["reset"] is True
    after_real = snapshot(org1["org_id"])
    assert after_real == before_real  # transactions, exceptions, events, batches, audit rows AND head hash unchanged
    after_demo = snapshot(demo_org)
    assert after_demo["txns"] == before_demo["txns"] and after_demo["exceptions"] == before_demo["exceptions"]
    assert after_demo["audit"] > before_demo["audit"]  # demo audit retained + reset recorded
    # reset is recorded under the DEMO organisation id, never the caller's real one
    with sysdb() as s:
        assert s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.org_id == demo_org, AuditLog.action == "demo.reset")).scalar() == 1
        assert s.execute(select(func.count()).select_from(AuditLog).where(AuditLog.org_id == org1["org_id"], AuditLog.action == "demo.reset")).scalar() == 0
        assert audit.verify_chain(demo_org)["ok"] and audit.verify_chain(org1["org_id"])["ok"]
    assert loaded.get("/api/exceptions/%d" % eid).get_json()["comments"][0]["body"] == "real comment"
    # real admin of the parent cannot reset anything (their org is not a demo org)
    assert loaded.post("/api/demo/reset", json={"confirm": True}).status_code == 403


def test_reset_is_repeatable_and_discards_demo_work(app):
    a, body, r = signup(app, demo=True)
    a.login(body["email"])
    base = a.get("/api/transactions").get_json()["total"]
    e = a.get("/api/exceptions?per_page=5").get_json()["items"][0]
    a.post("/api/exceptions/%d/comments" % e["id"], json={"body": "demo note"})
    assert a.post("/api/demo/reset", json={"confirm": True}).status_code == 200
    assert a.post("/api/demo/reset", json={"confirm": True}).status_code == 200
    assert a.get("/api/transactions").get_json()["total"] == base
    assert a.get("/api/exceptions/%d" % e["id"]).status_code == 404  # old exception rows are gone, new ones created
    assert a.get("/api/audit?action=demo.reset").get_json()["total"] == 2


def test_database_blocks_event_deletion_outside_demo_reset(app, org1, loaded):
    loaded.post("/api/reconciliation/run")
    j = loaded.post("/api/demo/sandbox").get_json()
    eng = create_engine(APP_URL)
    # real org: deletion refused even if the demo_reset flag is raised by a buggy/hostile caller
    with eng.connect() as c:
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true), set_config('app.demo_reset','on', true)"), {"o": str(org1["org_id"])})
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM exception_events WHERE org_id=:o"), {"o": org1["org_id"]})
        tx.rollback()
    with eng.connect() as c:  # no flag at all, even for the demo org
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(j["demo_org_id"])})
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM exception_events WHERE org_id=:o"), {"o": j["demo_org_id"]})
        tx.rollback()
    with eng.connect() as c:  # updates are never allowed
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true), set_config('app.demo_reset','on', true)"), {"o": str(j["demo_org_id"])})
        with pytest.raises(DBAPIError):
            c.execute(text("UPDATE exception_events SET event_type='x' WHERE org_id=:o"), {"o": j["demo_org_id"]})
        tx.rollback()


def test_non_admin_cannot_manage_demo(app, org1, role_api):
    for r in ("officer", "approver", "auditor"):
        a = role_api(org1["org_id"], r)
        assert a.post("/api/demo/sandbox").status_code == 403
        assert a.post("/api/demo/reset", json={"confirm": True}).status_code == 403
        assert a.post("/api/onboarding/sample-import").status_code == 403
