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
from botocore.exceptions import EndpointConnectionError, NoRegionError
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
    fake_ecs.drain_looks = 2

    serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert fake_ecs.live() == [arn for arn in fake_ecs.tasks if fake_ecs.tasks[arn]["desiredStatus"] == "RUNNING"]
    assert fake_clock.slept == [serverapp_recycle.POLL_SECONDS] * 2


def test_stop_and_wait_also_waits_for_a_task_an_earlier_stop_left_draining(fake_ecs, fake_clock):
    """The end of a run stops the task without waiting; the next upload waits for it before it writes."""
    earlier = fake_ecs.start(datetime.now(UTC) - timedelta(minutes=10))
    fake_ecs.tasks[earlier]["desiredStatus"] = "STOPPED"
    fake_ecs._draining[earlier] = 3

    serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert fake_ecs.tasks[earlier]["lastStatus"] == "STOPPED"
    assert len(fake_clock.slept) == 3


def test_stop_and_wait_is_503_when_a_stopped_task_keeps_running(fake_ecs, fake_clock):
    fake_ecs.never_drain = True

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert exc.value.status_code == 503
    assert fake_clock.now == serverapp_recycle.STOPPED_TIMEOUT_SECONDS


def test_stop_and_wait_is_502_when_ecs_cannot_say_whether_the_task_stopped(fake_ecs):
    fake_ecs.errors = [None, None, UNREACHABLE]  # the list and the stop answer, the look at what is stopping does not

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


def test_a_task_started_before_the_stop_is_stopped_not_taken_for_a_fresh_one(fake_ecs, fake_clock):
    """The service's one task predates ``after``: the wait stops it, and the run waits for its replacement."""
    stale = next(iter(fake_ecs.tasks))

    serverapp_recycle.wait_for_fresh_serverapp(datetime.now(UTC), 180)

    assert fake_ecs.tasks[stale]["desiredStatus"] == "STOPPED"
    assert fake_ecs.order == ["stop", "started"]


def test_a_stale_task_beside_a_fresh_one_holds_the_run_until_its_containers_have_ended(fake_ecs, fake_clock):
    after = serverapp_recycle.stop_serverapp_tasks()
    fresh = fake_ecs.start(datetime.now(UTC) + timedelta(seconds=1))
    stale = fake_ecs.start(after - timedelta(seconds=30))  # one ECS did not list at the stop
    fake_ecs.replace = False
    fake_ecs.drain_looks = 2

    serverapp_recycle.wait_for_fresh_serverapp(after, 180)

    assert fake_ecs.tasks[stale]["desiredStatus"] == "STOPPED"
    assert fake_ecs.tasks[stale]["lastStatus"] == "STOPPED"
    assert fake_ecs.tasks[fresh]["desiredStatus"] == "RUNNING"
    assert len(fake_clock.slept) >= 3


def test_a_task_fl_api_stopped_never_counts_as_fresh_whatever_its_clock_says(fake_ecs, fake_clock):
    """ECS may still list a task it was asked to stop as running; fl-api does not trust a timestamp for it."""
    stale = next(iter(fake_ecs.tasks))
    after = serverapp_recycle.stop_serverapp_tasks()
    fake_ecs.replace = False
    fake_ecs.tasks[stale].update(desiredStatus="RUNNING", lastStatus="RUNNING", startedAt=after + timedelta(hours=1))
    fake_ecs.never_drain = True

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(after, 30)

    assert exc.value.status_code == 503


def test_the_wait_is_503_when_no_fresh_task_starts(fake_ecs, fake_clock):
    fake_ecs.replace = False
    after = serverapp_recycle.stop_serverapp_tasks()

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(after, 180)

    assert exc.value.status_code == 503
    assert fake_clock.now == 180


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
    assert str(UNREACHABLE) in exc.value.detail


def _no_region():
    raise NoRegionError()


def test_a_client_that_cannot_be_made_is_a_502_for_the_stop(fake_ecs, monkeypatch):
    monkeypatch.setattr(serverapp_recycle, "_ecs_client", _no_region)

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks()

    assert exc.value.status_code == 502
    assert "region" in exc.value.detail


