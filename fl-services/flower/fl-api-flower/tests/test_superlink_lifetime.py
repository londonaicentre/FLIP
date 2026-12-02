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

"""fl-api follows the supervisor's SuperLink lifetimes (#2162).

A run starts only on the lifetime its reset began, checked just before and just after `flwr run`; a SuperLink that
restarted outside fl-api is adopted by the run watcher (idle) or ends the run's lifetime; and fl-api restarted
during a run learns the run's trusts from the supervisor.
"""

import logging
import os
import re
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fl_api import app as app_module
from fl_api.utils.supervisor import SuperLinkLifetime
from tests.conftest import REAL_RUN_IN_BACKGROUND

MODEL = "6f1c2a8e-3b4d-4e5f-9a0b-1c2d3e4f5a6b"


def _submit(client, src_root, trusts=("Trust_1",)):
    (src_root / MODEL / "app").mkdir(parents=True, exist_ok=True)
    return client.post(f"/submit_job/{MODEL}", params={"trusts": list(trusts)})


# --- A run starts only on the lifetime its reset began ---


def test_the_lifetime_is_checked_just_before_and_just_after_flwr_run(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    fake_supervisor.trace_reads = True

    response = _submit(supervised_client, src_root)

    assert response.status_code == 200
    assert fake_flwr.order == ["list", "reset", "lifetime", "run", "lifetime"]
    assert app_module._superlink_lifetime == fake_supervisor.current.lifetime


def test_a_superlink_restarted_before_the_run_starts_no_run(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch
):
    """A SuperLink restarted between the reset and `flwr run` boots idle with every key: the run must not land."""
    monkeypatch.setattr(app_module, "_await_fresh_serverapp", lambda: fake_supervisor.restart())

    response = _submit(supervised_client, src_root)

    assert response.status_code == 503
    assert "restarted before the run started" in response.json()["detail"]
    assert "run" not in fake_flwr.order
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert app_module._lifetime == "idle"
    assert app_module._superlink_lifetime == fake_supervisor.current.lifetime


def test_a_superlink_restart_seen_after_flwr_run_stops_the_run(supervised_client, src_root, fake_supervisor, fake_flwr):
    fake_flwr.on_run = lambda _command: fake_supervisor.restart()

    response = _submit(supervised_client, src_root)

    assert response.status_code == 503
    assert "restarted before the run started" in response.json()["detail"]
    assert "42" in response.json()["detail"]
    # The reset ends the run with the SuperLink's in-memory state, at once: no `flwr stop` before it.
    assert fake_flwr.order == ["list", "reset", "run", "reset"]
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert app_module._lifetime == "idle"
    assert app_module._current_run_id is None
    assert app_module._run_models == {}


def test_a_run_on_a_restarted_superlink_is_stopped_when_the_reset_fails(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    fake_flwr.on_run = lambda _command: fake_supervisor.restart()
    fake_supervisor.failures = [None, HTTPException(502, "The SuperLink did not answer")]

    response = _submit(supervised_client, src_root)

    assert response.status_code == 503
    assert fake_flwr.order == ["list", "reset", "run", "reset", "stop"]


@pytest.mark.parametrize(
    "before",
    [
        HTTPException(502, "The SuperLink's supervisor at http://supervisor.test:8100/lifetime did not answer"),
        SuperLinkLifetime(None, {}, False),
    ],
    ids=["unreachable", "not-ready"],
)
def test_a_lifetime_that_cannot_be_confirmed_before_the_run_starts_no_run(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch, before
):
    def _before_run():
        if isinstance(before, HTTPException):
            fake_supervisor.read_failures = [before]
        else:
            fake_supervisor.current = before

    monkeypatch.setattr(app_module, "_await_fresh_serverapp", _before_run)

    response = _submit(supervised_client, src_root)

    assert response.status_code == 503
    assert "run" not in fake_flwr.order
    assert fake_supervisor.resets == [["Trust_1"], None]


def test_an_unreachable_supervisor_after_flwr_run_stops_the_run(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    fake_flwr.on_run = lambda _command: fake_supervisor.read_failures.extend(
        [HTTPException(502, "The SuperLink's supervisor did not answer")]
    )

    response = _submit(supervised_client, src_root)

    assert response.status_code == 503
    # The SuperLink could not be named, so the run is stopped first, then the reset.
    assert fake_flwr.order == ["list", "reset", "run", "stop", "reset"]
    assert app_module._lifetime == "idle"


# --- A failed submit: each clean-up step runs, and the submit's own error is the one raised ---


def test_every_clean_up_step_runs_and_the_submits_error_is_raised(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch
):
    fake_flwr.run_returncode = 1
    fake_supervisor.failures = [None, RuntimeError("the reset to idle broke")]
    stopped: list[int] = []
    monkeypatch.setattr(app_module, "_stop_serverapp_after_run", lambda: stopped.append(1))

    response = _submit(supervised_client, src_root)

    assert response.status_code == 500
    assert "Flower submit command failed" in response.json()["detail"]
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert stopped == [1]


def test_a_return_to_idle_runs_every_step_whatever_one_raises(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch
):
    assert _submit(supervised_client, src_root).status_code == 200
    fake_supervisor.failures = [RuntimeError("the reset to idle broke")]
    stopped: list[int] = []
    monkeypatch.setattr(app_module, "_stop_serverapp_after_run", lambda: stopped.append(1))

    app_module._return_to_idle(app_module._lifetime_generation)

    assert stopped == [1]
    assert not (src_root / MODEL).exists()


def test_a_background_failure_reaches_the_app_log(caplog, monkeypatch):
    hooked: list = []
    monkeypatch.setattr(threading, "excepthook", hooked.append)
    done = threading.Event()

    def _target():
        try:
            raise RuntimeError("the lifetime change broke")
        finally:
            done.set()

    with caplog.at_level(logging.ERROR, logger="uvicorn"):
        REAL_RUN_IN_BACKGROUND(_target)
        assert done.wait(5)
        for thread in threading.enumerate():
            if thread.name == "flower-superlink-lifetime":
                thread.join(5)

    assert hooked == []
    assert any(r.exc_info and "the lifetime change broke" in str(r.exc_info[1]) for r in caplog.records)


def test_an_idle_reset_that_admits_no_trust_is_logged(supervised_client, fake_supervisor, caplog):
    fake_supervisor.every_slot = []

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        app_module._reset(None)

    assert any(r.levelname == "WARNING" and "no trust" in r.getMessage() for r in caplog.records)


# --- A status fl-api does not know never ends a lifetime ---


def test_an_unmapped_status_keeps_the_run_lifetime(supervised_client, src_root, fake_supervisor, fake_flwr, caplog):
    run_id = _submit(supervised_client, src_root).json()
    fake_supervisor.resets.clear()
    fake_flwr.runs = [{"run-id": run_id, "status": "paused"}]

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        assert supervised_client.get("/list_runs").status_code == 200
        app_module._reconcile_run_lifetime()

    assert fake_supervisor.resets == []
    assert app_module._lifetime == "run"
    assert any("paused" in r.getMessage() and "active" in r.getMessage() for r in caplog.records)


def test_an_unmapped_status_counts_as_a_run_in_progress(supervised_client, src_root, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "7", "status": "paused"}]

    assert _submit(supervised_client, src_root).status_code == 409
    assert fake_supervisor.resets == []


# --- The watcher follows a SuperLink that restarted outside fl-api ---


def test_the_watcher_adopts_a_superlink_restarted_while_idle(supervised_client, fake_supervisor, caplog):
    restarted = fake_supervisor.restart()

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        app_module._follow_superlink_lifetime()

    assert fake_supervisor.resets == []
    assert app_module._lifetime == "idle"
    assert app_module._superlink_lifetime == restarted.lifetime
    assert app_module._node_trust_mapping == {node: slot for slot, node in restarted.nodes.items()}
    assert app_module._idle_slots == set(restarted.nodes)
    assert any(r.levelname == "WARNING" and "idle lifetime admitting" in r.getMessage() for r in caplog.records)


def test_the_watcher_ends_a_run_whose_superlink_restarted(
    supervised_client, src_root, fake_supervisor, fake_flwr, caplog
):
    assert _submit(supervised_client, src_root).status_code == 200
    fake_supervisor.resets.clear()
    fake_supervisor.restart()

    with caplog.at_level(logging.WARNING, logger="uvicorn"):
        app_module._follow_superlink_lifetime()

    assert fake_supervisor.resets == [None]
    assert app_module._lifetime == "idle"
    assert not (src_root / MODEL).exists()
    assert any(r.levelname == "WARNING" and "restarted" in r.getMessage() for r in caplog.records)


def test_the_watcher_leaves_the_lifetime_it_knows(supervised_client, src_root, fake_supervisor, fake_flwr):
    assert _submit(supervised_client, src_root).status_code == 200
    fake_supervisor.resets.clear()
    generation = app_module._lifetime_generation

    app_module._follow_superlink_lifetime()

    assert fake_supervisor.resets == []
    assert app_module._lifetime_generation == generation


def test_the_watcher_waits_for_a_superlink_that_is_not_ready(supervised_client, fake_supervisor):
    fake_supervisor.current = SuperLinkLifetime(None, {}, False)
    known = app_module._superlink_lifetime

    app_module._follow_superlink_lifetime()

    assert app_module._superlink_lifetime == known
    assert fake_supervisor.resets == []


def test_the_watcher_adopts_the_selection_of_an_unknown_run_lifetime(supervised_client, fake_supervisor):
    """A run lifetime fl-api knows nothing of (a failed reset, a list that failed at start-up) is never reset by the
    watcher on the strength of the lifetime alone: the runs say whether it has ended. Its trusts are the selection
    the supervisor started it with."""
    app_module._forget_lifetime()
    current = fake_supervisor.select({"Trust_2": "202"})

    app_module._follow_superlink_lifetime()

    assert fake_supervisor.resets == []
    assert app_module._lifetime == "run"
    assert app_module._superlink_lifetime == current.lifetime
    assert app_module._run_slots == {"Trust_2"}
    assert app_module._idle_slots == {"Trust_1", "Trust_2", "Trust_3"}
    assert app_module._node_trust_mapping == {"202": "Trust_2"}


def test_an_unknown_run_lifetime_on_an_idle_superlink_is_idle_and_its_runs_end(
    supervised_client, fake_supervisor, fake_flwr, caplog
):
    """The supervisor says the SuperLink admits every key: a run on it is ended, not adopted."""
    app_module._forget_lifetime()
    app_module._current_run_id = "7"
    idle = fake_supervisor.restart()
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]

    app_module._follow_superlink_lifetime()

    assert app_module._lifetime == "idle"
    assert app_module._superlink_lifetime == idle.lifetime
    assert app_module._current_run_id is None
    with caplog.at_level(logging.ERROR, logger="uvicorn"):
        app_module._end_runs_on_idle_lifetime()
    assert fake_supervisor.resets == [None]
    assert any(r.levelname == "ERROR" and "7" in r.getMessage() for r in caplog.records)


def test_an_idle_fl_api_adopts_a_selection_it_did_not_begin_as_a_run_lifetime(supervised_client, fake_supervisor):
    current = fake_supervisor.select({"Trust_1": "301"})

    app_module._follow_superlink_lifetime()

    assert app_module._lifetime == "run"
    assert app_module._superlink_lifetime == current.lifetime
    assert app_module._run_slots == {"Trust_1"}
    assert fake_supervisor.resets == []


# --- A run on an idle lifetime, which admits every trust, is ended ---


def test_a_run_active_on_an_idle_lifetime_is_ended(supervised_client, fake_supervisor, fake_flwr, caplog):
    """An fl-api process that stopped between `flwr run` and its checks can leave a run on an idle lifetime."""
    fake_flwr.runs = [{"run-id": "9", "status": "running"}]

    with caplog.at_level(logging.ERROR, logger="uvicorn"):
        app_module._end_runs_on_idle_lifetime()

    assert fake_supervisor.resets == [None]
    assert fake_flwr.order == ["list", "reset"]  # the reset ends the run; no `flwr stop` before it
    assert app_module._lifetime == "idle"
    assert any(r.levelname == "ERROR" and "9" in r.getMessage() for r in caplog.records)


def test_a_run_on_an_idle_lifetime_is_stopped_when_the_reset_fails(supervised_client, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "9", "status": "running"}]
    fake_supervisor.failures = [HTTPException(502, "The SuperLink did not answer")]

    app_module._end_runs_on_idle_lifetime()

    assert fake_flwr.order == ["list", "reset", "stop"]


