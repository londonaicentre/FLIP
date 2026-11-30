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

"""fl-api replaces the ECS ServerApp task around each Flower run (#2162), against a fake ECS API."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi import HTTPException

from fl_api import app as app_module
from fl_api.utils import serverapp_recycle
from tests.conftest import REAL_ECS_CLIENT

MODEL = "6f1c2a8e-3b4d-4e5f-9a0b-1c2d3e4f5a6b"
UPLOAD = {"project_id": "p", "cohort_query": "SELECT 1", "trusts": ["Trust_1"], "bundle_urls": []}
UNREACHABLE = EndpointConnectionError(endpoint_url="https://ecs.eu-west-2.amazonaws.com")


# --- The ECS calls ---


@pytest.mark.parametrize(
    ("cluster", "service", "enabled"),
    [("flip-cluster", "fl-serverapp-net-1", True), ("flip-cluster", "", False), ("", "fl-serverapp-net-1", False)],
)
def test_recycling_needs_both_the_cluster_and_the_service(monkeypatch, cluster, service, enabled):
    monkeypatch.setenv(serverapp_recycle.CLUSTER_ENV, cluster)
    monkeypatch.setenv(serverapp_recycle.SERVICE_ENV, service)

    assert serverapp_recycle.recycle_enabled() is enabled


def test_the_ecs_client_is_made_on_first_use_in_the_tasks_region(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-2")

    client = REAL_ECS_CLIENT.__wrapped__()  # uncached, so no other test sees this client

    assert client.meta.region_name == "eu-west-2"
    assert client.meta.config.retries["total_max_attempts"] == 2


def test_stop_stops_every_running_task_of_the_service(fake_ecs):
    stale = next(iter(fake_ecs.tasks))
    stopping = fake_ecs.start(datetime.now(UTC))
    fake_ecs.tasks[stopping]["desiredStatus"] = "STOPPED"
    before = datetime.now(UTC)

    stopped_at = serverapp_recycle.stop_serverapp_tasks()

    assert before <= stopped_at <= datetime.now(UTC)
    assert fake_ecs.calls[0] == (
        "list_tasks",
        {"cluster": "flip-cluster", "serviceName": "fl-serverapp-net-1", "desiredStatus": "RUNNING"},
    )
    assert [kwargs for name, kwargs in fake_ecs.calls if name == "stop_task"] == [
        {"cluster": "flip-cluster", "task": stale, "reason": "FLIP: new run"}
    ]
    assert fake_ecs.count("describe_tasks") == 0


def test_stop_and_wait_returns_once_the_stopped_tasks_containers_have_ended(fake_ecs, fake_clock):
    fake_ecs.stop_sticks = False
    stale = next(iter(fake_ecs.tasks))
    looks = []

    def _describe(**kwargs):
        looks.append(kwargs["tasks"])
        if len(looks) == 3:
            fake_ecs.tasks[stale]["lastStatus"] = "DEPROVISIONING"
        return {"tasks": [dict(fake_ecs.tasks[arn]) for arn in kwargs["tasks"]]}

    fake_ecs.describe_tasks = _describe

    serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert looks == [[stale]] * 3
    assert fake_clock.slept == [serverapp_recycle.POLL_SECONDS] * 2


def test_stop_and_wait_is_503_when_a_stopped_task_keeps_running(fake_ecs, fake_clock):
    fake_ecs.stop_sticks = False

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert exc.value.status_code == 503
    assert fake_clock.now == serverapp_recycle.STOPPED_TIMEOUT_SECONDS


def test_stop_and_wait_is_502_when_ecs_cannot_say_whether_the_task_stopped(fake_ecs):
    fake_ecs.errors = [None, None, UNREACHABLE]  # the list and the stop answer, the look at the stopped task does not

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert exc.value.status_code == 502


def test_stop_is_502_when_ecs_cannot_be_asked(fake_ecs):
    fake_ecs.errors = [UNREACHABLE]

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks()

    assert exc.value.status_code == 502
    assert "ServerApp" in exc.value.detail


def test_the_wait_returns_on_a_task_started_after_the_stop(fake_ecs, fake_clock):
    fake_ecs.start_after_looks = 3
    after = serverapp_recycle.stop_serverapp_tasks()

    serverapp_recycle.wait_for_fresh_serverapp(after, 180)

    assert fake_ecs.order == ["stop", "started"]
    assert len(fake_clock.slept) == 2


def test_a_task_started_before_the_stop_never_satisfies_the_wait(fake_ecs, fake_clock):
    """Here the service's one task is still the one that ran before the stop: it is never taken for a fresh one."""
    after = datetime.now(UTC)

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(after, 180)

    assert exc.value.status_code == 503
    assert fake_clock.now == 180
    assert "stop" not in fake_ecs.order


def test_a_task_ecs_is_stopping_never_satisfies_the_wait(fake_ecs, fake_clock):
    after = datetime.now(UTC) - timedelta(minutes=1)
    for task in fake_ecs.tasks.values():
        task.update(startedAt=datetime.now(UTC), desiredStatus="STOPPED")

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(after, 30)

    assert exc.value.status_code == 503


def test_the_wait_looks_again_after_an_ecs_error(fake_ecs, fake_clock):
    after = serverapp_recycle.stop_serverapp_tasks()
    fake_ecs.errors = [UNREACHABLE]

    serverapp_recycle.wait_for_fresh_serverapp(after, 180)

    assert fake_clock.slept == [serverapp_recycle.POLL_SECONDS]


def test_the_wait_names_the_last_ecs_error_when_it_gives_up(fake_ecs, fake_clock):
    fake_ecs.errors = [UNREACHABLE] * 100

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(datetime.now(UTC), 9)

    assert exc.value.status_code == 503
    assert "ecs.eu-west-2.amazonaws.com" in exc.value.detail


