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
  sleeps until SIGTERM, or exits by itself with the status in `exit-code` once that file exists.
- `flwr` logs its argv; `supernode ls` answers ready from its second call in each SuperLink lifetime, never
  while `never-ready` exists; `supernode register` hands out incrementing node ids, refuses a slot while
  `refuse-<slot>` exists, and prints no JSON (exit status 3, a line on stderr) while `garbage-<slot>` exists;
  `supernode unregister` succeeds, or is refused while `refuse-unregister` exists.

The key files are real OpenSSH ECDSA public keys, as the kit's generate_creds.py writes them.
"""

import base64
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

SUPERVISORS = Path(__file__).resolve().parents[2] / "supervisors"
SUPERVISOR = SUPERVISORS / "superlink_supervisor.py"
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
while [ ! -e "$STUB_DIR/exit-code" ]; do sleep 0.05; done
exit "$(cat "$STUB_DIR/exit-code")"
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
    if [ -e "$STUB_DIR/garbage-$6" ]; then
      echo "Traceback: grpc failed" >&2
      echo "not json"
      exit 3
    fi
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
  unregister)
    if [ -e "$STUB_DIR/refuse-unregister" ]; then
      echo '{"success": false, "error-message": "Failed to unregister."}'
    else
      echo "{\\"success\\": true, \\"node-id\\": $3}"
    fi ;;
esac
"""


def _openssh_public_key(key) -> str:
    return key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH).decode()


def _ecdsa_key(curve: ec.EllipticCurve | None = None) -> str:
    return _openssh_public_key(ec.generate_private_key(curve or ec.SECP384R1())) + "\n"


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
        (keys / f"supernode_credentials_{n}.pub").write_text(_ecdsa_key())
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

    def get(self, path: str, key: str | None = None) -> Response:
        return self.request("GET", path, key=key)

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
    assert r.json["nodes"] == {"Trust_1": "104", "Trust_2": "105", "Trust_3": "106"}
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


# --- Lifetimes: each start of the SuperLink is a new lifetime, with its own id (#2162) ---


def test_every_reset_starts_a_lifetime_with_a_fresh_id(sup):
    first = sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY)
    second = sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY)

    assert first.status == second.status == 200
    for reply in (first, second):
        assert len(reply.json["lifetime"]) == 32
        int(reply.json["lifetime"], 16)
    assert first.json["lifetime"] != second.json["lifetime"]


def test_lifetime_reports_the_superlink_running_now(sup):
    booted = sup.get("/lifetime", key=KEY)
    assert booted.status == 200
    assert booted.json["ready"] is True
    assert set(booted.json["nodes"]) == {"Trust_1", "Trust_2", "Trust_3"}

    reset = sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY)
    now = sup.get("/lifetime", key=KEY)

    assert reset.json["lifetime"] != booted.json["lifetime"]
    assert now.json == {
        "lifetime": reset.json["lifetime"],
        "nodes": reset.json["nodes"],
        "slots": ["Trust_2"],
        "keys": ["Trust_1", "Trust_2", "Trust_3"],
        "ready": True,
    }


def test_a_lifetime_says_whether_it_is_idle_or_a_selection(sup):
    """``slots`` is null for an idle lifetime (every key) and the selection a run lifetime was started with."""
    booted = sup.get("/lifetime", key=KEY).json
    selection = sup.post("/reset", {"slots": ["Trust_3", "Trust_1", "Trust_3"]}, key=KEY).json
    idle = sup.post("/reset", {"slots": None}, key=KEY).json

    assert booted["slots"] is None
    assert selection["slots"] == ["Trust_3", "Trust_1"]
    assert set(selection["nodes"]) == {"Trust_3", "Trust_1"}
    assert idle["slots"] is None
    assert sup.get("/lifetime", key=KEY).json["slots"] is None


@pytest.mark.parametrize("key", [None, "", "wrong"])
def test_lifetime_needs_the_key(sup, key):
    assert sup.get("/lifetime", key=key).status == 401