@pytest.mark.parametrize("runs", [[], [{"run-id": "9", "status": "finished:completed"}]])
def test_an_idle_lifetime_without_an_active_run_is_left_alone(supervised_client, fake_supervisor, fake_flwr, runs):
    fake_flwr.runs = runs

    app_module._end_runs_on_idle_lifetime()

    assert fake_supervisor.resets == []
    assert fake_flwr.order == ["list"]


def test_the_idle_check_waits_for_a_lifetime_change_under_way(supervised_client, fake_flwr):
    with app_module._lifetime_lock:
        app_module._end_runs_on_idle_lifetime()

    assert fake_flwr.order == []


def test_a_list_that_shows_a_run_on_an_idle_lifetime_ends_it(supervised_client, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "9", "status": "running"}]

    assert supervised_client.get("/list_runs").status_code == 200

    assert fake_supervisor.resets == [None]


def test_the_watcher_looks_for_runs_while_idle(supervised_client, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "9", "status": "running"}]
    stop = threading.Event()
    watcher = threading.Thread(target=app_module._watch_run_lifetime, args=(stop, 0.01))
    watcher.start()
    try:
        for _ in range(500):
            if fake_supervisor.resets:
                break
            stop.wait(0.01)
    finally:
        stop.set()
        watcher.join(5)

    assert fake_supervisor.resets[0] is None


