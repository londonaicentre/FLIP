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

"""POST /api/step/model/{id} must not tell a caller without access whether a model exists (#2289)."""

from uuid import uuid4

from fastapi.testclient import TestClient

from tests.integration.conftest import admin_user, override_verify_token_as
from tests.integration.test_all_models_endpoint import _add_model, _add_project

STEP_MODEL_URL = "/api/step/model"


def test_unknown_and_inaccessible_models_look_the_same(client: TestClient, session, project_factory, model_factory):
    owner_id, outsider_id, unknown_id = uuid4(), uuid4(), uuid4()
    project = _add_project(session, project_factory, owner_id=owner_id)
    model = _add_model(session, model_factory, project_id=project.id, owner_id=owner_id)

    override_verify_token_as(outsider_id)
    inaccessible = client.post(f"{STEP_MODEL_URL}/{model.id}")
    unknown = client.post(f"{STEP_MODEL_URL}/{unknown_id}")

    assert inaccessible.status_code == unknown.status_code == 403
    # The detail names the requested id; apart from that the two answers are identical.
    assert inaccessible.json()["detail"].replace(str(model.id), "<id>") == unknown.json()["detail"].replace(
        str(unknown_id), "<id>"
    )


def test_unknown_model_is_404_for_a_caller_with_access(client: TestClient, session):
    override_verify_token_as(admin_user(session))

    response = client.post(f"{STEP_MODEL_URL}/{uuid4()}")

    assert response.status_code == 404
