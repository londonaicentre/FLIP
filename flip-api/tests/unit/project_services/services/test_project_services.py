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

from datetime import datetime
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from psycopg2 import DatabaseError

from flip_api.db.models.main_models import (
    Projects,
    ProjectTrustIntersect,
    Queries,
    QueryStats,
    Trust,
    XNATProjectStatus,
)
from flip_api.domain.interfaces.project import (
    IApprovedTrust,
    IProjectApproval,
    IProjectDetails,
    IProjectQuery,
    IProjectResponse,
    IReimportQuery,
)
from flip_api.domain.schemas.actions import ProjectAuditAction
from flip_api.domain.schemas.projects import ProjectDetails
from flip_api.domain.schemas.status import (
    DecisionMaker,
    ProjectStatus,
    TaskStatus,
    TrustApprovalStatus,
    XNATImageStatus,
)
from flip_api.project_services.services.project_services import (
    InvalidTrustDecisionsError,
    ProjectNotStagedError,
    cohort_totals_from_stats,
    create_project,
    delete_project,
    edit_project_service,
    get_approved_trusts_for_project,
    get_project,
    get_project_models_service,
    get_project_query,
    get_reimport_queries_service,
    get_trusts_approval_status_for_project,
    get_users_with_access,
    record_trust_decisions,
    stage_project_service,
    unstage_project_service,
    update_project_status,
)
from flip_api.utils.paging_utils import paging_params
from flip_api.utils.project_manager import get_project_by_id

MOCK_SERVICE_PATH = "flip_api.project_services.services.project_services"


@pytest.fixture
def sample_project_id() -> UUID:
    return uuid4()


@pytest.fixture
def sample_user_ids() -> list[UUID]:
    return [uuid4(), uuid4(), uuid4()]  # Sample user IDs as UUIDs


@pytest.fixture
def sample_project() -> Projects:
    return Projects(
        id=uuid4(),
        name="Test Project",
        description="Test Description",
        owner_id=uuid4(),
        status=ProjectStatus.UNSTAGED,
        creation_timestamp=datetime.utcnow(),
        deleted=False,
    )


@pytest.fixture
def sample_trust_ids() -> list[UUID]:
    return [uuid4(), uuid4(), uuid4()]


@pytest.fixture
def sample_iproject_details() -> IProjectDetails:
    return IProjectDetails(
        name="Updated Project",
        description="Updated Description",
        users=[uuid4(), uuid4(), uuid4()],  # Sample user IDs as UUIDs,
    )


class TestCreateProject:
    def test_create_project_success(self, mock_db_session: MagicMock, sample_user_ids: list[UUID]):
        payload = ProjectDetails(name="New Project", description="Project Description", users=sample_user_ids)
        current_user_id = uuid4()

        with patch(f"{MOCK_SERVICE_PATH}.update_project_user_access") as mock_update_access:
            mock_db_session.flush.return_value = None
            mock_db_session.commit.return_value = None

            result = create_project(payload, current_user_id, mock_db_session)

            assert isinstance(result, UUID)
            mock_db_session.add.assert_called()
            mock_db_session.flush.assert_called()
            mock_db_session.commit.assert_called()
            mock_update_access.assert_called_once()


class TestDeleteProject:
    def test_delete_project_success(self, mock_db_session: MagicMock, sample_project: Projects):
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project

        with (
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
            patch(f"{MOCK_SERVICE_PATH}.delete_models") as mock_delete_models,
        ):
            mock_delete_models.return_value = 2

            delete_project(project_id, current_user_id, mock_db_session)

            assert sample_project.deleted is True
            mock_db_session.add.assert_called_with(sample_project)
            mock_db_session.flush.assert_called_once()
            mock_audit.assert_called_once_with(
                project_id=project_id,
                action=ProjectAuditAction.DELETE,
                user_id=current_user_id,
                session=mock_db_session,
            )
            mock_delete_models.assert_called_once()

    def test_delete_project_not_found(self, mock_db_session: MagicMock):
        project_id = uuid4()
        current_user_id = uuid4()

        mock_db_session.get.return_value = None

        # The service's own not-found ValueError is swallowed by its catch-all and surfaces as a
        # generic 500 — the message is logged, not returned. The router pre-checks the project
        # before calling in, so this branch is not what a client sees for a missing project.
        with pytest.raises(HTTPException) as exc_info:
            delete_project(project_id, current_user_id, mock_db_session)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Internal server error"

    def test_delete_project_already_deleted(self, mock_db_session: MagicMock, sample_project: Projects):
        sample_project.deleted = True
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project

        delete_project(project_id, current_user_id, mock_db_session)

        # Should return early without further processing
        mock_db_session.flush.assert_not_called()

    def test_delete_project_exception_handling(self, mock_db_session: MagicMock):
        project_id = uuid4()
        current_user_id = uuid4()

        mock_db_session.get.side_effect = DatabaseError("Database error")

        with pytest.raises(HTTPException) as exc_info:
            delete_project(project_id, current_user_id, mock_db_session)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Internal server error"
        assert "Database error" not in exc_info.value.detail
        mock_db_session.rollback.assert_called_once()


