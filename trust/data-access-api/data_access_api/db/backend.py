# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

"""The OMOP backends: one per place a trust's OMOP can live (FLIP#13).

Each backend is a settings model. It reads its own connection settings from the environment
(``POSTGRES_*`` or ``SNOWFLAKE_*``), so a missing or empty one fails validation with the field's
name, and it carries everything dialect-specific about its target:

- how to build the SQLAlchemy engine,
- which schema the OMOP tables are in (cohort SQL always calls it ``omop``),
- which **sqlglot dialect** the validated cohort AST is emitted in,
- which **dangerous surface** the cohort validator allowlists against,
- how unquoted identifiers fold (lower case on PostgreSQL, upper case on Snowflake) and which
  catalog, if any, every table reference is pinned to,
- how a missing-table / missing-column error is recognised **without importing psycopg2**, and
- the SQL for the one thing OMOP's CDM cannot express portably: whole years of age.

The hub fans out ONE cohort SQL string, authored in the Postgres dialect. The trust parses it as
Postgres, validates it, and emits it in *this* backend's dialect, so no per-trust query authoring
and no hub change is needed.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

import pandas as pd
from pydantic import Field, FilePath, SecretStr, StringConstraints, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.exc import DisconnectionError
from sqlglot import exp

from data_access_api.config import get_settings
from data_access_api.utils.logger import logger
from data_access_api.utils.sql_parsers import extract_missing_identifier

# What ``classify_error`` reports: which kind of identifier the engine said was missing.
MissingIdentifier = tuple[Literal["table", "column"], str]

# A setting the backend cannot connect without. An empty kit line (``SNOWFLAKE_ROLE=``) is read
# as unset, so it fails the same way a missing one does.
Required = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# The schema the OMOP tables are in. A plain name, so it is emitted unquoted and resolves the way
# the engine folds it: ``omop`` and ``OMOP`` are the same schema on either engine.
SchemaName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]


class OmopBackend(BaseSettings, ABC):
    """One place a trust's OMOP CDM can live: its connection settings and its dialect."""

    # The process environment only, never the repo-root .env.development: that is the hub's file,
    # and its POSTGRES_* lines are flip-db's credentials.
    model_config = SettingsConfigDict(
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
        validate_by_name=True,
    )

    #: The schema the OMOP tables are in, on this engine. Cohort SQL calls it ``omop`` whatever its
    #: real name, so one query serves every trust; the validator points each reference here.
    schema_name: SchemaName = "omop"

    #: Short name, as carried by ``OMOP_BACKEND`` and reported by ``/health/omop``.
    name: ClassVar[str]
    #: sqlglot dialect the validated cohort AST is EMITTED in. The hub always authors in
    #: ``postgres`` (see ``SOURCE_DIALECT`` in services.cohort), so this is the transpile target.
    sqlglot_dialect: ClassVar[str]
    #: Whether the engine folds an unquoted identifier to upper case (Snowflake) rather than
    #: lower case (PostgreSQL). A quoted identifier is never folded, on either.
    folds_to_upper: ClassVar[bool]
    #: Set-returning functions permitted in a FROM clause. Allowlist, never a denylist.
    allowed_table_functions: ClassVar[frozenset[str]]
    #: Functions permitted anywhere an expression is. Superset of the table functions.
    allowed_functions: ClassVar[frozenset[str]]
    #: Functions sqlglot parses into a typed node that this backend must still refuse. The
    #: unrecognised-function rule only sees ``exp.Anonymous``, so these need naming by class.
    refused_functions: ClassVar[tuple[type[exp.Func], ...]] = ()

    @abstractmethod
    def create_engine(self) -> Engine:
        """Build the SQLAlchemy engine for this backend.

        Returns:
            Engine: A configured engine with statement logging disabled (cohort SQL and its
            bind parameters carry patient identifiers and must never reach stdout).
        """

    @abstractmethod
    def classify_error(self, orig: BaseException | None, message: str) -> MissingIdentifier | None:
        """Recognise a missing-table / missing-column error from this backend's driver.

        Args:
            orig (BaseException | None): The DBAPI exception SQLAlchemy wrapped.
            message (str): ``str(orig)``, stripped.

        Returns:
            MissingIdentifier | None: ``("table" | "column", identifier)`` when the error is
            one of those two diagnostics, else None (the caller answers an opaque category).
        """

    @abstractmethod
    def age_years_sql(self, column: str) -> str:
        """SQL for a person's age in whole years, in this backend's dialect.

        OMOP's CDM holds a birth datetime, not an age, and the engines spell the difference
        differently. Every form must yield the SAME integer so ``/cohort`` statistics are
        backend-independent in value as well as shape.

        Args:
            column (str): The birth-datetime column reference, e.g. ``p.birth_datetime``.

        Returns:
            str: An expression evaluating to completed years of age.
        """

    # ── Identifiers: one folding rule, and the catalog the backend pins ──────────────────

    def fold(self, name: str) -> str:
        """The name the engine resolves an unquoted identifier to.

        Args:
            name (str): The identifier as written.

        Returns:
            str: The name upper- or lower-cased, as this engine folds it.
        """
        return name.upper() if self.folds_to_upper else name.lower()

    def names(self, identifier: exp.Identifier, name: str) -> bool:
        """Whether the engine resolves an identifier to the object called ``name``.

        Compared the way the engine resolves it, never more loosely: an unquoted identifier is
        folded, a quoted one is exact. So on PostgreSQL ``"OMOP"`` is not ``omop``, and on
        Snowflake ``"omop"`` is not ``OMOP``.

        Args:
            identifier (exp.Identifier): The identifier as written in the query.
            name (str): The object's name, written as it would be unquoted.

        Returns:
            bool: True when the two resolve to the same object.
        """
        written = identifier.name if identifier.quoted else self.fold(identifier.name)
        return written == self.fold(name)

    def names_schema(self, identifier: exp.Identifier, schema: str) -> bool:
        """Whether an identifier resolves to the given schema on this backend."""
        return self.names(identifier, schema)

    def pinned_catalog(self) -> str | None:
        """The catalog every table reference is pinned to, or None where there is no catalog.

        Returns:
            str | None: The catalog name, or None (PostgreSQL has no cross-database namespace).
        """
        return None

    def allows_catalog(self, catalog: exp.Identifier) -> bool:
        """Whether a three-part ``catalog.schema.table`` reference may name this catalog.

        Only the backend's own pinned catalog: on PostgreSQL, which has none, a catalog part can
        only be an attempt to confuse the schema check, so every one is refused.
        """
        pinned = self.pinned_catalog()
        return pinned is not None and self.names(catalog, pinned)

    def result_column_name(self, name: object) -> str:
        """Fold one result column name back to the lower case consumers index by.

        A label the engine folded (all upper case on Snowflake, all lower on PostgreSQL) came
        from an unquoted identifier and is lower-cased. Any other label came from a QUOTED
        identifier and is left exactly as the engine returned it.

        Args:
            name (object): The column label pandas returned.

        Returns:
            str: The canonical column name.
        """
        label = str(name)
        return label.lower() if label == self.fold(label) else label

    def normalise_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Rename a result frame's columns through :meth:`result_column_name`.

        Args:
            df (pd.DataFrame): The frame as the driver returned it.

        Returns:
            pd.DataFrame: The same frame with canonical column names.
        """
        df.columns = pd.Index([self.result_column_name(column) for column in df.columns])
        return df

    # ── Hooks a backend overrides only where it has something to add ─────────────────────

    def reject_table_reference(self, table: exp.Table) -> str | None:
        """A backend-specific reason this table reference must be refused, if any.

        Args:
            table (exp.Table): The FROM-clause item.

        Returns:
            str | None: The refusal reason, or None when the reference is acceptable.
        """
        return None

    def reject_statement(self, sql: str) -> str | None:
        """A reason the engine must not be sent this text, judged with the engine's own grammar.

        The cohort validator works on sqlglot's reading of a query, and the engine reads the
        emitted text with its own lexer. Where the engine's grammar is available it is asked
        directly, on the validated text and again just before execution.

        Args:
            sql (str): The text about to be sent to the engine.

        Returns:
            str | None: The refusal reason, or None when the text is acceptable or the backend
            has no grammar of its own to ask.
        """
        return None


class PostgresOmopBackend(OmopBackend):
    """The node's own PostgreSQL OMOP (``omop-db``, or an external one): the shipped default."""

    name = "postgres"
    sqlglot_dialect = "postgres"
    folds_to_upper = False

    # An unqualified table-valued function carries no name and no schema on its exp.Table
    # node, so the schema pin cannot reach it — and Postgres resolves it through the implicit
    # pg_catalog, the same route the pin exists to close. There is no schema to pin it to
    # (these live in pg_catalog, not omop), so the only available control is an allowlist.
    # Keep it an allowlist, never a denylist of dangerous names: ``query_to_xml`` executes a
    # SQL string that sqlglot never parses, so it bypasses every other rule in validate_query,
    # and the next such function is one Postgres release away.
    allowed_table_functions = frozenset({"generate_series", "unnest"})
    # ``age`` is allowed because deriving patient age is an ordinary cohort filter and sqlglot
    # happens to leave it Anonymous.
    # ``make_date``: OMOP stores date of birth as year/month/day columns; like ``age`` it is a
    # pure constructor.
    allowed_functions = allowed_table_functions | frozenset({"age", "make_date"})

    # The container's names. Compose and Helm map the kit's lines onto them (DATA_ACCESS_POSTGRES_USER
    # onto POSTGRES_USER, OMOP_POSTGRES_DB onto POSTGRES_DB, ...), so no kit file changes.
    model_config = SettingsConfigDict(env_prefix="POSTGRES_")

    host: Required = "omop-db"
    port: int = 5432
    db: Required
    user: Required
    password: SecretStr = Field(min_length=1)
    schema_name: SchemaName = Field("omop", validation_alias="POSTGRES_SCHEMA")

    @property
    def url(self) -> URL:
        """The ``postgresql+psycopg2://`` URL, password included: never render it into a log.

        The driver is named because a bare ``postgresql://`` lets SQLAlchemy pick one, and this
        service ships psycopg2 only. ``URL.create`` escapes @, / and : in the credentials.
        """
        return URL.create(
            "postgresql+psycopg2",
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.db,
        )

    def create_engine(self) -> Engine:
        """Build the psycopg2 engine: read-only sessions, reset every time one is handed out.

        The pool keeps a handful of server sessions and gives the next request whichever is
        free, so anything one request leaves on its session is the next request's starting
        point. ``_POSTGRES_SESSION_OPTIONS`` sets what a clean session is, and the ``checkout``
        hook puts each session back to it before use.
        """
        engine = create_engine(self.url, echo=False, connect_args={"options": _POSTGRES_SESSION_OPTIONS})
        event.listen(engine, "checkout", _postgres_reset_session)
        return engine

    def reject_statement(self, sql: str) -> str | None:
        """Require that PostgreSQL's own parser reads the text as one SELECT over the OMOP schema.

        pglast wraps libpg_query, the parser the server itself is built from, so this is the
        server's reading of the text rather than sqlglot's: how many statements it holds, and
        which relations it names. psycopg2 sends a query with the simple protocol, where the
        server runs every statement in the string, so "exactly one" is checked here and not
        left to the driver. Every relation must be qualified with the OMOP schema, or unqualified and the
        name of a CTE in the statement: the validator qualifies every other reference, so an
        unqualified name that is not a CTE is text the validator did not put there.
        """
        from pglast import ast, parse_sql
        from pglast.parser import ParseError
        from pglast.visitors import Visitor

        try:
            statements = parse_sql(sql)
        except ParseError:
            return "Could not validate query."
        if len(statements) != 1:
            return "Exactly one SQL statement is allowed per request."
        statement = statements[0].stmt
        if not isinstance(statement, ast.SelectStmt):
            return "Only SELECT statements are allowed."

        class Relations(Visitor):
            def __init__(self) -> None:
                super().__init__()
                self.ctes: set[str] = set()
                self.relations: list[ast.RangeVar] = []

            def visit_CommonTableExpr(self, ancestors: object, node: ast.CommonTableExpr) -> None:
                if node.ctename:
                    self.ctes.add(node.ctename)

            def visit_RangeVar(self, ancestors: object, node: ast.RangeVar) -> None:
                self.relations.append(node)

        found = Relations()
        found(statement)
        for relation in found.relations:
            in_omop = relation.schemaname == self.fold(self.schema_name) and relation.catalogname is None
            is_cte = relation.schemaname is None and relation.relname in found.ctes
            if not (in_omop or is_cte):
                return "A table reference is outside the OMOP schema."
        return None

    def classify_error(self, orig: BaseException | None, message: str) -> MissingIdentifier | None:
        """Recognise psycopg2's ``UndefinedTable`` / ``UndefinedColumn``.

        Imported lazily so this module stays importable on a trust that has no psycopg2 in its
        image — the error path must not be the thing that binds the service to one driver.
        """
        try:
            from psycopg2 import errors as pg_errors
        except ImportError:  # pragma: no cover - psycopg2 ships with this service
            return None
        if isinstance(orig, pg_errors.UndefinedTable):
            return ("table", extract_missing_identifier(message, r'relation "([^"]+)" does not exist'))
        if isinstance(orig, pg_errors.UndefinedColumn):
            return ("column", extract_missing_identifier(message, r'column "([^"]+)" does not exist'))
        return None

    def age_years_sql(self, column: str) -> str:
        """``AGE()`` in whole years — the historical expression, kept byte for byte."""
        return f"DATE_PART('year', AGE(CURRENT_DATE, {column}))"


