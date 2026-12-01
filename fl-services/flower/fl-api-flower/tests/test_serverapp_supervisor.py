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
sleeper that ignores SIGTERM). With `py_superexec`, `flower-superexec` is a Python stub that launches
`flwr-serverapp` as flwr's SuperExec does, never waiting for it. The supervisor is launched through a wrapper that
swaps in a `ps`-based `direct_serverapp_children` where `/proc` does not exist (macOS), so the same tests run
everywhere.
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

# Its own interpreter on the shebang line, as pip writes a console script's: Linux then names the process after the
# script, `flwr-serverapp` (through `env` it would be `bash`), and a zombie keeps that name.
STUB_SERVERAPP = """#!/bin/bash
(trap '' TERM; while true; do sleep 0.05; done) &
echo $! > "$STUB_DIR/sleeper.pid"
if [ -n "$STUB_DECOY" ]; then
  # a grandchild of SuperExec that outlives this ServerApp, under the name the supervisor looks for
  cp "$(command -v flwr-serverapp)" "$STUB_DIR/decoy/flwr-serverapp"
  (cd "$STUB_DIR/decoy"; STUB_DECOY= STUB_SERVERAPP_SECONDS=60 ./flwr-serverapp) &
  echo $! > "$STUB_DIR/decoy.pid"
fi
if [ -n "$STUB_RENAME_AFTER" ]; then
  sleep "$STUB_RENAME_AFTER"
  exec sleep "${STUB_SERVERAPP_SECONDS:-1}"  # the same pid, no longer named flwr-serverapp
fi
sleep "${STUB_SERVERAPP_SECONDS:-1}"
"""

# Launches flwr-serverapp the way flwr 1.43's SuperExec does: a Popen it never waits for.
PY_SUPEREXEC = """#!{python}
import os, signal, subprocess, sys, time
with open(os.path.join(os.environ["STUB_DIR"], "superexec.pid"), "w") as f:
    f.write(str(os.getpid()))
with open(os.path.join(os.environ["STUB_DIR"], "superexec.args"), "w") as f:
    f.write("\\n".join(sys.argv[1:]))
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
time.sleep(float(os.environ.get("STUB_START_DELAY", "0.5")))
subprocess.Popen(["flwr-serverapp"])
while True:
    time.sleep(0.05)
"""

WRAPPER = """
import sys
sys.path.insert(0, {supervisors!r})
import serverapp_supervisor as s
from pathlib import Path
if not Path("/proc").exists():
    import subprocess

    import os

    # macOS names an exited child <defunct>: with the Python SuperExec stub, whose only children are ServerApps,
    # a zombie child is one that has ended.
    zombies = os.environ.get("STUB_ZOMBIE_IS_SERVERAPP") == "1"

    def children(pid):
        out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,stat=,command="], text=True)
        rows = [r.split(None, 3) for r in out.splitlines()]
        return {{
            int(p): stat.startswith("Z")
            for p, pp, stat, cmd in rows
            if int(pp) == pid and ((zombies and stat.startswith("Z")) or "flwr-serverapp" in cmd)
        }}

    def ended(pid, parent):
        out = subprocess.run(["ps", "-o", "ppid=,stat=", "-p", str(pid)], capture_output=True, text=True).stdout.split()
        return not out or out[1].startswith("Z") or int(out[0]) != parent

    s.direct_serverapp_children = children
    s.serverapp_ended = ended
s.main(sys.argv[1:])
"""


def _env(tmp_path: Path, py_superexec: bool = False, **overrides: str) -> dict[str, str]:
    bin_dir, stub, tmp = (tmp_path / d for d in ("bin", "stub", "tmp"))
    for d in (bin_dir, stub, tmp, stub / "decoy"):
        d.mkdir(exist_ok=True)
    superexec = PY_SUPEREXEC.format(python=sys.executable) if py_superexec else STUB_SUPEREXEC
    for name, body in (("flower-superexec", superexec), ("flwr-serverapp", STUB_SERVERAPP)):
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

    def start(py_superexec: bool = False, **overrides: str):
        env = _env(tmp_path, py_superexec, **overrides)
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