def test_lifetime_is_null_while_no_superlink_is_ready(sup):
    (sup.stub / "never-ready").touch()
    assert sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY).status == 503

    assert sup.get("/lifetime", key=KEY).json == {
        "lifetime": None,
        "nodes": {},
        "slots": None,
        "keys": ["Trust_1", "Trust_2", "Trust_3"],
        "ready": False,
    }


def test_lifetime_answers_while_a_reset_is_under_way(tmp_path):
    """A reset holds the supervisor's lock for up to minutes; the lifetime is read without it."""
    env = _stub_env(tmp_path, STUB_REGISTER_SECONDS="1")
    s = Sup(tmp_path, env)
    try:
        s.wait_running()
        reset = threading.Thread(target=lambda: s.post("/reset", {"slots": ["Trust_1", "Trust_2"]}, KEY))
        reset.start()
        _wait_until(lambda: s.superlink_starts() == 2)
        started = time.monotonic()
        during = s.get("/lifetime", key=KEY)
        assert time.monotonic() - started < 0.5
        assert during.json["ready"] is False
        assert during.json["lifetime"] is None
        assert s.get("/health").json == {"superlink": "starting"}
        reset.join(15)
        assert s.get("/lifetime", key=KEY).json["ready"] is True
    finally:
        _stop(s.proc, s.stub)


# --- The SuperLink's arguments must keep key scoping meaningful ---


@pytest.mark.parametrize(
    "args",
    [
        ["--ssl-ca-certfile", "/certs/ca.crt", "--isolation", "process"],
        ["--auth-list-public-keys", "/keys/keys.csv", "--isolation", "process"],
    ],
)
def test_refuses_to_start_without_supernode_auth(tmp_path, args):
    log = _refuses(tmp_path, _stub_env(tmp_path), args)
    assert "--enable-supernode-auth" in log


def test_accepts_an_abbreviated_supernode_auth(tmp_path):
    env = _stub_env(tmp_path)
    proc = _start(tmp_path, env, ["--enable-supernode", "--isolation", "process"])
    try:
        _wait_until(lambda: (Path(env["STUB_DIR"]) / "superlink.pid").exists())
        assert proc.poll() is None
    finally:
        _stop(proc, Path(env["STUB_DIR"]))


@pytest.mark.parametrize(
    "database",
    [
        ["--database", "/state/superlink.db"],
        ["--database=/state/superlink.db"],
        ["--datab", "state.db"],
        ["--database", ":flwr-in-memory:", "--database", "state.db"],
        ["--database", "sqlite:///:memory:"],
        ["--database"],
    ],
)
def test_refuses_a_database_that_outlives_the_superlink(tmp_path, database):
    log = _refuses(tmp_path, _stub_env(tmp_path), [*SUPERLINK_ARGS, *database])
    assert "--database" in log
    assert ":flwr-in-memory:" in log


@pytest.mark.parametrize(
    "database", [["--database", ":flwr-in-memory:"], ["--database=state.db", "--data=:flwr-in-memory:"]]
)
def test_accepts_the_in_memory_database(tmp_path, database):
    env = _stub_env(tmp_path)
    proc = _start(tmp_path, env, [*SUPERLINK_ARGS, *database])
    try:
        _wait_until(lambda: (Path(env["STUB_DIR"]) / "superlink.pid").exists())
        assert proc.poll() is None
    finally:
        _stop(proc, Path(env["STUB_DIR"]))


# --- A key file the SuperLink would refuse never takes the running SuperLink down ---


def _ed25519_key() -> str:
    return _openssh_public_key(ed25519.Ed25519PrivateKey.generate()) + "\n"


def _mislabelled_key() -> str:
    """A P-384 key whose type field claims P-256."""
    return _ecdsa_key().replace("ecdsa-sha2-nistp384", "ecdsa-sha2-nistp256", 1)


def _truncated_key() -> str:
    """A P-384 key cut short: its label, base64 and the type name inside it are intact, the point is not."""
    kind, blob = _ecdsa_key().split()[:2]
    return f"{kind} {base64.b64encode(base64.b64decode(blob)[:60]).decode()}\n"


