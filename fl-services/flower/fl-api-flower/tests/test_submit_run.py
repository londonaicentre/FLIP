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

import ast
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from tomlkit import parse

from fl_api import app as app_module
from fl_api.utils import serverapp_recycle
from fl_api.utils import supervisor as supervisor_module

_NUMPY_RUN_OK = (
    '{"success": true,"run-id":"5489160741982607593",'
    '"fab-id":"flwrlabs/quickstart-numpy","fab-name":"quickstart-numpy",'
    '"fab-version":"1.0.0","fab-hash":"9fcfbb69",'
    '"fab-filename":"flwrlabs.quickstart-numpy.1-0-0.9fcfbb69.fab"}'
)


# --- Production submit: /submit_run + /submit_job are UUID-strict ---


@pytest.mark.parametrize(
    ("endpoint", "stdout"),
    [
        ("/submit_run", _NUMPY_RUN_OK),
        # The /submit_job alias (what flip-api calls) behaves identically, here on a minimal output.
        ("/submit_job", '{"success": true,"run-id":"123"}'),
    ],
)
def test_submit_with_uuid_success(client, src_root, mock_flwr_run, endpoint, stdout):
    model_id = str(uuid4())
    (src_root / model_id).mkdir(parents=True, exist_ok=True)
    mock_flwr_run(stdout=stdout)

    response = client.post(f"{endpoint}/{model_id}")

    assert response.status_code == 200


@pytest.mark.parametrize("endpoint", ["/submit_run", "/submit_job"])
def test_production_submit_rejects_non_uuid(client, src_root, endpoint):
    """A non-UUID (e.g. a tutorial folder name) is rejected by FastAPI UUID validation (422)."""
    response = client.post(f"{endpoint}/numpy")

    assert response.status_code == 422


# --- Tutorial submit: /submit_tutorial is name-based (still traversal-guarded) ---


def test_submit_tutorial_success(client, src_root, mock_flwr_run):
    (src_root / "cat" / "numpy").mkdir(parents=True, exist_ok=True)
    mock_flwr_run(stdout=_NUMPY_RUN_OK)

    response = client.post("/submit_tutorial/numpy")

    assert response.status_code == 200


def _capture_run_config(monkeypatch, returncode: int = 0) -> dict:
    """Patch `flwr run`; record its --run-config path and contents (None when absent)."""
    captured: dict = {}

    def _capture(command, *_args, **_kwargs):
        captured["path"] = None
        captured["run_config"] = None
        if "--run-config" in command:
            # the temp file still exists here (before the finally block deletes it)
            captured["path"] = Path(command[command.index("--run-config") + 1])
            captured["run_config"] = parse(captured["path"].read_text())
        return subprocess.CompletedProcess(
            args=command,
            returncode=returncode,
            stdout='{"success": true,"run-id":"123"}' if returncode == 0 else "",
            stderr="" if returncode == 0 else "flwr: boom",
        )

    monkeypatch.setattr(app_module.subprocess, "run", _capture)
    return captured


_PLATFORM_CONFIG_TOML = 'num-server-rounds = 30\nlocal-epochs = 5\ncheckpoint = "model.pt"\n'


@pytest.mark.parametrize("with_config_toml", [True, False])
def test_submit_tutorial_runs_on_pyproject_values_not_config_toml(client, src_root, monkeypatch, with_config_toml):
    """A tutorial's config.toml holds its platform settings; the tutorial submit passes only flip-job-dir."""
    app_dir = src_root / "cat" / "spleen_app" / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    config_toml = app_dir / "config.toml"
    if with_config_toml:
        config_toml.write_text(_PLATFORM_CONFIG_TOML)
    captured = _capture_run_config(monkeypatch)

    response = client.post("/submit_tutorial/spleen_app")

    assert response.status_code == 200
    # no num-server-rounds / local-epochs / checkpoint: flwr falls back to the pyproject.toml values
    assert dict(captured["run_config"]) == {"flip-job-dir": str(app_dir)}
    assert not captured["path"].exists()
    if with_config_toml:
        assert config_toml.read_text() == _PLATFORM_CONFIG_TOML


