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

"""The ServerApp supervisor serves one run, then stops SuperExec and exits (#2162).

It runs for real with stubs on PATH: `flower-superexec` records its argv and environment, then after
`STUB_START_DELAY` seconds starts `flwr-serverapp` (a script that lives `STUB_SERVERAPP_SECONDS`, spawning a
sleeper that ignores SIGTERM). The supervisor is launched through a wrapper that swaps in a `ps`-based
`direct_serverapp_children` where `/proc` does not exist (macOS), so the same tests run everywhere.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SUPERVISORS = Path(__file__).resolve().parents[2] / "supervisors"
SECRET = "test-superexec-secret"  # pragma: allowlist secret

STUB_SUPEREXEC = """#!/usr/bin/env bash
echo $$ > "$STUB_DIR/superexec.pid"
printf '%s\\n' "$@" > "$STUB_DIR/superexec.args"
env > "$STUB_DIR/superexec.env"
cat "${@: -1}" > "$STUB_DIR/superexec.secret.tmp"
mv "$STUB_DIR/superexec.secret.tmp" "$STUB_DIR/superexec.secret"
if [ -n "$STUB_START_DELAY" ]; then
  (sleep "$STUB_START_DELAY"; exec flwr-serverapp) &
fi
if [ -n "$STUB_SECOND_DELAY" ]; then
  (sleep "$STUB_SECOND_DELAY"; exec flwr-serverapp) &
fi
if [ -n "$STUB_EXIT_AFTER" ]; then sleep "$STUB_EXIT_AFTER"; exit "${STUB_EXIT_CODE:-0}"; fi
trap 'exit 0' TERM
while true; do sleep 0.05; done
"""

STUB_SERVERAPP = """#!/usr/bin/env bash
(trap '' TERM; while true; do sleep 0.05; done) &
echo $! > "$STUB_DIR/sleeper.pid"
if [ -n "$STUB_DECOY" ]; then
  # a grandchild of SuperExec that outlives this ServerApp, under the name the supervisor looks for
  cp "$(command -v flwr-serverapp)" "$STUB_DIR/decoy/flwr-serverapp"
  (cd "$STUB_DIR/decoy"; STUB_DECOY= STUB_SERVERAPP_SECONDS=60 ./flwr-serverapp) &
  echo $! > "$STUB_DIR/decoy.pid"
fi
sleep "${STUB_SERVERAPP_SECONDS:-1}"
"""

WRAPPER = """
import sys
sys.path.insert(0, {supervisors!r})
import serverapp_supervisor as s
from pathlib import Path
if not Path("/proc").exists():
    import subprocess

    def children(pid):
        out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True)
        rows = [r.split(None, 2) for r in out.splitlines()]
        return [int(p) for p, pp, cmd in rows if int(pp) == pid and "flwr-serverapp" in cmd]

    s.direct_serverapp_children = children
