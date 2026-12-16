-- Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--     http://www.apache.org/licenses/LICENSE-2.0
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.
--
-- =============================================================================
-- PostgreSQL Read-Only User Management Script for FLIP OMOP Database
-- =============================================================================
-- This script creates read-only users with SELECT-only permissions for the
-- OMOP database following security best practices.
--
-- This script is invoked by create_readonly_users.sh, which passes the
-- data analyst password as a psql variable (-v data_analyst_password=...).
-- Running it directly with psql requires the same -v flag.
--
-- It is the ONE definition of the data_analyst_reader grants for every
-- deployment path. The Compose trust runs it once, from
-- /docker-entrypoint-initdb.d at first initdb; the Kubernetes trust chart runs
-- the copy the image ships at /flip/omop/create_readonly_users.sql from its
-- omop-db postStart hook on EVERY pod start, because a PVC that already holds a
-- database skips /docker-entrypoint-initdb.d altogether (FLIP#904). So
-- everything below must be safe to re-run against a cluster that already holds
-- the roles, and must converge an existing role on the same grants rather than
-- skip it — the chart's former inline copy left a role holding pg_read_all_data
-- and no base-role membership, and an upgrade has to narrow that, not merely
-- stop widening it.
--
-- prepare_database.sh runs it on a managed service (Azure Database for PostgreSQL,
-- Amazon RDS), whose admin is not a superuser and so cannot change what the service
-- itself owns: the built-in functions and the service's own databases. Those two
-- sections then withdraw what they can and say what the reader is left with. The
-- cohort validator refuses the functions by itself, on every database.
-- =============================================================================
-- Create read-only role template (reusable for multiple users)
DO $$
BEGIN
    -- Create base read-only role if it doesn't exist
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'omop_readonly_base') THEN
        CREATE ROLE omop_readonly_base;
        
        -- Grant basic database connection using current database
        EXECUTE format('GRANT CONNECT ON DATABASE %I TO omop_readonly_base', current_database());
        
        -- Grant schema usage
        GRANT USAGE ON SCHEMA omop TO omop_readonly_base;
        
        -- Grant SELECT on all existing tables
        GRANT SELECT ON ALL TABLES IN SCHEMA omop TO omop_readonly_base;
        
        -- Grant SELECT on all existing sequences (for ID columns, pagination)
        GRANT SELECT ON ALL SEQUENCES IN SCHEMA omop TO omop_readonly_base;
        
        -- Ensure future tables are also readable
        ALTER DEFAULT PRIVILEGES IN SCHEMA omop 
            GRANT SELECT ON TABLES TO omop_readonly_base;
            
        -- Ensure future sequences are also readable
        ALTER DEFAULT PRIVILEGES IN SCHEMA omop 
            GRANT SELECT ON SEQUENCES TO omop_readonly_base;
            
        RAISE NOTICE 'Created base read-only role: omop_readonly_base for database: %', current_database();
    ELSE
        RAISE NOTICE 'Base read-only role already exists: omop_readonly_base';
    END IF;
END
$$;

-- =============================================================================
-- Create specific read-only users
-- =============================================================================

-- 1. Data Analysis User
-- The password is supplied via the psql variable :'data_analyst_password'.
-- Substitution must happen outside any $$...$$ block, since psql does not
-- interpolate variables inside dollar-quoted strings.
SELECT EXISTS (
    SELECT FROM pg_catalog.pg_roles WHERE rolname = 'data_analyst_reader'
) AS data_analyst_exists \gset

\if :data_analyst_exists
\echo 'Data analyst user already exists: data_analyst_reader'
\else
CREATE ROLE data_analyst_reader WITH
    LOGIN
    PASSWORD :'data_analyst_password';
\echo 'Created data analyst read-only user: data_analyst_reader'
\endif

