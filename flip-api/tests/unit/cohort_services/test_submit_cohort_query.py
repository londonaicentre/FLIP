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

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, Request

from flip_api.cohort_services.submit_cohort_query import (
    MAX_QUERY_LENGTH,
    MISSING_ACCESSION_ID_DETAIL,
    MISSING_SUBJECT_COLUMN_DETAIL,
    projection_lacks_accession_id,
    projection_lacks_subject_column,
    submit_cohort_query,
    validate_query,
)
from flip_api.db.models.main_models import TrustTask
from flip_api.domain.schemas.cohort import SubmitCohortQuery
from flip_api.domain.schemas.status import TaskType
from flip_api.utils.encryption import PROJECT_ID_CONTEXT

# Mocking the project ID for the test
project_id = uuid.uuid4()
query_id = uuid.uuid4()
user_id = uuid.uuid4()


@pytest.fixture
def mock_auth_request():
    request = MagicMock(spec=Request)
    request.headers = {"Authorization": "Bearer test-token"}
    return request


@pytest.fixture
def sample_query():
    return SubmitCohortQuery(
        name="Test Query",
        query="SELECT * FROM patients",
        project_id=project_id,
        query_id=query_id,
        authenticationToken="Bearer test-token",
    )


@pytest.fixture
def mock_encrypt():
    """Mock the encrypt function to return a fixed value."""
    with patch("flip_api.cohort_services.submit_cohort_query.encrypt", return_value="encrypted_project_id") as mock:
        yield mock


@pytest.fixture
def mock_can_modify():
    """Mock can_modify_project to return True (user has permission)."""
    with patch("flip_api.cohort_services.submit_cohort_query.can_modify_project", return_value=True):
        yield


def _persisted_row(sql: str = "SELECT * FROM patients", name: str = "Test Query") -> MagicMock:
    """Stand-in for the Queries row submit now re-reads.

    Submit dispatches the *persisted* SQL rather than the request body, so tests must supply a row
    whose ``query``/``name``/``id`` are the values expected to reach the trusts.
    """
    row = MagicMock()
    row.id = query_id
    row.name = name
    row.query = sql
    return row


def _db(row: MagicMock | None = None, trusts: list | None = None) -> MagicMock:
    """MagicMock session wired for submit's two exec() calls, in order.

    1. the project-scoped Queries lookup (``.first()``)
    2. the Trust listing (``.all()``)

    The order matters: the Queries lookup moved ahead of the trust listing so an unauthorised
    query_id fails before any work is done.
    """
    db = MagicMock()
    db.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=row if row is not None else _persisted_row())),
        MagicMock(all=MagicMock(return_value=list(trusts or []))),
    ]
    return db


@pytest.fixture(autouse=True)
def mock_unstaged():
    """Default every test's project to UNSTAGED — submit now enforces the same gate save does.

    Autouse: only the staged-rejection test below cares about the handle, and without the
    default every other test in this module would 400 on the gate instead of the behaviour it
    is actually asserting.
    """
    with patch("flip_api.cohort_services.submit_cohort_query.has_project_status", return_value=True) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mock_project_row(mock_project):
    """Default every test's project to has_imaging=True so the existing assertions hold (FLIP#1071).

    Backed by the conftest-registered ``Projects`` factory rather than a SimpleNamespace: a stub that
    invents its own attributes keeps this suite green through a rename of the column production reads.
    """
    mock_project.has_imaging = True
    with patch("flip_api.cohort_services.submit_cohort_query.get_project_by_id", return_value=mock_project) as mock:
        yield mock


