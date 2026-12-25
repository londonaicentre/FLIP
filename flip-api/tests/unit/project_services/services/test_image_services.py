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

import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from flip_api.domain.interfaces.project import (
    IImagingImportStatus,
    ImagingStatusSnapshot,
    IReimportQuery,
    IUpdateXnatProfile,
)
from flip_api.domain.interfaces.trust import ITrust
from flip_api.domain.schemas.projects import (
    ImagingProject,
    XnatProjectStatusInfo,
)
from flip_api.domain.schemas.status import ImagingConnectionState, TaskStatus, XNATImageStatus
from flip_api.project_services.services.image_service import (
    _get_imaging_status_snapshot,
    _parse_import_status,
    base64_url_encode,
    delete_imaging_project,
    get_imaging_project_statuses,
    get_imaging_projects,
    get_xnat_project_status_info,
    has_pending_imaging_tasks,
    reimport_failed_studies,
    update_xnat_user_profile,
)

# Mocking paths
MOCK_SERVICE_PATH = "flip_api.project_services.services.image_service"
MOCK_LOGGER_PATH = f"{MOCK_SERVICE_PATH}.logger"
MOCK_GET_TRUSTS_PATH = f"{MOCK_SERVICE_PATH}.get_trusts"


@pytest.fixture
def sample_project_id() -> str:
    return str(uuid4())


@pytest.fixture
def sample_imaging_project_data(sample_project_id: str) -> ImagingProject:
    return ImagingProject(
        id=uuid4(),
        xnat_project_id=uuid4(),
        trust_id=uuid4(),
        retrieve_image_status=XNATImageStatus.CREATED,
        name="Test Trust XNAT",
        reimport_count=0,
    )


# --- get_imaging_projects ---
class TestGetImagingProjects:
    def test_success(self, mock_db_session: MagicMock, sample_project_id: UUID):
        db_row_data = [
            (uuid4(), uuid4(), uuid4(), "CREATED", "Trust XNAT 1", 0),
            (uuid4(), uuid4(), uuid4(), "DELETED", "Trust XNAT 2", 1),
        ]
        # Simulate db.exec(statement).all() returning list of tuples/rows
        mock_db_session.exec.return_value.all.return_value = db_row_data

        result = get_imaging_projects(sample_project_id, mock_db_session)

        assert len(result) == 2
        assert isinstance(result[0], ImagingProject)
        assert result[0].id == db_row_data[0][0]
        assert result[0].xnat_project_id == db_row_data[0][1]
        assert result[0].trust_id == db_row_data[0][2]
        assert result[0].retrieve_image_status == XNATImageStatus(db_row_data[0][3])
        assert result[0].name == db_row_data[0][4]
        assert result[0].reimport_count == db_row_data[0][5]

        mock_db_session.exec.assert_called_once()

    def test_includes_trusts_without_xnat_project(self, mock_db_session: MagicMock, sample_project_id: UUID):
        """Approved trusts without an XNATProjectStatus row should appear with None fields."""
        trust_id = uuid4()
        db_row_data = [
            (None, None, trust_id, None, "Trust Without XNAT", None),
        ]
        mock_db_session.exec.return_value.all.return_value = db_row_data

        result = get_imaging_projects(sample_project_id, mock_db_session)

        assert len(result) == 1
        assert result[0].trust_id == trust_id
        assert result[0].id is None
        assert result[0].xnat_project_id is None
        assert result[0].retrieve_image_status is None
        assert result[0].name == "Trust Without XNAT"
        assert result[0].reimport_count == 0

    @patch(MOCK_LOGGER_PATH)
    def test_db_error(self, mock_logger: MagicMock, mock_db_session: MagicMock, sample_project_id: UUID):
        db_error = Exception("DB Read Error")
        mock_db_session.exec.side_effect = db_error
        with pytest.raises(Exception, match="DB Read Error"):
            get_imaging_projects(sample_project_id, mock_db_session)
        mock_logger.error.assert_called_once()