# Session defaults sent in the connection's startup packet, which makes them the values
# ``DISCARD ALL`` returns a session to.
#   - default_transaction_read_only: every transaction on the session is READ ONLY. The role
#     already holds no write grant; this also stops what a grant does not cover, such as the
#     role altering its own password or settings.
#   - standard_conforming_strings: a backslash in a plain ``'...'`` literal is a backslash.
#     The cohort validator and pglast both read literals that way, so the server must too,
#     whatever its own default.
_POSTGRES_SESSION_OPTIONS = "-c default_transaction_read_only=on -c standard_conforming_strings=on"


def _snowflake_check_session(dbapi_connection: Any, _connection_record: object, _connection_proxy: object) -> None:
    """SQLAlchemy ``checkout`` hook: hand out a live session, checked by the driver's heartbeat.

    Raises:
        DisconnectionError: If the session no longer answers; the pool then connects again.
    """
    if not dbapi_connection.is_valid():
        raise DisconnectionError("The Snowflake session no longer answers.")


def _postgres_reset_session(dbapi_connection: Any, _connection_record: object, _connection_proxy: object) -> None:
    """SQLAlchemy ``checkout`` hook: hand out a session that carries nothing from its last use.

    ``DISCARD ALL`` puts every setting back to the connection's defaults and drops temporary
    tables, prepared statements, cursors, advisory locks and LISTEN registrations. The pool's
    own rollback on return does not: it undoes nothing that was committed. ``DISCARD ALL``
    cannot run inside a transaction block, hence autocommit around it.

    Args:
        dbapi_connection (Any): The psycopg2 connection being checked out.

    Raises:
        DisconnectionError: When the session cannot be reset. The pool discards the connection
            and tries another, so a session that cannot be cleaned is never used.
    """
    try:
        dbapi_connection.autocommit = True
        with dbapi_connection.cursor() as cursor:
            cursor.execute("DISCARD ALL")
        dbapi_connection.autocommit = False
    except Exception as e:
        logger.error(f"OMOP session could not be reset ({type(e).__name__}); discarding the connection")
        raise DisconnectionError("OMOP session could not be reset") from None


