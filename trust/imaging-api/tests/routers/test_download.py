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

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.exceptions import InvalidTag

from imaging_api.routers.download import router
from imaging_api.utils.encryption import PROJECT_ID_CONTEXT
from imaging_api.utils.exceptions import LocalStorageError, NotFoundError

_REQUEST_BODY = {
    "encrypted_central_hub_project_id": "encrypted-id",
    "accession_id": "ACC123",
}


@pytest.fixture(autouse=True)
def is_served():
    """The accession is in the project's approved cohort unless a test says otherwise."""
    with patch("imaging_api.routers.download.is_served", new_callable=AsyncMock, return_value=True) as is_served:
        yield is_served


# Every route that reads a study is a POST; the one GET names a project and reads none.
@pytest.mark.parametrize(
    "path",
    [route.path for route in router.routes if "POST" in route.methods],  # type: ignore[attr-defined]
)
def test_every_download_route_refuses_an_accession_that_left_the_approved_cohort(client, is_served, path):
    """A 404 before anything is read (FLIP#1860)."""
    is_served.return_value = False
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch("imaging_api.routers.download.download_and_unzip_images", new_callable=AsyncMock) as download,
    ):
        response = client.post(path.format(net_id="net1"), json=_REQUEST_BODY)

    assert response.status_code == 404
    assert response.json()["detail"] == "Resource not found: accession ACC123 is not in the project's approved cohort"
    is_served.assert_awaited_once_with("decrypted-project-id", "ACC123")
    download.assert_not_called()


@pytest.mark.parametrize("path", ["/download/images/net1", "/download/images/net1/stream"])
@pytest.mark.parametrize("assessor_type", ["SCAN", "experiment"])
def test_an_unknown_assessor_type_is_a_422_before_any_work(client, is_served, path, assessor_type):
    with (
        patch("imaging_api.routers.download.decrypt") as decrypt,
        patch("imaging_api.routers.download.download_and_unzip_images", new_callable=AsyncMock) as download,
    ):
        response = client.post(path, params={"assessor_type": assessor_type}, json=_REQUEST_BODY)

    assert response.status_code == 422
    decrypt.assert_not_called()
    is_served.assert_not_awaited()
    download.assert_not_called()


def test_download_images_is_refused_while_the_approved_cohort_cannot_be_read(client, is_served):
    is_served.side_effect = RuntimeError("data-access-api is down")
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch("imaging_api.routers.download.download_and_unzip_images", new_callable=AsyncMock) as download,
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 503
    download.assert_not_called()


def test_download_images_success(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            return_value="/tmp/images/net1/ACC123",
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 200
    assert response.json()["path"] == "/tmp/images/net1/ACC123"


def test_download_images_decrypts_for_the_project_id_context(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id") as mock_decrypt,
        patch("imaging_api.routers.download.download_and_unzip_images", new_callable=AsyncMock, return_value="/x"),
    ):
        client.post("/download/images/net1", json=_REQUEST_BODY)

    mock_decrypt.assert_called_once_with("encrypted-id", context=PROJECT_ID_CONTEXT)


def test_download_images_rejects_a_project_id_that_fails_authentication(client):
    """The caller's own payload is bad: a 400 that says so, not a 500 with an empty reason."""
    with patch("imaging_api.routers.download.decrypt", side_effect=InvalidTag()):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 400
    assert "failed authentication" in response.json()["detail"]


def test_download_images_rejects_a_malformed_envelope(client):
    with patch(
        "imaging_api.routers.download.decrypt", side_effect=ValueError("Payload is not a FLIP encryption envelope")
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 400
    assert "not a FLIP encryption envelope" in response.json()["detail"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [("?force_refresh=true", True), ("", False)],
    ids=["threads_through", "defaults_to_false"],
)
def test_download_images_force_refresh(client, query, expected):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            return_value="/tmp/images/net1/decrypted-project-id/ACC123",
        ) as mock_service,
    ):
        response = client.post(f"/download/images/net1{query}", json=_REQUEST_BODY)

    assert response.status_code == 200
    assert mock_service.await_args.kwargs["force_refresh"] is expected


def test_download_images_rejects_accession_id_traversal_before_service_call(client):
    """A traversal accession_id must fail body validation (422) and never reach
    the download service, which would otherwise issue an admin-authenticated
    XNAT request to the traversed URL."""
    body = {**_REQUEST_BODY, "accession_id": "../../etc/passwd"}
    with patch(
        "imaging_api.routers.download.download_and_unzip_images",
        new_callable=AsyncMock,
    ) as mock_service:
        response = client.post("/download/images/net1", json=body)

    assert response.status_code == 422
    mock_service.assert_not_called()


def test_download_images_rejects_resource_type_outside_allow_list_before_service_call(client):
    """resource_type is interpolated into the XNAT download URL; anything outside
    the known resource-type allow-list must 422 before the service is invoked."""
    with patch(
        "imaging_api.routers.download.download_and_unzip_images",
        new_callable=AsyncMock,
    ) as mock_service:
        response = client.post("/download/images/net1?resource_type=../../etc/passwd", json=_REQUEST_BODY)

    assert response.status_code == 422
    mock_service.assert_not_called()


