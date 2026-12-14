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

-- The database roles flip-api uses on AWS (FLIP#2456).
--
-- Run as the RDS master user, connected to FLIP's database, by the one-shot task in
-- deploy/aws/db_app_role.tf. Safe to run again: a second run changes nothing.
--
--   flip_owner  owns FLIP's schema objects, not the database, and cannot log in.
--   flip_api    is what flip-api logs in as, with an IAM token (rds_iam) and never a
--               password. Its sessions act as flip_owner, because flip-api applies its
--               own Alembic migrations at boot.
--
-- Neither is the master user, and neither holds its rights over roles, other
-- databases or server settings.
--
-- Two roles, not one, because the master user has to be a member of the owner to hand
-- objects over, and rds_iam reaches a role through nested grants: as a member of a
-- role that holds rds_iam, the master user could no longer log in with its password.
-- So never grant rds_iam to flip_owner.
--
-- Ownership moves object by object. REASSIGN OWNED would also hand over every other
-- database the master user owns.
--
-- The first run changes owners while flip-api is serving, and each change needs an
-- exclusive lock on its table. Give up on a lock that does not come, so that a long
-- transaction fails this run (the apply can be run again) and does not queue every
-- query on that table behind it.
SET lock_timeout = '10s';

DO $$
DECLARE
  owner_role CONSTANT name := 'flip_owner';
  login_role CONSTANT name := 'flip_api';
  master CONSTANT oid := (SELECT oid FROM pg_roles WHERE rolname = current_user);
  stmt text;
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = owner_role) THEN
    EXECUTE format('CREATE ROLE %I NOLOGIN', owner_role);
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = login_role) THEN
    EXECUTE format('CREATE ROLE %I LOGIN', login_role);
  END IF;
  EXECUTE format('GRANT rds_iam TO %I', login_role);
  EXECUTE format('GRANT %I TO %I WITH INHERIT TRUE, SET TRUE', owner_role, login_role);
  -- The master user may only give objects to a role it can act as.
  EXECUTE format('GRANT %I TO CURRENT_USER WITH INHERIT TRUE, SET TRUE', owner_role);
  -- What flip-api creates then belongs to the owner, not to its login.
  EXECUTE format('ALTER ROLE %I SET role = %L', login_role, owner_role);
  -- The database stays the master user's: its owner could drop it.
  EXECUTE format('GRANT USAGE, CREATE ON SCHEMA public TO %I', owner_role);

  FOR stmt IN
    -- Schemas the master user created.
    SELECT format('ALTER SCHEMA %I OWNER TO %I', n.nspname, owner_role)
    FROM pg_namespace n
    WHERE n.nspowner = master AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
    UNION ALL
    -- Tables, views and sequences. A sequence that belongs to a column follows its table.
    SELECT format(
      'ALTER %s %s OWNER TO %I', CASE c.relkind WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, c.oid::regclass, owner_role
    )
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relowner = master
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND NOT EXISTS (
        SELECT FROM pg_depend d
        WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
          AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.deptype IN ('a', 'i')))
      )
    UNION ALL
    -- Enum and domain types. A table's row type follows its table.
    SELECT format(
      'ALTER %s %s OWNER TO %I', CASE t.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END, t.oid::regtype, owner_role
    )
    FROM pg_type t
    JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE t.typowner = master
      AND t.typtype IN ('e', 'd')
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND NOT EXISTS (
        SELECT FROM pg_depend d
        WHERE d.classid = 'pg_type'::regclass AND d.objid = t.oid AND d.deptype = 'e'
      )
    UNION ALL
    -- Functions and procedures.
    SELECT format('ALTER ROUTINE %s OWNER TO %I', p.oid::regprocedure, owner_role)
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE p.proowner = master
      AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND NOT EXISTS (
        SELECT FROM pg_depend d
        WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
      )
  LOOP
    EXECUTE stmt;
  END LOOP;
END
$$;
