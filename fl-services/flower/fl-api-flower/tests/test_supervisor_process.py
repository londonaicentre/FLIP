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

"""The supervisors' process-group stop: signals, the leader fallback and the bounded waits (#2162)."""

import errno
import signal
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "supervisors"))

import _process  # noqa: E402


class FakeChild:
    """A Popen whose leader is alive until ``reaped``; ``wait`` times out ``hangs`` times before it returns."""

    def __init__(self, *, reaped: bool = False, hangs: int = 0):
        self.pid = 4242
        self.returncode = 0 if reaped else None
        self.hangs = hangs
        self.signals: list[int] = []
        self.waits: list[float | None] = []

    def poll(self):
        return self.returncode

    def send_signal(self, signum):
        self.signals.append(signum)

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.hangs:
            self.hangs -= 1
            raise subprocess.TimeoutExpired("superlink", timeout)
        self.returncode = 0
        return 0


def _killpg_raising(err: OSError):
    def _killpg(pgid, signum):
        raise err

    return _killpg


@pytest.fixture
def lines():
    return []


def test_a_group_that_is_gone_is_nothing_to_signal(monkeypatch, lines):
    monkeypatch.setattr(_process.os, "killpg", _killpg_raising(ProcessLookupError(errno.ESRCH, "gone")))
    child = FakeChild()

    _process.signal_group(child, signal.SIGKILL, lines.append)

    assert child.signals == []
    assert lines == []


def test_eperm_with_the_leader_running_signals_the_leader_and_says_so(monkeypatch, lines):
    monkeypatch.setattr(_process.os, "killpg", _killpg_raising(PermissionError(errno.EPERM, "not permitted")))
    child = FakeChild()

    _process.signal_group(child, signal.SIGKILL, lines.append)

    assert child.signals == [signal.SIGKILL]
    assert len(lines) == 1
    assert "4242" in lines[0]


def test_eperm_once_the_leader_is_reaped_is_a_zombie_only_group(monkeypatch, lines):
    """macOS answers EPERM for a group left holding only an unreaped zombie: there is nothing left to stop."""
    monkeypatch.setattr(_process.os, "killpg", _killpg_raising(PermissionError(errno.EPERM, "not permitted")))
    child = FakeChild(reaped=True)

    _process.signal_group(child, signal.SIGKILL, lines.append)

    assert child.signals == []
    assert lines == []


def test_any_other_error_is_raised(monkeypatch, lines):
    monkeypatch.setattr(_process.os, "killpg", _killpg_raising(OSError(errno.EINVAL, "bad signal")))

    with pytest.raises(OSError, match="bad signal"):
        _process.signal_group(FakeChild(), signal.SIGKILL, lines.append)


def test_stop_group_never_waits_unbounded(monkeypatch, lines):
    """A process that outlives SIGKILL (stuck in the kernel) cannot hold a reset under the supervisor's lock."""
    monkeypatch.setattr(_process.os, "killpg", lambda pgid, signum: None)
    child = FakeChild(hangs=2)

    _process.stop_group(child, 10, lines.append)

    assert child.waits == [10, _process.KILL_WAIT_SECONDS]
    assert None not in child.waits
    assert any("SIGKILL" in line for line in lines)


def test_stop_group_terms_then_kills_the_group(monkeypatch, lines):
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(_process.os, "killpg", lambda pgid, signum: sent.append((pgid, signum)))
    child = FakeChild()

    _process.stop_group(child, 10, lines.append)

    assert sent == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]
    assert lines == []
