#!/usr/bin/env bash
# Creates the roles + empty database the backend test-suite expects (local PostgreSQL 15+, run as a superuser).
#   usage: PGHOST=localhost PGUSER=postgres ./scripts/setup_test_db.sh
set -euo pipefail
psql -v ON_ERROR_STOP=1 postgres <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='recon_owner') THEN CREATE ROLE recon_owner LOGIN SUPERUSER PASSWORD 'ownerpass'; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='recon_app')   THEN CREATE ROLE recon_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD 'apppass'; END IF;
END $$;
SQL
psql -v ON_ERROR_STOP=1 postgres -c "DROP DATABASE IF EXISTS recon_test" -c "CREATE DATABASE recon_test OWNER recon_owner"
echo "Test DB ready. Run:  cd backend && python -m pytest tests -q"
