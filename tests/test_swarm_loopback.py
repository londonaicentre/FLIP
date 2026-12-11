# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Every ``docker swarm init`` the repo runs or tells someone to run listens on loopback (FLIP#2506).

Only the host's own XNATs use the swarm, through the local Docker socket, so its manager and gossip ports
(2377/tcp, 7946/tcp+udp) have no reason to be reachable. ``--advertise-addr 127.0.0.1`` alone still listens on
``0.0.0.0:2377``; ``--listen-addr 127.0.0.1:2377`` is what keeps them on loopback. A command is any ``swarm init``
not closed by a backtick straight after it: prose that names the plain command (```docker swarm init```) is not one.
Tests are skipped: they quote the command to check it.

Usage:
    python3 tests/test_swarm_loopback.py
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMAND = re.compile(r"swarm init(?!`)[^`\n]*")


def swarm_inits() -> list[tuple[str, int, str]]:
    """Each ``swarm init`` command in a tracked file outside the tests, as (path, line number, command)."""
    found = subprocess.run(
        ["git", "grep", "-n", "-I", "swarm init"], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout
    commands = []
    for hit in found.splitlines():
        path, number, line = hit.split(":", 2)
        if "tests/" in path or path.startswith("test"):
            continue
        commands += [(path, int(number), match.group(0)) for match in COMMAND.finditer(line)]
    return commands


class SwarmInitListensOnLoopback(unittest.TestCase):
    def test_there_are_commands_to_check(self) -> None:
        assert len(swarm_inits()) >= 5, swarm_inits()

    def test_every_one_listens_on_loopback(self) -> None:
        wide = [f"{path}:{number}: {command}" for path, number, command in swarm_inits()]
        wide = [hit for hit in wide if "--listen-addr 127.0.0.1" not in hit]
        assert not wide, "swarm init without --listen-addr 127.0.0.1:2377:\n" + "\n".join(wide)


if __name__ == "__main__":
    unittest.main()
