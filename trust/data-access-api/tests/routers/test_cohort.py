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

from unittest.mock import patch

import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg2 import errors as pg_errors
from sqlalchemy.exc import DBAPIError

from data_access_api.main import app
from data_access_api.routers.cohort import _NO_SNAPSHOT_DETAIL
from data_access_api.routers.schema import StatisticsResponse
from data_access_api.services.cohort import (
    DUPLICATE_ACCESSION_ROWS_DETAIL,
    INVALID_QUERY,
    REFUSAL_HEADER,
    UNCOUNTABLE_SUBJECTS_DETAIL,
)
from tests.conftest import AUTH_HEADERS, FL_CLIENT_HEADERS, auth_headers_for

client = TestClient(app)


@pytest.fixture(autouse=True)
def one_subject_per_accession():
    """Resolve every accession number to a subject of its own, unless a test says otherwise.

    That is the one-study-per-patient world ``COHORT_QUERY_THRESHOLD`` was written for, so the
    gate tests below keep testing exactly what they always tested. The subject lookup lives in the
    service module, so patching the router's ``get_records`` does not reach it. Tests that
    exercise the per-subject rule itself patch this with their own count.
    """

    def resolve(query=None, params=None, **kwargs):
        accession_ids = (params or {}).get("accession_ids", [])
        if "COUNT(DISTINCT" in str(query):
            return pd.DataFrame({"subject_count": [len(set(accession_ids))]})
        # The imaging lookup /cohort/accession-ids filters its answer through: every value is a
        # real accession here, unless a test says otherwise.
        return pd.DataFrame({"accession_id": list(dict.fromkeys(accession_ids))})

    with patch("data_access_api.services.cohort.get_records", side_effect=resolve) as stub:
        yield stub


# Sample input request and output
sample_query_input = {
    "encrypted_project_id": "my_project",
    "query_id": "1",
    "query_name": "query_1",
    "query": "SELECT * FROM omop.image_occurrence",
    "trust_id": "mock_trust",
}

sample_statistics_response = StatisticsResponse(
    query_id="1",
    trust_id="mock_trust",
    record_count=21,
    created="2023-10-01T12:00:00Z",
    data=[
        {
            "name": "modality",
            "results": [{"value": "CT", "count": 21}],
        },
        {
            "name": "manufacturer",
            "results": [
                {"value": "GE", "count": 11},
                {"value": "Siemens", "count": 10},
            ],
        },
    ],
).model_dump()


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
@patch("data_access_api.routers.cohort.get_statistics")
def test_receive_cohort_query_success(mock_get_statistics, mock_validate_query, mock_get_settings, mock_get_records):
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_statistics.return_value = StatisticsResponse(**sample_statistics_response)

    # Mock DataFrame
    mock_df = pd.DataFrame({"col1": range(10)})
    mock_get_records.return_value = mock_df

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.json() == sample_statistics_response
    mock_validate_query.assert_called_once_with(sample_query_input["query"])
    # The engine receives what validate_query emitted from the checked AST,
    # never the caller's raw string.
    mock_get_records.assert_called_once_with(mock_validate_query.return_value)
    mock_get_statistics.assert_called_once()


