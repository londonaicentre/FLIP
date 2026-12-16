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

import datetime
import re
from collections.abc import Callable, Mapping
from typing import Any

import pandas as pd
import sqlglot
from fastapi import HTTPException
from sqlalchemy import Engine, bindparam, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.sql.elements import TextClause
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import TokenType

from data_access_api.config import get_settings
from data_access_api.db.backend import OmopBackend, get_backend
from data_access_api.db.database import get_engine
from data_access_api.routers.schema import CohortQueryInput, StatisticsResponse
from data_access_api.services.query_cache import get_cached_result, set_cached_result
from data_access_api.utils.logger import logger

# The one schema cohort SQL may name. A logical name, the same on every trust: the validator
# points each reference at the backend's real schema (``OmopBackend.schema_name``), so the hub's
# one query string serves every trust whatever its OMOP schema is called. FLIP's own SQL is
# written the same way (``_omop_sql``).
ALLOWED_SCHEMA = "omop"
_OMOP_QUALIFIER = re.compile(rf"\b{ALLOWED_SCHEMA}\.")


def _omop_sql(sql: str) -> TextClause:
    """FLIP's own SQL, written against ``omop.`` like a cohort query, naming this backend's schema.

    Args:
        sql (str): The statement, with every OMOP table qualified as ``omop.<table>``.

    Returns:
        TextClause: The statement with ``omop.`` replaced by the backend's schema.
    """
    return text(_OMOP_QUALIFIER.sub(f"{get_backend().schema_name}.", sql))


# The dialect cohort SQL is AUTHORED in. The central hub fans out ONE query string to every
# trust in a project and every ``query.sql`` in this repo is written as PostgreSQL, so the
# source dialect is a constant and only the EMIT dialect follows the backend (FLIP#13).
# Parsing and identifier folding therefore stay Postgres-shaped on every backend, which is
# what keeps the ``omop`` schema pin and the CTE exemption comparing against the same folded
# names the author wrote. Snowflake upper-folds UNQUOTED identifiers itself, so the
# lower-case names sqlglot emits resolve to the upper-case OMOP objects, while a quoted
# identifier survives emission quoted and keeps its case on both backends.
SOURCE_DIALECT = "postgres"

# The dangerous-surface allowlists live on the BACKEND (``db/backend.py``), because the
# surface itself is backend-specific while the posture is not. Postgres's is about
# ``pg_catalog`` reachability (``query_to_xml``, ``pg_read_file``, ``dblink``); Snowflake's is
# about ``SYSTEM$...``, ``RESULT_SCAN(LAST_QUERY_ID())``, external functions and stages. What
# both share — and what makes this tractable — is the reject-unknown-by-default stance:
# sqlglot models the ordinary cohort functions (COUNT, SUM, DATE_PART, COALESCE, SUBSTRING,
# ...) as typed nodes and wraps everything it does not recognise in ``exp.Anonymous``. So an
# unrecognised function is rejected wherever it appears — a FROM item, a LATERAL item, the
# select list, a WHERE predicate, a subquery — unless the backend's allowlist names it. Not
# every dangerous name lands in ``exp.Anonymous``, though: sqlglot types several hundred
# functions, so the typed ones are held to their own allowlist (``_ALLOWED_FUNCTION_NODES``
# below). The schema pin and the FROM-clause allowlist both
# key on ``exp.Table`` nodes, which is why the tree-wide Anonymous walk exists at all:
# ``FROM LATERAL query_to_xml(...)`` is an ``exp.Lateral``, and ``SELECT pg_read_file(...)``
# is neither. Keep each list an allowlist, never a denylist of dangerous names:
# ``query_to_xml`` executes a SQL string that sqlglot never parses, so it bypasses every
# other rule in validate_query, and the next such function is one release away.

# Cheapest possible "is the vocabulary there?" test: an existence probe, not a count. On a
# loaded trust concept_ancestor holds ~33M rows, so COUNT(*) would be a seq scan on the very
# path we are trying not to slow down.
_VOCABULARY_PROBE = "SELECT 1 FROM omop.concept_ancestor LIMIT 1"


def _warn_if_vocabulary_missing() -> None:
    """Log an ERROR when a zero-row cohort is explained by an unloaded OMOP vocabulary.

    The trust-data seed loads only the free DICOM vocabulary; the licensed core vocabulary (which
    fills ``concept_ancestor``) is a separate, credentialed, ~25-minute step. Until it runs, every
    cohort query matches nothing while the imaging tables look perfectly healthy — so the failure
    reads as a bad query or a broken import rather than a missing core-vocabulary load.

    Deliberately best-effort and side-effect-free: this runs on a path that has already
    decided its response, so a failure here must never turn a valid privacy-suppressed answer
    into an error. Only called for a genuine zero — a below-threshold but non-zero cohort
    proves the vocabulary is fine.
    """
    try:
        with get_engine().connect() as connection:
            if connection.execute(_omop_sql(_VOCABULARY_PROBE)).first() is not None:
                return
    except SQLAlchemyError as exc:
        # Never escalate: the caller's response is already correct without this diagnosis.
        logger.debug(f"Could not check whether the OMOP vocabulary is loaded ({type(exc).__name__})")
        return

    logger.error(
        "Cohort query returned 0 records AND the OMOP vocabulary is not loaded "
        "(omop.concept_ancestor is empty). Cohort queries resolve concept sets through the "
        "vocabulary, so every query on this trust will match nothing until it is loaded. "
        "The licensed core vocabulary is loaded separately from the trust-data seed — run: "
        "make -C trust/omop-db load-omop-vocab OMOP_DB_PORT=<this trust's port>."
    )


# Reject pathologically large queries before sqlglot does any work — cheap DoS guard
# at the API layer. The DB role limits blast radius too, but rejecting here is
# defence in depth and stops the parser allocating an arbitrarily large AST.
MAX_QUERY_LENGTH = 10_240  # 10 KiB

# Columns a cohort can expose its subjects through, checked in this order by
# ``count_distinct_subjects``. ``accession_id`` matches the column the imaging pull selects and
# that the hub requires of every imaging project.
SUBJECT_ID_COLUMN = "person_id"
ACCESSION_ID_COLUMN = "accession_id"

# The answer to a cohort whose SELECT list provably has no person_id. It describes the query's shape
# and never its contents, so unlike a below-threshold refusal it is safe to be specific: it cannot be
# used as a membership oracle, and the researcher needs to know which column to add.
UNCOUNTABLE_SUBJECTS_DETAIL = (
    "Cohort query must return person_id: add a person_id column to the SELECT list (and an "
    "accession_id column for an imaging cohort), so the cohort can be counted per patient."
)
# The answer to an imaging cohort with more than one row per study (FLIP#2582). One row is one study,
# which is what lets the row count be shown as "N studies" and is what the import pulls. It is given
# only once the cohort has cleared the disclosure threshold (see require_one_row_per_study), so it
# says nothing about a small cohort. A cohort without accession_id may repeat a person_id (one row per
# visit or measurement); its patient count is reported beside the row count instead.
DUPLICATE_ACCESSION_ROWS_DETAIL = (
    "Cohort query returns more than one row for an accession_id: an imaging cohort has one row per "
    "study. Collapse the per-series rows, for example with SELECT DISTINCT or GROUP BY accession_id."
)

# Top-level statement shapes that count as SELECT-like for the cohort API. This is an
# allowlist and must stay one — never add ``exp.Command``, sqlglot's catch-all for syntax it
# does not model (``EXPLAIN`` lands there, as does anything a future sqlglot stops
# understanding). A Command node round-trips the raw text verbatim and exposes no children,
# so the DML, schema and LIMIT/OFFSET walks below would all traverse nothing and pass it
# through unchecked.
_ALLOWED_QUERY_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

# Data-modifying nodes rejected anywhere in the tree, not just at the top level.
# Postgres allows a writable CTE — ``WITH x AS (DELETE ... RETURNING *) SELECT * FROM x``
# — which sqlglot parses with a top-level ``exp.Select``, so the SELECT-shape check
# alone passes it through. ``exp.Into`` is the ``INTO`` clause of ``SELECT ... INTO t``
# — ``CREATE TABLE AS`` in Postgres, but still an ``exp.Select`` carrying none of the
# four DML node types, so it needs its own entry here.
_DATA_MODIFYING_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Into,
)


# What a table reference may carry besides its name. An allowlist, so a clause sqlglot learns to
# parse later is refused until someone adds it here. It leaves out Snowflake time travel
# (``AT`` / ``BEFORE``, sqlglot's ``when``) and ``CHANGES``, which read rows as they were before
# a patient was withdrawn, and the ``FILE_FORMAT`` / ``PATTERN`` options of a staged-file read.
_ALLOWED_TABLE_ARGS = frozenset(
    {"this", "db", "catalog", "alias", "joins", "laterals", "pivots", "sample", "only", "ordinality"}
)

# Types a query may name, in a ``CAST`` / ``::`` or anywhere else a type is written (a typed
# literal, a column definition on a FROM-clause alias).
# An allowlist of ordinary scalars, for the reason the function lists are allowlists: converting
# to an object-identifier type (``regclass``, ``regtype``, ``regproc``, ``oid`` ...) looks the
# value up in the catalog, and the next type that reads something on conversion is one release
# away. sqlglot keeps the object-identifier types off this enum and models a type it does not
# know as ``USERDEFINED``, so both are refused by construction, as are array, JSON and XML types.
_ALLOWED_DATA_TYPES = frozenset(
    {
        exp.DataType.Type.BOOLEAN,
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.INT,
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.DECIMAL,
        exp.DataType.Type.FLOAT,
        exp.DataType.Type.DOUBLE,
        exp.DataType.Type.CHAR,
        exp.DataType.Type.VARCHAR,
        exp.DataType.Type.TEXT,
        exp.DataType.Type.DATE,
        exp.DataType.Type.TIME,
        exp.DataType.Type.TIMETZ,
        exp.DataType.Type.TIMESTAMP,
        exp.DataType.Type.TIMESTAMPTZ,
        exp.DataType.Type.INTERVAL,
        exp.DataType.Type.UUID,
    }
)