class TestEditProjectService:
    def test_edit_project_service_success(
        self, mock_db_session: MagicMock, sample_project: Projects, sample_iproject_details: IProjectDetails
    ):
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project
        mock_db_session.exec.return_value.all.return_value = []

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_user_access") as mock_update_access,
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
        ):
            edit_project_service(project_id, sample_iproject_details, current_user_id, mock_db_session)

            assert sample_project.name == sample_iproject_details.name
            assert sample_project.description == sample_iproject_details.description
            mock_db_session.add.assert_called_with(sample_project)
            mock_db_session.flush.assert_called_once()
            mock_update_access.assert_called_once()
            mock_audit.assert_called_once_with(
                project_id=project_id,
                action=ProjectAuditAction.EDIT,
                user_id=current_user_id,
                session=mock_db_session,
            )

    @pytest.mark.parametrize("found", [False, True], ids=["missing", "deleted"])
    def test_edit_project_service_missing_or_deleted(
        self, found: bool, mock_db_session: MagicMock, sample_project: Projects
    ):
        sample_project.deleted = True
        payload = IProjectDetails(name="Test", description="Test", users=[])

        mock_db_session.get.return_value = sample_project if found else None

        # As for delete: the service's not-found ValueError surfaces as a generic 500 (logged, not
        # returned); the router 404s a missing or deleted project before calling in.
        with pytest.raises(HTTPException) as exc_info:
            edit_project_service(sample_project.id, payload, uuid4(), mock_db_session)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Internal server error"

    def test_edit_project_service_exception_handling(self, mock_db_session: MagicMock):
        project_id = uuid4()
        current_user_id = uuid4()
        payload = IProjectDetails(name="Test", description="Test", users=[])

        mock_db_session.get.side_effect = DatabaseError("Database error")

        with pytest.raises(HTTPException) as exc_info:
            edit_project_service(project_id, payload, current_user_id, mock_db_session)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Internal server error"
        assert "Database error" not in exc_info.value.detail
        mock_db_session.rollback.assert_called_once()


def _pending_intersects(project_id: UUID, trust_ids: list[UUID]) -> list[ProjectTrustIntersect]:
    return [ProjectTrustIntersect(project_id=project_id, trust_id=trust_id) for trust_id in trust_ids]


def _exec_results(project: Projects | None, intersects=(), latest_query=None, orphans=()) -> list[MagicMock]:
    """Mocked ``db.exec`` results in call order: locked project, its intersects, latest query, its PENDING tasks."""
    project_exec = MagicMock()
    project_exec.first.return_value = project
    intersects_exec = MagicMock()
    intersects_exec.all.return_value = list(intersects)
    latest_query_exec = MagicMock()
    latest_query_exec.first.return_value = latest_query
    orphan_exec = MagicMock()
    orphan_exec.all.return_value = list(orphans)
    return [project_exec, intersects_exec, latest_query_exec, orphan_exec]


