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

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException, status
from fastapi.testclient import TestClient
from sqlmodel import Session

from flip_api.config import DevSettings
from flip_api.db.database import get_session
from flip_api.db.models.user_models import AccessRequest, AccessRequestStatus
from flip_api.domain.interfaces.shared import IAccessRequest, IUpdateAccessRequestStatus
from flip_api.main import app
from flip_api.user_services.access_request import (
    list_access_requests,
    request_access,
    send_access_request_summary,
    send_access_request_summary_scheduled_task,
    update_access_request_status,
)
from flip_api.utils.paging_utils import paging_params


@pytest.fixture
def valid_access_request():
    """Valid access request data fixture."""
    return IAccessRequest(email="valid@email.com", full_name="Full Name", reason_for_access="reason for access")


def _session(pending_id=None):
    """A mock SQLModel Session whose pending-request lookup returns ``pending_id``."""
    session = MagicMock(spec=Session)
    session.exec.return_value.first.return_value = pending_id
    return session


@pytest.fixture
def mock_session():
    """A mock database session standing in for the injected SQLModel Session, with nothing pending."""
    return _session()


@pytest.fixture
def mocked_settings():
    # DevSettings (not the Settings base) because the SES addresses live on the
    # per-environment classes since FLIP#919 — dev defaults them, prod requires them.
    mock = DevSettings(
        AWS_REGION="mock-region",
        AWS_SES_ADMIN_EMAIL_ADDRESS="admin@example.com",
        AWS_SES_SENDER_EMAIL_ADDRESS="sender@example.com",
    )
    with patch("flip_api.user_services.access_request.get_settings", return_value=mock):
        yield mock


def test_request_access_persists_without_emailing(valid_access_request, mock_session, mocked_settings):
    """The request is stored and nothing is emailed: the admin hears of it in the daily summary (#2135)."""
    with patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email:
        assert request_access(valid_access_request, mock_session) is None

    persisted = mock_session.add.call_args_list[0].args[0]
    assert isinstance(persisted, AccessRequest)
    assert persisted.email == "valid@email.com"
    assert persisted.full_name == "Full Name"
    assert persisted.reason_for_access == "reason for access"
    assert persisted.status == AccessRequestStatus.PENDING
    assert persisted.email_notified is False
    mock_session.commit.assert_called_once()
    mock_send_email.assert_not_called()


def test_request_access_persist_failure_raises_500(valid_access_request, mock_session, mocked_settings):
    """If the request cannot be persisted the submission genuinely failed: surface a 500."""
    mock_session.commit.side_effect = Exception("db down")
    with patch("flip_api.user_services.access_request.logger"):
        with pytest.raises(HTTPException) as exc_info:
            request_access(valid_access_request, mock_session)

    assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    mock_session.rollback.assert_called()


def _summary_session(new_requests):
    session = MagicMock(spec=Session)
    session.exec.return_value.all.return_value = new_requests
    return session


def test_summary_sends_nothing_without_new_requests(mocked_settings):
    session = _summary_session([])
    with patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email:
        assert send_access_request_summary(session) == 0

    mock_send_email.assert_not_called()
    session.commit.assert_not_called()


def test_summary_emails_the_count_and_marks_the_requests(mocked_settings):
    new_requests = [AccessRequest(email=f"r{i}@example.com", full_name="R", reason_for_access="x") for i in range(2)]
    session = _summary_session(new_requests)
    with patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email:
        assert send_access_request_summary(session) == 2

    mock_send_email.assert_called_once_with(
        recipient="admin@example.com", template_name="flip-access-request", template_data={"count": 2}
    )
    assert all(r.email_notified for r in new_requests)
    session.commit.assert_called_once()


def test_summary_leaves_the_requests_for_tomorrow_when_the_send_fails(mocked_settings):
    new_requests = [AccessRequest(email="r@example.com", full_name="R", reason_for_access="x")]
    session = _summary_session(new_requests)
    send_error = ClientError({"Error": {"Code": "Throttling", "Message": "slow down"}}, "SendEmail")
    with patch("flip_api.user_services.access_request.send_templated_email", side_effect=send_error):
        with pytest.raises(ClientError):
            send_access_request_summary(session)

    assert new_requests[0].email_notified is False
    session.commit.assert_not_called()


def test_summary_scheduled_task_logs_instead_of_raising():
    with (
        patch("flip_api.user_services.access_request.get_engine"),
        patch("flip_api.user_services.access_request.Session"),
        patch("flip_api.user_services.access_request.send_access_request_summary", side_effect=Exception("boom")),
        patch("flip_api.user_services.access_request.logger") as mock_logger,
    ):
        send_access_request_summary_scheduled_task()

    mock_logger.exception.assert_called_once()


def test_request_access_ignores_a_repeat_while_pending(valid_access_request, mocked_settings):
    """A repeat from an address with a pending request stores nothing (#2129)."""
    session = _session(pending_id=uuid4())
    with (
        patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email,
        patch("flip_api.user_services.access_request.logger"),
    ):
        assert request_access(valid_access_request, session) is None

    session.add.assert_not_called()
    session.commit.assert_not_called()
    mock_send_email.assert_not_called()