# Every node a cohort query may contain, by sqlglot class name. The validator emits nothing it
# does not name here, so a function, operator or clause sqlglot parses today or learns to parse
# later is refused until someone adds it. Matched on the exact class: naming ``Cast`` does not
# admit ``TryCast``. Two sets only for reading; a node must be in one of them.
#
# Functions (every ``exp.Func`` subclass, which in sqlglot includes AND / OR / CASE / CAST).
# ``Anonymous`` is a call sqlglot does not model; its name is checked against the backend's
# list. Left out on purpose: the nodes that print a string argument as a name or keyword
# (``AnonymousAggFunc``, ``CombinedAggFunc``, ``ParameterizedAgg``, ``CombinedParameterizedAgg``,
# ``SHA2``, the date add / diff / trunc family, ``NextValueFor``), session and catalog readers
# (``CurrentUser``, ``CurrentSchema``, ``CurrentVersion`` ...), and anything that pads or
# repeats to a caller-chosen size.
_ALLOWED_FUNCTION_NODES = frozenset(
    {
        # logic, conditionals and conversion
        *("And", "Or", "Exists", "Case", "If", "Coalesce", "Nullif", "Greatest", "Least", "Cast"),
        # aggregates
        *("Count", "Sum", "Avg", "Min", "Max", "Stddev", "StddevPop", "StddevSamp", "Variance", "VariancePop"),
        *("ArrayAgg", "GroupConcat", "LogicalAnd", "LogicalOr", "PercentileCont", "PercentileDisc"),
        # window functions
        *("RowNumber", "Rank", "DenseRank", "PercentRank", "CumeDist", "Ntile", "Lag", "Lead"),
        *("FirstValue", "LastValue", "NthValue"),
        # strings
        *("Upper", "Lower", "Trim", "Length", "Substring", "Left", "Right", "Replace", "Concat", "ConcatWs"),
        *("StrPosition", "SplitPart", "Initcap", "RegexpLike", "RegexpILike"),
        # numbers
        *("Abs", "Round", "Ceil", "Floor", "Trunc", "Pow", "Sqrt", "Exp", "Ln", "Log", "Sign"),
        # dates and times
        *("Extract", "CurrentDate", "CurrentTimestamp", "TimestampTrunc", "TimeToStr", "StrToDate", "StrToTime"),
        # arrays and row generators
        *("Array", "Unnest", "ExplodingGenerateSeries", "GenerateSeries", "Anonymous"),
    }
)
# Everything else: statements, clauses, references, literals and operators.
_ALLOWED_SYNTAX_NODES = frozenset(
    {
        # statements and clauses
        *("Select", "Union", "Intersect", "Except", "Subquery", "With", "CTE", "From", "Join", "Lateral"),
        *("Where", "Group", "Having", "Order", "Ordered", "Distinct", "Limit", "Offset", "Fetch", "LimitOptions"),
        *("Rollup", "Cube", "GroupingSets", "Window", "WindowSpec", "WithinGroup", "Filter", "Values"),
        *("TableSample", "Pivot", "PivotAlias"),
        # references and aliases
        *("Table", "TableAlias", "Column", "Identifier", "Star", "Alias"),
        # values: a plain string or number, a keyword argument (see _ALLOWED_KEYWORD_ARGUMENTS), a type
        *("Literal", "Null", "Boolean", "Var", "Interval", "DataType", "DataTypeParam", "Tuple", "Paren"),
        # operators
        *("EQ", "NEQ", "GT", "GTE", "LT", "LTE", "NullSafeEQ", "NullSafeNEQ", "Is", "Not", "In", "Between"),
        *("Like", "ILike", "SimilarTo", "Escape", "Any", "All"),
        *("Add", "Sub", "Mul", "Div", "Mod", "Neg", "DPipe", "AtTimeZone"),
    }
)
_ALLOWED_NODES = _ALLOWED_FUNCTION_NODES | _ALLOWED_SYNTAX_NODES

# sqlglot prints an ``exp.Var`` as bare text, and turns some string arguments into one
# (``DATE_PART('year', d)`` is emitted ``EXTRACT(year FROM d)``). So a Var may only be one of
# these words: the date and time fields and the two built-in sampling methods.
_ALLOWED_KEYWORD_ARGUMENTS = frozenset(
    {
        *("MICROSECOND", "MICROSECONDS", "MILLISECOND", "MILLISECONDS", "SECOND", "SECONDS", "MINUTE", "MINUTES"),
        *("HOUR", "HOURS", "DAY", "DAYS", "WEEK", "WEEKS", "MONTH", "MONTHS", "QUARTER", "YEAR", "YEARS"),
        *("DECADE", "CENTURY", "MILLENNIUM", "EPOCH", "DOW", "DOY", "ISODOW", "ISOYEAR"),
        *("BERNOULLI", "SYSTEM"),
    }
)

# The quantity of an INTERVAL literal: ``'5'``, ``'90 days'``, ``'1 year 2 months'``, ``'01:30:00'``.
_PLAIN_INTERVAL = re.compile(r"[0-9A-Za-z :.+-]*")

# What may sit inside a PIVOT's IN list: the pivoted column and literal values, optionally
# aliased. ``IN (ANY ...)`` and a sub-query make the result's column names out of row values.
_ALLOWED_PIVOT_FIELD_NODES = (exp.In, exp.Column, exp.Identifier, exp.Literal, exp.PivotAlias)


# Marks a refusal that is about the query's own shape. Every such detail is made from the
# submitted text alone, before any row is read, so it may be shown to the submitter; nothing the
# database says is marked. trust-api recognises the refusal by this header, never by its wording,
# and relays the detail of a response that carries it and of no other.
REFUSAL_HEADER = "X-FLIP-Refusal"
INVALID_QUERY = "invalid_query"

# sqlglot underlines the offending token with terminal escape codes; the detail is read in a browser.
_TERMINAL_CODES = re.compile(r"\x1b\[[0-9;]*m")


def _invalid_query(detail: str) -> HTTPException:
    logger.warning(f"Query validation failed: {detail}")
    return HTTPException(status_code=400, detail=detail, headers={REFUSAL_HEADER: INVALID_QUERY})


def _reject_disallowed_table_function(table: exp.Table, backend: OmopBackend) -> None:
    """Reject a function-shaped ``exp.Table`` whose function is not on the backend's allowlist.

    Takes the name from the rendered call rather than the node: sqlglot models some functions as
    typed nodes whose ``.name`` is empty and whose ``sql_name()`` is an internal label
    (``generate_series`` renders from ExplodingGenerateSeries), while unrecognised ones are
    exp.Anonymous. Rendering gives the real authored name for both — rendered in the SOURCE
    dialect, because the allowlist judges what the author wrote, not what will be emitted.

    Args:
        table (exp.Table): A FROM-clause item with an empty ``.name`` — the shape sqlglot gives a
            table-valued function call, qualified or not.
        backend (OmopBackend): The configured OMOP backend, which owns the allowlist.

    Raises:
        HTTPException: 400 if the rendered function name is not allowlisted for this backend.
    """
    rendered = table.this.sql(dialect=SOURCE_DIALECT) if table.this else ""
    function_name = rendered.split("(", 1)[0].strip().lower()
    if function_name not in backend.allowed_table_functions:
        raise _invalid_query(
            f"'{function_name}' is not an allowed table-valued function. "
            f"Allowed: {', '.join(sorted(backend.allowed_table_functions)) or 'none'}."
        )


def validate_query(query: str) -> str:
    """
    Validates that an inbound SQL query is structurally safe to run against OMOP.

    Database-layer protections already in place
    -------------------------------------------
    The data-access-api connects as ``data_analyst_reader`` (see
    ``trust/omop-db/files/create_readonly_users.sql``), a Postgres role with no write
    privileges: ``INSERT`` / ``UPDATE`` / ``DELETE`` / ``TRUNCATE`` / ``CREATE`` are
    never granted, and are explicitly REVOKEd on top. Any DDL or DML is therefore
    rejected by Postgres itself, so this function does NOT keyword-filter for ``DROP``
    / ``INSERT`` / ``UPDATE`` / etc. Rules 3 and 4 below still reject writes
    *structurally*, from the parsed tree rather than from a keyword scan, so a write
    fails in-hand with a clear 400 instead of as an opaque permission error from the
    engine.

    **Read scope: the ``omop`` schema, on both deployment paths — but do not lean on it.**
    Compose and the Kubernetes chart provision the role from the same
    ``create_readonly_users.sql`` (the chart runs the image's copy from its omop-db
    ``postStart`` hook, since a restored PVC skips initdb — FLIP#904; before that the
    chart granted ``pg_read_all_data``, SELECT on every table in every schema). Rule 5
    below is still kept as a full barrier in its own right: the grant comes from the
    *image's* copy of that file, so an image tag built before FLIP#904 leaves a
    Kubernetes role exactly as wide as it was (the hook logs a warning naming it), and
    an unqualified ``pg_catalog`` name resolves regardless of any schema grant. Do not
    weaken it on the assumption the role is scoped.

    What this function enforces
    ---------------------------
    Since the read-only role can still issue arbitrary ``SELECT`` queries:

    1. The query is shorter than ``MAX_QUERY_LENGTH`` (DoS guard).
    2. The query parses as exactly one non-empty statement (defeats query stacking,
       stray semicolons that bypass the count check, and empty inputs).
    3. The top-level statement is SELECT-shaped (rejects ``COPY``, ``EXPLAIN``,
       and top-level DDL/DML — fail fast at the API rather than at the DB).
    4. No ``INSERT`` / ``UPDATE`` / ``DELETE`` / ``MERGE`` node appears *anywhere*
       in the tree. Rule 3 inspects only the top-level node, and Postgres allows a
       writable CTE — ``WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x``
       parses as a ``Select`` and would otherwise pass. The read-only role rejects
       the write regardless, so this is defence in depth, not the only barrier.
    5. Every table reference is pinned to the ``omop`` schema. A qualified
       reference to any other schema is rejected. A three-part
       ``db.schema.table`` reference is rejected on PostgreSQL (which has no
       cross-database references, so it can only be an attempt to confuse the
       check) and pinned to the trust's own OMOP database on Snowflake, where
       ``DB.SCHEMA.TABLE`` is the ordinary form; an *unqualified* reference is rewritten to
       ``omop.<table>`` in the AST before emission. Rewriting rather than
       trusting ``search_path`` is the load-bearing part: Postgres searches
       ``pg_catalog`` implicitly and first, whatever ``search_path`` says, so an
       unqualified ``pg_class`` would otherwise read the catalog, which no schema
       grant withholds (see above). Names bound
       by a ``WITH`` clause are exempt because they are not schema-qualified and
       never can be. The exemption is determined from each lexical SQL scope, so
       a CTE in a nested query cannot exempt a table reference in its parent, and
       from Postgres-folded identifiers rather than raw text, so a quoted CTE
       name cannot exempt a reference that would not bind to it, and a quoted
       ``"OMOP"`` — a schema Postgres holds distinct from ``omop`` — is not
       read as the allowed one.

       A set-returning function in the ``FROM`` clause is checked against an
       allowlist instead. It carries no name and no schema to pin, and it
       resolves in ``pg_catalog`` rather than ``omop``, so pinning cannot
       express anything about it. The same allowlist is applied to every
       *unrecognised* function wherever it appears — a ``LATERAL`` function
       item, the select list, a ``WHERE`` predicate — since those positions
       reach ``pg_catalog`` too and are not ``exp.Table`` nodes for the pin to
       act on. ``query_to_xml`` and friends are the reason: they execute an
       unparsed SQL string and so bypass every other rule here.
    6. Every ``LIMIT``, ``OFFSET`` and ``FETCH FIRST`` is a literal integer (defeats the blind
       data-extraction technique that abuses
       ``LIMIT CASE WHEN <predicate> THEN n ELSE m END`` to make the row count
       a function of a single character value, then reads it back via the
       cohort-size error message).
    7. Every type the query names (a ``CAST`` / ``::`` target, a typed literal, a column
       definition on a FROM-clause alias) is an ordinary scalar on ``_ALLOWED_DATA_TYPES``.
       Object-identifier types (``regclass``, ``oid`` ...) resolve the value as a catalog
       name on conversion, so they are refused, along with array, JSON, XML and
       user-defined types.
    8. Every node of the tree is one the validator names (``_ALLOWED_NODES``), functions
       included. sqlglot has typed nodes that print a string argument as a function name or
       a keyword, so "refuse what sqlglot does not recognise" is not enough; this also
       refuses escape, national, hex, bit and dollar-quoted strings, bind placeholders and
       locking clauses.
    9. Every table reference sits where the scope walk of rule 5 reached it. The sub-query
       in a set operation's ``FETCH FIRST`` / ``ORDER BY`` and the first relation of a
       parenthesised, aliased join belong to no scope, so a reference there is refused.
    10. A keyword argument printed as bare text (a date field, an interval unit, a sampling
        method) is one of a fixed set of words, an ``INTERVAL`` quantity is plain, a
        ``TABLESAMPLE`` takes literal numbers and a ``PIVOT`` lists literal values.

    The emitted text is then read back (``_check_emitted``): it must be exactly one
    statement that parses to the tree these rules were applied to, and on PostgreSQL
    PostgreSQL's own parser must agree that it is one ``SELECT`` over ``omop``.

    This function is the **authority** on cohort-query safety. The central hub
    runs its own pre-check before fanning a query out
    (``flip_api.cohort_services.submit_cohort_query.validate_query``), but that
    one exists purely for fast feedback and is deliberately weaker: the hub is a
    separate administrative domain, so nothing here may be relaxed on the
    assumption that the hub filtered first.

    Args:
        query: The SQL query string from the caller.

    Backends
    --------
    The rules and their guarantees are identical on every backend; the *implementation* is
    not, and must not be (FLIP#13). The query is always PARSED and identifier-folded as
    PostgreSQL — the dialect the hub authors in and every ``query.sql`` in this repo is
    written in — and EMITTED in the configured backend's dialect, so one string fanned out by
    the hub runs on a Postgres trust and a Snowflake trust alike. The dangerous-surface
    allowlist, the catalog rule and any backend-specific name shape come from
    ``db.backend.get_backend()``, because ``pg_catalog`` reachability and Snowflake's
    ``SYSTEM$…`` / ``RESULT_SCAN`` / stage surface are different problems with the same answer:
    reject what is not recognised. The backend also says how a schema or database name
    resolves (Snowflake folds unquoted names to upper case and keeps quoted ones exact) and
    which functions sqlglot types that it must still refuse (Snowflake's ``AI_*``). On every
    backend a table reference may carry only the clauses in ``_ALLOWED_TABLE_ARGS``, which
    leaves out Snowflake time travel (``AT`` / ``BEFORE``) and ``CHANGES``.

    Returns:
        The validated query re-emitted from its parsed AST, in the backend's dialect — pass
        *this* to the database, never the caller's original string.

    Raises:
        HTTPException(400): When any of the rules above is violated, or when the validation
            pass itself fails on an input shape it does not handle.
    """
    try:
        return _validate_query_ast(query)
    except HTTPException:
        raise
    except Exception as e:
        # This function feeds adversarial input through a third-party parser; a shape the pass
        # mishandles must fail closed as a clean 400, not escape as an unhandled 500. Escaping
        # would also skip the re-emit at the end of the pass, so nothing is lost by rejecting.
        logger.exception("Query validation crashed on an unexpected input shape")
        raise _invalid_query("Could not validate query.") from e