class TestRecordTrustDecisions:
    """Mocked-session coverage of the control flow; SQL behaviour and the lock are in test_project_db_flow.py."""

    @pytest.fixture
    def staged_project(self, sample_project: Projects) -> Projects:
        sample_project.status = ProjectStatus.STAGED
        return sample_project

    def test_approving_every_trust_approves_the_project(
        self, mock_db_session: MagicMock, staged_project: Projects, sample_trust_ids: list[UUID]
    ):
        project_approval = IProjectApproval(project_id=staged_project.id, trust_ids=sample_trust_ids)
        user_id = uuid4()
        intersects = _pending_intersects(staged_project.id, sample_trust_ids)
        mock_db_session.exec.side_effect = _exec_results(staged_project, intersects)

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_status") as mock_update_status,
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
        ):
            outcome = record_trust_decisions(mock_db_session, project_approval, user_id)

        assert outcome.project_status == ProjectStatus.APPROVED
        assert sorted(outcome.activated_trust_ids) == sorted(sample_trust_ids)
        assert {row.status for row in intersects} == {TrustApprovalStatus.APPROVED}
        assert {row.decided_by for row in intersects} == {user_id}
        mock_update_status.assert_called_once_with(
            project_id=staged_project.id, new_status=ProjectStatus.APPROVED, session=mock_db_session
        )
        per_trust = [call.kwargs["trust_id"] for call in mock_audit.call_args_list if "trust_id" in call.kwargs]
        assert sorted(per_trust) == sorted(sample_trust_ids)
        mock_audit.assert_any_call(
            project_id=staged_project.id,
            action=ProjectAuditAction.APPROVE,
            user_id=user_id,
            session=mock_db_session,
        )
        mock_db_session.commit.assert_called_once()

    def test_every_trust_declined_keeps_the_project_staged(
        self, mock_db_session: MagicMock, staged_project: Projects, sample_trust_ids: list[UUID]
    ):
        project_approval = IProjectApproval(
            project_id=staged_project.id, trust_ids=[], declined_trust_ids=sample_trust_ids
        )
        intersects = _pending_intersects(staged_project.id, sample_trust_ids)
        mock_db_session.exec.side_effect = _exec_results(staged_project, intersects)

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_status") as mock_update_status,
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
        ):
            outcome = record_trust_decisions(mock_db_session, project_approval, uuid4())

        assert (outcome.project_status, outcome.activated_trust_ids) == (ProjectStatus.STAGED, [])
        assert {row.status for row in intersects} == {TrustApprovalStatus.DECLINED}
        mock_update_status.assert_not_called()
        assert {call.kwargs["action"] for call in mock_audit.call_args_list} == {ProjectAuditAction.DECLINE_TRUST}
        mock_db_session.commit.assert_called_once()

    def test_project_not_found(self, mock_db_session: MagicMock, sample_trust_ids: list[UUID]):
        project_approval = IProjectApproval(project_id=uuid4(), trust_ids=sample_trust_ids)
        mock_db_session.exec.side_effect = _exec_results(None)

        with pytest.raises(ValueError, match="does not exist"):
            record_trust_decisions(mock_db_session, project_approval, uuid4())

    def test_unstaged_project_writes_nothing(
        self, mock_db_session: MagicMock, sample_project: Projects, sample_trust_ids: list[UUID]
    ):
        """An approved project still takes decisions from its pending trusts (FLIP#1258); an unstaged one takes none."""
        sample_project.status = ProjectStatus.UNSTAGED
        project_approval = IProjectApproval(project_id=sample_project.id, trust_ids=sample_trust_ids)
        mock_db_session.exec.side_effect = _exec_results(sample_project)

        with pytest.raises(ProjectNotStagedError):
            record_trust_decisions(mock_db_session, project_approval, uuid4())

        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    def test_trust_not_staged_for_the_project_writes_nothing(
        self, mock_db_session: MagicMock, staged_project: Projects, sample_trust_ids: list[UUID]
    ):
        project_approval = IProjectApproval(project_id=staged_project.id, trust_ids=sample_trust_ids)
        mock_db_session.exec.side_effect = _exec_results(
            staged_project, _pending_intersects(staged_project.id, sample_trust_ids[:1])
        )

        with (
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
            pytest.raises(InvalidTrustDecisionsError, match=str(sample_trust_ids[1])),
        ):
            record_trust_decisions(mock_db_session, project_approval, uuid4())

        mock_audit.assert_not_called()
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    def test_trust_both_approved_and_declined_writes_nothing(
        self, mock_db_session: MagicMock, staged_project: Projects, sample_trust_ids: list[UUID]
    ):
        project_approval = IProjectApproval(
            project_id=staged_project.id, trust_ids=sample_trust_ids, declined_trust_ids=sample_trust_ids[:1]
        )
        mock_db_session.exec.side_effect = _exec_results(
            staged_project, _pending_intersects(staged_project.id, sample_trust_ids)
        )

        with pytest.raises(InvalidTrustDecisionsError, match="both approved and declined"):
            record_trust_decisions(mock_db_session, project_approval, uuid4())

        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()

    def test_approval_cancels_orphan_pending_tasks(
        self, mock_db_session: MagicMock, staged_project: Projects, sample_trust_ids: list[UUID]
    ):
        """Approval closes the cohort-query stage: a query task no trust has picked up yet is cancelled, so it
        is not run on the next poll."""
        project_approval = IProjectApproval(project_id=staged_project.id, trust_ids=sample_trust_ids)
        orphan_a = MagicMock(status=TaskStatus.PENDING)
        orphan_b = MagicMock(status=TaskStatus.PENDING)
        mock_db_session.exec.side_effect = _exec_results(
            staged_project,
            _pending_intersects(staged_project.id, sample_trust_ids),
            latest_query=MagicMock(id=uuid4()),
            orphans=[orphan_a, orphan_b],
        )

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_status"),
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action"),
        ):
            outcome = record_trust_decisions(mock_db_session, project_approval, uuid4())

        assert outcome.project_status == ProjectStatus.APPROVED
        assert orphan_a.status == TaskStatus.CANCELLED
        assert orphan_b.status == TaskStatus.CANCELLED
        assert orphan_a.updated_at is not None
        assert orphan_b.updated_at is not None


class TestStageProjectService:
    def test_stage_project_service_success(
        self, mock_db_session: MagicMock, sample_project: Projects, sample_trust_ids: list[UUID]
    ):
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project

        with patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit:
            stage_project_service(project_id, sample_trust_ids, current_user_id, mock_db_session)

            mock_db_session.execute.assert_called()  # For delete statement
            mock_db_session.add_all.assert_called()
            mock_db_session.flush.assert_called()
            mock_audit.assert_called_once_with(
                project_id=project_id,
                action=ProjectAuditAction.STAGE,
                user_id=current_user_id,
                session=mock_db_session,
            )

    def test_stage_project_service_not_found(self, mock_db_session: MagicMock, sample_trust_ids: list[UUID]):
        project_id = uuid4()
        current_user_id = uuid4()

        mock_db_session.get.return_value = None

        with pytest.raises(ValueError, match="does not exist"):
            stage_project_service(project_id, sample_trust_ids, current_user_id, mock_db_session)

    def test_stage_project_service_empty_trust_ids(self, mock_db_session: MagicMock, sample_project: Projects):
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project

        stage_project_service(project_id, [], current_user_id, mock_db_session)

        mock_db_session.add_all.assert_not_called()