s.main(sys.argv[1:])
"""


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    bin_dir, stub, tmp = (tmp_path / d for d in ("bin", "stub", "tmp"))
    for d in (bin_dir, stub, tmp, stub / "decoy"):
        d.mkdir(exist_ok=True)
    for name, body in (("flower-superexec", STUB_SUPEREXEC), ("flwr-serverapp", STUB_SERVERAPP)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "TMPDIR": str(tmp),
        "STUB_DIR": str(stub),
        "FLOWER_SUPEREXEC_SECRET": SECRET,
    }
    env.update(overrides)
    return env


def _start(tmp_path: Path, env: dict[str, str]) -> subprocess.Popen:
    wrapper = tmp_path / "wrapper.py"
    wrapper.write_text(WRAPPER.format(supervisors=str(SUPERVISORS)))
    return subprocess.Popen(
        [sys.executable, str(wrapper), "--", "flower-superexec", "--insecure"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _pid(env: dict[str, str], name: str) -> int:
    return int((Path(env["STUB_DIR"]) / name).read_text())


def _wait_for(path: Path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


@pytest.fixture
def started(tmp_path):
    procs: list[tuple[subprocess.Popen, dict[str, str]]] = []

    def start(**overrides: str):
        env = _env(tmp_path, **overrides)
        proc = _start(tmp_path, env)
        procs.append((proc, env))
        return proc, env

    yield start
    for proc, env in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for name in ("superexec.pid", "sleeper.pid", "decoy.pid"):
            f = Path(env["STUB_DIR"]) / name
            if f.exists():
                try:
                    os.kill(int(f.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_exits_zero_after_the_serverapp_ends(started):
    proc, env = started(STUB_START_DELAY="0.5", STUB_SERVERAPP_SECONDS="3")
    assert proc.wait(30) == 0
    assert not _alive(_pid(env, "superexec.pid"))


def test_does_not_exit_while_no_serverapp_has_run(started):
    proc, env = started()
    _wait_for(Path(env["STUB_DIR"]) / "superexec.pid")
    time.sleep(2)
    assert proc.poll() is None
    assert _alive(_pid(env, "superexec.pid"))


def test_kills_leftover_processes_in_the_group(started):
    proc, env = started(STUB_START_DELAY="0.5", STUB_SERVERAPP_SECONDS="3")
    assert proc.wait(30) == 0
    sleeper = _pid(env, "sleeper.pid")
    deadline = time.monotonic() + 5
    while _alive(sleeper) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(sleeper)


def test_a_decoy_descendant_does_not_keep_the_container_alive(started):
    proc, env = started(STUB_START_DELAY="0.5", STUB_SERVERAPP_SECONDS="2", STUB_DECOY="1")
    assert proc.wait(30) == 0
    deadline = time.monotonic() + 5
    decoy = _pid(env, "decoy.pid")
    while _alive(decoy) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(decoy)


def test_a_second_direct_child_serverapp_stops_the_container(started):
    proc, env = started(STUB_START_DELAY="0.5", STUB_SECOND_DELAY="1.5", STUB_SERVERAPP_SECONDS="20")
    assert proc.wait(30) == 1
    assert not _alive(_pid(env, "superexec.pid"))


def test_superexec_dying_alone_exits_non_zero(started):
    clean, _ = started(STUB_EXIT_AFTER="0.5", STUB_EXIT_CODE="0")
    assert clean.wait(30) == 1
    failed, _ = started(STUB_EXIT_AFTER="0.5", STUB_EXIT_CODE="7")
    assert failed.wait(30) == 7


def test_secret_is_passed_as_a_file_not_env(started):
    proc, env = started(STUB_START_DELAY="0.2", STUB_SERVERAPP_SECONDS="3")
    stub = Path(env["STUB_DIR"])
    _wait_for(stub / "superexec.secret")
    args = (stub / "superexec.args").read_text().split()
    assert args[-2] == "--superexec-auth-secret-file"
    assert (stub / "superexec.secret").read_text() == SECRET
    assert SECRET not in (stub / "superexec.env").read_text()
    proc.wait(30)
    assert not Path(args[-1]).exists()


def test_refuses_to_start_without_the_secret(tmp_path):
    env = _env(tmp_path, FLOWER_SUPEREXEC_SECRET="")
    proc = _start(tmp_path, env)
    assert proc.wait(15) != 0
    assert not (tmp_path / "stub" / "superexec.pid").exists()


@pytest.mark.skipif(not Path("/proc").exists(), reason="needs /proc")
def test_direct_serverapp_children_reads_proc(tmp_path):
    sys.path.insert(0, str(SUPERVISORS))
    import serverapp_supervisor as s

    script = tmp_path / "flwr-serverapp"
    script.write_text("#!/bin/sh\nsleep 30\n")
    script.chmod(0o755)
    parent = subprocess.Popen(["/bin/sh", "-c", f"{script} & wait"])
    # A process with no flwr-serverapp child of its own; pytest itself may have children from other tests.
    unrelated = subprocess.Popen(["sleep", "30"])
    try:
        deadline = time.monotonic() + 5
        while not s.direct_serverapp_children(parent.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(s.direct_serverapp_children(parent.pid)) == 1
        assert s.direct_serverapp_children(unrelated.pid) == []
    finally:
        subprocess.run(["pkill", "-P", str(parent.pid)], check=False)
        parent.kill()
        parent.wait()
        unrelated.kill()
        unrelated.wait()