def test_the_wait_looks_again_while_no_client_can_be_made(fake_ecs, fake_clock, monkeypatch):
    monkeypatch.setattr(serverapp_recycle, "_ecs_client", _no_region)

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(datetime.now(UTC), 9)

    assert exc.value.status_code == 503
    assert "region" in exc.value.detail


def test_a_listed_task_ecs_cannot_describe_holds_the_run(fake_ecs, fake_clock):
    """A task ECS lists but does not describe may be an old one still running: the run waits."""
    after = serverapp_recycle.stop_serverapp_tasks()
    hidden = fake_ecs.start(after - timedelta(seconds=30))
    fake_ecs.undescribable.add(hidden)

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.wait_for_fresh_serverapp(after, 30)

    assert exc.value.status_code == 503


def test_a_stopped_task_ecs_cannot_describe_counts_as_draining(fake_ecs, fake_clock):
    stale = next(iter(fake_ecs.tasks))
    fake_ecs.undescribable.add(stale)

    with pytest.raises(HTTPException) as exc:
        serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert exc.value.status_code == 503
    assert stale in exc.value.detail


def test_every_page_of_tasks_is_stopped_and_described_in_batches(fake_ecs, fake_clock):
    for _ in range(150):
        fake_ecs.start(datetime.now(UTC) - timedelta(minutes=5))
    fake_ecs.replace = False
    running = [arn for arn, task in fake_ecs.tasks.items() if task["desiredStatus"] == "RUNNING"]

    serverapp_recycle.stop_serverapp_tasks(wait=True)

    assert all(fake_ecs.tasks[arn]["desiredStatus"] == "STOPPED" for arn in running)
    assert fake_ecs.count("stop_task") == len(running) == 151
    assert all(len(kwargs["tasks"]) <= 100 for name, kwargs in fake_ecs.calls if name == "describe_tasks")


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
    # The upload's `flwr list` (no run in progress), its stop, then the write; the submit's list, reset, wait, run.
    assert fake_flwr.order == ["list", "stop", "write", "list", "reset", "started", "run"]
    assert fake_ecs.tasks[stale]["desiredStatus"] == "STOPPED"
    # The upload waited for the stopped task's containers to end before it wrote anything.
    assert [name for name, _ in fake_ecs.calls[:4]] == ["list_tasks", "stop_task", "list_tasks", "describe_tasks"]


@pytest.mark.parametrize("status", ["running", "pending", "starting"])
def test_an_upload_during_a_run_is_refused_and_stops_nothing(
    supervised_client, recorded_upload, fake_ecs, fake_flwr, status
):
    """The upload would otherwise stop the running run's ServerApp; it asks the SuperLink, as a submit does."""
    fake_flwr.runs = [{"run-id": "7", "status": status}]

    response = supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD)

    assert response.status_code == 409
    assert fake_flwr.order == ["list"]
    assert fake_ecs.calls == []


def test_an_upload_after_the_run_ended_goes_ahead(supervised_client, recorded_upload, fake_ecs, fake_flwr):
    fake_flwr.runs = [{"run-id": "7", "status": "finished:completed"}]

    assert supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD).status_code == 200
    assert fake_flwr.order == ["list", "stop", "write"]


def test_a_task_started_before_the_upload_never_runs_the_run(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, fake_clock
):
    """A task older than the upload's stop (here one ECS did not list) is stopped before the run starts."""
    assert supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD).status_code == 200
    unlisted = fake_ecs.start(app_module._serverapp_fresh_after - timedelta(seconds=1))
    fake_ecs.drain_looks = 1
    seen_at_run = []
    fake_flwr.on_run = lambda _command: seen_at_run.append(fake_ecs.live())

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 200
    assert fake_ecs.tasks[unlisted]["lastStatus"] == "STOPPED"
    assert len(seen_at_run[0]) >= 1
    assert unlisted not in seen_at_run[0]
    assert all(fake_ecs.tasks[arn]["startedAt"] > app_module._serverapp_fresh_after for arn in seen_at_run[0])


