"""Alembic environment. Run migrations as the table OWNER (MIGRATION_DATABASE_URL), never as the app role."""
import os
from alembic import context
from sqlalchemy import create_engine, pool

from app import models  # noqa: F401  (registers tables)
from app.db import Base

config = context.config
target_metadata = Base.metadata


def _url():
    return (os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")
            or "postgresql+psycopg2://recon_owner:ownerpass@localhost:5432/recon")


def run_migrations_offline():
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
