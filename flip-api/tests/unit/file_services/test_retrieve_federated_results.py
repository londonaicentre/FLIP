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

import logging
import uuid
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException, status
from fastapi.testclient import TestClient

from flip_api.auth.dependencies import verify_token
from flip_api.config import Settings
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Model, Projects, ProjectUserAccess
from flip_api.db.models.user_models import PermissionRef
from flip_api.file_services.retrieve_federated_results import retrieve_federated_results
from flip_api.main import app
from flip_api.utils.s3_client import PresignAudience, S3Client
from tests.unit._log_policy import _FAKE_SIGNED_URL, _assert_logs_have_no_presigned_url


@pytest.fixture
def sample_model_id():
    """Create sample model ID for testing."""
    return uuid.uuid4()


@pytest.fixture
def empty_db_session():
    """Mock database session that returns empty results."""

    class MockSession:
        def exec(self, query):
            class MockResult:
                def first(self):
                    return None

            return MockResult()

    return MockSession()


@pytest.fixture
def s3_mock():
    """The S3 client the endpoint builds; each test sets the listing and presign results it needs."""
    with patch("flip_api.file_services.retrieve_federated_results.S3Client") as mock_s3:
        yield mock_s3.return_value


@pytest.fixture
def mocked_settings():
    mock = Settings(
        AWS_REGION="mock-region",
        AWS_COGNITO_USER_POOL_ID="eu-west-2_123456789",
        UPLOADED_MODEL_FILES_BUCKET="mock-bucket",
        UPLOADED_FEDERATED_DATA_BUCKET="s3://mock-bucket-uploaded/uploaded_federated_data",
        SCANNED_MODEL_FILES_BUCKET="s3://mock-bucket-scanned/model_files",
        FL_APP_DESTINATION_BUCKET="s3://mock-bucket-dest/dest_files",
    )
    with patch("flip_api.file_services.retrieve_federated_results.get_settings", return_value=mock):
        yield mock


@pytest.fixture(autouse=True)
def override_dependencies():
    """Override auth dependency for testing."""
    dummy_user_id = uuid4()
    # Store session mock globally so tests can access/modify it
    mock_session = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_session
    app.dependency_overrides[verify_token] = lambda: dummy_user_id
    yield mock_session
    app.dependency_overrides = {}


client = TestClient(app)


def test_retrieve_federated_results_endpoint_calls_function(override_dependencies, mocked_settings):
    """Ensure the endpoint exists and calls retrieve_federated_results()."""
    model_id = uuid4()  # This does not exist
    expected_output = ["https://test-bucket.s3.amazonaws.com/model-id/file1.csv"]

    # Modify the session mock to simulate a found model
    mock_model = MagicMock(spec=Model)
    override_dependencies.exec.return_value.first.return_value = mock_model

    with (
        patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True),
        patch("flip_api.file_services.retrieve_federated_results.S3Client") as mock_s3_client,
    ):
        # Mock S3 list_objects and get_presigned_url
        mock_s3 = mock_s3_client.return_value
        mock_s3.list_objects.return_value = ["model-id/file1.csv"]
        mock_s3.get_presigned_url.return_value = expected_output[0]

        client = TestClient(app)
        response = client.get(f"/api/files/model/{model_id}/fl/results")

        assert response.status_code == 200
        assert response.json() == expected_output
        # The browser downloads the results, so the URL is signed for the public endpoint (FLIP#1291).
        mock_s3.get_presigned_url.assert_called_once_with(
            "model-id/file1.csv",
            audience=PresignAudience.BROWSER,
            response_content_disposition="attachment; filename=\"file1.csv\"; filename*=UTF-8''file1.csv",
        )