def _validate_query_ast(query: str) -> str:
    """Single parse-validate-emit pass behind :func:`validate_query`.

    Kept separate so the public wrapper can convert anything unexpected escaping this pass into
    a fail-closed 400; the rule set is documented on :func:`validate_query`.
    """
    backend = get_backend()

    if len(query) > MAX_QUERY_LENGTH:
        raise _invalid_query(f"Query exceeds maximum length of {MAX_QUERY_LENGTH} characters.")

    try:
        statements = sqlglot.parse(query, read=SOURCE_DIALECT)
    except SqlglotError as e:
        # SqlglotError is the parent of both ParseError (e.g. "SELECT FROM") and
        # TokenError (e.g. unterminated string literals); catch the parent so a
        # tokenizer failure can't bubble up as an unhandled 500.
        raise _invalid_query(f"Could not parse SQL query: {_TERMINAL_CODES.sub('', str(e))}") from e

    # sqlglot returns ``None`` for empty/whitespace input and for stray semicolons
    # (e.g. ``SELECT 1; ;`` parses to ``[Select, None]``). Reject if the result is
    # not exactly one non-empty statement — silently filtering ``None`` would let
    # callers smuggle an extra trailing semicolon past the single-statement check.
    if len(statements) != 1 or statements[0] is None:
        raise _invalid_query("Exactly one SQL statement is allowed per request.")

    stmt = statements[0]

    if not isinstance(stmt, _ALLOWED_QUERY_TYPES):
        raise _invalid_query("Only SELECT statements are allowed.")

    # The check above only inspects the top-level node, and Postgres lets a write
    # hide inside a CTE body while the outer statement still parses as a SELECT.
    # Walk the whole tree for data-modifying nodes.
    if any(stmt.find_all(*_DATA_MODIFYING_TYPES)):
        raise _invalid_query("Data-modifying statements are not allowed.")

    # Fold identifiers the way Postgres does — unquoted lowered, quoted left alone — before any
    # name comparison below. The CTE exemption matches ``scope.cte_sources`` keys against the
    # reference's literal text, and raw text is not what Postgres binds on, in both directions:
    #
    #   WITH "PG_CLASS" AS (...) SELECT relname FROM PG_CLASS
    #       raw text matches, so the reference was exempted -- but Postgres binds the CTE as
    #       PG_CLASS and folds the reference to pg_class, which it cannot bind, so the reference
    #       resolved through the implicit pg_catalog and skipped the pin entirely.
    #   WITH cohort AS (...) SELECT count(*) FROM COHORT
    #       raw text differs, so the reference was pinned to omop.COHORT -- but Postgres binds it
    #       to the CTE. omop.cohort is a real, empty OMOP CDM table, so this did not even fail
    #       loudly: the caller silently got a count of zero.
    #
    # Normalising first makes both sides agree with the engine. It is identity-preserving for
    # Postgres (an unquoted identifier is folded at parse time anyway), so the emitted SQL means
    # exactly what the caller wrote.
    stmt = normalize_identifiers(stmt, dialect=SOURCE_DIALECT)

    for table in stmt.find_all(exp.Table):
        for arg, value in table.args.items():
            if value and arg not in _ALLOWED_TABLE_ARGS:
                raise _invalid_query(
                    f"Table clause '{arg}' is not allowed. Time travel, change tracking and "
                    "file-format clauses cannot be used on a table reference."
                )

    # A CTE reference and an unqualified physical table have the same exp.Table shape. Walk each
    # lexical scope so only a CTE visible from that exact SELECT is exempted; a flat set of every
    # CTE name would let an inner CTE exempt a physical table in an enclosing query.
    checked_tables: set[int] = set()
    for scope in traverse_scope(stmt):
        for table in scope.tables:
            checked_tables.add(id(table))
            # A reference the backend refuses whatever it is qualified with — a Snowflake stage
            # (``FROM @stage``) reads staged FILES, not a table.
            refusal = backend.reject_table_reference(table)
            if refusal is not None:
                raise _invalid_query(refusal)

            # Validate the schema FIRST, before any name-based skip. A schema-qualified
            # table-valued function — ``FROM pg_catalog.pg_ls_dir('/')`` — parses as an exp.Table
            # with an empty ``.name`` but a populated ``.db``, so skipping empty names ahead of
            # this check would step straight over it and admit a qualified non-omop reference.
            schema_node = table.args.get("db")
            if schema_node is not None:
                # ``catalog`` holds the leading part of a three-part db.schema.table reference,
                # which the schema check below does not see — ``otherdb.omop.person`` has db=omop
                # and passes it. Checked first because ``otherdb..person`` parses with
                # catalog=otherdb and an *empty* ``db``, and this is the rejection that actually
                # describes that shape.
                #
                # Whether a catalog is admissible at all is the backend's to answer. Postgres has
                # no cross-database references, so there it can only be an attempt to confuse the
                # check and is rejected outright. On Snowflake ``DB.SCHEMA.TABLE`` is the ordinary
                # form, so the rule becomes "pin the catalog too" rather than "reject": the
                # reference is allowed only when it names this trust's own OMOP database, and any
                # other database is refused exactly as any other schema is.
                catalog_node = table.args.get("catalog")
                if catalog_node is not None:
                    if not isinstance(catalog_node, exp.Identifier) or not backend.allows_catalog(catalog_node):
                        raise _invalid_query("Cross-database table references are not allowed.")

                # ``db`` is usually an Identifier, but not always: sqlglot hands back a bare
                # ``str`` for degenerate shapes such as the empty schema slot above, so reading
                # ``.name`` unguarded would escape as an AttributeError. Reject anything that
                # is not a plain Identifier outright.
                if not isinstance(schema_node, exp.Identifier):
                    raise _invalid_query("Malformed table reference.")

                # Compare the way the engine resolves the name, which is the backend's to say, and
                # never by lowering it here: the identifier is emitted as written, so a comparison
                # looser than the engine's approves one schema while the engine reads another.
                # Postgres keeps a quoted ``"OMOP"`` distinct from ``omop``; Snowflake folds
                # unquoted names to upper case, so there ``"OMOP"`` is the schema and ``"omop"``
                # is a different one.
                if not backend.names_schema(schema_node, ALLOWED_SCHEMA):
                    schema_name = schema_node.sql(dialect=SOURCE_DIALECT)
                    raise _invalid_query(
                        f"Schema '{schema_name}' is not accessible. Only the '{ALLOWED_SCHEMA}' schema is allowed."
                    )

                # An empty name here is an *omop*-qualified table-valued function
                # (``FROM omop.pg_ls_dir('/')``): it passes the schema check by construction, and
                # the tree-wide exp.Anonymous walk below deliberately skips nodes an exp.Table
                # owns — so without this check it was the one spelling that reached the emit
                # without touching either allowlist.
                if not table.name:
                    _reject_disallowed_table_function(table, backend)

                # Qualified to omop: point it at the backend's schema.
                table.set("db", exp.to_identifier(backend.schema_name))
                continue

            table_name = table.name
            if not table_name:
                # An empty name with no schema is an unqualified table-valued function
                # (``FROM generate_series(1, 10)``), which sqlglot wraps in an exp.Table carrying
                # no name and no schema. There is nothing to pin — these resolve in pg_catalog,
                # not omop — so the allowlist is the only control available here. Skipping instead
                # would leave the FROM-clause function shape as a hole straight through every rule
                # above (FLIP#879).
                _reject_disallowed_table_function(table, backend)
                continue

            if table_name in scope.cte_sources:
                continue

            # Unqualified. Postgres always searches pg_catalog — implicitly ahead of the
            # search_path schemas unless search_path names it explicitly, in which case at that
            # position. Either way it is always on the effective path, so ``FROM pg_class`` reads
            # the catalog however the database is configured (FLIP#879). Pin the reference to omop
            # in the tree rather than trusting resolution order: the SQL that reaches the engine is
            # emitted from this same tree at the end of this function, so a pinned node is a pinned
            # query. ``omop.pg_class`` does not exist and fails as a clean undefined-table error.
            #
            # Pinning rather than rejecting is deliberate — unqualified references are ordinary in
            # the cohort queries researchers write, and rejecting them would break saved queries to
            # close a hole that pinning closes completely.
            table.set("db", exp.to_identifier(backend.schema_name))
            # On a backend with a catalog namespace (Snowflake), pin that too: a session's
            # current database is a connection property, and pinning it in the tree means the
            # emitted query names the trust's own OMOP database explicitly rather than relying
            # on whatever database the session happens to be in.
            pinned_catalog = backend.pinned_catalog()
            if pinned_catalog is not None:
                table.set("catalog", exp.to_identifier(pinned_catalog))

    # The scopes do not cover the whole tree: the sub-query in a set operation's ``FETCH FIRST``
    # or ``ORDER BY`` belongs to none, nor does the first relation of a parenthesised, aliased
    # join. A table reference the walk above never reached was neither pinned nor checked, so it
    # is refused rather than emitted as written.
    for table in stmt.find_all(exp.Table):
        if id(table) not in checked_tables:
            raise _invalid_query("A table reference appears in a position that cannot be checked.")

    # A column may be written with its schema, and its database, in front. Those parts are held
    # to the same pin as a table's: on Snowflake ``otherdb.sch.seq.nextval`` is a call on a
    # sequence in another database, written as a column.
    for column in stmt.find_all(exp.Column):
        catalog_node, schema_node = column.args.get("catalog"), column.args.get("db")
        if catalog_node is not None and not (
            isinstance(catalog_node, exp.Identifier) and backend.allows_catalog(catalog_node)
        ):
            raise _invalid_query("Cross-database column references are not allowed.")
        if schema_node is not None and not (
            isinstance(schema_node, exp.Identifier) and backend.names_schema(schema_node, ALLOWED_SCHEMA)
        ):
            raise _invalid_query(f"Only the '{ALLOWED_SCHEMA}' schema is allowed in a column reference.")
        if schema_node is not None:
            column.set("db", exp.to_identifier(backend.schema_name))

    # The scope walk above only reaches functions that sqlglot parsed into an exp.Table (a bare
    # ``FROM func(...)`` item). A dangerous function reached any other way — ``FROM LATERAL
    # func(...)`` parses as exp.Lateral, and select-list / WHERE / subquery calls parse as neither
    # — never touched a Table node, so it resolved through the implicit pg_catalog unchecked. Walk
    # every exp.Anonymous (sqlglot's node for an unrecognised function) tree-wide and allowlist it,
    # the ones an exp.Table owns included: a FROM-position function passed the table-function
    # list above, which this list contains.
    for function in stmt.find_all(exp.Anonymous):
        function_name = function.name.lower()
        if function_name not in backend.allowed_functions:
            raise _invalid_query(
                f"'{function_name}' is not an allowed function. "
                f"Allowed: {', '.join(sorted(backend.allowed_functions)) or 'none'}."
            )

    # sqlglot types some functions a backend must refuse (Snowflake's AI_AGG and friends), so
    # the walk above never sees them.
    if backend.refused_functions:
        for typed_function in stmt.find_all(*backend.refused_functions):
            raise _invalid_query(f"'{typed_function.sql_name().lower()}' is not an allowed function.")

    # Every type the query names must be an ordinary scalar. Walking exp.DataType rather than
    # exp.Cast alone covers a position that converts without a cast node: a column definition
    # on a FROM-clause alias (``unnest(...) AS u(a regclass)``).
    for cast in stmt.find_all(exp.Cast):
        if not isinstance(cast.to, exp.DataType):
            raise _invalid_query("Cast target is not an allowed type.")
    for data_type in stmt.find_all(exp.DataType):
        if data_type.this not in _ALLOWED_DATA_TYPES:
            raise _invalid_query(f"'{data_type.sql(dialect=SOURCE_DIALECT).lower()}' is not an allowed type.")

    # Nothing inside a row-limiting clause but literal integers, so it cannot hold a sub-query
    # or a function of the data. FETCH FIRST is the same clause as LIMIT under another spelling.
    for clause_type, label in ((exp.Limit, "LIMIT"), (exp.Offset, "OFFSET"), (exp.Fetch, "FETCH")):
        for clause in stmt.find_all(clause_type):
            count = clause.args.get("count" if clause_type is exp.Fetch else "expression")
            if not isinstance(count, exp.Literal) or not count.is_int:
                raise _invalid_query(f"{label} must be a literal integer.")
            for node in clause.walk():
                if node is not clause and not isinstance(node, (exp.Literal, exp.LimitOptions)):
                    raise _invalid_query(f"{label} must be a literal integer.")

    # A sampling clause takes its method (checked with the other keyword arguments below) and
    # literal numbers.
    for sample in stmt.find_all(exp.TableSample):
        for node in sample.walk():
            if node is not sample and not isinstance(node, (exp.Var, exp.Literal)):
                raise _invalid_query("TABLESAMPLE takes a method and literal numbers only.")

    # A PIVOT's IN list is a list of literal values. ``IN (ANY ...)`` and a sub-query name the
    # result's columns after whatever values the rows hold.
    for pivot in stmt.find_all(exp.Pivot):
        for field in pivot.args.get("fields") or []:
            if any(not isinstance(node, _ALLOWED_PIVOT_FIELD_NODES) for node in field.walk()):
                raise _invalid_query("PIVOT ... IN must be a list of literal values.")

    # sqlglot prints an INTERVAL's quantity between quotes without escaping it, so the quantity
    # is held to what an interval is written with: digits, unit words, signs and time separators.
    for interval in stmt.find_all(exp.Interval):
        quantity = interval.this
        if isinstance(quantity, exp.Literal) and not _PLAIN_INTERVAL.fullmatch(quantity.name):
            raise _invalid_query("INTERVAL takes a plain quantity such as '5 years'.")

    for keyword in stmt.find_all(exp.Var):
        if keyword.name.upper() not in _ALLOWED_KEYWORD_ARGUMENTS:
            raise _invalid_query(f"'{keyword.name}' is not an allowed keyword argument.")

    # Last of the tree rules, so the more specific refusals above keep their own wording: every
    # node is one the validator names. This is what refuses a function sqlglot types, an escape,
    # national, hex, bit or dollar-quoted string, a bind placeholder and a locking clause.
    for node in stmt.walk():
        if type(node).__name__ not in _ALLOWED_NODES:
            if isinstance(node, exp.Func):
                raise _invalid_query(f"'{node.sql_name().lower()}' is not an allowed function.")
            raise _invalid_query(f"{type(node).__name__} syntax is not allowed in a cohort query.")

    # Re-emit from the AST we just validated rather than handing the caller's
    # original string to the engine. The string that reaches the database is
    # therefore generated by sqlglot from a checked tree, which breaks the
    # injection taint chain and incidentally normalises trailing semicolons and
    # whitespace. Emitting here — instead of in a second helper that re-parses —
    # keeps one parse and one policy: there is no second copy of the
    # single-statement and SELECT-shape rules to drift out of step with these.
    #
    # Emitted in the BACKEND's dialect, which is the whole transpilation hook (FLIP#13): the
    # hub authors one Postgres string, every trust parses and checks it identically, and each
    # emits it for its own engine. Because the string that reaches the database was always
    # generated from the checked tree rather than forwarded, transpiling here adds no new
    # trust in the caller's text. Comments are not emitted: nothing downstream reads them.
    emitted = stmt.sql(dialect=backend.sqlglot_dialect, comments=False)
    _check_emitted(stmt, emitted, backend)
    return emitted