# --- delete_imaging_project ---
class TestDeleteImagingProject:
    @patch(MOCK_LOGGER_PATH)
    def test_success(
        self,
        mock_logger: MagicMock,
        mock_db_session: MagicMock,
        sample_imaging_project_data: ImagingProject,
    ):
        result = delete_imaging_project(sample_imaging_project_data, mock_db_session)

        assert result is True
        # Queues a TrustTask for the trust to act on.
        mock_db_session.add.assert_called_once()
        mock_db_session.commit.assert_called_once()

    @patch(MOCK_LOGGER_PATH)
    def test_status_is_not_marked_deleted_on_queue(
        self,
        mock_logger: MagicMock,
        mock_db_session: MagicMock,
        sample_imaging_project_data: ImagingProject,
    ):
        """Queuing a task is a request, not a result — the trust may never carry it out.

        Marking the status DELETED here made the hub assert imaging was gone while it was still
        fully present in XNAT (FLIP#963).
        """
        delete_imaging_project(sample_imaging_project_data, mock_db_session)

        mock_db_session.execute.assert_not_called()

    @patch(MOCK_LOGGER_PATH)
    def test_db_failure_rolls_back(
        self,
        mock_logger: MagicMock,
        mock_db_session: MagicMock,
        sample_imaging_project_data: ImagingProject,
    ):
        db_error = Exception("DB Commit Failed")
        mock_db_session.commit.side_effect = db_error

        result = delete_imaging_project(sample_imaging_project_data, mock_db_session)

        assert result is False
        mock_logger.error.assert_called_with(f"Error queuing imaging project deletion: {db_error}", exc_info=True)
        mock_db_session.rollback.assert_called_once()


# --- get_xnat_project_status_info ---
class TestGetXnatProjectStatusInfo:
    def test_success(self, mock_db_session: MagicMock):
        xnat_id = uuid4()
        db_row = (XNATImageStatus.CREATED, 1)  # retrieve_image_status, reimport_count
        mock_db_session.exec.return_value.one_or_none.return_value = db_row

        result = get_xnat_project_status_info(xnat_id, mock_db_session)

        assert isinstance(result, XnatProjectStatusInfo)
        assert result.retrieve_image_status == XNATImageStatus.CREATED
        assert result.reimport_count == 1
        mock_db_session.exec.assert_called_once()

    @patch(MOCK_LOGGER_PATH)
    def test_not_found(self, mock_logger: MagicMock, mock_db_session: MagicMock):
        xnat_id = uuid4()
        mock_db_session.exec.return_value.one_or_none.return_value = None

        result = get_xnat_project_status_info(xnat_id, mock_db_session)

        assert result is None
        mock_logger.error.assert_called_with(f"Could not get XNAT status for project id: {xnat_id}")

    @patch(MOCK_LOGGER_PATH)
    def test_db_error(self, mock_logger: MagicMock, mock_db_session: MagicMock):
        xnat_id = uuid4()
        db_error = Exception("DB Error")
        mock_db_session.exec.side_effect = db_error

        with pytest.raises(Exception, match="DB Error"):
            get_xnat_project_status_info(xnat_id, mock_db_session)
        mock_logger.error.assert_called_with(
            f"Unexpected error fetching XNAT project status for {xnat_id}: {db_error}", exc_info=True
        )


