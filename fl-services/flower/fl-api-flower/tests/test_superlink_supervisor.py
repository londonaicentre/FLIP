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

"""The SuperLink supervisor starts the SuperLink idle, then restarts it holding exactly the keys fl-api names (#2162).

The supervisor runs for real, on a free port, with stubs on PATH:

- `flower-superlink` records its pid, argv and environment, starts a grandchild that ignores SIGTERM, then
  sleeps until SIGTERM.
- `flwr` logs its argv; `supernode ls` answers ready from its second call in each SuperLink lifetime, never
  while `never-ready` exists; `supernode register` hands out incrementing node ids, and refuses a slot while
  `refuse-<slot>` exists.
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
SUPERLINK_ARGS = ["--ssl-ca-certfile", "/certs/ca.crt", "--enable-supernode-auth", "--isolation", "process"]

STUB_SUPERLINK = """#!/usr/bin/env bash
echo $$ > "$STUB_DIR/superlink.pid"
echo $$ >> "$STUB_DIR/superlink.pids"
printf '%s\\n' "$@" > "$STUB_DIR/superlink.args"
env > "$STUB_DIR/superlink.env"
rm -f "$STUB_DIR/ls.count"
echo "superlink-start" >> "$STUB_DIR/events"
(trap '' TERM; while true; do sleep 0.05; done) &
echo $! >> "$STUB_DIR/grandchild.pids"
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
    echo "register $6" >> "$STUB_DIR/events"
    if [ -e "$STUB_DIR/refuse-$6" ]; then
      echo '{"success": false, "error-message": "Failed to register. [code: 23] Public key already in use."}'
      exit 0
    fi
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
        "PATH": f"{bin_dir}:/usr/bin:/bin",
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


def _start(tmp_path: Path, env: dict[str, str], args: list[str] = SUPERLINK_ARGS) -> subprocess.Popen:
    log = (tmp_path / "supervisor.log").open("w")
    return subprocess.Popen(
        [sys.executable, str(SUPERVISOR), "--", *args], env=env, stdout=log, stderr=subprocess.STDOUT
    )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _stop(proc: subprocess.Popen, stub_dir: Path) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    for name in ("superlink.pids", "grandchild.pids"):
        pids = stub_dir / name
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

    def grandchildren(self) -> list[int]:
        return [int(pid) for pid in (self.stub / "grandchild.pids").read_text().split()]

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

    def registered_since_last_start(self) -> list[str]:
        """The slots `flwr` was asked to register since the SuperLink last started."""
        events = (self.stub / "events").read_text().splitlines()
        last_start = len(events) - 1 - events[::-1].index("superlink-start")
        return [e.split()[1] for e in events[last_start + 1 :]]

    def health(self) -> dict | None:
        """The /health reply, or None while the supervisor serves nothing."""
        try:
            return self.get("/health").json
        except OSError:
            return None

    def wait_running(self) -> None:
        _wait_until(lambda: self.health() == {"superlink": "running"})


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
    assert sup.registered_since_last_start() == ["Trust_2"]
    assert sup.flwr_calls("register")[-1] == ["supernode_credentials_2.pub", "--name", "Trust_2"]


def test_the_container_starts_idle_with_every_key_registered(sup):
    """A SuperLink restarted outside fl-api holds no run, so it starts as fl-api expects an idle net: every key."""
    assert sup.superlink_starts() == 1
    assert [c[2] for c in sup.flwr_calls("register")] == ["Trust_1", "Trust_2", "Trust_3"]
    assert sup.registered_since_last_start() == ["Trust_1", "Trust_2", "Trust_3"]


def test_nothing_is_served_until_the_start_up_registration_completes(tmp_path):
    env = _stub_env(tmp_path, STUB_REGISTER_SECONDS="0.5")
    s = Sup(tmp_path, env)
    try:
        _wait_until(lambda: (s.stub / "register.events").exists())
        assert s.health() is None
        s.wait_running()
        assert s.registered_since_last_start() == ["Trust_1", "Trust_2", "Trust_3"]
    finally:
        _stop(s.proc, s.stub)