def _token_shape(sql: str, dialect: str) -> list[tuple[TokenType, str]]:
    """The tokens of ``sql``, with the content of strings and quoted identifiers left out."""
    quoted = (TokenType.STRING, TokenType.IDENTIFIER)
    return [(t.token_type, "" if t.token_type in quoted else t.text) for t in sqlglot.tokenize(sql, read=dialect)]


def _check_emitted(stmt: exp.Expression, emitted: str, backend: OmopBackend) -> None:
    """Refuse emitted text that does not read back as the statement that was validated.

    Every rule above judged a tree; the engine is sent text. The two agree only if the generator
    printed each node as what it is, so the text is parsed again and must be exactly one
    statement. Then:

    - where the emit dialect is the one the query was parsed in (PostgreSQL), its tree must
      equal the validated tree;
    - where the emit is a translation (Snowflake), the trees legitimately differ, so the check
      is on tokens instead: the text must have the same tokens as the same tree emitted with
      every string and quoted identifier replaced by a placeholder. A string whose content
      escaped its quotes would add tokens.

    The backend then gets the last word on the text, with whatever grammar of its own it has.

    Args:
        stmt (exp.Expression): The validated tree.
        emitted (str): The text generated from it, in the backend's dialect.
        backend (OmopBackend): The configured OMOP backend.

    Raises:
        HTTPException: 400 when the text does not read back as ``stmt``.
    """
    try:
        reparsed = sqlglot.parse(emitted, read=backend.sqlglot_dialect)
    except SqlglotError as e:
        raise _invalid_query("Could not validate query.") from e
    if len(reparsed) != 1 or reparsed[0] is None:
        raise _invalid_query("Could not validate query.")
    if backend.sqlglot_dialect == SOURCE_DIALECT:
        if reparsed[0] != stmt:
            raise _invalid_query("Could not validate query.")
    else:
        blank = stmt.copy()
        for literal in blank.find_all(exp.Literal):
            if literal.is_string:
                literal.set("this", "x")
        for identifier in blank.find_all(exp.Identifier):
            if identifier.quoted:
                identifier.set("this", "x")
        try:
            placeholder = blank.sql(dialect=backend.sqlglot_dialect, comments=False)
            same_shape = _token_shape(emitted, backend.sqlglot_dialect) == _token_shape(
                placeholder, backend.sqlglot_dialect
            )
        except SqlglotError as e:
            raise _invalid_query("Could not validate query.") from e
        if not same_shape:
            raise _invalid_query("Could not validate query.")
    refusal = backend.reject_statement(emitted)
    if refusal is not None:
        raise _invalid_query(refusal)


def _read_frame(query: str | TextClause, engine: Engine, params: Mapping[str, Any] | None = None) -> pd.DataFrame:
    """Run a query once and build its frame as ``pd.read_sql_query`` would, with integer person ids exact.

    pandas turns an integer column holding a NULL into float64, which rounds ids beyond 2**53. Such a
    ``person_id`` column keeps the driver's own values instead: Python ints, and None for the NULLs.
    Every other column has the dtype pandas gives it.
    """
    with engine.connect() as connection:
        result = connection.exec_driver_sql(query) if isinstance(query, str) else connection.execute(query, params)
        columns = list(result.keys())
        rows = [tuple(row) for row in result]
    df = pd.DataFrame.from_records(rows, columns=columns, coerce_float=True)
    for position, column in enumerate(columns):
        # Any case: Snowflake's names are still upper case here. By position: a name can repeat.
        if column.lower() == SUBJECT_ID_COLUMN and df.dtypes.iloc[position] == "float64":
            ids = [row[position] for row in rows]
            if all(value is None or isinstance(value, int) for value in ids):
                df.isetitem(position, pd.Series(ids, dtype=object))
    return df