class SnowflakeOmopBackend(OmopBackend):
    """A trust's OMOP in the site's own Snowflake account, in its schema ``OMOP`` (FLIP#13).

    Three ways to sign in, and **no password**:

    - **Key pair**, when ``SNOWFLAKE_PRIVATE_KEY_FILE`` is set: a node outside Snowflake signs
      in as the ``TYPE = SERVICE`` user ``SNOWFLAKE_USER`` with an unencrypted PKCS#8 PEM key.
      The key is a read-only file on the node; a passphrase stored beside it would add nothing.
    - **Programmatic access token** (PAT), when ``SNOWFLAKE_PAT_FILE`` is set: the same user, for a
      site that issues tokens and not key pairs. It expires, and cohort queries stop when it does.
    - **The SPCS session token** otherwise: a service on Snowpark Container Services is handed
      a short-lived OAuth token at ``SNOWFLAKE_TOKEN_FILE`` and holds no credential of its own.

    The connector reads the file itself, each time it opens a session, so a token renewed under a
    running service is picked up by the next connection.
    """

    model_config = SettingsConfigDict(env_prefix="SNOWFLAKE_")

    name = "snowflake"
    sqlglot_dialect = "snowflake"
    folds_to_upper = True

    account: Required
    warehouse: Required
    database: Required
    schema_name: SchemaName = Field("OMOP", validation_alias="SNOWFLAKE_SCHEMA")
    role: Required
    user: str | None = None
    private_key_file: FilePath | None = None
    pat_file: FilePath | None = None
    token_file: Path = Path("/snowflake/session/token")
    # Set by SPCS inside a container service; off SPCS the connector derives it from the account.
    host: str | None = None

    # Snowflake's dangerous surface is NOT Postgres's, and reusing the Postgres allowlist
    # would both admit nothing useful and say nothing true. What matters here parses
    # perfectly cleanly as an ordinary function call and lands in exp.Anonymous:
    #   - SYSTEM$… built-ins (SYSTEM$GET_PRIVATELINK_CONFIG, SYSTEM$EXTERNAL_TABLE_PIPE_STATUS)
    #   - TABLE(RESULT_SCAN(LAST_QUERY_ID())) — replays ANOTHER query's result set, so it
    #     reaches rows this validator never saw,
    #   - external functions and user-defined functions, which execute code off-warehouse,
    #   - stage references (``FROM @stage``), which read files rather than tables.
    # So the posture stays "reject every unrecognised function", and the allowlist is empty.
    # ``flatten`` is absent because the query is parsed as PostgreSQL, where sqlglot reads it
    # as an array function and emits ARRAY_FLATTEN; the portable spelling is ``unnest``, which
    # is emitted as ``TABLE(FLATTEN(INPUT => ...))``.
    # ``age`` is deliberately absent — Snowflake has no AGE(), so admitting it would turn a
    # clean 400 into a runtime failure inside the warehouse.
    allowed_table_functions = frozenset[str]()
    allowed_functions = allowed_table_functions
    # Functions that hand row values to a model. sqlglot types these, so they never reach the
    # unrecognised-function rule; the untyped ones (AI_COMPLETE, SNOWFLAKE.CORTEX.*) do. An
    # allowlist of typed classes is not practical — sqlglot has several hundred and no family
    # base class for these — so this is an explicit list, and test_backend.py fails when a
    # sqlglot upgrade types another ``AI_*`` function that is missing from it.
    refused_functions = (
        exp.AIAgg,
        exp.AIClassify,
        exp.AIEmbed,
        exp.AIForecast,
        exp.AIGenerate,
        exp.AISimilarity,
        exp.AISummarizeAgg,
        exp.FeaturesAtTime,
        exp.GenerateBool,
        exp.GenerateDouble,
        exp.GenerateEmbedding,
        exp.GenerateInt,
        exp.GenerateTable,
        exp.GenerateText,
        exp.MLForecast,
        exp.MLTranslate,
        exp.Predict,
        exp.VectorSearch,
    )

    @field_validator("private_key_file", "pat_file", mode="before")
    @classmethod
    def _empty_path_is_unset(cls, value: object) -> object:
        # The Compose overlay sets both variables and leaves the one the kit does not use empty.
        return None if value == "" else value

    @model_validator(mode="after")
    def _one_credential_that_names_its_user(self) -> SnowflakeOmopBackend:
        if self.private_key_file is not None and self.pat_file is not None:
            raise ValueError("Set SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PAT_FILE, not both.")
        if (self.private_key_file or self.pat_file) is not None and not self.user:
            name = "SNOWFLAKE_PRIVATE_KEY_FILE" if self.private_key_file else "SNOWFLAKE_PAT_FILE"
            raise ValueError(f"{name} requires SNOWFLAKE_USER (the service user it signs in as).")
        return self

    def connect_args(self) -> dict[str, Any]:
        """The connector's arguments: where to connect, as whom, and how to prove it.

        Returns:
            dict[str, Any]: Arguments for ``snowflake.connector.connect``.
        """
        args: dict[str, Any] = {
            "account": self.account,
            "warehouse": self.warehouse,
            "database": self.database,
            "schema": self.schema_name,
            "role": self.role,
            # Left False so an idle session lapses with an auto-suspending warehouse rather than
            # holding it open. The statement guard is the warehouse's own
            # STATEMENT_TIMEOUT_IN_SECONDS, set by the grant script.
            "client_session_keep_alive": False,
        }
        if self.host:
            args["host"] = self.host
        if self.private_key_file is not None:
            return {**args, "user": self.user, "private_key_file": str(self.private_key_file)}
        if self.pat_file is not None:
            return {
                **args,
                "user": self.user,
                "authenticator": "PROGRAMMATIC_ACCESS_TOKEN",
                "token_file_path": str(self.pat_file),
            }
        return {**args, "authenticator": "oauth", "token_file_path": str(self.token_file)}

    def create_engine(self) -> Engine:
        """Build the Snowflake engine, whose pool checks and returns connections without SQL.

        Snowflake drops idle sessions, so a pooled connection is checked each time one is handed
        out, and replaced after an hour. The check is the driver's heartbeat, not
        ``pool_pre_ping``, whose ``SELECT 1`` could keep the billed warehouse from suspending:
        ``/health/omop`` opens a connection every 30 s. The pool's rollback on return is off for
        the same reason; after a query SQLAlchemy's ``Connection`` sends its own. Everything the
        connector needs is in ``connect_args``; the URL only names the dialect.
        """
        engine = create_engine(
            URL.create("snowflake"),
            echo=False,
            connect_args=self.connect_args(),
            pool_recycle=3600,
            pool_reset_on_return=None,
        )
        event.listen(engine, "checkout", _snowflake_check_session)
        return engine

    def pinned_catalog(self) -> str | None:
        """This trust's OMOP database: on Snowflake ``DB.SCHEMA.TABLE`` is the normal form."""
        return self.database

    def reject_table_reference(self, table: exp.Table) -> str | None:
        """Refuse a stage reference.

        ``FROM @mystage`` reads staged FILES rather than a table. Parsed as PostgreSQL it is
        a table whose name is a parameter, which the schema pin would simply qualify and
        emit as ``omop.$mystage``.
        """
        if isinstance(table.this, exp.Parameter):
            return "Stage references are not allowed."
        return None

    def classify_error(self, orig: BaseException | None, message: str) -> MissingIdentifier | None:
        """Recognise Snowflake's object/identifier diagnostics.

        Matched on the driver's error NUMBER where it is available and on the message shape
        otherwise, never on an ``isinstance`` against the connector's exception classes: the
        whole point of the seam is that the diagnostic path is not bound to one driver, and
        the connector raises the same ``ProgrammingError`` class for both cases anyway.
        """
        errno = getattr(orig, "errno", None)
        if errno == _SNOWFLAKE_OBJECT_DOES_NOT_EXIST or re.search(_OBJECT_MISSING_PATTERN, message):
            return ("table", extract_missing_identifier(message, _OBJECT_MISSING_PATTERN))
        if errno == _SNOWFLAKE_INVALID_IDENTIFIER or re.search(_INVALID_IDENTIFIER_PATTERN, message):
            return ("column", extract_missing_identifier(message, _INVALID_IDENTIFIER_PATTERN))
        return None

    def age_years_sql(self, column: str) -> str:
        """Completed years of age, matching PostgreSQL's ``AGE()`` value exactly.

        ``DATEDIFF('year', ...)`` on Snowflake counts calendar-year boundaries, so it reads
        one too high until the birthday has passed; the CASE subtracts that year back off.
        The result is completed years, the same integer ``DATE_PART('year', AGE(...))``
        returns on PostgreSQL, so the decade buckets on ``/cohort`` agree across backends.
        """
        return (
            f"(DATEDIFF('year', {column}, CURRENT_DATE) - CASE WHEN "
            f"(MONTH(CURRENT_DATE) < MONTH({column})) OR "
            f"(MONTH(CURRENT_DATE) = MONTH({column}) AND DAY(CURRENT_DATE) < DAY({column})) "
            "THEN 1 ELSE 0 END)"
        )


