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
"""Static guard over ``.github/workflows/regenerate_docs_gifs.yml`` (FLIP#1236).

The workflow's header comments make security claims — the recording job sees no secret, the dataset write
token reaches exactly one step, only ``develop`` publishes, and nothing is written back to git (FLIP#1547) —
that nothing at run time would notice drifting. This pins them, plus the two shapes a silent failure would hide
behind: a version minted after the recording it names, and a piped ``run:`` step without ``pipefail``.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml
from conftest import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "regenerate_docs_gifs.yml"
PIPE_RE = re.compile(r"\|\s*(?:\n|$)|\s\|\s")


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text())


@pytest.fixture(scope="module")
def jobs(workflow) -> dict[str, dict[str, Any]]:
    return workflow["jobs"]


def steps_of(job: dict[str, Any]) -> list[dict[str, Any]]:
    return job.get("steps", [])


def mentions_secrets(value: Any) -> bool:
    return "secrets." in yaml.safe_dump(value)


def test_the_workflow_and_both_jobs_are_read_only(workflow, jobs):
    """Nothing comes back to git: the recording is published to the dataset alone."""
    assert workflow["permissions"] == {"contents": "read"}
    assert jobs["record"]["permissions"] == {"contents": "read"}
    assert jobs["publish"]["permissions"] == {"contents": "read", "id-token": "write"}


def test_no_secret_is_read(workflow):
    """The dataset token comes from trusted publishing (an OIDC exchange), not from a stored secret."""
    assert not mentions_secrets(workflow)
    assert all("environment" not in job for job in workflow["jobs"].values())


def test_the_dataset_token_reaches_exactly_one_step(workflow, jobs):
    assert "HF_OIDC_RESOURCE" not in yaml.safe_dump(workflow.get("env", {}))
    assert all("HF_OIDC_RESOURCE" not in yaml.safe_dump(job.get("env", {})) for job in jobs.values())
    holders = [
        step["name"]
        for job in jobs.values()
        for step in steps_of(job)
        if "HF_OIDC_RESOURCE" in step.get("env", {}) or "hf auth token" in step.get("run", "")
    ]
    assert holders == ["Publish to the dataset"]
    publish = next(step for step in steps_of(jobs["publish"]) if step["name"] == "Publish to the dataset")
    assert publish["env"]["HF_OIDC_RESOURCE"] == "datasets/${{ env.DATASET }}"
    assert "::add-mask::$HF_TOKEN" in publish["run"]
    assert "GITHUB_ENV" not in publish["run"], "the token must not outlive its step"


def test_the_verification_fetch_is_anonymous(jobs):
    verify = next(step for step in steps_of(jobs["publish"]) if step["name"].startswith("Verify"))
    assert "HF_TOKEN" not in verify.get("env", {})
    assert "HF_OIDC_RESOURCE" not in verify.get("env", {})


def test_only_develop_publishes_and_only_to_main(jobs):
    assert "github.ref == 'refs/heads/develop'" in jobs["publish"].get("if", "")
    publish = next(step for step in steps_of(jobs["publish"]) if step["name"] == "Publish to the dataset")
    assert "--branch main" in publish["run"]


def test_a_change_to_the_live_list_publishes(workflow):
    """A merged PR that re-pins a live GIF triggers a publish, which carries its pinned bytes to main."""
    assert "docs/scripts/live-recorded-gifs.txt" in workflow[True]["push"]["paths"]  # PyYAML reads `on:` as True


def test_the_version_is_minted_by_the_recording_job(jobs):
    """``recorded_at`` in the manifest is the version's timestamp, so it must be minted before Cypress runs."""
    record_steps = [step["name"] for step in steps_of(jobs["record"])]
    assert record_steps.index("Mint the version") < record_steps.index("Record docs demo specs")
    assert jobs["record"]["outputs"] == {"version": "${{ steps.version.outputs.version }}"}
    assert not any(step["name"] == "Mint the version" for step in steps_of(jobs["publish"]))
    assert "needs.record.outputs.version" in yaml.safe_dump(jobs["publish"])


def test_every_piped_run_step_fails_on_a_broken_pipe(jobs):
    """GitHub's default shell is ``bash -e`` without ``pipefail``: a failing producer would exit 0."""
    offenders = [
        step["name"]
        for job in jobs.values()
        for step in steps_of(job)
        if PIPE_RE.search(step.get("run", "")) and step.get("shell") != "bash"
    ]
    assert offenders == []
