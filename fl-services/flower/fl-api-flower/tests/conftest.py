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
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

# The key every route but /health requires; the client fixture presents it (fl_api/utils/auth.py).
os.environ.setdefault("FL_API_KEY", "test-fl-api-key")  # pragma: allowlist secret

from fastapi import HTTPException  # noqa: E402

from fl_api import app as app_module  # noqa: E402
from fl_api.utils import serverapp_recycle, validation  # noqa: E402
from fl_api.utils.supervisor import SuperLinkLifetime  # noqa: E402

# The real ones, before every test replaces them (an inline call; no watcher).
REAL_RUN_IN_BACKGROUND = app_module._run_in_background
REAL_START_RUN_WATCHER = app_module._start_run_watcher
REAL_ECS_CLIENT = serverapp_recycle._ecs_client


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


def _no_ecs():
    raise AssertionError("ECS was called on a hub that does not run the ServerApp on ECS")


def _reset_lifetime_state() -> None:
    app_module._lifetime = "idle"
    app_module._run_slots = set()
    app_module._idle_slots = set()
    app_module._current_run_id = None
    app_module._superlink_lifetime = None
    app_module._unreadable_looks = 0
    app_module._supervisor_keys = None
    app_module._run_models.clear()
    app_module._serverapp_fresh_after = None
    serverapp_recycle._stopped_arns.clear()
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
    # The Compose hub's shape: no ECS, and a test that reaches for it fails (fake_ecs enables it).
    monkeypatch.delenv(serverapp_recycle.CLUSTER_ENV, raising=False)
    monkeypatch.delenv(serverapp_recycle.SERVICE_ENV, raising=False)
    monkeypatch.setattr(serverapp_recycle, "_ecs_client", _no_ecs)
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
    """The SuperLink's supervisor, faked: ``reset_superlink`` and ``read_lifetime``.

    Each reset is recorded in ``resets`` and ``order`` (with the ``idle_slots`` it was given in ``idle_counts``),
    raises the queued failure, or starts a lifetime with a new id, ``lifetime-<n>``, idle (``slots`` None) or for
    the selection. ``current`` is what ``read_lifetime`` reports: the SuperLink booted idle with every key, then the
    last reset's lifetime (none ready after a failed one that restarted it). ``restart`` is a restart outside fl-api;
    ``select`` a run lifetime started by another fl-api. Reads are counted in ``reads``,
    and appended to ``order`` as ``lifetime`` when ``trace_reads`` is set.
    """

    def __init__(self, order: list[str], every_slot: list[str]):
        self.order = order
        self.every_slot = every_slot
        self.resets: list[list[str] | None] = []
        self.idle_counts: list[int] = []
        self.failures: list[Exception | None] = []  # consumed one per reset; None succeeds
        self.read_failures: list[HTTPException | None] = []  # consumed one per read; None answers
        self.reads = 0
        self.trace_reads = False
        self._started = 0
        self.current = self.restart()

    @staticmethod
    def node_id(slot: str) -> str:
        return f"10{slot.removeprefix('Trust_')}"

    def _start(self, nodes: dict[str, str], slots: list[str] | None = None) -> SuperLinkLifetime:
        self.current = SuperLinkLifetime(f"lifetime-{self._started}", nodes, True, slots, tuple(self.every_slot))
        self._started += 1
        return self.current

    def select(self, nodes: dict[str, str]) -> SuperLinkLifetime:
        """A run lifetime for the slots of ``nodes``."""
        return self._start(nodes, list(nodes))

    def restart(self, nodes: dict[str, str] | None = None) -> SuperLinkLifetime:
        """The SuperLink restarted outside fl-api: idle, every key, under node ids of its own."""
        if nodes is None:
            nodes = {slot: f"9{self._started}{slot.removeprefix('Trust_')}" for slot in self.every_slot}
        return self._start(nodes)

    def __call__(self, slots, *, idle_slots=0):
        self.resets.append(slots)
        self.idle_counts.append(idle_slots)
        self.order.append("reset")
        failure = self.failures.pop(0) if self.failures else None
        if failure is not None:
            if getattr(failure, "status_code", None) != 400:  # a 400 restarted nothing
                self.current = SuperLinkLifetime(None, {}, False, None, tuple(self.every_slot))
            raise failure
        if slots is None:
            return self._start({slot: self.node_id(slot) for slot in self.every_slot})
        return self.select({slot: self.node_id(slot) for slot in slots})

    def read(self) -> SuperLinkLifetime:
        self.reads += 1
        if self.trace_reads:
            self.order.append("lifetime")
        failure = self.read_failures.pop(0) if self.read_failures else None
        if failure is not None:
            raise failure
        return self.current