# Snowflake driver error numbers for the two diagnostics worth echoing back. Kept as plain
# ints rather than imported constants so this module never needs the connector installed.
_SNOWFLAKE_OBJECT_DOES_NOT_EXIST = 2003
_SNOWFLAKE_INVALID_IDENTIFIER = 904

# Snowflake phrases these two as English text, the same way Postgres does. Matched
# case-insensitively (inline ``(?i)``, so the same pattern string serves both the match test
# and ``extract_missing_identifier``) because the connector has varied the capitalisation
# across releases.
_OBJECT_MISSING_PATTERN = r"(?i)Object '([^']+)' does not exist"
_INVALID_IDENTIFIER_PATTERN = r"(?i)invalid identifier '([^']+)'"


_BACKENDS: dict[str, type[OmopBackend]] = {
    PostgresOmopBackend.name: PostgresOmopBackend,
    SnowflakeOmopBackend.name: SnowflakeOmopBackend,
}

_backend: OmopBackend | None = None


def get_backend() -> OmopBackend:
    """The configured OMOP backend, built and validated once, then reused.

    ``main`` calls this at import, so a kit missing a setting the backend needs stops the service
    at start-up with the setting's name, rather than at the first cohort query.

    Returns:
        OmopBackend: The backend named by ``OMOP_BACKEND``, with its settings read.
    """
    global _backend
    if _backend is None:
        name = get_settings().OMOP_BACKEND
        _backend = _BACKENDS[name]()
        logger.info(f"OMOP backend: {name}")
    return _backend


def reset_backend() -> None:
    """Forget the cached backend, so the next call re-reads ``OMOP_BACKEND`` and its settings."""
    global _backend
    _backend = None
