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
"""``staging_candidate.yml`` cuts a staging candidate from develop (FLIP#2173).

Usage:
    python3 .github/tests/workflows/test_staging_candidate.py
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from image_workflows import IMAGE_WORKFLOWS, WORKFLOWS, code_text, step_block  # noqa: E402

CANDIDATE_WORKFLOW = WORKFLOWS / "staging_candidate.yml"
# What the trust chart does not deploy: the hub and MONAI Label.
NOT_IN_THE_CHART = {"docker_build_flip_api.yml", "docker_build_monailabel.yml", "fl-docker-build-signer.yml"}


def _steps() -> str:
    return code_text(CANDIDATE_WORKFLOW)


class StagingCandidate(unittest.TestCase):
    def test_every_image_the_chart_deploys_is_built_at_the_candidate(self) -> None:
        step = step_block(_steps(), "Build the trust images at the candidate")
        roster = re.compile(r"^\s+((?:docker_build_|fl-docker-build-)[A-Za-z0-9_-]+\.yml)", re.MULTILINE)
        expected = {wf.name for wf in IMAGE_WORKFLOWS} - NOT_IN_THE_CHART
        dispatched = set(roster.findall(step))
        assert dispatched == expected, f"missing={sorted(expected - dispatched)} extra={sorted(dispatched - expected)}"
        assert 'gh workflow run "$wf" --ref "$TAG"' in step

    def test_candidates_are_cut_on_demand_from_develop_only(self) -> None:
        text = CANDIDATE_WORKFLOW.read_text()
        assert "schedule:" not in text, "a candidate costs a full image build: cut on demand only"
        assert "workflow_dispatch:" in text
        assert "github.ref == 'refs/heads/develop'" in text

    def test_the_chart_is_published_only_after_every_build_is_green(self) -> None:
        text = _steps()
        assert text.index("Wait for the builds to go green") < text.index("Publish the candidate chart")
        assert "exit 1" in step_block(text, "Wait for the builds to go green")

    def test_the_candidate_sorts_between_the_last_release_and_the_next(self) -> None:
        """Run the naming step's script in a scratch repo: newest stable tag's minor + 1, N = commit count.

        Develop is always the next minor: a hotfix v0.16.3 from main still leaves develop at 0.17.0.
        """
        script = step_block(_steps(), "Name the candidate").split("run: |", 1)[1]
        script = "\n".join(line[18:] if line.startswith(" " * 18) else line for line in script.splitlines())
        with tempfile.TemporaryDirectory() as repo:
            git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run(["git", "init", "-q", repo], check=True)
            for n in range(3):
                subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", str(n)], check=True)
            for tag in ("v0.16.1", "v0.16.2", "v0.16.3", "v0.17.0-rc.1", "v0.17.0-dev.1"):
                subprocess.run([*git, "tag", tag, "HEAD~1"], check=True)
            out = Path(repo) / "out"
            subprocess.run(
                ["bash", "-c", script], cwd=repo, env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"}, check=True
            )
            assert "tag=v0.17.0-dev.3" in out.read_text()
            # A head that already is a candidate cuts nothing.
            subprocess.run([*git, "tag", "v0.17.0-dev.3"], check=True)
            out.write_text("")
            subprocess.run(
                ["bash", "-c", script], cwd=repo, env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"}, check=True
            )
            assert "skip=true" in out.read_text()


if __name__ == "__main__":
    unittest.main()
