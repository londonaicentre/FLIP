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

"""Unit tests for the OMOP backend seam (FLIP#13).

No live Snowflake account exists and CI must not gain one, so the Snowflake path is
exercised with mocks: the settings each backend reads from the kit, the connect arguments
it hands the driver, how it recognises the driver's diagnostics, and how it folds result
column names back to lower case. The dialect/validation half of the seam is pure sqlglot and
is covered in ``tests/services/test_cohort_dialects.py``.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import sqlglot
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DisconnectionError, SQLAlchemyError
from sqlalchemy.pool import QueuePool
from sqlglot import exp

from data_access_api.db import backend as backend_module
from data_access_api.db.backend import (
    PostgresOmopBackend,
    SnowflakeOmopBackend,
    get_backend,
    reset_backend,
)

SNOWFLAKE = {
    "account": "ab12345",
    "warehouse": "FLIP_GSTT_WH",
    "database": "FLIP_TRUST_GSTT",
    "role": "FLIP_GSTT_OMOP_READER",
}


def make_snowflake(**overrides) -> SnowflakeOmopBackend:
    """A fully configured Snowflake backend, as a Snowflake trust's kit lines would build it.

    Args:
        **overrides: Fields to override.

    Returns:
        SnowflakeOmopBackend: The backend.
    """
    return SnowflakeOmopBackend(**{**SNOWFLAKE, **overrides})


@pytest.fixture
def snowflake_backend():
    """The Snowflake backend, signing in with the SPCS token (no key file)."""
    return make_snowflake()


# ── Which backend the configuration selects ──────────────────────────────────────────


def test_the_default_backend_is_postgres():
    """An existing kit file carries no OMOP_BACKEND and must keep reading its local Postgres."""
    reset_backend()
    assert isinstance(get_backend(), PostgresOmopBackend)


def test_the_backend_is_resolved_once():
    reset_backend()
    assert get_backend() is get_backend()


def test_snowflake_is_selected_by_configuration_alone(monkeypatch):
    """No code change and no per-trust image: the kit file is the whole switch."""
    for field, value in SNOWFLAKE.items():
        monkeypatch.setenv(f"SNOWFLAKE_{field.upper()}", value)
    reset_backend()
    try:
        with patch.object(backend_module, "get_settings", return_value=MagicMock(OMOP_BACKEND="snowflake")):
            backend = get_backend()
    finally:
        reset_backend()

    assert isinstance(backend, SnowflakeOmopBackend)
    assert backend.database == "FLIP_TRUST_GSTT"


# ── Connection ───────────────────────────────────────────────────────────────────────


def test_the_postgres_backend_reads_postgres_prefixed_settings(monkeypatch):
    """The container's names: Compose and Helm map the kit's lines onto them."""
    monkeypatch.setenv("POSTGRES_HOST", "omop.example.internal")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    monkeypatch.setenv("POSTGRES_DB", "trustomopdb")
    monkeypatch.setenv("POSTGRES_USER", "data_analyst_reader")
    monkeypatch.setenv("POSTGRES_PASSWORD", "pw")  # pragma: allowlist secret
    monkeypatch.setenv("POSTGRES_SCHEMA", "cdm")

    backend = PostgresOmopBackend()
    url = backend.url

    assert (url.host, url.port, url.database, url.username, url.password) == (
        "omop.example.internal",
        6543,
        "trustomopdb",
        "data_analyst_reader",
        "pw",
    )
    assert backend.schema_name == "cdm"


def test_the_backends_do_not_read_the_hubs_env_file():
    """The repo-root .env.development is the hub's, and its POSTGRES_* lines are flip-db's."""
    assert PostgresOmopBackend.model_config.get("env_file") is None
    assert SnowflakeOmopBackend.model_config.get("env_file") is None


@pytest.mark.parametrize(("backend", "default"), [(PostgresOmopBackend, "omop"), (SnowflakeOmopBackend, "OMOP")])
def test_the_omop_schema_defaults_to_omop(backend, default):
    assert backend.model_fields["schema_name"].default == default


@pytest.mark.parametrize("schema", ["omop.person", "cdm; drop", "two words", '"cdm"', "1cdm", "cdm$x"])
def test_the_omop_schema_must_be_a_plain_name(schema):
    """Emitted unquoted, so only a name that needs no quoting is accepted."""
    with pytest.raises(ValidationError):
        PostgresOmopBackend(schema_name=schema)


def test_the_postgres_url_names_the_psycopg2_driver():
    """A bare ``postgresql://`` lets SQLAlchemy choose the driver, and 2.1 chooses psycopg3.

    This service ships psycopg2 only, so with the bare scheme the engine fails on
    ``ModuleNotFoundError: No module named 'psycopg'``.
    """
    url = PostgresOmopBackend().url

    assert url.drivername == "postgresql+psycopg2"
    # create_engine imports the driver's DBAPI, so a mismatched pair fails here too.
    assert create_engine(url).dialect.driver == "psycopg2"


@pytest.mark.parametrize("password", ["p@ss/word:with@specials", "colon:only", "slash/slash"])
def test_the_postgres_url_escapes_the_operator_password(password):
    """The password is operator-set and lands in a URL, so the URL-breaking characters are escaped."""
    url = PostgresOmopBackend(password=password).url.render_as_string(hide_password=False)

    assert make_url(url).password == password


def test_the_snowflake_engine_recycles_and_logs_no_sql(snowflake_backend):
    """The hourly recycle also signs in again, so a revoked key shows within the hour."""
    engine = snowflake_backend.create_engine()

    assert 0 < engine.pool._recycle <= 3600
    assert engine.echo is False


@contextmanager
def _snowflake_engine(*sessions: MagicMock):
    """The Snowflake engine over fake driver connections, handed out in order.

    ``initialize`` is the dialect's first-connect introspection, which needs a real session.
    """
    engine = make_snowflake().create_engine()
    with (
        patch.object(engine.dialect, "connect", side_effect=list(sessions)),
        patch.object(engine.dialect, "initialize"),
    ):
        yield engine


def _session(valid: bool = True) -> MagicMock:
    """A fake driver connection whose heartbeat answers ``valid``."""
    return MagicMock(**{"is_valid.return_value": valid})


def test_opening_a_snowflake_connection_sends_no_sql():
    """The health probe does this every 30 s: a statement each time could keep the billed warehouse running."""
    session = _session()
    with _snowflake_engine(session) as engine:
        engine.connect().close()  # SQLAlchemy's set-up on the first connection does, once per start
        session.reset_mock()
        for _ in range(2):
            engine.connect().close()

    assert session.is_valid.call_count == 2, "each checkout sends the driver's heartbeat"
    session.cursor.assert_not_called()
    session.rollback.assert_not_called()


def test_a_dead_pooled_snowflake_session_is_replaced():
    """Snowflake drops idle sessions, so a pooled connection can be stale when it is next needed."""
    dead, live = _session(), _session()
    with _snowflake_engine(dead, live) as engine:
        engine.connect().close()
        dead.is_valid.return_value = False
        with engine.connect() as connection:
            assert connection.connection.dbapi_connection is live


def test_a_snowflake_that_answers_no_heartbeat_is_an_error():
    with _snowflake_engine(*(_session(valid=False) for _ in range(5))) as engine:
        with pytest.raises(SQLAlchemyError):
            engine.connect()


def test_a_snowflake_query_still_rolls_back():
    """The pool's own rollback is off; the one SQLAlchemy sends after a query is what ends its transaction."""
    session = _session()
    with _snowflake_engine(session) as engine:
        engine.connect().close()
        session.reset_mock()
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    session.rollback.assert_called_once()