@pytest.mark.parametrize("endpoint", ["/submit_run", "/submit_job"])
def test_platform_submit_merges_flip_job_dir_into_config_toml(client, src_root, monkeypatch, endpoint):
    """A platform submit applies the uploaded config.toml plus flip-job-dir, leaving the file untouched."""
    model_id = str(uuid4())
    app_dir = src_root / model_id / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    config_toml = app_dir / "config.toml"
    config_toml.write_text(_PLATFORM_CONFIG_TOML)
    captured = _capture_run_config(monkeypatch)

    response = client.post(f"{endpoint}/{model_id}")

    assert response.status_code == 200
    assert dict(captured["run_config"]) == {
        "num-server-rounds": 30,
        "local-epochs": 5,
        "checkpoint": "model.pt",
        "flip-job-dir": str(app_dir),
    }
    assert not captured["path"].exists()
    assert config_toml.read_text() == _PLATFORM_CONFIG_TOML


def test_platform_submit_without_config_toml_passes_no_run_config(client, src_root, monkeypatch):
    """With no uploaded config.toml a platform submit runs the template's values, no --run-config at all."""
    model_id = str(uuid4())
    (src_root / model_id).mkdir(parents=True, exist_ok=True)
    captured = _capture_run_config(monkeypatch)

    response = client.post(f"/submit_run/{model_id}")

    assert response.status_code == 200
    assert captured["run_config"] is None


def test_submit_removes_the_temp_run_config_when_flwr_fails(client, src_root, monkeypatch):
    """The temp --run-config file is deleted on the failure path too, where a leak would go unnoticed."""
    (src_root / "cat" / "spleen_app" / "app").mkdir(parents=True, exist_ok=True)
    captured = _capture_run_config(monkeypatch, returncode=1)

    response = client.post("/submit_tutorial/spleen_app")

    assert response.status_code == 500
    assert captured["path"] is not None
    assert not captured["path"].exists()


def test_submit_tutorial_folder_not_found(client, src_root):
    """A valid-but-nonexistent tutorial folder is rejected with 400."""
    response = client.post("/submit_tutorial/numpy")

    assert response.status_code == 400


def test_submit_tutorial_conflict_when_submission_in_progress(client, src_root):
    (src_root / "cat" / "numpy").mkdir(parents=True, exist_ok=True)
    app_module._submission_in_progress = True

    response = client.post("/submit_tutorial/numpy")

    assert response.status_code == 409


@pytest.mark.parametrize(
    ("exception", "returncode", "stdout", "stderr"),
    [
        (OSError("boom"), 0, "", ""),
        (None, 1, "", "failed"),
        (None, 0, "not-json", ""),
    ],
)
def test_submit_tutorial_execution_failures(
    client,
    src_root,
    mock_flwr_run,
    exception,
    returncode,
    stdout,
    stderr,
):
    (src_root / "cat" / "numpy").mkdir(parents=True, exist_ok=True)

    if exception is not None:
        mock_flwr_run(exception=exception)
    else:
        mock_flwr_run(returncode=returncode, stdout=stdout, stderr=stderr)

    response = client.post("/submit_tutorial/numpy")

    assert response.status_code == 500


# --- Validator units ---


@pytest.mark.parametrize("bad", ["..", "../etc", "a/b", ".hidden"])
def test_validate_tutorial_folder_rejects_traversal(src_root, bad):
    """Tutorial folder names with traversal sequences or separators are rejected (400)."""
    with pytest.raises(HTTPException) as exc:
        app_module._validate_tutorial_folder(bad)
    assert exc.value.status_code == 400


# --- Tutorial submit resolves <category>/<name> (FLIP#1500: fl-tutorials/flower mirrors the NVFLARE tree) ---


def test_resolve_tutorial_dir_finds_the_categorised_folder(src_root):
    (src_root / "image_classification" / "numpy").mkdir(parents=True)

    assert app_module._resolve_tutorial_dir("numpy") == src_root / "image_classification" / "numpy"


def test_resolve_tutorial_dir_ignores_a_flat_leftover_beside_the_categorised_folder(src_root):
    """After a pull without `git clean -fdX` the old flat folder survives as ignored caches; it is not a tutorial."""
    (src_root / "numpy" / "app" / "__pycache__").mkdir(parents=True)
    (src_root / "cat" / "numpy").mkdir(parents=True)

    assert app_module._resolve_tutorial_dir("numpy") == src_root / "cat" / "numpy"