class TestUnstageProjectService:
    def test_unstage_project_service_success(self, mock_db_session: MagicMock, sample_project: Projects):
        project_id = sample_project.id
        current_user_id = uuid4()

        mock_db_session.get.return_value = sample_project
        mock_result = MagicMock()
        mock_result.count = 1
        mock_db_session.execute.return_value = mock_result

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_status") as mock_update_status,
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
        ):
            unstage_project_service(project_id, current_user_id, mock_db_session)

            mock_db_session.execute.assert_called()
            mock_update_status.assert_called_once_with(
                project_id=project_id,
                new_status=ProjectStatus.UNSTAGED,
                session=mock_db_session,
            )
            mock_audit.assert_called_once_with(
                project_id=project_id,
                action=ProjectAuditAction.UNSTAGE,
                user_id=current_user_id,
                session=mock_db_session,
            )

    def test_unstage_project_service_not_found(self, mock_db_session: MagicMock):
        project_id = uuid4()
        current_user_id = uuid4()

        mock_db_session.get.return_value = None

        with pytest.raises(ValueError, match="does not exist"):
            unstage_project_service(project_id, current_user_id, mock_db_session)


class TestGetProjectQuery:
    def test_returns_query_when_no_trusts_have_responded(self):
        """An empty queried_trust_ids should still return the query — the
        helper is only filtering out half-formed records (no id), not gating
        on trust responses."""
        query = IProjectQuery(id=uuid4(), name="Q", query="SELECT *", queried_trust_ids=[], total_cohort=0)
        project = MagicMock(spec=IProjectResponse)
        project.query = query

        result = get_project_query(project)

        assert result is query

    def test_returns_query_when_trusts_have_responded(self):
        query = IProjectQuery(
            id=uuid4(), name="Q", query="SELECT *", queried_trust_ids=[uuid4(), uuid4(), uuid4()], total_cohort=100
        )
        project = MagicMock(spec=IProjectResponse)
        project.query = query

        result = get_project_query(project)

        assert result is query

    def test_returns_none_when_no_query(self):
        project = MagicMock(spec=IProjectResponse)
        project.query = None

        result = get_project_query(project)

        assert result is None


class TestGetApprovedTrustsForProject:
    def test_get_approved_trusts_for_project_success(self, mock_db_session: MagicMock):
        project_id = uuid4()
        mock_results = [
            (uuid4(), "Trust 1"),
            (uuid4(), "Trust 2"),
        ]

        mock_db_session.exec.return_value.all.return_value = mock_results

        result = get_approved_trusts_for_project(project_id, mock_db_session)

        assert len(result) == 2
        assert all(isinstance(trust, Trust) for trust in result)

    def test_get_approved_trusts_for_project_empty(self, mock_db_session: MagicMock):
        project_id = uuid4()

        mock_db_session.exec.return_value.all.return_value = []

        result = get_approved_trusts_for_project(project_id, mock_db_session)

        assert result == []


class TestGetTrustsApprovalStatusForProject:
    def test_get_trusts_approval_status_unpacks_each_decision(self, mock_db_session: MagicMock):
        project_id = uuid4()
        trust_a, trust_b, trust_c = uuid4(), uuid4(), uuid4()
        decider = uuid4()
        decided_at_a = datetime(2026, 3, 19, 10, 30, 0)
        mock_results = [
            # Joined-and-grouped by project_id; first column is project_id.
            (project_id, trust_a, "Trust A", "TA", TrustApprovalStatus.APPROVED, decider, "Ada", decided_at_a, "SITE"),
            # An approval predating FLIP#1318 has a date but no decider.
            (project_id, trust_b, "Trust B", "TB", TrustApprovalStatus.APPROVED, None, None, decided_at_a, "HUB"),
            # `code` may be None on legacy rows; a PENDING trust has no decider or date.
            (project_id, trust_c, "Trust C", None, TrustApprovalStatus.PENDING, None, None, None, None),
        ]

        mock_db_session.exec.return_value.all.return_value = mock_results

        with patch(
            "flip_api.project_services.services.project_services.trusts_with_admin", return_value={trust_a}
        ) as mock_trusts_with_admin:
            result = get_trusts_approval_status_for_project(project_id, mock_db_session)

        # Which trusts decide for themselves is asked once, for every trust on the page (FLIP#1258).
        mock_trusts_with_admin.assert_called_once_with({trust_a, trust_b, trust_c}, mock_db_session)
        assert [(t.has_trust_admin, t.decided_as) for t in result] == [
            (True, DecisionMaker.SITE),
            (False, DecisionMaker.HUB),
            (False, None),
        ]

        assert len(result) == 3
        assert all(isinstance(t, IApprovedTrust) for t in result)
        assert (result[0].id, result[0].name, result[0].code, result[0].status) == (
            trust_a,
            "Trust A",
            "TA",
            TrustApprovalStatus.APPROVED,
        )
        assert (result[0].decided_by, result[0].decided_by_name) == (decider, "Ada")
        # `Z` suffix: the column is naive UTC, and a bare ISO string would be read as local time by the browser.
        assert result[0].decided_at == "2026-03-19T10:30:00.000Z"
        assert (result[1].decided_by, result[1].decided_by_name) == (None, None)
        assert result[1].decided_at == "2026-03-19T10:30:00.000Z"
        assert (result[2].code, result[2].status, result[2].decided_at) == (None, TrustApprovalStatus.PENDING, None)

    def test_get_trusts_approval_status_empty(self, mock_db_session: MagicMock):
        project_id = uuid4()

        mock_db_session.exec.return_value.all.return_value = []

        result = get_trusts_approval_status_for_project(project_id, mock_db_session)

        assert result == []


