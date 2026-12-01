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

"""Exercise the read-only acceptance criteria summary with a fake GitHub client."""

from __future__ import annotations

import json
import subprocess
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / "workflows" / "pr_acceptance_criteria.yml"


def run_step(body: str, issues: dict[str, str]) -> dict:
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "script: |") + 1
    script = textwrap.dedent("\n".join(lines[start:]))
    harness = f"""
const context = {{repo: {{owner: 'o', repo: 'r'}}, payload: {{pull_request: {{body: {json.dumps(body)}}}}}}};
const issues = {json.dumps(issues)};
const calls = [];
const github = {{rest: {{issues: {{get: async (args) => {{
  calls.push(args.issue_number);
  if (!(args.issue_number in issues)) throw new Error('Not Found');
  return {{data: {{body: issues[args.issue_number]}}}};
}}}}}}}};
const parts = [];
const summary = {{
  addHeading: (text) => {{ parts.push(text); return summary; }},
  addRaw: (text) => {{ parts.push(text); return summary; }},
  write: async () => {{}}
}};
const core = {{summary}};
(async () => {{
{script}
}})().then(() => process.stdout.write(JSON.stringify({{calls, parts}})))
  .catch(error => {{ console.error(error); process.exitCode = 1; }});
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


class AcceptanceCriteriaSummary(unittest.TestCase):
    def test_multiple_issues_and_duplicate_references(self) -> None:
        result = run_step(
            "Fixes #1 and closes #2; resolves #1",
            {"1": "### Acceptance Criteria\n\n- [ ] First\n\n### Other\nNot included", "2": "No criteria"},
        )
        self.assertEqual(result["calls"], [1, 2])
        self.assertEqual(
            result["parts"],
            ["Acceptance criteria", "Issue #1", "- [ ] First", "Issue #2", "No acceptance criteria found."],
        )

    def test_no_linked_issue(self) -> None:
        result = run_step("No issue linked", {})
        self.assertEqual(result["calls"], [])
        self.assertIn("No linked issues found in the PR description.", result["parts"])

    def test_existing_pr_criteria_does_not_suppress_summary(self) -> None:
        result = run_step("Fixes #1\n\n## Acceptance Criteria", {"1": "### Acceptance criteria\n- [ ] Check"})
        self.assertIn("- [ ] Check", result["parts"])

    def test_issue_fetch_failure_fails_the_step(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Not Found"):
            run_step("Fixes #1", {})


if __name__ == "__main__":
    unittest.main()