def test_the_earliest_reset_is_never_followed_by_the_start_ups_registration(tmp_path):
    """A run's selection, asked for as soon as the supervisor answers, is not widened to every key after it."""
    env = _stub_env(tmp_path, STUB_REGISTER_SECONDS="0.2")
    s = Sup(tmp_path, env)
    try:

        def reset_selection() -> bool:
            try:
                return s.post("/reset", {"slots": ["Trust_2"]}, key=KEY).status == 200
            except OSError:
                return False

        _wait_until(reset_selection)
        time.sleep(1)  # time enough for any later registration to show
        assert s.registered_since_last_start() == ["Trust_2"]
        assert s.superlink_starts() == 2
        assert s.health() == {"superlink": "running"}
    finally:
        _stop(s.proc, s.stub)


def test_a_failed_start_up_registration_leaves_no_key_and_waits_for_a_reset(tmp_path):
    env = _stub_env(tmp_path)
    (Path(env["STUB_DIR"]) / "refuse-Trust_2").touch()
    s = Sup(tmp_path, env)
    try:
        # Started, Trust_1 registered, Trust_2 refused: restarted with no key, never reported running.
        _wait_until(lambda: s.health() is not None)
        assert "could not start idle" in (tmp_path / "supervisor.log").read_text()
        assert s.superlink_starts() == 2
        assert s.registered_since_last_start() == []
        assert s.health() == {"superlink": "starting"}
        assert s.proc.poll() is None
        (s.stub / "refuse-Trust_2").unlink()
        assert s.post("/reset", {"slots": None}, key=KEY).status == 200
        assert s.get("/health").json == {"superlink": "running"}
    finally:
        _stop(s.proc, s.stub)


def test_an_unreadable_keys_directory_starts_the_superlink_with_no_key(tmp_path):
    env = _stub_env(tmp_path, KEYS_DIR=str(tmp_path / "missing"))
    s = Sup(tmp_path, env)
    try:
        _wait_until(lambda: s.health() is not None)
        assert s.superlink_starts() == 1
        assert s.flwr_calls("register") == []
        assert s.health() == {"superlink": "starting"}
        assert s.proc.poll() is None
    finally:
        _stop(s.proc, s.stub)


def test_reset_restarts_the_superlink(sup):
    before = sup.superlink_pid()
    assert sup.post("/reset", {"slots": None}, key=KEY).status == 200
    assert sup.superlink_pid() != before
    assert sup.superlink_starts() == 2


def test_null_registers_every_key_file(sup):
    r = sup.post("/reset", {"slots": None}, key=KEY)
    assert r.status == 200
    # The start-up's registrations took node ids 101-103.
    assert r.json == {"nodes": {"Trust_1": "104", "Trust_2": "105", "Trust_3": "106"}}
    assert sup.registered_since_last_start() == ["Trust_1", "Trust_2", "Trust_3"]


@pytest.mark.parametrize(
    "slot", ["Trust_9", "GSTT", "trust_1", "Trust_1\n", "Trust_١", "../Trust_1", 1, ["Trust_1"], None]
)
def test_unknown_slot_is_400_and_nothing_restarts(sup, slot):
    before = sup.superlink_pid()
    registered = sup.flwr_calls("register")
    r = sup.post("/reset", {"slots": ["Trust_1", slot]}, key=KEY)
    assert r.status == 400
    assert repr(slot) in r.json["detail"]
    assert sup.superlink_pid() == before
    assert sup.flwr_calls("register") == registered


@pytest.mark.parametrize(
    "body", [{}, {"slots": "Trust_1"}, {"slots": []}, {"nodes": ["Trust_1"]}, ["Trust_1"], None, "x" * 70000]
)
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
    assert "did not answer" in r.json["detail"]
    assert sup.registered_since_last_start() == []
    # Restarted once more with no key registered, and not reported running.
    assert sup.superlink_starts() == 3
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
        (s.stub / "register.events").unlink()  # the start-up's registrations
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


def test_sigterm_stops_the_superlink_and_everything_it_started(sup):
    pids = [sup.superlink_pid(), *sup.grandchildren()]
    sup.proc.send_signal(signal.SIGTERM)
    sup.proc.wait(15)
    _wait_until(lambda: not any(_alive(pid) for pid in pids))