-- Applied on every run, not only at creation, so a role that already existed —
-- restored with a snapshot, or created by an older provisioning path without
-- them — converges on the same membership and limits as a fresh one. All three
-- are idempotent: re-granting a membership is a NOTICE, not an error.
GRANT omop_readonly_base TO data_analyst_reader;
ALTER ROLE data_analyst_reader CONNECTION LIMIT 5;
ALTER ROLE data_analyst_reader SET statement_timeout = '300s';
-- Every transaction the role opens is READ ONLY unless the session says otherwise.
-- data-access-api asks for the same in its connection options; this covers any other
-- client that logs in as the role. It is a default, not a lock: a session can still
-- SET it off, which is why the role has no write grant in the first place.
ALTER ROLE data_analyst_reader SET default_transaction_read_only = on;

-- =============================================================================
-- Revoke dangerous permissions explicitly (defense in depth)
-- =============================================================================

-- Ensure read-only users cannot perform dangerous operations
DO $$
DECLARE
    readonly_user TEXT;
    current_db TEXT;
BEGIN
    -- Get current database name
    SELECT current_database() INTO current_db;
    
    FOR readonly_user IN 
        SELECT rolname FROM pg_roles 
        WHERE rolname IN ('data_analyst_reader', 'omop_readonly_base')
    LOOP
        -- Revoke schema modification rights
        EXECUTE format('REVOKE CREATE ON SCHEMA omop FROM %I', readonly_user);
        EXECUTE format('REVOKE CREATE ON DATABASE %I FROM %I', current_db, readonly_user);
        
        -- Revoke table modification rights (should not be needed, but explicit is better)
        EXECUTE format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA omop FROM %I', readonly_user);

        -- Revoke membership of the predefined all-schemas read role (FLIP#904). It
        -- carries SELECT on every table in every schema, present and future — exactly
        -- the scope the omop-only grant above exists to withhold — and was only ever
        -- granted by the Kubernetes chart's former inline copy of this provisioning.
        -- Guarded on direct membership so a role that never held it stays silent
        -- (an unconditional REVOKE would emit a WARNING on every first init).
        IF EXISTS (
            SELECT FROM pg_auth_members am
            JOIN pg_roles granted ON granted.oid = am.roleid
            JOIN pg_roles member ON member.oid = am.member
            WHERE granted.rolname = 'pg_read_all_data' AND member.rolname = readonly_user
        ) THEN
            EXECUTE format('REVOKE pg_read_all_data FROM %I', readonly_user);
            RAISE NOTICE 'Revoked pg_read_all_data from %', readonly_user;
        END IF;

        RAISE NOTICE 'Ensured read-only restrictions for user: %', readonly_user;
    END LOOP;
END
$$;

-- =============================================================================
-- Withdraw what PUBLIC holds by default and a cohort reader has no use for
-- =============================================================================
-- Every role is a member of PUBLIC, and PostgreSQL grants PUBLIC two things by
-- default that a SELECT-only grant does not take away: TEMPORARY on every
-- database, and EXECUTE on almost every built-in function. Both are withdrawn
-- from PUBLIC in this database, and CONNECT with TEMPORARY on every other
-- database of the cluster. A superuser (the owner the loaders and pg_dump
-- connect as) is not subject to any of it, so only non-superuser roles lose them.
-- Applied on every run, like the block above; REVOKE of a privilege that is
-- not held is silent.

-- 1. Temporary tables. One can be created inside a READ ONLY transaction, lasts
--    for the session, and takes any name and any column names.
DO $$
BEGIN
    EXECUTE format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
    RAISE NOTICE 'Revoked TEMPORARY on database % from PUBLIC', current_database();
END
$$;

-- 2. Built-in functions that do more than compute a value from their arguments:
--      query_to_xml / cursor_to_xml / table_to_xml / schema_to_xml / database_to_xml
--                          run a SQL string, or read a relation named at run time
--      lo_*, loread, lowrite  large objects (the server-file ones are superuser-only already)
--      set_config          changes a session setting from inside a SELECT
--      pg_sleep*           holds a connection of the role's five for as long as asked
--      pg_advisory_* / pg_try_advisory_*  session locks that outlive the statement
--      pg_notify           writes to a channel other sessions listen on
--      pg_cancel_backend / pg_terminate_backend  act on the role's other sessions
--    Matched by name in pg_catalog, so every overload is covered. Left alone: the
--    functions a query needs to compute anything (operators resolve to functions,
--    and EXECUTE is checked for those too), and read-only introspection such as
--    current_setting, version and the pg_stat views, which the role can read as
--    any role can.
DO $$
DECLARE
    fn regprocedure;
    revoked integer := 0;
    kept integer := 0;
BEGIN
    -- Without the right to revoke, each REVOKE only warns: the count below says it once.
    SET LOCAL client_min_messages = error;
    FOR fn IN
        SELECT p.oid::regprocedure
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'pg_catalog'
          AND (
              p.proname IN (
                  'set_config', 'pg_sleep', 'pg_sleep_for', 'pg_sleep_until', 'pg_notify',
                  'pg_cancel_backend', 'pg_terminate_backend', 'loread', 'lowrite'
              )
              OR p.proname ~ '^(query|cursor|table|schema|database)_to_xml'
              OR p.proname ~ '^lo_'
              OR p.proname ~ '^pg_(try_)?advisory_'
          )
    LOOP
        BEGIN
            EXECUTE format('REVOKE EXECUTE ON ROUTINE %s FROM PUBLIC', fn);
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
        IF has_function_privilege('data_analyst_reader', fn, 'EXECUTE') THEN
            kept := kept + 1;
        ELSE
            revoked := revoked + 1;
        END IF;
    END LOOP;
    SET LOCAL client_min_messages = notice;
    RAISE NOTICE 'Revoked EXECUTE from PUBLIC on % built-in functions', revoked;
    IF kept > 0 THEN
        RAISE WARNING '% built-in functions stay executable by data_analyst_reader: only a superuser can revoke them', kept;
    END IF;
END
$$;

-- 3. The cluster's other databases. CONNECT, like TEMPORARY, comes to every
--    role through PUBLIC, on every database: without this the reader can log in
--    to `postgres` or `template1` and create temporary objects there, whatever
--    it holds on the OMOP database. Both are withdrawn from PUBLIC on every
--    database but this one. From PUBLIC, not from the reader: it holds neither
--    directly, so a REVOKE naming it would change nothing. The reader keeps its
--    CONNECT here through the explicit grant to omop_readonly_base above.
--    Everything else that logs in to this cluster does so as the superuser,
--    which no ACL binds, and to this database; pg_isready, which the health
--    checks use, never logs in at all.
DO $$
DECLARE
    other_database name;
    kept text[] := '{}';
BEGIN
    SET LOCAL client_min_messages = error;
    FOR other_database IN
        SELECT datname FROM pg_catalog.pg_database WHERE datname <> current_database()
    LOOP
        BEGIN
            EXECUTE format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', other_database);
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
        IF has_database_privilege('data_analyst_reader', other_database, 'CONNECT') THEN
            kept := kept || other_database::text;
        END IF;
    END LOOP;
    SET LOCAL client_min_messages = notice;
    RAISE NOTICE 'Revoked CONNECT and TEMPORARY from PUBLIC on the other databases';
    IF cardinality(kept) > 0 THEN
        RAISE WARNING 'data_analyst_reader can still connect to: % (owned by the database service)', array_to_string(kept, ', ');
    END IF;
END
$$;

-- =============================================================================
-- Verification queries
-- =============================================================================

-- List all roles and their permissions
SELECT 
    r.rolname as role_name,
    r.rolcanlogin as can_login,
    r.rolconnlimit as connection_limit,
    array_agg(m.rolname) as member_of
FROM pg_roles r
LEFT JOIN pg_auth_members am ON r.oid = am.member
LEFT JOIN pg_roles m ON am.roleid = m.oid
WHERE r.rolname IN ('omop_readonly_base', 'data_analyst_reader')
GROUP BY r.rolname, r.rolcanlogin, r.rolconnlimit
ORDER BY r.rolname;


-- =============================================================================
-- Security Notes:
-- =============================================================================
-- 1. Passwords are injected from the environment (no defaults in this script);
--    rotate with ALTER ROLE + update the consuming service's env
-- 2. Consider using certificate-based authentication for production
-- 3. Set up connection pooling to limit resource usage
-- 4. Monitor query performance and adjust timeouts as needed
-- 5. Regularly audit user permissions and access patterns
-- 6. Consider row-level security (RLS) for additional data protection
-- =============================================================================