def get_records(
    query: str | TextClause,
    params: Mapping[str, Any] | None = None,
    use_cache: bool = True,
) -> pd.DataFrame:
    """
    Executes a SQL query and returns results.

    Args:
        query (str | TextClause): The SQL query to execute. Pass a ``TextClause`` with bind
            parameters when the query is parameterized.
        params (Mapping[str, Any] | None): Optional mapping of bind parameter names to values
            for parameterized queries.
        use_cache (bool): Whether a cached result may be served. Snapshot creation and the two
            row-level routes pass False: results are cached for ``CACHE_TTL_DAYS``, so a cached
            read would freeze, or keep serving, a patient or study since removed from OMOP (an
            opt-out). A fresh read still updates the cache afterwards.

    Returns:
        pd.DataFrame: The results of the query as a DataFrame.

    Raises:
        HTTPException: If the query is invalid or if there is an error during execution.
    """
    logger.info("Executing SQL query")

    if use_cache:
        cached = get_cached_result(query, params)
        if cached is not None:
            return cached

    backend = get_backend()
    engine = get_engine()
    if isinstance(query, str):
        # A query string is cohort SQL, and what reaches the server must be what was validated:
        # one statement. psycopg2 sends the text with the simple protocol, in which the server
        # runs every statement the string holds, so nothing here relies on the driver. The
        # backend's own grammar is asked again, at the point of execution, whoever the caller.
        refusal = backend.reject_statement(query)
        if refusal is not None:
            raise _invalid_query(refusal)
        # Sent as it stands, with no parameter collection: given one, even an empty one, the
        # driver formats the text first, so a ``%`` in a literal is an error and ``%(x)s`` a
        # parameter. FLIP's own SQL is a TextClause with real bind parameters and is unaffected.
        engine = engine.execution_options(no_parameters=True)

    try:
        # TODO: Trace the query filtering to understand what the final user can see.
        # Executing the query with pandas allows the user to query anything in the database.
        # This is a security risk, but since the input is a query we need to run it.
        # Therefore, we need to validate the query is safe, e.g. only SELECT queries, and does not contain sensitive
        # data.
        # TODO check if we can check column types -- could be used to exclude primary keys, foreign keys, etc.
        df = _read_frame(query, engine, params=params)
        # Fold result column names to the canonical lower case BEFORE anything downstream sees
        # the frame, including the cache. Postgres lower-folds unquoted identifiers, Snowflake
        # upper-folds them, and every consumer indexes in lower case — ``routers/cohort.py``'s
        # ``df[ACCESSION_ID_COLUMN]``, ``flip.get_dataframe()`` callers, the tutorial transform
        # chains. On the Postgres backend this is the identity (nothing to fold), so the default
        # path is unchanged.
        df = backend.normalise_columns(df)
        set_cached_result(query, df, params)
        return df

    # Error responses are deliberately category-only (S-8): the trust forwards
    # this HTTPException detail to the central hub, which surfaces it through
    # the cohort UI to every project member. Raw driver / SQLAlchemy text can
    # leak row values, constraint names, and connection-pool internals — so
    # neither the response nor the log carries it: the log gets the error class
    # and SQLSTATE, the caller a category.
    # Missing-table / missing-column are an intentional exception: the name is
    # echoed back when it is one the query itself references (against the public
    # OMOP CDM schema), so it leaks no data while remaining a useful diagnostic.
    #
    # Recognising them is the BACKEND's job (``classify_error``), not an isinstance
    # against psycopg2's error classes: on a Snowflake trust there is no psycopg2 in the
    # call path, and binding the diagnostic to one driver is exactly what made these
    # degrade to an opaque 500 on any other (FLIP#13).
    #
    # Every raise below is ``from None``: the driver exception's text (message, statement and
    # bound parameters) must not travel with the HTTPException into a traceback a caller logs.
    except DBAPIError as e:
        raise _database_error(backend, e.orig, query) from None

    except SQLAlchemyError as e:
        logger.error(f"SQLAlchemy error ({_error_class(e)})")
        raise HTTPException(status_code=500, detail="internal_error") from None
    except Exception as e:
        logger.error(f"Unexpected error executing query ({_error_class(e)})")
        raise HTTPException(status_code=500, detail="internal_error") from None


def _error_class(error: BaseException | None) -> str:
    """Name an error for the log by class and SQLSTATE, never by its message.

    A driver message can quote row values (``invalid input syntax for type integer: "<value>"``),
    and the trust's logs are readable more widely than its database.

    Args:
        error (BaseException | None): The exception to describe.

    Returns:
        str: ``<class>`` or ``<class>, SQLSTATE <code>`` when the driver reported one.
    """
    sqlstate = getattr(error, "pgcode", None) or getattr(error, "sqlstate", None)
    name = type(error).__name__
    return f"{name}, SQLSTATE {sqlstate}" if isinstance(sqlstate, str) else name


def _query_references(kind: str, identifier: str, query: str | TextClause, backend: OmopBackend) -> bool:
    """Whether a name the driver reported as missing is one the query itself references.

    A missing table or column the submitter wrote fails when the statement is analysed, before
    any row is read, so echoing it says nothing about the data. A name that is NOT in the query
    was produced by the engine while executing it and may be a row value, so it is never echoed.
    Fails closed: FLIP's own statistics SQL (a ``TextClause``) and a query that does not parse
    reference nothing.

    Args:
        kind (str): ``"table"`` or ``"column"``.
        identifier (str): The name the driver reported, possibly dotted.
        query (str | TextClause): The statement that was executed.
        backend (OmopBackend): The configured backend, for the dialect the query was emitted in.

    Returns:
        bool: True when a table (or column) reference in the query ends with ``identifier``.
    """
    if not isinstance(query, str):
        return False
    try:
        statement = sqlglot.parse_one(query, read=backend.sqlglot_dialect)
    except SqlglotError:
        return False
    reported = [part.strip('"').lower() for part in identifier.split(".")]
    if kind == "table":
        references = ([table.catalog, table.db, table.name] for table in statement.find_all(exp.Table))
    else:
        references = ([column.db, column.table, column.name] for column in statement.find_all(exp.Column))
    return any([part.lower() for part in parts if part][-len(reported) :] == reported for parts in references)


def _database_error(backend: OmopBackend, orig: BaseException | None, query: str | TextClause) -> HTTPException:
    """Map one driver error onto the HTTPException the caller should see.

    Args:
        backend (OmopBackend): The configured backend, which recognises its own driver's
            missing-table / missing-column diagnostics.
        orig (BaseException | None): The DBAPI exception SQLAlchemy wrapped.
        query (str | TextClause): The statement that failed.

    Returns:
        HTTPException: A 400 for a missing table or column, naming it only when the query
        references that name, or a category-only 500.
    """
    logger.error(f"Database error ({_error_class(orig)})")
    classified = backend.classify_error(orig, str(orig).strip())
    if classified is None:
        return HTTPException(status_code=500, detail="query_failed")
    kind, identifier = classified
    if identifier and _query_references(kind, identifier, query, backend):
        return HTTPException(status_code=400, detail=f"The {kind} '{identifier}' does not exist.")
    return HTTPException(status_code=400, detail=f"The {kind} does not exist.")


def require_subject_column(query: str) -> None:
    """Refuse, as an invalid query, a query whose SELECT list provably has no ``person_id``.

    Every cohort returns ``person_id`` (FLIP#2582): it is what the threshold counts directly and what
    the age and sex charts are drawn from, and an imaging cohort returns ``accession_id`` beside it
    (the hub checks that one, as only it knows whether a project has imaging). A query that returns
    neither could never be counted, and one that returns only ``accession_id`` was counted through
    ``omop.image_occurrence`` and drew no age or sex chart. Saying so up front tells the researcher
    what to fix instead of reporting a privacy refusal (FLIP#1219). The decision reads the query
    text alone, before anything runs, so it cannot depend on the rows; that is what makes it safe to
    mark as the validator's refusal and relay.

    Only an outermost SELECT list made entirely of aliases and bare column references is judged (a
    set operation takes its names from its left-most SELECT). A star, or an item Postgres names
    itself (a cast, a function call, a scalar subquery), passes through, and the suppression in
    ``get_statistics`` stays the backstop. Names are compared as Postgres resolves them: unquoted
    identifiers fold to lower case, quoted ones are kept as written, as the result frame's columns are.

    Args:
        query (str): The cohort query, already accepted by ``validate_query``.

    Raises:
        HTTPException: 400 marked ``invalid_query`` when no output column can be ``person_id``.
    """
    node = sqlglot.parse_one(query, read=SOURCE_DIALECT).unnest()
    while isinstance(node, exp.SetOperation):
        node = node.this.unnest()
    if not isinstance(node, exp.Select):
        return
    for projection in node.expressions:
        if projection.find(exp.Star):
            return
        if isinstance(projection, exp.Alias):
            identifier = projection.args.get("alias")
        elif isinstance(projection, exp.Column):
            identifier = projection.this
        else:
            return
        if not isinstance(identifier, exp.Identifier):
            return
        name = identifier.name if identifier.quoted else identifier.name.lower()
        if name == SUBJECT_ID_COLUMN:
            return
    raise _invalid_query(UNCOUNTABLE_SUBJECTS_DETAIL)


def require_one_row_per_study(df: pd.DataFrame) -> None:
    """Refuse, as an invalid query, an imaging cohort with more than one row per study.

    An imaging cohort, the one that returns ``accession_id``, has one row per study (FLIP#2582), so
    the row count the trust reports is the study count the import will pull (imaging-api pulls
    distinct accessions); a cohort with one row per series was counted three times over for a
    three-series study. A cohort without ``accession_id`` is not judged: it may repeat a
    ``person_id`` for a patient's visits or measurements, and the patient count is reported beside
    the row count (``StatisticsResponse.subject_count``).

    Unlike :func:`require_subject_column` this reads the rows, because the text cannot show whether
    a join fans out. The caller must therefore call it only for a cohort that has already cleared
    the disclosure threshold: a refusal here then says only that a releasable cohort repeats a
    study, which nothing below the threshold can be made to reveal. Rows with no accession are not
    judged; a missing accession is not a repeated one.

    Args:
        df (pd.DataFrame): The cohort's rows, as the statistics route ran them.

    Raises:
        HTTPException: 400 marked ``invalid_query`` when an ``accession_id`` appears on more than
            one row.
    """
    if ACCESSION_ID_COLUMN not in df.columns:
        return
    if _first_column(df, ACCESSION_ID_COLUMN).dropna().duplicated().any():
        raise _invalid_query(DUPLICATE_ACCESSION_ROWS_DETAIL)


def count_distinct_subjects(df: pd.DataFrame, use_cache: bool = True) -> int | None:
    """Returns how many distinct people a cohort covers, or None when that cannot be established.

    ``COHORT_QUERY_THRESHOLD`` is a floor on *individuals*: the suppression it drives exists so a
    response cannot reveal that ">=1 patient matched" (membership disclosure, issue #519). Counting
    rows only matched that intent while every cohort was one row per person, which stopped being
    true once a cohort could be one row per imaging *study* (a patient with ten X-rays is ten rows)
    and once tabular, imaging-free projects arrived (FLIP#1071). The row count remains an upper
    bound on the result: on the ``person_id`` path distinct values cannot exceed rows, and on the
    ``accession_id`` path the bound is applied explicitly, because nothing in the OMOP schema makes
    ``image_occurrence.accession_id`` functional on ``person_id`` (``varchar NULL``, no unique
    constraint), so three accession numbers could resolve to twelve people. Gating on the bounded
    count therefore replaces the row check rather than weakening it.

    Two ways to establish the count, in order of directness:

    - ``person_id`` in the projection — counted directly, no database round trip.
    - ``accession_id`` in the projection — resolved through ``omop.image_occurrence``. Imaging
      projects must already project this column (the hub 400s without it), so an imaging cohort is
      covered without asking researchers to expose ``person_id`` to the training dataframe.

    A cohort that resolves to neither returns None and the caller must fail closed: an
    unestablished count is not a small one, but it is not a safe one either.

    A projection that carries the subject column twice (``SELECT *`` over a join that keeps both
    sides' ``person_id``) is counted from the first copy rather than raising: ``df[column]`` yields a
    DataFrame in that case, and a raise here would surface as an opaque 500 on the training path.

    Args:
        df (pd.DataFrame): The cohort DataFrame.
        use_cache (bool): Whether the ``accession_id`` lookup may be served from the query cache.

    Returns:
        int | None: Distinct subjects covered, or None when the cohort exposes no column this can
        be derived from.
    """
    if SUBJECT_ID_COLUMN in df.columns:
        subjects = int(_first_column(df, SUBJECT_ID_COLUMN).nunique(dropna=True))
    elif ACCESSION_ID_COLUMN in df.columns:
        subjects = _subjects_behind_accessions(_first_column(df, ACCESSION_ID_COLUMN), use_cache=use_cache)
    else:
        return None
    return min(len(df), subjects)


