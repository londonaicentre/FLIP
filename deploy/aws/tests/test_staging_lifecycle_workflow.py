# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Static guards on the staging stop/start wiring (FLIP#1596).

``staging_lifecycle.yml`` scales ECS services to zero and stops EC2 and RDS by names that are
identical in staging and production: ``flip-cluster``, ``flip-database``, ``Ec2Instance``. Pointed
at the wrong account it takes production down, and it would do so on a schedule.

``scripts/tests/test_staging_power.sh`` pins the refusal in the script, which is the check that
actually runs at the moment of the call. These pin the layer above it, which the script cannot see:
that no job in this workflow can be handed production's credentials in the first place. Both
matter, because they fail for different reasons. The script's guard reads environment variables the
workflow supplies, so a workflow that supplied ``FLIP_ENVIRONMENT: aws-stag`` while assuming
production's OIDC role would satisfy the script and still be wrong.

Also pinned here, because it is the same class of mistake: the nightly guard must stay on a
schedule (a stop that is only ever dispatched by hand is not a guard), and the hold job must keep
the concurrency group that lets a second dispatch replace a window instead of queueing a second
stop behind it.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
LIFECYCLE = WORKFLOWS / "staging_lifecycle.yml"
APPLY = WORKFLOWS / "terraform_apply.yml"
DRIFT = WORKFLOWS / "terraform_drift.yml"

PROD_ENVIRONMENT = "aws-prod"


def _load(path: Path) -> dict:
    # `on:` is parsed as the boolean True by YAML 1.1, which is why the trigger assertions below
    # index with True rather than "on".
    return yaml.safe_load(path.read_text())


def _jobs(path: Path) -> dict:
    return _load(path)["jobs"]


def test_lifecycle_never_names_the_production_environment() -> None:
    # Comment lines are stripped so the assertion cannot be satisfied or broken by prose: the
    # file explains at length why it must never reach production, and that explanation has to be
    # allowed to name the thing it is refusing.
    live = [line for line in LIFECYCLE.read_text().splitlines() if not line.lstrip().startswith("#")]
    offenders = [line.strip() for line in live if PROD_ENVIRONMENT in line]
    assert not offenders, (
        f"{LIFECYCLE.name} must not name {PROD_ENVIRONMENT} in any live line: it stops ECS, EC2 and "
        f"RDS by names that are the same in both estates. Found: {offenders}"
    )


def test_lifecycle_has_no_production_trigger() -> None:
    triggers = _load(LIFECYCLE)[True]
    assert "push" not in triggers, "staging_lifecycle.yml must not fire on a push, least of all main's"
    assert "schedule" in triggers, "the nightly guard needs a schedule, or nothing re-stops a forgotten estate"


@pytest.mark.parametrize("job_name", ["nightly-guard", "hold", "power"])
def test_every_lifecycle_job_refuses_main(job_name: str) -> None:
    job = _jobs(LIFECYCLE)[job_name]
    assert "github.ref_name != 'main'" in job.get("if", ""), (
        f"staging_lifecycle.yml job '{job_name}' must refuse to run on main; aws-prod is pinned to "
        "main, so a job that runs there is one environment edit away from stopping production"
    )


def test_power_job_pins_the_staging_environment_literally() -> None:
    environment = _jobs(LIFECYCLE)["power"]["environment"]
    assert environment == "aws-stag", (
        "the environment must be the literal 'aws-stag', never an expression: an expression here is "
        f"one typo away from selecting {PROD_ENVIRONMENT} (got {environment!r})"
    )


def test_the_hold_can_be_replaced_by_a_later_dispatch() -> None:
    concurrency = _jobs(LIFECYCLE)["hold"]["concurrency"]
    assert concurrency["cancel-in-progress"] is True, (
        "the hold job must cancel an in-progress hold, or dispatching again queues a second stop "
        "behind the first instead of extending the window"
    )
    assert concurrency["group"] == "stag-hold"


def test_the_stop_declines_a_cancelled_or_failed_hold() -> None:
    condition = _jobs(LIFECYCLE)["power"]["if"]
    assert "needs.hold.result != 'cancelled'" in condition, (
        "a cancelled hold means a newer dispatch owns the window; stopping anyway would cut short "
        "the hold the developer just extended"
    )
    assert "needs.hold.result != 'failure'" in condition


