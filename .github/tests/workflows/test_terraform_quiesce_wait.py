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
import signal
import subprocess
import tempfile
import time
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
            # Staging under the deploy's own quiesce: no approval, but still a valid classification.
            (("true", HASH_A, "true", HASH_A, "skipped", "1", "1", "false"), True),
            (("true", HASH_B, "true", HASH_A, "skipped", "1", "2", "false"), True),
            (("", "", "true", HASH_A, "skipped", "1", "1", "false"), False),
            (("true", HASH_A, "true", HASH_A, "skipped", "1", "1", "no"), False),
        ]
        for args, allowed in cases:
            with self.subTest(args=args):
                result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, check=False)
                assert (result.returncode == 0) == allowed, result.stderr.decode()


FAKE_AWS = r"""#!/usr/bin/env bash
echo "$*" >> "$CALLS"
case "$1 $2" in
  "ecs list-services") [[ -z "${LIST_FAILS:-}" ]] || exit 255; printf '%s\t' $SERVICES ;;
  "ecs wait") exit "${WAIT_RC:-0}" ;;
  "ecs describe-services")
    echo '{"taskDefinition":"arn:td/flip-api:7","networkConfiguration":{"awsvpcConfiguration":{"subnets":["s-1"]}}}' ;;
  "ecs run-task") echo arn:aws:ecs:eu-west-2:1:task/flip-cluster/abc123 ;;
  "ecs describe-tasks") [[ -z "${DESCRIBE_FAILS:-}" ]] || exit 255; echo "${TASK_STATUS:-STOPPED}" ;;
  "ecs stop-task") exit "${STOP_RC:-0}" ;;
  "logs get-log-events")
    # LOG_LAGS: the first read fails, as for a stream CloudWatch has not created yet.
    if [[ -n "${LOG_LAGS:-}" && ! -e "$CALLS.lagged" ]]; then touch "$CALLS.lagged"; exit 254; fi
    printf '%s' "$LOG" ;;
esac
"""

# REAL_SLEEP lets $SECONDS move past a zero deadline without the test waiting 15 s a poll.
FAKE_SLEEP = '#!/usr/bin/env bash\n[[ -z "${REAL_SLEEP:-}" ]] || exec /bin/sleep 0.3\n'