def keep_imaging_accessions(df: pd.DataFrame, use_cache: bool = True) -> pd.DataFrame:
    """Returns the rows of an accession-id cohort whose value is a real imaging accession.

    ``/cohort/accession-ids`` counts its subjects through ``omop.image_occurrence``, so a value
    that resolves to no imaging study contributes nothing to the floor. Releasing such values
    anyway let a cohort smuggle arbitrary columns out under the ``accession_id`` alias — real
    accessions clearing the floor, and aliased person data riding along with them — past a
    ``cohort.dataframe`` deny (FLIP#1259). Only the values the floor counted are released. What a
    real imaging cohort can lose is an accession the trust's PACS holds but its
    ``omop.image_occurrence`` does not; that value never counted towards the floor either, so the
    route stops releasing what it was not gating.

    Args:
        df (pd.DataFrame): A frame whose ``accession_id`` column holds the candidate values.
        use_cache (bool): Whether the lookup may be served from the query cache.

    Returns:
        pd.DataFrame: The rows whose ``accession_id`` is in ``omop.image_occurrence``, in cohort
        order, duplicates kept.
    """
    column = _first_column(df, ACCESSION_ID_COLUMN)
    ids = [str(value) for value in column.dropna().unique()]
    if not ids:
        return df.iloc[0:0]

    lookup = _omop_sql("""
    SELECT DISTINCT io.accession_id AS accession_id
    FROM omop.image_occurrence io
    WHERE io.accession_id IN :accession_ids
    """).bindparams(bindparam("accession_ids", expanding=True))
    result = get_records(query=lookup, params={"accession_ids": ids}, use_cache=use_cache)
    if ACCESSION_ID_COLUMN not in result.columns:
        # Cannot happen against a real database. Fails closed: nothing is known to be imaging.
        logger.error("Imaging accession lookup returned an unexpected shape; releasing no accession ids")
        return df.iloc[0:0]
    known = set(result[ACCESSION_ID_COLUMN].astype(str))
    return df[column.notna() & column.astype(str).isin(known)]


def _first_column(df: pd.DataFrame, column: str) -> pd.Series:
    """Returns ``df[column]`` as a Series even when the projection carries that column twice.

    Args:
        df (pd.DataFrame): The cohort DataFrame.
        column (str): The column name to select.

    Returns:
        pd.Series: The first column of that name.
    """
    selected = df[column]
    if isinstance(selected, pd.DataFrame):
        return selected.iloc[:, 0]
    return selected


def _subjects_behind_accessions(accession_ids: pd.Series, use_cache: bool = True) -> int:
    """Counts the distinct people the given accession numbers belong to.

    Accession ids are the pointer set into imaging, so ``omop.image_occurrence`` is authoritative
    for whose studies they are. An id that resolves to no row contributes no subject, which makes
    the count fail closed: a cohort whose accession numbers are not real imaging accessions (a
    tabular query aliasing some other column to that name, say) counts zero subjects and is refused
    rather than waved through on its row count.

    It is one aggregate over a list the caller already holds — a sequential scan today, since the
    OMOP DDL carries no index on ``image_occurrence.accession_id``.

    Args:
        accession_ids (pd.Series): The cohort's ``accession_id`` column.
        use_cache (bool): Whether the lookup may be served from the query cache.

    Returns:
        int: Distinct ``person_id`` values behind those accession numbers.
    """
    ids = [str(value) for value in accession_ids.dropna().unique()]
    if not ids:
        return 0

    subject_count_query = _omop_sql("""
    SELECT COUNT(DISTINCT io.person_id) AS subject_count
    FROM omop.image_occurrence io
    WHERE io.accession_id IN :accession_ids
    """).bindparams(bindparam("accession_ids", expanding=True))
    result = get_records(query=subject_count_query, params={"accession_ids": ids}, use_cache=use_cache)
    if result.empty or "subject_count" not in result.columns:
        # Cannot happen against a real database: the aggregate above always yields one labelled
        # row. Guarded anyway so an unexpected shape fails closed as "no subjects established"
        # rather than raising a KeyError the routes would surface as an opaque 500.
        logger.error("Subject-count query returned an unexpected shape; treating it as no subjects")
        return 0
    return int(result["subject_count"].iloc[0])


def get_sex_distribution(df: pd.DataFrame) -> dict:
    """
    Returns the distribution of sexes in the DataFrame.

    The person's standard Gender concept (8507 male, 8532 female), the CDM's required field, else its
    optional ``gender_source_value`` for a row whose concept is not one of those two.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include a ``person_id`` column; otherwise an
            empty result set is returned.

    Returns:
        dict: ``{"name": "Sex Distribution", "results": [{"value": <sex>, "count": <int>}, ...]}``.
    """
    if "person_id" not in df.columns:
        return {"name": "Sex Distribution", "results": []}

    person_ids = _cohort_person_ids(df)

    sex_counts_database_query = _omop_sql("""
    SELECT sex, COUNT(*) AS count
    FROM (
        SELECT COALESCE(
            CASE p.gender_concept_id WHEN 8507 THEN 'M' WHEN 8532 THEN 'F' END,
            NULLIF(p.gender_source_value, '')
        ) AS sex
        FROM omop.person p
        WHERE p.person_id IN :person_ids
    ) persons
    GROUP BY sex
    """).bindparams(bindparam("person_ids", expanding=True))
    sex_counts = get_records(
        query=sex_counts_database_query,
        params={"person_ids": person_ids},
    )
    return {
        "name": "Sex Distribution",
        "results": [{"value": row["sex"], "count": int(row["count"])} for _, row in sex_counts.iterrows()],
    }


def get_age_distribution(df: pd.DataFrame) -> dict:
    """
    Returns the distribution of ages in the DataFrame.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include a ``person_id`` column; otherwise an
            empty result set is returned.

    Returns:
        dict: ``{"name": "Age Distribution", "results": [{"value": "<decade>", "count": <int>},
        ...]}`` where each value is a ten-year age bucket, or ``Not recorded``.
    """
    if "person_id" not in df.columns:
        return {"name": "Age Distribution", "results": []}

    person_ids = _cohort_person_ids(df)

    # year_of_birth is the birth field the CDM requires; birth_datetime is optional, and a trust may
    # not have the column. The year alone reads one too high until the birthday, which a ten-year
    # band can carry. Spelled the same on PostgreSQL and Snowflake (this SQL is not transpiled).
    age_distribution_database_query = _omop_sql("""
    SELECT
    FLOOR((EXTRACT(YEAR FROM CURRENT_DATE) - p.year_of_birth) / 10) * 10 AS age_group,
    COUNT(*) AS count
    FROM omop.person p
    WHERE p.person_id IN :person_ids
    GROUP BY age_group
    ORDER BY age_group
    """).bindparams(bindparam("person_ids", expanding=True))
    age_distribution = get_records(
        query=age_distribution_database_query,
        params={"person_ids": person_ids},
    )
    return {
        "name": "Age Distribution",
        "results": [
            {
                "value": NOT_RECORDED_LABEL
                if pd.isna(row["age_group"])
                else f"{int(row['age_group'])}-{int(row['age_group']) + 9}",
                "count": int(row["count"]),
            }
            for _, row in age_distribution.iterrows()
        ],
    }


def get_modality_distribution(df: pd.DataFrame) -> dict:
    """Returns how the cohort's imaging studies break down by modality.

    Only meaningful when the cohort actually covers imaging, which trust-side is exactly the
    question "does it project ``accession_id``". The trust never sees the project's ``has_imaging``
    flag (that is hub state), and it does not need to: a cohort with no accession numbers has no
    studies to describe.

    Counted in **studies** (distinct accessions), not people and not series, because modality is a
    property of an imaging study rather than of a patient: one person contributing a CT and an MR is
    one row in the age and sex distributions and two here. That is a different unit from its sibling
    charts on purpose. A three-series MR study is one MR, not three (FLIP#2582); a study whose series
    have different modalities (a PET/CT) counts once under each.

    The concept join is a LEFT JOIN falling back to the raw ``modality_concept_id``, because a
    trust can be missing its OMOP vocabulary entirely (FLIP#967) and a readable label is worth
    less than an answer.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include an ``accession_id`` column;
            otherwise an empty result set is returned.

    Returns:
        dict: ``{"name": "Modality Distribution", "results": [{"value": <modality>,
        "count": <int>}, ...]}``, ordered by descending count.
    """
    if ACCESSION_ID_COLUMN not in df.columns:
        return {"name": "Modality Distribution", "results": []}

    accession_ids = [str(value) for value in df[ACCESSION_ID_COLUMN].dropna().unique()]
    if not accession_ids:
        return {"name": "Modality Distribution", "results": []}

    modality_database_query = _omop_sql("""
    SELECT
    COALESCE(c.concept_name, CAST(io.modality_concept_id AS VARCHAR)) AS modality,
    COUNT(DISTINCT io.accession_id) AS count
    FROM omop.image_occurrence io
    LEFT JOIN omop.concept c ON c.concept_id = io.modality_concept_id
    WHERE io.accession_id IN :accession_ids
    GROUP BY modality
    ORDER BY count DESC
    """).bindparams(bindparam("accession_ids", expanding=True))
    modalities = get_records(
        query=modality_database_query,
        params={"accession_ids": accession_ids},
    )
    if modalities.empty or not {"modality", "count"} <= set(modalities.columns):
        # Cannot happen against a real database (the GROUP BY always yields labelled rows, or none
        # only when no accession resolved). Logged so an operator has a trail when it does.
        logger.error("Modality query returned an unexpected shape; reporting no modalities")
        return {"name": "Modality Distribution", "results": []}

    return {
        "name": "Modality Distribution",
        "results": [{"value": row["modality"], "count": int(row["count"])} for _, row in modalities.iterrows()],
    }


# The named series ``get_statistics`` emits beyond age, sex and modality. Every name here must also
# be in the hub's ``COHORT_SERIES_NAMES`` (flip-api ``domain/schemas/private.py``), which drops any
# series it does not list.
BODY_SITE_SERIES = "Body Site Distribution"
STUDY_YEAR_SERIES = "Study Year Distribution"
STUDIES_PER_PATIENT_SERIES = "Studies Per Patient Distribution"
ETHNICITY_SERIES = "Ethnicity Distribution"
CONDITION_SERIES = "Condition Distribution"

# The labels this service makes up, as opposed to a concept's name. Each is worded so no standard
# concept shares it: OMOP has race and site concepts named plain "Other" and "Unknown", and a
# synthetic bucket with the same label would be summed with the real one downstream, mixing two
# meanings in one bar. "Not recorded" means the same as a concept of that name would, so a match
# there is harmless.
OTHER_LABEL = "Other (grouped)"
NOT_RECORDED_LABEL = "Not recorded"