def test_the_watcher_stops_the_runs_of_an_unknown_run_lifetime_it_cannot_read(
    supervised_client, fake_supervisor, fake_flwr, monkeypatch
):
    """An unknown run lifetime whose supervisor stays unreadable may hold a run open to every trust."""
    app_module._forget_lifetime()
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_supervisor.read_failures = [UNREADABLE] * 10
    stopped: list[int] = []
    monkeypatch.setattr(app_module, "_stop_serverapp_after_run", lambda: stopped.append(1))

    for _ in range(app_module.UNREADABLE_LOOKS_BEFORE_STOP - 1):
        app_module._follow_superlink_lifetime()
    assert fake_flwr.order == []

    app_module._follow_superlink_lifetime()

    assert fake_flwr.order == ["list", "stop"]
    assert stopped == [1]
    assert fake_supervisor.resets == []


def test_a_readable_lifetime_starts_the_count_again(supervised_client, fake_supervisor, fake_flwr):
    app_module._forget_lifetime()
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_supervisor.select({"Trust_2": "202"})
    fake_supervisor.read_failures = [UNREADABLE, None, UNREADABLE]

    for _ in range(3):
        app_module._follow_superlink_lifetime()

    assert "stop" not in fake_flwr.order


@pytest.mark.parametrize("lifetime", ["idle", "run"])
def test_an_unreadable_supervisor_never_stops_a_lifetime_fl_api_knows(
    supervised_client, src_root, fake_supervisor, fake_flwr, lifetime
):
    if lifetime == "run":
        assert _submit(supervised_client, src_root).status_code == 200
    fake_flwr.order.clear()
    fake_flwr.runs = [{"run-id": "42", "status": "running"}] if lifetime == "run" else []
    fake_supervisor.read_failures = [UNREADABLE] * 10

    for _ in range(app_module.UNREADABLE_LOOKS_BEFORE_STOP + 1):
        app_module._follow_superlink_lifetime()

    assert "stop" not in fake_flwr.order


