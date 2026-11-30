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

import os
import threading

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fl_api import app as app_module
from fl_api.schemas import JobMetadata
from tests.conftest import REAL_RUN_IN_BACKGROUND


def test_list_runs_success(client, src_root, mock_flwr_run):
    mock_flwr_run(
        stdout=(
            "{"
            '"success": true,'
            '"runs": ['
            '{"run-id":"9478652229627629048","fab-name":"quickstart-numpy","status":"finished:completed"},'
            '{"run-id":"2528745119497052892","fab-name":"quickstart-numpy","status":"running"}'
            "]"
            "}"
        )
    )

    response = client.get("/list_runs")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    for item in body:
        JobMetadata.model_validate(item)
    assert body[0] == {"job_id": "9478652229627629048", "status": "FINISHED"}
    assert body[1] == {"job_id": "2528745119497052892", "status": "RUNNING"}


def test_list_jobs_alias_returns_same_shape(client, src_root, mock_flwr_run):
    mock_flwr_run(stdout='{"success": true, "runs": [{"run-id":"1","fab-name":"x","status":"running"}]}')

    response = client.get("/list_jobs")

    assert response.status_code == 200
    assert response.json() == [{"job_id": "1", "status": "RUNNING"}]


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr"),
    [
        (1, "", "failed"),
        (0, "not-json", ""),
        (0, '{"success": true}', ""),
        # A run dict missing "run-id" must fail cleanly with a 500, not an opaque KeyError.
        pytest.param(0, '{"success": true, "runs": [{"status": "running"}]}', "", id="malformed-run-missing-run-id"),
    ],
)
def test_list_runs_failures(client, src_root, mock_flwr_run, returncode, stdout, stderr):
    mock_flwr_run(returncode=returncode, stdout=stdout, stderr=stderr)

    response = client.get("/list_runs")

    assert response.status_code == 500


# --- Supervised nets: a run lifetime ends when its run does (#2162) ---

MODEL = "6f1c2a8e-3b4d-4e5f-9a0b-1c2d3e4f5a6b"


def _submit(client, src_root, trusts=("Trust_1",)):
    (src_root / MODEL / "app").mkdir(parents=True)
    response = client.post(f"/submit_job/{MODEL}", params={"trusts": list(trusts)})
    assert response.status_code == 200
    return response.json()


@pytest.mark.parametrize("status", ["finished:completed", "finished:failed", "finished:stopped"])
def test_finished_run_seen_in_list_returns_to_idle_once(
    supervised_client, src_root, fake_supervisor, fake_flwr, status
):
    run_id = _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()
    fake_flwr.runs = [{"run-id": run_id, "status": status}]

    assert supervised_client.get("/list_runs").status_code == 200
    assert supervised_client.get("/list_runs").status_code == 200

    assert fake_supervisor.resets == [None]
    assert app_module._lifetime == "idle"
    assert app_module._node_trust_mapping == {"101": "Trust_1", "102": "Trust_2", "103": "Trust_3"}
    # The run's job folder goes with its lifetime; the next run of the model uploads it again.
    assert not (src_root / MODEL).exists()


def test_a_running_run_keeps_its_lifetime(supervised_client, src_root, fake_supervisor, fake_flwr):
    run_id = _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()
    fake_flwr.runs = [{"run-id": run_id, "status": "running"}]

    assert supervised_client.get("/list_runs").json() == [{"job_id": run_id, "status": "RUNNING"}]

    assert fake_supervisor.resets == []
    assert app_module._lifetime == "run"
    assert (src_root / MODEL).is_dir()


def test_a_superlink_that_lost_the_run_returns_to_idle(supervised_client, src_root, fake_supervisor, fake_flwr):
    """A SuperLink restarted outside fl-api lists no run: the lifetime fl-api knew of has ended."""
    _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()
    fake_flwr.runs = []

    supervised_client.get("/list_runs")

    assert fake_supervisor.resets == [None]
    assert app_module._lifetime == "idle"


def test_a_list_taken_before_the_lifetime_changed_is_ignored(supervised_client, src_root, fake_supervisor):
    """A list from before a reset, or before the run was recorded, says nothing about the run that follows."""
    stale = app_module._lifetime_generation
    _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()

    app_module._return_to_idle_if_done([], stale)

    assert fake_supervisor.resets == []
    assert app_module._lifetime == "run"


def test_startup_during_a_run_returns_to_idle_when_it_ends(supervised, src_root, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]

    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        assert fake_supervisor.resets == []

        test_client.get("/list_runs")
        assert fake_supervisor.resets == []

        fake_flwr.runs = [{"run-id": "7", "status": "finished:completed"}]
        test_client.get("/list_runs")
        assert fake_supervisor.resets == [None]
        assert app_module._lifetime == "idle"


def test_unsupervised_list_never_resets(client, src_root, fake_flwr, fake_supervisor):
    fake_flwr.runs = [{"run-id": "7", "status": "finished:completed"}]
    app_module._lifetime = "run"

    assert client.get("/list_runs").status_code == 200

    assert fake_supervisor.resets == []


def test_a_look_during_the_submit_does_not_end_the_run_it_starts(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch
):
    """`flwr list` during `flwr run` shows no run yet; the return to idle it starts must not end the new run."""
    threads: list[threading.Thread] = []

    def _spawn(target):
        thread = threading.Thread(target=target)
        thread.start()
        threads.append(thread)

    monkeypatch.setattr(app_module, "_run_in_background", _spawn)
    fake_flwr.on_run = lambda _command: app_module._return_to_idle_if_done([], app_module._lifetime_generation)

    _submit(supervised_client, src_root)
    for thread in threads:
        thread.join(5)

    assert len(threads) == 1
    assert fake_supervisor.resets == [["Trust_1"]]
    assert app_module._lifetime == "run"
    assert app_module._current_run_id == "42"


def test_a_return_to_idle_after_the_lifetime_changed_does_nothing(supervised_client, src_root, fake_supervisor):
    stale = app_module._lifetime_generation
    _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()

    app_module._return_to_idle(stale)

    assert fake_supervisor.resets == []
    assert (src_root / MODEL).is_dir()


def test_a_failed_return_to_idle_still_deletes_the_job_folder_and_retries(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    run_id = _submit(supervised_client, src_root)
    fake_supervisor.resets.clear()
    fake_supervisor.failures = [HTTPException(502, "The SuperLink did not answer")]
    fake_flwr.runs = [{"run-id": run_id, "status": "finished:completed"}]

    supervised_client.get("/list_runs")

    assert not (src_root / MODEL).exists()
    assert app_module._lifetime == "run"
    assert app_module._current_run_id is None

    fake_flwr.runs = []
    supervised_client.get("/list_runs")

    assert fake_supervisor.resets == [None, None]
    assert app_module._lifetime == "idle"


def test_the_return_to_idle_runs_on_its_own_thread():
    done = threading.Event()
    caller = threading.current_thread()
    ran_on: list[threading.Thread] = []

    def _target():
        ran_on.append(threading.current_thread())
        done.set()

    REAL_RUN_IN_BACKGROUND(_target)

    assert done.wait(5)
    assert ran_on[0] is not caller
