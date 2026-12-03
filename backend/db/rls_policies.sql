-- Row-Level Security, append-only protection and grants. Idempotent. {{APP_ROLE}} is substituted by migration 0002.
-- The application connects as {{APP_ROLE}} (NOT the table owner, NOT superuser) so policies always apply.
-- GUCs are set per transaction by app/db.py: app.org_id (tenant) and app.system ('on' only for pre-auth/system jobs).

CREATE OR REPLACE FUNCTION app_current_org() RETURNS integer LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('app.org_id', true), '')::integer $$;

CREATE OR REPLACE FUNCTION app_is_system() RETURNS boolean LANGUAGE sql STABLE AS
$$ SELECT COALESCE(current_setting('app.system', true), '') = 'on' $$;

DO $$
DECLARE r record;
BEGIN
  FOR r IN SELECT table_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name = 'org_id' LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', r.table_name);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (org_id = app_current_org() OR app_is_system()) '
                   'WITH CHECK (org_id = app_current_org() OR app_is_system())', r.table_name);
  END LOOP;
END $$;

ALTER TABLE organisations ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON organisations;
CREATE POLICY tenant_isolation ON organisations USING (id = app_current_org() OR app_is_system())
  WITH CHECK (id = app_current_org() OR app_is_system());

-- Append-only audit log: no UPDATE / DELETE / TRUNCATE for anyone except a DBA who disables the trigger.
CREATE OR REPLACE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation'; END $$;

DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION forbid_mutation();

-- Exception events: never updatable; deletable ONLY for rows of a demo organisation during an explicit demo reset.
CREATE OR REPLACE FUNCTION exception_events_guard() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN
  IF TG_OP = 'DELETE'
     AND COALESCE(current_setting('app.demo_reset', true), '') = 'on'
     AND EXISTS (SELECT 1 FROM organisations o WHERE o.id = OLD.org_id AND o.is_demo) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'exception_events is append-only' USING ERRCODE = 'integrity_constraint_violation';
END $$;
DROP TRIGGER IF EXISTS exception_events_append_only ON exception_events;
CREATE TRIGGER exception_events_append_only BEFORE UPDATE OR DELETE ON exception_events
  FOR EACH ROW EXECUTE FUNCTION exception_events_guard();

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{{APP_ROLE}}') THEN
    GRANT USAGE ON SCHEMA public TO {{APP_ROLE}};
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {{APP_ROLE}};
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {{APP_ROLE}};
    REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM {{APP_ROLE}};
    REVOKE UPDATE, TRUNCATE ON exception_events FROM {{APP_ROLE}};
    REVOKE ALL ON alembic_version FROM {{APP_ROLE}};
  ELSE
    RAISE NOTICE 'role {{APP_ROLE}} not found: grants skipped (create the role, then re-run: alembic downgrade -1 && alembic upgrade head)';
  END IF;
END $$;
