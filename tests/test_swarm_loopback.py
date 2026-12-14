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
``0.0.0.0:2377``; ``--listen-addr 127.0.0.1:2377`` is what keeps them on loopback, and every init gives both.

Every ``swarm init`` in a tracked file outside the tests is checked, in code, in a docs code block or inline, and
written as an argument list too. The prose lines that name the plain command to warn against it are listed in
``PROSE``. Ansible's ``docker_swarm`` module defaults to ``0.0.0.0:2377``, so it is refused outright.

Usage:
    python3 tests/test_swarm_loopback.py
"""

from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = re.compile(r"swarm\s+init\b(.*)")
ANSIBLE_MODULE = re.compile(r"docker_swarm\s*:")
FLAGS = {"--advertise-addr": "127.0.0.1", "--listen-addr": "127.0.0.1:2377"}
# (path, text on the line): prose that names the plain command to say what it does wrong.
PROSE = {
    (
        "docs/source/deploy-flip/deploy-flip-node-on-prem.rst",
        "``docker swarm init``, or ``--advertise-addr 127.0.0.1``",
    ),
    ("trust/xnat/README.md", "a plain `docker swarm init` opens them"),
}


def tracked_lines(pattern: str) -> list[tuple[str, int, str]]:
    """Lines of tracked text files outside the tests that match ``pattern`` (git grep -E), as (path, number, line)."""
    found = subprocess.run(
        ["git", "grep", "-n", "-I", "-E", pattern], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout
    hits = []
    for hit in found.splitlines():
        path, number, line = hit.split(":", 2)
        if "tests/" not in path and not path.startswith("test"):
            hits.append((path, int(number), line))
    return hits


def problems(path: str, line: str) -> list[str]:
    """What is wrong with each swarm init on ``line``: a missing flag, or a flag with any other value."""
    if any(path == prose_path and text in line for prose_path, text in PROSE):
        return []
    if ANSIBLE_MODULE.search(line):
        return ["Ansible's docker_swarm module listens on 0.0.0.0:2377; run the docker swarm init command instead"]
    words = re.sub(r"[\"',\[\]()`]", " ", line)  # an argument list or inline code reads as the command
    found = []
    for match in INIT.finditer(words):
        rest = match.group(1)
        for flag, value in FLAGS.items():
            values = re.findall(rf"{flag}[\s=]+(\S+)", rest)
            if values != [value]:
                found.append(f"{flag} {value} wanted, found {values or 'none'}")
    return found


class SwarmInitListensOnLoopback(unittest.TestCase):
    def test_there_are_commands_to_check(self) -> None:
        assert len(tracked_lines(r"swarm[\"', ]+init")) >= 9

    def test_every_one_listens_on_loopback(self) -> None:
        wrong = [
            f"{path}:{number}: {problem}"
            for path, number, line in tracked_lines(r"swarm[\"', ]+init|docker_swarm\s*:")
            for problem in problems(path, line)
        ]
        assert not wrong, "swarm init not on loopback:\n" + "\n".join(wrong)

    def test_it_catches_what_it_is_for(self) -> None:
        for line in (
            "the one-off fix is ``docker swarm init``.",
            "Run `docker swarm init` once.",
            '    subprocess.run(["docker", "swarm", "init"])',
            "  community.docker.docker_swarm:",
            "docker swarm init --advertise-addr 127.0.0.1",
            "docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.10:2377",
            'docker swarm init --listen-addr 0.0.0.0:2377 --advertise-addr 127.0.0.1  # not "--listen-addr 127.0.0.1"',
        ):
            with self.subTest(line=line):
                assert problems("docs/x.rst", line), line
        assert not problems("x", "docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377")


if __name__ == "__main__":
    unittest.main()
