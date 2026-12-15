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

import inspect
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from imaging_api.config import get_settings
from imaging_api.routers.schemas import CentralHubProject, Project
from imaging_api.utils.exceptions import AlreadyExistsError, NotFoundError

TEST_XNAT_PROJECT_ID = "dc5c1758-1a4d-4fca-80ce-fa208d11874d"


@pytest.fixture
def mock_project():
    return Project(
        ID=TEST_XNAT_PROJECT_ID,
        secondary_ID="TEST",
        name="Test Project",
        description="A test project",
        pi_firstname="John",
        pi_lastname="Doe",
        URI=f"/projects/{TEST_XNAT_PROJECT_ID}",
    )


_SAMPLE_PROJECT = Project(
    pi_firstname="John",
    secondary_ID="hub-123",
    pi_lastname="Doe",
    name="Test Project",
    description="A test project",
    ID="PROJ1",
    URI="/data/projects/PROJ1",
)


# ── Event subscription tests (async, direct function call) ──


@pytest.mark.asyncio
@pytest.mark.parametrize("dicom_to_nifti", [True, False])
@patch("imaging_api.routers.projects.retrieve_images_for_project")
@patch("imaging_api.routers.projects.add_central_hub_users_to_project")
@patch("imaging_api.routers.projects.create_project_event_subscription")
@patch("imaging_api.routers.projects.set_project_prearchive_settings")
@patch("imaging_api.routers.projects.create_project")
@patch("imaging_api.routers.projects.to_create_project")
@patch("imaging_api.routers.projects.get_xnat_auth_headers")
async def test_create_project_event_subscription_active_matches_dicom_to_nifti(
    mock_auth,
    mock_to_create,
    mock_create,
    mock_prearchive,
    mock_event_sub,
    mock_add_users,
    mock_retrieve,
    mock_project,
    dicom_to_nifti,
):
    """create_project_event_subscription active flag should match dicom_to_nifti."""
    mock_to_create.return_value = MagicMock(id="TEST", secondary_id="TEST", name="Test", description="")
    mock_create.return_value = mock_project
    mock_add_users.return_value = ([], [])

    central_hub_project = CentralHubProject(
        project_id=uuid4(),
        trust_id=uuid4(),
        project_name="Test Project",
        query="SELECT * FROM studies",
        users=[],
        dicom_to_nifti=dicom_to_nifti,
    )

    from imaging_api.routers.projects import create_project_from_central_hub_project

    headers = {"Cookie": "JSESSIONID=mock"}
    background_tasks = MagicMock()
    create_project_from_central_hub_project(central_hub_project, headers, background_tasks)

    mock_event_sub.assert_called_once_with(TEST_XNAT_PROJECT_ID, get_settings().DCM2NIIX_IMAGE, dicom_to_nifti, headers)


@patch("imaging_api.routers.projects.retrieve_images_for_project")
@patch("imaging_api.routers.projects.add_central_hub_users_to_project", return_value=([], []))
@patch("imaging_api.routers.projects.create_project_event_subscription")
@patch("imaging_api.routers.projects.set_project_prearchive_settings")
@patch("imaging_api.routers.projects.create_project")
def test_a_project_from_the_hub_gets_the_xnat_data_account(
    mock_create, mock_prearchive, mock_event_sub, mock_add_users, mock_retrieve, mock_project, data_accounts
):
    """FLIP#2011: the new project gets its data account, set up on the provisioning session."""
    mock_create.return_value = mock_project
    central_hub_project = CentralHubProject(
        project_id=uuid4(), trust_id=uuid4(), project_name="Test Project", query="SELECT 1", users=[]
    )

    from imaging_api.routers.projects import create_project_from_central_hub_project

    headers = {"Cookie": "JSESSIONID=admin"}
    create_project_from_central_hub_project(central_hub_project, headers, MagicMock())

    data_accounts.ensure.assert_called_once_with(mock_project, headers)


@patch("imaging_api.routers.projects.retrieve_images_for_project")
@patch("imaging_api.routers.projects.add_central_hub_users_to_project", return_value=([], []))
@patch("imaging_api.routers.projects.create_project_event_subscription")
@patch("imaging_api.routers.projects.set_project_prearchive_settings")
@patch("imaging_api.routers.projects.create_project")
def test_a_data_account_that_cannot_be_set_up_does_not_stop_the_project(
    mock_create, mock_prearchive, mock_event_sub, mock_add_users, mock_retrieve, mock_project, data_accounts
):
    """The project, its users and the PACS pull go ahead, and the state brings the reconcile task's next pass."""
    from imaging_api.services import data_account

    mock_create.return_value = mock_project
    data_accounts.ensure.side_effect = Exception("XNAT 500")
    central_hub_project = CentralHubProject(
        project_id=uuid4(), trust_id=uuid4(), project_name="Test Project", query="SELECT 1", users=[]
    )

    from imaging_api.routers.projects import create_project_from_central_hub_project

    background_tasks = MagicMock()
    created = create_project_from_central_hub_project(central_hub_project, {}, background_tasks)

    assert str(created.ID) == TEST_XNAT_PROJECT_ID
    mock_add_users.assert_called_once()
    background_tasks.add_task.assert_called_once()
    assert data_account.state() == data_account.DataAccountState.UNAVAILABLE