def test_resolve_tutorial_dir_refuses_a_name_in_two_categories(src_root):
    (src_root / "image_classification" / "numpy").mkdir(parents=True)
    (src_root / "tabular_classification" / "numpy").mkdir(parents=True)

    with pytest.raises(HTTPException) as exc:
        app_module._resolve_tutorial_dir("numpy")
    assert exc.value.status_code == 400
    assert "exactly once" in str(exc.value.detail)
    assert "image_classification/numpy, tabular_classification/numpy" in str(exc.value.detail)


def test_resolve_tutorial_dir_names_where_it_looked_when_nothing_matches(src_root):
    (src_root / "image_classification").mkdir(parents=True)

    with pytest.raises(HTTPException) as exc:
        app_module._resolve_tutorial_dir("numpy")
    assert exc.value.status_code == 400
    assert "<category>/" in str(exc.value.detail)
    assert "found: none" in str(exc.value.detail)


# --- Supervised nets: each run gets a SuperLink holding only its trusts' keys (#2162) ---

MODEL = "6f1c2a8e-3b4d-4e5f-9a0b-1c2d3e4f5a6b"


def _model_dir(src_root: Path, model_id: str = MODEL) -> Path:
    job_dir = src_root / model_id / "app"
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir.parent


def test_submit_resets_to_the_selected_trusts_before_flwr_run(supervised_client, src_root, fake_supervisor, fake_flwr):
    _model_dir(src_root)

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1", "Trust_2"]})

    assert response.status_code == 200
    assert response.json() == "42"
    assert fake_supervisor.resets == [["Trust_1", "Trust_2"]]
    assert fake_flwr.order == ["list", "reset", "run"]
    assert app_module._lifetime == "run"
    assert app_module._run_slots == {"Trust_1", "Trust_2"}
    assert app_module._run_models == {"42": MODEL}
    assert app_module._node_trust_mapping == {"101": "Trust_1", "102": "Trust_2"}


@pytest.mark.parametrize("status", ["running", "pending", "starting"])
def test_submit_refuses_while_a_run_is_in_progress(supervised_client, src_root, fake_supervisor, fake_flwr, status):
    _model_dir(src_root)
    fake_flwr.runs = [{"run-id": "7", "status": status}]

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 409
    assert fake_supervisor.resets == []
    assert fake_flwr.order == ["list"]


def test_submit_after_an_ended_run_starts_the_next_lifetime(supervised_client, src_root, fake_supervisor, fake_flwr):
    _model_dir(src_root)
    fake_flwr.runs = [{"run-id": "7", "status": "finished:completed"}]

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 200
    assert fake_supervisor.resets == [["Trust_1"]]


@pytest.mark.parametrize("params", [{}, {"trusts": []}])
def test_submit_without_trusts_is_400_when_supervised(supervised_client, src_root, fake_supervisor, fake_flwr, params):
    _model_dir(src_root)

    response = supervised_client.post(f"/submit_job/{MODEL}", params=params)

    assert response.status_code == 400
    assert "trusts" in response.json()["detail"]
    assert fake_flwr.order == []


def test_supervisor_400_fails_the_submit_and_leaves_the_net_idle(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    """A 400 restarted nothing: the idle SuperLink is as it was, so no second reset is asked for."""
    _model_dir(src_root)
    fake_supervisor.failures = [HTTPException(400, "unknown slot 'Trust_x': a slot is named Trust_<N>")]

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_x"]})

    assert response.status_code == 400
    assert "Trust_x" in response.json()["detail"]
    assert fake_supervisor.resets == [["Trust_x"]]
    assert "run" not in fake_flwr.order
    assert app_module._lifetime == "idle"


def test_supervisor_unreachable_is_502(supervised_client, src_root, fake_supervisor, fake_flwr):
    _model_dir(src_root)
    fake_supervisor.failures = [HTTPException(502, "The SuperLink's supervisor did not answer: refused")]

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 502
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert "run" not in fake_flwr.order


def test_a_failed_flwr_run_returns_the_net_to_idle(supervised_client, src_root, fake_supervisor, fake_flwr):
    _model_dir(src_root)
    fake_flwr.run_returncode = 1

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 500
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert fake_flwr.order == ["list", "reset", "run", "reset"]
    assert app_module._lifetime == "idle"
    assert app_module._run_models == {}


def test_a_failed_return_to_idle_leaves_the_net_waiting_for_the_next_look(
    supervised_client, src_root, fake_supervisor, fake_flwr
):
    """A reset that fails leaves the SuperLink with no key and no run; the next list returns the net to idle."""
    _model_dir(src_root)
    fake_flwr.run_returncode = 1
    fake_supervisor.failures = [None, HTTPException(502, "The SuperLink did not answer")]

    assert supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]}).status_code == 500
    assert app_module._lifetime == "run"
    assert app_module._current_run_id is None
    assert app_module._node_trust_mapping == {}

    assert supervised_client.get("/list_runs").status_code == 200
    assert fake_supervisor.resets == [["Trust_1"], None, None]
    assert app_module._lifetime == "idle"