def test_the_watcher_looks_nothing_up_during_a_lifetime_change(supervised_client, fake_supervisor):
    with app_module._lifetime_lock:
        app_module._follow_superlink_lifetime()

    assert fake_supervisor.reads == 0


def test_an_unreachable_supervisor_changes_nothing(supervised_client, fake_supervisor):
    fake_supervisor.read_failures = [HTTPException(502, "did not answer")]
    known = app_module._superlink_lifetime

    app_module._follow_superlink_lifetime()

    assert app_module._superlink_lifetime == known


def test_the_watcher_looks_at_the_lifetime_while_idle(supervised_client, fake_supervisor, fake_flwr):
    stop = threading.Event()
    watcher = threading.Thread(target=app_module._watch_run_lifetime, args=(stop, 0.01))
    watcher.start()
    try:
        deadline = threading.Event()
        for _ in range(500):
            if fake_supervisor.reads >= 3:
                break
            deadline.wait(0.01)
    finally:
        stop.set()
        watcher.join(5)

    assert fake_supervisor.reads >= 3
    assert set(fake_flwr.order) <= {"list"}


# --- fl-api restarted: what start-up learns from the supervisor ---


def test_startup_during_a_run_restores_its_trusts(supervised, fake_supervisor, fake_flwr):
    """The run's trusts are the supervisor's selection, and every other key's trust is not in the run."""
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_flwr.nodes = {"202": "online"}
    run_lifetime = fake_supervisor.select({"Trust_2": "202"})

    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        assert fake_supervisor.resets == []
        assert app_module._lifetime == "run"
        assert app_module._current_run_id == "7"
        assert app_module._run_slots == {"Trust_2"}
        assert app_module._superlink_lifetime == run_lifetime.lifetime
        reply = test_client.get("/check_client_status")

    assert reply.json() == [
        {"name": "Trust_1", "status": "NOT_IN_RUN"},
        {"name": "Trust_2", "status": "CONNECTED"},
        {"name": "Trust_3", "status": "NOT_IN_RUN"},
    ]


