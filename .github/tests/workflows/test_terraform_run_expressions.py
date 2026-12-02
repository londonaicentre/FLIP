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

The same holds one step removed for ``op5dev/tf-via-pr``: the action copies its ``arg-*`` inputs into
the text of its own ``run:`` scripts, so a ``with:`` block that calls it carries no expression either.
The backend settings reach it as a ``backend.hcl`` written from ``env:`` in an earlier step.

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


TF_VIA_PR = re.compile(r"^(?P<indent> *)(?:- )?uses: op5dev/tf-via-pr@", re.M)


def step_from(text: str, start: int) -> str:
    """The rest of the step whose line starts at ``start``, up to the next ``- name:``."""
    head, rest = text[start:].split("\n", 1)
    return head + "\n" + re.split(r"^ *- name:", rest, maxsplit=1, flags=re.M)[0]


class TerraformRunExpressions(unittest.TestCase):
    def test_no_expression_is_interpolated_into_a_run_script(self) -> None:
        paths = [WORKFLOWS / workflow for workflow in TERRAFORM_WORKFLOWS]
        paths.append(WORKFLOWS.parent / "actions/prepare-terraform/action.yml")
        for path in paths:
            with self.subTest(workflow=path):
                bodies = run_bodies(path.read_text())
                assert bodies, f"{path}: no run: scripts found; has the parser drifted from the file?"
                inline = [f"{path}:{n}: {line.strip()}" for n, line in bodies if "${{" in line]
                assert not inline, "pass these through the step's env: block instead:\n" + "\n".join(inline)

    def test_tf_via_pr_inputs_carry_no_expression(self) -> None:
        found = 0
        paths = [WORKFLOWS / workflow for workflow in TERRAFORM_WORKFLOWS]
        paths.append(WORKFLOWS.parent / "actions/prepare-terraform/action.yml")
        for path in paths:
            workflow = path.name
            text = path.read_text()
            for match in TF_VIA_PR.finditer(text):
                step = step_from(text, match.start())
                found += 1
                with self.subTest(workflow=workflow):
                    assert "${{" not in step, f"{workflow}: tf-via-pr re-expands its inputs into bash:\n{step}"
                    assert "arg-backend-config: backend.hcl\n" in step, step
                    assert "working-directory: deploy/aws\n" in step, step
                    preparer = (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()
                    assert "> backend.hcl" in text[: match.start()] or (
                        workflow == "terraform_apply.yml" and "> backend.hcl" in preparer
                    ), f"{workflow}: no backend.hcl written before"
        assert found == 3, f"expected tf-via-pr in plan (1) and apply (2), found {found}"

    def test_the_backend_file_is_written_from_env(self) -> None:
        for workflow in ("terraform_plan.yml", "terraform_apply.yml"):
            with self.subTest(workflow=workflow):
                path = (
                    WORKFLOWS / workflow
                    if workflow == "terraform_plan.yml"
                    else WORKFLOWS.parent / "actions/prepare-terraform/action.yml"
                )
                text = path.read_text()
                step = text[text.index("- name: Write the Terraform backend settings") :].split("- name:", 2)[1]
                assert "working-directory: deploy/aws\n" in step
                scope = "vars" if workflow == "terraform_plan.yml" else "env.CI_VARS"
                suffix = "." if scope == "vars" else "_"
                assert f"FLIP_TFSTATE_BUCKET_NAME: ${{{{ {scope}{suffix}FLIP_TFSTATE_BUCKET_NAME }}}}" in step
                assert f"AWS_REGION: ${{{{ {scope}{suffix}AWS_REGION }}}}" in step
                assert '"${FLIP_TFSTATE_BUCKET_NAME}" "${AWS_REGION}" > backend.hcl' in step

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
