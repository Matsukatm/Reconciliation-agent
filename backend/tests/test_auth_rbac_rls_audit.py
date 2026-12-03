import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from app import audit, db, ratelimit
from app.models import User
from tests.conftest import APP_URL, OWNER_URL, PASSWORD, Api, sysdb


# ---------------------------------------------------------------- authentication
def test_login_sets_httponly_cookies_and_me_works(app, org1):
    a = Api(app)
    r = a.login(org1["admin_email"])
    cookies = r.headers.getlist("Set-Cookie")
    assert any(c.startswith("access_token=") and "HttpOnly" in c for c in cookies)
    assert any(c.startswith("refresh_token=") and "HttpOnly" in c for c in cookies)
    assert any(c.startswith("csrf_token=") and "HttpOnly" not in c for c in cookies)
    me = a.get("/api/auth/me").get_json()
    assert me["user"]["email"] == org1["admin_email"] and me["user"]["role"] == "admin"
    assert "password_hash" not in str(me)
    assert "audit:read" in me["permissions"]


def test_password_is_argon2id(app, org1):
    with sysdb() as s:
        u = s.get(User, org1["admin_id"])
        assert u.password_hash.startswith("$argon2id$")


def test_wrong_password_and_unknown_user_same_error(app, org1):
    a = Api(app)
    r1 = a.post("/api/auth/login", json={"email": org1["admin_email"], "password": "wrong-password-1"})
    r2 = a.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-1"})
    assert r1.status_code == r2.status_code == 401
    assert r1.get_json() == r2.get_json()


def test_unauthenticated_requests_rejected(api):
    for url in ("/api/auth/me", "/api/org", "/api/users"):
        assert api.get(url).status_code == 401


def test_csrf_required_for_cookie_auth(admin_api):
    r = admin_api.post("/api/users", json={"email": "x@example.com", "password": PASSWORD, "role": "officer"}, csrf=False)
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "csrf_failed"
    r = admin_api.post("/api/users", json={"email": "x@example.com", "password": PASSWORD, "role": "officer"},
                       headers={"X-CSRF-Token": "forged"}, csrf=False)
    assert r.status_code == 403


def test_refresh_rotation_and_reuse_detection(app, org1):
    a = Api(app)
    a.login(org1["admin_email"])
    old = a.c.get_cookie("refresh_token", path="/api/auth").value
    r = a.post("/api/auth/refresh")
    assert r.status_code == 200
    new = a.c.get_cookie("refresh_token", path="/api/auth").value
    assert new != old
    # replay of the rotated token: rejected and the whole family is revoked
    a.c.set_cookie("refresh_token", old, path="/api/auth")
    assert a.post("/api/auth/refresh").status_code == 401
    a.c.set_cookie("refresh_token", new, path="/api/auth")
    assert a.post("/api/auth/refresh").status_code == 401


def test_logout_revokes_refresh_token(app, org1):
    a = Api(app)
    a.login(org1["admin_email"])
    tok = a.c.get_cookie("refresh_token", path="/api/auth").value
    assert a.post("/api/auth/logout").status_code == 200
    a.c.set_cookie("refresh_token", tok, path="/api/auth")
    a.c.set_cookie("csrf_token", "x", path="/")
    assert a.post("/api/auth/refresh", headers={"X-CSRF-Token": "x"}, csrf=False).status_code == 401


def test_expired_or_garbage_token_rejected(app):
    a = Api(app)
    r = a.get("/api/auth/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert r.status_code == 401


def test_login_throttling(app, org1):
    ratelimit.reset()
    app.config["RATELIMIT_ENABLED"] = True
    try:
        a = Api(app)
        codes = [a.post("/api/auth/login", json={"email": org1["admin_email"], "password": "bad-password-1"}).status_code
                 for _ in range(12)]
        assert codes[:10] == [401] * 10 and 429 in codes[10:]
    finally:
        app.config["RATELIMIT_ENABLED"] = False
        ratelimit.reset()


def test_change_password_revokes_old_sessions(app, org1):
    a1, a2 = Api(app), Api(app)
    a1.login(org1["admin_email"])
    a2.login(org1["admin_email"])
    r = a1.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "NewPassw0rd!xyz"})
    assert r.status_code == 200
    assert a1.get("/api/auth/me").status_code == 200  # re-issued cookies
    assert a2.get("/api/auth/me").status_code == 401  # other session invalidated