# --- get_imaging_project_statuses ---
class TestGetImagingProjectStatuses:
    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.get_xnat_project_status_info")
    @patch(MOCK_LOGGER_PATH)
    def test_returns_statuses_and_queues_tasks(
        self,
        mock_logger: MagicMock,
        mock_get_xnat_status: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        trust_id_1, trust_id_2 = uuid4(), uuid4()
        imaging_projects_list = [
            ImagingProject(
                id=uuid4(),
                xnat_project_id=uuid4(),
                trust_id=trust_id_1,
                retrieve_image_status=XNATImageStatus.CREATED,
                name="Trust1",
                reimport_count=0,
            ),
            ImagingProject(
                id=uuid4(),
                xnat_project_id=uuid4(),
                trust_id=trust_id_2,
                retrieve_image_status=XNATImageStatus.CREATED,
                name="Trust2",
                reimport_count=1,
            ),
        ]
        encoded_query = "ZXF1ZXJ5"

        mock_get_xnat_status.side_effect = [
            XnatProjectStatusInfo(retrieve_image_status=XNATImageStatus.CREATED, reimport_count=0),
            XnatProjectStatusInfo(retrieve_image_status=XNATImageStatus.RETRIEVE_COMPLETED, reimport_count=1),
        ]

        mock_get_snapshot.return_value = ImagingStatusSnapshot()

        # No existing pending/in-progress tasks
        mock_db_session.exec.return_value.first.return_value = None

        results = get_imaging_project_statuses(imaging_projects_list, encoded_query, mock_db_session)

        assert len(results) == 2
        assert results[0].trust_id == trust_id_1
        assert results[0].project_creation_completed is True
        assert results[1].trust_id == trust_id_2
        assert results[1].project_creation_completed is False

        assert mock_get_xnat_status.call_count == 2
        assert mock_get_snapshot.call_count == 2
        # Should have added task records and committed
        assert mock_db_session.add.call_count == 2
        mock_db_session.commit.assert_called_once()

    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.get_xnat_project_status_info")
    @patch(MOCK_LOGGER_PATH)
    def test_returns_import_status_from_completed_task(
        self,
        mock_logger: MagicMock,
        mock_get_xnat_status: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should populate import_status from the latest completed GET_IMAGING_STATUS task."""
        trust_id = uuid4()
        imaging_projects_list = [
            ImagingProject(
                id=uuid4(),
                xnat_project_id=uuid4(),
                trust_id=trust_id,
                retrieve_image_status=XNATImageStatus.CREATED,
                name="Trust1",
                reimport_count=0,
            ),
        ]

        mock_get_xnat_status.return_value = XnatProjectStatusInfo(
            retrieve_image_status=XNATImageStatus.CREATED, reimport_count=0
        )
        mock_get_snapshot.return_value = ImagingStatusSnapshot(
            import_status=IImagingImportStatus(successful=10, failed=2, processing=3, queued=5, queueFailed=1),
            connection_state=ImagingConnectionState.OK,
            last_seen_at=datetime(2026, 8, 21, 13, 58, tzinfo=timezone.utc),
        )
        mock_db_session.exec.return_value.first.return_value = None

        results = get_imaging_project_statuses(imaging_projects_list, "ZXF1ZXJ5", mock_db_session)

        assert len(results) == 1
        assert results[0].import_status is not None
        assert results[0].import_status.successful_count == 10
        assert results[0].import_status.failed_count == 2
        assert results[0].import_status.processing_count == 3
        assert results[0].import_status.queued_count == 5
        assert results[0].import_status.queue_failed_count == 1

    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.get_xnat_project_status_info")
    @patch(MOCK_LOGGER_PATH)
    def test_skips_xnat_lookup_for_trust_without_project(
        self,
        mock_logger: MagicMock,
        mock_get_xnat_status: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Trusts without an XNAT project should not trigger status lookups or task queuing."""
        trust_with_xnat = uuid4()
        trust_without_xnat = uuid4()
        imaging_projects_list = [
            ImagingProject(
                id=uuid4(),
                xnat_project_id=uuid4(),
                trust_id=trust_with_xnat,
                retrieve_image_status=XNATImageStatus.CREATED,
                name="Trust With XNAT",
                reimport_count=0,
            ),
            ImagingProject(
                trust_id=trust_without_xnat,
                name="Trust Without XNAT",
            ),
        ]

        mock_get_xnat_status.return_value = XnatProjectStatusInfo(
            retrieve_image_status=XNATImageStatus.CREATED, reimport_count=0
        )
        mock_get_snapshot.return_value = ImagingStatusSnapshot()
        mock_db_session.exec.return_value.first.return_value = None

        results = get_imaging_project_statuses(imaging_projects_list, "ZXF1ZXJ5", mock_db_session)

        assert len(results) == 2
        # Trust with XNAT project should have status looked up
        assert results[0].project_creation_completed is True
        assert mock_get_xnat_status.call_count == 1
        assert mock_get_snapshot.call_count == 1
        # Trust without XNAT project should show as not created
        assert results[1].trust_id == trust_without_xnat
        assert results[1].project_creation_completed is False
        assert results[1].import_status is None


# --- update_xnat_user_profile ---
class TestUpdateXnatUserProfile:
    @patch(MOCK_GET_TRUSTS_PATH)
    @patch(MOCK_LOGGER_PATH)
    def test_queues_tasks_for_all_trusts(
        self,
        mock_logger: MagicMock,
        mock_get_trusts: MagicMock,
        mock_db_session: MagicMock,
    ):
        trust_list = [
            ITrust(id=uuid4(), name="Trust1"),
            ITrust(id=uuid4(), name="Trust2"),
        ]
        mock_get_trusts.return_value = trust_list

        request_data = IUpdateXnatProfile(email="user@example.com", enabled=True)

        update_xnat_user_profile(request_data, mock_db_session)

        assert mock_get_trusts.call_count == 1
        assert mock_db_session.add.call_count == 2
        mock_db_session.commit.assert_called_once()
        mock_logger.info.assert_called_once()


# --- reimport_failed_studies ---
class TestReimportFailedStudies:
    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.base64_url_encode")
    @patch(MOCK_LOGGER_PATH)
    def test_reimport_logic(
        self,
        mock_logger: MagicMock,
        mock_b64_encode: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        project_reimport_rate_minutes = 60  # 1 hour

        # A project with failed studies remains eligible for reimport.
        mock_get_snapshot.return_value = ImagingStatusSnapshot(
            import_status=IImagingImportStatus(successful=0, failed=1, processing=0, queued=0, queueFailed=0)
        )

        queries = [
            # This one should not run because last_reimport is within the rate limit
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT * FROM studies",
                xnat_project_id=uuid4(),
                last_reimport=datetime.now(timezone.utc) - timedelta(minutes=30),
                trust_id=uuid4(),
                trust_name="T1",
            ),
            # This one should run because last_reimport is outside the rate limit
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT * FROM studies_2",
                xnat_project_id=uuid4(),
                last_reimport=datetime.now(timezone.utc) - timedelta(minutes=90),
                trust_id=uuid4(),
                trust_name="T2",
            ),
            # No last reimport, so it should run
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT * FROM studies_3",
                xnat_project_id=uuid4(),
                last_reimport=None,
                trust_id=uuid4(),
                trust_name="T3",
            ),
        ]

        mock_b64_encode.side_effect = lambda q: base64.urlsafe_b64encode(q.encode()).decode()

        # Mock DB returning XNATProjectStatus for eligible queries
        mock_xnat_status = MagicMock()
        mock_xnat_status.last_reimport = None
        mock_xnat_status.reimport_count = 0
        mock_db_session.exec.return_value.one_or_none.return_value = mock_xnat_status

        result = reimport_failed_studies(queries, mock_db_session, project_reimport_rate_minutes)

        assert result is True
        assert mock_b64_encode.call_count == 3
        # Two eligible queries should have been queued (Q2 and Q3)
        assert mock_db_session.add.call_count == 2
        mock_db_session.commit.assert_called_once()

    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.base64_url_encode")
    @patch(MOCK_LOGGER_PATH)
    def test_reimport_record_not_found(
        self,
        mock_logger: MagicMock,
        mock_b64_encode: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should log error and continue when XNATProjectStatus record not found."""
        queries = [
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT 1",
                xnat_project_id=uuid4(),
                last_reimport=None,
                trust_id=uuid4(),
                trust_name="T1",
            ),
        ]
        mock_b64_encode.side_effect = lambda q: "encoded"
        mock_get_snapshot.return_value = ImagingStatusSnapshot(
            import_status=IImagingImportStatus(successful=0, failed=1, processing=0, queued=0, queueFailed=0)
        )
        mock_db_session.exec.return_value.one_or_none.return_value = None

        result = reimport_failed_studies(queries, mock_db_session, 0)

        assert result is False
        mock_logger.error.assert_called()

    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.base64_url_encode")
    @patch(MOCK_LOGGER_PATH)
    def test_reimport_exception_continues(
        self,
        mock_logger: MagicMock,
        mock_b64_encode: MagicMock,
        mock_get_snapshot: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should log error and continue when exception occurs during reimport."""
        queries = [
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT 1",
                xnat_project_id=uuid4(),
                last_reimport=None,
                trust_id=uuid4(),
                trust_name="T1",
            ),
        ]
        mock_b64_encode.side_effect = lambda q: "encoded"
        mock_get_snapshot.return_value = ImagingStatusSnapshot(
            import_status=IImagingImportStatus(successful=0, failed=1, processing=0, queued=0, queueFailed=0)
        )
        mock_db_session.add.side_effect = Exception("DB error")

        result = reimport_failed_studies(queries, mock_db_session, 0)

        assert result is False
        mock_logger.error.assert_called()


