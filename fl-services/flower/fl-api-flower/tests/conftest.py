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

import ipaddress
import json
import os
import subprocess

import pytest
from fastapi.testclient import TestClient

# The key every route but /health requires; the client fixture presents it (fl_api/utils/auth.py).
os.environ.setdefault("FL_API_KEY", "test-fl-api-key")  # pragma: allowlist secret

from fastapi import HTTPException  # noqa: E402

from fl_api import app as app_module  # noqa: E402
from fl_api.utils import validation  # noqa: E402

# The real ones, before every test replaces them (an inline call; no watcher).
REAL_RUN_IN_BACKGROUND = app_module._run_in_background
REAL_START_RUN_WATCHER = app_module._start_run_watcher


@pytest.fixture
def client():
    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        yield test_client


@pytest.fixture
def src_root(tmp_path, monkeypatch):
    root = tmp_path / "src"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FLOWER_SRC_ROOT", str(root))
    return root


@pytest.fixture(autouse=True)
def reset_submission_state():
    app_module._submission_in_progress = False
    yield
    app_module._submission_in_progress = False


@pytest.fixture(autouse=True)
def reset_node_mapping():
    app_module._node_trust_mapping.clear()
    yield
    app_module._node_trust_mapping.clear()


def _reset_lifetime_state() -> None:
    app_module._lifetime = "idle"
    app_module._run_slots = set()
    app_module._idle_slots = set()
    app_module._current_run_id = None
    app_module._run_models.clear()
    app_module._idle_return_generation = None


@pytest.fixture(autouse=True)
def reset_lifetime_state(monkeypatch):
    """Start every test on an idle net with no supervisor, today's behaviour by explicit opt-out (#2162).

    The return to idle runs inline here, so a test sees its effects as soon as the request returns, and no run
    watcher starts, so nothing looks at runs behind a test's back. Tests of the supervised path set
    ``SUPERVISOR_URL`` through ``supervised_client``; the refusal test unsets the opt-out.
    """
    monkeypatch.delenv("SUPERVISOR_URL", raising=False)
    monkeypatch.setenv("FLOWER_SUPERVISOR_DISABLED", "1")
    monkeypatch.setattr(app_module, "_run_in_background", lambda target: target())
    monkeypatch.setattr(app_module, "_start_run_watcher", lambda: None)
    _reset_lifetime_state()
    yield
    _reset_lifetime_state()


class FakeFlwr:
    """The `flwr` CLI, faked per subcommand; every call is appended to ``order``."""

    def __init__(self, order: list[str]):
        self.order = order
        self.runs: list[dict] = []  # what `flwr list` reports: {"run-id": ..., "status": <flwr status>}
        self.list_returncode = 0
        self.run_returncode = 0
        self.run_id = "42"
        self.stop_returncode = 0
        self.nodes: dict[str, str] = {}  # what `flwr federation list` reports: {node_id: status}
        self.on_run = None  # called with the `flwr run` command, before it answers

    def __call__(self, command, *_args, **_kwargs):
        subcommand = command[1]
        self.order.append(subcommand)
        returncode, stdout = 0, ""
        if subcommand == "list":
            returncode = self.list_returncode
            stdout = json.dumps({"success": True, "runs": self.runs}) if returncode == 0 else ""
        elif subcommand == "run":
            if self.on_run is not None:
                self.on_run(command)
            returncode = self.run_returncode
            stdout = json.dumps({"success": True, "run-id": self.run_id}) if returncode == 0 else ""
        elif subcommand == "stop":
            returncode = self.stop_returncode
            stdout = json.dumps({"success": True, "run-id": command[2]}) if returncode == 0 else ""
        elif subcommand == "federation":
            stdout = json.dumps(
                {"federation": {"nodes": [{"node_id": n, "status": st} for n, st in self.nodes.items()]}}
            )
        return subprocess.CompletedProcess(args=command, returncode=returncode, stdout=stdout, stderr="flwr: boom")


class FakeSupervisor:
    """``reset_superlink``, faked: records each reset in ``resets`` and ``order``, or raises the queued failure."""

    def __init__(self, order: list[str], every_slot: list[str]):
        self.order = order
        self.every_slot = every_slot
        self.resets: list[list[str] | None] = []
        self.failures: list[HTTPException | None] = []  # consumed one per reset; None succeeds

    @staticmethod
    def node_id(slot: str) -> str:
        return f"10{slot.removeprefix('Trust_')}"

    def __call__(self, slots):
        self.resets.append(slots)
        self.order.append("reset")
        failure = self.failures.pop(0) if self.failures else None
        if failure is not None:
            raise failure
        return {slot: self.node_id(slot) for slot in (self.every_slot if slots is None else slots)}