def test_startup_with_a_run_on_an_idle_lifetime_ends_it(supervised, fake_supervisor, fake_flwr, caplog):
    """An idle lifetime admits every trust: a run found on it at start-up is ended by the reset to idle."""
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]

    with caplog.at_level(logging.INFO, logger="uvicorn"), TestClient(app_module.app):
        assert fake_supervisor.resets == [None]
        assert app_module._lifetime == "idle"
        assert app_module._current_run_id is None

    messages = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert any(level == "ERROR" and "7" in message for level, message in messages)
    assert any(message.startswith("Start-up reset: the SuperLink admits") for _, message in messages)
    assert "stop" not in fake_flwr.order


def test_startup_stops_a_run_on_an_idle_lifetime_when_the_reset_fails(
    supervised, fake_supervisor, fake_flwr, monkeypatch
):
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_supervisor.failures = [HTTPException(502, "The SuperLink did not answer")]
    stopped: list[int] = []
    monkeypatch.setattr(app_module, "_stop_serverapp_after_run", lambda: stopped.append(1))

    with TestClient(app_module.app):
        assert fake_flwr.order[-2:] == ["reset", "stop"]
        assert stopped == [1]


UNREADABLE = HTTPException(502, "The SuperLink's supervisor answered without a lifetime: {}")


@pytest.fixture
def no_read_retry_wait(monkeypatch):
    monkeypatch.setattr(app_module, "LIFETIME_READ_RETRY_SECONDS", 0.0)


@pytest.mark.parametrize("unreadable", ["error", "not-ready"])
def test_startup_stops_the_runs_of_a_superlink_whose_lifetime_cannot_be_read(
    supervised, fake_supervisor, fake_flwr, no_read_retry_wait, monkeypatch, caplog, unreadable
):
    """With the lifetime unknown, a run may be on an idle lifetime, open to every trust: it is stopped."""
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    if unreadable == "error":
        fake_supervisor.read_failures = [UNREADABLE] * app_module.LIFETIME_READ_ATTEMPTS
    else:
        fake_supervisor.current = SuperLinkLifetime(None, {}, False, None, ())
    stopped: list[int] = []
    monkeypatch.setattr(app_module, "_stop_serverapp_after_run", lambda: stopped.append(1))

    with caplog.at_level(logging.INFO, logger="uvicorn"), TestClient(app_module.app):
        assert fake_supervisor.reads == app_module.LIFETIME_READ_ATTEMPTS
        assert fake_flwr.order == ["list", "stop"]
        assert stopped == [1]
        assert fake_supervisor.resets == []
        assert app_module._lifetime == "run"
        assert app_module._superlink_lifetime is None

    assert any(r.getMessage().startswith("Start-up reset failed:") for r in caplog.records)