def test_download_images_accepts_known_resource_type(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            return_value="/tmp/images/net1/ACC123",
        ) as mock_service,
    ):
        response = client.post("/download/images/net1?resource_type=DICOM", json=_REQUEST_BODY)

    assert response.status_code == 200
    assert mock_service.await_args.kwargs["resource_type"] == "DICOM"


def test_download_images_not_found(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            side_effect=NotFoundError("Project not found"),
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 404
    assert "Resource not found" in response.json()["detail"]


def test_download_images_invalid_request(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            side_effect=ValueError("Attempted path traversal in ZIP entry: ../evil.txt"),
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 400
    assert "Invalid download request" in response.json()["detail"]


def test_download_images_decrypt_failure(client):
    with patch("imaging_api.routers.download.decrypt", side_effect=Exception("bad key")):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 500
    assert "Failed to decrypt" in response.json()["detail"]


def test_download_images_server_error(client):
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            side_effect=Exception("disk full"),
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 500
    assert "Failed to download and unzip" in response.json()["detail"]


def test_download_images_local_storage_error_returns_500_not_404(client):
    """Trust-side storage failures must surface as 500 with a storage-specific
    detail, never as a 404 with an XNAT URL — the latter sent us on a wild
    goose chase hunting for missing DICOMs when the real issue was a missing
    bind-mount subdirectory."""
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            side_effect=LocalStorageError(
                "Cannot create image download directory '/app/data/images/net-1' on the trust host: "
                "[Errno 13] Permission denied"
            ),
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 500
    body = response.json()["detail"]
    assert "Trust-side storage error" in body
    assert "Resource not found" not in body


def test_download_images_xnat_genuine_404_returns_404_not_500(client):
    """Symmetric counterpart to the local-storage test: a genuine XNAT empty
    response must surface as 404 with an XNAT-shaped detail, never as 500
    with a 'Trust-side storage error' message."""
    xnat_msg = (
        "No DICOM data in XNAT at "
        "http://xnat/data/projects/PROJ1/subjects/SUBJ1/experiments/EXP1/"
        "scans/ALL/resources/NIFTI/files?format=zip: 404 Not Found"
    )
    with (
        patch("imaging_api.routers.download.decrypt", return_value="decrypted-project-id"),
        patch(
            "imaging_api.routers.download.download_and_unzip_images",
            new_callable=AsyncMock,
            side_effect=NotFoundError(xnat_msg),
        ),
    ):
        response = client.post("/download/images/net1", json=_REQUEST_BODY)

    assert response.status_code == 404
    body = response.json()["detail"]
    assert "Resource not found" in body
    assert "No DICOM data in XNAT" in body
    assert "Trust-side storage error" not in body


# --- GET /download/project/{id}: the launcher's lookup, on the fl-client's key ---


def test_project_archive_names_the_xnat_project_as_that_projects_data_account(client):
    project = SimpleNamespace(ID="xnat-1")
    with (
        patch("imaging_api.routers.download.get_project_from_central_hub_project_id", return_value=project) as find,
        patch("imaging_api.routers.download.get_experiments", return_value=[object()]) as experiments,
    ):
        response = client.get("/download/project/hub-1")

    assert response.status_code == 200
    assert response.json() == {"xnat_project_id": "xnat-1", "archived": True}
    headers = {"Cookie": "JSESSIONID=data-hub-1"}  # never the service account: it sees every project
    find.assert_called_once_with("hub-1", headers)
    experiments.assert_called_once_with("xnat-1", headers)


def test_project_archive_says_when_nothing_is_archived_yet(client):
    with (
        patch(
            "imaging_api.routers.download.get_project_from_central_hub_project_id",
            return_value=SimpleNamespace(ID="xnat-1"),
        ),
        patch("imaging_api.routers.download.get_experiments", return_value=[]),
    ):
        assert client.get("/download/project/hub-1").json() == {"xnat_project_id": "xnat-1", "archived": False}


@pytest.mark.parametrize(("error", "status"), [(NotFoundError("no project"), 404), (RuntimeError("two match"), 500)])
def test_project_archive_maps_a_project_xnat_does_not_hold_or_cannot_name(client, error, status):
    with patch("imaging_api.routers.download.get_project_from_central_hub_project_id", side_effect=error):
        response = client.get("/download/project/hub-1")
    assert response.status_code == status
    assert "two match" not in response.text  # XNAT's own words stay in the log


def test_project_archive_takes_the_fl_clients_key_and_refuses_the_trust_internal_one():
    from fastapi.testclient import TestClient

    from imaging_api.config import get_settings
    from imaging_api.main import app
    from imaging_api.utils.internal_auth import fl_client_key

    app.dependency_overrides.clear()  # the real authenticators
    settings = get_settings()
    header = settings.TRUST_INTERNAL_SERVICE_KEY_HEADER
    with (
        patch.object(settings, "TRUST_INTERNAL_SERVICE_KEY", "k"),
        patch(
            "imaging_api.routers.download.get_project_from_central_hub_project_id",
            return_value=SimpleNamespace(ID="xnat-1"),
        ),
        patch("imaging_api.routers.download.get_experiments", return_value=[]),
    ):
        http = TestClient(app)
        assert http.get("/download/project/hub-1", headers={header: fl_client_key("k")}).status_code == 200
        assert http.get("/download/project/hub-1", headers={header: "k"}).status_code == 401
        assert http.delete("/projects/abc", headers={header: fl_client_key("k")}).status_code == 401