@patch("imaging_api.routers.projects.add_central_hub_users_to_project", return_value=([], []))
@patch("imaging_api.routers.projects.create_project_event_subscription")
@patch("imaging_api.routers.projects.set_project_prearchive_settings")
@patch("imaging_api.routers.projects.create_project")
@patch("imaging_api.routers.projects.get_settings")
def test_a_snowflake_node_creates_the_project_without_an_event_subscription(
    mock_settings, mock_create, mock_prearchive, mock_event_sub, mock_add_users, mock_project
):
    """The subscription launches dcm2niix through XNAT's Container Service, which a Snowflake
    node does not run: creating it raised, the project answered 500 and no image was pulled."""
    mock_settings.return_value.CONVERTER_BACKEND = "snowflake"
    mock_create.return_value = mock_project
    central_hub_project = CentralHubProject(
        project_id=uuid4(), trust_id=uuid4(), project_name="Test Project", query="SELECT 1", users=[]
    )

    from imaging_api.routers.projects import create_project_from_central_hub_project

    background_tasks = MagicMock()
    create_project_from_central_hub_project(central_hub_project, {"Cookie": "JSESSIONID=mock"}, background_tasks)

    mock_event_sub.assert_not_called()
    background_tasks.add_task.assert_called_once()


def test_create_project_from_central_hub_project_runs_in_the_threadpool():
    """Its XNAT calls block; as a coroutine they would stall the single event loop, /health included."""
    from imaging_api.routers.projects import create_project_from_central_hub_project

    assert not inspect.iscoroutinefunction(create_project_from_central_hub_project)


# ── DELETE /projects/{project_id} ──


def test_delete_project_success(client):
    with patch(
        "imaging_api.routers.projects.delete_project",
        new_callable=AsyncMock,
        return_value=_SAMPLE_PROJECT,
    ):
        response = client.delete("/projects/PROJ1")

    assert response.status_code == 200


def test_deleting_a_project_disables_its_data_account(client, data_accounts):
    """FLIP#2011: on the provisioning session; a failure there does not fail the delete, the project is gone."""
    data_accounts.disable.side_effect = Exception("XNAT 500")
    with patch("imaging_api.routers.projects.delete_project", new_callable=AsyncMock, return_value=_SAMPLE_PROJECT):
        response = client.delete("/projects/PROJ1")

    assert response.status_code == 200
    data_accounts.disable.assert_called_once_with(_SAMPLE_PROJECT, {"Cookie": "JSESSIONID=fake"})


# ── Service errors map to HTTP status ──

_HUB_CREATE = "/projects/create-project-from-central-hub-project"
_HUB_PROJECT = {"project_id": str(uuid4()), "trust_id": str(uuid4()), "project_name": "Test", "query": "SELECT 1"}

_ERROR_CASES = [
    pytest.param(
        "create_project",
        "POST",
        _HUB_CREATE,
        AlreadyExistsError("Project already exists"),
        400,
        id="create_project_already_exists",
    ),
    pytest.param("create_project", "POST", _HUB_CREATE, Exception("XNAT error"), 500, id="create_project_error"),
    pytest.param(
        "delete_project",
        "DELETE",
        "/projects/BAD_PROJ",
        NotFoundError("Project not found"),
        404,
        id="delete_project_not_found",
    ),
    pytest.param(
        "delete_project", "DELETE", "/projects/PROJ1", Exception("XNAT error"), 500, id="delete_project_error"
    ),
]


@pytest.mark.parametrize(("target", "method", "path", "exc", "status"), _ERROR_CASES)
def test_service_error_maps_to_status(client, target, method, path, exc, status):
    # Only delete_project, which the router awaits, needs an AsyncMock.
    extra = {"new_callable": AsyncMock} if target == "delete_project" else {}
    with patch(f"imaging_api.routers.projects.{target}", side_effect=exc, **extra):
        response = client.request(method, path, json=_HUB_PROJECT if method == "POST" else None)

    assert response.status_code == status