# The SNOMED CT grouper the condition chart rolls conditions up to: the direct children of
# "Disorder of body system" are the body-system disorders (cardiovascular, respiratory, nervous,
# ...). Named by its SNOMED code rather than its OMOP concept_id so it resolves against whichever
# vocabulary release a trust loaded.
CONDITION_CATEGORY_ROOT_SNOMED_CODE = "362965005"

# How many condition categories the chart shows at most, largest first.
TOP_CONDITION_CATEGORIES = 10


def _distribution(name: str, query: TextClause, params: Mapping[str, Any], value_column: str) -> dict:
    """Runs one of this service's fixed distribution queries and shapes it as a named series.

    The query must yield ``value_column`` and ``count``. A result without them is reported as no
    results, with a log line, rather than raising over a chart the response can do without.

    Args:
        name (str): The series name.
        query (TextClause): FLIP's own SQL, with bind parameters.
        params (Mapping[str, Any]): The bind parameters.
        value_column (str): The column holding each bucket's label.

    Returns:
        dict: ``{"name": name, "results": [{"value": <str>, "count": <int>}, ...]}``, in the
        query's order.
    """
    rows = get_records(query=query, params=params)
    if rows.empty:
        return {"name": name, "results": []}
    if not {value_column, "count"} <= set(rows.columns):
        logger.error(f"{name} query returned an unexpected shape; reporting no results")
        return {"name": name, "results": []}
    return {
        "name": name,
        "results": [{"value": str(row[value_column]), "count": int(row["count"])} for _, row in rows.iterrows()],
    }


def _cohort_accession_ids(df: pd.DataFrame) -> list[str]:
    """The cohort's distinct, non-null accession numbers, or none when it does not project them."""
    if ACCESSION_ID_COLUMN not in df.columns:
        return []
    return [str(value) for value in df[ACCESSION_ID_COLUMN].dropna().unique()]


def _cohort_person_ids(df: pd.DataFrame) -> list[int]:
    """The cohort's distinct, non-null person ids, or none when it does not project them."""
    if SUBJECT_ID_COLUMN not in df.columns:
        return []
    return [int(pid) for pid in df[SUBJECT_ID_COLUMN].dropna().unique()]


def get_body_site_distribution(df: pd.DataFrame) -> dict:
    """Returns how the cohort's imaging studies break down by anatomic site.

    The imaging counterpart to the modality chart, counted the same way: distinct accessions, not
    series (FLIP#2582), so a study whose series cover two sites counts once under each. Labelled from
    the standard ``anatomic_site_concept_id`` only, never a source value. A study with no site
    recorded (NULL or concept 0) is ``Not recorded``; a site whose concept is missing from the trust's
    vocabulary falls back to the raw id, as modality does (FLIP#967).

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include an ``accession_id`` column;
            otherwise an empty result set is returned.

    Returns:
        dict: ``{"name": "Body Site Distribution", "results": [{"value": <site>, "count": <int>},
        ...]}``, ordered by descending count.
    """
    accession_ids = _cohort_accession_ids(df)
    if not accession_ids:
        return {"name": BODY_SITE_SERIES, "results": []}

    body_site_query = _omop_sql("""
    SELECT body_site, COUNT(DISTINCT accession_id) AS count
    FROM (
        SELECT
        CASE
            WHEN COALESCE(io.anatomic_site_concept_id, 0) = 0 THEN :not_recorded
            ELSE COALESCE(c.concept_name, CAST(io.anatomic_site_concept_id AS VARCHAR))
        END AS body_site,
        io.accession_id
        FROM omop.image_occurrence io
        LEFT JOIN omop.concept c ON c.concept_id = io.anatomic_site_concept_id
        WHERE io.accession_id IN :accession_ids
    ) studies
    GROUP BY body_site
    ORDER BY count DESC
    """).bindparams(bindparam("accession_ids", expanding=True))
    return _distribution(
        BODY_SITE_SERIES,
        body_site_query,
        {"accession_ids": accession_ids, "not_recorded": NOT_RECORDED_LABEL},
        "body_site",
    )


def get_study_year_distribution(df: pd.DataFrame) -> dict:
    """Returns how the cohort's imaging studies spread across calendar years.

    Counted in distinct studies (accessions, not series). The year only: a month or a day would make
    the buckets small enough to line a study up against a known visit. A study with no date is
    ``Not recorded``: the year is made text in the SQL, so a NULL never reaches pandas, which would
    turn the whole column to floats and label every year ``2024.0``.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include an ``accession_id`` column;
            otherwise an empty result set is returned.

    Returns:
        dict: ``{"name": "Study Year Distribution", "results": [{"value": "<year>", "count": <int>},
        ...]}``, in year order.
    """
    accession_ids = _cohort_accession_ids(df)
    if not accession_ids:
        return {"name": STUDY_YEAR_SERIES, "results": []}

    # EXTRACT(YEAR FROM ...) and the casts are spelled the same on PostgreSQL and Snowflake, so this
    # needs no backend hook (this SQL is not transpiled). Four-digit years sort as text, and the
    # letters of "Not recorded" after them.
    study_year_query = _omop_sql("""
    SELECT study_year, COUNT(DISTINCT accession_id) AS count
    FROM (
        SELECT
        CASE
            WHEN io.image_occurrence_date IS NULL THEN :not_recorded
            ELSE CAST(CAST(EXTRACT(YEAR FROM io.image_occurrence_date) AS INTEGER) AS VARCHAR)
        END AS study_year,
        io.accession_id
        FROM omop.image_occurrence io
        WHERE io.accession_id IN :accession_ids
    ) studies
    GROUP BY study_year
    ORDER BY study_year
    """).bindparams(bindparam("accession_ids", expanding=True))
    return _distribution(
        STUDY_YEAR_SERIES,
        study_year_query,
        {"accession_ids": accession_ids, "not_recorded": NOT_RECORDED_LABEL},
        "study_year",
    )


def get_studies_per_patient_distribution(df: pd.DataFrame) -> dict:
    """Returns how many of the cohort's imaging studies each of its patients has, in bands.

    Counted in **subjects**: each patient falls in exactly one band (``1``, ``2-4``, ``5-9``,
    ``10+``) by the number of the cohort's studies that are theirs. It says whether a cohort is one
    scan per patient or longitudinal follow-up, and the bands are wide so a patient with an unusual
    number of studies is not singled out.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include an ``accession_id`` column;
            otherwise an empty result set is returned.

    Returns:
        dict: ``{"name": "Studies Per Patient Distribution", "results": [{"value": <band>,
        "count": <int>}, ...]}``.
    """
    accession_ids = _cohort_accession_ids(df)
    if not accession_ids:
        return {"name": STUDIES_PER_PATIENT_SERIES, "results": []}

    studies_per_patient_query = _omop_sql("""
    SELECT
    CASE
        WHEN studies = 1 THEN '1'
        WHEN studies <= 4 THEN '2-4'
        WHEN studies <= 9 THEN '5-9'
        ELSE '10+'
    END AS studies_band,
    COUNT(*) AS count
    FROM (
        SELECT io.person_id, COUNT(DISTINCT io.accession_id) AS studies
        FROM omop.image_occurrence io
        WHERE io.accession_id IN :accession_ids
        GROUP BY io.person_id
    ) per_person
    GROUP BY studies_band
    """).bindparams(bindparam("accession_ids", expanding=True))
    return _distribution(
        STUDIES_PER_PATIENT_SERIES, studies_per_patient_query, {"accession_ids": accession_ids}, "studies_band"
    )


def get_ethnicity_distribution(df: pd.DataFrame) -> dict:
    """Returns the distribution of the cohort's ethnic groups.

    Read from ``person.race_concept_id``, the CDM field UK conversions map ethnic group to
    (``ethnicity_concept_id`` holds only the US Hispanic / not Hispanic flag). The label is the
    standard concept's name, never ``race_source_value``: a source value is free text. A person
    with no ethnic group recorded (NULL or concept 0) is ``Not recorded``; a concept missing from the
    trust's vocabulary falls back to its raw id.

    Ethnicity is special category data, so this chart passes through ``make_other_category``
    like the others and no group below the trust's threshold is published.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include a ``person_id`` column; otherwise an
            empty result set is returned.

    Returns:
        dict: ``{"name": "Ethnicity Distribution", "results": [{"value": <group>, "count": <int>},
        ...]}``, ordered by descending count.
    """
    person_ids = _cohort_person_ids(df)
    if not person_ids:
        return {"name": ETHNICITY_SERIES, "results": []}

    ethnicity_query = _omop_sql("""
    SELECT ethnicity, COUNT(*) AS count
    FROM (
        SELECT
        CASE
            WHEN COALESCE(p.race_concept_id, 0) = 0 THEN :not_recorded
            ELSE COALESCE(c.concept_name, CAST(p.race_concept_id AS VARCHAR))
        END AS ethnicity
        FROM omop.person p
        LEFT JOIN omop.concept c ON c.concept_id = p.race_concept_id
        WHERE p.person_id IN :person_ids
    ) persons
    GROUP BY ethnicity
    ORDER BY count DESC
    """).bindparams(bindparam("person_ids", expanding=True))
    return _distribution(
        ETHNICITY_SERIES, ethnicity_query, {"person_ids": person_ids, "not_recorded": NOT_RECORDED_LABEL}, "ethnicity"
    )


def get_condition_distribution(df: pd.DataFrame) -> dict:
    """Returns how many of the cohort's patients have a condition in each body-system category.

    Each standard ``condition_concept_id`` is rolled up through ``omop.concept_ancestor`` to the
    SNOMED CT body-system disorders (the direct children of "Disorder of body system"), and each
    category counts the distinct patients with at least one condition under it. Rolling up is the
    point: an individual diagnosis can be rare enough to identify someone alongside age and sex, a
    body system cannot.

    The categories overlap (a patient with asthma and hypertension counts in two), so they are not a
    partition of the cohort and are never summed into "Other (grouped)"; ``get_statistics`` drops
    the ones below the threshold instead. A condition coded only to concept 0, or one the trust's
    vocabulary cannot place under a body system, counts nowhere, and a trust without the vocabulary
    loaded (FLIP#967) returns no categories.

    Args:
        df (pd.DataFrame): The cohort DataFrame. Must include a ``person_id`` column; otherwise an
            empty result set is returned.

    Returns:
        dict: ``{"name": "Condition Distribution", "results": [{"value": <category>,
        "count": <int>}, ...]}``, ordered by descending count.
    """
    person_ids = _cohort_person_ids(df)
    if not person_ids:
        return {"name": CONDITION_SERIES, "results": []}

    # concept_ancestor carries each concept as its own ancestor (level 0), so a condition coded to a
    # category concept itself counts in it.
    condition_query = _omop_sql("""
    WITH condition_category AS (
        SELECT ca.descendant_concept_id AS category_concept_id
        FROM omop.concept_ancestor ca
        JOIN omop.concept root ON root.concept_id = ca.ancestor_concept_id
        WHERE root.vocabulary_id = 'SNOMED'
        AND root.concept_code = :root_code
        AND ca.min_levels_of_separation = 1
    )
    SELECT c.concept_name AS condition_category, COUNT(DISTINCT co.person_id) AS count
    FROM omop.condition_occurrence co
    JOIN omop.concept_ancestor ca ON ca.descendant_concept_id = co.condition_concept_id
    JOIN condition_category cc ON cc.category_concept_id = ca.ancestor_concept_id
    JOIN omop.concept c ON c.concept_id = cc.category_concept_id
    WHERE co.person_id IN :person_ids
    GROUP BY c.concept_name
    ORDER BY count DESC
    """).bindparams(bindparam("person_ids", expanding=True))
    return _distribution(
        CONDITION_SERIES,
        condition_query,
        {"person_ids": person_ids, "root_code": CONDITION_CATEGORY_ROOT_SNOMED_CODE},
        "condition_category",
    )