def test_nothing_from_a_previous_lifetime_survives_a_reset(sup):
    # The grandchild ignores SIGTERM, so only the process group's SIGKILL ends it.
    [grandchild] = sup.grandchildren()
    assert _alive(grandchild)
    assert sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY).status == 200
    _wait_until(lambda: not _alive(grandchild))


def test_a_refused_key_is_502_and_leaves_no_key_registered(sup):
    (sup.stub / "refuse-Trust_2").touch()
    r = sup.post("/reset", {"slots": ["Trust_1", "Trust_2", "Trust_3"]}, key=KEY)
    assert r.status == 502
    assert "Trust_2" in r.json["detail"]
    assert "[code: 23] Public key already in use." in r.json["detail"]
    # Trust_1 was registered before the refusal; the SuperLink was then restarted with none.
    assert sup.superlink_starts() == 3
    assert sup.registered_since_last_start() == []
    assert sup.get("/health").json == {"superlink": "starting"}
    (sup.stub / "refuse-Trust_2").unlink()
    assert sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY).status == 200
    assert sup.registered_since_last_start() == ["Trust_2"]
    assert sup.get("/health").json == {"superlink": "running"}


def test_refuses_to_start_without_the_secret(tmp_path):
    env = _stub_env(tmp_path, FLOWER_SUPEREXEC_SECRET="")
    proc = _start(tmp_path, env)
    try:
        assert proc.wait(10) != 0
    finally:
        _stop(proc, Path(env["STUB_DIR"]))
    assert "FLOWER_SUPEREXEC_SECRET" in (tmp_path / "supervisor.log").read_text()
    assert not (Path(env["STUB_DIR"]) / "superlink.pid").exists()


def test_passthrough_only_when_the_supervisor_is_disabled(tmp_path):
    env = _stub_env(tmp_path, FLOWER_SUPERVISOR_KEY="", FLOWER_SUPERVISOR_DISABLED="1")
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


def _refuses(tmp_path: Path, env: dict[str, str], args: list[str] = SUPERLINK_ARGS) -> str:
    """Run the supervisor, expect it to exit non-zero without starting the SuperLink, return its log."""
    proc = _start(tmp_path, env, args)
    try:
        assert proc.wait(10) != 0
    finally:
        _stop(proc, Path(env["STUB_DIR"]))
    assert not (Path(env["STUB_DIR"]) / "superlink.pid").exists()
    return (tmp_path / "supervisor.log").read_text()


@pytest.mark.parametrize("disabled", [None, "", "0", "true"])
def test_refuses_to_start_without_key_or_opt_out(tmp_path, disabled):
    env = _stub_env(tmp_path, FLOWER_SUPERVISOR_KEY="")
    if disabled is not None:
        env["FLOWER_SUPERVISOR_DISABLED"] = disabled
    log = _refuses(tmp_path, env)
    assert "FLOWER_SUPERVISOR_KEY" in log
    assert "FLOWER_SUPERVISOR_DISABLED=1" in log


@pytest.mark.parametrize(
    "isolation",
    [
        [],
        ["--isolation", "subprocess"],
        ["--isolation", "process", "--isolation", "subprocess"],
        ["--isolation=process", "--isol", "subprocess"],
        ["--isolation"],
    ],
)
def test_refuses_to_start_without_process_isolation(tmp_path, isolation):
    log = _refuses(tmp_path, _stub_env(tmp_path), [*SUPERLINK_ARGS[:3], *isolation])
    assert "--isolation process" in log


@pytest.mark.parametrize("isolation", [["--isolation=process"], ["--isolation", "subprocess", "--isol=process"]])
def test_accepts_every_spelling_of_process_isolation(tmp_path, isolation):
    env = _stub_env(tmp_path)
    proc = _start(tmp_path, env, [*SUPERLINK_ARGS[:3], *isolation])
    try:
        _wait_until(lambda: (Path(env["STUB_DIR"]) / "superlink.pid").exists())
        assert proc.poll() is None
    finally:
        _stop(proc, Path(env["STUB_DIR"]))


@pytest.mark.parametrize("missing", ["flwr", "flower-superlink"])
def test_refuses_to_start_when_a_flower_binary_is_missing(tmp_path, missing):
    env = _stub_env(tmp_path)
    (tmp_path / "bin" / missing).unlink()
    assert missing in _refuses(tmp_path, env)
