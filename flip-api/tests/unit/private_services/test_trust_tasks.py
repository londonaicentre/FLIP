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

"""Trust ↔ hub endpoint tests.

Identity comes from ``Depends(authenticate_trust)``, which returns the resolved
``Trust`` row. Routes are key-only (no ``{trust_name}`` segment).
"""

import hashlib
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from flip_api.auth.access_manager import authenticate_trust
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Trust, TrustTask
from flip_api.domain.schemas.private import TrustHeartbeatInput
from flip_api.domain.schemas.status import TaskStatus, TaskType
from flip_api.main import app

client = TestClient(app)

TRUST_NAME = "Trust_1"


@pytest.fixture
def trust_id():
    return uuid4()


@pytest.fixture
def task_id():
    return uuid4()


@pytest.fixture
def mock_trust(trust_id):
    """A Trust row the auth dependency would return for a valid key."""
    trust = MagicMock(spec=Trust)
    trust.id = trust_id
    trust.name = TRUST_NAME
    return trust


@pytest.fixture
def mock_auth(mock_trust):
    """Override auth so every request resolves to ``mock_trust``."""
    app.dependency_overrides[authenticate_trust] = lambda: mock_trust
    yield
    app.dependency_overrides.pop(authenticate_trust, None)


@pytest.fixture
def mock_pending_tasks(trust_id):
    """Two PENDING tasks owned by ``trust_id``."""
    return [
        TrustTask(
            id=uuid4(),
            trust_id=trust_id,
            task_type=TaskType.COHORT_QUERY,
            payload='{"query": "SELECT 1"}',
            status=TaskStatus.PENDING,
            created_at=datetime.now(timezone.utc),
        ),
        TrustTask(
            id=uuid4(),
            trust_id=trust_id,
            task_type=TaskType.CREATE_IMAGING,
            payload='{"project_id": "123"}',
            status=TaskStatus.PENDING,
            created_at=datetime.now(timezone.utc),
        ),
    ]


def _mock_task_owned_by(owner_trust_id, task_id, task_type=TaskType.COHORT_QUERY):
    """A mock TrustTask in ``IN_PROGRESS`` owned by ``owner_trust_id``."""
    task = MagicMock(spec=TrustTask)
    task.id = task_id
    task.trust_id = owner_trust_id
    task.status = TaskStatus.IN_PROGRESS
    task.task_type = task_type
    return task


# ---- GET /tasks/pending (canonical key-only route) ----


def test_get_pending_tasks_returns_tasks_with_identity(mock_pending_tasks, mock_auth, mock_trust):
    """The response carries the resolved {trust_id, trust_name} + the tasks list."""
    mock_db = MagicMock()
    mock_db.exec.return_value.all.return_value = mock_pending_tasks
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.get("/api/tasks/pending")

    assert response.status_code == 200
    data = response.json()
    assert data["trust_id"] == str(mock_trust.id)
    assert data["trust_name"] == TRUST_NAME
    assert len(data["tasks"]) == 2
    assert data["tasks"][0]["task_type"] == "cohort_query"
    assert data["tasks"][1]["task_type"] == "create_imaging"
    for task in mock_pending_tasks:
        assert task.status == TaskStatus.IN_PROGRESS
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


def test_get_pending_tasks_seals_each_payload_for_its_task_type(mock_pending_tasks, mock_auth, mock_trust):
    """``task_type`` rides beside the payload unauthenticated, so it is bound into the tag instead."""
    from cryptography.exceptions import InvalidTag

    from flip_api.utils.encryption import decrypt, task_context

    mock_db = MagicMock()
    mock_db.exec.return_value.all.return_value = mock_pending_tasks
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.get("/api/tasks/pending")

    assert response.status_code == 200
    for sent, task in zip(response.json()["tasks"], mock_pending_tasks, strict=True):
        assert decrypt(sent["payload"], context=task_context(sent["task_type"])) == task.payload
        with pytest.raises(InvalidTag):
            decrypt(sent["payload"], context=task_context("delete_imaging"))

    app.dependency_overrides.pop(get_session, None)


