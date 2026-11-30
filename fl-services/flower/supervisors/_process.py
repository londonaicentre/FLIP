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

"""Stopping a supervised process group that may already be gone (#2162)."""

import os
import signal
import subprocess
from collections.abc import Callable

# How long to wait for a group's leader after SIGKILL: a process stuck in the kernel must not hold its caller.
KILL_WAIT_SECONDS = 10


def signal_group(child: subprocess.Popen[bytes], signum: int, log: Callable[[str], None]) -> None:
    """Send a signal to the process group a child leads, which may already be gone.

    A group that is gone answers ESRCH. On macOS a group left holding only an unreaped zombie answers EPERM once
    its leader is reaped, so EPERM then means there is nothing left to signal; while the leader still runs, EPERM
    is logged and the leader alone is signalled.
    """
    try:
        os.killpg(child.pid, signum)
    except ProcessLookupError:
        pass
    except PermissionError as err:
        if child.poll() is None:
            log(f"could not signal process group {child.pid} ({err}); signalling its leader alone")
            child.send_signal(signum)


def stop_group(child: subprocess.Popen[bytes], term_timeout: float, log: Callable[[str], None]) -> None:
    """SIGTERM a child's process group, then SIGKILL whatever of it is left once the child has exited.

    Every wait is bounded, so a process that outlives SIGKILL is logged rather than waited for.
    """
    signal_group(child, signal.SIGTERM, log)
    try:
        child.wait(term_timeout)
    except subprocess.TimeoutExpired:
        pass
    signal_group(child, signal.SIGKILL, log)
    try:
        child.wait(KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        log(f"process {child.pid} had not exited {KILL_WAIT_SECONDS} s after SIGKILL; leaving it")