class TestRetrieveFederatedResults:
    """Tests for retrieve_federated_results function."""

    def test_retrieve_success(self, mock_db_session, s3_mock, mocked_settings, sample_model_id, user_id):
        """Test successful retrieval of federated results."""
        s3_mock.list_objects.return_value = ["model-id/file1.csv", "model-id/file2.csv"]
        s3_mock.get_presigned_url.side_effect = [
            "https://test-bucket.s3.amazonaws.com/model-id/file1.csv",
            "https://test-bucket.s3.amazonaws.com/model-id/file2.csv",
        ]
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            result = retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)
            assert len(result) == 2
            assert result[0] == "https://test-bucket.s3.amazonaws.com/model-id/file1.csv"
            assert result[1] == "https://test-bucket.s3.amazonaws.com/model-id/file2.csv"

    def test_presigns_every_file_as_attachment(
        self, mock_db_session, s3_mock, mocked_settings, sample_model_id, user_id
    ):
        """Each listed object is presigned with an attachment disposition named after its own file."""
        s3_mock.list_objects.return_value = [
            f"s3://mock-bucket-uploaded/uploaded_federated_data/{sample_model_id}/results_1.zip",
            f"s3://mock-bucket-uploaded/uploaded_federated_data/{sample_model_id}/results_2.zip",
        ]
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)

        dispositions = [c.kwargs["response_content_disposition"] for c in s3_mock.get_presigned_url.call_args_list]
        assert dispositions == [
            "attachment; filename=\"results_1.zip\"; filename*=UTF-8''results_1.zip",
            "attachment; filename=\"results_2.zip\"; filename*=UTF-8''results_2.zip",
        ]

    def test_access_denied(self, mock_db_session, mocked_settings, sample_model_id, user_id):
        """Test handling of unauthorized access to model."""
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=False):
            with pytest.raises(HTTPException) as exc_info:
                retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)

            assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
            assert "is not allowed to download the results" in exc_info.value.detail

    def test_model_not_found(self, empty_db_session, mocked_settings, sample_model_id, user_id):
        """Test handling of non-existent model."""
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                retrieve_federated_results(model_id=sample_model_id, db=empty_db_session, user_id=user_id)

            assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
            assert "does not exist" in exc_info.value.detail

    def test_s3_listing_error(self, mock_db_session, s3_mock, mocked_settings, sample_model_id, user_id):
        """Test handling of S3 listing error."""
        s3_mock.list_objects.side_effect = Exception("S3 error")
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)

            assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
            assert "An error occurred when finding the result data" in exc_info.value.detail

    def test_no_files_found(self, mock_db_session, s3_mock, mocked_settings, sample_model_id, user_id):
        """Test handling of no files found in S3."""
        s3_mock.list_objects.return_value = []
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            result = retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)
            assert result == []

    def test_presigned_url_error(self, mock_db_session, s3_mock, mocked_settings, sample_model_id, user_id):
        """Test handling of error when generating presigned URLs."""
        s3_mock.list_objects.return_value = ["model-id/file1.csv"]
        s3_mock.get_presigned_url.side_effect = Exception("Presigned URL error")
        with patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True):
            with pytest.raises(HTTPException) as exc_info:
                retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)

            assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
            assert "An error occurred when attempting to retrieve the files" in exc_info.value.detail

    def test_unexpected_error(self, mock_db_session, mocked_settings, sample_model_id, user_id):
        """Test handling of unexpected general errors."""
        with patch(
            "flip_api.file_services.retrieve_federated_results.can_download_model_results",
            side_effect=Exception("Unexpected error"),
        ):
            with pytest.raises(HTTPException) as exc_info:
                retrieve_federated_results(model_id=sample_model_id, db=mock_db_session, user_id=user_id)

            assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
            assert "Internal server error" in exc_info.value.detail


_ADMIN = (PermissionRef.CAN_MANAGE_PROJECTS, PermissionRef.CAN_CREATE_PROJECTS)
_RESEARCHER = (PermissionRef.CAN_CREATE_PROJECTS,)
_VIEWER: tuple[PermissionRef, ...] = ()


def _session_for(owner_id: UUID, caller_is_member: bool) -> MagicMock:
    """A session answering each query the route and its access checks make, by what the query selects."""
    project_id = uuid4()

    def _exec(statement):
        target = statement.column_descriptions[0]
        result = MagicMock()
        if target["entity"] is ProjectUserAccess:
            result.first.return_value = uuid4() if caller_is_member else None
        elif target["entity"] is Projects:
            result.first.return_value = MagicMock(owner_id=owner_id)
        elif target["name"] == "project_id":
            result.first.return_value = project_id
        else:  # the route's own lookup of the model on a live project
            result.first.return_value = MagicMock(spec=Model)
        return result

    session = MagicMock()
    session.exec.side_effect = _exec
    return session