def test_submit_cohort_query_queues_task(mock_request, sample_query, mock_encrypt, mock_can_modify):
    """Submitting a cohort query should create a TrustTask for each trust."""
    mock_trust = MagicMock(id="trust_1", name="Trust A", endpoint="http://trust-a.com")
    mock_trust.name = "Trust A"
    mock_db = _db(trusts=[mock_trust])

    response = submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    # Verify a TrustTask was added to the DB
    assert mock_db.add.called
    added_obj = mock_db.add.call_args[0][0]
    assert isinstance(added_obj, TrustTask)
    assert added_obj.task_type == TaskType.COHORT_QUERY
    assert added_obj.trust_id == "trust_1"

    # Verify commit was called
    assert mock_db.commit.called

    # Verify response
    assert response.query_id == sample_query.query_id
    assert len(response.trust) == 1
    assert response.trust[0].name == "Trust A"
    assert response.trust[0].statusCode == 202
    assert response.trust[0].message == "Task queued"


def test_submit_cohort_query_with_multiple_trusts(mock_request, sample_query, mock_encrypt, mock_can_modify):
    """Should create one task per trust."""
    mock_trust_a = MagicMock(id="trust_1", name="Trust A", endpoint="http://trust-a.com")
    mock_trust_a.name = "Trust A"
    mock_trust_b = MagicMock(id="trust_2", name="Trust B", endpoint="http://trust-b.com")
    mock_trust_b.name = "Trust B"
    mock_db = _db(trusts=[mock_trust_a, mock_trust_b])

    response = submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    # Two tasks should be added
    assert mock_db.add.call_count == 2
    assert len(response.trust) == 2
    assert all(t.statusCode == 202 for t in response.trust)


def test_submit_cohort_query_persists_queried_trust_ids(mock_request, sample_query, mock_encrypt, mock_can_modify):
    """The dispatched trust IDs must land on Queries.queried_trust_ids so the
    per-trust UI can render trusts that errored or never responded — otherwise
    the panel only knows about trusts that posted a QueryResult and loses
    visibility of dispatch-time failures."""
    trust_a = uuid.uuid4()
    trust_b = uuid.uuid4()
    mock_trust_a = MagicMock(id=trust_a)
    mock_trust_a.name = "Trust A"
    mock_trust_b = MagicMock(id=trust_b)
    mock_trust_b.name = "Trust B"

    mock_query_row = _persisted_row()
    mock_db = _db(row=mock_query_row, trusts=[mock_trust_a, mock_trust_b])

    submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert mock_query_row.queried_trust_ids == [trust_a, trust_b]
    assert mock_db.commit.called


def test_submit_cohort_query_404s_when_query_row_missing(mock_request, sample_query, mock_encrypt, mock_can_modify):
    """A query_id that resolves to no row of this project is refused before any work.

    Previously this warned and carried on, which was tenable when the row only supplied
    queried_trust_ids. It is not tenable now the row supplies the SQL that gets dispatched.
    """
    mock_db = _db(row=None)

    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert exc_info.value.status_code == 404
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_called()


def test_submit_cohort_query_scopes_the_query_lookup_to_the_project(
    mock_request, sample_query, mock_encrypt, mock_can_modify
):
    """The Queries lookup must filter on project_id, not just id.

    Asserting on the statement is white-box, but a mock session cannot otherwise distinguish a
    scoped lookup from an unscoped one — and the scoping *is* the security property.

    It must be the WHERE clause specifically: ``select(Queries)`` puts every column in the SELECT
    list, so the string "queries.project_id" appears in the compiled statement whether or not the
    lookup is scoped. Asserting on the full statement passes against the unscoped version.
    """
    mock_db = _db(trusts=[])

    with pytest.raises(HTTPException):
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    where = str(mock_db.exec.call_args_list[0][0][0].whereclause)
    assert "queries.project_id" in where


def test_submit_cohort_query_rejected_once_the_project_is_staged(
    mock_request, sample_query, mock_encrypt, mock_can_modify, mock_unstaged
):
    """save_cohort_query freezes the cohort at staging; submit must not re-dispatch past it."""
    mock_unstaged.return_value = False
    mock_db = _db(trusts=[])

    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert exc_info.value.status_code == 400
    assert "staged/approved" in exc_info.value.detail
    mock_db.add.assert_not_called()