@pytest.mark.parametrize("tutorial", ["numpy", "missing"])
def test_tutorial_submit_is_refused_on_a_supervised_net(
    supervised_client, src_root, fake_supervisor, fake_flwr, tutorial
):
    """A tutorial names no trusts, so it runs only on a net opted out of supervision (the standalone composes)."""
    (src_root / "cat" / "numpy").mkdir(parents=True)

    response = supervised_client.post(f"/submit_tutorial/{tutorial}")

    assert response.status_code == 409
    assert "FLOWER_SUPERVISOR_DISABLED=1" in response.json()["detail"]
    assert fake_supervisor.resets == []
    assert fake_flwr.order == []
    assert app_module._lifetime == "idle"


def test_a_supervisor_reply_naming_an_unselected_slot_fails_the_submit_and_returns_to_idle(
    supervised_client, src_root, fake_flwr, monkeypatch
):
    """The real client of the supervisor, against a supervisor that registers a slot the run did not select."""
    replies = [{"Trust_1": "101", "Trust_3": "103"}, {"Trust_1": "104", "Trust_2": "105", "Trust_3": "106"}]
    asked: list = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["slots"])
            reply = {"lifetime": f"lifetime-{len(asked)}", "nodes": replies.pop(0), "slots": asked[-1]}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SUPERVISOR_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(app_module, "reset_superlink", supervisor_module.reset_superlink)
    _model_dir(src_root)
    try:
        response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})
    finally:
        server.shutdown()
        server.server_close()

    assert response.status_code == 502
    assert "Trust_3" in response.json()["detail"]
    assert asked == [["Trust_1"], None]
    assert "run" not in fake_flwr.order
    assert app_module._lifetime == "idle"
    assert app_module._node_trust_mapping == {"104": "Trust_1", "105": "Trust_2", "106": "Trust_3"}


def test_platform_submit_removes_every_other_models_files(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch, tmp_path
):
    """Only the run's own job folder and credential remain once its SuperLink lifetime has begun."""
    own, other = _model_dir(src_root), _model_dir(src_root, "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
    (other / "app" / "model.pt").write_text("weights")
    tutorial = src_root / "cat" / "numpy"
    tutorial.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    linked = src_root / "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
    linked.symlink_to(outside)
    credentials = src_root / ".job-credentials"
    credentials.mkdir()
    (credentials / MODEL).write_text("own")
    (credentials / other.name).write_text("other")
    monkeypatch.setenv("JOB_CREDENTIAL_DIR", str(credentials))
    seen_at_run: list[set[str]] = []
    fake_flwr.on_run = lambda _command: seen_at_run.append({p.name for p in src_root.iterdir()})

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 200
    assert seen_at_run == [{MODEL, "cat", ".job-credentials"}]
    assert own.is_dir()
    assert tutorial.is_dir()
    assert (outside / "keep").read_text() == "keep"
    assert sorted(p.name for p in credentials.iterdir()) == [MODEL]


def test_a_failed_cleanup_fails_the_submit_and_returns_to_idle(
    supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch
):
    _model_dir(src_root)
    _model_dir(src_root, "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")

    def _refuse(_path):
        raise PermissionError("read-only")

    monkeypatch.setattr(app_module, "_remove_path", _refuse)

    response = supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]})

    assert response.status_code == 500
    assert "read-only" in response.json()["detail"]
    assert "run" not in fake_flwr.order
    assert fake_supervisor.resets == [["Trust_1"], None]


