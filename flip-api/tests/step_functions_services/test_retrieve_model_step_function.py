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
from fastapi import HTTPException
from fastapi.testclient import TestClient

from flip_api.domain.interfaces.model import IModelResponse
from flip_api.main import app
from flip_api.step_functions_services.retrieve_model_step_function import (
    get_session,
    verify_token,
)

client = TestClient(app)


@pytest.fixture
def model_id():
    return uuid4()


@pytest.fixture
def mock_model_response(model_id):
    return IModelResponse(
        model_id=model_id,
        model_name="Test Model",
        model_description="This is a test model",
        project_id=uuid4(),
        status="RUNNING",
        query=None,
        files=[],
    ).model_dump(mode="json", by_alias=True)


@pytest.fixture(autouse=True)
def override_dependencies():
    mock_session = MagicMock()
    user_id = uuid4()

    app.dependency_overrides[get_session] = lambda: mock_session
    app.dependency_overrides[verify_token] = lambda: user_id

    yield mock_session, user_id

    app.dependency_overrides = {}


RETRIEVE_MODEL = "flip_api.step_functions_services.retrieve_model_step_function.retrieve_model"


@patch(RETRIEVE_MODEL)
def test_retrieve_model_success(mock_retrieve_model, model_id, mock_model_response, override_dependencies):
    mock_session, user_id = override_dependencies
    mock_retrieve_model.return_value = mock_model_response

    response = client.post(f"/api/step/model/{model_id}")

    assert response.status_code == 200
    assert response.json() == mock_model_response
    mock_retrieve_model.assert_called_once_with(model_id=model_id, db=mock_session, user_id=user_id)


@pytest.mark.parametrize("status_code", [403, 404])
@patch(RETRIEVE_MODEL)
def test_refusal_writes_nothing(mock_retrieve_model, status_code, model_id, override_dependencies):
    """A refused or unknown model reaches retrieve_model's access check with nothing written first (#2289)."""
    mock_session, _ = override_dependencies
    mock_retrieve_model.side_effect = HTTPException(status_code=status_code, detail="refused")

    response = client.post(f"/api/step/model/{model_id}")

    assert response.status_code == status_code
    assert response.json()["detail"] == "refused"
    mock_session.commit.assert_not_called()
    mock_session.add.assert_not_called()


@patch(RETRIEVE_MODEL)
def test_retrieve_model_raises_exception(mock_retrieve_model, model_id):
    mock_retrieve_model.side_effect = Exception("Database connection error")

    response = client.post(f"/api/step/model/{model_id}")

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error"
    assert "Database connection error" not in response.json()["detail"]