def test_the_nightly_guard_stands_down_when_work_is_in_flight() -> None:
    condition = _jobs(LIFECYCLE)["power"]["if"]
    assert "needs.nightly-guard.outputs.proceed == 'true'" in condition, (
        "the scheduled stop must consult the guard, or the nightly run can stop an estate that is "
        "mid-apply or inside somebody's hold window"
    )


def test_the_nightly_guard_leaves_applies_to_the_stop_guard(tmp_path: Path) -> None:
    # The power job's stop guard counts develop's applies under the apply lock. Counting them here as
    # well, on every branch, let a production apply waiting for its FL approval keep staging up.
    script = _jobs(LIFECYCLE)["nightly-guard"]["steps"][0]["run"]
    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$2" >> "{calls}"\n')
    gh.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "GH_REPO": "owner/repo",
        "THIS_RUN": "1",
    }
    subprocess.run(["bash", "-c", script], env=env, check=True)
    queried = calls.read_text().splitlines()
    assert queried
    assert all("/workflows/staging_lifecycle.yml/runs?status=" in url for url in queried), queried
    power = _jobs(LIFECYCLE)["power"]
    guard = next(step for step in power["steps"] if step.get("id") == "stop_guard")
    assert "github.event_name == 'schedule'" in guard["if"]
    assert "staging-stop-guard.sh" in guard["run"]
    assert (tmp_path / "output").read_text() == "proceed=true\n"


@pytest.mark.parametrize(
    ("path", "job_names"),
    [
        (
            APPLY,
            [
                "supersede-hold",
                "start-staging",
                "restore-staging-services",
                "staging-end-to-end",
                "hold-then-stop-staging",
            ],
        ),
    ],
    ids=["terraform_apply.yml"],
)
def test_staging_only_jobs_refuse_main(path: Path, job_names: list[str]) -> None:
    jobs = _jobs(path)
    for job_name in job_names:
        assert job_name in jobs, f"{path.name} lost the '{job_name}' job"
        assert "github.ref_name != 'main'" in jobs[job_name].get("if", ""), (
            f"{path.name} job '{job_name}' is a staging-only job and must refuse to run on main"
        )


def test_the_apply_still_runs_on_main_when_the_staging_start_is_skipped() -> None:
    """The staging jobs must not be able to stop a production apply by being skipped."""
    condition = _jobs(APPLY)["apply"]["if"]
    assert "always()" in condition, (
        "the apply depends on start-staging, which is skipped on main; without always() a skipped "
        "dependency silently skips every production apply"
    )
    assert "needs.start-staging.result != 'failure'" in condition, (
        "an apply must not run against a database that failed to start: the modify error reads as "
        "a broken pipeline rather than a sleeping instance"
    )


def test_drift_plans_staging_whether_or_not_it_is_stopped() -> None:
    """A stopped RDS refreshes fine, so a stand-down would only leave staging drift unchecked most nights."""
    drift = _jobs(DRIFT)["drift"]
    assert "needs" not in drift, "the drift job must not wait on a 'is staging stopped?' probe"
    assert "stopped" not in drift["if"]


def test_the_fl_gate_is_released_by_a_measurement_not_a_literal() -> None:
    """The gate's release must come from the describe step, never a hard-coded true."""
    for job_name, step_name in (("plan-impact", "Classify the plan"), ("apply", "Recheck FL impact after approval")):
        gate = next(step for step in _jobs(APPLY)[job_name]["steps"] if step.get("name") == step_name)
        assert gate["env"]["FL_SERVICES_STOPPED"] == "${{ steps.prepare.outputs.fl_stopped }}"
    action = _load(REPO_ROOT / ".github/actions/prepare-terraform/action.yml")
    assert action["outputs"]["fl_stopped"]["value"] == "${{ steps.fl_state.outputs.fl_stopped }}"
    probe = next(step for step in action["runs"]["steps"] if step.get("id") == "fl_state")
    assert probe["if"] == "github.ref_name != 'main'", (
        "the measurement must never run on main: production is not stopped by anything, so a true "
        "there could only come from a bug"
    )


