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
"""Credential-free checks for the FL deployment approval and apply boundary."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"
SCRIPT = ROOT / "deploy/aws/scripts/verify-fl-approval.sh"
HASH_A = "a" * 64
HASH_B = "b" * 64


def job(text: str, name: str) -> str:
    return re.split(r"\n  [a-z][a-z0-9_-]*:\n", text.split(f"  {name}:\n", 1)[1], maxsplit=1)[0]


class ApprovalComparison(unittest.TestCase):
    def test_fails_closed_on_missing_changed_or_unapproved_impact(self) -> None:
        cases = [
            (("false", "none", "false", "none", "skipped"), True),
            (("false", "none", "true", HASH_A, "success"), True),
            (("true", HASH_A, "true", HASH_A, "success"), True),
            (("true", HASH_A, "true", HASH_A, "cancelled"), False),
            (("true", HASH_B, "true", HASH_A, "success"), False),
            (("true", HASH_A, "false", "none", "skipped"), False),
            (("", "", "true", HASH_A, "success"), False),
            (("false", "none", "", "", "skipped"), False),
            (("true", "bad", "true", "bad", "success"), False),
        ]
        cases = [(args + ("1", "1"), allowed) for args, allowed in cases]
        # An approval from an earlier attempt ("Re-run failed jobs") is refused; one not needed is not checked.
        cases += [
            (("true", HASH_A, "true", HASH_A, "success", "1", "2"), False),
            (("true", HASH_A, "true", HASH_A, "success", "2", "2"), True),
            (("true", HASH_A, "true", HASH_A, "success", "", ""), False),
            (("false", "none", "false", "none", "skipped", "1", "2"), True),
        ]
        for args, allowed in cases:
            with self.subTest(args=args):
                result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, check=False)
                assert (result.returncode == 0) == allowed, result.stderr.decode()


class StagingStopGuard(unittest.TestCase):
    def test_active_runs_and_api_errors_never_allow_an_automatic_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            gh = temp / "gh"
            gh.write_text(
                "#!/usr/bin/env bash\n"
                '[[ "$MODE" != error ]] || exit 1\n'
                '[[ "$MODE" != malformed ]] || { echo null; exit; }\n'
                'if [[ "$2" == *"status=$MODE&"* ]]; then echo 1; else echo 0; fi\n'
            )
            gh.chmod(0o755)
            for mode in ("in_progress", "queued", "waiting", "pending", "requested", "none", "error", "malformed"):
                with self.subTest(mode=mode):
                    output = temp / "output"
                    output.write_text("")
                    env = dict(
                        os.environ,
                        PATH=f"{temp}:{os.environ['PATH']}",
                        MODE=mode,
                        GITHUB_REPOSITORY="owner/repo",
                        GITHUB_OUTPUT=str(output),
                    )
                    result = subprocess.run(
                        ["bash", str(ROOT / "deploy/aws/scripts/staging-stop-guard.sh")],
                        env=env,
                        capture_output=True,
                        check=False,
                    )
                    expected = "proceed=true\n" if mode == "none" else "proceed=false\n"
                    if mode in ("error", "malformed"):
                        assert result.returncode != 0
                        assert output.read_text() == ""
                    else:
                        assert result.returncode == 0, result.stderr.decode()
                        assert output.read_text() == expected


class ProtectedEnvironment(unittest.TestCase):
    def test_requires_a_real_reviewer_and_fails_on_api_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            gh = temp / "gh"
            gh.write_text('#!/usr/bin/env bash\n[[ "$MODE" != error ]] || exit 1\nprintf "%s" "$MODE"\n')
            gh.chmod(0o755)
            cases = [
                ('{"protection_rules":[{"type":"required_reviewers","reviewers":[{"type":"User"}]}]}', True),
                ('{"protection_rules":[{"type":"required_reviewers","reviewers":[]}]}', False),
                ('{"protection_rules":[{"type":"wait_timer","wait_timer":1}]}', False),
                ("not json", False),
                ("error", False),
            ]
            for mode, allowed in cases:
                with self.subTest(mode=mode):
                    env = dict(
                        os.environ,
                        PATH=f"{temp}:{os.environ['PATH']}",
                        MODE=mode,
                        GITHUB_REPOSITORY="owner/repo",
                        APPROVAL_ENV="fl-quiesce-stag",
                    )
                    result = subprocess.run(
                        ["bash", str(ROOT / "deploy/aws/scripts/check-quiesce-environment.sh")],
                        env=env,
                        capture_output=True,
                        check=False,
                    )
                    assert (result.returncode == 0) == allowed, result.stderr.decode()


class WorkflowBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = (WORKFLOWS / "terraform_apply.yml").read_text()

    def test_wait_requires_protected_environment_and_approval(self) -> None:
        plan = job(self.text, "plan-impact")
        approval = job(self.text, "approve-fl")
        apply = job(self.text, "apply")
        assert "scripts/check-quiesce-environment.sh" in plan
        assert "scripts/check-sg-replacement.sh tfplan.json" in plan
        assert "fl-quiesce-prod" in approval
        assert "fl-quiesce-stag" in approval
        assert "needs.approve-fl.result == 'success'" in apply
        assert "scripts/verify-fl-approval.sh" in apply
        assert '"$APPROVAL_ATTEMPT" "$GITHUB_RUN_ATTEMPT"' in apply
        assert "APPROVAL_ATTEMPT: ${{ needs.plan-impact.outputs.attempt }}" in apply
        assert "./.github/actions/prepare-terraform" in plan
        assert "upload-plan: false" in (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()
        assert "upload-plan: false" in apply

    def test_mutations_and_publication_are_serialized(self) -> None:
        for name in ("apply", "ui", "demo"):
            with self.subTest(job=name):
                content = job(self.text, name)
                assert "group: tf-apply-job-${{ github.ref_name }}" in content
                assert "cancel-in-progress: false" in content
        assert "group: tf-apply-job-develop" in job((WORKFLOWS / "staging_lifecycle.yml").read_text(), "power")
        assert "needs.apply.outputs.applied == 'true'" in job(self.text, "ui")
        assert "needs.apply.outputs.applied == 'true'" in job(self.text, "demo")

    def test_production_has_ordered_workflow_queue(self) -> None:
        concurrency = self.text.split("\nconcurrency:\n", 1)[1].split("\njobs:\n", 1)[0]
        assert "tf-apply-main" in concurrency
        assert "queue: max" in concurrency
        assert "cancel-in-progress: false" in concurrency

    def test_only_a_current_plan_enters_the_approval_group(self) -> None:
        # The plan's tip check is a prerequisite, though it cannot make group entry atomic with a push.
        assert "group: ${{ github.ref_name == 'develop' && 'tf-stag-plan'" in job(self.text, "plan-impact")
        assert "supersede-approval" not in job(self.text, "plan-impact")
        for name in ("supersede-approval", "approve-fl"):
            with self.subTest(job=name):
                content = job(self.text, name)
                assert "needs: plan-impact" in content
                assert "needs.plan-impact.outputs.current == 'true'" in content
                assert "needs.plan-impact.outputs.attempt == github.run_attempt" in content
        # Never both in one run: the claim would cancel the run's own approval.
        assert "needs.plan-impact.outputs.impact != 'true'" in job(self.text, "supersede-approval")
        assert "needs.plan-impact.outputs.impact == 'true'" in job(self.text, "approve-fl")

    def test_shared_preparation_has_explicit_matching_inputs(self) -> None:
        action = (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()
        for scope, name in set(re.findall(r"env\.CI_(VARS)_([A-Z0-9_]+)", action)):
            with self.subTest(name=name):
                assert f"CI_{scope}_{name}: ${{{{ vars.{name} }}}}" in self.text
        for name in ("admin_user_password", "aes_key_base64", "fl_api_key", "github_token"):
            with self.subTest(secret=name):
                assert f"{name}: ${{{{ secrets.{name.upper()} }}}}" in self.text
                assert f"CI_SECRETS_{name.upper()}" not in self.text
        assert "env: &terraform_ci_inputs" in job(self.text, "plan-impact")
        assert "env: *terraform_ci_inputs" in job(self.text, "apply")

    def test_only_the_applied_plan_takes_the_state_lock(self) -> None:
        # A staging classification plan runs beside an older run's apply; both locking would fail one of them.
        action = (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()
        assert "if: ${{ inputs.lock == 'false' }}" in action
        assert "echo 'TF_CLI_ARGS_plan=-lock=false' >> \"$GITHUB_ENV\"" in action
        assert action.index("TF_CLI_ARGS_plan") < action.index("- name: Terraform plan")
        assert "lock: ${{ github.job == 'apply' }}" in job(self.text, "plan-impact")
        assert "with: *terraform_ci_secrets" in job(self.text, "apply")


if __name__ == "__main__":
    unittest.main()