def test_a_serverapp_that_ends_before_the_first_look_still_ends_the_container(started):
    """It exits at once; SuperExec never reaps it, so the first look finds it a zombie, whenever that look comes.

    On Linux the supervisor's own /proc reading finds it by its command name; on macOS the wrapper's ps stands in.
    """
    proc, env = started(
        py_superexec=True, STUB_START_DELAY="0.5", STUB_SERVERAPP_SECONDS="0", STUB_ZOMBIE_IS_SERVERAPP="1"
    )
    assert proc.wait(15) == 0
    assert not _alive(_pid(env, "superexec.pid"))


def test_sigterm_stops_superexec_and_the_runs_processes_and_removes_the_secret(started):
    proc, env = started(STUB_START_DELAY="0.2", STUB_SERVERAPP_SECONDS="30")
    stub = Path(env["STUB_DIR"])
    _wait_for(stub / "sleeper.pid")
    secret_file = Path((stub / "superexec.args").read_text().split()[-1])
    assert secret_file.exists()
    superexec, sleeper = _pid(env, "superexec.pid"), _pid(env, "sleeper.pid")

    proc.send_signal(signal.SIGTERM)

    assert proc.wait(30) == 0
    deadline = time.monotonic() + 5
    while (_alive(superexec) or _alive(sleeper)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(superexec)
    assert not _alive(sleeper)
    assert not secret_file.exists()


@pytest.mark.parametrize(
    ("stat", "expected"),
    [
        ("1234 (flwr-serverapp) S 99 1234 1234 0 -1", ("flwr-serverapp", "S", 99)),
        ("1234 (flwr-serverapp) Z 99 1234 1234 0 -1", ("flwr-serverapp", "Z", 99)),
        ("1234 (a b) (c) d) R 7 1 1 0 -1", ("a b) (c) d", "R", 7)),
        ("1234 () S 7 1 1 0 -1", ("", "S", 7)),
    ],
)
def test_proc_stat_is_read_past_a_command_name_with_spaces_and_parentheses(stat, expected):
    sys.path.insert(0, str(SUPERVISORS))
    import serverapp_supervisor as s

    assert s.stat_fields(stat) == expected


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


def test_a_serverapp_that_renames_itself_stays_alive_until_it_exits(started):
    """Once seen as the ServerApp, it is followed by its pid: a new name does not end the run."""
    proc, env = started(STUB_START_DELAY="0.5", STUB_RENAME_AFTER="1", STUB_SERVERAPP_SECONDS="4")
    _wait_for(Path(env["STUB_DIR"]) / "sleeper.pid")
    time.sleep(3)  # renamed at ~1.5 s, ends at ~5.5 s
    assert proc.poll() is None
    assert proc.wait(30) == 0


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
        assert list(s.direct_serverapp_children(parent.pid).values()) == [False]
        assert s.direct_serverapp_children(unrelated.pid) == {}
    finally:
        subprocess.run(["pkill", "-P", str(parent.pid)], check=False)
        parent.kill()
        parent.wait()
        unrelated.kill()
        unrelated.wait()


@pytest.mark.skipif(not Path("/proc").exists(), reason="needs /proc")
def test_direct_serverapp_children_reports_one_that_has_exited(tmp_path):
    """A child that exited and was not reaped is still listed, by its command name, as ended."""
    sys.path.insert(0, str(SUPERVISORS))
    import serverapp_supervisor as s

    script = tmp_path / "flwr-serverapp"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    child = subprocess.Popen([str(script)])
    try:
        deadline = time.monotonic() + 5
        while s.direct_serverapp_children(os.getpid()).get(child.pid) is not True and time.monotonic() < deadline:
            time.sleep(0.05)
        assert s.direct_serverapp_children(os.getpid()).get(child.pid) is True
    finally:
        child.wait()


@pytest.mark.skipif(not Path("/proc").exists(), reason="needs /proc")
def test_linux_names_a_script_run_through_its_shebang_after_the_script(tmp_path):
    """What direct_serverapp_children matches a zombie ServerApp by: the command name the kernel set at exec."""
    script = tmp_path / "flwr-serverapp"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    script.chmod(0o755)
    child = subprocess.Popen([str(script)])
    try:
        assert Path(f"/proc/{child.pid}/comm").read_text().strip() == "flwr-serverapp"
    finally:
        child.kill()
        child.wait()