def test_submit_cohort_query_dispatches_the_persisted_query_not_the_body(
    mock_request, sample_query, mock_encrypt, mock_can_modify
):
    """The SQL sent to the trusts is the SQL of record, even when the body disagrees.

    Queries.query is what the UI renders and what approval is granted against, so allowing the
    body to differ means the audit record and what actually ran against patient data can diverge.
    """
    # Projects accession_id: the autouse project row is an imaging project, whose explicit SELECT
    # list must name that column (FLIP#1071) — otherwise this test would hit that 400 instead.
    persisted_sql = "SELECT person_id, accession_id FROM omop.image_occurrence"
    mock_trust = MagicMock(id=uuid.uuid4())
    mock_trust.name = "Trust A"
    mock_db = _db(row=_persisted_row(sql=persisted_sql), trusts=[mock_trust])

    # sample_query carries "SELECT * FROM patients" — deliberately different.
    submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    added_task = mock_db.add.call_args[0][0]
    assert persisted_sql in added_task.payload
    assert sample_query.query not in added_task.payload


def _query(sql: str) -> SubmitCohortQuery:
    """Build a SubmitCohortQuery carrying ``sql``, for the pre-check tests below."""
    return SubmitCohortQuery(
        name="Test Query",
        query=sql,
        project_id=project_id,
        query_id=query_id,
        authenticationToken="Bearer test-token",
    )


@pytest.mark.parametrize(
    ("sql", "expected_detail"),
    [
        pytest.param("DROP TABLE patients;", "select", id="non-select"),
        pytest.param("$$$$ not sql at all !!!", None, id="unparseable"),
        pytest.param("SELECT 1; DROP TABLE patients", None, id="stacked-statements"),
        pytest.param(f"SELECT {'a' * (MAX_QUERY_LENGTH + 1)} FROM omop.person", "length", id="oversized"),
    ],
)
@patch("flip_api.cohort_services.submit_cohort_query.can_modify_project", return_value=True)
def test_submit_cohort_query_rejects_invalid_sql(mock_can_modify, mock_auth_request, sql, expected_detail):
    """The hub pre-check rejects the *persisted* SQL before anything is dispatched to the trusts.

    ``unparseable`` is the case the previous sqlparse-based check let through: ``sqlparse.parse``
    is a non-validating tokenizer and returns a truthy result for arbitrary text. ``oversized`` is
    rejected before the parser allocates an AST.
    """
    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(mock_auth_request, _query(sql), _db(row=_persisted_row(sql)), user_id)

    assert exc_info.value.status_code == 400
    if expected_detail:
        assert expected_detail in str(exc_info.value.detail).lower()


def test_validate_query_accepts_substring_function():
    """``SUBSTRING()`` is legitimate SQL and must not be rejected.

    The removed denylist contained the bare token "substring", so every query
    using the standard function was refused — the flexibility cost of a keyword
    denylist. Blind data extraction via ``SUBSTRING`` is defeated trust-side by
    the literal-LIMIT rule, not by banning the function name.
    """
    validate_query("SELECT SUBSTRING(gender_source_value, 1, 1) FROM omop.person")


def test_validate_query_accepts_cte_with_set_operation():
    """Real cohort queries use CTEs and set operations; both are SELECT-shaped."""
    validate_query(
        "WITH a AS (SELECT person_id FROM omop.person) "
        "SELECT person_id FROM a UNION SELECT person_id FROM omop.observation"
    )


@patch("flip_api.cohort_services.submit_cohort_query.can_modify_project", return_value=True)
def test_submit_cohort_query_invalid_sql(mock_can_modify, monkeypatch, mock_request, sample_query):
    """Invalid SQL should be rejected."""
    monkeypatch.setattr(
        "flip_api.cohort_services.submit_cohort_query.validate_query",
        lambda *_: (_ for _ in ()).throw(ValueError("Invalid SQL")),
    )

    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(mock_request, sample_query, _db(), user_id)

    assert exc_info.value.status_code == 400
    assert "Invalid SQL" in str(exc_info.value.detail)