# --- Around each run (the ECS hub) ---


@pytest.fixture
def recorded_upload(monkeypatch, src_root, flwr_calls):
    """``upload_application`` records each write in the shared order and creates the model's job folder."""

    def _upload(model_id, _body, upload_dir: Path):
        flwr_calls.append("write")
        (upload_dir / model_id / "app").mkdir(parents=True, exist_ok=True)
        return {"message": "ok", "resources": None, "resources_enforced": False}

    monkeypatch.setattr(app_module, "upload_application", _upload)


def _upload_and_submit(client, trusts=("Trust_1",)):
    assert client.post(f"/upload_app/{MODEL}", json=UPLOAD).status_code == 200
    return client.post(f"/submit_job/{MODEL}", params={"trusts": list(trusts)})


def test_upload_stops_the_serverapp_before_writing_and_submit_waits_for_a_fresh_one(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr
):
    stale = next(iter(fake_ecs.tasks))

    response = _upload_and_submit(supervised_client)

    assert response.status_code == 200
    assert fake_flwr.order == ["stop", "write", "list", "reset", "started", "run"]
    assert fake_ecs.tasks[stale]["desiredStatus"] == "STOPPED"
    # The upload waited for the stopped task's containers to end before it wrote anything.
    assert [name for name, _ in fake_ecs.calls[:3]] == ["list_tasks", "stop_task", "describe_tasks"]
    assert app_module._serverapp_stopped_at == {}


def test_a_task_started_before_the_upload_never_runs_the_run(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, fake_clock
):
    """A task that predates the upload's stop (here one ECS did not list) fails the submit; the net returns to idle."""
    fake_ecs.replace = False
    assert supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD).status_code == 200
    fake_ecs.start(app_module._serverapp_stopped_at[MODEL] - timedelta(seconds=1))

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 503
    assert "fresh ServerApp" in response.json()["detail"]
    assert "run" not in fake_flwr.order
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert fake_flwr.order[-2:] == ["reset", "stop"]
    assert app_module._lifetime == "idle"
    assert fake_clock.now >= serverapp_recycle.FRESH_TIMEOUT_DEFAULT


def test_the_fresh_task_wait_is_configurable(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, fake_clock, monkeypatch
):
    fake_ecs.replace = False
    monkeypatch.setenv(serverapp_recycle.FRESH_TIMEOUT_ENV, "12")

    assert _upload_and_submit(supervised_client).status_code == 503
    assert fake_clock.now == 12


def test_a_submit_with_no_upload_seen_stops_the_serverapp_first(
    supervised_client, src_root, fake_ecs, fake_supervisor, fake_flwr
):
    """fl-api restarted between the upload and the submit: the task running now may predate the upload."""
    (src_root / MODEL / "app").mkdir(parents=True)

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 200
    assert fake_flwr.order == ["list", "reset", "stop", "started", "run"]


def test_the_end_of_the_run_stops_the_serverapp_without_waiting(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr
):
    assert _upload_and_submit(supervised_client).status_code == 200
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]
    looks = fake_ecs.count("describe_tasks")

    assert supervised_client.get("/list_runs").status_code == 200

    assert fake_supervisor.resets == [["Trust_1"], None]
    assert fake_flwr.order[-3:] == ["list", "reset", "stop"]
    assert fake_ecs.count("describe_tasks") == looks
    assert app_module._lifetime == "idle"


def test_an_aborted_run_stops_the_serverapp(supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr):
    assert _upload_and_submit(supervised_client).status_code == 200

    assert supervised_client.delete("/abort_run/42").status_code == 200

    assert fake_flwr.order[-3:] == ["stop", "reset", "stop"]  # flwr stop, the reset to idle, the ECS stop


def test_a_failed_flwr_run_stops_the_serverapp_after_the_reset_to_idle(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr
):
    fake_flwr.run_returncode = 1

    assert _upload_and_submit(supervised_client).status_code == 500

    assert fake_flwr.order[-3:] == ["run", "reset", "stop"]
    assert app_module._lifetime == "idle"


def test_an_end_of_run_stop_ecs_refuses_still_returns_the_net_to_idle(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr
):
    assert _upload_and_submit(supervised_client).status_code == 200
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]
    fake_ecs.errors = [UNREACHABLE]

    assert supervised_client.get("/list_runs").status_code == 200

    assert app_module._lifetime == "idle"
    assert not (Path(app_module._get_src_root()) / MODEL).exists()


def test_an_upload_ecs_cannot_stop_for_writes_nothing(supervised_client, recorded_upload, fake_ecs, fake_flwr):
    fake_ecs.errors = [UNREACHABLE]

    response = supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD)

    assert response.status_code == 502
    assert "write" not in fake_flwr.order
    assert app_module._serverapp_stopped_at == {}


def test_an_upload_whose_stopped_task_keeps_running_writes_nothing(
    supervised_client, recorded_upload, fake_ecs, fake_flwr
):
    fake_ecs.stop_sticks = False

    response = supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD)

    assert response.status_code == 503
    assert "write" not in fake_flwr.order


def test_without_ecs_settings_nothing_calls_ecs(supervised_client, recorded_upload, fake_supervisor, fake_flwr):
    """The Compose hub: only the ServerApp container's own supervisor replaces it (conftest fails any ECS call)."""
    assert _upload_and_submit(supervised_client).status_code == 200
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]
    assert supervised_client.get("/list_runs").status_code == 200

    assert fake_flwr.order == ["write", "list", "reset", "run", "list", "reset"]