def test_the_postgres_engine_opens_read_only_sessions_and_resets_them():
    """Statement logging stays off: cohort SQL and its bind params carry patient identifiers."""
    with (
        patch.object(backend_module, "create_engine") as create,
        patch.object(backend_module, "event") as event,
    ):
        PostgresOmopBackend().create_engine()

    assert create.call_args.args[0].drivername == "postgresql+psycopg2"
    assert create.call_args.kwargs["echo"] is False
    options = create.call_args.kwargs["connect_args"]["options"]
    assert "-c default_transaction_read_only=on" in options
    assert "-c standard_conforming_strings=on" in options
    event.listen.assert_called_once_with(create.return_value, "checkout", backend_module._postgres_reset_session)


def test_a_session_is_reset_before_it_is_handed_out():
    """Whatever the last request left on the pooled session is gone before the next one uses it."""
    connection = MagicMock()
    autocommit_when_run = []
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = lambda statement: autocommit_when_run.append(connection.autocommit)

    backend_module._postgres_reset_session(connection, None, None)

    cursor.execute.assert_called_once_with("DISCARD ALL")
    # DISCARD ALL cannot run inside a transaction block.
    assert autocommit_when_run == [True]
    assert connection.autocommit is False


def test_a_session_that_cannot_be_reset_is_not_used():
    """The pool treats DisconnectionError as "discard this connection and try another"."""
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.execute.side_effect = RuntimeError("ROWMARK7")

    with pytest.raises(DisconnectionError) as raised:
        backend_module._postgres_reset_session(connection, None, None)

    assert "ROWMARK7" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_the_reset_hook_runs_on_a_real_pool_checkout():
    """Wired through SQLAlchemy itself: every checkout of a pooled connection runs the hook."""
    statements = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, statement):
            statements.append(statement)

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

        def rollback(self):
            pass

        def close(self):
            pass

    pool = QueuePool(Connection, pool_size=1)
    event.listen(pool, "checkout", backend_module._postgres_reset_session)

    pool.connect().close()
    pool.connect().close()

    assert statements == ["DISCARD ALL", "DISCARD ALL"]