class DeployQuiesce(unittest.TestCase):
    """deploy/aws/scripts/fl-quiesce.sh against a fake `aws` (FLIP#2209)."""

    def environment(self, temp: Path, **extra: str) -> dict[str, str]:
        (temp / "aws").write_text(FAKE_AWS)
        (temp / "sleep").write_text(FAKE_SLEEP)
        for name in ("aws", "sleep"):
            (temp / name).chmod(0o755)
        (temp / "output").touch()
        env = dict(os.environ, FL_QUIESCE_WAIT_SECONDS="120")
        env.update(PATH=f"{temp}:{os.environ['PATH']}", CALLS=str(temp / "calls"), GITHUB_OUTPUT=str(temp / "output"))
        return env | extra

    @staticmethod
    def calls(temp: Path) -> list[str]:
        return (temp / "calls").read_text().splitlines() if (temp / "calls").exists() else []

    def run_script(
        self, command: str, log: str = "", services: str = "", wait_rc: int = 0, **extra: str
    ) -> tuple[int, str, list[str], str]:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            env = self.environment(temp, LOG=log, SERVICES=services, WAIT_RC=str(wait_rc), **extra)
            result = subprocess.run(
                ["bash", str(ROOT / "deploy/aws/scripts/fl-quiesce.sh"), command],
                env=env,
                capture_output=True,
                check=False,
                text=True,
            )
            return result.returncode, (temp / "output").read_text(), self.calls(temp), result.stderr

    def test_enter_runs_the_command_on_the_deployed_task_definition(self) -> None:
        line = 'FLIP_QUIESCE_RESULT {"command":"enter","quiesced":true,"busy":[]}'
        code, output, calls, stderr = self.run_script("enter", f"starting\t{line}")
        assert code == 0, stderr
        assert output == 'result={"command":"enter","quiesced":true,"busy":[]}\n'
        (run_task,) = [call for call in calls if call.startswith("ecs run-task")]
        assert "--task-definition arn:td/flip-api:7" in run_task
        assert '"command":["uv","run","python","-m","flip_api.scripts.fl_quiesce","enter","--wait-seconds","120"]' in (
            run_task.replace(" ", "")
        )
        assert not any(call.startswith(("ecs wait", "ecs stop-task")) for call in calls)

    def test_enter_fails_naming_the_busy_nets(self) -> None:
        line = 'FLIP_QUIESCE_RESULT {"deployment_mode":true,"quiesced":false,"busy":["net-1","net-2"]}'
        code, _, _, stderr = self.run_script("enter", line)
        assert code == 1
        assert "busy: net-1, net-2" in stderr

    def test_enter_says_when_an_admin_turned_the_mode_off(self) -> None:
        line = 'FLIP_QUIESCE_RESULT {"command":"enter","deployment_mode":false,"quiesced":false,"busy":[]}'
        code, _, _, stderr = self.run_script("enter", line)
        assert code == 1
        assert "turned off during the wait" in stderr

    def test_a_task_without_a_usable_result_fails_closed(self) -> None:
        for line, recorded in [
            ("Traceback (most recent call last):", False),
            ('FLIP_QUIESCE_RESULT {"command":"enter","quiesced":', False),
            ('FLIP_QUIESCE_RESULT "quiesced"', False),
            ('FLIP_QUIESCE_RESULT {"command":"enter"}', True),
            ('FLIP_QUIESCE_RESULT {"command":"enter","quiesced":"yes"}', True),
            ('FLIP_QUIESCE_RESULT {"quiesced":true}\tFLIP_QUIESCE_RESULT {"quiesced":false}', True),
        ]:
            with self.subTest(line=line):
                code, output, _, _ = self.run_script("enter", line)
                assert code == 1
                assert bool(output) is recorded

    def test_a_result_is_read_once_cloudwatch_has_the_stream(self) -> None:
        line = 'FLIP_QUIESCE_RESULT {"command":"enter","quiesced":true,"busy":[]}'
        code, _, calls, stderr = self.run_script("enter", line, LOG_LAGS="1")
        assert code == 0, stderr
        assert sum(call.startswith("logs get-log-events") for call in calls) == 2

    def test_enter_stops_a_task_that_overruns_its_deadline(self) -> None:
        for stop_rc, said in (("0", "was stopped"), ("255", "could not be stopped")):
            with self.subTest(stop_rc=stop_rc):
                code, output, calls, stderr = self.run_script(
                    "enter",
                    TASK_STATUS="RUNNING",
                    FL_QUIESCE_WAIT_SECONDS="0",
                    FL_QUIESCE_STARTUP_SECONDS="0",
                    REAL_SLEEP="1",
                    STOP_RC=stop_rc,
                )
                assert code == 1
                assert output == ""
                assert said in stderr
                assert any(call.startswith("ecs stop-task") and "--task abc123" in call for call in calls)

    def test_an_unreadable_task_status_fails_at_once(self) -> None:
        # A zero budget, so a regression that retries hits the deadline rather than hanging the suite.
        code, _, calls, stderr = self.run_script(
            "enter", DESCRIBE_FAILS="1", FL_QUIESCE_WAIT_SECONDS="0", FL_QUIESCE_STARTUP_SECONDS="0", REAL_SLEEP="1"
        )
        assert code == 1
        assert "cannot read task abc123" in stderr
        assert sum(call.startswith("ecs describe-tasks") for call in calls) == 1

    def test_the_wait_must_fit_the_apply_roles_session(self) -> None:
        code, _, calls, stderr = self.run_script("enter", FL_QUIESCE_WAIT_SECONDS="3000")
        assert code == 1
        assert "one-hour session" in stderr
        assert calls == []

    def test_a_cancelled_run_stops_its_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            env = self.environment(temp, TASK_STATUS="RUNNING", REAL_SLEEP="1")
            script = subprocess.Popen(
                ["bash", str(ROOT / "deploy/aws/scripts/fl-quiesce.sh"), "enter"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 10
            while not any(call.startswith("ecs describe-tasks") for call in self.calls(temp)):
                assert time.monotonic() < deadline, "the script never started its task"
                time.sleep(0.05)
            script.send_signal(signal.SIGTERM)
            assert script.wait(timeout=10) == 1
            assert any(call.startswith("ecs stop-task") and "--task abc123" in call for call in self.calls(temp))

    def test_leave_waits_for_every_service_in_batches_first(self) -> None:
        services = " ".join(f"arn:svc/s{n}" for n in range(12))
        line = 'FLIP_QUIESCE_RESULT {"command":"leave","released":true}'
        code, _, calls, stderr = self.run_script("leave", line, services=services)
        assert code == 0, stderr
        waits = [call for call in calls if call.startswith("ecs wait services-stable")]
        assert [len(call.split("--services ")[1].split()) for call in waits] == [10, 2]
        assert calls.index(waits[-1]) < next(i for i, call in enumerate(calls) if call.startswith("ecs run-task"))

    def test_leave_keeps_deployment_mode_while_services_settle(self) -> None:
        for extra in ({"wait_rc": 255}, {"LIST_FAILS": "1"}):
            with self.subTest(extra=extra):
                code, _, calls, stderr = self.run_script("leave", "", services="arn:svc/s0", **extra)
                assert code == 1
                assert "deployment mode stays on" in stderr
                assert not any(call.startswith("ecs run-task") for call in calls)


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

    def test_jobs_that_run_on_main_survive_the_skipped_staging_start(self) -> None:
        # start-staging is skipped on main, and a job whose `if` has no status function is
        # skipped when any job above it was, so production would plan, ask no one and apply
        # nothing, all green. Jobs pinned off main need no status function.
        names = re.findall(r"^  ([a-z][a-z0-9_-]*):\n", self.text.split("\njobs:\n", 1)[1], re.MULTILINE)

        def needs(name: str) -> list[str]:
            found = re.search(r"^    needs: *\[?([^\]\n]*)", job(self.text, name), re.MULTILINE)
            return [n.strip() for n in found[1].split(",")] if found else []

        def condition(name: str) -> str:
            found = re.search(r"^    if:(.*?)(?=^    [a-z-]+:)", job(self.text, name), re.DOTALL | re.MULTILINE)
            return " ".join(found[1].split()).removeprefix(">- ") if found else ""

        def after_staging_start(name: str) -> bool:
            return any(n == "start-staging" or after_staging_start(n) for n in needs(name))

        off_main = ("github.ref_name != 'main' ", "github.ref_name == 'develop' ")
        runs_on_main = [n for n in names if after_staging_start(n) and not condition(n).startswith(off_main)]
        assert "approve-fl" in runs_on_main
        missing = [n for n in runs_on_main if not re.search(r"\b(always|success|failure|cancelled)\(\)", condition(n))]
        assert not missing, f"start the `if` with always() and the needed results: {missing}"

    def test_the_deploy_quiesces_fl_itself_where_the_estate_says_so(self) -> None:
        stag_auto = "(github.ref_name == 'develop' && vars.FL_QUIESCE_AUTO_STAG == 'true')"
        workflow_env = self.text.split("\nenv:\n", 1)[1].split("\njobs:\n", 1)[0]
        prod_auto = "(github.ref_name == 'main' && vars.FL_QUIESCE_AUTO_PROD == 'true')"
        assert f"FL_QUIESCE_AUTO: ${{{{ {stag_auto} || {prod_auto} }}}}" in workflow_env
        # Staging asks no one; production always asks.
        assert f"&& !{stag_auto}" in job(self.text, "approve-fl")
        assert f"needs.approve-fl.result == 'success' || {stag_auto})" in job(self.text, "apply")
        assert f"if: steps.impact.outputs.fl_impact == 'true' && !{stag_auto}" in job(self.text, "plan-impact")
        apply = job(self.text, "apply")
        assert f"APPROVAL_REQUIRED: ${{{{ !{stag_auto} }}}}" in apply
        assert '"$APPROVAL_ATTEMPT" "$GITHUB_RUN_ATTEMPT" "$APPROVAL_REQUIRED"' in apply

    def test_a_failed_quiesce_blocks_the_apply_and_the_release_always_runs(self) -> None:
        apply = job(self.text, "apply")
        steps = dict(step.split("\n", 1) for step in apply.split("\n      - name: ")[1:])
        names = list(steps)
        order = [
            "Renew AWS credentials for the FL quiesce",
            "Quiesce FL",
            "Renew AWS credentials for the apply",
            "Terraform apply",
            "Renew AWS credentials for the FL release",
            "Release FL",
        ]
        assert [names.index(name) for name in order] == list(range(names.index(order[0]), names.index(order[0]) + 6))
        quiesce = steps["Quiesce FL"]
        assert "steps.recheck.outputs.fl_impact == 'true' && env.FL_QUIESCE_AUTO == 'true'" in quiesce
        assert re.search(r"^        run: bash scripts/fl-quiesce.sh enter$", quiesce, re.MULTILINE)
        # The apply runs only on the quiesce's success: no status function, nothing that
        # would let it run after, or turn into success, a quiesce that failed.
        assert "continue-on-error" not in quiesce
        assert not re.search(r"always\(\)|cancelled\(\)|failure\(\)", steps["Terraform apply"])
        assert "continue-on-error" not in steps["Terraform apply"]
        assert "steps.quiesce.outcome == 'success'" in steps["Renew AWS credentials for the apply"]
        release = steps["Release FL"]
        assert "always() && (steps.quiesce.outcome == 'success'" in release
        assert re.search(r"^        run: bash scripts/fl-quiesce.sh leave$", release, re.MULTILINE)
        # A failed release leaves the apply job green and turns the run red in fl-release.
        assert "continue-on-error: true" in release
        assert "fl_release: ${{ steps.release.outcome }}" in apply
        check = job(self.text, "fl-release")
        assert "if: always() && needs.apply.outputs.fl_release == 'failure'" in check
        assert "exit 1" in check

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
        assert "TF_CLI_ARGS_plan: -lock=false" in job(self.text, "plan-impact")
        assert "TF_CLI_ARGS_plan" not in job(self.text, "apply")
        assert "TF_CLI_ARGS_plan" not in (WORKFLOWS.parent / "actions/prepare-terraform/action.yml").read_text()


if __name__ == "__main__":
    unittest.main()
