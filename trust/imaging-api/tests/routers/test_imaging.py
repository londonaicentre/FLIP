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

import pytest

from imaging_api.routers.schemas import (
    ImportStudy,
    ImportStudyRequest,
    ImportStudyResponse,
    PacsStatus,
    Patient,
    RegisteredPacsStatus,
    Study,
)
from imaging_api.utils.exceptions import NotFoundError


def _pacs_status(pacs_id: int) -> PacsStatus:
    return PacsStatus(
        pacsId=pacs_id,
        successful=True,
        pingTime=123,
        created=1610000000,
        enabled=True,
        timestamp=1610001234,
        id=pacs_id,
        disabled=0,
    )


def _import_body() -> dict:
    return ImportStudyRequest(
        projectId="TEST123",
        pacsId=1,
        studies=[ImportStudy(studyInstanceUid="1.2.3", accessionNumber="ACC123")],
    ).model_dump(by_alias=True)


def test_ping_pacs_success(client):
    pacs_id = 1

    with patch("imaging_api.routers.imaging.ping_pacs") as mock_ping_pacs:
        mock_ping_pacs.return_value = _pacs_status(pacs_id)

        response = client.get(f"/imaging/ping_pacs/{pacs_id}")

        assert response.status_code == 200
        data = response.json()
        assert data["pacsId"] == pacs_id
        assert data["successful"] is True
        assert data["enabled"] is True


def test_ping_pacs_failure(client):
    pacs_id = 2
    error_message = f"PACS with ID '{pacs_id}' not found."

    with patch("imaging_api.routers.imaging.ping_pacs") as mock_ping_pacs:
        mock_ping_pacs.side_effect = NotFoundError(error_message)

        response = client.get(f"/imaging/ping_pacs/{pacs_id}")

        assert response.status_code == 404
        assert error_message in response.json()["detail"]


def test_ping_pacs_without_id_resolves_the_registration(client):
    """trust-api's health probe calls this route: it must not have to know the id XNAT assigned."""
    with (
        patch("imaging_api.routers.imaging.ping_registered_pacs") as mock_ping_registered,
        patch("imaging_api.routers.imaging.ping_pacs") as mock_ping_pacs,
    ):
        mock_ping_registered.return_value = _pacs_status(7)

        response = client.get("/imaging/ping_pacs")

        assert response.status_code == 200
        assert mock_ping_registered.called, "the id was not resolved from XNAT"
        assert not mock_ping_pacs.called, "bypassed the ping that resolves the default PACS"
        assert response.json()["pacsId"] == 7


def test_ping_pacs_with_explicit_id_does_not_resolve(client):
    """The by-id route still means that specific registration."""
    with (
        patch("imaging_api.routers.imaging.ping_registered_pacs") as mock_ping_registered,
        patch("imaging_api.routers.imaging.ping_pacs") as mock_ping_pacs,
    ):
        mock_ping_pacs.return_value = _pacs_status(3)

        response = client.get("/imaging/ping_pacs/3")

        assert response.status_code == 200
        assert not mock_ping_registered.called, "an explicit id was overridden by the resolved one"
        assert mock_ping_pacs.call_args[0][0] == 3


def test_query_by_accession_number_success(client):
    mock_study = Study(
        studyInstanceUid="1.2.3",
        studyDescription="Head MRI",
        accessionNumber="ACC123",
        studyDate="2023-01-01",
        modalitiesInStudy=["MR"],
        referringPhysicianName="Dr. Smith",
        patient=Patient(
            id="NHS 123456",
            name="John Doe",
            sex="M",
        ),
    )

    with patch("imaging_api.routers.imaging.query_by_accession_number", return_value=[mock_study]):
        response = client.get(
            "/imaging/query_by_accession_number",
            params={"accession_number": "ACC123"},
        )

    assert response.status_code == 200
    assert response.json()[0]["accessionNumber"] == "ACC123"


def test_query_by_accession_number_not_found(client):
    accession_number = "ACC123"
    message = f"No studies found for accession number: {accession_number}"

    with patch(
        "imaging_api.routers.imaging.query_by_accession_number",
        side_effect=NotFoundError(message),
    ):
        response = client.get(
            "/imaging/query_by_accession_number",
            params={"accession_number": accession_number},
        )

    assert response.status_code == 404
    assert message in response.json()["detail"]


def test_queue_image_import_request_success(client):
    mock_response = [
        ImportStudyResponse(
            id=1,
            pacsId=1,
            status="QUEUED",
            accessionNumber="ACC123",
            queuedTime=1234567890,
            created=1234567890,
            priority=1,
        )
    ]

    with patch("imaging_api.routers.imaging.queue_image_import_request", return_value=mock_response):
        response = client.post(
            "/imaging/queue_image_import_request",
            json=_import_body(),
        )

    assert response.status_code == 200
    assert response.json()[0]["status"] == "QUEUED"


def test_queue_image_import_request_not_found(client):
    with patch(
        "imaging_api.routers.imaging.queue_image_import_request",
        side_effect=NotFoundError("No studies found on PACS with the study instance UID(s) provided"),
    ):
        response = client.post(
            "/imaging/queue_image_import_request",
            json=_import_body(),
        )

    assert response.status_code == 404
    assert "No studies found on PACS with the study instance UID(s) provided" in response.json()["detail"]


@pytest.mark.parametrize(
    ("service", "method", "url", "kwargs"),
    [
        ("ping_pacs", "get", "/imaging/ping_pacs/1", {}),
        ("ping_registered_pacs", "get", "/imaging/ping_pacs", {}),
        (
            "query_by_accession_number",
            "get",
            "/imaging/query_by_accession_number",
            {"params": {"accession_number": "A"}},
        ),
        (
            "queue_image_import_request",
            "post",
            "/imaging/queue_image_import_request",
            {"json": {"projectId": "P", "studies": [{"studyInstanceUid": "1.2.3", "accessionNumber": "A"}]}},
        ),
    ],
)
def test_unexpected_service_error_is_a_500_with_the_message(client, service, method, url, kwargs):
    with patch(f"imaging_api.routers.imaging.{service}", side_effect=RuntimeError("XNAT unreachable")):
        response = getattr(client, method)(url, **kwargs)

    assert response.status_code == 500
    assert response.json()["detail"] == "XNAT unreachable"


def test_ping_pacs_without_id_lists_every_registered_pacs(client):
    """The default PACS's fields stay where callers read them; the list is beside them (FLIP#2015)."""
    status = _pacs_status(9)
    status.registered = [
        RegisteredPacsStatus(pacsId=7, aeTitle="ORTHANC", default=False, successful=False),
        RegisteredPacsStatus(pacsId=9, aeTitle="HOSPITAL_PACS", default=True, successful=True),
    ]
    with patch("imaging_api.routers.imaging.ping_registered_pacs", return_value=status):
        response = client.get("/imaging/ping_pacs")

    assert response.status_code == 200
    data = response.json()
    assert (data["pacsId"], data["successful"]) == (9, True)
    assert data["registered"] == [
        {"pacsId": 7, "aeTitle": "ORTHANC", "default": False, "successful": False},
        {"pacsId": 9, "aeTitle": "HOSPITAL_PACS", "default": True, "successful": True},
    ]
