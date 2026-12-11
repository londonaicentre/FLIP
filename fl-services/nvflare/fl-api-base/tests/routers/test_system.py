# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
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

import pytest
from fastapi import status

from fl_api.app import app
from fl_api.routers import system


@pytest.fixture(autouse=True)
def override_session(client, mock_session):
    """Route every system endpoint to conftest's ``mock_session``."""
    app.dependency_overrides[system.get_session] = lambda: mock_session
    yield
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------
# check_server_status
# ---------------------------------------------------------------------


def test_check_server_status(client, mock_session):
    """✅ GET /check_server_status should call check_server_status"""
    mock_session.check_server_status.return_value = {"status": "running", "start_time": 123.0}

    resp = client.get("/check_server_status")
    assert resp.status_code == status.HTTP_200_OK
    mock_session.check_server_status.assert_called_once()
    resp_json = resp.json()
    assert resp_json["status"] == "running"
    assert resp_json["start_time"] == 123.0


# ---------------------------------------------------------------------
# check_client_status
# ---------------------------------------------------------------------


def test_check_client_status_without_targets(client, mock_session):
    """✅ Should call check_client_status(None) when target_type=client and no targets given"""
    mock_session.check_client_status.return_value = [
        {"name": "site-1", "last_connect_time": 123.0, "status": "connected"},
        {"name": "site-2", "last_connect_time": 456.0, "status": "not set"},
    ]

    resp = client.get("/check_client_status")
    assert resp.status_code == status.HTTP_200_OK
    mock_session.check_client_status.assert_called_once_with(None)


def test_check_client_status_with_targets(client, mock_session):
    """✅ Should call check_client_status(targets) when target_type=client and targets given"""
    mock_session.check_client_status.return_value = [
        {"name": "site-1", "last_connect_time": 123.0, "status": "connected"},
    ]

    resp = client.get("/check_client_status", params={"targets": ["site-1"]})
    assert resp.status_code == status.HTTP_200_OK
    mock_session.check_client_status.assert_called_once_with(["site-1"])


# ---------------------------------------------------------------------
# session errors
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "attr", "path"),
    [
        ("GET", "check_server_status", "/check_server_status"),
        ("GET", "check_client_status", "/check_client_status"),
    ],
)
def test_session_error_is_500(client, mock_session, method, attr, path):
    """🚫 A session exception on each route surfaces as HTTP 500 carrying the message."""
    getattr(mock_session, attr).side_effect = Exception("boom")

    resp = client.request(method, path)
    assert resp.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert "boom" in resp.text


# ---------------------------------------------------------------------
# disable_client
# ---------------------------------------------------------------------


def test_disable_client_passes_the_name_to_the_fl_server(client, mock_session):
    resp = client.post("/disable_client/Trust_3")

    assert resp.status_code == status.HTTP_204_NO_CONTENT
    mock_session.disable_client.assert_called_once_with("Trust_3")


@pytest.mark.parametrize("name", ["Trust 3", "Trust_3;shutdown", "a" * 65, "@ALL"])
def test_disable_client_refuses_a_name_that_is_not_a_slot_name(client, mock_session, name):
    resp = client.post(f"/disable_client/{name}")

    assert resp.status_code == 422
    mock_session.disable_client.assert_not_called()