@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_invalid_validation(mock_validate_query, mock_get_settings):
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_validate_query.side_effect = HTTPException(status_code=400, detail="Invalid field in query")

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid field in query"


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
@patch("data_access_api.routers.cohort.get_statistics")
def test_receive_cohort_query_statistics_error(
    mock_get_statistics, mock_validate_query, mock_get_settings, mock_get_records
):
    """Aggregation failures return a category only — the hub relays this detail to every
    project member, and raw exception text can carry row values (FLIP-PT-016)."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_statistics.side_effect = RuntimeError("failed on patient 12345 birth_datetime")

    # Mock DataFrame
    mock_df = pd.DataFrame({"col1": range(10)})
    mock_get_records.return_value = mock_df

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 500
    assert response.json()["detail"] == "Statistics aggregation failed."
    assert "12345" not in response.text


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_too_few_records(mock_validate_query, mock_get_settings, mock_get_records):
    """Below-threshold count is a privacy-suppressed normal response, not an error.

    Returning 200 with an empty ``data`` list lets trust-api forward a 0-count
    result back to the hub so the per-trust UI status leaves "running" and shows
    0 instead of getting stuck.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5

    # Three subjects below a floor of five. person_id is projected so this exercises the
    # below-threshold branch; a frame with no subject column would suppress through the
    # *uncountable* branch instead and pass for the wrong reason.
    mock_df = pd.DataFrame({"person_id": range(3), "col1": range(3)})
    mock_get_records.return_value = mock_df

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 200
    body = response.json()
    assert body["record_count"] == 0
    assert body["data"] == []
    # Below-threshold count is privacy-suppressed on the wire (a genuine zero is suppressed
    # the same way, so it can't reveal whether >=1 patient matched) (#519).
    assert body["suppressed"] is True
    assert body["query_id"] == sample_query_input["query_id"]
    assert body["trust_id"] == sample_query_input["trust_id"]


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_zero_records(mock_validate_query, mock_get_settings, mock_get_records):
    """A query that genuinely returns 0 rows is privacy-suppressed identically to a
    below-threshold count (suppressed=True), so the wire can't reveal a true zero from a
    small count (#519, security review)."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5

    # Zero rows with the subject column projected: zero subjects, below-threshold branch.
    mock_df = pd.DataFrame({"person_id": [], "col1": []})
    mock_get_records.return_value = mock_df

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 200
    body = response.json()
    assert body["record_count"] == 0
    assert body["data"] == []
    # A genuine zero is suppressed the same as a 1..N-1 count — no membership leak.
    assert body["suppressed"] is True


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_uncountable_cohort_is_suppressed(
    mock_validate_query, mock_get_settings, mock_get_records, caplog
):
    """A cohort exposing neither person_id nor accession_id is suppressed, not rejected.

    Kept as a separate case from the below-threshold tests so the two branches are pinned
    independently: this one must log the shape problem, the others must not.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_records.return_value = pd.DataFrame({"col1": range(30)})

    with caplog.at_level("WARNING"):
        response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.json()["suppressed"] is True
    assert response.json()["record_count"] == 0
    assert "neither person_id nor accession_id" in caplog.text


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_zero_rows_with_person_id_is_not_misdiagnosed(
    mock_validate_query, mock_get_settings, mock_get_records, caplog
):
    """A zero-row cohort that projected person_id is a zero, not an uncountable cohort.

    ``dropna(axis=1, how="all")`` on an empty frame drops every column (each is vacuously
    all-null), which used to turn a correctly shaped zero-row result into "exposes neither
    column" in the log. The wire response is identical either way; the diagnosis is what this
    pins, on exactly the frame a vocabulary-less trust produces (FLIP#967).
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_records.return_value = pd.DataFrame({"person_id": pd.Series([], dtype="int64"), "age": []})

    with caplog.at_level("WARNING"):
        response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.status_code == 200
    assert response.json()["suppressed"] is True
    assert "neither person_id nor accession_id" not in caplog.text


@pytest.mark.parametrize("subjects", [0, 3])
@patch("data_access_api.routers.cohort.forget_cached_result")
@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_a_suppressed_result_is_not_kept_whether_zero_or_small(
    mock_validate_query, mock_get_settings, mock_get_records, mock_forget, subjects
):
    """A cached zero would hide rows loaded later; keeping only one of the two would time apart (#519)."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_records.return_value = pd.DataFrame({"person_id": range(subjects)})

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.json()["suppressed"] is True
    mock_forget.assert_called_once_with(mock_get_records.call_args.args[0])


@patch("data_access_api.routers.cohort.forget_cached_result")
@patch("data_access_api.routers.cohort.get_statistics", return_value=StatisticsResponse(**sample_statistics_response))
@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.validate_query")
def test_a_result_above_the_floor_stays_cached(mock_validate_query, mock_get_records, mock_statistics, mock_forget):
    mock_get_records.return_value = pd.DataFrame({"person_id": range(30)})

    response = client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)

    assert response.json()["suppressed"] is False
    mock_forget.assert_not_called()


# Stands in for anything the query itself decides: a result column's alias and its values.
_QUERY_MARKER = "QRYMARK7"


@patch("data_access_api.routers.cohort.get_records")
def test_receive_cohort_query_publishes_only_the_fixed_distributions(mock_get_records, one_subject_per_accession):
    """Nothing named after, or taken from, a column of the query's result reaches the response.

    The route, the validator and ``get_statistics`` are real; only the two database reads are
    stubbed. The cohort clears the floor, so this is the full above-threshold response.
    """
    mock_get_records.return_value = pd.DataFrame(
        {
            "person_id": range(30),
            "accession_id": [f"{_QUERY_MARKER}-{i}" for i in range(30)],
            f"{_QUERY_MARKER.lower()}_alias": [f"{_QUERY_MARKER} value {i}" for i in range(29)] + [None],
            f"{_QUERY_MARKER.lower()}_empty": [None] * 30,
        }
    )

    def fixed_lookups(query=None, params=None, **kwargs):
        text = str(query)
        if "year_of_birth" in text:
            return pd.DataFrame({"age_group": [30.0, 40.0], "count": [18, 12]})
        if "gender_source_value" in text:
            return pd.DataFrame({"sex": ["F", "M"], "count": [16, 14]})
        if "modality_concept_id" in text:
            return pd.DataFrame({"modality": ["Computed tomography"], "count": [30]})
        if "race_concept_id" in text:
            return pd.DataFrame({"ethnicity": ["White", "Asian"], "count": [20, 10]})
        if "condition_occurrence" in text:
            return pd.DataFrame({"condition_category": ["Disorder of respiratory system"], "count": [12]})
        if "anatomic_site_concept_id" in text:
            return pd.DataFrame({"body_site": ["Chest"], "count": [30]})
        if "image_occurrence_date" in text:
            return pd.DataFrame({"study_year": [2024], "count": [30]})
        if "studies_band" in text:
            return pd.DataFrame({"studies_band": ["1"], "count": [30]})
        raise AssertionError(f"unexpected lookup: {text}")

    one_subject_per_accession.side_effect = fixed_lookups

    query = (
        f'SELECT person_id, accession_id, person_source_value AS "{_QUERY_MARKER.lower()}_alias", '
        f'NULL AS "{_QUERY_MARKER.lower()}_empty" FROM omop.person'
    )
    response = client.post("/cohort", json={**sample_query_input, "query": query}, headers=AUTH_HEADERS)

    assert response.status_code == 200
    body = response.json()
    assert body["record_count"] == 30
    assert body["suppressed"] is False
    assert body["data"] == [
        {"name": "Age Distribution", "results": [{"value": "30-39", "count": 18}, {"value": "40-49", "count": 12}]},
        {"name": "Sex Distribution", "results": [{"value": "F", "count": 16}, {"value": "M", "count": 14}]},
        {
            "name": "Ethnicity Distribution",
            "results": [{"value": "White", "count": 20}, {"value": "Asian", "count": 10}],
        },
        {"name": "Condition Distribution", "results": [{"value": "Disorder of respiratory system", "count": 12}]},
        {"name": "Modality Distribution", "results": [{"value": "Computed tomography", "count": 30}]},
        {"name": "Body Site Distribution", "results": [{"value": "Chest", "count": 30}]},
        {"name": "Study Year Distribution", "results": [{"value": "2024", "count": 30}]},
        {"name": "Studies Per Patient Distribution", "results": [{"value": "1", "count": 30}]},
    ]
    assert _QUERY_MARKER.lower() not in response.text.lower()