def _pem_key() -> str:
    key = ec.generate_private_key(ec.SECP384R1()).public_key()
    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param("unused by the stub\n", id="text"),
        pytest.param("ecdsa-sha2-nistp384 !!!notbase64\n", id="not-base64"),
        pytest.param(_mislabelled_key(), id="type-mismatch"),
        pytest.param(_ed25519_key(), id="ed25519"),
        pytest.param(_pem_key(), id="pem"),
        pytest.param(_truncated_key(), id="truncated"),
    ],
)
@pytest.mark.parametrize("slots", [["Trust_1", "Trust_2"], None])
def test_a_key_file_the_superlink_would_refuse_is_400_and_nothing_restarts(sup, content, slots):
    (sup.tmp_path / "keys" / "supernode_credentials_2.pub").write_text(content)
    before = sup.superlink_pid()

    r = sup.post("/reset", {"slots": slots}, key=KEY)

    assert r.status == 400
    assert "supernode_credentials_2.pub" in r.json["detail"]
    assert sup.superlink_pid() == before
    assert sup.get("/health").json == {"superlink": "running"}


@pytest.mark.parametrize("curve", [ec.SECP256R1(), ec.SECP521R1()])
def test_every_nist_curve_flwr_accepts_is_accepted(sup, curve):
    (sup.tmp_path / "keys" / "supernode_credentials_2.pub").write_text(_ecdsa_key(curve))

    assert sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY).status == 200


def test_an_idle_reset_with_no_key_file_is_503_and_restarts_nothing(sup):
    for key in (sup.tmp_path / "keys").glob("supernode_credentials_*.pub"):
        key.unlink()

    r = sup.post("/reset", {"slots": None}, key=KEY)

    assert r.status == 503
    assert "no SuperNode key" in r.json["detail"]
    assert sup.superlink_starts() == 1
    assert "ERROR" in (sup.tmp_path / "supervisor.log").read_text()


# --- A failure after the SuperLink was stopped is never reported as "nothing restarted" ---


def test_a_superlink_that_cannot_be_started_again_is_503(sup):
    (sup.tmp_path / "bin" / "flower-superlink").chmod(0o644)

    r = sup.post("/reset", {"slots": ["Trust_1"]}, key=KEY)

    assert r.status == 503
    assert sup.get("/health").json == {"superlink": "starting"}


def test_a_registration_that_prints_no_json_is_502_with_flwrs_status_and_stderr_logged(sup):
    (sup.stub / "garbage-Trust_2").touch()

    r = sup.post("/reset", {"slots": ["Trust_1", "Trust_2"]}, key=KEY)

    assert r.status == 502
    assert "Trust_2" in r.json["detail"]
    assert "no JSON" in r.json["detail"]
    log = (sup.tmp_path / "supervisor.log").read_text()
    assert "status 3" in log
    assert "Traceback: grpc failed" in log


def test_a_registration_that_times_out_is_reported_as_a_timeout(tmp_path, monkeypatch):
    sys.path.insert(0, str(SUPERVISORS))
    import superlink_supervisor as s

    flwr = tmp_path / "flwr"
    flwr.write_text("#!/usr/bin/env bash\nsleep 5\n")
    flwr.chmod(0o755)
    monkeypatch.setattr(s, "FLWR_TIMEOUT_SECONDS", 0.3)
    supervisor = s.Supervisor([], str(flwr), {}, {}, tmp_path, 1.0)

    with pytest.raises(s.NotReadyError, match=r"Trust_1 within 0.3 s"):
        supervisor._register("Trust_1", tmp_path / "supernode_credentials_1.pub")


def test_a_duplicate_slot_is_registered_once(sup):
    r = sup.post("/reset", {"slots": ["Trust_2", "Trust_2"]}, key=KEY)

    assert r.status == 200
    assert r.json["slots"] == ["Trust_2"]
    assert sup.registered_since_last_start() == ["Trust_2"]


def _supervisor_module():
    sys.path.insert(0, str(SUPERVISORS))
    import superlink_supervisor

    return superlink_supervisor


