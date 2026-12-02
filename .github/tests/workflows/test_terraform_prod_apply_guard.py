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
"""A production apply runs only as a first attempt, at the current tip of main.

A re-run keeps its run's commit, and a run that waited (queued, or for the environment's approval)
can start after main has moved on, so either would apply an older commit over a newer one. The
apply job's "Refuse a stale production apply" step fails such a run before any AWS call; staging
(develop) does not run it. The held-apply and release dispatches satisfy it, since both are a
first attempt at main's tip.

Usage:
    python3 .github/tests/workflows/test_terraform_prod_apply_guard.py
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from image_workflows import WORKFLOWS, code_text, step_block  # noqa: E402

STEP = "Refuse a stale production apply"
TIP = "a" * 40
OLD = "b" * 40


def apply_job() -> str:
    text = code_text(WORKFLOWS / "terraform_apply.yml")
    block = re.search(r"^  apply:\n(?P<body>(?:    [^\n]*\n|\s*\n)*)", text, re.M)
    assert block, "terraform_apply.yml: no apply job"
    return block["body"]


class ProductionApplyGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.job = apply_job()
        self.step = step_block(self.job, STEP)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = Path(self.tmp.name)
        fake = bin_dir / "gh"
        # Records its arguments and answers with main's tip, as `gh api … --jq .sha` would.
        fake.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{bin_dir}/calls"\necho "${{FAKE_MAIN_SHA}}"\n')
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.bin_dir = bin_dir

    def run_step(self, attempt: str, sha: str) -> subprocess.CompletedProcess:
        script = textwrap.dedent(self.step.split("run: |", 1)[1])
        env = {
            "PATH": f"{self.bin_dir}:{os.environ['PATH']}",
            "GITHUB_RUN_ATTEMPT": attempt,
            "GITHUB_RUN_ID": "42",
            "GITHUB_SHA": sha,
            "GITHUB_REPOSITORY": "o/r",
            "FAKE_MAIN_SHA": TIP,
        }
        return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)

    def test_runs_on_main_only_and_before_any_aws_call(self) -> None:
        assert "if: github.ref_name == 'main'\n" in self.step
        assert self.job.index(f"- name: {STEP}") < self.job.index("- name: Prepare and plan Terraform")
        action = (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()
        assert "- name: Configure AWS credentials" in action
        assert "- name: Validate the release tag" in action

    def test_the_first_attempt_at_mains_tip_passes(self) -> None:
        run = self.run_step("1", TIP)
        assert run.returncode == 0, run.stdout + run.stderr
        assert "repos/o/r/commits/main" in (self.bin_dir / "calls").read_text()

    def test_a_re_run_is_refused_without_asking_github(self) -> None:
        run = self.run_step("2", TIP)
        assert run.returncode == 1, run.stdout + run.stderr
        assert "::error title=Production apply re-run refused::" in run.stdout
        assert "gh workflow run terraform_apply.yml" in run.stdout
        assert not (self.bin_dir / "calls").exists()

    def test_a_commit_main_has_moved_past_is_refused(self) -> None:
        run = self.run_step("1", OLD)
        assert run.returncode == 1, run.stdout + run.stderr
        assert "::error title=Stale production apply refused::" in run.stdout
        assert TIP in run.stdout

    def test_an_unanswered_tip_lookup_fails_closed(self) -> None:
        (self.bin_dir / "gh").write_text("#!/usr/bin/env bash\nexit 1\n")
        run = self.run_step("1", TIP)
        assert run.returncode != 0, run.stdout + run.stderr


if __name__ == "__main__":
    unittest.main()
