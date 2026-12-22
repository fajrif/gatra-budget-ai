-- One-time setup of the AI service's roles and database. Idempotent: safe to run again
-- (it also resets the two passwords to the values given).
--
-- Run as a PostgreSQL superuser, AFTER the backend migrations (029 creates schema ai_ro):
--
--   psql -v ON_ERROR_STOP=1 \
--        -v agent_pw='...' -v ro_pw='...' \
--        -v app_db=gatra_budget_db -v app_user=deployer \
--        [-v with_test_db=1] \
--        -d postgres -f scripts/setup_ai_db.sql
--
-- Production (inside the db container; app_db/app_user are DB_NAME/DB_USER from .env):
--
--   docker compose -f docker-compose.prod.yml exec -T db \
--     psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 \
--     -v agent_pw="$AI_DB_PASSWORD" -v ro_pw="$AI_RO_DB_PASSWORD" \
--     -v app_db="$DB_NAME" -v app_user="$DB_USER" -f - < gatra-budget-ai/scripts/setup_ai_db.sql
--
-- What it does:
--   * role gatra_agent (LOGIN): owner of database gatra_budget_ai (chats, files, import jobs).
--   * role gatra_agent_ro (LOGIN): SELECT on the views in schema ai_ro of the transaction
--     database only; read-only by default, short statement timeout, search_path ai_ro.
--   * CONNECT on each database only for the roles that need it.
--   * with_test_db=1 also creates gatra_budget_ai_test (owned by gatra_agent) for pytest.
--
-- Use passwords without URL-special characters (e.g. `openssl rand -hex 24`): they go into
-- postgresql+psycopg:// URLs in the AI service's environment.

\set ON_ERROR_STOP on

\if :{?agent_pw}
\else
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable agent_pw (-v agent_pw=...)'; END $$;
\endif
\if :{?ro_pw}
\else
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable ro_pw (-v ro_pw=...)'; END $$;
\endif
\if :{?app_db}
\else
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable app_db (-v app_db=<transaction database>)'; END $$;
\endif
\if :{?app_user}
\else
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable app_user (-v app_user=<backend DB user>)'; END $$;
\endif

-- Roles -------------------------------------------------------------------------------

SELECT 'CREATE ROLE gatra_agent'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gatra_agent') \gexec
ALTER ROLE gatra_agent WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION
  PASSWORD :'agent_pw';

SELECT 'CREATE ROLE gatra_agent_ro'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gatra_agent_ro') \gexec
ALTER ROLE gatra_agent_ro WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT
  PASSWORD :'ro_pw';
ALTER ROLE gatra_agent_ro SET default_transaction_read_only = on;
ALTER ROLE gatra_agent_ro SET statement_timeout = '15s';

-- AI database -------------------------------------------------------------------------

SELECT 'CREATE DATABASE gatra_budget_ai OWNER gatra_agent TEMPLATE template0 ENCODING ''UTF8'''
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'gatra_budget_ai') \gexec
REVOKE CONNECT, TEMPORARY ON DATABASE gatra_budget_ai FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE gatra_budget_ai TO gatra_agent;

\if :{?with_test_db}
SELECT 'CREATE DATABASE gatra_budget_ai_test OWNER gatra_agent TEMPLATE template0 ENCODING ''UTF8'''
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'gatra_budget_ai_test') \gexec
REVOKE CONNECT, TEMPORARY ON DATABASE gatra_budget_ai_test FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE gatra_budget_ai_test TO gatra_agent;
\endif

-- Transaction database: only the backend user and the read-only role may connect -------

GRANT CONNECT, TEMPORARY ON DATABASE :"app_db" TO :"app_user";
GRANT CONNECT ON DATABASE :"app_db" TO gatra_agent_ro;
REVOKE CONNECT, TEMPORARY ON DATABASE :"app_db" FROM PUBLIC;
ALTER ROLE gatra_agent_ro IN DATABASE :"app_db" SET search_path = ai_ro;

\connect :"app_db"

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'ai_ro') THEN
    RAISE EXCEPTION 'schema ai_ro not found: run the backend migrations (029) first';
  END IF;
END
$$;

GRANT USAGE ON SCHEMA ai_ro TO gatra_agent_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA ai_ro TO gatra_agent_ro;
-- Views added by later backend migrations (created by app_user) are readable too.
ALTER DEFAULT PRIVILEGES FOR ROLE :"app_user" IN SCHEMA ai_ro GRANT SELECT ON TABLES TO gatra_agent_ro;

\echo 'AI database setup done.'
