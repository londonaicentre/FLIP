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


"""``pr_acceptance_criteria.yml``: the PR title from its issue, and the linked issues' criteria as one comment.

Each step's script is run under node against a fake GitHub client. The title is replaced only while it is the
branch-derived default, so a second PR on one issue keeps its typed title (FLIP#1763); the criteria comment is
updated in place rather than posted again on every edit.

Usage:
    python3 .github/tests/workflows/test_pr_acceptance_criteria.py
"""

from __future__ import annotations

import json
import subprocess
import textwrap
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / "workflows" / "pr_acceptance_criteria.yml"
BOT = "github-actions[bot]"
MARKER = "<!-- acceptance-criteria -->"


def step_script(name: str) -> str:
    """The ``script: |`` block of the step called ``name``."""
    lines = WORKFLOW.read_text().splitlines()
    step = lines.index(f"      - name: {name}")
    start = next(i for i in range(step, len(lines)) if lines[i].strip() == "script: |") + 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    # A YAML block scalar ends at the first non-blank line indented less than its first line.
    end = next((i for i in range(start, len(lines)) if lines[i].strip() and lines[i][:indent].strip()), len(lines))
    return textwrap.dedent("\n".join(lines[start:end]))


def run_step(name: str, pr: dict, issues: dict[int, dict] | None = None, comments: list[dict] | None = None) -> list:
    """Run one step under node and return the writes it made, as ``[method, args]`` pairs."""
    pr = {"number": 7, "title": "A typed title", "body": "", "head": {"ref": "docs-tidy"}, **pr}
    harness = f"""
console.log = console.error;  // the step's own logging must not mix with the JSON on stdout
const pr = {json.dumps(pr)};
const issues = {json.dumps({str(k): v for k, v in (issues or {}).items()})};
const comments = {json.dumps(comments or [])};
const context = {{repo: {{owner: "o", repo: "r"}}, payload: {{pull_request: pr}}}};
const writes = [];
const write = (method) => async (args) => {{ writes.push([method, args]); }};
const github = {{
  paginate: async (method, args) => (await method(args)).data,
  rest: {{
    issues: {{
      get: async ({{issue_number}}) => {{
        if (!(issue_number in issues)) throw new Error("Not Found");
        return {{data: issues[issue_number]}};
      }},
      listComments: async () => ({{data: comments}}),
      createComment: write("createComment"),
      updateComment: write("updateComment"),
    }},
    pulls: {{get: async () => ({{data: pr}}), update: write("update")}},
  }},
}};
(async () => {{
{step_script(name)}
}})().then(() => process.stdout.write(JSON.stringify(writes)));
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def set_title(branch: str, title: str, body: str = "Fixes #", issue_found: bool = True) -> list:
    issues = {1763: {"title": "PR title step overwrites a typed title", "body": ""}} if issue_found else {}
    return run_step("Set PR title from linked issue", {"head": {"ref": branch}, "title": title, "body": body}, issues)


def comment(body: str, issues: dict[int, dict] | None = None, comments: list[dict] | None = None) -> list:
    return run_step("Comment acceptance criteria from linked issues", {"body": body}, issues, comments)


class PrTitleFromIssue(unittest.TestCase):
    def test_default_title_is_replaced_by_the_issue_title(self) -> None:
        # GitHub's default capitalises some words ("UI"); gh keeps each '-' or '_' as a space.
        ((method, args),) = set_title("1763-fix_ui-title", "1763 fix UI title")
        assert method == "update"
        assert args["title"] == "PR title step overwrites a typed title"
        assert args["body"] == "Fixes #1763"

    def test_typed_title_is_kept(self) -> None:
        ((_, args),) = set_title("1763-monai-overlay-suggestions", "[suggestions] MONAI overlay schema")
        # Not re-sent, so an edit made before the job runs is not reverted.
        assert "title" not in args
        assert args["body"] == "Fixes #1763"

    def test_nothing_to_change_makes_no_call(self) -> None:
        assert set_title("1763-x", "Typed", body="Fixes #1763") == []

    def test_branch_without_issue_number_is_left_alone(self) -> None:
        assert set_title("docs-tidy", "Docs tidy") == []

    def test_missing_issue_leaves_the_pr_alone(self) -> None:
        assert set_title("1763-x", "1763 x", issue_found=False) == []

    def test_fork_prs_skip_the_step(self) -> None:
        assert "head.repo.full_name == github.repository" in WORKFLOW.read_text()


class AcceptanceCriteriaComment(unittest.TestCase):
    ISSUES = {
        1: {"body": "### Acceptance criteria\n\n- [ ] First\n\n### Other\nNot included"},
        2: {"body": "No criteria here"},
    }

    def test_one_comment_lists_every_linked_issue_once(self) -> None:
        ((method, args),) = comment("Fixes #1 and closes #2; resolves #1", self.ISSUES)
        assert method == "createComment"
        assert args["issue_number"] == 7
        assert args["body"] == (
            f"{MARKER}\n\n## Acceptance Criteria\n\n### From issue #1\n\n- [ ] First\n\n"
            "### From issue #2\n\n_No acceptance criteria found._"
        )

    def test_own_comment_is_updated_in_place(self) -> None:
        mine = {"id": 5, "user": {"login": BOT}, "body": f"{MARKER}\n\nstale"}
        ((method, args),) = comment("Fixes #1", self.ISSUES, [mine])
        assert method == "updateComment"
        assert args["comment_id"] == 5

    def test_unchanged_comment_is_not_rewritten(self) -> None:
        ((_, posted),) = comment("Fixes #1", self.ISSUES)
        mine = {"id": 5, "user": {"login": BOT}, "body": posted["body"]}
        assert comment("Fixes #1", self.ISSUES, [mine]) == []

    def test_a_marker_posted_by_someone_else_is_not_ours(self) -> None:
        theirs = {"id": 9, "user": {"login": "someone"}, "body": f"{MARKER}\n\nfake"}
        ((method, _),) = comment("Fixes #1", self.ISSUES, [theirs])
        assert method == "createComment"

    def test_no_linked_issue_posts_nothing(self) -> None:
        assert comment("No issue linked") == []

    def test_the_templates_own_hint_links_nothing(self) -> None:
        template = (WORKFLOW.parents[1] / "pull_request_template.md").read_text()
        assert "#123" in template
        assert comment(template) == []

    def test_unlinking_every_issue_updates_the_comment(self) -> None:
        mine = {"id": 5, "user": {"login": BOT}, "body": f"{MARKER}\n\nold"}
        ((method, args),) = comment("No issue linked", comments=[mine])
        assert method == "updateComment"
        assert "_No linked issues found in the PR description._" in args["body"]

    def test_unreadable_issue_is_reported_in_the_comment(self) -> None:
        ((_, args),) = comment("Fixes #404")
        assert "_Could not read issue #404: Not Found_" in args["body"]


if __name__ == "__main__":
    unittest.main()