# Stands in for a value the database read from a row and quoted in its error message.
_ROW_MARKER = "ROWMARK7"


def _driver_error(pg_cls, message):
    """The error SQLAlchemy raises when psycopg reports ``message``."""
    orig = pg_cls()
    orig.args = (message,)
    return DBAPIError("statement", {"param": _ROW_MARKER}, orig)


@pytest.mark.parametrize(
    ("pg_cls", "message", "expected_status", "expected_detail"),
    [
        (pg_errors.UndefinedTable, f'relation "{_ROW_MARKER}" does not exist', 400, "The table does not exist."),
        (pg_errors.UndefinedColumn, f'column "{_ROW_MARKER}" does not exist', 400, "The column does not exist."),
        (pg_errors.InvalidTextRepresentation, f'invalid input syntax for type integer: "{_ROW_MARKER}"', 500, None),
        (pg_errors.DivisionByZero, f"division by zero near {_ROW_MARKER}", 500, None),
    ],
    ids=["undefined-table", "undefined-column", "invalid-text", "division-by-zero"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_receive_cohort_query_database_error_text_stays_in_the_database(
    mock_read_sql, caplog, pg_cls, message, expected_status, expected_detail
):
    """Whatever the database says when the cohort query fails, the caller and the log get a category."""
    mock_read_sql.side_effect = _driver_error(pg_cls, message)

    with caplog.at_level("DEBUG"):
        response = client.post(
            "/cohort",
            json={**sample_query_input, "query": "SELECT person_id FROM omop.person"},
            headers=AUTH_HEADERS,
        )

    assert response.status_code == expected_status
    assert response.json() == {"detail": expected_detail or "query_failed"}
    assert _ROW_MARKER not in response.text
    assert _ROW_MARKER not in caplog.text


@pytest.mark.parametrize(
    "lookup_error",
    [
        HTTPException(status_code=500, detail="query_failed"),
        ValueError(f"invalid literal for int() with base 10: '{_ROW_MARKER}'"),
    ],
    ids=["database", "conversion"],
)
@patch("data_access_api.routers.cohort.get_records")
def test_receive_cohort_query_lookup_failure_is_logged_by_class(
    mock_get_records, one_subject_per_accession, caplog, lookup_error
):
    """A failed lookup leaves its chart empty, and its text is neither returned nor logged."""
    mock_get_records.return_value = pd.DataFrame({"person_id": range(30)})
    one_subject_per_accession.side_effect = lookup_error

    with caplog.at_level("DEBUG"):
        response = client.post(
            "/cohort",
            json={**sample_query_input, "query": "SELECT person_id FROM omop.person"},
            headers=AUTH_HEADERS,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["record_count"] == 30
    assert [series["results"] for series in body["data"]] == [[]] * 4
    assert _ROW_MARKER not in response.text
    assert _ROW_MARKER not in caplog.text
    assert type(lookup_error).__name__ in caplog.text


@patch("data_access_api.routers.cohort.get_records")
def test_receive_cohort_query_a_non_numeric_person_id_is_not_quoted_in_the_log(mock_get_records, caplog):
    """A query can alias any expression to ``person_id``; a value that fails conversion is not logged."""
    mock_get_records.return_value = pd.DataFrame({"person_id": [f"{_ROW_MARKER}-{i}" for i in range(30)]})

    with caplog.at_level("DEBUG"):
        response = client.post(
            "/cohort",
            json={**sample_query_input, "query": "SELECT person_source_value AS person_id FROM omop.person"},
            headers=AUTH_HEADERS,
        )

    assert response.status_code == 500
    assert response.json() == {"detail": "Statistics aggregation failed."}
    assert _ROW_MARKER not in caplog.text


# A refusal about the query's own shape is marked; nothing the database says is.


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("SELECT pg_sleep(1) FROM omop.person", "'pg_sleep' is not an allowed function."),
        ("SELECT person_id FROM omop.person; SELECT 1", "Exactly one SQL statement is allowed per request."),
        ("DELETE FROM omop.person", "Only SELECT statements are allowed."),
        ("SELECT * FROM pg_catalog.pg_roles", "Schema 'pg_catalog' is not accessible."),
        ("SELECT person_id::regclass FROM omop.person", "'regclass' is not an allowed type."),
        ("SELECT person_id FROM omop.person LIMIT (SELECT 5)", "LIMIT must be a literal integer."),
        ("SELECT person_id FROM", "Could not parse SQL query"),
    ],
    ids=["function", "two-statements", "not-a-select", "schema", "type", "limit", "unparseable"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_a_validation_refusal_is_marked_and_says_why(mock_read_sql, query, reason):
    """The reason is made from the submitted text before anything runs, so it is for the submitter."""
    response = client.post("/cohort", json={**sample_query_input, "query": query}, headers=AUTH_HEADERS)

    assert response.status_code == 400
    assert response.headers[REFUSAL_HEADER] == INVALID_QUERY
    assert reason in response.json()["detail"]
    # sqlglot underlines the offending token with terminal escape codes; none reach the detail.
    assert "\x1b" not in response.json()["detail"]
    mock_read_sql.assert_not_called()


@pytest.mark.parametrize(
    ("pg_cls", "message"),
    [
        (pg_errors.UndefinedTable, f'relation "{_ROW_MARKER}" does not exist'),
        (pg_errors.UndefinedTable, 'relation "omop.person" does not exist'),
        (pg_errors.UndefinedColumn, f'column "{_ROW_MARKER}" does not exist'),
        (pg_errors.InvalidTextRepresentation, f'invalid input syntax for type integer: "{_ROW_MARKER}"'),
    ],
    ids=["undefined-table", "undefined-table-named", "undefined-column", "invalid-text"],
)
@patch("data_access_api.services.cohort._read_frame")
def test_a_database_error_is_never_marked_as_a_validation_refusal(mock_read_sql, pg_cls, message):
    """Even the 400 that names a missing table: the name came back from the database."""
    mock_read_sql.side_effect = _driver_error(pg_cls, message)

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT person_id FROM omop.person"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code in (400, 500)
    assert REFUSAL_HEADER not in response.headers
    assert _ROW_MARKER not in response.text


def test_other_refusals_of_the_route_are_not_marked():
    """Authentication and request-shape errors are not the validator's."""
    unauthenticated = client.post("/cohort", json=sample_query_input)
    fl_client = client.post("/cohort", json=sample_query_input, headers=FL_CLIENT_HEADERS)
    malformed = client.post("/cohort", json={"query": "SELECT 1"}, headers=AUTH_HEADERS)

    assert [r.status_code for r in (unauthenticated, fl_client, malformed)] == [401, 401, 422]
    assert all(REFUSAL_HEADER not in r.headers for r in (unauthenticated, fl_client, malformed))


# A cohort query that cannot be counted per subject says so (FLIP#1219). The reason is decided from
# the query text before anything runs, so it cannot depend on, or reveal, what the query matches.


@pytest.mark.parametrize("rows", [0, 10_000], ids=["matches-nothing", "matches-many"])
@patch("data_access_api.routers.cohort.get_records")
def test_a_query_with_no_subject_column_is_refused_for_its_shape_whatever_it_matches(mock_get_records, rows):
    mock_get_records.return_value = pd.DataFrame({"value_as_number": range(rows)})

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT value_as_number FROM omop.observation"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 400
    assert response.headers[REFUSAL_HEADER] == INVALID_QUERY
    assert response.json() == {"detail": UNCOUNTABLE_SUBJECTS_DETAIL}
    mock_get_records.assert_not_called()


@pytest.mark.parametrize("rows", [0, 10_000], ids=["matches-nothing", "matches-many"])
@patch("data_access_api.routers.cohort.get_records")
def test_a_star_query_with_no_subject_column_is_still_suppressed_whatever_it_matches(mock_get_records, rows):
    """The text cannot show a star query's columns, so the suppression backstop answers it, as before."""
    mock_get_records.return_value = pd.DataFrame({"value_as_number": range(rows)})

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT * FROM omop.observation"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["record_count"], body["data"], body["suppressed"]) == (0, [], True)


@pytest.mark.parametrize(
    "frame",
    [pd.DataFrame({"person_id": []}), pd.DataFrame({"person_id": range(9)})],
    ids=["zero", "below-threshold"],
)
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.get_records")
def test_a_below_threshold_cohort_with_a_subject_column_is_reported_as_before(
    mock_get_records, mock_get_settings, frame
):
    """Zero and below-threshold answer identically, and the response carries nothing new: the patient
    count is the same constant 0 as the record count."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = frame

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT person_id FROM omop.person"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 200
    assert REFUSAL_HEADER not in response.headers
    body = response.json()
    assert body.pop("created")
    assert body == {
        "query_id": "1",
        "trust_id": "mock_trust",
        "record_count": 0,
        "subject_count": 0,
        "data": [],
        "suppressed": True,
    }


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.validate_query")
def test_receive_cohort_query_execution_error(mock_validate_query, mock_get_settings, mock_get_records):
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 5
    mock_get_records.side_effect = Exception("Database connection failed")

    # We expect the exception to propagate and be handled by FastAPI's default exception handler or bubble up
    # Based on the code, it re-raises the exception, so we expect a 500 or the exception itself depending on middleware
    # Since we are using TestClient, unhandled exceptions in the app might raise directly or return 500
    # The code catches Exception and logs it, then re-raises it.
    # FastAPI TestClient will catch the re-raised exception if not handled by an exception handler.
    # However, let's see how the app is configured. Assuming standard FastAPI behavior for unhandled exceptions.

    with pytest.raises(Exception, match="Database connection failed"):
        client.post("/cohort", json=sample_query_input, headers=AUTH_HEADERS)


# Sample request input
sample_dataframe_query = {
    "encrypted_project_id": "encrypted-id",
    "query": "SELECT age, gender FROM dummy_table",
}

# The /cohort/dataframe and /cohort/accession-ids behavioural tests live in
# tests/routers/test_cohort_snapshot.py: both routes serve ONLY the frozen
# approved-cohort snapshot (FLIP#857) — the live-SQL serving path they used to
# have (and the tests that pinned it) is gone. Live SQL now runs only on
# /cohort (statistics) above and /cohort/snapshot (creation).


# The encrypted project id is opened (AES-GCM, ``project_id`` context) before the snapshot is
# looked up, so a payload that fails to open is answered on the row-level routes regardless of
# whether a snapshot exists.
@patch("data_access_api.routers.cohort.decrypt")
def test_get_dataframe_rejects_a_project_id_that_fails_authentication(mock_decrypt):
    """A tampered or foreign-key project id is the caller's problem: 400 with a reason, not a bare 500."""
    from cryptography.exceptions import InvalidTag

    mock_decrypt.side_effect = InvalidTag()

    response = client.post("/cohort/dataframe", json=sample_dataframe_query, headers=FL_CLIENT_HEADERS)

    assert response.status_code == 400
    assert "failed authentication" in response.json()["detail"]


@patch("data_access_api.routers.cohort.decrypt")
def test_get_dataframe_rejects_a_malformed_envelope(mock_decrypt):
    mock_decrypt.side_effect = ValueError("Payload is not a FLIP encryption envelope")

    response = client.post("/cohort/dataframe", json=sample_dataframe_query, headers=FL_CLIENT_HEADERS)

    assert response.status_code == 400
    assert "not a FLIP encryption envelope" in response.json()["detail"]


@patch("data_access_api.routers.cohort.decrypt")
def test_get_dataframe_reports_an_unexpected_decrypt_fault_as_500(mock_decrypt):
    """Not the caller's payload (key load, cipher fault): a logged 500 naming the type, as imaging-api answers."""
    mock_decrypt.side_effect = Exception("bad key")

    response = client.post("/cohort/dataframe", json=sample_dataframe_query, headers=FL_CLIENT_HEADERS)

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to decrypt encrypted_project_id (Exception)"


@patch("data_access_api.routers.cohort.get_snapshot")
@patch("data_access_api.routers.cohort.decrypt")
def test_get_accession_ids_rejects_a_project_id_that_fails_authentication(mock_decrypt, mock_get_snapshot):
    from cryptography.exceptions import InvalidTag

    mock_decrypt.side_effect = InvalidTag()

    response = client.post("/cohort/accession-ids", json=sample_dataframe_query, headers=AUTH_HEADERS)

    assert response.status_code == 400
    assert "failed authentication" in response.json()["detail"]
    mock_get_snapshot.assert_not_called()


# ---------------------------------------------------------------------------
# Trust-internal service auth — every /cohort route requires the header.
# Parametrised so the three endpoints stay covered together; if a future
# endpoint is added under /cohort it should be added to this list.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/cohort", sample_query_input),
        ("/cohort/dataframe", sample_dataframe_query),
        ("/cohort/accession-ids", sample_dataframe_query),
        ("/cohort/snapshot", sample_dataframe_query),
        ("/cohort/snapshot/delete", {"encrypted_project_id": "encrypted-id"}),
    ],
)
def test_cohort_route_rejects_missing_key(path, payload):
    response = client.post(path, json=payload)
    assert response.status_code == 401
    assert "missing" in response.json()["detail"].lower()


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/cohort", sample_query_input),
        ("/cohort/dataframe", sample_dataframe_query),
        ("/cohort/accession-ids", sample_dataframe_query),
        ("/cohort/snapshot", sample_dataframe_query),
        ("/cohort/snapshot/delete", {"encrypted_project_id": "encrypted-id"}),
    ],
)
def test_cohort_route_rejects_wrong_key(path, payload):
    response = client.post(path, json=payload, headers={"X-Trust-Internal-Service-Key": "wrong-key"})
    assert response.status_code == 401
    assert "invalid" in response.json()["detail"].lower()


