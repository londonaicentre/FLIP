# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The SuperLink supervisor restarts the SuperLink and registers exactly the keys fl-api names (#2162).

The supervisor runs for real, on a free port, with a stub `flower-superlink` (records its pid, argv and
environment, then sleeps until SIGTERM) and a stub `flwr` (logs its argv; `supernode ls` answers ready from
its second call in each SuperLink lifetime, never while `never-ready` exists; `supernode register` hands out
incrementing node ids) on PATH.
"""

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import pytest

SUPERVISOR = Path(__file__).resolve().parents[2] / "supervisors" / "superlink_supervisor.py"
KEY = "test-supervisor-key"  # pragma: allowlist secret
SECRET = "test-superexec-secret"  # pragma: allowlist secret
SUPERLINK_ARGS = ["--ssl-ca-certfile", "/certs/ca.crt", "--enable-supernode-auth"]

STUB_SUPERLINK = """#!/usr/bin/env bash
echo $$ > "$STUB_DIR/superlink.pid"
echo $$ >> "$STUB_DIR/superlink.pids"
printf '%s\\n' "$@" > "$STUB_DIR/superlink.args"
env > "$STUB_DIR/superlink.env"
rm -f "$STUB_DIR/ls.count"
trap 'exit 0' TERM
while true; do sleep 0.05; done
"""

STUB_FLWR = """#!/usr/bin/env bash
echo "$@" >> "$STUB_DIR/flwr.calls"
cp "$FLWR_HOME/config.toml" "$STUB_DIR/flwr-config.toml"
env > "$STUB_DIR/flwr.env"
case "$2" in
  ls)
    n=$(( $(cat "$STUB_DIR/ls.count" 2>/dev/null || echo 0) + 1 ))
    echo "$n" > "$STUB_DIR/ls.count"
    if [ ! -e "$STUB_DIR/never-ready" ] && [ "$n" -ge 2 ]; then
      echo '{"success": true, "nodes": []}'
    else
      echo '{"success": false, "error-message": "Connection refused"}'
    fi ;;
  register)
    echo "start $6" >> "$STUB_DIR/register.events"
    sleep "${STUB_REGISTER_SECONDS:-0}"
    n=$(( $(cat "$STUB_DIR/node.count" 2>/dev/null || echo 100) + 1 ))
    echo "$n" > "$STUB_DIR/node.count"
    echo "end $6" >> "$STUB_DIR/register.events"
    echo "{\\"success\\": true, \\"node-id\\": $n}" ;;