def test_the_end_to_end_check_declares_the_staging_environment() -> None:
    """Without it the probe reads an empty address, skips, and the deploy is never verified."""
    job = _jobs(APPLY)["staging-end-to-end"]
    assert job["environment"] == "aws-stag", (
        "LZA_WEB_EDGE_DOMAIN is an aws-stag environment variable, so a job with no environment "
        "probes nothing and still passes"
    )


def test_the_end_to_end_check_can_fail_the_job() -> None:
    """A check that renders a cross on the summary and exits 0 is not a check."""
    steps = _jobs(APPLY)["staging-end-to-end"]["steps"]
    report = next(step for step in steps if step.get("name") == "Report the result")
    assert "exit 1" in report["run"], "the report step must fail the job on a failed or skipped verdict"
    assert report.get("continue-on-error") is not True, "the step that decides the verdict cannot ignore it"
    # And the stop must still happen whatever that verdict is.
    stop = _jobs(APPLY)["hold-then-stop-staging"]
    assert "always()" in stop["if"], "a failed end to end check must not leave staging running"


def test_an_apply_cancels_a_sleeping_hold() -> None:
    """A newer deploy replaces the window, from a no-op job so a hold dispatch cannot cancel the start."""
    jobs = _jobs(APPLY)
    assert jobs["supersede-hold"]["concurrency"] == {"group": "stag-hold", "cancel-in-progress": True}, (
        "the apply must claim the hold's concurrency group so a newer deploy replaces the window"
    )
    assert "concurrency" not in jobs["start-staging"], (
        "a hold-then-stop dispatched while start-staging waits on RDS would cancel it, and the apply with it"
    )
    hold = _jobs(LIFECYCLE)["hold"]
    assert hold["concurrency"]["group"] == "stag-hold", "both sides have to name the same group"


def test_the_hold_runs_outside_the_apply_run() -> None:
    """The tf-apply-<ref> group holds a run until its last job: a called hold queued the next merge behind it."""
    stop = _jobs(APPLY)["hold-then-stop-staging"]
    assert "uses" not in stop, "the hold must be dispatched as its own run, not called as a reusable workflow"
    assert stop["permissions"] == {"actions": "write", "contents": "read"}
    run = " ".join(step.get("run", "") for step in stop["steps"])
    assert "gh workflow run staging_lifecycle.yml" in run
    assert "action=hold-then-stop" in run


def test_the_staging_apply_role_trusts_the_power_workflow() -> None:
    """The power job runs from staging_lifecycle.yml, so the apply role has to accept that ref."""
    module = (REPO_ROOT / "deploy" / "aws" / "modules" / "terraform_ci_bootstrap").resolve()
    main = (module / "main.tf").read_text()
    assert "power_workflow_ref" in main, "the staging power workflow needs its own job_workflow_ref local"
    assert 'var.environment == "stag" ? [local.power_workflow_ref] : []' in main, (
        "only staging may trust it: there is no production power workflow and there must not be one"
    )
    assert "local.apply_workflow_refs" in (module / "iam_apply.tf").read_text(), (
        "the apply trust policy must use the set, not the single apply ref"
    )


def test_the_end_to_end_check_waits_for_the_applied_build() -> None:
    """The old task answers until the rollout lands, so a 200 alone passes a rollback (FLIP#2120)."""
    jobs = _jobs(APPLY)
    assert jobs["apply"]["outputs"]["hub_tag"] == "${{ steps.prepare.outputs.hub_tag }}"
    action = _load(REPO_ROOT / ".github/actions/prepare-terraform/action.yml")
    assert action["outputs"]["hub_tag"]["value"] == "${{ steps.hub-tag.outputs.tag }}"
    record = next(step for step in action["runs"]["steps"] if step.get("id") == "hub-tag")
    assert "DOCKER_TAG" in record["run"], "the tag the check waits for is the one resolve-image-tags.sh pinned"
    probe = next(step for step in jobs["staging-end-to-end"]["steps"] if step.get("id") == "probe")
    assert probe["env"]["EXPECTED"] == "${{ needs.apply.outputs.hub_tag }}"
    assert '"${version}" == "${EXPECTED}"' in probe["run"], "the probe must compare /health's version"
    report = next(step for step in jobs["staging-end-to-end"]["steps"] if step.get("name") == "Report the result")
    assert "stale)" in report["run"], "a hub answering as another build must fail the job too"