def test_health_does_not_require_auth():
    """Regression: /health must stay reachable without the trust-internal key
    so liveness probes and operator checks keep working when /cohort is
    locked down."""
    response = client.get("/health/")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Each key opens only its caller's routes. The fl-client runs researcher code, so its key
# must not reach statistics, the accession list or the snapshot routes that define and
# destroy a project's frozen cohort; trust-api's key has no business reading training data.
# ---------------------------------------------------------------------------

_CONTROL_ROUTES = [
    ("/cohort", sample_query_input),
    ("/cohort/accession-ids", sample_dataframe_query),
    ("/cohort/snapshot", sample_dataframe_query),
    ("/cohort/snapshot/delete", {"encrypted_project_id": "encrypted-id"}),
]


@pytest.mark.parametrize(("path", "payload"), _CONTROL_ROUTES)
def test_control_routes_refuse_the_fl_client_key(path, payload):
    response = client.post(path, json=payload, headers=FL_CLIENT_HEADERS)
    assert response.status_code == 401


def test_dataframe_refuses_the_trust_internal_key():
    response = client.post("/cohort/dataframe", json=sample_dataframe_query, headers=AUTH_HEADERS)
    assert response.status_code == 401


@patch("data_access_api.routers.cohort.get_records")
@patch("data_access_api.routers.cohort.validate_query")
def test_statistics_runs_nothing_for_the_fl_client(mock_validate_query, mock_get_records):
    """What job code in the fl-client holds is the fl-client's key: its query is neither parsed nor run."""
    marker_query = {**sample_query_input, "query": "SELECT person_source_value AS person_id FROM omop.person"}

    response = client.post("/cohort", json=marker_query, headers=FL_CLIENT_HEADERS)

    assert response.status_code == 401
    mock_validate_query.assert_not_called()
    mock_get_records.assert_not_called()