def test_startup_reads_the_lifetime_again_before_it_gives_up(
    supervised, fake_supervisor, fake_flwr, no_read_retry_wait
):
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_supervisor.select({"Trust_2": "202"})
    fake_supervisor.read_failures = [UNREADABLE]

    with TestClient(app_module.app):
        assert fake_supervisor.reads == 2
        assert "stop" not in fake_flwr.order
        assert app_module._run_slots == {"Trust_2"}


def test_startup_waits_for_the_idle_reset_as_long_as_its_keys_need(supervised, fake_supervisor, fake_flwr):
    """The SuperLink booted idle with every key: fl-api's reset to idle is given the time those keys take."""
    with TestClient(app_module.app):
        assert fake_supervisor.idle_counts == [3]


FIVE_KEYS = ("Trust_1", "Trust_2", "Trust_3", "Trust_4", "Trust_5")


def test_startup_waits_for_every_key_the_supervisor_holds_while_the_superlink_is_not_ready(
    supervised, fake_supervisor, fake_flwr
):
    """add-fl-kits restarts fl-api after adding keys: the reset to idle registers all of them, not the last count."""
    fake_supervisor.current = SuperLinkLifetime(None, {}, False, None, FIVE_KEYS)

    with TestClient(app_module.app):
        assert fake_supervisor.idle_counts == [5]


def test_a_return_to_idle_waits_for_the_keys_the_supervisor_last_reported(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    """Keys added during a run are registered by the return to idle, which is given their time too."""
    run_id = _submit(supervised_client, src_root).json()
    fake_supervisor.current = fake_supervisor.current._replace(keys=FIVE_KEYS)
    app_module._follow_superlink_lifetime()
    fake_flwr.runs = [{"run-id": run_id, "status": "finished:completed"}]

    supervised_client.get("/list_runs")

    assert fake_supervisor.resets[-1] is None
    assert fake_supervisor.idle_counts[-1] == 5


def test_a_return_to_idle_waits_by_the_idle_keys_last_seen(supervised_client, src_root, fake_supervisor, fake_flwr):
    run_id = _submit(supervised_client, src_root).json()
    fake_flwr.runs = [{"run-id": run_id, "status": "finished:completed"}]

    supervised_client.get("/list_runs")

    assert fake_supervisor.resets[-1] is None
    assert fake_supervisor.idle_counts[-1] == 3


@pytest.mark.parametrize(
    ("runs", "failures", "line"),
    [
        ([], [], "Start-up reset: the SuperLink admits Trust_1, Trust_2, Trust_3."),
        (
            [],
            [HTTPException(502, "the SuperLink did not answer")],
            "Start-up reset failed: the SuperLink did not answer",
        ),
        ([{"run-id": "7", "status": "running"}], [], "Start-up reset deferred: run 7 is in progress"),
    ],
    ids=["idle", "failed", "deferred"],
)
def test_startup_logs_the_outcome_of_its_reset(supervised, fake_supervisor, fake_flwr, caplog, runs, failures, line):
    """add_fl_kits_flower.sh reads these lines from the fl-api's log after its restart."""
    fake_flwr.runs = runs
    fake_supervisor.failures = list(failures)
    if runs:
        fake_supervisor.select({"Trust_1": "101"})

    with caplog.at_level(logging.INFO, logger="uvicorn"), TestClient(app_module.app):
        pass

    assert any(r.getMessage().startswith(line) for r in caplog.records), [r.getMessage() for r in caplog.records]


# --- add_fl_kits_flower.sh reads fl-api's log lines; they must say what it looks for ---

ADD_KITS = Path(__file__).resolve().parents[4] / "deploy/aws/scripts/add_fl_kits_flower.sh"
APP = Path(app_module.__file__)


def test_every_line_add_fl_kits_looks_for_is_one_fl_api_logs():
    script = ADD_KITS.read_text()
    matched = set(re.findall(r'\*"([^"$]+)"\*', script))  # the case arms' literal text, not its variables
    for pattern in re.findall(r"fl_api_log_line '([^']+)'", script):
        matched |= set(re.findall(r'"([^"]+)"', pattern))
    source = APP.read_text()

    assert {
        "idle lifetime admitting",
        "run lifetime admitting",
        "Start-up reset: ",
        "Start-up reset deferred",
    } <= matched
    for text in matched:
        assert text in source, f"add_fl_kits_flower.sh looks for {text!r}, which fl-api never logs"
