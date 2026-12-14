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

"""Both backends' kit upload targets default to a dry run (FLIP#2047).

Each is an ``aws s3 sync --delete`` over a whole net's prefix, so run against a live kit date it
removes every key ``add-fl-kits`` put there. The FLARE target always previewed unless given
``DRYRUN=``; the Flower one used ``$(DRYRUN)`` without defining it and uploaded for real. Both now
upload on ``DRY_RUN=0`` given on the command line, and still on the older ``DRYRUN=`` (FLIP#2323); anything
that asks for a preview wins. A real upload first refuses any sync that would delete from S3 (FLIP#2565).

The last test covers the Flower Makefile's other guard, on ``up-secure``.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
#: The caller's shell must not choose the mode under test, nor the developer's own env file
#: (which both Makefiles include): the probe names one that does not exist.
ENV = {k: v for k, v in os.environ.items() if k not in {"DRYRUN", "DRY_RUN", "HUB", "MAKEFLAGS", "MAIN_ENV_FILE"}}
NO_ENV_FILE = "MAIN_ENV_FILE=.env.fl-kit-upload-probe"

REFUSE = "deploy/aws/scripts/refuse-s3-sync-delete.sh"
UPLOADS = [("flower", "upload-creds-to-s3", "FLOWER_KIT_DATE"), ("nvflare", "upload-kits-to-s3", "FLARE_KIT_DATE")]


def _syncs(backend: str, target: str, kit_date_var: str, *extra: str, env: dict[str, str] = ENV) -> list[str]:
    result = subprocess.run(
        ["make", "-n", "-C", str(REPO_ROOT / "fl-services" / backend), target]
        + [NO_ENV_FILE, "AICENTRE_BUCKET_NAME=probe-bucket", f"{kit_date_var}=20260101", *extra],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    syncs = [line.strip() for line in result.stdout.splitlines() if line.startswith("aws s3 sync")]
    assert syncs, result.stdout
    return syncs


def _recipe(backend: str, target: str, kit_date_var: str, *extra: str) -> list[str]:
    result = subprocess.run(
        ["make", "-n", "-C", str(REPO_ROOT / "fl-services" / backend), target]
        + [NO_ENV_FILE, "AICENTRE_BUCKET_NAME=probe-bucket", f"{kit_date_var}=20260101", *extra],
        env=ENV,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return [line.strip() for line in result.stdout.splitlines() if REFUSE in line or line.startswith("aws s3 sync")]


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
def test_the_upload_is_a_dry_run_unless_asked_otherwise(backend: str, target: str, kit_date_var: str) -> None:
    for sync in _syncs(backend, target, kit_date_var):
        assert "--delete" in sync
        assert sync.endswith(" --dryrun"), sync


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
@pytest.mark.parametrize("upload", ["DRY_RUN=0", "DRY_RUN=false", "DRYRUN="])
def test_dry_run_0_or_the_older_empty_dryrun_uploads_for_real(
    backend: str, target: str, kit_date_var: str, upload: str
) -> None:
    for sync in _syncs(backend, target, kit_date_var, upload):
        assert "--dryrun" not in sync


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
@pytest.mark.parametrize("preview", ["DRY_RUN=1", "DRYRUN=--dryrun"])
def test_an_explicit_dry_run_previews(backend: str, target: str, kit_date_var: str, preview: str) -> None:
    for sync in _syncs(backend, target, kit_date_var, preview):
        assert sync.endswith(" --dryrun"), sync


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
def test_a_preview_wins_over_the_older_empty_dryrun(backend: str, target: str, kit_date_var: str) -> None:
    for sync in _syncs(backend, target, kit_date_var, "DRY_RUN=1", "DRYRUN="):
        assert sync.endswith(" --dryrun"), sync


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
@pytest.mark.parametrize("value", ["0", "false"])
def test_a_dry_run_0_left_in_the_shell_still_previews(backend: str, target: str, kit_date_var: str, value: str) -> None:
    for sync in _syncs(backend, target, kit_date_var, env={**ENV, "DRY_RUN": value}):
        assert sync.endswith(" --dryrun"), sync


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
def test_each_real_sync_is_checked_for_deletions_first(backend: str, target: str, kit_date_var: str) -> None:
    lines = _recipe(backend, target, kit_date_var, "DRY_RUN=0")
    syncs = [i for i, line in enumerate(lines) if line.startswith("aws s3 sync")]
    for i in syncs:
        guard = lines[i - 1].split()
        sync = lines[i].split()
        assert guard[0].endswith(REFUSE), lines
        # The same source, destination and options, so the preview is of this sync.
        assert guard[1:] == [arg for arg in sync[3:] if arg != "--delete"], lines


@pytest.mark.parametrize(("backend", "target", "kit_date_var"), UPLOADS)
def test_a_dry_run_needs_no_deletion_check(backend: str, target: str, kit_date_var: str) -> None:
    assert not [line for line in _recipe(backend, target, kit_date_var) if REFUSE in line]


def _refuse(tmp_path: Path, aws_output: str, aws_status: int = 0, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the guard with a fake ``aws`` that prints ``aws_output`` and records its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    aws = bin_dir / "aws"
    aws.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/aws-calls\nprintf "%s" "{aws_output}"\nexit {aws_status}\n')
    aws.chmod(0o755)
    return subprocess.run(
        [str(REPO_ROOT / REFUSE), "./ws/net-1", "s3://b/kits/net-1", "--exclude", "state/*"],
        env={**ENV, **env, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )


def test_a_sync_that_would_delete_is_refused_and_named(tmp_path: Path) -> None:
    preview = (
        "(dryrun) upload: ws/net-1/a to s3://b/kits/net-1/a\n(dryrun) delete: s3://b/kits/net-1/services/Trust_3/x\n"
    )
    result = _refuse(tmp_path, preview)
    assert result.returncode == 1
    assert "delete: s3://b/kits/net-1/services/Trust_3/x" in result.stderr
    assert "upload:" not in result.stderr
    assert "ALLOW_S3_DELETE=1" in result.stderr
    assert (tmp_path / "aws-calls").read_text().split() == [
        "s3",
        "sync",
        "./ws/net-1",
        "s3://b/kits/net-1",
        "--delete",
        "--exclude",
        "state/*",
        "--dryrun",
    ]


def test_a_sync_that_only_uploads_goes_ahead(tmp_path: Path) -> None:
    assert _refuse(tmp_path, "(dryrun) upload: ws/net-1/a to s3://b/kits/net-1/a\n").returncode == 0


def test_a_failed_preview_stops_the_upload(tmp_path: Path) -> None:
    assert _refuse(tmp_path, "", aws_status=255).returncode != 0


def test_allow_s3_delete_skips_the_check(tmp_path: Path) -> None:
    result = _refuse(tmp_path, "(dryrun) delete: s3://b/kits/net-1/x\n", ALLOW_S3_DELETE="1")
    assert result.returncode == 0
    assert not (tmp_path / "aws-calls").exists()


def test_the_secure_harness_refuses_to_start_without_the_fl_api_key() -> None:
    """Its fl-api answers every route but /health 401 without the key, `make submit` included."""
    result = subprocess.run(
        ["make", "-C", str(REPO_ROOT / "fl-services" / "flower"), "-o", "_ensure-dev-dirs", "up-secure"]
        # SECURE_COMPOSE=false: a regressed guard fails here instead of starting a stack.
        + [NO_ENV_FILE, "FL_API_KEY=", "SECURE_COMPOSE=false"],
        env=ENV,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert "FL_API_KEY is not set" in result.stdout + result.stderr
    assert "docker" not in result.stdout + result.stderr
