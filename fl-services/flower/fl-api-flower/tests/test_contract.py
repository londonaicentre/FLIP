# Copyright (c) 2026 Flower Labs GmbH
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

import pytest
from fastapi.testclient import TestClient

from fl_api import app as app_module
from fl_api.schemas import HealthResponse

DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")


@pytest.fixture
def dev_client(monkeypatch):
    """A client on the app as built under ENV=development, the only place its route map is served."""
    monkeypatch.setenv("ENV", "development")
    try:
        importlib.reload(app_module)
        yield TestClient(app_module.app)  # the docs routes need no key
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)


def _ok_schema(spec: dict, path: str, method: str) -> dict:
    """The JSON schema of a route's 200 response."""
    return spec["paths"][path][method]["responses"]["200"]["content"]["application/json"]["schema"]


def test_docs_and_openapi_contract(dev_client):
    docs_response = dev_client.get("/docs")
    openapi_response = dev_client.get("/openapi.json")

    assert docs_response.status_code == 200
    assert "Swagger UI" in docs_response.text
    assert openapi_response.status_code == 200

    spec = openapi_response.json()
    for path in (
        "/health",
        "/register_node",
        "/check_server_status",
        "/check_client_status",
        "/list_runs",
        "/submit_run/{job_folder}",
        "/submit_tutorial/{tutorial_name}",
        "/abort_run/{run_id}",
        "/upload_app/{model_id}",
    ):
        assert path in spec["paths"]

    assert _ok_schema(spec, "/health", "get")["$ref"] == "#/components/schemas/HealthResponse"
    assert _ok_schema(spec, "/check_server_status", "get")["$ref"] == "#/components/schemas/ServerInfoModel"
    assert _ok_schema(spec, "/check_client_status", "get")["items"]["$ref"] == "#/components/schemas/ClientInfoModel"
    assert _ok_schema(spec, "/list_runs", "get")["items"]["$ref"] == "#/components/schemas/JobMetadata"
    assert _ok_schema(spec, "/submit_run/{job_folder}", "post")["type"] == "string"
    assert _ok_schema(spec, "/abort_run/{run_id}", "delete")["$ref"] == "#/components/schemas/JobMetadata"


@pytest.mark.parametrize("env", [None, "production", "staging"])
def test_route_map_is_not_served_outside_development(monkeypatch, env):
    """The docs routes answer without the FL API key, so they exist only where ENV is development."""
    if env is None:
        monkeypatch.delenv("ENV", raising=False)
    else:
        monkeypatch.setenv("ENV", env)
    try:
        importlib.reload(app_module)
        unauthenticated = TestClient(app_module.app)
        for path in DOCS_PATHS:
            assert unauthenticated.get(path).status_code == 404, path
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)


def test_redoc_is_served_in_development(dev_client):
    assert dev_client.get("/redoc").status_code == 200


def test_health_success(client):
    response = client.get("/health")

    assert response.status_code == 200
    HealthResponse.model_validate(response.json())


def test_health_names_the_build(client, monkeypatch):
    """/health reports the baked FLIP_RELEASE, so a running FL API can say which build it is."""
    monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
    assert client.get("/health").json()["version"] == "v9.9.9"


def test_openapi_names_the_same_build(monkeypatch):
    """FastAPI reads the version at app construction, so reload the app module under the release."""
    monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
    try:
        importlib.reload(app_module)
        assert app_module.app.version == "v9.9.9"
    finally:
        monkeypatch.undo()
        importlib.reload(app_module)
