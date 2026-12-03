"""Test harness. Runs against a REAL PostgreSQL: schema built by Alembic as the owner role, the app connects as the
non-owner `recon_app` role so Row-Level Security is genuinely exercised."""
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

PG_HOST = os.environ.get("TEST_PG_HOST", "localhost")
OWNER_URL = os.environ.get("TEST_OWNER_URL", "postgresql+psycopg2://recon_owner:ownerpass@%s:5432/recon_test" % PG_HOST)
APP_URL = os.environ.get("TEST_APP_URL", "postgresql+psycopg2://recon_app:apppass@%s:5432/recon_test" % PG_HOST)
os.environ.update({"DATABASE_URL": APP_URL, "MIGRATION_DATABASE_URL": OWNER_URL, "APP_ENV": "test",
                   "UPLOAD_DIR": "/tmp/recon_test_uploads", "REDIS_URL": "", "CELERY_EAGER": "true",
                   "RATELIMIT_ENABLED": "false", "ALLOW_PRIVATE_WEBHOOK_TARGETS": "false"})

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, text

from app import create_app, db, ratelimit
from app.services import tenants

PASSWORD = "Passw0rd!long1"
BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def owner_engine():
    eng = create_engine(OWNER_URL, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = AlembicConfig(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def app(owner_engine):
    return create_app({"TESTING": True, "RATELIMIT_ENABLED": False})


class Api:
    """Thin wrapper over the Flask test client that mirrors the browser (cookies + CSRF header)."""

    def __init__(self, app):
        self.app = app
        self.c = app.test_client()

    def req(self, method, url, json=None, headers=None, csrf=True, **kw):
        headers = dict(headers or {})
        ck = self.c.get_cookie("csrf_token")
        if csrf and ck and method not in ("GET", "HEAD", "OPTIONS"):
            headers.setdefault("X-CSRF-Token", ck.value)
        return self.c.open(url, method=method, json=json, headers=headers, **kw)

    def get(self, url, **kw):
        return self.req("GET", url, **kw)

    def post(self, url, json=None, **kw):
        return self.req("POST", url, json=json, **kw)

    def patch(self, url, json=None, **kw):
        return self.req("PATCH", url, json=json, **kw)

    def delete(self, url, **kw):
        return self.req("DELETE", url, **kw)

    def login(self, email, password=PASSWORD):
        r = self.post("/api/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, r.get_data(as_text=True)
        return r


@pytest.fixture()
def api(app):
    ratelimit.reset()
    return Api(app)


@contextmanager
def sysdb():
    """Direct DB access in system context for test setup; always commits and releases the session."""
    db.set_context(system=True)
    try:
        yield db.session
        db.session.commit()
    finally:
        db.session.remove()


def _uniq(p):
    return "%s-%s" % (p, uuid.uuid4().hex[:8])


@pytest.fixture()
def make_org(app):
    """Create an organisation with an admin; returns a dict with ids and credentials."""
    def _make(name=None, currency="KES", is_demo=False):
        name = name or _uniq("Org")
        email = "admin-%s@example.com" % uuid.uuid4().hex[:8]
        org, user = tenants.create_organisation(name, currency, email, PASSWORD, is_demo=is_demo)
        db.session.commit()
        db.session.remove()
        return {"org_id": org.id, "admin_email": email, "admin_id": user.id, "name": name}
    return _make


@pytest.fixture()
def make_user(app):
    from app.models import User
    from app.security import hash_password

    def _make(org_id, role, email=None):
        email = email or "%s-%s@example.com" % (role, uuid.uuid4().hex[:8])
        with sysdb() as s:
            u = User(org_id=org_id, email=email, password_hash=hash_password(PASSWORD), role=role)
            s.add(u)
            s.flush()
            uid = u.id
        return {"id": uid, "email": email, "role": role}
    return _make


@pytest.fixture()
def org1(make_org):
    return make_org()


@pytest.fixture()
def org2(make_org):
    return make_org()


@pytest.fixture()
def admin_api(app, org1):
    a = Api(app)
    a.login(org1["admin_email"])
    a.org = org1
    return a


@pytest.fixture()
def role_api(app, make_user):
    """Factory: logged-in API client for a given role inside a given org."""
    def _make(org_id, role):
        u = make_user(org_id, role)
        a = Api(app)
        a.login(u["email"])
        a.user = u
        return a
    return _make