def make_other_category(results: list[dict], min_count: int | None = None) -> list[dict]:
    """Folds the buckets of a partition below ``min_count`` into one "Other (grouped)" bucket.

    For a distribution whose buckets partition a population, each patient or study in exactly one:
    every chart but the overlapping condition categories.

    "Other (grouped)" is itself held to the threshold. A single sub-threshold bucket folded alone
    would publish that bucket's exact count under a different label (``[CT: 300, Other: 4]`` says
    four studies carry the one other modality), and two small buckets summing below the floor are a
    sub-threshold count all the same.

    Dropping that sub-threshold remainder is not enough on its own, because each chart's total is
    published elsewhere: every patient chart sums to the cohort's patients (the sex chart is a
    complete count of them), and the imaging charts to its studies. Taking the shown buckets from the
    total gives back the dropped count (``Sex: 20 patients``, ``Ethnicity: White 12`` says 8 have
    another ethnic group). So when the small buckets come to less than ``min_count``, the smallest
    shown bucket is folded in with them as well (secondary suppression). Every shown bucket reaches
    the floor, so one is always enough, and what a chart leaves out is either nothing or a single
    bucket of at least ``min_count``: no count below the floor can be read off it, directly or by
    subtraction. Only when nothing reaches the floor is everything dropped, which can only happen to
    a chart whose whole total is below it.

    Args:
        results (list[dict]): List of dictionaries with 'value' and 'count' keys.
        min_count (int | None): The smallest count a bucket is shown with. Defaults to
            ``COHORT_QUERY_THRESHOLD``, resolved at call time — a default argument would bind
            the setting at import and ignore a per-trust override.

    Returns:
        list[dict]: The buckets that reach ``min_count``, in their order, then "Other (grouped)"
        when anything was folded; empty when even the whole total is below ``min_count``.
    """
    if min_count is None:
        min_count = get_settings().COHORT_QUERY_THRESHOLD

    shown = [item for item in results if item["count"] >= min_count]
    other_count = sum(item["count"] for item in results if item["count"] < min_count)

    if 0 < other_count < min_count and shown:
        # The last of the smallest, so a tie gives up the bucket listed later.
        smallest = min(reversed(range(len(shown))), key=lambda index: shown[index]["count"])
        other_count += shown.pop(smallest)["count"]

    if other_count >= min_count:
        shown.append({"value": OTHER_LABEL, "count": other_count})

    return shown


def drop_small_buckets(results: list[dict], min_count: int, limit: int | None = None) -> list[dict]:
    """Keeps the buckets of an overlapping distribution that reach ``min_count``, largest first.

    For a distribution whose buckets are not a partition of the cohort (one patient can count in
    several condition categories), summing the small ones into "Other (grouped)" would publish a
    number that counts nobody in particular, so they are dropped instead. No count below the floor
    leaves.

    Args:
        results (list[dict]): List of dictionaries with 'value' and 'count' keys.
        min_count (int): The smallest count kept.
        limit (int | None): The most buckets kept, or every one that reaches ``min_count``.

    Returns:
        list[dict]: The buckets at or above ``min_count``, by descending count, at most ``limit``.
    """
    kept = sorted((item for item in results if item["count"] >= min_count), key=lambda item: -item["count"])
    return kept[:limit] if limit is not None else kept


def _guarded_series(name: str, compute: Callable[[pd.DataFrame], dict], df: pd.DataFrame) -> dict:
    """Computes one chart, reporting it empty instead of failing the response when its lookup fails.

    The chart is descriptive, the response is not: a failed lookup must not turn a cohort the
    route has already agreed to answer into a 500. Only the exception class is logged, since one
    raised over the cohort frame can quote its values.
    """
    try:
        return compute(df)
    except Exception as e:
        logger.error(f"{name} lookup failed ({type(e).__name__}); reporting no results")
        return {"name": name, "results": []}


def get_statistics(df: pd.DataFrame, query_input: CohortQueryInput, threshold: int) -> StatisticsResponse:
    """Returns aggregated statistics from the query results.

    - Counts the number of records.
    - Adds the age, sex, ethnicity and condition-category distributions when the cohort projects
      ``person_id``, and the modality, body-site, study-year and studies-per-patient distributions
      when it projects ``accession_id``. Each chart is a named series. A trust that omits a chart
      is simply skipped for it, which is what lets one roster mix imaging and tabular trusts.

    Those distributions are the only series, and each is computed by this service's own fixed
    SQL over ``omop.person`` / ``omop.image_occurrence`` / ``omop.condition_occurrence`` and the
    vocabulary, labelled from standard concepts (sex alone falls back to ``gender_source_value``). Nothing in
    the response is named after, or counted per, a column of the query's result: a result column
    can be any expression under any alias, so a per-column figure describes whatever the query
    chose to compute.

    Below-threshold counts are privacy-suppressed by returning a ``StatisticsResponse``
    with ``record_count=0``, empty ``data`` and ``suppressed=True`` — the count itself is
    suppressed, not just the per-field breakdown. A genuine zero is suppressed identically
    to a small (1..threshold-1) count, so the two are indistinguishable on the wire and the
    response cannot be used to infer that >=1 patient matched (membership disclosure — issue
    #519, security review). The ``suppressed`` flag only tells the hub/UI to render a
    "below-threshold" chip instead of a bare 0; it does not reveal which 0s were genuine.
    Suppression is intentional rather than an HTTPException: the response shape stays uniform
    whatever the reason a count fell short, so the reason cannot be read off it. A cohort whose
    subjects cannot be established is suppressed the same way. The route refuses beforehand, from
    the text alone, a query whose SELECT list provably has no ``person_id``
    (``require_subject_column``, FLIP#1219, FLIP#2582), so what reaches this backstop is a
    projection the text could not judge (a star, a cast, a function) or a count that failed.

    Args:
        df (pd.DataFrame): Query results dataframe.
        query_input (data_access_api.routers.schema.CohortQueryInput): Input object containing the query and metadata.
        threshold (int): Minimum number of records the caller requires. ``COHORT_QUERY_THRESHOLD``
            is applied as a floor underneath it, so a caller can raise the bar but never
            lower it below the trust's configured disclosure threshold.

    Returns:
        StatisticsResponse: Contains the aggregated statistics, or a 0-count empty response
        when below the effective threshold.
    """
    record_count = len(df)
    # The configured threshold is a floor, not a default: a caller passing a smaller value
    # must not be able to weaken suppression. Read live rather than at import so a per-trust
    # override actually applies.
    threshold = max(threshold, get_settings().COHORT_QUERY_THRESHOLD)

    # The floor is on people, not rows (see count_distinct_subjects). A cohort whose subjects
    # cannot be established is suppressed rather than rejected: an unestablished count is no safer
    # than a small one, and this frame is the query's result, so a refusal decided here would vary
    # with the data. (Which columns survive the route's all-null drop depends on the rows.) The
    # shape-only refusal is require_subject_column, before the query runs. The same applies when
    # the count cannot be taken at all — a failed lookup is suppressed, never a 500, on a route
    # that undertakes to answer.
    try:
        subject_count = count_distinct_subjects(df)
    except Exception as e:
        # Class only, here and below: an exception raised over the cohort frame can quote its values.
        logger.error(f"Subject count unavailable ({type(e).__name__}); suppressing the statistics response")
        subject_count = None
    if subject_count is None:
        logger.warning(
            "Cohort exposes neither person_id nor accession_id, or its subject count could not be "
            "taken; suppressing the statistics response"
        )

    if subject_count is None or subject_count < threshold:
        # Privacy-suppress every below-threshold count, INCLUDING a genuine zero: a true
        # zero and a small (1..threshold-1) count return identically (record_count=0,
        # suppressed=True) so the response can't reveal that >=1 patient matched.
        # Distinguishing them would leak membership/existence (issue #519, security review).
        if record_count:
            logger.info(
                f"Query returned {record_count} records covering {subject_count} subject(s) "
                f"(< {threshold}); returning privacy-suppressed 0-count response"
            )
        else:
            logger.info("Query returned no records; returning the 0-count response")
            # Trust-side only, and deliberately AFTER the response has been decided — this
            # cannot and must not change what goes on the wire (see above). It exists because
            # the honest refusal is, by design, indistinguishable and therefore undiagnosable:
            # a vocabulary-less trust answers every cohort query with 0 rows, and the operator
            # sees only "no cohort records" from the hub. See FLIP#967.
            _warn_if_vocabulary_missing()
        return StatisticsResponse(
            query_id=query_input.query_id,
            trust_id=query_input.trust_id,
            record_count=0,
            created=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
            data=[],
            suppressed=True,
        )

    stats = StatisticsResponse(
        query_id=query_input.query_id,
        trust_id=query_input.trust_id,
        record_count=record_count,
        subject_count=subject_count,
        created=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        data=[],
        suppressed=False,
    )

    if "person_id" in df.columns:
        logger.info("person_id column found in the query results; including age and sex distribution calculations.")
        # Outside the guards below: a person_id that is not a number is some other column under that
        # name, and its count must not be answered as a count of people.
        _cohort_person_ids(df)

        age = _guarded_series("Age Distribution", get_age_distribution, df)
        age["results"] = make_other_category(age["results"], min_count=threshold)

        sex = _guarded_series("Sex Distribution", get_sex_distribution, df)
        sex["results"] = make_other_category(sex["results"], min_count=threshold)

        ethnicity = _guarded_series(ETHNICITY_SERIES, get_ethnicity_distribution, df)
        ethnicity["results"] = make_other_category(ethnicity["results"], min_count=threshold)

        # Overlapping categories: dropped below the floor, never folded into "Other (grouped)".
        conditions = _guarded_series(CONDITION_SERIES, get_condition_distribution, df)
        conditions["results"] = drop_small_buckets(
            conditions["results"], min_count=threshold, limit=TOP_CONDITION_CATEGORIES
        )

        stats.data += [age, sex, ethnicity, conditions]

    if ACCESSION_ID_COLUMN in df.columns:
        logger.info("accession_id column found in the query results; including modality distribution.")
        try:
            modality = get_modality_distribution(df)
        except Exception as e:
            # The chart is descriptive, the response is not: a failed lookup reports no modalities
            # rather than turning a cohort this route has already agreed to answer into a 500.
            logger.error(f"Modality lookup failed ({type(e).__name__}); reporting no modalities")
            modality = {"name": "Modality Distribution", "results": []}
        # Small buckets fold into "Other (grouped)" like every other distribution: a modality carried
        # by one study is as identifying as an age bracket carried by one patient.
        modality["results"] = make_other_category(modality["results"], min_count=threshold)

        # Each partitions the cohort's studies (body site, year) or its imaged patients (studies per
        # patient), so small buckets fold into "Other (grouped)" like modality.
        imaging = [
            _guarded_series(name, compute, df)
            for name, compute in (
                (BODY_SITE_SERIES, get_body_site_distribution),
                (STUDY_YEAR_SERIES, get_study_year_distribution),
                (STUDIES_PER_PATIENT_SERIES, get_studies_per_patient_distribution),
            )
        ]
        for series in imaging:
            series["results"] = make_other_category(series["results"], min_count=threshold)

        stats.data += [modality, *imaging]
    return stats
