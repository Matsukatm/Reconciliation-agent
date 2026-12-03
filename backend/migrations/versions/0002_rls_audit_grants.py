"""RLS policies, append-only triggers and grants

Revision ID: 0002
Revises: 0001
"""
import os
from pathlib import Path
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "db" / "rls_policies.sql"


def upgrade():
    role = os.environ.get("APP_DB_ROLE", "recon_app")
    if not role.replace("_", "").isalnum():
        raise RuntimeError("APP_DB_ROLE must be alphanumeric/underscore")
    sql = SQL_FILE.read_text().replace("{{APP_ROLE}}", role)
    op.get_bind().exec_driver_sql(sql.replace("%", "%%"))


def downgrade():
    conn = op.get_bind()
    conn.exec_driver_sql(DOWN_SQL.replace("%", "%%"))


DOWN_SQL = """
    DO $$ DECLARE r record; BEGIN
      FOR r IN SELECT table_name FROM information_schema.columns WHERE table_schema='public' AND column_name='org_id' LOOP
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', r.table_name);
        EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', r.table_name);
      END LOOP; END $$;
    DROP POLICY IF EXISTS tenant_isolation ON organisations;
    ALTER TABLE organisations DISABLE ROW LEVEL SECURITY;
    DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
    DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
    DROP TRIGGER IF EXISTS exception_events_append_only ON exception_events;
"""