@pytest.mark.parametrize("path", ["/cohort/dataframe", "/cohort/accession-ids"])
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_snapshot")
def test_each_caller_reaches_its_own_route(mock_get_snapshot, mock_decrypt, path):
    """Past auth, the handler answers with its own fail-closed 403 for a project with no snapshot."""
    mock_decrypt.return_value = "my_project"
    mock_get_snapshot.return_value = None
    response = client.post(path, json=sample_dataframe_query, headers=auth_headers_for(path))
    assert response.status_code == 403
    assert response.json()["detail"] == _NO_SNAPSHOT_DETAIL


# ---------------------------------------------------------------------------
# Parse-then-emit tests
#
# validate_query is the single parse-validate-emit step: it returns the caller's
# SQL re-emitted from the AST it just checked. These cases used to target a
# separate _parse_and_emit helper in this router, which re-parsed the query and
# kept its own copy of the single-statement and SELECT-shape rules. That second
# copy is gone; the behaviour it guarded is asserted here against the one
# remaining implementation.
# ---------------------------------------------------------------------------

from data_access_api.services.cohort import validate_query  # noqa: E402


def test_validate_query_rejects_empty_string():
    with pytest.raises(HTTPException) as exc_info:
        validate_query("")
    assert exc_info.value.status_code == 400