def test_no_fresh_task_fails_the_submit_and_returns_the_net_to_idle(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, fake_clock
):
    fake_ecs.replace = False

    response = _upload_and_submit(supervised_client)

    assert response.status_code == 503
    assert "fresh task" in response.json()["detail"]
    assert "run" not in fake_flwr.order
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert fake_flwr.order[-1] == "reset"  # the stop after it finds no task to stop
    assert app_module._lifetime == "idle"
    assert fake_clock.now >= serverapp_recycle.FRESH_TIMEOUT_DEFAULT


def test_the_fresh_task_wait_is_configurable(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, fake_clock, monkeypatch
):
    fake_ecs.replace = False
    monkeypatch.setenv(serverapp_recycle.FRESH_TIMEOUT_ENV, "12")

    assert _upload_and_submit(supervised_client).status_code == 503
    assert fake_clock.now == 12


def test_a_submit_with_no_stop_since_fl_api_started_stops_the_serverapp_first(
    supervised_client, src_root, fake_ecs, fake_supervisor, fake_flwr
):
    """fl-api restarted between the upload and the submit: the task running now may predate the upload."""
    (src_root / MODEL / "app").mkdir(parents=True)

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 200
    assert fake_flwr.order == ["list", "reset", "stop", "started", "run"]


def test_a_failed_end_of_run_stop_makes_the_next_submit_stop_first(
    supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr, src_root
):
    """Run A's container, which an ECS error kept alive past A's end, never serves the next model's run."""
    other = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
    assert _upload_and_submit(supervised_client).status_code == 200
    ran_a = [arn for arn in fake_ecs.live() if fake_ecs.tasks[arn]["desiredStatus"] == "RUNNING"]
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]
    fake_ecs.errors = [UNREACHABLE]  # the end-of-run stop
    assert supervised_client.get("/list_runs").status_code == 200
    assert app_module._serverapp_fresh_after is None
    (src_root / other / "app").mkdir(parents=True)
    fake_flwr.run_id = "43"
    seen_at_run = []
    fake_flwr.on_run = lambda _command: seen_at_run.append(fake_ecs.live())

    response = supervised_client.post(f"/submit_job/{other}", params={"trusts": ["Trust_2"]})

    assert response.status_code == 200
    assert fake_flwr.order[-4:] == ["reset", "stop", "started", "run"]
    assert ran_a
    assert not set(ran_a) & set(seen_at_run[-1])


def test_each_stop_moves_the_fresh_task_bar(supervised_client, recorded_upload, fake_ecs, fake_supervisor, fake_flwr):
    assert _upload_and_submit(supervised_client).status_code == 200
    at_upload = app_module._serverapp_fresh_after
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]

    assert supervised_client.get("/list_runs").status_code == 200

    assert app_module._serverapp_fresh_after > at_upload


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
    assert app_module._serverapp_fresh_after is None


def test_an_upload_whose_stopped_task_keeps_running_writes_nothing(
    supervised_client, recorded_upload, fake_ecs, fake_flwr
):
    fake_ecs.never_drain = True

    response = supervised_client.post(f"/upload_app/{MODEL}", json=UPLOAD)

    assert response.status_code == 503
    assert "write" not in fake_flwr.order
    assert app_module._serverapp_fresh_after is None


def test_without_ecs_settings_nothing_calls_ecs(supervised_client, recorded_upload, fake_supervisor, fake_flwr):
    """The Compose hub: only the ServerApp container's own supervisor replaces it (conftest fails any ECS call)."""
    assert _upload_and_submit(supervised_client).status_code == 200
    fake_flwr.runs = [{"run-id": "42", "status": "finished:completed"}]
    assert supervised_client.get("/list_runs").status_code == 200

    assert fake_flwr.order == ["list", "write", "list", "reset", "run", "list", "reset"]


def test_one_ecs_call_is_counted_at_its_longest():
    """Every attempt's connect and read timeouts, and the backoff between attempts (under 2 s)."""
    attempts = serverapp_recycle._ATTEMPTS
    each = serverapp_recycle._CONNECT_TIMEOUT_SECONDS + serverapp_recycle._READ_TIMEOUT_SECONDS
    assert serverapp_recycle.ECS_CALL_MAX_SECONDS >= attempts * each + 2 * (attempts - 1)