@pytest.mark.parametrize(
    ("held", "is_owner", "is_member", "expected"),
    [
        pytest.param(_VIEWER, False, True, status.HTTP_403_FORBIDDEN, id="viewer-member"),
        pytest.param(_RESEARCHER, False, False, status.HTTP_403_FORBIDDEN, id="researcher-non-member"),
        pytest.param(_VIEWER, False, False, status.HTTP_403_FORBIDDEN, id="viewer-non-member"),
        pytest.param(_RESEARCHER, False, True, status.HTTP_200_OK, id="researcher-member"),
        pytest.param(_RESEARCHER, True, False, status.HTTP_200_OK, id="owner"),
        # Ownership is the authority, not the owner's current role, as in can_modify_project.
        pytest.param(_VIEWER, True, False, status.HTTP_200_OK, id="owner-now-viewer"),
        pytest.param(_ADMIN, False, False, status.HTTP_200_OK, id="admin"),
    ],
)
def test_who_may_download_results(held, is_owner, is_member, expected, mocked_settings):
    """The real access checks decide: a Viewer member is refused like a non-member (FLIP#2505)."""
    caller = uuid4()
    session = _session_for(owner_id=caller if is_owner else uuid4(), caller_is_member=is_member)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[verify_token] = lambda: caller

    def _has_permissions(user_id, required, db):
        return all(permission in held for permission in required)

    with (
        patch("flip_api.auth.access_manager.has_permissions", side_effect=_has_permissions),
        patch("flip_api.file_services.retrieve_federated_results.S3Client") as mock_s3_cls,
    ):
        mock_s3_cls.return_value.list_objects.return_value = ["model-id/results.zip"]
        mock_s3_cls.return_value.get_presigned_url.return_value = "https://bucket.example/results.zip"

        response = client.get(f"/api/files/model/{uuid4()}/fl/results")

    assert response.status_code == expected, response.text
    if expected == status.HTTP_200_OK:
        assert response.json() == ["https://bucket.example/results.zip"]
    else:
        mock_s3_cls.assert_not_called()


class TestS3Client:
    """Tests for S3Client class."""

    def test_init(self):
        """Test initialization of S3Client."""
        with patch("boto3.client") as mock_boto:
            S3Client()
            mock_boto.assert_called_once()

    def test_list_objects_success(self):
        """Test successful listing of objects in S3."""
        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_boto.return_value = mock_client
            mock_client.list_objects_v2.return_value = {
                "Contents": [{"Key": "model-id/file1.csv"}, {"Key": "model-id/file2.csv"}]
            }
            expected_result = [
                "s3://test-bucket/model-id/file1.csv",
                "s3://test-bucket/model-id/file2.csv",
            ]

            s3_client = S3Client()
            result = s3_client.list_objects("s3://test-bucket/test-prefix")

            assert result == expected_result
            mock_client.list_objects_v2.assert_called_once_with(Bucket="test-bucket", Prefix="test-prefix")

    def test_list_objects_error(self):
        """Test error handling when listing objects in S3."""
        test_bucket = "s3://test-bucket"

        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_boto.return_value = mock_client

            error_response = {"Error": {"Code": "NoSuchBucket", "Message": "The bucket does not exist"}}
            mock_client.list_objects_v2.side_effect = ClientError(error_response, "ListObjectsV2")

            s3_client = S3Client()
            with pytest.raises(Exception, match="Error listing objects") as exc_info:
                s3_client.list_objects(test_bucket)

            assert f"Error listing objects under '{test_bucket}'" in str(exc_info.value)

    def test_get_presigned_url_success(self):
        """Test successful generation of presigned URL."""
        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_boto.return_value = mock_client
            mock_client.generate_presigned_url.return_value = "https://test-url"

            s3_client = S3Client()
            url = s3_client.get_presigned_url("s3://test-bucket/test-key", audience=PresignAudience.BROWSER)

            assert url == "https://test-url"
            mock_client.generate_presigned_url.assert_called_once()

    def test_get_presigned_url_error(self):
        """Test error handling when generating presigned URL."""
        with patch("boto3.client") as mock_boto:
            mock_client = MagicMock()
            mock_boto.return_value = mock_client

            error_response = {"Error": {"Code": "AccessDenied", "Message": "Access denied"}}
            mock_client.generate_presigned_url.side_effect = ClientError(error_response, "GetObject")

            s3_client = S3Client()
            with pytest.raises(ClientError) as exc_info:
                s3_client.get_presigned_url("s3://test-bucket/test-key", audience=PresignAudience.BROWSER)

            assert "An error occurred (AccessDenied)" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Logging policy: the route used to JSON-dump the presigned-URL list at INFO,