def test_validate_query_rejects_whitespace_only():
    with pytest.raises(HTTPException) as exc_info:
        validate_query("   \n\t  ")
    assert exc_info.value.status_code == 400


def test_validate_query_rejects_multi_statement():
    with pytest.raises(HTTPException) as exc_info:
        validate_query("SELECT 1; SELECT 2")
    assert exc_info.value.status_code == 400
    assert "one SQL statement" in exc_info.value.detail


def test_validate_query_rejects_multi_statement_with_drop():
    """A semicolon-separated DML statement is rejected before any execution."""
    with pytest.raises(HTTPException) as exc_info:
        validate_query("SELECT id FROM omop.person; DROP TABLE omop.person")
    assert exc_info.value.status_code == 400
    assert "one SQL statement" in exc_info.value.detail


def test_validate_query_strips_trailing_semicolon():
    result = validate_query("SELECT 1;")
    assert ";" not in result
    assert "1" in result


def test_validate_query_emits_valid_select():
    result = validate_query("SELECT * FROM omop.image_occurrence")
    assert "omop.image_occurrence" in result


def test_validate_query_cte_roundtrip():
    query = "WITH cte AS (SELECT id FROM omop.person) SELECT * FROM cte"
    result = validate_query(query)
    assert "cte" in result.lower()
    assert result.upper().startswith("WITH")