# ── Authentication: a key or token file, else the SPCS token, and never a password ────────────


def test_the_spcs_token_is_used_when_there_is_no_key_file():
    """How an SPCS service authenticates: a mounted token, no credential of its own."""
    args = make_snowflake(host="ab12345.us-east-1.snowflakecomputing.com").connect_args()

    assert args["authenticator"] == "oauth"
    assert args["token_file_path"] == "/snowflake/session/token"
    assert args["host"] == "ab12345.us-east-1.snowflakecomputing.com"
    assert args["account"] == "ab12345"
    assert "user" not in args
    assert "password" not in args


def test_key_pair_auth_is_used_when_a_key_file_is_set(tmp_path):
    key_file = tmp_path / "key.p8"
    key_file.write_text("a key")

    args = make_snowflake(private_key_file=key_file, user="FLIP_GSTT_DATA_ACCESS_USER").connect_args()

    assert args["user"] == "FLIP_GSTT_DATA_ACCESS_USER"
    # The connector reads the file itself, on every connect: no key bytes are held here.
    assert args["private_key_file"] == str(key_file)
    assert "authenticator" not in args
    assert "token_file_path" not in args
    assert "password" not in args


def test_a_programmatic_access_token_is_used_when_its_file_is_set(tmp_path):
    pat_file = tmp_path / "pat"
    pat_file.write_text("a token")

    args = make_snowflake(pat_file=pat_file, user="FLIP_GSTT_DATA_ACCESS_USER").connect_args()

    assert args["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN"
    assert args["user"] == "FLIP_GSTT_DATA_ACCESS_USER"
    # The path, not the token: the connector reads the file on every connect, so a renewed one is picked up.
    assert args["token_file_path"] == str(pat_file)
    assert "a token" not in args.values()
    assert "private_key_file" not in args
    assert "password" not in args


def test_a_key_and_a_token_together_are_refused_at_start(tmp_path):
    credential = tmp_path / "credential"
    credential.write_text("a credential")

    with pytest.raises(ValidationError, match="not both"):
        make_snowflake(private_key_file=credential, pat_file=credential, user="svc")


@pytest.mark.parametrize(("used", "empty"), [("PRIVATE_KEY", "PAT"), ("PAT", "PRIVATE_KEY")])
def test_the_credential_the_kit_does_not_use_may_be_empty(monkeypatch, tmp_path, used, empty):
    """The Compose overlay sets both variables, one of them empty."""
    credential = tmp_path / "credential"
    credential.write_text("a credential")
    monkeypatch.setenv(f"SNOWFLAKE_{used}_FILE", str(credential))
    monkeypatch.setenv(f"SNOWFLAKE_{empty}_FILE", "")

    backend = make_snowflake(user="svc")

    assert getattr(backend, f"{used.lower()}_file") == credential
    assert getattr(backend, f"{empty.lower()}_file") is None


def test_the_session_is_pinned_to_the_omop_schema(snowflake_backend):
    """``OMOP`` unless the trust names another schema."""
    args = snowflake_backend.connect_args()

    assert (args["database"], args["schema"], args["warehouse"], args["role"]) == (
        "FLIP_TRUST_GSTT",
        "OMOP",
        "FLIP_GSTT_WH",
        "FLIP_GSTT_OMOP_READER",
    )


def test_the_session_uses_the_configured_schema(monkeypatch):
    monkeypatch.setenv("SNOWFLAKE_SCHEMA", "CDM")

    assert make_snowflake().connect_args()["schema"] == "CDM"


def test_every_new_connection_hands_the_connector_the_token_file():
    """SPCS rotates the token under a running service; the connector reads the file on each connect."""
    engine = make_snowflake().create_engine()
    # Stop at the driver: initialize is the first-connect introspection, which needs a real session.
    with (
        patch.object(engine.dialect, "connect", return_value=MagicMock()) as connect,
        patch.object(engine.dialect, "initialize"),
    ):
        engine.raw_connection().close()
        engine.dispose()
        engine.raw_connection().close()

    assert [call.kwargs["token_file_path"] for call in connect.call_args_list] == ["/snowflake/session/token"] * 2
    assert all(call.kwargs["authenticator"] == "oauth" for call in connect.call_args_list)


def test_there_is_no_password_setting():
    assert not any("password" in field for field in SnowflakeOmopBackend.model_fields)


@pytest.mark.parametrize("field", ["private_key_file", "pat_file"])
def test_a_credential_file_that_does_not_exist_is_refused_at_start(tmp_path, field):
    with pytest.raises(ValidationError, match=field):
        make_snowflake(**{field: tmp_path / "absent"}, user="svc")


@pytest.mark.parametrize("field", ["private_key_file", "pat_file"])
def test_a_credential_without_a_user_is_refused_at_start(tmp_path, field):
    """Either one names its user; a half-configured service must not boot."""
    key_file = tmp_path / "key.p8"
    key_file.write_text("a key")

    with pytest.raises(ValidationError, match="requires SNOWFLAKE_USER"):
        make_snowflake(**{field: key_file})


@pytest.mark.parametrize("missing", ["account", "warehouse", "database", "role"])
def test_an_incompletely_configured_snowflake_trust_refuses_to_start(missing):
    with pytest.raises(ValidationError, match=missing):
        make_snowflake(**{missing: ""})


def test_an_empty_kit_line_counts_as_missing(monkeypatch):
    """``SNOWFLAKE_ROLE=`` with no value is the same mistake as leaving the line out."""
    for field, value in SNOWFLAKE.items():
        monkeypatch.setenv(f"SNOWFLAKE_{field.upper()}", value)
    monkeypatch.setenv("SNOWFLAKE_ROLE", "")

    with pytest.raises(ValidationError, match="role"):
        SnowflakeOmopBackend()


@pytest.mark.parametrize("missing", ["db", "user", "password"])
def test_the_postgres_settings_are_required_on_the_postgres_backend(missing):
    with pytest.raises(ValidationError, match=missing):
        PostgresOmopBackend(**{missing: ""})


# ── Error classification, not bound to psycopg2 ──────────────────────────────────────


def test_snowflake_missing_object_is_a_named_400(snowflake_backend):
    backend = snowflake_backend
    error = MagicMock()
    error.errno = 2003

    assert backend.classify_error(
        error, "002003 (42S02): SQL compilation error:\nObject 'OMOP.PERSONN' does not exist or not authorized."
    ) == ("table", "OMOP.PERSONN")


def test_snowflake_invalid_identifier_is_a_named_400(snowflake_backend):
    backend = snowflake_backend
    error = MagicMock()
    error.errno = 904

    assert backend.classify_error(
        error, "000904 (42000): SQL compilation error: error line 1 at position 7\ninvalid identifier 'PERSON_IDD'"
    ) == (
        "column",
        "PERSON_IDD",
    )


def test_snowflake_recognises_the_message_without_an_error_number(snowflake_backend):
    """The connector has not always carried ``errno``; the diagnostic must not depend on it."""
    backend = snowflake_backend

    assert backend.classify_error(Exception(), "Object 'OMOP.NOPE' does not exist") == ("table", "OMOP.NOPE")


def test_an_unrecognised_snowflake_error_stays_a_category(snowflake_backend):
    """Everything else is category-only: driver text can carry row values."""
    backend = snowflake_backend

    assert backend.classify_error(Exception(), "Warehouse 'FLIP_GSTT_WH' cannot be resumed") is None


def test_postgres_classification_is_unchanged():
    from psycopg2 import errors as pg_errors

    backend = PostgresOmopBackend()
    undefined_table = pg_errors.UndefinedTable()
    undefined_table.args = ('relation "omop.personn" does not exist',)

    assert backend.classify_error(undefined_table, str(undefined_table)) == ("table", "omop.personn")


def test_postgres_does_not_classify_a_snowflake_message():
    """Each backend recognises only its own driver, so a misconfiguration cannot be papered over."""
    assert PostgresOmopBackend().classify_error(Exception(), "Object 'X' does not exist") is None


# ── The engine's own grammar ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT person_id FROM omop.person",
        "SELECT p.person_id FROM omop.person AS p JOIN omop.death AS d ON d.person_id = p.person_id",
        "WITH c AS (SELECT person_id FROM omop.person) SELECT person_id FROM c UNION SELECT 1",
        "SELECT person_id FROM omop.person WHERE person_source_value = 'a;b' AND note = 'x -- y'",
        "SELECT g FROM GENERATE_SERIES(1, 10) AS g",
        "SELECT person_id FROM (SELECT person_id FROM omop.person) AS s",
    ],
)
def test_postgres_accepts_one_select_over_omop(sql):
    assert PostgresOmopBackend().reject_statement(sql) is None


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT 1; SELECT pg_sleep(1)", "Exactly one"),
        ("SELECT person_id FROM omop.person; SET statement_timeout = 0; COMMIT", "Exactly one"),
        ("", "Exactly one"),
        ("SET statement_timeout = 0", "Only SELECT"),
        ("DELETE FROM omop.person", "Only SELECT"),
        ("COPY omop.person TO STDOUT", "Only SELECT"),
        ("SELECT person_id FROM", "Could not validate"),
        ("SELECT rolname FROM pg_roles", "outside the OMOP schema"),
        ("SELECT rolname FROM pg_catalog.pg_roles", "outside the OMOP schema"),
        ("SELECT person_id FROM otherdb.omop.person", "outside the OMOP schema"),
        ("SELECT person_id FROM omop.person WHERE EXISTS (SELECT 1 FROM public.secrets)", "outside the OMOP schema"),
        ("SELECT person_id FROM omop.person FETCH FIRST (SELECT count(*) FROM pg_roles) ROWS ONLY", "outside"),
        # What PostgreSQL makes of an escape string that swallows the next literal's quote.
        (r"SELECT e'a\' AS person_id, ' FROM pg_authid --' AS y FROM omop.person", "outside the OMOP schema"),
    ],
)
def test_postgres_refuses_text_its_own_parser_reads_as_more(sql, reason):
    """Judged with PostgreSQL's parser, so a disagreement between sqlglot and the server shows here."""
    assert reason in (PostgresOmopBackend().reject_statement(sql) or "")


