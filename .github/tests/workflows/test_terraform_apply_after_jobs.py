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
"""Every job that runs after the apply starts its ``if:`` with ``always()`` (FLIP#2451).

A job-level ``if:`` without a status function gets an implicit ``success()``, which is false when
any job upstream was skipped, not only the ones in ``needs``. ``Wait for FL quiescence`` is skipped
on every apply with no FL impact, so a post-apply job without ``always()`` is skipped too, silently:
that left staging's ECS services at 0 after every apply that followed a stop. The jobs check
``needs.apply.result`` themselves, so ``always()`` does not let them run after a failed apply.

Usage:
    python3 .github/tests/workflows/test_terraform_apply_after_jobs.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / "workflows" / "terraform_apply.yml"
GATE = "needs.apply.outputs.applied == 'true'"


def job_ifs() -> dict[str, str]:
    """Map each job id in terraform_apply.yml to its job-level ``if:`` expression, folded to one line."""
    text = WORKFLOW.read_text()
    jobs = text[text.index("\njobs:\n") :]
    found = {}
    for block in re.finditer(r"^  (?P<job>[a-z0-9_-]+):\n(?P<body>(?:    [^\n]*\n|\s*\n)*)", jobs, re.MULTILINE):
        folded = re.search(r"^    if: >-\n(?P<expr>(?:      [^\n]*\n)+)", block["body"], re.MULTILINE)
        inline = re.search(r"^    if: (?P<expr>[^\n]+)$", block["body"], re.MULTILINE)
        if folded:
            found[block["job"]] = " ".join(line.strip() for line in folded["expr"].splitlines())
        elif inline:
            found[block["job"]] = inline["expr"]
    return found


class ApplyAfterJobs(unittest.TestCase):
    def test_every_post_apply_job_runs_whatever_was_skipped_upstream(self) -> None:
        gated = {job: expr for job, expr in job_ifs().items() if GATE in expr}
        assert {"restore-staging-services", "staging-end-to-end", "ui-cognito-ids"} <= gated.keys(), gated.keys()
        for job, expr in gated.items():
            with self.subTest(job=job):
                assert expr.startswith("always() && "), f"{job}: if: must start with always() && (got {expr!r})"
                assert "needs.apply.result == 'success'" in expr, f"{job}: must still require a successful apply"


if __name__ == "__main__":
    unittest.main()