class TestGetProjectModelsService:
    def test_get_project_models_service_with_search(self, mock_db_session: MagicMock):
        project_id = uuid4()

        # The function makes two `exec` calls in order: count_stmt then query_stmt.
        count_result = MagicMock()
        count_result.first.return_value = 0
        query_result = MagicMock()
        query_result.all.return_value = []
        mock_db_session.exec.side_effect = [count_result, query_result]

        models = get_project_models_service(project_id, mock_db_session)

        assert models.data == []
        assert models.total_rows == 0
        assert mock_db_session.exec.call_count == 2

    def test_no_paging_returns_every_model(self, mock_db_session: MagicMock):
        """delete_project aborts every model's training through this call, so no paging must mean no LIMIT."""
        mock_db_session.exec.return_value.first.return_value = 0
        mock_db_session.exec.return_value.all.return_value = []

        get_project_models_service(uuid4(), mock_db_session)

        models_stmt = mock_db_session.exec.call_args_list[1].args[0]
        assert models_stmt._limit_clause is None
        assert models_stmt._offset_clause is None

    def test_paging_limits_and_offsets_the_models(self, mock_db_session: MagicMock):
        mock_db_session.exec.return_value.first.return_value = 0
        mock_db_session.exec.return_value.all.return_value = []

        get_project_models_service(uuid4(), mock_db_session, paging_params(page_number=2, page_size=5))

        models_stmt = mock_db_session.exec.call_args_list[1].args[0]
        compiled = models_stmt.compile(compile_kwargs={"literal_binds": True})
        assert "LIMIT 5 OFFSET 5" in str(compiled)


class TestUpdateProjectStatus:
    def test_update_project_status_not_found(self, mock_db_session: MagicMock):
        project_id = uuid4()
        new_status = ProjectStatus.APPROVED

        mock_db_session.get.return_value = None

        with pytest.raises(ValueError, match="not found"):
            update_project_status(project_id, new_status, mock_db_session)

    def test_update_project_status_flush_failure_returns_generic_detail(
        self, mock_db_session: MagicMock, sample_project: Projects
    ):
        mock_db_session.get.return_value = sample_project
        mock_db_session.flush.side_effect = Exception("connection to db-host:5432 refused")

        with pytest.raises(HTTPException) as exc_info:
            update_project_status(sample_project.id, ProjectStatus.APPROVED, mock_db_session)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Internal server error"
        assert "db-host" not in exc_info.value.detail


class TestGetProjectById:
    def test_get_project_by_id_success(self, mock_db_session: MagicMock, sample_project: Projects):
        project_id = sample_project.id

        mock_db_session.get.return_value = sample_project

        result = get_project_by_id(project_id, mock_db_session)

        assert result == sample_project

    def test_get_project_by_id_not_found(self, mock_db_session: MagicMock):
        project_id = uuid4()

        mock_db_session.get.return_value = None

        result = get_project_by_id(project_id, mock_db_session)

        assert result is None

    def test_get_project_by_id_deleted(self, mock_db_session: MagicMock, sample_project: Projects):
        sample_project.deleted = True
        project_id = sample_project.id

        mock_db_session.get.return_value = sample_project

        result = get_project_by_id(project_id, mock_db_session)

        assert result is None


class TestGetReimportQueries:
    def test_successful_query(self):
        mock_session = MagicMock()

        ch_project_id = uuid4()
        trust_id = uuid4()

        query = Queries(
            id=uuid4(),
            name="Test Query",
            query="SELECT *",
            project_id=ch_project_id,
            created=None,
            created_by=uuid4(),
        )
        xnat_project_status = XNATProjectStatus(
            id=uuid4(),
            xnat_project_id=uuid4(),
            project_id=ch_project_id,
            trust_id=trust_id,
            retrieve_image_status=XNATImageStatus.CREATED,
            last_reimport=datetime.utcnow(),
            reimport_count=1,
        )
        trust = Trust(id=trust_id, name="Example Trust", endpoint="https://trust.example.com")

        # Should be a list[tuple[Queries, XNATProjectStatus, Trust]]
        mock_session.exec.return_value.all.return_value = [(query, xnat_project_status, trust)]

        result = get_reimport_queries_service(max_reimport_count=5, session=mock_session)

        assert len(result) == 1
        assert isinstance(result[0], IReimportQuery)
        assert result[0].trust_name == "Example Trust"

    def test_empty_result(self):
        mock_session = MagicMock()
        mock_session.exec.return_value.all.return_value = []

        result = get_reimport_queries_service(max_reimport_count=5, session=mock_session)

        assert result == []

    def test_query_raises_exception(self):
        mock_session = MagicMock()
        mock_session.exec.side_effect = Exception("DB error")

        with pytest.raises(ValueError, match="DB error") as exc_info:
            get_reimport_queries_service(max_reimport_count=5, session=mock_session)

        assert "Error fetching reimport queries: DB error" in str(exc_info.value)


