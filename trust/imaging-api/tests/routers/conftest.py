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
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from imaging_api.main import app
from imaging_api.utils.auth import get_xnat_auth_headers
from imaging_api.utils.internal_auth import authenticate_fl_client, authenticate_internal_service


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def override_auth_headers():
    # Bypass the XNAT cookie fetch and both trust-internal key checks;
    # router behaviour is the unit under test here, not the auth layer (see
    # tests/utils/test_internal_auth.py for direct coverage of the auth dependency).
    app.dependency_overrides[get_xnat_auth_headers] = lambda: {"Cookie": "JSESSIONID=fake"}
    app.dependency_overrides[authenticate_internal_service] = lambda: None
    app.dependency_overrides[authenticate_fl_client] = lambda: None
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def data_accounts():
    """The XNAT data accounts (FLIP#2011) without an XNAT: the data routes get a session whose cookie names the
    project it belongs to, so a test can tell which identity a route used, and the calls that set an account up or
    disable it are recorded. tests/services/test_data_account.py covers the accounts themselves."""
    with (
        patch("imaging_api.routers.download.data_headers", side_effect=_data_session),
        patch("imaging_api.routers.upload.data_headers", side_effect=_data_session),
        patch("imaging_api.routers.projects.data_account.ensure_account") as ensure,
        patch("imaging_api.routers.projects.data_account.disable_account") as disable,
    ):
        yield SimpleNamespace(ensure=ensure, disable=disable)


def _data_session(central_hub_project_id: str) -> dict[str, str]:
    return {"Cookie": f"JSESSIONID=data-{central_hub_project_id}"}
