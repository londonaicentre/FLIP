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
The first ``flwr-serverapp`` that is a direct child of SuperExec is the run's. Once it is gone, SuperExec's
whole group is stopped (SIGTERM, then SIGKILL), whatever else is alive, and this exits 0; a second direct-child
ServerApp stops it with status 1. So nothing a run leaves behind (processes, files) reaches the next one: the
container is recreated. It never exits merely because SuperExec started or is idle. If SuperExec exits by
itself, this exits with its code, 0 mapped to 1 so that the restart policy still recycles the container.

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

from _process import signal_group
from _secret import write_secret_file

SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"  # pragma: allowlist secret
SERVERAPP = "flwr-serverapp"
STOP_TIMEOUT_SECONDS = 10
POLL_SECONDS = 0.1


def log(message: str) -> None:
    """Write one line to stderr, where the container's logs are collected."""
    print(f"serverapp-supervisor: {message}", file=sys.stderr, flush=True)


def direct_serverapp_children(pid: int) -> list[int]:
    """Return the direct children of a process whose command line contains ``flwr-serverapp``, from ``/proc``.

    Only a direct child of SuperExec is the run's ServerApp: a deeper process, which run code can name as it
    likes, never counts.
    """
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            # The command name may hold spaces and parentheses, so the fields start after the last ")".
            if int(stat[stat.rindex(")") + 2 :].split()[1]) != pid:
                continue
            cmdline = (entry / "cmdline").read_bytes()
        except (OSError, ValueError, IndexError):
            continue  # gone since the listing, or not a process entry
        if SERVERAPP.encode() in cmdline:
            found.append(int(entry.name))
    return found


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
    """Serve one run: stop SuperExec's group when its ServerApp ends; return the exit status to use.

    The run's ServerApp is the first ``flwr-serverapp`` that is a direct child of SuperExec; the run ends when
    that process does, whatever else is still running. A second one means the container is serving two runs.
    """
    serverapp = None
    while True:
        code = child.poll()
        if code is not None:
            log(f"flower-superexec exited by itself (status {code})")
            stop_group(child)
            return code or 1
        children = direct_serverapp_children(child.pid)
        if serverapp is None and children:
            serverapp = children[0]
        elif serverapp is not None and any(c != serverapp for c in children):
            log("a second ServerApp started; a container serves one run, so stopping SuperExec")
            stop_group(child)
            return 1
        if serverapp is not None and serverapp not in children:
            log("the run's ServerApp has ended; stopping SuperExec")
            stop_group(child)
            return 0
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
    try:
        try:
            code = supervise(child)
        except BaseException:
            stop_group(child)  # supervise stops the group itself on every normal return
            raise
    finally:
        secret_file.unlink(missing_ok=True)
    sys.exit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