class TestReimportFailedStudiesCompletenessGate:
    """Reimport exists only to retry failed studies. A project whose studies have all
    imported must not keep being reimported up to MAX_REIMPORT_COUNT (issue #553)."""

    @staticmethod
    def _eligible_query() -> IReimportQuery:
        """A query past the reimport rate-limit window, so only the completeness gate decides."""
        return IReimportQuery(
            query_id=uuid4(),
            query="SELECT 1",
            xnat_project_id=uuid4(),
            last_reimport=datetime.now(timezone.utc) - timedelta(minutes=90),
            trust_id=uuid4(),
            trust_name="T1",
        )

    @pytest.mark.parametrize(
        ("status", "queued"),
        [
            # Zero failed and zero queue-failed studies: no task queued, count not incremented.
            (IImagingImportStatus(successful=300, failed=0, processing=0, queued=0, queueFailed=0), False),
            # In-flight studies with no failures yet have nothing to retry, so skip.
            (IImagingImportStatus(successful=100, failed=0, processing=100, queued=100, queueFailed=0), False),
            # A failed study keeps the project eligible: task queued and count incremented.
            (IImagingImportStatus(successful=298, failed=2, processing=0, queued=0, queueFailed=0), True),
            # A queue-failed study also keeps the project eligible for reimport.
            (IImagingImportStatus(successful=299, failed=0, processing=0, queued=0, queueFailed=1), True),
            # No completed status result yet: proceed as before so real failures still get retried.
            (None, True),
        ],
        ids=["all-imported", "in-flight", "failed", "queue-failed", "status-unknown"],
    )
    @patch(f"{MOCK_SERVICE_PATH}._get_imaging_status_snapshot")
    @patch(f"{MOCK_SERVICE_PATH}.base64_url_encode")
    @patch(MOCK_LOGGER_PATH)
    def test_reimport_follows_import_status(
        self,
        mock_logger: MagicMock,
        mock_b64_encode: MagicMock,
        mock_get_snapshot: MagicMock,
        status: IImagingImportStatus | None,
        queued: bool,
        mock_db_session: MagicMock,
    ):
        mock_b64_encode.side_effect = lambda q: "encoded"
        mock_get_snapshot.return_value = ImagingStatusSnapshot(import_status=status)
        mock_xnat_status = MagicMock(reimport_count=2)
        mock_db_session.exec.return_value.one_or_none.return_value = mock_xnat_status

        result = reimport_failed_studies([self._eligible_query()], mock_db_session, project_reimport_rate_minutes=60)

        assert result is True
        assert mock_db_session.add.call_count == int(queued)
        assert mock_xnat_status.reimport_count == 2 + int(queued)
        mock_db_session.commit.assert_called_once()