class TestGetProject:
    def test_get_project_success(self, mock_db_session: MagicMock):
        project_id = uuid4()
        query_id = uuid4()

        # Step 1: Mock project
        mock_project = Projects(
            id=project_id,
            name="Project 1",
            owner_id=uuid4(),
            deleted=False,
            description="desc",
            status="UNSTAGED",
        )
        # Step 2: Mock query — queried_trust_ids is the persisted dispatched set.
        trust_ok_1 = uuid4()
        trust_ok_2 = uuid4()
        trust_errored = uuid4()
        mock_query = Queries(
            id=query_id,
            name="Test Query",
            query="SELECT *",
            project_id=project_id,
            created=None,
            created_by=uuid4(),
            queried_trust_ids=[trust_ok_1, trust_ok_2, trust_errored],
        )
        # Step 3: Mock (trust_id, data) pairs — successful + errored — so the
        # loader's queried/errored split is exercised end-to-end.
        result_rows = [
            (trust_ok_1, '{"record_count": 10, "data": [], "error": null}'),
            (trust_ok_2, '{"record_count": 5, "data": [], "error": null}'),
            (trust_errored, '{"record_count": 0, "data": [], "error": "OMOP timeout"}'),
        ]
        # Step 4: Mock stats JSON
        stats_json = '{"TotalCount": 100}'
        mock_stats = QueryStats(id=uuid4(), query_id=query_id, stats=stats_json)

        # Mock chain in order: Projects, Queries ⋈ UserProfile,
        # QueryResult.trust_id+.data, TrustTask (PENDING+CANCELLED), QueryStats.
        trust_pending = uuid4()
        trust_cancelled = uuid4()
        from flip_api.domain.schemas.status import TaskStatus

        mock_db_session.exec.side_effect = [
            MagicMock(first=MagicMock(return_value=mock_project)),  # select(Projects)
            MagicMock(first=MagicMock(return_value=(mock_query, "Alex Triay"))),  # Queries ⋈ UserProfile
            MagicMock(all=MagicMock(return_value=result_rows)),  # select(QueryResult.trust_id, .data)
            MagicMock(
                all=MagicMock(
                    return_value=[
                        (trust_pending, TaskStatus.PENDING),
                        (trust_cancelled, TaskStatus.CANCELLED),
                    ]
                )
            ),  # select(TrustTask.trust_id, .status) PENDING+CANCELLED
            MagicMock(first=MagicMock(return_value=mock_stats)),  # select(QueryStats)
        ]

        result = get_project(project_id, mock_db_session)

        assert isinstance(result, IProjectResponse)
        assert result.id == project_id
        assert isinstance(result.query, IProjectQuery)
        assert result.query.queried_trust_ids == [trust_ok_1, trust_ok_2, trust_errored]
        assert result.query.errored_trust_ids == [trust_errored]
        assert result.query.pending_trust_ids == [trust_pending]
        assert result.query.cancelled_trust_ids == [trust_cancelled]
        assert result.query.total_cohort == 100
        # Stats from before trusts reported patients: the patient total is not known.
        assert result.query.total_subjects is None
        assert result.query.created_by == "Alex Triay"

    def test_get_project_not_found(self, mock_db_session: MagicMock):
        project_id = uuid4()
        mock_db_session.exec.return_value.first.return_value = None

        with pytest.raises(HTTPException) as exc_info:
            get_project(project_id, mock_db_session)

        assert exc_info.value.status_code == 404

    def test_get_project_no_query(self, mock_db_session: MagicMock):
        project_id = uuid4()
        mock_project = Projects(
            id=project_id,
            name="P",
            owner_id=uuid4(),
            deleted=False,
            description="desc",
            status="UNSTAGED",
        )

        mock_db_session.exec.side_effect = [
            MagicMock(first=MagicMock(return_value=mock_project)),  # select(Projects)
            MagicMock(first=MagicMock(return_value=None)),  # Queries ⋈ UserProfile — no row
        ]

        result = get_project(project_id, mock_db_session)

        assert isinstance(result, IProjectResponse)
        assert result.query is None

    def test_get_project_malformed_stats_json(self, mock_db_session: MagicMock):
        project_id = uuid4()
        query_id = uuid4()

        mock_project = Projects(
            id=project_id,
            name="Project X",
            owner_id=uuid4(),
            deleted=False,
            description="desc",
            status="UNSTAGED",
        )
        mock_query = Queries(
            id=query_id,
            name="Query X",
            query="bad sql",
            project_id=project_id,
            created=None,
            created_by=uuid4(),
        )
        mock_stats = QueryStats(id=uuid4(), query_id=query_id, stats="{not-valid-json")

        mock_db_session.exec.side_effect = [
            MagicMock(first=MagicMock(return_value=mock_project)),  # select(Projects)
            MagicMock(first=MagicMock(return_value=(mock_query, None))),  # Queries ⋈ UserProfile
            MagicMock(
                all=MagicMock(
                    return_value=[
                        (uuid4(), '{"record_count": 1, "data": [], "error": null}'),
                        (uuid4(), '{"record_count": 2, "data": [], "error": null}'),
                    ]
                )
            ),  # select(QueryResult.trust_id, .data)
            MagicMock(all=MagicMock(return_value=[])),  # select(TrustTask.trust_id, .status) PENDING+CANCELLED
            MagicMock(first=MagicMock(return_value=mock_stats)),  # select(QueryStats)
        ]

        result = get_project(project_id, mock_db_session)
        assert result.query is not None
        assert result.query.total_cohort == 0  # fallback due to parse failure


