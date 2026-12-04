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
"""No workflow runs on `pull_request_target` (FLIP#2257).

The trigger hands a run any fork PR can start the base repository's write token and secrets, and
since 2 December 2026 GitHub blocks it in public repositories unless an org policy allows it. We
chose not to allow it: see docs/developer/ci-checks.md, "CI checks on forks". Read as text, like the other
workflow tests.

Usage:
    python3 .github/tests/workflows/test_no_pull_request_target.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
# The trigger as a key (`pull_request_target:`), a list entry (`- pull_request_target`) or in `on:` itself;
# a mention elsewhere, such as `github.event_name != 'pull_request_target'`, is not a trigger.
TRIGGER = re.compile(
    r"^\s*(?:-\s*pull_request_target\s*(?:#.*)?$|pull_request_target\s*:|on:[^#\n]*\bpull_request_target\b)",
    re.MULTILINE,
)


class NoPullRequestTarget(unittest.TestCase):
    def test_no_workflow_uses_the_trigger(self) -> None:
        found = [w.name for w in sorted(WORKFLOWS.glob("*.y*ml")) if TRIGGER.search(w.read_text())]
        assert not found, f"pull_request_target is not used here (docs/developer/ci-checks.md, forks): {found}"


if __name__ == "__main__":
    unittest.main()