def test_the_summary_is_scheduled_daily_at_eight_utc():
    from flip_api.scheduler.apscheduler_runner import scheduler

    job = next(j for j in scheduler.get_jobs() if j.func is send_access_request_summary_scheduled_task)
    assert str(job.trigger) == "cron[hour='8']"


def test_api_endpoint_returns_204(mocked_settings):
    """The endpoint accepts an unauthenticated camelCase body and returns 204."""
    mock_session = _session()
    app.dependency_overrides[get_session] = lambda: mock_session
    try:
        with (
            patch("flip_api.user_services.access_request.send_templated_email"),
            patch("flip_api.user_services.access_request.logger"),
        ):
            client = TestClient(app)
            # Note camelCase to mimic the UI call to the API.
            request_data = {
                "email": "test@example.com",
                "fullName": "Test User",
                "reasonForAccess": "Testing",
            }
            response = client.post("/api/users/access", json=request_data)
            assert response.status_code == status.HTTP_204_NO_CONTENT
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.fixture
def paging():
    """The default first page."""
    return paging_params()


def test_list_access_requests_requires_permission(paging, mock_session):
    """Listing is gated on CAN_MANAGE_USERS."""
    with patch("flip_api.user_services.access_request.has_permissions", return_value=False):
        with pytest.raises(HTTPException) as exc_info:
            list_access_requests(paging, None, mock_session, uuid4())
        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN


def test_list_access_requests_returns_paginated(paging, mock_session):
    """A permitted caller gets the persisted requests wrapped in paginated data."""
    access_request = AccessRequest(email="a@b.com", full_name="A B", reason_for_access="please")
    count_result = MagicMock()
    count_result.one_or_none.return_value = 1
    data_result = MagicMock()
    data_result.all.return_value = [access_request]
    mock_session.exec.side_effect = [count_result, data_result]

    with patch("flip_api.user_services.access_request.has_permissions", return_value=True):
        result = list_access_requests(paging, None, mock_session, uuid4())

    assert result.total_records == 1
    assert result.page == 1
    assert len(result.data) == 1
    assert result.data[0].email == "a@b.com"
    assert result.data[0].status == AccessRequestStatus.PENDING


def test_list_access_requests_wraps_unexpected_error_as_500(paging, mock_session):
    """A non-HTTP error during listing is logged and surfaced as a 500."""
    mock_session.exec.side_effect = Exception("db down")
    with (
        patch("flip_api.user_services.access_request.has_permissions", return_value=True),
        patch("flip_api.user_services.access_request.logger"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            list_access_requests(paging, None, mock_session, uuid4())
        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR


def test_update_access_request_status_requires_permission(mock_session):
    """Updating status is gated on CAN_MANAGE_USERS."""
    with patch("flip_api.user_services.access_request.has_permissions", return_value=False):
        with pytest.raises(HTTPException) as exc_info:
            update_access_request_status(
                uuid4(), IUpdateAccessRequestStatus(status=AccessRequestStatus.DISMISSED), mock_session, uuid4()
            )
        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN


def test_update_access_request_status_404_when_missing(mock_session):
    """Updating a non-existent request yields 404."""
    mock_session.get.return_value = None
    with patch("flip_api.user_services.access_request.has_permissions", return_value=True):
        with pytest.raises(HTTPException) as exc_info:
            update_access_request_status(
                uuid4(), IUpdateAccessRequestStatus(status=AccessRequestStatus.ENROLLED), mock_session, uuid4()
            )
        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND


def test_update_access_request_status_sets_status_and_handler(mock_session):
    """A successful update sets the new status and records the acting admin."""
    access_request = AccessRequest(email="a@b.com", full_name="A B", reason_for_access="please")
    mock_session.get.return_value = access_request
    admin_id = uuid4()

    with patch("flip_api.user_services.access_request.has_permissions", return_value=True):
        result = update_access_request_status(
            access_request.id, IUpdateAccessRequestStatus(status=AccessRequestStatus.ENROLLED), mock_session, admin_id
        )

    assert result is access_request
    assert access_request.status == AccessRequestStatus.ENROLLED
    assert access_request.handled_by_user_id == admin_id
    mock_session.commit.assert_called()


def test_update_access_request_status_wraps_unexpected_error_as_500(mock_session):
    """A non-HTTP error during the update is rolled back, logged and surfaced as a 500."""
    access_request = AccessRequest(email="a@b.com", full_name="A B", reason_for_access="please")
    mock_session.get.return_value = access_request
    mock_session.commit.side_effect = Exception("db down")
    with (
        patch("flip_api.user_services.access_request.has_permissions", return_value=True),
        patch("flip_api.user_services.access_request.logger"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            update_access_request_status(
                access_request.id,
                IUpdateAccessRequestStatus(status=AccessRequestStatus.ENROLLED),
                mock_session,
                uuid4(),
            )
        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        mock_session.rollback.assert_called()
