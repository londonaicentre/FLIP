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
    update_access_request_status,
)
from flip_api.utils.constants import ACCESS_REQUEST_EMAILS_PER_DAY
from flip_api.utils.paging_utils import paging_params


@pytest.fixture
def valid_access_request():
    """Valid access request data fixture."""
    return IAccessRequest(email="valid@email.com", full_name="Full Name", reason_for_access="reason for access")


def _session(pending_id=None, emailed_today=0):
    """A mock SQLModel Session: the pending lookup returns ``pending_id``, the daily count ``emailed_today``."""
    session = MagicMock(spec=Session)
    session.exec.return_value.first.return_value = pending_id
    session.exec.return_value.one.return_value = emailed_today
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


def test_request_access_persists_and_emails(valid_access_request, mock_session, mocked_settings):
    """Happy path: the request is persisted, the admin email is sent, and email_notified is set."""
    with patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email:
        assert request_access(valid_access_request, mock_session) is None

        # Persisted first: an AccessRequest row was added and committed.
        assert mock_session.add.called
        persisted = mock_session.add.call_args_list[0].args[0]
        assert isinstance(persisted, AccessRequest)
        assert persisted.email == "valid@email.com"
        assert persisted.full_name == "Full Name"
        assert persisted.reason_for_access == "reason for access"
        assert persisted.status == AccessRequestStatus.PENDING
        assert mock_session.commit.called

        # Admin email dispatched with the expected recipient, template + payload.
        mock_send_email.assert_called_once()
        call_kwargs = mock_send_email.call_args.kwargs
        assert call_kwargs["recipient"] == "admin@example.com"
        assert call_kwargs["template_name"] == "flip-access-request"
        assert call_kwargs["template_data"] == {
            "email": "valid@email.com",
            "name": "Full Name",
            "purpose": "reason for access",
        }

        # Flagged as notified once the email succeeds, and the row's modified
        # timestamp is bumped to reflect that write.
        assert persisted.email_notified is True
        assert persisted.updated_at >= persisted.created_at


def test_request_access_persists_even_when_ses_fails(valid_access_request, mock_session, mocked_settings):
    """A SES failure is best-effort: it must NOT fail the submission nor lose the request (#699)."""
    with (
        patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email,
        patch("flip_api.user_services.access_request.logger") as mock_logger,
    ):
        mock_send_email.side_effect = ClientError(
            {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified"}}, "SendEmail"
        )

        # Does not raise despite the broken email backend.
        assert request_access(valid_access_request, mock_session) is None

        # The request was still persisted...
        persisted = mock_session.add.call_args_list[0].args[0]
        assert isinstance(persisted, AccessRequest)
        # ...but not flagged notified, and the failure was logged (not raised).
        assert persisted.email_notified is False
        mock_logger.exception.assert_called()
        mock_session.rollback.assert_called()


def test_request_access_swallows_unexpected_notification_error(valid_access_request, mock_session, mocked_settings):
    """Any non-ClientError during notification is also swallowed after the request is persisted."""
    with (
        patch("flip_api.user_services.access_request.send_templated_email", side_effect=Exception("boom")),
        patch("flip_api.user_services.access_request.logger") as mock_logger,
    ):
        assert request_access(valid_access_request, mock_session) is None

        # Persisted despite the notification path blowing up entirely.
        persisted = mock_session.add.call_args_list[0].args[0]
        assert isinstance(persisted, AccessRequest)
        mock_logger.exception.assert_called()


def test_request_access_persist_failure_raises_500(valid_access_request, mock_session, mocked_settings):
    """If the request cannot be persisted the submission genuinely failed — surface a 500, skip the email."""
    mock_session.commit.side_effect = Exception("db down")
    with (
        patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email,
        patch("flip_api.user_services.access_request.logger"),
    ):
        with pytest.raises(HTTPException) as exc_info:
            request_access(valid_access_request, mock_session)

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        mock_session.rollback.assert_called()
        # No email is attempted once persistence fails.
        mock_send_email.assert_not_called()


def test_request_access_ignores_a_repeat_while_pending(valid_access_request, mocked_settings):
    """A repeat from an address with a pending request stores nothing and sends no email (#2129)."""
    session = _session(pending_id=uuid4())
    with (
        patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email,
        patch("flip_api.user_services.access_request.logger"),
    ):
        assert request_access(valid_access_request, session) is None

    session.add.assert_not_called()
    session.commit.assert_not_called()
    mock_send_email.assert_not_called()


def test_request_access_stores_but_does_not_email_past_the_daily_cap(valid_access_request, mocked_settings):
    """At the daily cap the request is stored, not emailed, and left un-notified (#2131)."""
    session = _session(emailed_today=ACCESS_REQUEST_EMAILS_PER_DAY)
    with (
        patch("flip_api.user_services.access_request.send_templated_email") as mock_send_email,
        patch("flip_api.user_services.access_request.logger"),
    ):
        assert request_access(valid_access_request, session) is None

    persisted = session.add.call_args_list[0].args[0]
    assert isinstance(persisted, AccessRequest)
    assert persisted.email_notified is False
    mock_send_email.assert_not_called()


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