def test_weak_password_rejected(admin_api):
    r = admin_api.post("/api/users", json={"email": "w@example.com", "password": "short1", "role": "officer"})
    assert r.status_code == 422


# ---------------------------------------------------------------- RBAC
def test_role_permissions_matrix(app, org1, role_api):
    auditor, officer, approver = (role_api(org1["org_id"], r) for r in ("auditor", "officer", "approver"))
    # only admin may manage users / org
    for a in (auditor, officer, approver):
        assert a.get("/api/users").status_code == 403
        assert a.patch("/api/org", json={"name": "Hacked"}).status_code == 403
        assert a.post("/api/users", json={"email": "z@example.com", "password": PASSWORD, "role": "admin"}).status_code == 403
    # everyone may read the org
    for a in (auditor, officer, approver):
        assert a.get("/api/org").status_code == 200


def test_admin_user_management_and_session_revocation(app, org1, admin_api):
    r = admin_api.post("/api/users", json={"email": "new.officer@example.com", "password": PASSWORD, "role": "officer"})
    assert r.status_code == 201
    uid = r.get_json()["id"]
    assert admin_api.post("/api/users", json={"email": "new.officer@example.com", "password": PASSWORD,
                                              "role": "officer"}).status_code == 409
    u = Api(app)
    u.login("new.officer@example.com")
    assert u.get("/api/auth/me").status_code == 200
    assert admin_api.patch("/api/users/%d" % uid, json={"is_active": False}).status_code == 200
    assert u.get("/api/auth/me").status_code == 401  # outstanding token revoked immediately
    assert Api(app).post("/api/auth/login", json={"email": "new.officer@example.com", "password": PASSWORD}).status_code == 401


def test_no_self_demotion_or_deactivation_and_last_admin(app, org1, admin_api):
    me = admin_api.get("/api/auth/me").get_json()["user"]["id"]
    assert admin_api.patch("/api/users/%d" % me, json={"role": "officer"}).status_code == 403
    assert admin_api.patch("/api/users/%d" % me, json={"is_active": False}).status_code == 403
    # second admin may demote the first, but then the remaining admin is protected
    r = admin_api.post("/api/users", json={"email": "admin2@example.com", "password": PASSWORD, "role": "admin"})
    a2 = Api(app)
    a2.login("admin2@example.com")
    assert a2.patch("/api/users/%d" % me, json={"role": "officer"}).status_code == 200
    assert a2.patch("/api/users/%d" % r.get_json()["id"], json={"role": "officer"}).status_code == 403  # self


def test_invalid_input_rejected(admin_api):
    assert admin_api.post("/api/users", json={"email": "bad", "password": PASSWORD, "role": "officer"}).status_code == 422
    assert admin_api.post("/api/users", json={"email": "a@b.co", "password": PASSWORD, "role": "root"}).status_code == 422
    assert admin_api.patch("/api/org", json={"timezone": "Mars/Base"}).status_code == 422
    assert admin_api.patch("/api/org", json={"sla_hours": "x"}).status_code == 422
    assert admin_api.patch("/api/org", json={"matching": {"nope": 1}}).status_code == 422
    assert admin_api.post("/api/users", data="not json", content_type="application/json").status_code == 400


# ---------------------------------------------------------------- tenant isolation (API)
def test_cross_tenant_user_access_denied(app, org1, org2, admin_api):
    other = Api(app)
    other.login(org2["admin_email"])
    # org2 admin cannot see or touch org1 users
    ids1 = [u["id"] for u in admin_api.get("/api/users").get_json()["items"]]
    ids2 = [u["id"] for u in other.get("/api/users").get_json()["items"]]
    assert ids1 and ids2 and not set(ids1) & set(ids2)
    assert other.patch("/api/users/%d" % ids1[0], json={"role": "auditor"}).status_code == 404
    assert other.post("/api/users/%d/reset-password" % ids1[0], json={"new_password": "Abcdefghij12"}).status_code == 404