class TestGetImagingProjectsEdgeCases:
    @patch(MOCK_LOGGER_PATH)
    def test_generic_exception(self, mock_logger: MagicMock, mock_db_session: MagicMock):
        """Should raise on non-SQLAlchemy exceptions."""
        mock_db_session.exec.side_effect = RuntimeError("Unexpected")
        with pytest.raises(RuntimeError, match="Unexpected"):
            get_imaging_projects(uuid4(), mock_db_session)

    @patch(MOCK_LOGGER_PATH)
    def test_sqlalchemy_error(self, mock_logger: MagicMock, mock_db_session: MagicMock):
        """Should raise on SQLAlchemy errors."""
        mock_db_session.exec.side_effect = SQLAlchemyError("DB error")
        with pytest.raises(SQLAlchemyError):
            get_imaging_projects(uuid4(), mock_db_session)


class TestGetXnatProjectStatusInfoEdgeCases:
    @patch(MOCK_LOGGER_PATH)
    def test_sqlalchemy_error(self, mock_logger: MagicMock, mock_db_session: MagicMock):
        """Should raise on SQLAlchemy errors."""
        mock_db_session.exec.side_effect = SQLAlchemyError("DB error")
        with pytest.raises(SQLAlchemyError):
            get_xnat_project_status_info(uuid4(), mock_db_session)


