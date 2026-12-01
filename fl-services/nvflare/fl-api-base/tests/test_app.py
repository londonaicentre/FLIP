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

import importlib
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from fl_api.app import app


def test_index_endpoint(client):
    """Check that the / endpoint responds correctly."""
    response = client.get("/")
    assert response.status_code == 200
    assert "Welcome to the FLIP FL API!" in response.json()["message"]


def test_health_endpoint(client):
    """Check that the /health endpoint responds correctly."""
    response = client.get("/health")
    assert response.status_code == 200
    assert "healthy" in response.json()["status"]


def test_health_names_the_build(client, monkeypatch):
    """/health reports the baked FLIP_RELEASE, so a running FL API can say which build it is."""
    monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
    assert client.get("/health").json()["version"] == "v9.9.9"


def test_openapi_names_the_same_build(monkeypatch):
    """FastAPI reads the version at app construction, so reload the app module under the release."""
    import fl_api.app as app_module

    monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
    try:
        importlib.reload(app_module)
        assert app_module.app.version == "v9.9.9"
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)


DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


@pytest.mark.parametrize("env", [None, "production", "staging"])
def test_route_map_is_not_served_outside_development(monkeypatch, env):
    """The docs routes answer without the FL API key, so they exist only where ENV is development."""
    import fl_api.app as app_module

    if env is None:
        monkeypatch.delenv("ENV", raising=False)
    else:
        monkeypatch.setenv("ENV", env)
    try:
        importlib.reload(app_module)
        unauthenticated = TestClient(app_module.app)  # no `with`: no startup, no FLARE session
        for path in DOCS_PATHS:
            assert unauthenticated.get(path).status_code == 404, path
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)


def test_route_map_is_served_in_development(monkeypatch):
    import fl_api.app as app_module

    monkeypatch.setenv("ENV", "development")
    try:
        importlib.reload(app_module)
        unauthenticated = TestClient(app_module.app)
        for path in DOCS_PATHS:
            assert unauthenticated.get(path).status_code == 200, path
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/get_system_info"),
        ("GET", "/get_connected_client_list"),
        ("GET", "/get_working_directory/site-1"),
        ("POST", "/restart/all"),
        ("POST", "/shutdown/all"),
        ("POST", "/shutdown_system"),
        ("GET", "/download_job/1234"),
        ("POST", "/1234/show_errors/client"),
        ("POST", "/show_stats/server/1234"),
        ("POST", "/reset_errors"),
        ("DELETE", "/delete_job/1234"),
        ("GET", "/get_available_apps_to_upload"),
    ],
)
def test_routes_the_hub_never_calls_are_not_served(client, method, path):
    """The FL API serves only what flip-api calls (fl_service.py), plus health; FLARE admin is the admin console's."""
    assert client.request(method, path).status_code == 404


def test_startup_session_is_created(client):
    """Confirm the session is created once on startup."""
    # Re-resolve: test_openapi_names_the_same_build reloads fl_api.app, so the module-level name may be stale.
    from fl_api.app import app

    assert hasattr(app.state, "session")
    assert app.state.session is not None


def test_unknown_route_returns_404(client):
    """Sanity check for missing routes."""
    res = client.get("/nonexistent")
    assert res.status_code == 404


def test_startup_reports_empty_bundle_allow_list():
    """Startup calls the once-per-process allow-list check, so the boot log carries the warning (FLIP#905)."""
    with (
        patch("fl_api.app.warn_if_bundle_url_allow_list_empty") as warn,
        patch("fl_api.app.create_fl_session", return_value=MagicMock()),
        TestClient(app),
    ):
        warn.assert_called_once_with()


def test_startup_refuses_a_malformed_bundle_allow_list(monkeypatch):
    """A BUNDLE_URL_ALLOWED_ORIGINS entry that is not a bare origin fails the boot, not the first fetch (#1291)."""
    monkeypatch.setenv("BUNDLE_URL_ALLOWED_ORIGINS", "s3.eu-west-2.amazonaws.com")
    with (
        patch("fl_api.app.create_fl_session", return_value=MagicMock()),
        pytest.raises(ValueError, match="not a bare scheme://host"),
        TestClient(app),
    ):
        pass
