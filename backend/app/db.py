"""Database engine, scoped session and tenant context (feeds PostgreSQL RLS).

Every transaction begun on a Session sets the transaction-local GUCs `app.org_id` and
`app.system`; RLS policies read them. `system` mode is only used for pre-auth lookups
(login, API-key resolution, Daraja token resolution, onboarding) and for Celery scans.
"""
from contextlib import contextmanager
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker, Session


class Base(DeclarativeBase):
    pass


engine = None
session = scoped_session(sessionmaker(autoflush=True, expire_on_commit=False))

_SET_CTX = text("SELECT set_config('app.org_id', :o, true), set_config('app.system', :s, true)")


@event.listens_for(Session, "after_begin")
def _apply_context(sess, transaction, connection):
    org = sess.info.get("org_id")
    connection.execute(_SET_CTX, {"o": str(org) if org else "", "s": "on" if sess.info.get("system") else ""})


def init_engine(url):
    global engine
    engine = create_engine(url, pool_pre_ping=True, future=True)
    session.remove()
    session.configure(bind=engine)
    return engine


def set_context(org_id=None, system=False):
    s = session()
    s.info["org_id"] = org_id
    s.info["system"] = system
    if s.in_transaction():
        s.connection().execute(_SET_CTX, {"o": str(org_id) if org_id else "", "s": "on" if system else ""})


def get_context():
    s = session()
    return s.info.get("org_id"), s.info.get("system", False)


@contextmanager
def system_context():
    prev = get_context()
    set_context(None, True)
    try:
        yield
    finally:
        set_context(*prev)


@contextmanager
def tenant_context(org_id):
    prev = get_context()
    set_context(org_id, False)
    try:
        yield
    finally:
        set_context(*prev)
