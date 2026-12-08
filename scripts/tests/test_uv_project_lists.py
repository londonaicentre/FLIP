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
"""Every tracked uv.lock is relocked, checked and cooled down.

The uv projects are listed by hand three times: ``UV_PROJECTS`` in the root Makefile (``make lock``), the
``uv lock --check`` loop in ``secret-scanning.yml`` and the ``uv-lock`` pre-commit hooks. A project missing from them
keeps a lock that nothing relocks or checks, and one without ``exclude-newer`` resolves outside the 72-hour cooldown;
``fl-tutorials/datasets/arkplus`` was both.
Stdlib only: CI runs each file under scripts/tests/ with plain ``python``.
"""

import re
import subprocess
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _locked_projects() -> set[str]:
    locks = subprocess.run(
        ["git", "ls-files", "uv.lock", "*/uv.lock"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split()
    return {str(Path(lock).parent) for lock in locks}


def _makefile_projects() -> set[str]:
    match = re.search(r"^UV_PROJECTS := (.+)$", (REPO / "Makefile").read_text(), re.M)
    assert match, "UV_PROJECTS not found in the root Makefile"
    return set(match.group(1).split())


def _ci_projects() -> set[str]:
    text = (REPO / ".github" / "workflows" / "secret-scanning.yml").read_text()
    match = re.search(r"for dir in (.+); do\n\s+echo \"::group::uv lock --check", text)
    assert match, "the uv lock --check loop not found in secret-scanning.yml"
    return set(match.group(1).split())


def _hook_projects() -> set[str]:
    text = (REPO / ".pre-commit-config.yaml").read_text()
    args = re.findall(r"- id: uv-lock\n\s+name: .+\n\s+args: \[(.+)\]", text)
    assert args, "no uv-lock hooks found in .pre-commit-config.yaml"
    projects = set()
    for arg in args:
        project = re.search(r"'--project', '([^']+)'", arg)
        projects.add(project.group(1) if project else ".")
    return projects


class UvProjectLists(unittest.TestCase):
    def test_every_list_names_exactly_the_tracked_locks(self):
        locked = _locked_projects()
        for name, listed in (
            ("UV_PROJECTS", _makefile_projects()),
            ("secret-scanning.yml", _ci_projects()),
            ("uv-lock hooks", _hook_projects()),
        ):
            assert listed == locked, (name, "missing:", sorted(locked - listed), "extra:", sorted(listed - locked))

    def test_every_locked_project_has_the_cooldown(self):
        for project in sorted(_locked_projects()):
            uv = tomllib.loads((REPO / project / "pyproject.toml").read_text()).get("tool", {}).get("uv", {})
            assert uv.get("exclude-newer") == "3 days", project


if __name__ == "__main__":
    unittest.main(verbosity=1)