@pytest.mark.parametrize("runs", [[], [{"run-id": "7", "status": "finished:completed"}]])
def test_startup_resets_to_idle_without_a_run(supervised, fake_supervisor, fake_flwr, runs):
    fake_flwr.runs = runs

    with TestClient(app_module.app):
        assert fake_supervisor.resets == [None]
        assert app_module._lifetime == "idle"
        assert app_module._idle_slots == {"Trust_1", "Trust_2", "Trust_3"}


def test_startup_during_a_run_does_not_reset(supervised, fake_supervisor, fake_flwr):
    fake_flwr.runs = [{"run-id": "7", "status": "running"}]
    fake_supervisor.select({"Trust_1": "101"})

    with TestClient(app_module.app):
        assert fake_supervisor.resets == []
        assert app_module._lifetime == "run"
        assert app_module._current_run_id == "7"


def test_startup_that_cannot_list_runs_returns_to_idle_at_the_next_look(
    supervised, fake_supervisor, fake_flwr, monkeypatch
):
    """A SuperLink not yet answering at start-up leaves the lifetime unknown; the first list that works settles it."""
    failed: list[list[str]] = []

    def _first_list_fails(command, *args, **kwargs):
        if command[1] == "list" and not failed:
            failed.append(command)
            return subprocess.CompletedProcess(args=command, returncode=1, stdout="", stderr="not ready")
        return fake_flwr(command, *args, **kwargs)

    monkeypatch.setattr(app_module.subprocess, "run", _first_list_fails)

    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        assert fake_supervisor.resets == []
        assert app_module._lifetime == "run"
        assert app_module._current_run_id is None

        assert test_client.get("/list_runs").status_code == 200
        assert fake_supervisor.resets == [None]
        assert app_module._lifetime == "idle"


# --- Without a supervisor: refused, unless the operator opts out (Ruling 3) ---


@pytest.mark.parametrize("path", [f"/submit_job/{MODEL}", "/submit_tutorial/numpy"])
def test_submit_is_refused_without_a_supervisor_or_the_opt_out(client, src_root, fake_flwr, monkeypatch, path):
    monkeypatch.delenv("FLOWER_SUPERVISOR_DISABLED")
    _model_dir(src_root)
    (src_root / "cat" / "numpy").mkdir(parents=True)

    response = client.post(path, params={"trusts": ["Trust_1"]})

    assert response.status_code == 503
    assert "SUPERVISOR_URL" in response.json()["detail"]
    assert fake_flwr.order == []


def test_the_opt_out_submits_as_before(client, src_root, fake_flwr, fake_supervisor):
    other = _model_dir(src_root, "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
    _model_dir(src_root)

    assert client.post(f"/submit_job/{MODEL}").status_code == 200
    assert client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]}).status_code == 200
    assert fake_supervisor.resets == []
    assert fake_flwr.order == ["run", "run"]
    assert other.is_dir()
    assert app_module._lifetime == "idle"


