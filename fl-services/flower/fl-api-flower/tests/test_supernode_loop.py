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

"""supernode-loop.sh keeps the SuperNode running through refusals, and stops when it cannot run.

A SuperNode the SuperLink refuses exits with flwr's connection error (status 1, "Exit Code: 305"), and one whose
SuperLink restarted under it exits too; the loop starts it again. A SuperNode that cannot be run at all (126, 127),
is given bad arguments (2), or keeps failing fast for another reason stops the loop with a non-zero status, so the
container shows the failure. The script runs for real with a stub `flower-supernode` on PATH.
"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "supernode" / "supernode-loop.sh"
ARGS = ["--superlink", "h:9092", "--root-certificates", "/certs/ca.crt"]

# Appends its arguments to $CALLS, then behaves as $STUB_MODE says. It prints $STUB_CHATTY lines of log, then
# $STUB_SAY to stderr, or flwr's refusal on every $STUB_REFUSE_EVERY-th call, and exits with the next of $STUB_EXITS
# (the last one from then on), or $STUB_EXIT.
STUB = """#!/usr/bin/env bash
echo "$@" >> "$CALLS"
if [ "${STUB_MODE:-exit}" = "sleep" ]; then
  echo $$ > "$STUB_PID"
  exec sleep 60
fi
[ -n "${STUB_CHATTY:-}" ] && seq -f "training log line %g" "$STUB_CHATTY"
[ -n "${STUB_SAY:-}" ] && echo "$STUB_SAY" >&2
# On the first call only: flwr's refusal, and a process that outlives the SuperNode holding its output open.
if [ -n "${STUB_HOLD:-}" ] && [ "$(wc -l < "$CALLS")" -eq 1 ]; then
  echo "Exit Code: 305" >&2
  sleep "$STUB_HOLD" &
fi
if [ -n "${STUB_REFUSE_EVERY:-}" ] && [ $(( $(wc -l < "$CALLS") % STUB_REFUSE_EVERY )) -eq 0 ]; then
  printf 'Exit Code: 305\\nFailed to initialize the connection to the SuperLink.\\n' >&2
fi
if [ -n "${STUB_EXITS:-}" ]; then
  n=$(( $(wc -l < "$CALLS") ))
  set -- $STUB_EXITS
  [ "$n" -le "$#" ] || n=$#
  eval "exit \\${$n}"
