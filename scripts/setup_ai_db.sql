-- One-time setup of the AI service's roles and databases. Safe to run again
-- (it also resets both passwords to the values given).
--
-- Run as a PostgreSQL superuser, AFTER the backend migrations (029 creates schema ai_ro):
--
--   psql -v agent_pw='...' -v ro_pw='...' \
--        -v app_db=gatra_budget_db -v app_user=deployer \
--        [-v with_test_db=1] \
--        -d postgres -f scripts/setup_ai_db.sql
--
-- Passwords: hex only (openssl rand -hex 24), they go into postgresql+psycopg:// URLs.

\set ON_ERROR_STOP on

-- 1. Required variables -----------------------------------------------------------------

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
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable app_db (-v app_db=...)'; END $$;
\endif
\if :{?app_user}
\else
  DO $$ BEGIN RAISE EXCEPTION 'missing psql variable app_user (-v app_user=...)'; END $$;
\endif

-- 2. Roles (cluster-wide) ---------------------------------------------------------------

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

-- 3. The AI database (and the test database) ------------------------------------------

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

-- 4. Transaction database: only the backend user and the read-only role may connect ---

GRANT CONNECT, TEMPORARY ON DATABASE :"app_db" TO :"app_user";
GRANT CONNECT ON DATABASE :"app_db" TO gatra_agent_ro;
REVOKE CONNECT, TEMPORARY ON DATABASE :"app_db" FROM PUBLIC;
ALTER ROLE gatra_agent_ro IN DATABASE :"app_db" SET search_path = ai_ro;

-- 5. Inside the transaction database: read access to the ai_ro views only -------------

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
-- Views that later backend migrations add (created by app_user) are readable too.
ALTER DEFAULT PRIVILEGES FOR ROLE :"app_user" IN SCHEMA ai_ro
  GRANT SELECT ON TABLES TO gatra_agent_ro;

\echo 'AI database setup done.'
