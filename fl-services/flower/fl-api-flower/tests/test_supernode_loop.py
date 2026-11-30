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

"""supernode-loop.sh keeps the SuperNode running whatever its exit status.

A SuperNode the SuperLink refuses (or whose SuperLink restarted) exits, and flwr reports status 0 even
then, so the loop restarts it regardless. The script runs for real with a stub `flower-supernode` on PATH.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "supernode" / "supernode-loop.sh"
ARGS = ["--superlink", "h:9092", "--root-certificates", "/certs/ca.crt"]

# Appends its arguments to $CALLS, then behaves as $STUB_MODE says.
STUB = """#!/usr/bin/env bash
echo "$@" >> "$CALLS"
if [ "${STUB_MODE:-exit}" = "sleep" ]; then
  echo $$ > "$STUB_PID"
  exec sleep 60
fi
exit "${STUB_EXIT:-0}"
"""


def _start(tmp_path: Path, mode: str = "exit", exit_code: int = 0, heartbeat: Path | None = None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "flower-supernode").write_text(STUB)
    (bin_dir / "flower-supernode").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls.log"),
        "STUB_PID": str(tmp_path / "stub.pid"),
        "STUB_MODE": mode,
        "STUB_EXIT": str(exit_code),
        "FLIP_SUPERNODE_RETRY_SECONDS": "0.1",
        "FLIP_SUPERNODE_HEARTBEAT_FILE": str(heartbeat or tmp_path / "alive"),
    }
    log = (tmp_path / "loop.log").open("w")
    return subprocess.Popen(["bash", str(SCRIPT), *ARGS], env=env, stdout=log, stderr=subprocess.STDOUT)


def _calls(tmp_path: Path) -> list[str]:
    path = tmp_path / "calls.log"
    return path.read_text().splitlines() if path.exists() else []


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_restarts_after_any_exit_status(tmp_path):
    for code in (0, 1):
        sub = tmp_path / f"exit{code}"
        sub.mkdir()
        proc = _start(sub, exit_code=code)
        try:
            _wait_until(lambda sub=sub: len(_calls(sub)) >= 3)
        finally:
            proc.terminate()
        assert proc.wait(5) == 0


def test_passes_arguments_through(tmp_path):
    proc = _start(tmp_path)
    try:
        _wait_until(lambda: _calls(tmp_path))
    finally:
        proc.terminate()
        proc.wait(5)
    assert _calls(tmp_path)[0] == "--superlink h:9092 --root-certificates /certs/ca.crt"


def test_logs_a_state_change_once_not_per_attempt(tmp_path):
    proc = _start(tmp_path, exit_code=1)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 5)
    finally:
        proc.terminate()
        proc.wait(5)
    log = (tmp_path / "loop.log").read_text()
    assert log.count("supernode: waiting for the SuperLink (exit 1)") == 1


def test_warns_once_when_the_heartbeat_cannot_be_written(tmp_path):
    """The probes would restart the pod for a missing heartbeat; the log says why, once, and the loop runs on."""
    heartbeat = tmp_path / "missing-dir" / "alive"
    proc = _start(tmp_path, exit_code=1, heartbeat=heartbeat)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 5)
    finally:
        proc.terminate()
        proc.wait(5)
    log = (tmp_path / "loop.log").read_text()
    assert log.count(f"supernode: WARNING: cannot write the heartbeat file {heartbeat}") == 1, log


def test_sigterm_stops_the_child_and_the_loop(tmp_path):
    proc = _start(tmp_path, mode="sleep")
    _wait_until(lambda: (tmp_path / "stub.pid").exists())
    child = int((tmp_path / "stub.pid").read_text())
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(5) == 0

    def gone() -> bool:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        return False

    _wait_until(gone)


def _beats(tmp_path: Path, count: int = 3) -> None:
    """Wait until the heartbeat file has been touched ``count`` more times."""
    beat = tmp_path / "alive"
    _wait_until(beat.exists)
    for _ in range(count):
        before = beat.stat().st_mtime_ns
        _wait_until(lambda: beat.stat().st_mtime_ns != before)


def test_beats_while_the_supernode_is_refused(tmp_path):
    """A trust a run did not select is refused all run long; its probes must still see the loop alive."""
    proc = _start(tmp_path, exit_code=0)
    try:
        _beats(tmp_path)
    finally:
        proc.terminate()
        proc.wait(5)


def test_beats_while_the_supernode_runs(tmp_path):
    proc = _start(tmp_path, mode="sleep")
    try:
        _wait_until(lambda: (tmp_path / "stub.pid").exists())
        _beats(tmp_path)
        assert len(_calls(tmp_path)) == 1  # the same SuperNode all along
    finally:
        proc.terminate()
        proc.wait(5)


def test_a_restart_follows_the_exit_of_a_supernode_that_had_connected(tmp_path):
    proc = _start(tmp_path, mode="sleep")
    try:
        _wait_until(lambda: (tmp_path / "stub.pid").exists())
        _wait_until(lambda: "supernode: connected" in (tmp_path / "loop.log").read_text())
        first = int((tmp_path / "stub.pid").read_text())
        os.kill(first, signal.SIGKILL)
        _wait_until(lambda: len(_calls(tmp_path)) == 2)
        assert "waiting for the SuperLink (exit 137)" in (tmp_path / "loop.log").read_text()
    finally:
        proc.terminate()
        proc.wait(5)