# ---------------------------------------------------------------- RLS (database level, separate connections)
def _app_conn():
    return create_engine(APP_URL).connect()


def test_rls_isolates_tenants_at_database_level(app, org1, org2):
    with _app_conn() as c:
        tx = c.begin()
        # no context at all -> nothing visible
        assert c.execute(text("SELECT count(*) FROM users")).scalar() == 0
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org1["org_id"])})
        rows = c.execute(text("SELECT DISTINCT org_id FROM users")).all()
        assert [r[0] for r in rows] == [org1["org_id"]]
        assert c.execute(text("SELECT count(*) FROM organisations")).scalar() == 1
        # cannot write into another tenant
        with pytest.raises(DBAPIError):
            c.execute(text("INSERT INTO sources (org_id,name,type,mapping,currency,is_active,is_demo,created_at) "
                           "VALUES (:o,'x','bank','{}','KES',true,false,now())"), {"o": org2["org_id"]})
        tx.rollback()
    with _app_conn() as c:
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org1["org_id"])})
        # UPDATE/DELETE of another tenant's rows silently affects zero rows
        assert c.execute(text("UPDATE users SET role='auditor' WHERE org_id=:o"), {"o": org2["org_id"]}).rowcount == 0
        assert c.execute(text("DELETE FROM users WHERE org_id=:o"), {"o": org2["org_id"]}).rowcount == 0
        tx.rollback()


def test_app_role_is_not_privileged():
    with _app_conn() as c:
        r = c.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user")).one()
        assert r == (False, False)


# ---------------------------------------------------------------- audit chain
def test_audit_chain_valid_after_activity_and_detects_tamper(app, org1, admin_api, owner_engine):
    admin_api.post("/api/users", json={"email": "aud1@example.com", "password": PASSWORD, "role": "auditor"})
    admin_api.patch("/api/org", json={"sla_hours": 48})
    with sysdb():
        res = audit.verify_chain(org1["org_id"])
    assert res["ok"] and res["checked"] >= 3
    # application role cannot modify or delete audit rows
    with _app_conn() as c:
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org1["org_id"])})
        with pytest.raises(DBAPIError):
            c.execute(text("UPDATE audit_log SET action='x' WHERE org_id=:o"), {"o": org1["org_id"]})
        tx.rollback()
    with _app_conn() as c:
        tx = c.begin()
        c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org1["org_id"])})
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM audit_log WHERE org_id=:o"), {"o": org1["org_id"]})
        tx.rollback()
    # privileged tamper (DBA disables the trigger) is DETECTED by chain verification
    with owner_engine.connect() as c:
        c.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        c.execute(text("UPDATE audit_log SET action='tampered' WHERE org_id=:o AND seq=2"), {"o": org1["org_id"]})
        c.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))
    with sysdb():
        res = audit.verify_chain(org1["org_id"])
    assert not res["ok"] and res["first_bad_seq"] == 2 and "altered" in res["reason"]


def test_audit_detects_mid_chain_deletion(app, org2, owner_engine):
    a = Api(app)
    a.login(org2["admin_email"])
    a.patch("/api/org", json={"sla_hours": 10})
    a.patch("/api/org", json={"sla_hours": 11})
    with owner_engine.connect() as c:
        c.execute(text("ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only"))
        c.execute(text("DELETE FROM audit_log WHERE org_id=:o AND seq=2"), {"o": org2["org_id"]})
        c.execute(text("ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only"))
    with sysdb():
        res = audit.verify_chain(org2["org_id"])
    assert not res["ok"] and "gap" in res["reason"]


def test_audit_chains_are_per_tenant(app, make_org):
    o1, o2 = make_org(), make_org()
    with sysdb():
        r1, r2 = audit.verify_chain(o1["org_id"]), audit.verify_chain(o2["org_id"])
    assert r1["ok"] and r2["ok"] and r1["head_hash"] != r2["head_hash"]