def test_snowflake_has_no_grammar_of_its_own_to_ask(snowflake_backend):
    backend = snowflake_backend

    assert backend.reject_statement("SELECT 1; SELECT 2") is None


# ── Result column names ──────────────────────────────────────────────────────────────


def test_snowflake_upper_folded_columns_come_back_lower_cased(snowflake_backend):
    """``routers/cohort.py`` indexes ``df[\"accession_id\"]`` in lower case, outside any try."""
    backend = snowflake_backend
    df = pd.DataFrame({"ACCESSION_ID": ["a"], "PERSON_ID": [1]})

    assert list(backend.normalise_columns(df).columns) == ["accession_id", "person_id"]


def test_a_quoted_snowflake_column_keeps_its_case(snowflake_backend):
    """Quoted identifiers survive on Postgres too, so the rule is one rule, not two."""
    backend = snowflake_backend
    df = pd.DataFrame({"Image date": ["2026-01-01"], "ACCESSION_ID": ["a"]})

    assert list(backend.normalise_columns(df).columns) == ["Image date", "accession_id"]


def test_postgres_column_names_are_untouched():
    df = pd.DataFrame({"accession_id": ["a"], "Image date": ["x"]})

    assert list(PostgresOmopBackend().normalise_columns(df).columns) == ["accession_id", "Image date"]


