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

"""A trust whose cohort task FAILED is served as failed by ``GET /api/cohort/{query_id}`` (issue #1699).

Both ways a cohort task fails without the trust posting a cohort result are driven against Postgres:
the trust reporting ``success=false`` on its task, and stale-task recovery giving up on the task.
"""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlmodel import Session

from flip_api.auth.access_manager import authenticate_trust
from flip_api.config import get_settings
from flip_api.db.models.main_models import Queries, Trust, TrustTask
from flip_api.domain.schemas.status import TaskStatus, TaskType
from flip_api.main import app
from flip_api.private_services.stale_task_recovery import recover_stale_tasks
from tests.integration.conftest import admin_user, override_verify_token_as

_FAILURE_TEXT = "Invalid payload: failed authentication"


def _trust(session: Session, name: str) -> Trust:
    trust = Trust(name=name)
    session.add(trust)
    session.commit()
    session.refresh(trust)
    return trust


def _query(session: Session) -> Queries:
    query_row = Queries(name="failed-trust", query="SELECT 1", created_by=uuid4())
    session.add(query_row)
    session.commit()
    session.refresh(query_row)
    return query_row


def _task(session: Session, trust: Trust, query_row: Queries, **fields) -> TrustTask:
    task = TrustTask(
        trust_id=trust.id,
        task_type=TaskType.COHORT_QUERY,
        query_id=query_row.id,
        payload="{}",
        status=TaskStatus.IN_PROGRESS,
        **fields,
    )
    session.add(task)
    session.commit()
    session.refresh(task)
    return task


def _report_failure(client: TestClient, trust: Trust, task: TrustTask) -> None:
    app.dependency_overrides[authenticate_trust] = lambda: trust
    try:
        response = client.post(
            f"/api/tasks/{task.id}/result",
            json={"success": False, "result": json.dumps({"error": _FAILURE_TEXT})},
        )
    finally:
        app.dependency_overrides.pop(authenticate_trust, None)
    assert response.status_code == 200, response.text


def _results(client: TestClient, session: Session, query_row: Queries):
    override_verify_token_as(admin_user(session))
    return client.get(f"/api/cohort/{query_row.id}")


def test_a_trust_reporting_its_task_failed_is_served_as_failed(client, session):
    failing, running = _trust(session, "Failing Trust"), _trust(session, "Running Trust")
    query_row = _query(session)
    failed_task = _task(session, failing, query_row)
    _task(session, running, query_row)

    assert _results(client, session, query_row).status_code == 202

    _report_failure(client, failing, failed_task)

    response = _results(client, session, query_row)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trustFailed"] == [str(failing.id)]
    assert body["recordCount"] == 0
    assert "authentication" not in response.text


def test_a_task_stale_recovery_gives_up_on_is_served_as_failed(client, session):
    trust = _trust(session, "Silent Trust")
    query_row = _query(session)
    _task(
        session,
        trust,
        query_row,
        retry_count=get_settings().TASK_MAX_RETRIES,
        updated_at=datetime.now(timezone.utc) - timedelta(minutes=get_settings().TASK_STALE_TIMEOUT_MINUTES + 5),
    )

    assert recover_stale_tasks(session) == 1

    response = _results(client, session, query_row)
    assert response.status_code == 200, response.text
    assert response.json()["trustFailed"] == [str(trust.id)]


def test_a_query_every_trust_answered_or_failed_is_complete(client, session):
    failing, answering = _trust(session, "Failing Trust"), _trust(session, "Answering Trust")
    query_row = _query(session)
    failed_task = _task(session, failing, query_row)
    _task(session, answering, query_row)

    _report_failure(client, failing, failed_task)
    app.dependency_overrides[authenticate_trust] = lambda: answering
    try:
        posted = client.post(
            "/api/cohort/results",
            json={
                "query_id": str(query_row.id),
                "trust_id": str(answering.id),
                "created": "2026-12-06",
                "record_count": 12,
                "data": [],
            },
        )
    finally:
        app.dependency_overrides.pop(authenticate_trust, None)
    assert posted.status_code == 200, posted.text

    response = _results(client, session, query_row)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trustRecordCounts"] == {str(answering.id): 12}
    assert body["trustFailed"] == [str(failing.id)]