def test_without_cryptography_the_key_is_checked_by_its_form_alone(tmp_path, monkeypatch):
    """flwr ships cryptography; were it missing, the label and the type name inside the key are still checked."""
    s = _supervisor_module()
    truncated = tmp_path / "supernode_credentials_1.pub"
    truncated.write_text(_truncated_key())
    with pytest.raises(ValueError, match="supernode_credentials_1.pub"):
        s.check_key_file(truncated)

    monkeypatch.setattr(s, "serialization", None)
    s.check_key_file(truncated)
    (tmp_path / "supernode_credentials_2.pub").write_text(_mislabelled_key())
    with pytest.raises(ValueError, match="not the ecdsa-sha2-nistp256 key"):
        s.check_key_file(tmp_path / "supernode_credentials_2.pub")


# --- The SuperLink exiting by itself ends the supervisor, so the container restarts idle ---


def test_a_superlink_that_exits_by_itself_ends_the_supervisor_with_its_status(sup):
    args = (sup.stub / "superlink.args").read_text().splitlines()
    secret_file = Path(args[args.index("--superexec-auth-secret-file") + 1])
    assert secret_file.exists()

    (sup.stub / "exit-code").write_text("3")

    assert sup.proc.wait(15) == 3
    assert not secret_file.exists()
    assert "flower-superlink is not running (status 3)" in (sup.tmp_path / "supervisor.log").read_text()


def test_health_stops_saying_running_once_the_superlink_has_exited(tmp_path):
    s = _supervisor_module()
    supervisor = s.Supervisor([], "flwr", {}, {}, tmp_path, 1.0)
    supervisor._child = subprocess.Popen(["sh", "-c", "exit 3"])
    supervisor.ready = True

    assert supervisor.run() == 3
    assert supervisor.ready is False
    assert supervisor.lifetime()["ready"] is False


def test_an_unexpected_failure_of_a_reset_is_a_500(tmp_path):
    """The caller gets an answer, never a dropped connection, and the log has the error."""
    s = _supervisor_module()

    class Broken:
        ready = True

        def reset(self, slots):
            raise RuntimeError("boom")

    server = s.ThreadingHTTPServer(("127.0.0.1", 0), s.handler_for(Broken(), KEY))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/reset",
            data=json.dumps({"slots": ["Trust_1"]}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "X-Flower-Supervisor-Key": KEY},
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=10)
        assert err.value.code == 500
        assert json.loads(err.value.read()) == {"detail": "the reset failed; see the supervisor's log"}
    finally:
        server.shutdown()
        server.server_close()


def test_a_supervisor_without_cryptography_says_so_once_at_start_up(monkeypatch, capsys):
    s = _supervisor_module()
    s.warn_if_keys_checked_by_form()
    assert capsys.readouterr().err == ""

    monkeypatch.setattr(s, "serialization", None)
    s.warn_if_keys_checked_by_form()
    assert "cryptography" in capsys.readouterr().err


# --- A trust's own key is added, replaced and removed at run time (FLIP#1851) ---


def _key_file(sup, n: int) -> Path:
    return sup.tmp_path / "keys" / f"supernode_credentials_{n}.pub"


def _nodes(sup) -> dict:
    return sup.get("/lifetime", key=KEY).json["nodes"]


def test_a_key_put_while_idle_is_written_and_registered_at_once(sup):
    key = _ecdsa_key()

    r = sup.request("PUT", "/keys/Trust_4", {"public_key": key.strip() + " a comment\n"}, key=KEY)

    assert r.status == 200
    assert r.json == {"lifetime": sup.get("/lifetime", key=KEY).json["lifetime"], "node_id": "104"}
    assert _key_file(sup, 4).read_text() == key
    assert stat.S_IMODE(_key_file(sup, 4).stat().st_mode) == 0o644
    assert sorted(p.name for p in _key_file(sup, 4).parent.iterdir() if p.name.startswith(".")) == []
    assert sup.flwr_calls("register")[-1] == ["supernode_credentials_4.pub", "--name", "Trust_4"]
    assert _nodes(sup)["Trust_4"] == "104"
    assert sup.superlink_starts() == 1