def test_get_pending_tasks_empty(mock_auth, mock_trust):
    """No queued tasks — handler still returns the identity block."""
    mock_db = MagicMock()
    mock_db.exec.return_value.all.return_value = []
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.get("/api/tasks/pending")

    assert response.status_code == 200
    data = response.json()
    assert data["trust_id"] == str(mock_trust.id)
    assert data["trust_name"] == TRUST_NAME
    assert data["tasks"] == []

    app.dependency_overrides.pop(get_session, None)


def test_get_pending_tasks_requires_auth():
    """No auth override + no API key header → 401 from the dependency."""
    app.dependency_overrides.pop(authenticate_trust, None)
    app.dependency_overrides[get_session] = lambda: MagicMock()

    response = client.get("/api/tasks/pending")

    assert response.status_code == 401
    app.dependency_overrides.pop(get_session, None)


# ---- POST /tasks/{task_id}/result (canonical key-only route) ----


def test_submit_task_result_success(trust_id, task_id, mock_auth, mock_trust):
    """A successful submission marks the task COMPLETED and includes identity."""
    mock_task = _mock_task_owned_by(trust_id, task_id)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(
        f"/api/tasks/{task_id}/result",
        json={"success": True, "result": '{"data": "test"}'},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["trust_id"] == str(mock_trust.id)
    assert data["trust_name"] == TRUST_NAME
    assert mock_task.status == TaskStatus.COMPLETED
    assert mock_task.result == '{"data": "test"}'
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


def test_submit_task_result_failure(trust_id, task_id, mock_auth):
    """A failed submission marks the task FAILED."""
    mock_task = _mock_task_owned_by(trust_id, task_id)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": False, "result": None})

    assert response.status_code == 200
    assert mock_task.status == TaskStatus.FAILED
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize("task_type", [TaskType.COHORT_QUERY, TaskType.PERSIST_COHORT])
@pytest.mark.parametrize(
    ("reported", "stored"),
    [
        (
            json.dumps({"error": "400: The table 'ROWMARK7' does not exist.", "status_code": 400}),
            {"error": "internal_error", "status_code": 400},
        ),
        (json.dumps({"error": "500: query_failed", "status_code": 500}), {"error": "query_failed", "status_code": 500}),
        (json.dumps({"error": 'relation "ROWMARK7" does not exist'}), {"error": "internal_error"}),
        ("ROWMARK7 is not JSON", {"error": "internal_error"}),
        (json.dumps(["ROWMARK7"]), {"error": "internal_error"}),
        (None, {"error": "internal_error"}),
    ],
    ids=["status-and-text", "known-category", "text-only", "not-json", "not-an-object", "empty"],
)
def test_failed_cohort_task_result_is_stored_as_a_category(trust_id, task_id, mock_auth, task_type, reported, stored):
    """The error text a trust reports for a task that ran cohort SQL is not kept, only its category."""
    mock_task = _mock_task_owned_by(trust_id, task_id, task_type)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": False, "result": reported})

    assert response.status_code == 200
    assert mock_task.status == TaskStatus.FAILED
    assert json.loads(mock_task.result) == stored
    assert "ROWMARK7" not in mock_task.result

    app.dependency_overrides.pop(get_session, None)


def test_failed_result_of_another_task_type_is_stored_as_sent(trust_id, task_id, mock_auth):
    """Imaging failures keep their text: the hub reads a status code out of it (FLIP#1022)."""
    mock_task = _mock_task_owned_by(trust_id, task_id, TaskType.GET_IMAGING_STATUS)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    reported = json.dumps({"error": "404: project not found"})
    response = client.post(f"/api/tasks/{task_id}/result", json={"success": False, "result": reported})

    assert response.status_code == 200
    assert mock_task.result == reported

    app.dependency_overrides.pop(get_session, None)


def test_submit_task_result_not_found(mock_auth):
    """An unknown task id → 404."""
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = None
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{uuid4()}/result", json={"success": True})

    assert response.status_code == 404
    app.dependency_overrides.pop(get_session, None)


def test_submit_task_result_conflict_when_not_in_progress(trust_id, task_id, mock_auth):
    """A task already terminated → 409."""
    mock_task = _mock_task_owned_by(trust_id, task_id)
    mock_task.status = TaskStatus.COMPLETED
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": True})

    assert response.status_code == 409
    assert "not in progress" in response.json()["detail"]
    app.dependency_overrides.pop(get_session, None)


def test_submit_task_result_forbidden_for_other_trusts_task(task_id, mock_auth):
    """A task owned by a different trust → 403; the API key alone is not enough."""
    other_trust_id = uuid4()
    mock_task = _mock_task_owned_by(other_trust_id, task_id)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": True})

    assert response.status_code == 403
    assert "does not belong" in response.json()["detail"]
    app.dependency_overrides.pop(get_session, None)


# ---- POST /trust/heartbeat (canonical key-only route) ----


def test_heartbeat_updates_timestamp_and_returns_identity(mock_auth, mock_trust):
    """Heartbeat stamps last_heartbeat and surfaces the resolved identity."""
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post("/api/trust/heartbeat")

    assert response.status_code == 200
    data = response.json()
    assert data["trust_id"] == str(mock_trust.id)
    assert data["trust_name"] == TRUST_NAME
    assert mock_trust.last_heartbeat is not None
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


def test_heartbeat_reply_names_the_hub_build_and_its_key(mock_auth, mock_trust, monkeypatch):
    """The reply carries what a site needs to know it is current (FLIP#1204): the hub's
    build (the release a `make upgrade-onprem-trust` should default to) and a fingerprint
    of the hub's AES key, so a trust re-keyed under a stale kit learns it from its own
    /health rather than from every task failing to decrypt."""
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db
    monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
    key = b"\x01" * 32
    expected_fingerprint = hashlib.sha256(key).hexdigest()[:12]

    with patch("flip_api.utils.encryption.get_aes_key", return_value=key):
        response = client.post("/api/trust/heartbeat")

    assert response.status_code == 200
    data = response.json()
    assert data["hub_version"] == "v9.9.9"
    assert data["aes_key_fingerprint"] == expected_fingerprint
    assert len(data["aes_key_fingerprint"]) == 12

    app.dependency_overrides.pop(get_session, None)


def test_heartbeat_survives_an_unloadable_hub_key(mock_auth, mock_trust, caplog):
    """Liveness must not depend on the key: an unreadable key already fails every task, and failing
    the heartbeat too would show every trust Offline. The reply goes out without a fingerprint."""
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    with patch("flip_api.utils.encryption.get_aes_key", side_effect=ValueError("AES key must be 32 bytes")):
        response = client.post("/api/trust/heartbeat")

    assert response.status_code == 200
    data = response.json()
    assert data["aes_key_fingerprint"] is None
    assert data["trust_id"] == str(mock_trust.id)
    assert mock_trust.last_heartbeat is not None
    assert any("fingerprint the AES key" in r.message for r in caplog.records)

    app.dependency_overrides.pop(get_session, None)


def _snapshot_body():
    """A valid heartbeat body as sent by a collector-enabled trust-api."""
    return {
        "services": {
            "trust-api": {"status": "healthy", "version": "0.3.0", "response_ms": None},
            "xnat": {"status": "down", "version": None, "response_ms": None},
            "imaging-api": {"status": "degraded", "version": "0.3.0", "response_ms": 1500},
            # `unknown` is what the collector emits for every prober-chain failure —
            # the hub must accept it or those trusts 422 and lose their telemetry.
            "dicom": {"status": "unknown", "version": None, "response_ms": None},
        },
        "collected_at": "2020-01-01T00:00:00+00:00",
    }


def test_heartbeat_without_body_leaves_services_health_untouched(mock_auth, mock_trust):
    """A bodyless heartbeat (pre-collector trust-api) must behave exactly as before —
    stamp last_heartbeat, never touch the services columns."""
    mock_trust.services_health = {"sentinel": True}
    mock_trust.services_health_at = "sentinel-ts"
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post("/api/trust/heartbeat")

    assert response.status_code == 200
    assert mock_trust.services_health == {"sentinel": True}
    assert mock_trust.services_health_at == "sentinel-ts"
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


def test_heartbeat_with_body_persists_services_and_stamps_server_time(mock_auth, mock_trust):
    """A snapshot body lands in services_health; services_health_at is stamped
    server-side (the payload's collected_at — year 2020 here — is never trusted)."""
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db
    before = datetime.now(timezone.utc)

    response = client.post("/api/trust/heartbeat", json=_snapshot_body())

    assert response.status_code == 200
    assert mock_trust.services_health == _snapshot_body()["services"]
    assert mock_trust.services_health_at >= before
    assert mock_trust.last_heartbeat is not None
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize("job_mode", ["pods", "process", "a-future-mode", "k8s-pods2"])
def test_heartbeat_stores_the_fl_client_job_mode_and_leaves_other_entries_as_sent(mock_auth, mock_trust, job_mode):
    """The fl-client entry's job_mode is stored, any well-formed mode included, so a newer trust's new mode does not
    cost it its whole snapshot; entries without one are stored exactly as sent (FLIP#1739)."""
    body = _snapshot_body()
    body["services"]["fl-client"] = {"status": "unknown", "version": "sha-abc1234", "job_mode": job_mode}
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post("/api/trust/heartbeat", json=body)

    assert response.status_code == 200
    assert mock_trust.services_health["fl-client"]["job_mode"] == job_mode
    assert {k: v for k, v in mock_trust.services_health.items() if k != "fl-client"} == _snapshot_body()["services"]

    app.dependency_overrides.pop(get_session, None)


def test_heartbeat_stores_the_xnat_expected_version_and_leaves_other_entries_as_sent(mock_auth, mock_trust):
    """The XNAT entry's expected_version (what the trust's release ships) is stored; entries without one are stored
    exactly as sent, with no null key added (FLIP#2481)."""
    body = _snapshot_body()
    body["services"]["xnat"]["expected_version"] = "1.10.3"
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post("/api/trust/heartbeat", json=body)

    assert response.status_code == 200
    assert mock_trust.services_health["xnat"]["expected_version"] == "1.10.3"
    assert {k: v for k, v in mock_trust.services_health.items() if k != "xnat"} == {
        k: v for k, v in _snapshot_body()["services"].items() if k != "xnat"
    }

    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda b: b["services"]["xnat"].update(status="sideways"), "unknown status value"),
        (
            lambda b: b.update(services={f"svc-{i:02d}": {"status": "healthy"} for i in range(17)}),
            "over 16 services (exactly 17, so a cap of 17 would fail this)",
        ),
        (lambda b: b["services"].update({"Bad_Key!": {"status": "healthy"}}), "key with invalid characters"),
        (lambda b: b["services"].update({"k" * 33: {"status": "healthy"}}), "key over 32 chars"),
        (lambda b: b["services"]["xnat"].update(version="v" * 65), "version over 64 chars"),
        (lambda b: b["services"]["xnat"].update(expected_version="v" * 65), "expected_version over 64 chars"),
        (lambda b: b["services"]["xnat"].update(response_ms=-1), "negative response_ms"),
        (lambda b: b["services"]["xnat"].update(response_ms=1_000_001), "response_ms over cap"),
        (lambda b: b["services"]["xnat"].update(job_mode="m" * 17), "job_mode over 16 chars"),
        (lambda b: b["services"]["xnat"].update(job_mode="<pods>"), "job_mode with markup"),
        (lambda b: b.pop("services"), "body present but services missing"),
        (lambda b: b.update(services={}), "empty snapshot (would overwrite a good one and stamp it fresh)"),
    ],
)
def test_heartbeat_rejects_invalid_body(mutate, reason, mock_auth, mock_trust, caplog):
    """Malformed snapshots are rejected loudly (422) — nothing is persisted, and the
    rejection is logged HUB-side naming the trust. The sender is an unattended
    process in another institution, so a hub operator otherwise cannot tell a
    rejected snapshot from a trust that never reported."""
    body = _snapshot_body()
    mutate(body)
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    with caplog.at_level("ERROR"):
        response = client.post("/api/trust/heartbeat", json=body)

    assert response.status_code == 422, reason
    assert not mock_db.commit.called
    assert any("Rejected health snapshot" in r.message and TRUST_NAME in r.message for r in caplog.records)

    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (
            lambda b: b.update(services={f"svc-{i:02d}": {"status": "healthy"} for i in range(16)}),
            "exactly 16 services",
        ),
        (lambda b: b["services"].update({"k" * 32: {"status": "healthy"}}), "key at 32 chars"),
        (lambda b: b["services"]["xnat"].update(version="v" * 64), "version at 64 chars"),
        (lambda b: b["services"]["xnat"].update(response_ms=0), "response_ms at zero"),
        (lambda b: b["services"]["imaging-api"].update(response_ms=1_000_000), "response_ms at cap"),
    ],
)
def test_heartbeat_accepts_values_at_the_caps(mutate, reason, mock_auth, mock_trust):
    """Boundary payloads exactly at the documented caps are legitimate — tightening
    any bound by one would reject real snapshots with no failing test otherwise."""
    body = _snapshot_body()
    mutate(body)
    mock_db = MagicMock()
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post("/api/trust/heartbeat", json=body)

    assert response.status_code == 200, reason
    assert mock_db.commit.called

    app.dependency_overrides.pop(get_session, None)