@pytest.fixture
def flwr_calls() -> list[str]:
    return []


@pytest.fixture
def fake_flwr(monkeypatch, flwr_calls):
    fake = FakeFlwr(flwr_calls)
    monkeypatch.setattr(app_module.subprocess, "run", fake)
    return fake


@pytest.fixture
def fake_supervisor(monkeypatch, flwr_calls):
    fake = FakeSupervisor(flwr_calls, ["Trust_1", "Trust_2", "Trust_3"])
    monkeypatch.setattr(app_module, "reset_superlink", fake)
    return fake


@pytest.fixture
def supervised(monkeypatch, src_root, fake_flwr, fake_supervisor):
    """A supervised net's environment; the FL API is not started yet, so a test can stage what start-up sees."""
    monkeypatch.setenv("SUPERVISOR_URL", "http://supervisor.test:8100")
    monkeypatch.setenv("FLOWER_SUPERVISOR_KEY", "test-supervisor-key")  # pragma: allowlist secret
    monkeypatch.delenv("FLOWER_SUPERVISOR_DISABLED", raising=False)


@pytest.fixture
def supervised_client(supervised, fake_flwr, fake_supervisor):
    """A client of a supervised FL API that has started on an idle net; the start-up calls are forgotten."""
    with TestClient(app_module.app) as test_client:
        test_client.headers["X-FL-API-Key"] = os.environ["FL_API_KEY"]
        assert fake_supervisor.resets == [None]
        fake_flwr.order.clear()
        fake_supervisor.resets.clear()
        yield test_client


@pytest.fixture
def mock_flwr_run(monkeypatch):
    def _mock(*, returncode=0, stdout="", stderr="", exception=None, by_command=None):
        if exception is not None:

            def _raise(*_args, **_kwargs):
                raise exception

            monkeypatch.setattr(app_module.subprocess, "run", _raise)
            return

        if by_command is not None:
            # by_command: {flwr_subcommand: {"returncode": int, "stdout": str, "stderr": str}}
            # e.g. {"stop": {...}, "list": {...}}. command is ["flwr", "<subcommand>", ...].
            def _dispatch(command, *_args, **_kwargs):
                subcommand = command[1] if len(command) > 1 else ""
                spec = by_command.get(subcommand, {})
                return subprocess.CompletedProcess(
                    args=command,
                    returncode=spec.get("returncode", 0),
                    stdout=spec.get("stdout", ""),
                    stderr=spec.get("stderr", ""),
                )

            monkeypatch.setattr(app_module.subprocess, "run", _dispatch)
            return

        monkeypatch.setattr(
            app_module.subprocess,
            "run",
            lambda *_args, **_kwargs: subprocess.CompletedProcess(
                args=[],
                returncode=returncode,
                stdout=stdout,
                stderr=stderr,
            ),
        )

    return _mock


# A public address for the stub resolver below: what an S3 endpoint answers. Deliberately not a TEST-NET
# address — those sit in the IANA special-purpose registry and ``ipaddress`` flags them private, which is
# exactly the rejection the stub must never trigger.
STUB_PUBLIC_ADDRESS = ipaddress.ip_address("52.95.150.1")


@pytest.fixture(autouse=True)
def stub_public_resolver(monkeypatch):
    """Resolve every DNS name to one public address, so no test performs a real lookup (FLIP#905).

    ``validate_bundle_url`` resolves DNS names through ``validation.resolve_bundle_host`` and fails closed on
    a resolver error, so the non-resolving ``test.local`` / ``example.com`` bundle URLs used across the suite
    would otherwise be rejected by name resolution — or, worse, depend on the runner's DNS. Tests that need
    a specific answer patch the same seam again. The once-per-process empty-allow-list warning flag is reset
    alongside so the tests of that warning observe its first emission.

    Returns:
        Callable: The real ``resolve_bundle_host`` this fixture displaced, for the one test that exercises it
        against a patched ``socket.getaddrinfo``.
    """
    real_resolve_bundle_host = validation.resolve_bundle_host
    monkeypatch.setattr(validation, "resolve_bundle_host", lambda hostname: [STUB_PUBLIC_ADDRESS])
    monkeypatch.setattr(validation, "_warned_empty_allow_list", False)
    return real_resolve_bundle_host