class TestGetUsersWithAccess:
    def test_get_users_with_access_success(self, mock_db_session: MagicMock):
        project_id = uuid4()
        user_ids = [uuid4(), uuid4()]

        mock_db_session.exec.return_value.all.return_value = user_ids

        result = get_users_with_access(project_id, mock_db_session)

        assert len(result) == 2
        assert all(isinstance(uid, UUID) for uid in result)

    def test_get_users_with_access_empty(self, mock_db_session: MagicMock):
        project_id = uuid4()

        mock_db_session.exec.return_value.all.return_value = []

        result = get_users_with_access(project_id, mock_db_session)

        assert result == []


# Helpers introduced by the connection-status PR — _classify_responded_trust_ids,
# update_project_user_access, plus warn paths in get_project_models_service /
# unstage_project_service.


class TestClassifyRespondedTrustIds:
    """One pass over QueryResult rows splits responded trusts into errored vs empty.

    A row whose `data` JSON fails to parse is treated as errored — better to surface the
    trust as red than silently swallow a corrupt response, which would let staging include
    a trust whose results we never validated. A non-errored trust with `record_count == 0`
    (a genuine zero or a privacy-suppressed count, #519) is empty: responded but with no
    usable cohort, so excluded from staging eligibility. `errored` and `empty` are disjoint.
    """

    def test_marks_malformed_json_as_errored(self):
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids([(tid, "not-a-json-blob")], query_id=uuid4())

        assert responded == [tid]
        assert errored == [tid]
        assert empty == []

    def test_explicit_error_field_marks_trust_as_errored(self):
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        # An errored row is never double-flagged as empty even though its count is 0.
        responded, errored, empty = _classify_responded_trust_ids(
            [(tid, '{"record_count": 0, "error": "OMOP timeout"}')], query_id=uuid4()
        )

        assert responded == [tid]
        assert errored == [tid]
        assert empty == []

    def test_success_payload_is_neither_errored_nor_empty(self):
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids(
            [(tid, '{"record_count": 7, "error": null}')], query_id=uuid4()
        )

        assert responded == [tid]
        assert errored == []
        assert empty == []

    def test_zero_record_count_is_flagged_empty(self):
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids(
            [(tid, '{"record_count": 0, "error": null}')], query_id=uuid4()
        )

        assert responded == [tid]
        assert errored == []
        assert empty == [tid]

    def test_suppressed_count_is_flagged_empty(self):
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids(
            [(tid, '{"record_count": 0, "suppressed": true, "error": null}')], query_id=uuid4()
        )

        assert responded == [tid]
        assert errored == []
        assert empty == [tid]

    def test_mixed_batch_partitions_in_one_pass_preserving_order(self):
        # Every distinct trust is "responded"; errored/empty are disjoint subsets in row order.
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        ok, err, zero = uuid4(), uuid4(), uuid4()
        responded, errored, empty = _classify_responded_trust_ids(
            [
                (ok, '{"record_count": 7}'),
                (err, '{"record_count": 0, "error": "OMOP timeout"}'),
                (None, '{"record_count": 0}'),  # no trust id — skipped entirely
                (zero, '{"record_count": 0}'),
            ],
            query_id=uuid4(),
        )

        assert responded == [ok, err, zero]
        assert errored == [err]
        assert empty == [zero]

    def test_missing_record_count_is_flagged_empty(self):
        # A responded, non-errored row with no record_count defaults to 0 → empty (no
        # usable cohort) — the safe back-compat reading for pre-upgrade rows.
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids([(tid, '{"error": null}')], query_id=uuid4())

        assert responded == [tid]
        assert errored == []
        assert empty == [tid]

    def test_uncoercible_record_count_is_errored(self):
        # A record_count that won't coerce to an int is treated like a malformed payload —
        # errored, not an unhandled 500 on the read path (#519 review).
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids(
            [(tid, '{"record_count": "not-a-number"}')], query_id=uuid4()
        )

        assert responded == [tid]
        assert errored == [tid]
        assert empty == []

    @pytest.mark.parametrize("blob", ["null", "[]", "true"])
    def test_non_dict_json_is_errored(self, blob: str):
        # Valid JSON that isn't an object (null/list/scalar) is treated like a malformed
        # payload — errored, not an AttributeError on data.get() that would 500 the read.
        from flip_api.project_services.services.project_services import _classify_responded_trust_ids

        tid = uuid4()
        responded, errored, empty = _classify_responded_trust_ids([(tid, blob)], query_id=uuid4())

        assert responded == [tid]
        assert errored == [tid]
        assert empty == []