def test_a_key_put_during_a_run_changes_only_the_file(sup):
    assert sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY).status == 200
    key = _ecdsa_key()

    r = sup.request("PUT", "/keys/Trust_4", {"public_key": key}, key=KEY)

    assert r.status == 200
    assert r.json["node_id"] is None
    assert _key_file(sup, 4).read_text() == key
    assert sup.registered_since_last_start() == ["Trust_2"]
    assert set(_nodes(sup)) == {"Trust_2"}
    # The run's end registers it with every other key.
    assert set(sup.post("/reset", {"slots": None}, key=KEY).json["nodes"]) == {
        "Trust_1",
        "Trust_2",
        "Trust_3",
        "Trust_4",
    }


def test_replacing_a_key_while_idle_leaves_exactly_the_new_key_registered(sup):
    key = _ecdsa_key()

    r = sup.request("PUT", "/keys/Trust_2", {"public_key": key}, key=KEY)

    assert r.status == 200
    assert _key_file(sup, 2).read_text() == key
    # Trust_2's start-up node, 102, is unregistered, and the new key registered as node 104.
    assert sup.flwr_calls("unregister") == [["102", "local", "--format", "json"]]
    assert sup.flwr_calls("register")[-1] == ["supernode_credentials_2.pub", "--name", "Trust_2"]
    assert _nodes(sup) == {"Trust_1": "101", "Trust_2": "104", "Trust_3": "103"}
    assert sup.superlink_starts() == 1


def test_putting_the_key_a_slot_already_holds_changes_nothing(sup):
    """flip-api puts every approved key again before each run."""
    before = _key_file(sup, 2).read_text()
    registered = sup.flwr_calls("register")

    r = sup.request("PUT", "/keys/Trust_2", {"public_key": before.strip() + " another comment"}, key=KEY)

    assert r.status == 200
    assert r.json["node_id"] == "102"
    assert _key_file(sup, 2).read_text() == before
    assert sup.flwr_calls("register") == registered
    assert sup.flwr_calls("unregister") == []


def test_a_key_deleted_while_idle_is_removed_and_unregistered_at_once(sup):
    r = sup.request("DELETE", "/keys/Trust_2", key=KEY)

    assert r.status == 200
    assert r.json["node_id"] is None
    assert not _key_file(sup, 2).exists()
    assert sup.flwr_calls("unregister") == [["102", "local", "--format", "json"]]
    lifetime = sup.get("/lifetime", key=KEY).json
    assert lifetime["nodes"] == {"Trust_1": "101", "Trust_3": "103"}
    assert lifetime["keys"] == ["Trust_1", "Trust_3"]
    assert sup.superlink_starts() == 1


def test_deleting_an_absent_key_is_a_200_that_changes_nothing(sup):
    r = sup.request("DELETE", "/keys/Trust_9", key=KEY)

    assert r.status == 200
    assert r.json["node_id"] is None
    assert sup.flwr_calls("unregister") == []


def test_a_key_deleted_during_a_run_stays_registered_until_the_run_ends(sup):
    assert sup.post("/reset", {"slots": ["Trust_2"]}, key=KEY).status == 200

    r = sup.request("DELETE", "/keys/Trust_2", key=KEY)

    assert r.status == 200
    assert r.json["node_id"] == "104"
    assert not _key_file(sup, 2).exists()
    assert sup.flwr_calls("unregister") == []
    assert set(sup.post("/reset", {"slots": None}, key=KEY).json["nodes"]) == {"Trust_1", "Trust_3"}


