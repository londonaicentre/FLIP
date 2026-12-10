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
The first ``flwr-serverapp`` that is a direct child of SuperExec is the run's, seen even when it has already
exited (``direct_serverapp_children``). Once it has ended, SuperExec's whole group is stopped (SIGTERM, then
SIGKILL), whatever else is alive, and this exits 0; a second direct-child ServerApp stops it with status 1. The
container is then replaced (ECS) or restarted on its read-only root with a fresh ``/tmp`` tmpfs (Compose), so no
process of a run reaches the next one. It never exits merely because SuperExec started or is idle. If SuperExec
exits by itself, this exits with its code, 0 mapped to 1 so that the exit shows as a failure.

``FLOWER_SUPEREXEC_SECRET`` is required: it is written to a 0600 file, passed as
``--superexec-auth-secret-file`` and dropped from SuperExec's environment. The run's code runs as the same user
and can read that file; the container serves that one run. Stdlib only.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from _process import stop_group as _stop_group
from _secret import write_secret_file

SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"  # pragma: allowlist secret
SERVERAPP = "flwr-serverapp"
STOP_TIMEOUT_SECONDS = 10
POLL_SECONDS = 0.1


def log(message: str) -> None:
    """Write one line to stderr, where the container's logs are collected."""
    print(f"serverapp-supervisor: {message}", file=sys.stderr, flush=True)


def stat_fields(stat: str) -> tuple[str, str, int]:
    """The command name, state and parent pid in a ``/proc/<pid>/stat`` line.

    The command name may hold spaces and parentheses, so it runs to the last ")".
    """
    state, ppid = stat[stat.rindex(")") + 2 :].split()[:2]
    return stat[stat.index("(") + 1 : stat.rindex(")")], state, int(ppid)


def direct_serverapp_children(pid: int) -> dict[int, bool]:
    """Return the direct children of a process that are ServerApps, each with whether it has exited, from ``/proc``.

    Only a direct child of SuperExec is the run's ServerApp: a deeper process, which run code can name as it
    likes, never counts. One that has exited stays SuperExec's child, a zombie, until SuperExec reaps it, which
    flwr 1.45's SuperExec does only at its next launch, so a ServerApp that ends between two looks is still seen;
    a zombie has no command line, so its command name counts too. Linux names a process run through its script's
    own shebang line after the script, which is how pip installs the ``flwr-serverapp`` console script.
    """
    found = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            name, state, ppid = stat_fields((entry / "stat").read_text())
            if ppid != pid:
                continue
            cmdline = (entry / "cmdline").read_bytes()
        except (OSError, ValueError, IndexError):
            continue  # gone since the listing, or not a process entry
        if name == SERVERAPP or SERVERAPP.encode() in cmdline:
            found[int(entry.name)] = state == "Z"
    return found


def serverapp_ended(pid: int, parent: int) -> bool:
    """Whether the ServerApp, followed by its pid whatever it is named now, exited or left SuperExec."""
    try:
        _, state, ppid = stat_fields(Path(f"/proc/{pid}/stat").read_text())
    except (OSError, ValueError, IndexError):
        return True
    return state == "Z" or ppid != parent


def stop_group(child: subprocess.Popen[bytes]) -> None:
    """SIGTERM SuperExec's process group, then SIGKILL whatever of it is left once SuperExec has exited."""
    _stop_group(child, STOP_TIMEOUT_SECONDS, log)


def supervise(child: subprocess.Popen[bytes]) -> int:
    """Serve one run: stop SuperExec's group when its ServerApp ends; return the exit status to use.

    The run's ServerApp is the first ``flwr-serverapp`` that is a direct child of SuperExec; the run ends when
    that process does, whatever it is named by then and whatever else is still running. A second one means the
    container is serving two runs.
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
            serverapp = min(children)
        if serverapp is not None and any(c != serverapp for c in children):
            log("a second ServerApp started; a container serves one run, so stopping SuperExec")
            stop_group(child)
            return 1
        if serverapp is not None and serverapp_ended(serverapp, child.pid):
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