def test_validate_query_complex_pg_syntax_roundtrip():
    """PG-specific constructs (aggregate FILTER clauses) survive the round-trip."""
    query = "SELECT person_id, COUNT(*) FILTER (WHERE age > 18) AS adult_count FROM omop.person GROUP BY person_id"
    result = validate_query(query)
    assert "person_id" in result
    assert "adult_count" in result.lower()


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO omop.person (person_id) VALUES (1)",
        "DROP TABLE omop.person",
        "UPDATE omop.person SET gender_concept_id = 0 WHERE person_id = 1",
        "DELETE FROM omop.person WHERE person_id = 1",
    ],
)
def test_validate_query_rejects_dml_and_ddl(query: str):
    with pytest.raises(HTTPException) as exc_info:
        validate_query(query)
    assert exc_info.value.status_code == 400
    assert "SELECT" in exc_info.value.detail


# ---------------------------------------------------------------------------
# The disclosure threshold counts subjects, not rows
#
# The count is taken once, when /cohort/snapshot freezes the cohort (FLIP#857), and stored
# with the artefact; the row-level routes gate on that frozen count (see
# test_cohort_snapshot.py). These cases pin how the count itself is taken at creation.
# ---------------------------------------------------------------------------

_SNAPSHOT_PROJECT_ID = "8b2e9d6e-5a53-4f2e-9c37-2c8f4f0f2d11"