esac
"""


@dataclass
class Response:
    status: int
    json: dict


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def _stub_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    bin_dir, stub_dir, keys, tmp = (tmp_path / d for d in ("bin", "stub", "keys", "tmp"))
    for d in (bin_dir, stub_dir, keys, tmp):
        d.mkdir(exist_ok=True)
    for name, body in (("flower-superlink", STUB_SUPERLINK), ("flwr", STUB_FLWR)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for n in (1, 2, 3):
        (keys / f"supernode_credentials_{n}.pub").write_text("unused by the stub\n")
    (keys / "server.pub").write_text("not a SuperNode key\n")
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp),
        "STUB_DIR": str(stub_dir),
        "KEYS_DIR": str(keys),
        "SUPERLINK_ROOT_CERTIFICATES": "/certs/ca.crt",
        "SUPERVISOR_PORT": str(_free_port()),
        "SUPERLINK_READY_TIMEOUT_SECONDS": "3",
        "FLOWER_SUPERVISOR_KEY": KEY,
        "FLOWER_SUPEREXEC_SECRET": SECRET,
    }
    env.update(overrides)
    return env


def _start(tmp_path: Path, env: dict[str, str]) -> subprocess.Popen:
    log = (tmp_path / "supervisor.log").open("w")
    return subprocess.Popen(
        [sys.executable, str(SUPERVISOR), "--", *SUPERLINK_ARGS], env=env, stdout=log, stderr=subprocess.STDOUT
    )


def _stop(proc: subprocess.Popen, stub_dir: Path) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    pids = stub_dir / "superlink.pids"
    for pid in pids.read_text().split() if pids.exists() else []:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


class Sup:
    def __init__(self, tmp_path: Path, env: dict[str, str]):
        self.tmp_path = tmp_path
        self.stub = Path(env["STUB_DIR"])
        self.port = int(env["SUPERVISOR_PORT"])
        self.proc = _start(tmp_path, env)

    def request(self, method: str, path: str, body: object = None, key: str | None = None) -> Response:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if key is not None:
            req.add_header("X-Flower-Supervisor-Key", key)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return Response(r.status, json.loads(r.read()))
        except urllib.error.HTTPError as e:
            return Response(e.code, json.loads(e.read()))

    def get(self, path: str) -> Response:
        return self.request("GET", path)

    def post(self, path: str, body: object, key: str | None = None) -> Response:
        return self.request("POST", path, body, key)

    def superlink_pid(self) -> int:
        return int((self.stub / "superlink.pid").read_text())

    def superlink_starts(self) -> int:
        return len((self.stub / "superlink.pids").read_text().split())

    def flwr_calls(self, subcommand: str) -> list[list[str]]:
        """Each `flwr supernode <subcommand>` call's arguments, with the key file's directory dropped."""
        path = self.stub / "flwr.calls"
        calls = [line.split() for line in path.read_text().splitlines()] if path.exists() else []
        calls = [c for c in calls if c[1] == subcommand]
        if subcommand == "register":
            for c in calls:
                assert c[3] == "local", c
                assert c[6:] == ["--format", "json"], c
            return [[Path(c[2]).name, *c[4:6]] for c in calls]
        return [c[2:] for c in calls]

    def wait_running(self) -> None:
        def running() -> bool:
            try:
                return self.get("/health").json == {"superlink": "running"}
            except OSError:
                return False

        _wait_until(running)


@pytest.fixture
def sup(tmp_path):
    env = _stub_env(tmp_path)
    s = Sup(tmp_path, env)
    try:
        s.wait_running()
        yield s
    finally:
        _stop(s.proc, s.stub)


def test_reset_registers_exactly_the_given_slots(sup):
    r = sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY)
    assert r.status == 200
    assert set(r.json["nodes"]) == {"Trust_2"}
    assert sup.flwr_calls("register") == [["supernode_credentials_2.pub", "--name", "Trust_2"]]


def test_the_container_starts_with_no_key_registered(sup):
    assert sup.flwr_calls("register") == []
    assert sup.superlink_starts() == 1


def test_reset_restarts_the_superlink(sup):
    before = sup.superlink_pid()
    assert sup.post("/reset", {"slots": None}, key=KEY).status == 200
    assert sup.superlink_pid() != before
    assert sup.superlink_starts() == 2


def test_null_registers_every_key_file(sup):
    r = sup.post("/reset", {"slots": None}, key=KEY)
    assert r.status == 200
    assert r.json == {"nodes": {"Trust_1": "101", "Trust_2": "102", "Trust_3": "103"}}
    assert [c[2] for c in sup.flwr_calls("register")] == ["Trust_1", "Trust_2", "Trust_3"]


@pytest.mark.parametrize("slot", ["Trust_9", "GSTT", "trust_1", "Trust_1\n", "Trust_١", "../Trust_1", 1])
def test_unknown_slot_is_400_and_nothing_restarts(sup, slot):
    before = sup.superlink_pid()
    r = sup.post("/reset", {"slots": ["Trust_1", slot]}, key=KEY)
    assert r.status == 400
    assert repr(slot) in r.json["detail"]
    assert sup.superlink_pid() == before
    assert sup.flwr_calls("register") == []


@pytest.mark.parametrize("body", [{}, {"slots": "Trust_1"}, {"nodes": ["Trust_1"]}, ["Trust_1"], None])
def test_a_malformed_body_is_400_and_nothing_restarts(sup, body):
    r = sup.request("POST", "/reset", body, key=KEY)
    assert r.status == 400
    assert sup.superlink_starts() == 1


@pytest.mark.parametrize("key", [None, "", "wrong", KEY + "x"])
def test_wrong_or_missing_key_is_401(sup, key):
    r = sup.post("/reset", {"slots": None}, key=key)
    assert r.status == 401
    assert sup.superlink_starts() == 1


def test_superlink_not_ready_is_503_then_next_reset_works(sup):
    (sup.stub / "never-ready").touch()
    r = sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY)
    assert r.status == 503
    assert sup.flwr_calls("register") == []
    assert sup.get("/health").json == {"superlink": "starting"}
    (sup.stub / "never-ready").unlink()
    r = sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY)
    assert r.status == 200
    assert set(r.json["nodes"]) == {"Trust_1"}


def test_resets_are_serialised(tmp_path):
    env = _stub_env(tmp_path, STUB_REGISTER_SECONDS="0.2")
    s = Sup(tmp_path, env)
    try:
        s.wait_running()
        results: list[int] = []
        threads = [
            threading.Thread(target=lambda slots=slots: results.append(s.post("/reset", {"slots": slots}, KEY).status))
            for slots in (["Trust_1", "Trust_2"], ["Trust_3"])
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results == [200, 200]
        events = (s.stub / "register.events").read_text().splitlines()
        assert len(events) == 6
        for begin, end in zip(events[::2], events[1::2], strict=True):
            assert begin.startswith("start ")
            assert end == begin.replace("start", "end")
        # Each reset's registrations follow its own restart, never the other's.
        assert events[:2] == ["start Trust_3", "end Trust_3"] or events[-2:] == ["start Trust_3", "end Trust_3"]
        assert s.superlink_starts() == 3
    finally:
        _stop(s.proc, s.stub)


def test_health_needs_no_key(sup):
    r = sup.get("/health")
    assert r.status == 200
    assert r.json == {"superlink": "running"}


def test_secret_is_a_private_file_and_not_in_the_child_env(sup):
    args = (sup.stub / "superlink.args").read_text().splitlines()
    assert args[: len(SUPERLINK_ARGS)] == SUPERLINK_ARGS
    assert args[len(SUPERLINK_ARGS)] == "--superexec-auth-secret-file"
    secret_file = Path(args[len(SUPERLINK_ARGS) + 1])
    assert secret_file.is_relative_to(sup.tmp_path / "tmp")
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert secret_file.read_bytes() == SECRET.encode()
    for dump in ("superlink.env", "flwr.env"):
        child_env = (sup.stub / dump).read_text()
        for name, value in (("FLOWER_SUPEREXEC_SECRET", SECRET), ("FLOWER_SUPERVISOR_KEY", KEY)):
            assert name not in child_env
            assert value not in child_env


def test_the_flwr_cli_dials_the_local_superlink(sup):
    config = (sup.stub / "flwr-config.toml").read_text()
    assert "[superlink.local]" in config
    assert 'address = "127.0.0.1:8000"' in config
    assert 'root-certificates = "/certs/ca.crt"' in config
    assert sup.flwr_calls("ls")[0] == ["local", "--format", "json"]


def test_sigterm_stops_the_superlink(sup):
    child = sup.superlink_pid()
    sup.proc.send_signal(signal.SIGTERM)
    sup.proc.wait(15)

    def gone() -> bool:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        return False

    _wait_until(gone)


def test_refuses_to_start_without_the_secret(tmp_path):
    env = _stub_env(tmp_path, FLOWER_SUPEREXEC_SECRET="")
    proc = _start(tmp_path, env)
    try:
        assert proc.wait(10) != 0
    finally:
        _stop(proc, Path(env["STUB_DIR"]))
    assert "FLOWER_SUPEREXEC_SECRET" in (tmp_path / "supervisor.log").read_text()
    assert not (Path(env["STUB_DIR"]) / "superlink.pid").exists()


def test_passthrough_without_a_supervisor_key(tmp_path):
    env = _stub_env(tmp_path, FLOWER_SUPERVISOR_KEY="")
    del env["FLOWER_SUPEREXEC_SECRET"]
    proc = _start(tmp_path, env)
    stub = Path(env["STUB_DIR"])
    try:
        _wait_until(lambda: (stub / "superlink.pid").exists())
        # exec, not a child: the SuperLink takes over the supervisor's process.
        assert int((stub / "superlink.pid").read_text()) == proc.pid
        assert (stub / "superlink.args").read_text().splitlines() == SUPERLINK_ARGS
    finally:
        _stop(proc, stub)
    log = (tmp_path / "supervisor.log").read_text()
    assert "WARNING" in log
    assert "not scoped" in log
