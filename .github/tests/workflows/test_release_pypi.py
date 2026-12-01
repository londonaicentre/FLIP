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
"""``release-pypi.yml`` publishes flip-utils from ``main`` and nowhere else (FLIP#1743).

The publish job holds `contents: write` and PyPI trusted publishing, and a PyPI release cannot be
undone — a version number is never re-usable. The ref gate therefore lives on every job, not only
in the trigger's branch filter, so that adding a trigger (a dispatch to re-run a failed publish, a
workflow_run) cannot reach `uv publish`, the tag push or the GitHub release from a branch.

The package's own code (dependency install, linter, tests, build) runs in a separate build job with
read-only contents and no OIDC token; the publish job only uploads the artefact that job built.

Usage:
    python3 .github/tests/workflows/test_release_pypi.py
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from image_workflows import WORKFLOWS, code_text, step_block  # noqa: E402

WORKFLOW = WORKFLOWS / "release-pypi.yml"


def jobs(text: str) -> dict[str, str]:
    """Top-level job name -> that job's body."""
    body = text.split("\njobs:\n", 1)[1]
    starts = [(m[1], m.start()) for m in re.finditer(r"^  ([A-Za-z0-9_-]+):\s*$", body, re.M)]
    return {name: body[start:end] for (name, start), (_, end) in zip(starts, starts[1:] + [("", len(body))])}


class ReleasePypiPublishesFromMainOnly(unittest.TestCase):
    def test_every_job_is_gated_on_main(self) -> None:
        """The ref clause lives on each job, so a trigger added later cannot publish from a branch."""
        found = jobs(code_text(WORKFLOW))
        assert set(found) == {"build", "publish"}, sorted(found)
        for name, body in found.items():
            condition = re.search(r"^    if: (.*)$", body, re.MULTILINE)
            assert condition, f"{name}: no job-level `if:`"
            assert "&& github.ref == 'refs/heads/main'" in condition[1], (name, condition[1])


class ReleasePypiBuildsWithoutThePublishingIdentity(unittest.TestCase):
    def setUp(self) -> None:
        self.text = code_text(WORKFLOW)
        self.jobs = jobs(self.text)

    def test_no_workflow_level_grant(self) -> None:
        assert re.search(r"^permissions: \{\}$", self.text, re.MULTILINE), "workflow-level permissions must be {}"

    def test_the_build_job_reads_only_and_has_no_environment(self) -> None:
        build = self.jobs["build"]
        assert "    permissions:\n      contents: read\n" in build, build
        assert "id-token" not in build
        assert "contents: write" not in build
        assert "environment:" not in build
        assert "persist-credentials: false" in build

    def test_the_package_code_runs_only_in_the_build_job(self) -> None:
        for command in ("uv sync", "uv run", "uv build", "pytest"):
            assert command in self.jobs["build"], command
            assert command not in self.jobs["publish"], command
        assert "uv publish" not in self.jobs["build"]

    def test_the_publish_job_holds_the_identity_and_ships_the_build_artefact(self) -> None:
        publish = self.jobs["publish"]
        assert "    needs: build\n" in publish
        assert "    environment: flip\n" in publish
        assert "      id-token: write" in publish
        assert "      contents: write" in publish
        assert "needs.build.outputs.skip == 'false'" in publish
        assert "name: flip-utils-dist" in step_block(self.text, "Upload the built package")
        assert "name: flip-utils-dist" in step_block(self.text, "Download the built package")
        assert "uv publish" in step_block(publish, "Publish to PyPI")

    def test_uv_is_pinned(self) -> None:
        installs = re.findall(r"pip install uv\S*", self.text)
        assert installs, "no uv install"
        for install in installs:
            assert re.fullmatch(r"pip install uv==\d+\.\d+\.\d+", install), install


if __name__ == "__main__":
    unittest.main()
