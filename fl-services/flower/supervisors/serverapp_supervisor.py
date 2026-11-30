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

"""Runs the ServerApp container for exactly one run, then ends it (#2162).

The ServerApp container's entrypoint: ``serverapp_supervisor.py -- flower-superexec <args>``. It starts
SuperExec in its own process group and watches for the ``flwr-serverapp`` process SuperExec launches for a run.
Once one has been seen and is gone, it stops SuperExec's whole group (SIGTERM, then SIGKILL) and exits 0, so
nothing a run leaves behind (processes, files) reaches the next one: the container is recreated. It never exits
merely because SuperExec started or is idle. If SuperExec exits by itself, this exits with its code, 0 mapped to
1 so that the restart policy still recycles the container.

``FLOWER_SUPEREXEC_SECRET`` is required: it is written to a private file, passed as
``--superexec-auth-secret-file`` and dropped from SuperExec's environment. Stdlib only.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from _secret import write_secret_file

SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"
SERVERAPP = "flwr-serverapp"
STOP_TIMEOUT_SECONDS = 10
POLL_SECONDS = 0.5


def log(message: str) -> None:
    """Write one line to stderr, where the container's logs are collected."""
    print(f"serverapp-supervisor: {message}", file=sys.stderr, flush=True)


def serverapp_children(pid: int) -> list[int]:
    """Return the descendants of a process whose command line contains ``flwr-serverapp``, from ``/proc``."""
    parents: dict[int, int] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
        except OSError:
            continue  # gone since the listing
        # The command name may hold spaces and parentheses, so the fields start after the last ")".
        parents[int(entry.name)] = int(stat[stat.rindex(")") + 2 :].split()[1])
    found, queue = [], [pid]
    while queue:
        parent = queue.pop()
        for child in [p for p, pp in parents.items() if pp == parent]:
            queue.append(child)
            try:
                cmdline = (Path("/proc") / str(child) / "cmdline").read_bytes()
            except OSError:
                continue
            if SERVERAPP.encode() in cmdline:
                found.append(child)
    return found


def signal_group(pgid: int, signum: int) -> None:
    """Send a signal to a process group that may already be gone."""
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        pass


def stop_group(child: subprocess.Popen[bytes]) -> None:
    """SIGTERM SuperExec's process group, then SIGKILL whatever of it is left once SuperExec has exited."""
    signal_group(child.pid, signal.SIGTERM)
    try:
        child.wait(STOP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    signal_group(child.pid, signal.SIGKILL)
    child.wait()


def supervise(child: subprocess.Popen[bytes]) -> int:
    """Wait until a ServerApp has run and ended, or SuperExec exits; return the exit status to use."""
    seen = False
    while True:
        code = child.poll()
        if code is not None:
            log(f"flower-superexec exited by itself (status {code})")
            return code or 1
        running = bool(serverapp_children(child.pid))
        if seen and not running:
            log("the run's ServerApp has ended; stopping SuperExec")
            stop_group(child)
            return 0
        seen = seen or running
        time.sleep(POLL_SECONDS)


def main(argv: list[str]) -> None:
    """Supervise one SuperExec lifetime.

    Args:
        argv: The arguments after the script name; everything after a leading ``--`` is the SuperExec command.
    """
    command = argv[1:] if argv[:1] == ["--"] else argv
    if not command:
        sys.exit("serverapp-supervisor: usage: serverapp_supervisor.py -- flower-superexec <args>")
    executable = shutil.which(command[0])
    if executable is None:
        sys.exit(f"serverapp-supervisor: {command[0]} is not on PATH")
    try:
        secret_file = write_secret_file(SECRET_ENV)
    except ValueError as e:
        sys.exit(f"serverapp-supervisor: {e}; this container only runs supervised")
    env = {k: v for k, v in os.environ.items() if k != SECRET_ENV}
    # Its own session, so that the group stop reaches everything SuperExec and the ServerApp started.
    child = subprocess.Popen(
        [executable, *command[1:], "--superexec-auth-secret-file", str(secret_file)],
        env=env,
        start_new_session=True,
    )

    def shut_down(signum: int, frame: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shut_down)
    code = 1
    try:
        code = supervise(child)
    finally:
        stop_group(child)
        secret_file.unlink(missing_ok=True)
    sys.exit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