@patch("flip_api.cohort_services.submit_cohort_query.can_modify_project", return_value=True)
def test_submit_cohort_query_no_trusts(mock_can_modify, mock_request, sample_query):
    """No trusts in the database should return 404."""
    mock_db = _db(trusts=[])

    with pytest.raises(HTTPException) as exc_info:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert exc_info.value.status_code == 404
    assert "No trusts found" in str(exc_info.value.detail)


def test_submit_cohort_query_task_payload_contains_query(mock_request, sample_query, mock_encrypt, mock_can_modify):
    """The task payload should contain the query details."""
    mock_trust = MagicMock(id="trust_1", name="Trust A", endpoint="http://trust-a.com")
    mock_trust.name = "Trust A"
    mock_db = _db(trusts=[mock_trust])

    submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    added_task = mock_db.add.call_args[0][0]
    assert isinstance(added_task, TrustTask)
    # Payload should be a JSON string containing the query
    assert "SELECT * FROM patients" in added_task.payload
    assert "encrypted_project_id" in added_task.payload


def test_submit_cohort_query_seals_the_project_id_for_its_context(
    mock_request, sample_query, mock_encrypt, mock_can_modify
):
    """The project id is opened by data-access-api / imaging-api under the ``project_id`` context."""
    mock_trust = MagicMock(id="trust_1", name="Trust A", endpoint="http://trust-a.com")
    mock_trust.name = "Trust A"

    submit_cohort_query(mock_request, sample_query, _db(trusts=[mock_trust]), user_id)

    mock_encrypt.assert_called_once_with(str(sample_query.project_id), context=PROJECT_ID_CONTEXT)


@pytest.mark.parametrize(
    ("sql", "lacks"),
    [
        ("SELECT person_id FROM omop.person", True),
        ("SELECT person_id, accession_id FROM omop.image_occurrence", False),
        ("SELECT io.accession_number AS accession_id FROM omop.image_occurrence io", False),
        # Unquoted identifiers fold to lower case in Postgres, so this IS the column the trust selects.
        ("SELECT Accession_ID FROM omop.image_occurrence", False),
        ('SELECT "accession_id" FROM omop.image_occurrence', False),
        # A quoted mixed-case identifier is NOT folded: the trust's unquoted accession_id would not find it.
        ('SELECT "Accession_ID" FROM omop.image_occurrence', True),
        ('SELECT accession_number AS "Accession_ID" FROM omop.image_occurrence', True),
        ("SELECT * FROM omop.image_occurrence", False),  # unknowable here: the trust stays the authority
        ("SELECT io.* FROM omop.image_occurrence io", False),
        ("SELECT person_id, COUNT(*) FROM omop.person GROUP BY person_id", False),  # star inside a call
        # Postgres names these itself (function / scalar subquery): unknowable, pass through.
        ("SELECT lower(person_source_value) FROM omop.person", False),
        ("SELECT (SELECT accession_id FROM omop.image_occurrence LIMIT 1) FROM omop.person", False),
        ("WITH c AS (SELECT accession_id FROM omop.image_occurrence) SELECT person_id FROM c", True),
        ("SELECT person_id FROM omop.a UNION SELECT person_id FROM omop.b", True),
        ("SELECT accession_id FROM omop.a UNION SELECT accession_id FROM omop.b", False),
        # Nested set operations take their output names from the LEFT-most branch.
        ("SELECT accession_id FROM omop.a UNION SELECT x FROM omop.b UNION SELECT y FROM omop.c", False),
        ("SELECT person_id FROM omop.a UNION SELECT x FROM omop.b UNION SELECT accession_id FROM omop.c", True),
        ("(SELECT accession_id FROM omop.a) UNION SELECT x FROM omop.b INTERSECT SELECT y FROM omop.c", False),
        ("SELECT person_id FROM omop.a EXCEPT SELECT person_id FROM omop.b", True),
    ],
)
def test_projection_lacks_accession_id(sql, lacks):
    # The route passes the statement validate_query already parsed, so the test does the same.
    assert projection_lacks_accession_id(validate_query(sql)) is lacks