# ── The catalog rule ─────────────────────────────────────────────────────────────────


def test_postgres_rejects_every_catalog():
    """Postgres has no cross-database references, so a catalog can only be confusion."""
    assert PostgresOmopBackend().allows_catalog(exp.to_identifier("otherdb")) is False
    assert PostgresOmopBackend().pinned_catalog() is None


def test_snowflake_allows_only_its_own_database(snowflake_backend):
    backend = snowflake_backend

    assert backend.allows_catalog(exp.to_identifier("FLIP_TRUST_GSTT")) is True
    assert backend.allows_catalog(exp.to_identifier("flip_trust_gstt")) is True
    assert backend.allows_catalog(exp.to_identifier("FLIP_TRUST_OTHER")) is False


def test_snowflake_compares_a_quoted_name_exactly(snowflake_backend):
    """Unquoted folds to upper case; ``"flip_trust_gstt"`` is a different database."""
    backend = snowflake_backend

    assert backend.allows_catalog(exp.to_identifier("FLIP_TRUST_GSTT", quoted=True)) is True
    assert backend.allows_catalog(exp.to_identifier("flip_trust_gstt", quoted=True)) is False
    assert backend.names_schema(exp.to_identifier("omop"), "omop") is True
    assert backend.names_schema(exp.to_identifier("OMOP", quoted=True), "omop") is True
    assert backend.names_schema(exp.to_identifier("omop", quoted=True), "omop") is False


