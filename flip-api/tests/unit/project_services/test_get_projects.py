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
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, col

from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Projects
from flip_api.db.models.user_models import PermissionRef
from flip_api.domain.schemas.status import ProjectStatus, ProjectType
from flip_api.project_services.get_projects import get_projects_endpoint, get_projects_paginated_orm, router
from flip_api.utils.paging_utils import FilterInfo, paging_params

paging_details = paging_params()

PROJECT_ID = uuid.uuid4()
QUERY_ID = uuid.uuid4()


def _rows(rows):
    return MagicMock(all=MagicMock(return_value=rows))


def test_get_projects_paginated_orm_no_results():
    session = MagicMock(spec=Session)

    session.exec.return_value.all.return_value = []
    session.exec.return_value.one_or_none.return_value = None

    project_response = get_projects_paginated_orm(
        session=session,
        user_id=uuid.uuid4(),  # Give random user which won't have access to any projects
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    assert project_response.data == []
    assert project_response.total_rows == 0


def test_get_projects_paginated_orm_some_results(user_id):
    session = MagicMock(spec=Session)
    # Mock return for two rows in fetchall() with total_rows=2 in the first row
    project_1 = Projects(
        name="Project 1",
        description="Test project 1",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
    )
    project_2 = Projects(
        name="Project 2",
        description="Test project 2",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
        has_imaging=False,  # FLIP#1071: a tabular-only project
    )
    # get_projects_paginated_orm fires six SELECTs when projects exist:
    # projects (LEFT-joined to UserProfile so owner_name comes back in
    # the same round-trip) → count → batch trusts → batch latest-query →
    # batch STAGE-audit → batch user counts. The cohort loader
    # short-circuits when no queries exist.
    projects_call = MagicMock()
    projects_call.all.return_value = [(project_1, "Project Owner"), (project_2, "Project Owner")]
    count_call = MagicMock()
    count_call.one_or_none.return_value = 2
    trusts_call = MagicMock()
    trusts_call.all.return_value = []
    queries_call = MagicMock()
    queries_call.all.return_value = []
    stage_audit_call = MagicMock()
    stage_audit_call.all.return_value = []
    user_counts_call = MagicMock()
    user_counts_call.all.return_value = []
    session.exec.side_effect = [
        projects_call,
        count_call,
        trusts_call,
        queries_call,
        stage_audit_call,
        user_counts_call,
    ]

    project_response = get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    assert len(project_response.data) == 2
    assert project_response.total_rows == 2
    # The list carries the type so the UI can render the chip + filter without a per-row round-trip.
    assert [p.has_imaging for p in project_response.data] == [True, False]


def test_get_projects_paginated_orm_populates_queried_trust_ids(user_id):
    """Regression: a project with a cohort query should surface the trust ids
    that responded (queried_trust_ids) alongside the count. Earlier loader
    used `func.distinct(QueryResult.trust_id)` next to `query_id` in the SELECT,
    which Postgres rejects — broke the whole projects list when any query
    existed."""
    session = MagicMock(spec=Session)

    project_id = uuid.uuid4()
    query_id = uuid.uuid4()
    trust_a = uuid.uuid4()
    trust_b = uuid.uuid4()

    project = Projects(
        id=project_id,
        name="P",
        description="d",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
    )

    projects_call = MagicMock()
    projects_call.all.return_value = [(project, "Alex Triay")]
    count_call = MagicMock()
    count_call.one_or_none.return_value = 1
    trusts_call = MagicMock()
    trusts_call.all.return_value = []
    queries_call = MagicMock()
    # Tuple shape matches the actual SELECT in _load_latest_queries_for_projects:
    # (Queries.id, project_id, name, query, created, UserProfile.name, queried_trust_ids)
    # `queried_trust_ids` is the persisted dispatched set — drives PerTrustResponse visibility.
    trust_never_responded = uuid.uuid4()
    queries_call.all.return_value = [
        (
            query_id,
            project_id,
            "Q",
            "SELECT 1",
            datetime.utcnow(),
            None,
            [trust_a, trust_b, trust_never_responded],
        )
    ]
    pair_rows_call = MagicMock()
    # (query_id, trust_id, data) — trust_b errored, trust_a succeeded, the
    # never-responded one has no QueryResult row.
    pair_rows_call.all.return_value = [
        (query_id, trust_a, '{"record_count": 7, "data": [], "error": null}'),
        (query_id, trust_b, '{"record_count": 0, "data": [], "error": "OMOP timeout"}'),
    ]
    pending_rows_call = MagicMock()
    # (query_id, trust_id, status) — never-responded trust's task is PENDING.
    from flip_api.domain.schemas.status import TaskStatus

    pending_rows_call.all.return_value = [(query_id, trust_never_responded, TaskStatus.PENDING)]
    stats_call = MagicMock()
    stats_call.all.return_value = []
    stage_audit_call = MagicMock()
    stage_audit_call.all.return_value = []
    user_counts_call = MagicMock()
    user_counts_call.all.return_value = [(project_id, 3)]
    session.exec.side_effect = [
        projects_call,
        count_call,
        trusts_call,
        queries_call,
        pair_rows_call,
        pending_rows_call,
        stats_call,
        stage_audit_call,
        user_counts_call,
    ]

    response = get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    assert len(response.data) == 1
    project_response = response.data[0]
    assert project_response.query is not None
    # queried_trust_ids is the dispatched set — includes the never-responded one.
    assert set(project_response.query.queried_trust_ids) == {trust_a, trust_b, trust_never_responded}
    assert project_response.query.errored_trust_ids == [trust_b]
    assert project_response.query.pending_trust_ids == [trust_never_responded]
    assert project_response.owner_name == "Alex Triay"
    assert project_response.user_count == 3


@patch("flip_api.project_services.get_projects.get_projects_paginated_orm")
@patch("flip_api.project_services.get_projects.has_permissions")
def test_get_projects_endpoint_researcher_filters_by_user_id(
    mock_has_permissions: MagicMock,
    mock_get_projects_paginated_orm: MagicMock,
):
    """A user without CAN_MANAGE_PROJECTS (e.g. a researcher) must have the per-user filter applied."""
    user_id = uuid.uuid4()
    session = MagicMock(spec=Session)
    mock_has_permissions.return_value = False
    mock_get_projects_paginated_orm.return_value = MagicMock(data=[], total_rows=0)

    get_projects_endpoint(paging_details=paging_details, session=session, user_id=user_id)

    mock_has_permissions.assert_called_once_with(user_id, [PermissionRef.CAN_MANAGE_PROJECTS], session)
    _, kwargs = mock_get_projects_paginated_orm.call_args
    assert kwargs["user_id"] == user_id


@patch("flip_api.project_services.get_projects.get_projects_paginated_orm")
@patch("flip_api.project_services.get_projects.has_permissions")
def test_get_projects_endpoint_admin_bypasses_user_filter(
    mock_has_permissions: MagicMock,
    mock_get_projects_paginated_orm: MagicMock,
):
    """A user with CAN_MANAGE_PROJECTS (e.g. an admin) lists every project — user_id=None is passed through."""
    user_id = uuid.uuid4()
    session = MagicMock(spec=Session)
    mock_has_permissions.return_value = True
    mock_get_projects_paginated_orm.return_value = MagicMock(data=[], total_rows=0)

    get_projects_endpoint(paging_details=paging_details, session=session, user_id=user_id)

    _, kwargs = mock_get_projects_paginated_orm.call_args
    assert kwargs["user_id"] is None


@patch("flip_api.project_services.get_projects.get_projects_paginated_orm")
@patch("flip_api.project_services.get_projects.has_permissions")
def test_get_projects_endpoint_500_when_paginated_orm_raises(
    mock_has_permissions: MagicMock,
    mock_get_projects_paginated_orm: MagicMock,
):
    """A bare exception inside the ORM helper must be translated to a sanitised
    HTTP 500 — re-raising the raw SQLAlchemyError would leak DB internals to the
    response body.
    """
    from fastapi import HTTPException

    session = MagicMock(spec=Session)
    mock_has_permissions.return_value = True
    mock_get_projects_paginated_orm.side_effect = RuntimeError("db connection dropped")

    with pytest.raises(HTTPException) as exc_info:
        get_projects_endpoint(paging_details=paging_details, session=session, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 500
    assert exc_info.value.detail == "Error occurred while fetching projects."


@pytest.mark.parametrize(
    ("stats_rows", "expected"),
    [
        # Happy path: a well-formed QueryStats.stats row populates total_cohort.
        pytest.param([(QUERY_ID, '{"TotalCount": 42}')], 42, id="well-formed"),
        # A count that will not coerce is skipped like malformed JSON, not raised from the list.
        pytest.param([(QUERY_ID, '{"record_count": "many"}')], 0, id="uncoercible-count"),
        # Malformed JSON, an empty stats string and a None query_id (skipped by the guard) must not abort
        # the load — log + continue, the project still surfaces with totalCohort=0.
        pytest.param(
            [(QUERY_ID, "not-a-json-blob"), (QUERY_ID, ""), (None, '{"record_count": 99}')],
            0,
            id="malformed-skipped",
        ),
    ],
)
def test_get_projects_paginated_orm_total_cohort_from_query_stats(user_id, stats_rows, expected):
    """QueryStats.stats feeds total_cohort; unparsable rows are skipped rather than failing the list."""
    session = MagicMock(spec=Session)
    project = Projects(
        id=PROJECT_ID,
        name="P",
        description="d",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
    )
    session.exec.side_effect = [
        _rows([(project, "Owner")]),
        MagicMock(one_or_none=MagicMock(return_value=1)),  # count
        _rows([]),  # trusts
        _rows([(QUERY_ID, PROJECT_ID, "Q", "SELECT 1", datetime.utcnow(), None, [])]),  # queries
        _rows([]),  # pair rows
        _rows([]),  # pending rows
        _rows(stats_rows),
        _rows([]),  # stage audit
        _rows([]),  # user counts
    ]

    response = get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    assert len(response.data) == 1
    assert response.data[0].query is not None
    assert response.data[0].query.total_cohort == expected


def test_get_projects_paginated_orm_total_subjects_from_query_stats(user_id):
    """The patient total travels beside the row total (FLIP#2582)."""
    session = MagicMock(spec=Session)
    project = Projects(
        id=PROJECT_ID,
        name="P",
        description="d",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
    )
    session.exec.side_effect = [
        _rows([(project, "Owner")]),
        MagicMock(one_or_none=MagicMock(return_value=1)),  # count
        _rows([]),  # trusts
        _rows([(QUERY_ID, PROJECT_ID, "Q", "SELECT 1", datetime.utcnow(), None, [])]),  # queries
        _rows([]),  # pair rows
        _rows([]),  # pending rows
        _rows([(QUERY_ID, '{"record_count": 36, "subject_count": 12}')]),
        _rows([]),  # stage audit
        _rows([]),  # user counts
    ]

    response = get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    query = response.data[0].query
    assert query is not None
    assert (query.total_cohort, query.total_subjects) == (36, 12)


def test_get_projects_paginated_orm_applies_search_and_owner_filters(user_id):
    """When a search string and an owner filter are provided, the corresponding
    where-conditions are appended to the base query.

    Asserted by inspecting the assembled WHERE clause text — searching the
    compiled SQL is fragile against minor SQLAlchemy version changes, so we
    just compile to a string and check for the expected substrings.
    """
    session = MagicMock(spec=Session)
    session.exec.return_value.all.return_value = []
    session.exec.return_value.one_or_none.return_value = None

    search_paging = paging_params(search="cancer")
    owner_filter = FilterInfo(owner=user_id)

    get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=search_paging,
        filter_details=owner_filter,
    )

    # The first `exec()` is the projects SELECT — render to a string and assert
    # the search + owner-filter predicates are present. We compile without
    # `literal_binds` because the UUID type renderer doesn't support it; the
    # column-name substrings are enough to confirm both predicates were appended.
    first_stmt = session.exec.call_args_list[0].args[0]
    compiled = str(first_stmt.compile()).lower()
    assert "lower" in compiled
    assert "like" in compiled
    assert "owner_id" in compiled


def test_get_projects_paginated_orm_picks_latest_audit_per_project(user_id):
    """`_load_latest_audit_at_per_project` reads STAGE-action audit rows ordered
    desc and keeps the first row per project — verifies the dedup in the
    helper's loop.
    """
    session = MagicMock(spec=Session)

    project_id = uuid.uuid4()
    older = datetime(2026, 1, 1, 9, 0, 0)
    newer = datetime(2026, 5, 1, 9, 0, 0)
    project = Projects(
        id=project_id,
        name="P",
        description="d",
        owner_id=user_id,
        status=ProjectStatus.APPROVED,
        creation_timestamp=datetime.utcnow(),
    )

    projects_call = MagicMock(all=MagicMock(return_value=[(project, None)]))
    count_call = MagicMock(one_or_none=MagicMock(return_value=1))
    trusts_call = MagicMock(all=MagicMock(return_value=[]))
    queries_call = MagicMock(all=MagicMock(return_value=[]))
    # Rows arrive sorted desc by audit_date — the helper's "in latest" check
    # must keep only the first (newer) one, plus a None row is dropped.
    stage_audit_call = MagicMock(
        all=MagicMock(
            return_value=[
                (project_id, newer),
                (project_id, older),
                (None, datetime.utcnow()),
            ]
        )
    )
    user_counts_call = MagicMock(all=MagicMock(return_value=[]))
    session.exec.side_effect = [
        projects_call,
        count_call,
        trusts_call,
        queries_call,
        stage_audit_call,
        user_counts_call,
    ]

    response = get_projects_paginated_orm(
        session=session,
        user_id=user_id,
        paging_details=paging_details,
        filter_details=FilterInfo(),
    )

    assert len(response.data) == 1
    # `Z`-suffixed so the browser parses the naive UTC audit_date as UTC, matching creation_timestamp.
    assert response.data[0].staged_at == newer.isoformat(timespec="milliseconds") + "Z"
    assert response.data[0].staged_at.endswith("Z")


def test_get_projects_paginated_orm_applies_project_type_filter(user_id):
    """FLIP#1071: ``projectType`` narrows the WHERE clause on ``has_imaging`` — with the right polarity.

    Asserted against the condition the code builds rather than the compiled SQL text: the rendering of
    ``.is_(True)`` belongs to SQLAlchemy and the dialect, so matching on it fails the build when neither
    the filter nor its polarity has changed. ``test_project_db_flow`` proves the rows this selects.
    """
    session = MagicMock(spec=Session)
    session.exec.return_value.all.return_value = []
    session.exec.return_value.one_or_none.return_value = None

    def conditions_for(project_type: str | None) -> list:
        session.exec.reset_mock()
        get_projects_paginated_orm(
            session=session,
            user_id=user_id,
            paging_details=paging_details,
            filter_details=FilterInfo(project_type=ProjectType(project_type) if project_type else None),
        )
        where = session.exec.call_args_list[0].args[0].whereclause
        return list(getattr(where, "clauses", [where]))

    def selects_on_has_imaging(project_type: str | None, expected: bool) -> bool:
        wanted = col(Projects.has_imaging).is_(expected)
        return any(condition.compare(wanted) for condition in conditions_for(project_type))

    assert selects_on_has_imaging("omop_only", False)
    assert selects_on_has_imaging("imaging", True)
    # No projectType filter: neither polarity is constrained.
    assert not selects_on_has_imaging(None, True)
    assert not selects_on_has_imaging(None, False)


@pytest.fixture
def projects_client():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[verify_token] = uuid.uuid4
    app.dependency_overrides[get_session] = lambda: MagicMock(spec=Session)
    return TestClient(app)


@patch("flip_api.project_services.get_projects.get_projects_paginated_orm")
@patch("flip_api.project_services.get_projects.has_permissions", return_value=False)
def test_get_projects_route_reads_the_query_params_the_ui_sends(
    mock_has_permissions: MagicMock, mock_get_projects_paginated_orm: MagicMock, projects_client: TestClient
):
    """The UI's `owner` and `projectType` reach the filter; a misspelt alias would drop it silently."""
    owner = uuid.uuid4()
    mock_get_projects_paginated_orm.return_value = MagicMock(data=[], total_rows=0)

    response = projects_client.get(
        "/projects", params={"owner": str(owner), "projectType": "omop_only", "pageSize": 5, "search": "ct"}
    )

    assert response.status_code == 200
    _, kwargs = mock_get_projects_paginated_orm.call_args
    assert kwargs["filter_details"] == FilterInfo(owner=owner, project_type=ProjectType.OMOP_ONLY)
    assert kwargs["paging_details"].page_size == 5
    assert kwargs["paging_details"].search_str == "ct"


@pytest.mark.parametrize("params", [{"projectType": "bogus"}, {"owner": "not-a-uuid"}, {"pageSize": 0}])
@patch("flip_api.project_services.get_projects.get_projects_paginated_orm")
def test_get_projects_route_refuses_a_malformed_filter(
    mock_get_projects_paginated_orm: MagicMock, params: dict, projects_client: TestClient
):
    """A bad filter is a 422, never a silent fall-back to the unfiltered list."""
    assert projects_client.get("/projects", params=params).status_code == 422
    mock_get_projects_paginated_orm.assert_not_called()