# which made every entry's X-Amz-Signature / X-Amz-Credential reachable from
# the application log. The shared helper lives in ``tests/unit/_log_policy``;
# pin that the policy holds for this route too.
# ---------------------------------------------------------------------------


def test_retrieve_federated_results_does_not_log_url_list(caplog):
    """The route must never emit the list of presigned URLs into a log line."""
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    model_id = uuid.uuid4()
    user_id = uuid.uuid4()

    settings = Settings(
        UPLOADED_FEDERATED_DATA_BUCKET="s3://test-bucket/uploaded_federated_data",
    )

    mock_session = MagicMock()
    mock_session.exec.return_value.first.return_value = MagicMock()  # bypass the 404 branch
    app.dependency_overrides[get_session] = lambda: mock_session
    app.dependency_overrides[verify_token] = lambda: user_id
    try:
        with (
            patch("flip_api.file_services.retrieve_federated_results.get_settings", return_value=settings),
            patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True),
            patch("flip_api.file_services.retrieve_federated_results.S3Client") as mock_s3_cls,
        ):
            mock_s3 = MagicMock()
            mock_s3.list_objects.return_value = [
                f"s3://test-bucket/uploaded_federated_data/{model_id}/metrics.json",
                f"s3://test-bucket/uploaded_federated_data/{model_id}/weights.bin",
            ]
            mock_s3.get_presigned_url.side_effect = [
                _FAKE_SIGNED_URL,
                _FAKE_SIGNED_URL.replace("weights.bin", "metrics.json"),
            ]
            mock_s3_cls.return_value = mock_s3

            response = TestClient(app).get(f"/api/files/model/{model_id}/fl/results")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    assert len(response.json()) == 2
    _assert_logs_have_no_presigned_url(caplog.records)


def test_retrieve_federated_results_redacts_url_when_get_presigned_raises(caplog):
    """If ``get_presigned_url`` raises with a URL in the message, redaction must hold."""
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    model_id = uuid.uuid4()
    user_id = uuid.uuid4()

    settings = Settings(UPLOADED_FEDERATED_DATA_BUCKET="s3://test-bucket/uploaded_federated_data")
    mock_session = MagicMock()
    mock_session.exec.return_value.first.return_value = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_session
    app.dependency_overrides[verify_token] = lambda: user_id
    try:
        with (
            patch("flip_api.file_services.retrieve_federated_results.get_settings", return_value=settings),
            patch("flip_api.file_services.retrieve_federated_results.can_download_model_results", return_value=True),
            patch("flip_api.file_services.retrieve_federated_results.S3Client") as mock_s3_cls,
        ):
            mock_s3 = MagicMock()
            mock_s3.list_objects.return_value = [f"s3://test-bucket/uploaded_federated_data/{model_id}/weights.bin"]
            mock_s3.get_presigned_url.side_effect = Exception(_FAKE_SIGNED_URL)
            mock_s3_cls.return_value = mock_s3

            response = TestClient(app).get(f"/api/files/model/{model_id}/fl/results")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500, response.text
    assert _FAKE_SIGNED_URL not in response.text  # static detail in HTTP body
    _assert_logs_have_no_presigned_url(caplog.records)


def test_retrieve_federated_results_redacts_url_when_unhandled_error(caplog):
    """The outer ``except Exception`` must not echo the exception into the HTTP body or log message."""
    caplog.set_level(logging.DEBUG, logger="uvicorn")
    model_id = uuid.uuid4()
    user_id = uuid.uuid4()

    mock_session = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_session
    app.dependency_overrides[verify_token] = lambda: user_id
    try:
        with patch(
            "flip_api.file_services.retrieve_federated_results.can_download_model_results",
            side_effect=Exception(_FAKE_SIGNED_URL),
        ):
            response = TestClient(app).get(f"/api/files/model/{model_id}/fl/results")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500, response.text
    assert _FAKE_SIGNED_URL not in response.text
    _assert_logs_have_no_presigned_url(caplog.records)