def test_validate_query_returns_the_parsed_statement():
    statement = validate_query("SELECT person_id FROM omop.person")
    assert statement.sql(dialect="postgres") == "SELECT person_id FROM omop.person"


def test_submit_rejects_an_imaging_project_query_without_accession_id(
    mock_request, sample_query, mock_encrypt, mock_can_modify
):
    """Fast feedback: an imaging project's explicit SELECT list must name accession_id (FLIP#1071)."""
    mock_trust = MagicMock(id="trust_1", endpoint="http://trust-a.com")
    mock_db = _db(row=_persisted_row("SELECT person_id FROM omop.person"), trusts=[mock_trust])

    with pytest.raises(HTTPException) as excinfo:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert excinfo.value.status_code == 400
    assert excinfo.value.detail == MISSING_ACCESSION_ID_DETAIL
    assert not mock_db.add.called  # nothing was dispatched


def test_submit_accepts_a_query_without_accession_id_when_the_project_has_no_imaging(
    mock_request, sample_query, mock_encrypt, mock_can_modify, mock_project_row
):
    mock_project_row.return_value = SimpleNamespace(has_imaging=False)
    mock_trust = MagicMock(id="trust_1", endpoint="http://trust-a.com")
    mock_trust.name = "Trust A"
    mock_db = _db(row=_persisted_row("SELECT person_id FROM omop.person"), trusts=[mock_trust])

    response = submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert response.trust[0].statusCode == 202
    assert mock_db.add.called


@pytest.mark.parametrize(
    ("sql", "lacks"),
    [
        ("SELECT value_as_number FROM omop.observation", True),
        ("SELECT gender_concept_id, year_of_birth AS yob FROM omop.person", True),
        ('SELECT person_id AS "PERSON_ID" FROM omop.person', True),
        ("SELECT year_of_birth FROM omop.person UNION SELECT person_id FROM omop.person", True),
        ("SELECT person_id FROM omop.person", False),
        ("SELECT accession_id FROM omop.image_occurrence", False),
        ("SELECT PERSON_ID, year_of_birth FROM omop.person", False),
        ("SELECT person_source_value AS person_id FROM omop.person", False),
        # Unknowable here, so the trust decides: a star, or a name Postgres chooses itself.
        ("SELECT * FROM omop.observation", False),
        ("SELECT person_id::text FROM omop.person", False),
        ("SELECT lower(person_source_value) FROM omop.person", False),
    ],
)
def test_projection_lacks_subject_column(sql, lacks):
    assert projection_lacks_subject_column(validate_query(sql)) is lacks


@pytest.mark.parametrize("has_imaging", [False, True], ids=["tabular", "imaging"])
def test_submit_rejects_a_query_with_no_subject_column(
    mock_request, sample_query, mock_encrypt, mock_can_modify, mock_project_row, has_imaging
):
    """Fast feedback: no trust can count a cohort without person_id or accession_id (FLIP#1219).

    An imaging project gets the accession_id message, which also names the fix.
    """
    mock_project_row.return_value = SimpleNamespace(has_imaging=has_imaging)
    mock_db = _db(row=_persisted_row("SELECT value_as_number FROM omop.observation"), trusts=[MagicMock()])

    with pytest.raises(HTTPException) as excinfo:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert excinfo.value.status_code == 400
    assert excinfo.value.detail == (MISSING_ACCESSION_ID_DETAIL if has_imaging else MISSING_SUBJECT_COLUMN_DETAIL)
    assert not mock_db.add.called


def test_submit_refuses_when_the_project_row_is_gone(
    mock_request, sample_query, mock_encrypt, mock_can_modify, mock_project_row
):
    """A soft-delete racing the request: refuse rather than dispatch a deleted project's cohort."""
    mock_project_row.return_value = None
    mock_db = _db(trusts=[MagicMock(id="trust_1")])

    with pytest.raises(HTTPException) as excinfo:
        submit_cohort_query(mock_request, sample_query, mock_db, user_id)

    assert excinfo.value.status_code == 404
    assert not mock_db.add.called