class FakeClock:
    """``serverapp_recycle``'s monotonic clock and sleep: a sleep only moves the clock."""

    def __init__(self):
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeEcs:
    """The ECS API, faked for one service: stops and starts are appended to ``order``.

    A stopped task is replaced, as the ECS service does: the replacement is PENDING at first and RUNNING from the
    ``start_after_looks``-th look at the service's running tasks after the stop. ``replace`` False leaves it stopped.
    A stopped task's containers end at once, or after ``drain_looks`` describes of it; ``never_drain`` keeps them
    running. ``list_tasks`` pages ``page_size`` ARNs at a time; ``describe_tasks`` takes at most 100 and answers a
    failure for each ARN in ``undescribable``.
    """

    def __init__(self, order: list[str]):
        self.order = order
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.replace = True
        self.start_after_looks = 1
        self.drain_looks = 0
        self.never_drain = False
        self.errors: list[Exception | None] = []  # raised by the next calls, one each (None answers)
        self.page_size = 100
        self.undescribable: set[str] = set()
        self._pending: dict[str, int] = {}
        self._draining: dict[str, int] = {}
        self.start(datetime.now(UTC) - timedelta(minutes=5))

    def start(self, started_at: datetime | None, last: str = "RUNNING") -> str:
        """A task of the service; one still starting (``started_at`` None) is created now, on ECS's clock."""
        arn = f"arn:aws:ecs:eu-west-2:000000000000:task/flip-cluster/{len(self.tasks) + 1}"
        created = started_at if started_at is not None else datetime.now(UTC) + timedelta(seconds=1)
        self.tasks[arn] = {"taskArn": arn, "lastStatus": last, "desiredStatus": "RUNNING", "createdAt": created}
        if started_at is not None:
            self.tasks[arn]["startedAt"] = started_at
        return arn

    def _call(self, name: str, **kwargs):
        self.calls.append((name, kwargs))
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error

    def list_tasks(self, **kwargs):
        self._call("list_tasks", **kwargs)
        wanted = kwargs["desiredStatus"]
        if wanted == "RUNNING":
            for arn in list(self._pending):
                self._pending[arn] -= 1
                if self._pending[arn] <= 0:
                    del self._pending[arn]
                    # ECS's own clock: the start is recorded after the stop that caused it.
                    self.tasks[arn].update(lastStatus="RUNNING", startedAt=datetime.now(UTC) + timedelta(seconds=1))
                    self.order.append("started")
        arns = [arn for arn, task in self.tasks.items() if task["desiredStatus"] == wanted]
        start = int(kwargs.get("nextToken", 0))
        reply: dict = {"taskArns": arns[start : start + self.page_size]}
        if start + self.page_size < len(arns):
            reply["nextToken"] = str(start + self.page_size)
        return reply

    def get_paginator(self, name: str):
        assert name == "list_tasks"
        fake = self

        class Paginator:
            def paginate(self, **kwargs):
                token = None
                while True:
                    page = fake.list_tasks(**kwargs, **({"nextToken": token} if token else {}))
                    yield page
                    token = page.get("nextToken")
                    if not token:
                        return

        return Paginator()

    def describe_tasks(self, **kwargs):
        self._call("describe_tasks", **kwargs)
        assert len(kwargs["tasks"]) <= 100, "DescribeTasks takes at most 100 tasks"
        failures = [{"arn": arn, "reason": "MISSING"} for arn in kwargs["tasks"] if arn in self.undescribable]
        for arn in kwargs["tasks"]:
            if arn in self._draining and not self.never_drain:
                if self._draining[arn] <= 0:
                    del self._draining[arn]
                    self.tasks[arn]["lastStatus"] = "STOPPED"
                else:
                    self._draining[arn] -= 1
        described = [arn for arn in kwargs["tasks"] if arn in self.tasks and arn not in self.undescribable]
        return {"tasks": [dict(self.tasks[arn]) for arn in described], "failures": failures}

    def stop_task(self, **kwargs):
        self._call("stop_task", **kwargs)
        self.order.append("stop")
        arn = kwargs["task"]
        task = self.tasks[arn]
        if task["desiredStatus"] == "RUNNING" and self.replace:
            self._pending[self.start(None, last="PENDING")] = self.start_after_looks
        task["desiredStatus"] = "STOPPED"
        if self.drain_looks == 0 and not self.never_drain:
            task["lastStatus"] = "STOPPED"
        else:
            self._draining[arn] = self.drain_looks
        return {"task": dict(task)}

    def live(self) -> list[str]:
        """The tasks whose containers still run."""
        return [arn for arn, task in self.tasks.items() if task["lastStatus"] != "STOPPED"]

    def count(self, name: str) -> int:
        return sum(1 for call, _ in self.calls if call == name)


@pytest.fixture
def flwr_calls() -> list[str]:
    return []


@pytest.fixture
def fake_clock(monkeypatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(serverapp_recycle, "_monotonic", clock.monotonic)
    monkeypatch.setattr(serverapp_recycle, "_sleep", clock.sleep)
    return clock


@pytest.fixture
def fake_ecs(monkeypatch, flwr_calls, fake_clock) -> FakeEcs:
    """The ECS hub's shape: fl-api replaces the ServerApp's ECS task around each run."""
    fake = FakeEcs(flwr_calls)
    monkeypatch.setenv(serverapp_recycle.CLUSTER_ENV, "flip-cluster")
    monkeypatch.setenv(serverapp_recycle.SERVICE_ENV, "fl-serverapp-net-1")
    monkeypatch.setattr(serverapp_recycle, "_ecs_client", lambda: fake)
    return fake


@pytest.fixture
def fake_flwr(monkeypatch, flwr_calls):
    fake = FakeFlwr(flwr_calls)
    monkeypatch.setattr(app_module.subprocess, "run", fake)
    return fake


@pytest.fixture
def fake_supervisor(monkeypatch, flwr_calls):
    fake = FakeSupervisor(flwr_calls, ["Trust_1", "Trust_2", "Trust_3"])
    monkeypatch.setattr(app_module, "reset_superlink", fake)
    monkeypatch.setattr(app_module, "read_lifetime", fake.read)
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
        fake_supervisor.idle_counts.clear()
        fake_supervisor.reads = 0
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