# ---- Email notification on CREATE_IMAGING result ----


@patch("flip_api.private_services.trust_tasks.handle_imaging_task_completed")
def test_submit_non_imaging_result_does_not_trigger_email(mock_send_emails, trust_id, task_id, mock_auth):
    mock_task = _mock_task_owned_by(trust_id, task_id, TaskType.COHORT_QUERY)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": True, "result": '{"data": "test"}'})

    assert response.status_code == 200
    mock_send_emails.assert_not_called()
    app.dependency_overrides.pop(get_session, None)


@patch("flip_api.private_services.trust_tasks.handle_imaging_task_completed")
def test_email_failure_does_not_fail_task_submission(mock_send_emails, trust_id, task_id, mock_auth):
    mock_send_emails.side_effect = Exception("SES unavailable")
    mock_task = _mock_task_owned_by(trust_id, task_id, TaskType.CREATE_IMAGING)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(
        f"/api/tasks/{task_id}/result",
        json={"success": True, "result": '{"ID": "img-1", "name": "Test", "created_users": []}'},
    )

    assert response.status_code == 200
    assert mock_task.status == TaskStatus.COMPLETED
    assert mock_db.commit.called
    app.dependency_overrides.pop(get_session, None)


@pytest.mark.parametrize(
    ("task_type", "expected_handler"),
    [(TaskType.PERSIST_COHORT, "snapshot"), (TaskType.CREATE_IMAGING, "imaging")],
)
@patch("flip_api.private_services.trust_tasks.handle_snapshot_task_completed")
@patch("flip_api.private_services.trust_tasks.handle_imaging_task_completed")
def test_completed_result_is_post_processed_by_its_own_type_handler(
    mock_imaging, mock_snapshot, task_type, expected_handler, trust_id, task_id, mock_auth
):
    """A PERSIST_COHORT result records the cohort snapshot; CREATE_IMAGING still goes to the imaging handler."""
    mock_task = _mock_task_owned_by(trust_id, task_id, task_type)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": True, "result": '{"row_count": 3}'})

    assert response.status_code == 200
    handlers = {"snapshot": mock_snapshot, "imaging": mock_imaging}
    called = handlers.pop(expected_handler)
    (not_called,) = handlers.values()
    called.assert_called_once_with(mock_task, mock_db)
    not_called.assert_not_called()
    assert mock_task.needs_post_processing is False
    app.dependency_overrides.pop(get_session, None)


@patch("flip_api.private_services.trust_tasks.handle_snapshot_task_completed")
def test_failed_persist_cohort_result_is_not_post_processed(mock_snapshot, trust_id, task_id, mock_auth):
    mock_task = _mock_task_owned_by(trust_id, task_id, TaskType.PERSIST_COHORT)
    mock_db = MagicMock()
    mock_db.exec.return_value.first.return_value = mock_task
    app.dependency_overrides[get_session] = lambda: mock_db

    response = client.post(f"/api/tasks/{task_id}/result", json={"success": False, "result": '{"error": "x"}'})

    assert response.status_code == 200
    mock_snapshot.assert_not_called()
    assert mock_task.status == TaskStatus.FAILED
    app.dependency_overrides.pop(get_session, None)


def test_snapshot_bounds_surface_in_the_openapi_schema():
    """The declarative bounds exist so a generated client sees them too — an
    imperative validator enforced the same rules but published nothing."""
    schema = TrustHeartbeatInput.model_json_schema()["properties"]["services"]

    assert schema["maxProperties"] == 16
    assert schema["minProperties"] == 1
    assert "^[a-z0-9-]{1,32}$" in schema["patternProperties"]