def test_a_key_put_back_after_its_removal_restarts_the_idle_superlink(sup):
    """flwr goes on counting an unregistered key as in use, so only a fresh SuperLink registers it again."""
    key = _key_file(sup, 2).read_text()
    before = sup.get("/lifetime", key=KEY).json["lifetime"]
    assert sup.request("DELETE", "/keys/Trust_2", key=KEY).status == 200

    r = sup.request("PUT", "/keys/Trust_2", {"public_key": key}, key=KEY)

    assert r.status == 200
    assert r.json["lifetime"] != before
    assert sup.superlink_starts() == 2
    assert sup.registered_since_last_start() == ["Trust_1", "Trust_2", "Trust_3"]
    assert sup.get("/lifetime", key=KEY).json["slots"] is None


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("slot", ["GSTT", "trust_1", "Trust_", "Trust_1/x", "..%2FTrust_1", "Trust_%D9%A1"])
def test_a_key_change_for_a_malformed_slot_is_400(sup, method, slot):
    before = sorted(p.name for p in _key_file(sup, 1).parent.iterdir())

    r = sup.request(method, f"/keys/{slot}", {"public_key": _ecdsa_key()}, key=KEY)

    assert r.status == 400
    assert "Trust_<N>" in r.json["detail"]
    assert sorted(p.name for p in _key_file(sup, 1).parent.iterdir()) == before
    assert sup.flwr_calls("unregister") == []


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param("ecdsa-sha2-nistp384 !!!notbase64\n", id="not-base64"),
        pytest.param(_mislabelled_key(), id="type-mismatch"),
        pytest.param(_ed25519_key(), id="ed25519"),
        pytest.param(_pem_key(), id="pem"),
        pytest.param(_truncated_key(), id="truncated"),
    ],
)
def test_a_key_flwr_would_refuse_is_400_and_the_slot_keeps_its_key(sup, content):
    before = _key_file(sup, 2).read_text()

    r = sup.request("PUT", "/keys/Trust_2", {"public_key": content}, key=KEY)

    assert r.status == 400
    assert "Trust_2" in r.json["detail"]
    assert _key_file(sup, 2).read_text() == before
    assert sup.flwr_calls("unregister") == []


def test_a_key_another_slot_holds_is_400(sup):
    r = sup.request("PUT", "/keys/Trust_4", {"public_key": _key_file(sup, 1).read_text()}, key=KEY)

    assert r.status == 400
    assert "supernode_credentials_1.pub" in r.json["detail"]
    assert not _key_file(sup, 4).exists()


@pytest.mark.parametrize("body", [{}, {"public_key": 1}, {"key": "x"}, ["x"], None, "x" * 70000])
def test_a_malformed_key_body_is_400(sup, body):
    r = sup.request("PUT", "/keys/Trust_4", body, key=KEY)

    assert r.status == 400
    assert not _key_file(sup, 4).exists()


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("key", [None, "", "wrong", KEY + "x"])
def test_a_key_change_needs_the_supervisor_key(sup, method, key):
    before = _key_file(sup, 2).read_text()

    r = sup.request(method, "/keys/Trust_2", {"public_key": _ecdsa_key()}, key=key)

    assert r.status == 401
    assert _key_file(sup, 2).read_text() == before
    assert sup.flwr_calls("unregister") == []


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_any_other_path_of_a_key_change_is_404(sup, method):
    assert sup.request(method, "/reset", {"public_key": _ecdsa_key()}, key=KEY).status == 404


def test_a_refused_registration_is_502_and_the_next_reset_registers_the_key(sup):
    (sup.stub / "refuse-Trust_4").touch()

    r = sup.request("PUT", "/keys/Trust_4", {"public_key": _ecdsa_key()}, key=KEY)

    assert r.status == 502
    assert "Trust_4" in r.json["detail"]
    assert sup.superlink_starts() == 1
    assert sup.get("/health").json == {"superlink": "running"}
    (sup.stub / "refuse-Trust_4").unlink()
    assert "Trust_4" in sup.post("/reset", {"slots": None}, key=KEY).json["nodes"]


def test_a_refused_removal_is_502_and_asking_again_unregisters_the_key(sup):
    (sup.stub / "refuse-unregister").touch()
    assert sup.request("DELETE", "/keys/Trust_2", key=KEY).status == 502
    assert "Trust_2" in _nodes(sup)

    (sup.stub / "refuse-unregister").unlink()
    assert sup.request("DELETE", "/keys/Trust_2", key=KEY).status == 200
    assert "Trust_2" not in _nodes(sup)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to a read-only directory")
def test_a_keys_directory_that_cannot_be_written_is_503(sup):
    keys = _key_file(sup, 1).parent
    keys.chmod(0o555)
    try:
        r = sup.request("PUT", "/keys/Trust_4", {"public_key": _ecdsa_key()}, key=KEY)
    finally:
        keys.chmod(0o755)

    assert r.status == 503
    assert not _key_file(sup, 4).exists()
    assert sup.get("/health").json == {"superlink": "running"}