def test_the_opt_out_is_logged_once_at_startup(src_root, caplog):
    with caplog.at_level("WARNING"), TestClient(app_module.app):
        pass

    warnings = [r for r in caplog.records if "FLOWER_SUPERVISOR_DISABLED" in r.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"
    assert "not scoped" in warnings[0].getMessage()


def test_startup_does_not_wait_for_the_reset(supervised, fake_supervisor, monkeypatch):
    """A reset can take minutes; the FL API serves /health meanwhile, and a submit waits for the lifetime lock."""
    started: list = []
    monkeypatch.setattr(app_module, "_run_in_background", started.append)

    with TestClient(app_module.app):
        assert started == [app_module._settle_lifetime_at_startup]
        assert fake_supervisor.resets == []
        started[0]()  # the settle, which releases the lock start-up took


def test_the_lifetime_lock_is_held_from_startup_until_the_lifetime_is_settled(supervised, fake_supervisor, monkeypatch):
    """No request acts on the default "idle" record before the start-up reset has settled the real lifetime."""
    started: list = []
    monkeypatch.setattr(app_module, "_run_in_background", started.append)

    with TestClient(app_module.app):
        assert app_module._lifetime_lock.locked()
        started[0]()
        assert not app_module._lifetime_lock.locked()


def test_the_lifetime_lock_is_released_when_the_settle_fails(supervised, monkeypatch):
    monkeypatch.setattr(app_module, "_run_in_background", lambda target: None)
    monkeypatch.setattr(app_module, "_settle_lifetime", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    with TestClient(app_module.app):
        assert app_module._lifetime_lock.locked()
        with pytest.raises(RuntimeError):
            app_module._settle_lifetime_at_startup()
        assert not app_module._lifetime_lock.locked()


# --- The timeout chain: each hop ends inside its caller's timeout (#2162) ---

FL_SERVICE = Path(__file__).resolve().parents[4] / "flip-api/src/flip_api/fl_services/services/fl_service.py"


def _timeouts_by_subcommand(monkeypatch, fake_flwr) -> dict[str, float]:
    seen: dict[str, float] = {}

    def _run(command, *args, **kwargs):
        seen.setdefault(command[1], kwargs["timeout"])
        return fake_flwr(command, *args, **kwargs)

    monkeypatch.setattr(app_module.subprocess, "run", _run)
    return seen


def test_flwr_run_has_its_own_timeout(supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch):
    """`flwr run` builds and uploads the whole app, so it is not held to the other commands' minute."""
    _model_dir(src_root)
    seen = _timeouts_by_subcommand(monkeypatch, fake_flwr)

    assert supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]}).status_code == 200

    assert seen == {"list": app_module.FLOWER_CLI_TIMEOUT_DEFAULT, "run": app_module.FLOWER_RUN_TIMEOUT_DEFAULT}