class TestUpdateXnatUserProfileEdgeCases:
    @patch(MOCK_GET_TRUSTS_PATH)
    @patch(MOCK_LOGGER_PATH)
    def test_no_trusts_found(
        self,
        mock_logger: MagicMock,
        mock_get_trusts: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should log error and return when no trusts found."""
        mock_get_trusts.return_value = []
        request_data = IUpdateXnatProfile(email="user@example.com", enabled=True)

        update_xnat_user_profile(request_data, mock_db_session)

        mock_logger.error.assert_called_once()
        mock_db_session.add.assert_not_called()

    def test_hub_with_no_trusts_queues_nothing(self, mock_db_session: MagicMock):
        """With the real get_trusts: enabling a user on a hub with no trusts must not raise (FLIP#1345)."""
        mock_db_session.exec.return_value.all.return_value = []
        request_data = IUpdateXnatProfile(email="user@example.com", enabled=False)

        update_xnat_user_profile(request_data, mock_db_session)

        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_not_called()


class TestParseImportStatus:
    @pytest.mark.parametrize("wrap", [True, False], ids=["wrapped", "flat"])
    def test_returns_parsed_status(self, wrap: bool):
        """Should parse import status from a completed task result, under an ``import_status`` wrapper or at
        the top level."""
        counts = {
            "successful_count": 10,
            "failed_count": 2,
            "processing_count": 3,
            "queued_count": 5,
            "queue_failed_count": 1,
        }

        result = _parse_import_status(json.dumps({"import_status": counts} if wrap else counts), uuid4())

        assert result is not None
        assert result.successful_count == 10
        assert result.failed_count == 2
        assert result.processing_count == 3
        assert result.queued_count == 5
        assert result.queue_failed_count == 1

    @pytest.mark.parametrize("raw", [None, "not valid json"], ids=["no-result", "malformed"])
    def test_returns_none_for_missing_or_malformed_result(self, raw: str | None):
        """Should return None, and not raise, when the task has no result or malformed result JSON."""
        assert _parse_import_status(raw, uuid4()) is None


class TestHasPendingImagingTasks:
    def test_returns_true_when_pending_task_exists(self, mock_db_session: MagicMock):
        """Should return True when a PENDING CREATE_IMAGING task matches the project."""
        project_id = uuid4()
        mock_task = MagicMock()
        mock_task.payload = json.dumps({"project_id": str(project_id), "trust_id": str(uuid4())})
        mock_db_session.exec.return_value.all.return_value = [mock_task]

        assert has_pending_imaging_tasks(project_id, mock_db_session) is True

    def test_returns_true_when_in_progress_task_exists(self, mock_db_session: MagicMock):
        """Should return True when an IN_PROGRESS CREATE_IMAGING task matches the project."""
        project_id = uuid4()
        mock_task = MagicMock()
        mock_task.payload = json.dumps({"project_id": str(project_id)})
        mock_db_session.exec.return_value.all.return_value = [mock_task]

        assert has_pending_imaging_tasks(project_id, mock_db_session) is True

    def test_returns_false_when_no_tasks(self, mock_db_session: MagicMock):
        """Should return False when no pending/in-progress CREATE_IMAGING tasks exist."""
        mock_db_session.exec.return_value.all.return_value = []

        assert has_pending_imaging_tasks(uuid4(), mock_db_session) is False

    def test_returns_false_when_tasks_for_different_project(self, mock_db_session: MagicMock):
        """Should return False when tasks exist but for a different project."""
        project_id = uuid4()
        other_project_id = uuid4()
        mock_task = MagicMock()
        mock_task.payload = json.dumps({"project_id": str(other_project_id)})
        mock_db_session.exec.return_value.all.return_value = [mock_task]

        assert has_pending_imaging_tasks(project_id, mock_db_session) is False

    def test_handles_malformed_payload(self, mock_db_session: MagicMock):
        """Should return False when task payload is malformed JSON."""
        mock_task = MagicMock()
        mock_task.payload = "not valid json"
        mock_db_session.exec.return_value.all.return_value = [mock_task]

        assert has_pending_imaging_tasks(uuid4(), mock_db_session) is False


class TestGetImagingProjectStatusesEdgeCases:
    @patch(f"{MOCK_SERVICE_PATH}.get_xnat_project_status_info")
    @patch(MOCK_LOGGER_PATH)
    def test_empty_list(
        self,
        mock_logger: MagicMock,
        mock_get_xnat_status: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should log error when no imaging projects provided."""
        results = get_imaging_project_statuses([], "encoded", mock_db_session)

        assert results == []
        mock_logger.error.assert_called_once()


class TestBase64UrlEncode:
    def test_encodes_string(self):
        """Should produce correct base64url encoding."""
        result = base64_url_encode("hello world")
        expected = base64.urlsafe_b64encode(b"hello world").decode("utf-8").rstrip("=")
        assert result == expected

    def test_strips_padding(self):
        """Should strip '=' padding characters from output."""
        result = base64_url_encode("a")
        assert "=" not in result


class TestReimportFailedStudiesRateLimited:
    @patch(MOCK_LOGGER_PATH)
    def test_all_queries_rate_limited(
        self,
        mock_logger: MagicMock,
        mock_db_session: MagicMock,
    ):
        """Should return True and queue no tasks when all queries are within the rate limit."""
        queries = [
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT 1",
                xnat_project_id=uuid4(),
                last_reimport=datetime.now(timezone.utc) - timedelta(minutes=5),
                trust_id=uuid4(),
                trust_name="T1",
            ),
            IReimportQuery(
                query_id=uuid4(),
                query="SELECT 2",
                xnat_project_id=uuid4(),
                last_reimport=datetime.now(timezone.utc) - timedelta(minutes=10),
                trust_id=uuid4(),
                trust_name="T2",
            ),
        ]

        result = reimport_failed_studies(queries, mock_db_session, project_reimport_rate_minutes=60)

        assert result is True
        mock_db_session.add.assert_not_called()
        mock_db_session.commit.assert_called_once()
        mock_logger.info.assert_any_call("No queries were eligible for reimport at this time.")


# --- _get_imaging_status_snapshot (GitHub issue #1022) ---
def _completed_task(counts: dict, updated_at: datetime) -> MagicMock:
    """A COMPLETED GET_IMAGING_STATUS task carrying import-status counts."""
    task = MagicMock()
    task.status = TaskStatus.COMPLETED
    task.result = json.dumps({"import_status": counts})
    task.updated_at = updated_at
    return task


def _failed_task(error: str, updated_at: datetime, status_code: int | None = None) -> MagicMock:
    """A FAILED GET_IMAGING_STATUS task, shaped as trust-api's task poller reports failures."""
    task = MagicMock()
    task.status = TaskStatus.FAILED
    payload: dict[str, object] = {"error": error}
    if status_code is not None:
        payload["status_code"] = status_code
    task.result = json.dumps(payload)
    task.updated_at = updated_at
    return task


_SAMPLE_COUNTS = {
    "successful_count": 300,
    "failed_count": 0,
    "processing_count": 0,
    "queued_count": 0,
    "queue_failed_count": 0,
}


class TestGetImagingStatusSnapshot:
    """The hub must distinguish a current status from a stale one (issue #1022).

    Counts are always the last known good ones; ``connection_state`` says whether they are
    still current, and ``last_seen_at`` says when they were last confirmed.
    """

    def test_completed_task_is_ok_and_carries_its_timestamp(self, mock_db_session: MagicMock):
        seen = datetime(2026, 8, 21, 13, 58, tzinfo=timezone.utc)
        mock_db_session.exec.return_value.first.return_value = _completed_task(_SAMPLE_COUNTS, seen)

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.OK
        assert snapshot.last_seen_at == seen
        assert snapshot.import_status is not None
        assert snapshot.import_status.successful_count == 300

    def test_no_task_at_all_is_ok_with_no_counts(self, mock_db_session: MagicMock):
        """A project whose first refresh has not landed yet is not an error state."""
        mock_db_session.exec.return_value.first.return_value = None

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.OK
        assert snapshot.import_status is None
        assert snapshot.last_seen_at is None

    def test_failed_404_is_project_missing_and_keeps_last_known_counts(self, mock_db_session: MagicMock):
        """XNAT answered but the imaging project is gone — keep showing the last good counts."""
        seen = datetime(2026, 8, 21, 13, 58, tzinfo=timezone.utc)
        failed = _failed_task(
            "404: Project with ID 'abc' not found.", datetime(2026, 8, 21, 14, 8, tzinfo=timezone.utc)
        )
        mock_db_session.exec.return_value.first.side_effect = [failed, _completed_task(_SAMPLE_COUNTS, seen)]

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.PROJECT_MISSING
        assert snapshot.import_status is not None
        assert snapshot.import_status.successful_count == 300
        # The timestamp is when the counts were last *confirmed*, not when the failure happened.
        assert snapshot.last_seen_at == seen

    def test_prefers_structured_status_code_over_the_error_string(self, mock_db_session: MagicMock):
        """A trust that reports ``status_code`` is classified on that, not on string sniffing."""
        failed = _failed_task("upstream said no", datetime.now(timezone.utc), status_code=404)
        mock_db_session.exec.return_value.first.side_effect = [failed, None]

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.PROJECT_MISSING

    @pytest.mark.parametrize(
        "raw",
        [
            # imaging-api 500: the XNAT fetch itself failed, so XNAT is unreachable.
            pytest.param(json.dumps({"error": "500: Error: XNAT project fetch failed: timeout"}), id="500"),
            # 502: trust-api could not reach imaging-api at all.
            pytest.param(json.dumps({"error": "502: Failed to connect to remote service"}), id="502"),
            # Stale-task recovery gives up with a plain message and no status code.
            pytest.param(json.dumps({"error": "Exceeded maximum retries (3)"}), id="unclassifiable"),
            pytest.param("not valid json", id="malformed"),
            # A task can be marked FAILED without ever recording a result, e.g. killed mid-flight.
            pytest.param(None, id="none"),
            pytest.param("", id="empty-string"),
            # Valid JSON that isn't an object has no `status_code` to read, so it can't be a 404.
            pytest.param('"boom"', id="string"),
            pytest.param("[404]", id="list"),
            pytest.param("404", id="number"),
        ],
    )
    def test_failure_falls_back_to_unreachable(self, raw: str | None, mock_db_session: MagicMock):
        """Any FAILED status task that is not a 404 classifies as UNREACHABLE."""
        failed = MagicMock()
        failed.status = TaskStatus.FAILED
        failed.result = raw
        failed.updated_at = datetime.now(timezone.utc)
        mock_db_session.exec.return_value.first.side_effect = [failed, None]

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.UNREACHABLE
        assert snapshot.import_status is None
        assert snapshot.last_seen_at is None

    def test_failure_with_no_result_keeps_the_last_known_counts(self, mock_db_session: MagicMock):
        """Whatever shape the failure took, the last good counts must survive it."""
        seen = datetime(2026, 8, 21, 13, 58, tzinfo=timezone.utc)
        failed = MagicMock()
        failed.status = TaskStatus.FAILED
        failed.result = None
        failed.updated_at = datetime(2026, 8, 21, 14, 30, tzinfo=timezone.utc)
        mock_db_session.exec.return_value.first.side_effect = [failed, _completed_task(_SAMPLE_COUNTS, seen)]

        snapshot = _get_imaging_status_snapshot(uuid4(), uuid4(), mock_db_session)

        assert snapshot.connection_state == ImagingConnectionState.UNREACHABLE
        assert snapshot.import_status is not None
        assert snapshot.import_status.successful_count == 300
        assert snapshot.last_seen_at == seen


class TestReimportFailedStudiesStaleStatus:
    """Only a live status may stop a reimport: a trust that lost its XNAT data keeps an old COMPLETED
    status with no failures, which must not block reimports forever (issue #1054)."""

    _SEEN = datetime(2026, 8, 21, 13, 58, tzinfo=timezone.utc)
    _ALL_IMPORTED = _completed_task(_SAMPLE_COUNTS, _SEEN)
    _RESTORED = _completed_task({**_SAMPLE_COUNTS, "failed_count": 3}, _SEEN + timedelta(hours=2))
    _MISSING = _failed_task("404: Project not found.", _SEEN + timedelta(hours=1), status_code=404)
    _UNREACHABLE = _failed_task("500: XNAT project fetch failed", _SEEN + timedelta(hours=1), status_code=500)

    @pytest.mark.parametrize(
        ("history", "queued"),
        [
            pytest.param([_ALL_IMPORTED], False, id="live-all-imported"),
            pytest.param([_MISSING, _ALL_IMPORTED], True, id="stale-project-missing"),
            pytest.param([_UNREACHABLE, _ALL_IMPORTED], True, id="stale-unreachable"),
            pytest.param([_RESTORED, _MISSING, _ALL_IMPORTED], True, id="restored-with-failures"),
        ],
    )
    @patch(f"{MOCK_SERVICE_PATH}._latest_status_task")
    def test_only_a_live_status_skips_the_reimport(
        self,
        mock_latest_task: MagicMock,
        history: list[MagicMock],
        queued: bool,
        mock_db_session: MagicMock,
    ):
        """``history`` is the trust's finished status refreshes, newest first."""
        mock_latest_task.side_effect = lambda _trust, _project, _db, statuses: next(
            (task for task in history if task.status in statuses), None
        )
        xnat_status = MagicMock(reimport_count=2)
        mock_db_session.exec.return_value.one_or_none.return_value = xnat_status
        query = IReimportQuery(
            query_id=uuid4(),
            query="SELECT 1",
            xnat_project_id=uuid4(),
            last_reimport=datetime.now(timezone.utc) - timedelta(minutes=90),
            trust_id=uuid4(),
            trust_name="T1",
        )

        result = reimport_failed_studies([query], mock_db_session, project_reimport_rate_minutes=60)

        assert result is True
        assert mock_db_session.add.call_count == int(queued)
        assert xnat_status.reimport_count == 2 + int(queued)