def test_postgres_compares_the_folded_schema_name():
    backend = PostgresOmopBackend()

    assert backend.names_schema(exp.to_identifier("omop", quoted=True), "omop") is True
    assert backend.names_schema(exp.to_identifier("OMOP", quoted=True), "omop") is False


def test_snowflake_pins_unqualified_tables_to_its_own_database(snowflake_backend):
    backend = snowflake_backend

    assert backend.pinned_catalog() == "FLIP_TRUST_GSTT"


def test_snowflake_refuses_a_stage_reference(snowflake_backend):
    """``FROM @stage`` reads staged FILES; pinning it would merely qualify it."""
    backend = snowflake_backend
    stage = sqlglot.parse_one("SELECT * FROM @my_stage", read="postgres").find(exp.Table)

    assert backend.reject_table_reference(stage) == "Stage references are not allowed."
    assert backend.reject_table_reference(exp.to_table("person")) is None


# ── Functions sqlglot types, so the unrecognised-function rule never sees them ───────


def test_postgres_refuses_no_typed_function():
    assert PostgresOmopBackend.refused_functions == ()


def test_every_ai_function_sqlglot_types_is_refused_on_snowflake():
    """Tripwire for a sqlglot upgrade that starts typing another ``AI_*`` function."""

    def subclasses(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    typed_ai = {cls for cls in subclasses(exp.Func) if any(name.startswith("AI_") for name in cls.sql_names())}

    assert typed_ai
    assert typed_ai <= set(SnowflakeOmopBackend.refused_functions)


# ── An OMOP in a PostgreSQL the node does not run (FLIP#2604) ────────────────────────


def _connect_args(monkeypatch, **env) -> dict:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with (
        patch.object(backend_module, "create_engine", return_value=MagicMock()) as create,
        patch.object(event, "listen"),
    ):
        PostgresOmopBackend().create_engine()
    return create.call_args.kwargs["connect_args"]


def test_the_nodes_own_omop_db_is_dialled_as_before(monkeypatch):
    assert set(_connect_args(monkeypatch)) == {"options"}


def test_a_verified_connection_names_the_baked_authorities(monkeypatch):
    args = _connect_args(monkeypatch, POSTGRES_SSLMODE="verify-full")
    assert args["sslmode"] == "verify-full"
    assert args["sslrootcert"] == "/etc/ssl/certs/omop-ca-bundle.pem"


def test_an_unverified_mode_names_no_authorities(monkeypatch):
    """libpq checks the certificate under `require` too, once it is given a CA file."""
    args = _connect_args(monkeypatch, POSTGRES_SSLMODE="require")
    assert args["sslmode"] == "require"
    assert "sslrootcert" not in args


def test_a_mistyped_sslmode_stops_the_service(monkeypatch):
    monkeypatch.setenv("POSTGRES_SSLMODE", "on")
    with pytest.raises(ValidationError):
        PostgresOmopBackend()


def test_only_postgres_looks_for_the_omop_tables(snowflake_backend):
    """On Snowflake a statement every 30 s could keep a billed warehouse running."""
    connection = MagicMock()
    connection.scalar.return_value = False
    assert PostgresOmopBackend().has_omop_tables(connection) is False
    assert connection.scalar.call_args.args[1] == {"person": "omop.person"}
    connection.reset_mock()
    assert snowflake_backend.has_omop_tables(connection) is True
    connection.scalar.assert_not_called()