class TestUpdateProjectUserAccess:
    """Persists one `ProjectUserAccess` row per user id in a single commit.

    The endpoint that calls this (`approve_project` and friends) already
    guarantees the project exists, so there's no existence check here.
    """

    def test_persists_one_access_row_per_user(self, mock_db_session: MagicMock):
        from flip_api.db.models.main_models import ProjectUserAccess
        from flip_api.project_services.services.project_services import update_project_user_access

        project_id = uuid4()
        user_ids = [uuid4(), uuid4(), uuid4()]

        update_project_user_access(project_id, user_ids, mock_db_session)

        mock_db_session.add_all.assert_called_once()
        added = mock_db_session.add_all.call_args.args[0]
        assert len(added) == 3
        assert all(isinstance(entry, ProjectUserAccess) for entry in added)
        assert {entry.user_id for entry in added} == set(user_ids)
        mock_db_session.commit.assert_called_once()

    def test_empty_user_list_still_persists_an_empty_batch(self, mock_db_session: MagicMock):
        """An empty list isn't an error — clearing then re-applying is a
        legitimate code path (e.g. project owner removes all collaborators).
        """
        from flip_api.project_services.services.project_services import update_project_user_access

        update_project_user_access(uuid4(), [], mock_db_session)

        mock_db_session.add_all.assert_called_once_with([])
        mock_db_session.commit.assert_called_once()


def test_get_trusts_approval_status_for_projects_returns_empty_for_empty_input():
    """`get_trusts_approval_status_for_projects` short-circuits on empty input
    without issuing a SQL query — paginated callers can pass `[]` when their
    page is empty without paying for a wasted round-trip.
    """
    from unittest.mock import MagicMock

    from flip_api.project_services.services.project_services import (
        get_trusts_approval_status_for_projects,
    )

    session = MagicMock()

    result = get_trusts_approval_status_for_projects([], session)

    assert result == {}
    session.exec.assert_not_called()


class TestGetProjectModelsServiceSearch:
    """`get_project_models_service` takes a search string and
    appends a case-insensitive name+description filter to both the model and
    count queries.
    """

    def test_search_string_appends_filter_to_both_statements(self, mock_db_session: MagicMock):
        mock_db_session.exec.return_value.first.return_value = 0
        mock_db_session.exec.return_value.all.return_value = []

        get_project_models_service(
            project_id=uuid4(),
            session=mock_db_session,
            paging=paging_params(search="segmentation"),
        )

        # Two exec() calls: count then models. Both should carry the `like %seg%` predicate.
        compiled_stmts = [str(call.args[0].compile()).lower() for call in mock_db_session.exec.call_args_list]
        for compiled in compiled_stmts:
            assert "like" in compiled
            assert "lower" in compiled


class TestUnstageWarnsOnZeroDeletes:
    def test_warns_when_no_rows_deleted_but_still_completes(self, mock_db_session: MagicMock, sample_project: Projects):
        """A staged project whose trust-intersect rows were already gone should
        still flip back to UNSTAGED with a warn-log, not raise. Belt-and-braces
        for projects whose state drifted out-of-band.
        """
        project_id = sample_project.id
        mock_db_session.get.return_value = sample_project

        zero_result = MagicMock()
        zero_result.rowcount = 0
        mock_db_session.execute.return_value = zero_result

        with (
            patch(f"{MOCK_SERVICE_PATH}.update_project_status") as mock_update_status,
            patch(f"{MOCK_SERVICE_PATH}.audit_project_action") as mock_audit,
            patch(f"{MOCK_SERVICE_PATH}.logger") as mock_logger,
        ):
            unstage_project_service(project_id, uuid4(), mock_db_session)

            mock_logger.warn.assert_called_once()
            mock_update_status.assert_called_once()
            mock_audit.assert_called_once()


@pytest.mark.parametrize(
    ("stats", "expected"),
    [
        pytest.param({"record_count": 36, "subject_count": 12}, (36, 12), id="both"),
        pytest.param({"record_count": 36, "subject_count": None}, (36, None), id="patients-unknown"),
        pytest.param({"record_count": 36}, (36, None), id="stored-before-the-count"),
        pytest.param({"TotalCount": 42}, (42, None), id="legacy-key"),
        pytest.param({"record_count": 0, "subject_count": 0}, (0, 0), id="zero"),
    ],
)
def test_cohort_totals_from_stats(stats, expected):
    """The row and patient totals the project list and detail both show (FLIP#2582)."""
    assert cohort_totals_from_stats(stats) == expected


@pytest.mark.parametrize("stats", [[1, 2], {"record_count": "many"}], ids=["not-an-object", "not-a-count"])
def test_cohort_totals_from_stats_raises_what_its_callers_catch(stats):
    with pytest.raises((ValueError, TypeError, AttributeError)):
        cohort_totals_from_stats(stats)
