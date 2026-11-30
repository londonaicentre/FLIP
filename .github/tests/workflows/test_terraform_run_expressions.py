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
"""The Terraform workflows reach their scripts' inputs through ``env:``, never inline ``${{ }}``.

GitHub expands ``${{ }}`` into the text of a ``run:`` script before the shell parses it, so a value
interpolated there is shell source, not data. Each value goes through the step's ``env:`` block and
the script reads it as a quoted shell variable instead. These workflows run with the AWS deploy
roles, so no expression at all is allowed in their ``run:`` bodies. Read as text, like the other
workflow tests.

Usage:
    python3 .github/tests/workflows/test_terraform_run_expressions.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / "workflows"
TERRAFORM_WORKFLOWS = (
    "terraform_plan.yml",
    "terraform_apply.yml",
    "terraform_drift.yml",
    "staging_lifecycle.yml",
    "publish_ui.yml",
)
RUN_KEY = re.compile(r"^(?P<indent> *)(?P<item>- )?run:(?P<rest>.*)$")


def run_bodies(text: str) -> list[tuple[int, str]]:
    """Return ``(line number, line)`` for every line of every ``run:`` script in ``text``.

    A block scalar (``run: |`` / ``run: >-``) runs until the first non-blank line indented no deeper
    than the ``run`` key; anything else after ``run:`` is a one-line script.
    """
    lines = text.splitlines()
    found: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        match = RUN_KEY.match(lines[i])
        i += 1
        if not match:
            continue
        key_indent = len(match["indent"]) + (2 if match["item"] else 0)
        rest = match["rest"].strip()
        if rest and rest[0] not in "|>":
            found.append((i, rest))
            continue
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > key_indent):
            found.append((i + 1, lines[i]))
            i += 1
    return found


class TerraformRunExpressions(unittest.TestCase):
    def test_no_expression_is_interpolated_into_a_run_script(self) -> None:
        for workflow in TERRAFORM_WORKFLOWS:
            with self.subTest(workflow=workflow):
                bodies = run_bodies((WORKFLOWS / workflow).read_text())
                assert bodies, f"{workflow}: no run: scripts found; has the parser drifted from the file?"
                inline = [f"{workflow}:{n}: {line.strip()}" for n, line in bodies if "${{" in line]
                assert not inline, "pass these through the step's env: block instead:\n" + "\n".join(inline)

    def test_the_parser_catches_block_and_one_line_scripts(self) -> None:
        text = (
            "    steps:\n"
            "      - name: init\n"
            "        env:\n"
            "          SAFE: ${{ vars.BUCKET }}\n"
            "        run: |\n"
            '          terraform init -backend-config="bucket=${{ vars.BUCKET }}"\n'
            "\n"
            '          echo "${SAFE}"\n'
            "      - run: echo ${{ secrets.TOKEN }}\n"
            "      - name: after\n"
            "        with:\n"
            "          key: ${{ vars.OTHER }}\n"
        )
        flagged = [n for n, line in run_bodies(text) if "${{" in line]
        assert flagged == [6, 9], flagged


if __name__ == "__main__":
    unittest.main()