def _post_snapshot(mock_decrypt, mock_snapshot_enabled):
    mock_snapshot_enabled.return_value = True
    mock_decrypt.return_value = _SNAPSHOT_PROJECT_ID
    return client.post("/cohort/snapshot", json=sample_dataframe_query, headers=AUTH_HEADERS)


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_rejects_many_rows_from_too_few_subjects(
    mock_get_records, mock_decrypt, mock_get_settings, mock_save_snapshot, mock_snapshot_enabled
):
    """Forty rows covering three people is below a floor of ten.

    This is the case the row count used to wave through: the floor exists to stop a response
    revealing that ">=1 patient matched", and forty rows from three patients protects nobody.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"person_id": [1, 2, 3] * 40, "age": range(120)})

    response = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert response.status_code == 403
    mock_save_snapshot.assert_not_called()


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_refuses_a_cohort_whose_subjects_cannot_be_counted(
    mock_get_records, mock_decrypt, mock_get_settings, mock_save_snapshot, mock_snapshot_enabled
):
    """No person_id and no accession_id means the floor cannot be applied, so nothing is frozen."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"age": range(500)})

    response = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    # 400, not the 403: this reports the shape of the query, never anything about the data, so it
    # is safe to name the missing column and useless as a membership oracle.
    assert response.status_code == 400
    assert "person_id" in response.json()["detail"]
    assert "accession_id" in response.json()["detail"]
    assert "500" not in response.json()["detail"]
    mock_save_snapshot.assert_not_called()


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_counts_subjects_not_rows_at_the_boundary(
    mock_get_records, mock_decrypt, mock_get_settings, mock_save_snapshot, mock_snapshot_enabled
):
    """Exactly ten distinct people is frozen however many rows they contribute, and the frozen
    count is the subject count, not the row count."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"person_id": list(range(10)) * 3, "age": range(30)})
    mock_save_snapshot.side_effect = OSError("store unavailable")  # stop after the gate

    response = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert response.status_code == 500
    assert mock_save_snapshot.call_args.kwargs["subject_count"] == 10


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_rejects_many_studies_from_too_few_subjects(
    mock_get_records,
    mock_decrypt,
    mock_get_settings,
    mock_save_snapshot,
    mock_snapshot_enabled,
    one_subject_per_accession,
):
    """Thirty studies that resolve to three patients do not clear a floor of ten."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(30)]})
    one_subject_per_accession.side_effect = None
    one_subject_per_accession.return_value = pd.DataFrame({"subject_count": [3]})

    response = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert response.status_code == 403
    mock_save_snapshot.assert_not_called()


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_zero_and_few_subjects_are_indistinguishable(
    mock_get_records,
    mock_decrypt,
    mock_get_settings,
    mock_save_snapshot,
    mock_snapshot_enabled,
    one_subject_per_accession,
):
    """A cohort resolving to zero subjects and one resolving to three refuse byte-identically."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(30)]})
    one_subject_per_accession.side_effect = None

    responses = []
    for subject_count in (0, 3):
        one_subject_per_accession.return_value = pd.DataFrame({"subject_count": [subject_count]})
        responses.append(_post_snapshot(mock_decrypt, mock_snapshot_enabled))

    assert responses[0].status_code == responses[1].status_code == 403
    assert responses[0].json()["detail"] == responses[1].json()["detail"]
    assert "3" not in responses[1].json()["detail"]
    mock_save_snapshot.assert_not_called()


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_counts_a_duplicated_person_id_column_instead_of_failing(
    mock_get_records, mock_decrypt, mock_get_settings, mock_save_snapshot, mock_snapshot_enabled
):
    """A projection carrying person_id twice is counted, never a 500.

    ``SELECT *`` over a join that keeps both sides' person_id arrives with a duplicated column;
    ``df["person_id"]`` is then a DataFrame, and counting it naively raised a TypeError.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 2
    mock_get_records.return_value = pd.DataFrame(
        [[1, 25, 1], [2, 30, 2], [3, 40, 3]], columns=["person_id", "age", "person_id"]
    )
    mock_save_snapshot.side_effect = OSError("store unavailable")  # stop after the gate

    _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert mock_save_snapshot.call_args.kwargs["subject_count"] == 3


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.count_distinct_subjects")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_refuses_when_the_subject_count_cannot_be_taken(
    mock_get_records, mock_decrypt, mock_get_settings, mock_count, mock_save_snapshot, mock_snapshot_enabled
):
    """A failure of the count itself is refused exactly like a small cohort.

    The count is the one call outside the route's get_records handling; unguarded, a lookup
    error there escaped as a 500 (or a category 400 naming a table), a third response shape
    that says why the cohort could not be gated.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"accession_id": [f"ACC{i}" for i in range(30)]})

    mock_count.side_effect = HTTPException(status_code=400, detail="The table 'image_occurrence' does not exist.")
    failed = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    mock_count.side_effect = None
    mock_count.return_value = 3
    small = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert failed.status_code == small.status_code == 403
    assert failed.json()["detail"] == small.json()["detail"]
    assert "image_occurrence" not in failed.text
    mock_save_snapshot.assert_not_called()


@patch("data_access_api.routers.cohort.snapshot_enabled")
@patch("data_access_api.routers.cohort.save_snapshot")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.decrypt")
@patch("data_access_api.routers.cohort.get_records")
def test_snapshot_never_counts_more_subjects_than_rows(
    mock_get_records,
    mock_decrypt,
    mock_get_settings,
    mock_save_snapshot,
    mock_snapshot_enabled,
    one_subject_per_accession,
):
    """Three accession numbers cannot clear a floor of ten however many people they resolve to.

    Nothing in the OMOP schema makes accession_id functional on person_id, so the lookup can
    return more subjects than the cohort has rows; the row count stays the upper bound the old
    row check provided.
    """
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame({"accession_id": ["ACC1", "ACC2", "ACC3"]})
    one_subject_per_accession.side_effect = None
    one_subject_per_accession.return_value = pd.DataFrame({"subject_count": [12]})

    response = _post_snapshot(mock_decrypt, mock_snapshot_enabled)

    assert response.status_code == 403
    mock_save_snapshot.assert_not_called()


# One row is one study for an imaging cohort (FLIP#2582); a tabular cohort may repeat a patient, and the
# patient count is reported beside the row count. The rows are judged only once the cohort has cleared
# the threshold, so a small cohort is answered as before.

_SERIES_ROWS = pd.DataFrame(
    {
        "person_id": [p for p in range(12) for _ in range(3)],
        "accession_id": [f"ACC{p}" for p in range(12) for _ in range(3)],
    }
)


@patch("data_access_api.routers.cohort.get_statistics")
@patch("data_access_api.routers.cohort.get_records")
def test_a_releasable_cohort_with_one_row_per_series_is_refused_for_its_shape(mock_get_records, mock_get_statistics):
    mock_get_records.return_value = _SERIES_ROWS
    mock_get_statistics.return_value = StatisticsResponse(
        query_id="1", trust_id="mock_trust", record_count=36, created="2026-12-14", data=[], suppressed=False
    )

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT person_id, accession_id FROM omop.image_occurrence"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 400
    assert response.headers[REFUSAL_HEADER] == INVALID_QUERY
    assert response.json() == {"detail": DUPLICATE_ACCESSION_ROWS_DETAIL}


@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.get_records")
def test_a_below_threshold_cohort_with_repeated_rows_is_suppressed_not_refused(mock_get_records, mock_get_settings):
    """Three patients, three series rows of one study each, under a floor of ten: the answer is the
    ordinary suppression, so the repeated rows of a small cohort cannot be read off the response."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame(
        {"person_id": [1, 1, 1, 2, 2, 2, 3, 3, 3], "accession_id": ["A"] * 3 + ["B"] * 3 + ["C"] * 3}
    )

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT person_id, accession_id FROM omop.image_occurrence"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 200
    assert REFUSAL_HEADER not in response.headers
    body = response.json()
    assert (body["record_count"], body["subject_count"], body["data"], body["suppressed"]) == (0, 0, [], True)


@patch("data_access_api.services.cohort.get_records")
@patch("data_access_api.routers.cohort.get_settings")
@patch("data_access_api.routers.cohort.get_records")
def test_a_releasable_tabular_cohort_with_one_row_per_visit_reports_both_counts(
    mock_get_records, mock_get_settings, mock_chart_records
):
    """Twelve patients with three visits each: a longitudinal tabular cohort is answered, with the
    rows as the record count and the patients beside it."""
    mock_get_settings.return_value.COHORT_QUERY_THRESHOLD = 10
    mock_get_records.return_value = pd.DataFrame(
        {"person_id": [p for p in range(12) for _ in range(3)], "visit_date": ["2020", "2021", "2022"] * 12}
    )
    mock_chart_records.return_value = pd.DataFrame()

    response = client.post(
        "/cohort",
        json={**sample_query_input, "query": "SELECT person_id, visit_start_date FROM omop.visit_occurrence"},
        headers=AUTH_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["record_count"], body["subject_count"], body["suppressed"]) == (36, 12, False)
