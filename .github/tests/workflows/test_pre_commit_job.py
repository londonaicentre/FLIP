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
"""``secret-scanning.yml``'s ``Pre-commit Hooks`` job fails on any hook it runs.

``AGENTS.md`` says CI enforces the pre-commit hooks, which holds only while no hook's failure is discarded and the
large-file check looks at every file rather than only newly added ones (in a CI checkout nothing is newly added).
Read as text, like the other workflow tests.

Usage:
    python3 .github/tests/workflows/test_pre_commit_job.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "secret-scanning.yml"
CONFIG = ROOT / ".pre-commit-config.yaml"


def pre_commit_lines() -> list[str]:
    """The workflow's ``pre-commit run`` command lines."""
    return [line.strip() for line in WORKFLOW.read_text().splitlines() if line.strip().startswith("pre-commit run")]


class PreCommitJobEnforcesItsHooks(unittest.TestCase):
    def test_it_runs_the_hooks(self) -> None:
        hooks = [line.split()[2] for line in pre_commit_lines()]
        assert hooks == [
            "check-added-large-files",
            "check-yaml",
            "detect-secrets",
            "end-of-file-fixer",
            "prettier",
            "no-mermaid",
        ]

    def test_no_hook_failure_is_discarded(self) -> None:
        for line in pre_commit_lines():
            assert re.fullmatch(r"pre-commit run [\w-]+ --all-files", line), line

    def test_the_large_file_check_covers_every_file(self) -> None:
        hook = re.search(r"- id: check-added-large-files\n(?:\s+#.*\n)*\s+args: \[(.*)\]", CONFIG.read_text())
        assert hook, "no args for check-added-large-files in .pre-commit-config.yaml"
        assert "'--enforce-all'" in hook.group(1), hook.group(1)


if __name__ == "__main__":
    unittest.main()