def test_the_flwr_timeouts_are_configurable(supervised_client, src_root, fake_supervisor, fake_flwr, monkeypatch):
    _model_dir(src_root)
    monkeypatch.setenv("FLOWER_CLI_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("FLOWER_RUN_TIMEOUT_SECONDS", "900")
    seen = _timeouts_by_subcommand(monkeypatch, fake_flwr)

    assert supervised_client.post(f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"]}).status_code == 200

    assert seen == {"list": 30.0, "run": 900.0}


# --- The hub's deadline: no `flwr run` starts that could end after flip-api stops waiting (#2162) ---

# What `flwr run` and the lifetime check after it may take on the defaults.
RUN_NEEDS = app_module.FLOWER_RUN_TIMEOUT_DEFAULT + supervisor_module.LIFETIME_TIMEOUT_SECONDS


@pytest.fixture
def app_clock(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(app_module, "_monotonic", lambda: clock["now"])
    return clock


def test_a_submit_whose_deadline_cannot_be_met_starts_nothing(
    supervised_client, src_root, fake_supervisor, fake_flwr, app_clock
):
    _model_dir(src_root)

    response = supervised_client.post(
        f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"], "deadline_seconds": RUN_NEEDS - 1}
    )

    assert response.status_code == 504
    assert "not started" in response.json()["detail"]
    assert fake_flwr.order == []
    assert app_module._lifetime == "idle"


def test_a_deadline_that_passes_before_flwr_run_returns_the_net_to_idle(
    supervised_client, src_root, fake_supervisor, fake_flwr, app_clock, monkeypatch
):
    """The reset and the wait for a ServerApp take time; a run that could no longer answer in time is not started."""
    _model_dir(src_root)

    def slow_reset(slots, *, idle_slots=0):
        app_clock["now"] += 60
        return fake_supervisor(slots, idle_slots=idle_slots)

    monkeypatch.setattr(app_module, "reset_superlink", slow_reset)

    response = supervised_client.post(
        f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"], "deadline_seconds": RUN_NEEDS + 30}
    )

    assert response.status_code == 504
    assert fake_flwr.order == ["list", "reset", "reset"]
    assert fake_supervisor.resets == [["Trust_1"], None]
    assert app_module._lifetime == "idle"


def test_a_submit_within_its_deadline_runs(supervised_client, src_root, fake_supervisor, fake_flwr, app_clock):
    _model_dir(src_root)

    response = supervised_client.post(
        f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"], "deadline_seconds": RUN_NEEDS}
    )

    assert response.status_code == 200
    assert fake_flwr.order == ["list", "reset", "run"]


def test_the_deadline_counts_from_when_the_submit_arrived(
    supervised_client, src_root, fake_supervisor, fake_flwr, app_clock, monkeypatch
):
    """Time spent before the run, such as waiting for the lifetime lock, comes out of the hub's wait too."""
    _model_dir(src_root)
    real_list = app_module._active_runs

    def slow_list():
        app_clock["now"] += 30
        return real_list()

    monkeypatch.setattr(app_module, "_active_runs", slow_list)

    response = supervised_client.post(
        f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"], "deadline_seconds": RUN_NEEDS + 10}
    )

    assert response.status_code == 504
    assert "run" not in fake_flwr.order


def test_the_deadline_holds_on_an_unsupervised_net(client, src_root, fake_flwr, app_clock):
    _model_dir(src_root)

    response = client.post(f"/submit_job/{MODEL}", params={"deadline_seconds": RUN_NEEDS - 1})

    assert response.status_code == 504
    assert fake_flwr.order == []


@pytest.mark.parametrize("deadline", [0, -5])
def test_a_deadline_must_be_positive(supervised_client, src_root, fake_supervisor, fake_flwr, deadline):
    _model_dir(src_root)

    response = supervised_client.post(
        f"/submit_job/{MODEL}", params={"trusts": ["Trust_1"], "deadline_seconds": deadline}
    )

    assert response.status_code == 422
    assert fake_flwr.order == []


def _flip_api_constant(name: str) -> int:
    for node in ast.parse(FL_SERVICE.read_text()).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [name]:
            return ast.literal_eval(node.value)
    raise AssertionError(f"no {name} in {FL_SERVICE}")


@pytest.mark.parametrize("trusts", range(1, 21))
def test_flip_api_waits_longer_for_a_submit_than_the_submit_can_take(trusts):
    """flip-api waits longer than a submit can take, so a submit is not refused for its deadline on the defaults.

    The deadline flip-api sends keeps a run it has stopped waiting for from starting; this keeps it from mattering.
    The worst case, on the defaults, for a run of N trusts: the run list, the reset to the run's N keys, on ECS a
    stop when none is recorded (list + stop) and the wait for a fresh ServerApp task with one look in flight at its
    deadline (two lists, a describe and a stop), the lifetime check, `flwr run`, the lifetime check, then on failure
    `flwr stop`, the reset back to idle and a stop. flip-api must also outwait the longest of what the submit may
    queue behind for the lifetime lock: a return to idle (reset + stop); the watcher's lifetime check; its look for
    a run on an idle lifetime, which ends one (list, reset, `flwr stop` when the reset failed, stop); and its stop of
    the runs of a lifetime it cannot read (lifetime check, list, `flwr stop`, stop). Idle resets are counted at N
    keys, the most flip-api knows of, so the margin is for a net with about as many keys as the run has trusts. With
    more keys a queued submit can take longer; the deadline then refuses it (504), and never starts a run late.
    """
    ecs = serverapp_recycle.ECS_CALL_MAX_SECONDS
    cli = app_module.FLOWER_CLI_TIMEOUT_DEFAULT
    check = supervisor_module.LIFETIME_TIMEOUT_SECONDS
    reset = supervisor_module.reset_timeout_seconds(trusts)
    worst = (
        cli
        + reset
        + 2 * ecs
        + serverapp_recycle.FRESH_TIMEOUT_DEFAULT
        + 4 * ecs
        + check
        + app_module.FLOWER_RUN_TIMEOUT_DEFAULT
        + check
        + cli
        + reset
        + 2 * ecs
    )
    assert worst - 60 * trusts == 1100, "update the sum in flip-api's fl_service.py comment"
    queued = max(reset + 2 * ecs, check, cli + reset + cli + 2 * ecs, check + cli + cli + 2 * ecs)
    assert queued - 30 * trusts == 360, "update the sum in flip-api's fl_service.py comment"

    allowed = _flip_api_constant("SUBMIT_JOB_TIMEOUT_BASE_SECONDS") + trusts * _flip_api_constant(
        "SUBMIT_JOB_TIMEOUT_PER_TRUST_SECONDS"
    )
    assert allowed - (worst + queued) >= 180
    # The deadline flip-api sends is its wait less the time its answer takes to arrive.
    assert allowed - _flip_api_constant("SUBMIT_JOB_ANSWER_MARGIN_SECONDS") > worst + queued