fi
exit "${STUB_EXIT:-0}"
"""

# What flwr prints when the SuperLink refuses the SuperNode or cannot be reached; it then exits with status 1.
REFUSED = "Exit Code: 305\nFailed to initialize the connection to the SuperLink."


def _start(tmp_path: Path, mode: str = "exit", exit_code: int = 0, heartbeat: Path | None = None, **env_overrides: str):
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
        "TMPDIR": str(tmp_path),
        **env_overrides,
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


def _log(tmp_path: Path) -> str:
    return (tmp_path / "loop.log").read_text()


# Stop after three fast failures, however soon.
STOP_SOON = {"FLIP_SUPERNODE_MAX_FAST_FAILURES": "3", "FLIP_SUPERNODE_FAST_FAILURE_WINDOW_SECONDS": "0"}


@pytest.mark.parametrize(("code", "say"), [(1, REFUSED), (0, "")], ids=["refused", "clean-exit"])
def test_restarts_after_a_refusal_or_a_clean_exit(tmp_path, code, say):
    """The SuperLink refuses a trust a run did not select all run long: that is never a failure."""
    proc = _start(tmp_path, exit_code=code, STUB_SAY=say, **STOP_SOON)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 8)
        assert proc.poll() is None
    finally:
        proc.terminate()
    assert proc.wait(5) == 0


@pytest.mark.parametrize("code", [126, 127, 2])
def test_stops_when_flower_supernode_cannot_run(tmp_path, code):
    """Not executable, not found, or arguments it does not take: retrying cannot help."""
    proc = _start(tmp_path, exit_code=code)

    assert proc.wait(5) == code
    assert len(_calls(tmp_path)) == 1
    assert f"flower-supernode cannot run (exit {code}); stopping" in _log(tmp_path)


def test_stops_after_repeated_fast_failures(tmp_path):
    proc = _start(tmp_path, exit_code=1, STUB_SAY="Traceback: no such key file", **STOP_SOON)

    assert proc.wait(5) == 1
    assert len(_calls(tmp_path)) == 3
    assert "failed 3 times in a row" in _log(tmp_path)


def test_fast_failures_stop_the_loop_only_once_they_have_lasted_the_window(tmp_path):
    proc = _start(
        tmp_path,
        exit_code=1,
        FLIP_SUPERNODE_MAX_FAST_FAILURES="3",
        FLIP_SUPERNODE_FAST_FAILURE_WINDOW_SECONDS="3600",
    )
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 8)
        assert proc.poll() is None
    finally:
        proc.terminate()
    assert proc.wait(5) == 0


def test_only_a_fast_exit_counts_as_a_failure(tmp_path):
    proc = _start(tmp_path, exit_code=1, FLIP_SUPERNODE_FAST_EXIT_SECONDS="0", **STOP_SOON)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 8)
        assert proc.poll() is None
    finally:
        proc.terminate()
    assert proc.wait(5) == 0


def test_a_refusal_starts_the_count_again(tmp_path):
    """Two failures, a refusal, two failures, a refusal...: every exit is 1, never three failures in a row."""
    proc = _start(tmp_path, exit_code=1, STUB_REFUSE_EVERY="3", **STOP_SOON)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 10)
        assert proc.poll() is None
    finally:
        proc.terminate()
    assert proc.wait(5) == 0


def test_passes_the_supernodes_output_through(tmp_path):
    proc = _start(tmp_path, exit_code=1, STUB_SAY=REFUSED)
    try:
        _wait_until(lambda: "Exit Code: 305" in _log(tmp_path))
    finally:
        proc.terminate()
        proc.wait(5)


def test_passes_arguments_through(tmp_path):
    proc = _start(tmp_path)
    try:
        _wait_until(lambda: _calls(tmp_path))
    finally:
        proc.terminate()
        proc.wait(5)
    assert _calls(tmp_path)[0] == "--superlink h:9092 --root-certificates /certs/ca.crt"


def test_logs_a_state_change_once_not_per_attempt(tmp_path):
    proc = _start(tmp_path, exit_code=1, STUB_SAY=REFUSED)
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 5)
    finally:
        proc.terminate()
        proc.wait(5)
    assert _log(tmp_path).count("supernode: not admitted by the SuperLink") == 1


def test_a_refusal_says_what_it_means_and_what_to_check(tmp_path):
    proc = _start(tmp_path, exit_code=1, STUB_SAY=REFUSED)
    try:
        _wait_until(lambda: "not admitted" in _log(tmp_path))
    finally:
        proc.terminate()
        proc.wait(5)
    line = next(x for x in _log(tmp_path).splitlines() if "not admitted" in x)
    assert "normal while a run excludes this trust" in line
    assert "key is registered" in line


def test_keeps_only_the_refusal_of_the_supernodes_output(tmp_path):
    """Training logs pass through to the container's log; the loop's own copy holds flwr's refusal line alone."""
    proc = _start(tmp_path, exit_code=1, STUB_CHATTY="20000", STUB_SAY=REFUSED)
    try:
        _wait_until(lambda: _log(tmp_path).count("training log line 20000") >= 2, timeout=15)
        copies = [f for f in tmp_path.glob("supernode-loop.*.*") if not f.name.endswith(".done")]
        assert len(copies) == 1
        assert copies[0].stat().st_size < 100
        assert proc.poll() is None
    finally:
        proc.terminate()
        proc.wait(5)


def test_an_earlier_supernodes_lingering_output_does_not_refuse_the_next(tmp_path):
    """Each SuperNode has its own copy of its refusal: the first one's filter outliving it cannot mark the second."""
    proc = _start(tmp_path, STUB_EXITS="1 1 1", STUB_HOLD="1")
    try:
        _wait_until(lambda: "waiting for the SuperLink (exit 1)" in _log(tmp_path), timeout=10)
        assert "not admitted by the SuperLink" in _log(tmp_path)
    finally:
        proc.terminate()
        proc.wait(5)


def test_logs_every_change_of_exit_status(tmp_path):
    proc = _start(tmp_path, STUB_EXITS="1 1 0 0 1 1")
    try:
        _wait_until(lambda: len(_calls(tmp_path)) >= 7)
    finally:
        proc.terminate()
        proc.wait(5)
    log = _log(tmp_path)
    assert log.count("supernode: waiting for the SuperLink (exit 1)") == 2, log
    assert log.count("supernode: waiting for the SuperLink (exit 0)") == 1, log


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
        _wait_until(lambda: "supernode: started" in (tmp_path / "loop.log").read_text())
        first = int((tmp_path / "stub.pid").read_text())
        os.kill(first, signal.SIGKILL)
        _wait_until(lambda: len(_calls(tmp_path)) == 2)
        assert "waiting for the SuperLink (exit 137)" in (tmp_path / "loop.log").read_text()
    finally:
        proc.terminate()
        proc.wait(5)


def test_the_refusal_the_loop_reads_is_flwrs_connection_error():
    """flwr's exit message names its code as "Exit Code: <code>"; the loop matches its connection error's."""
    from flwr.supercore.exit import ExitCode

    assert ExitCode.SUPERNODE_CONNECTION_ERROR == 305
    assert '"Exit Code: 305"' in SCRIPT.read_text()
