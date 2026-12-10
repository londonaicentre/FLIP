# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""Tests for ``db/app_role.sql``, which gives flip-api its own database roles on AWS (FLIP#2456).

The script runs against a database whose schema another role created with Alembic,
the state of a hub that has been running as the RDS master user. ``hub_master``
stands in for that user: it may create roles and databases but is no superuser.
``rds_iam`` stands in for the RDS role of that name, which the master user may
grant but does not itself hold, and a password for the IAM token ``flip_api`` logs
in with on AWS.
"""

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, create_engine, make_url, text
from testcontainers.postgres import PostgresContainer

import flip_api.db
from tests.integration.conftest import make_alembic_config

_APP_ROLE_SQL = (Path(flip_api.db.__file__).parent / "app_role.sql").read_text()

_MASTER = "hub_master"
_OWNER = "flip_owner"
_LOGIN = "flip_api"
_DATABASE = "app_role_db"
_PASSWORD = "throwaway"  # pragma: allowlist secret

# Every table, view, sequence and enum or domain type outside the system schemas, with its owner.
_OWNERS_SQL = text("""
    SELECT c.oid::regclass::text AS object, pg_get_userbyid(c.relowner) AS owner
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
    UNION ALL
    SELECT t.oid::regtype::text, pg_get_userbyid(t.typowner)
    FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
    WHERE t.typtype IN ('e', 'd') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
""")


def _owners(engine: Engine) -> dict[str, str]:
    with engine.connect() as connection:
        return {row.object: row.owner for row in connection.execute(_OWNERS_SQL)}


def _run_app_role_sql(master_engine: Engine) -> None:
    with master_engine.connect() as connection:
        connection.execute(text(_APP_ROLE_SQL))
        connection.commit()


@pytest.fixture(scope="module")
def _cluster_url(pg_container: PostgresContainer) -> Generator[URL, None, None]:
    """Create the stand-in master user and its database; yield the superuser URL."""
    url = make_url(pg_container.get_connection_url())
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text("CREATE ROLE rds_iam"))
        connection.execute(text(f"CREATE ROLE {_MASTER} LOGIN CREATEDB CREATEROLE PASSWORD '{_PASSWORD}'"))
        connection.execute(text(f"GRANT rds_iam TO {_MASTER} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE"))
        connection.execute(text(f"CREATE DATABASE {_DATABASE} OWNER {_MASTER}"))
    yield url
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE {_DATABASE} WITH (FORCE)"))
        connection.execute(text(f"DROP ROLE IF EXISTS {_LOGIN}"))
        connection.execute(text(f"DROP ROLE IF EXISTS {_OWNER}"))
        connection.execute(text(f"DROP ROLE {_MASTER}"))
        connection.execute(text("DROP ROLE rds_iam"))
    admin.dispose()


@pytest.fixture(scope="module")
def master_engine(_cluster_url: URL) -> Generator[Engine, None, None]:
    """The master user's engine, on a database it migrated to head and then handed over."""
    engine = create_engine(_cluster_url.set(username=_MASTER, password=_PASSWORD, database=_DATABASE))
    with engine.connect() as connection:
        command.upgrade(make_alembic_config(connection), "head")
    assert set(_owners(engine).values()) == {_MASTER}, "the schema should start out owned by the master user"

    _run_app_role_sql(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app_engine(_cluster_url: URL, master_engine: Engine) -> Generator[Engine, None, None]:
    """An engine logged in as ``flip_api``."""
    admin = create_engine(_cluster_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"ALTER ROLE {_LOGIN} PASSWORD '{_PASSWORD}'"))
    admin.dispose()
    engine = create_engine(_cluster_url.set(username=_LOGIN, password=_PASSWORD, database=_DATABASE))
    yield engine
    engine.dispose()


def test_every_schema_object_belongs_to_the_owner_role_and_the_database_does_not(master_engine: Engine) -> None:
    owners = _owners(master_engine)

    assert owners, "the migrated schema should hold objects"
    assert {name: owner for name, owner in owners.items() if owner != _OWNER} == {}
    with master_engine.connect() as connection:
        database_owner = connection.execute(
            text("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")
        ).scalar_one()
    assert database_owner == _MASTER, "the owner of a database can drop it"


def test_only_the_login_role_logs_in_and_neither_role_holds_administrative_rights(master_engine: Engine) -> None:
    with master_engine.connect() as connection:
        roles = {
            row.rolname: (row.rolcanlogin, row.rolsuper, row.rolcreaterole, row.rolcreatedb)
            for row in connection.execute(
                text(
                    "SELECT rolname, rolcanlogin, rolsuper, rolcreaterole, rolcreatedb FROM pg_roles"
                    " WHERE rolname IN (:owner, :login)"
                ),
                {"owner": _OWNER, "login": _LOGIN},
            )
        }

    assert roles == {_OWNER: (False, False, False, False), _LOGIN: (True, False, False, False)}


def test_iam_login_applies_to_the_login_role_and_never_reaches_the_master_user(master_engine: Engine) -> None:
    """RDS makes any role that holds ``rds_iam``, through nested grants too, log in with IAM only."""
    holds_rds_iam = text("SELECT pg_has_role(:role, 'rds_iam', 'USAGE') OR pg_has_role(:role, 'rds_iam', 'SET')")
    with master_engine.connect() as connection:
        held = {
            role: connection.execute(holds_rds_iam, {"role": role}).scalar_one() for role in (_LOGIN, _OWNER, _MASTER)
        }

    assert held == {_LOGIN: True, _OWNER: False, _MASTER: False}


def test_the_login_role_acts_as_the_owner(app_engine: Engine) -> None:
    with app_engine.connect() as connection:
        assert connection.execute(text("SELECT session_user, current_user")).one() == (_LOGIN, _OWNER)


def test_the_master_user_can_still_use_the_schema(master_engine: Engine) -> None:
    """Break-glass: the master user is not locked out of what it handed over."""
    with master_engine.connect() as connection:
        connection.execute(text("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE"))
        connection.rollback()


def test_the_login_role_can_run_the_whole_migration_chain(app_engine: Engine) -> None:
    """flip-api applies Alembic at boot: it must be able to drop, create and alter everything."""
    with app_engine.connect() as connection:
        command.downgrade(make_alembic_config(connection), "base")
    with app_engine.connect() as connection:
        command.upgrade(make_alembic_config(connection), "head")

    with app_engine.connect() as connection:
        head = ScriptDirectory.from_config(make_alembic_config(connection)).get_current_head()
        assert MigrationContext.configure(connection).get_current_revision() == head
    assert set(_owners(app_engine).values()) == {_OWNER}


def test_a_second_run_changes_nothing(master_engine: Engine) -> None:
    before = _owners(master_engine)

    _run_app_role_sql(master_engine)

    assert _owners(master_engine) == before


def test_a_later_run_hands_over_what_the_master_user_created_since(master_engine: Engine, app_engine: Engine) -> None:
    """flip-api cannot alter what the master user creates by hand until the script runs again."""
    with master_engine.begin() as connection:
        connection.execute(text("CREATE TABLE made_by_master (id serial PRIMARY KEY)"))
    assert _owners(master_engine)["made_by_master"] == _MASTER

    _run_app_role_sql(master_engine)

    assert _owners(master_engine)["made_by_master"] == _OWNER
    assert _owners(master_engine)["made_by_master_id_seq"] == _OWNER
    with app_engine.begin() as connection:
        connection.execute(text("DROP TABLE made_by_master"))
