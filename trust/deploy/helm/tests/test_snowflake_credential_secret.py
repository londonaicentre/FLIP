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

"""`make snowflake-pat-secret`: the token the kit names becomes a Secret, and nothing else does (FLIP#2599)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parents[1]
TOKEN = "not-a-real-token"  # pragma: allowlist secret

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


def _make(tmp_path: Path, target: str, kit: str, *flags: str) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the target with a kubectl that records its arguments; returns the run and that record."""
    calls = tmp_path / "calls"
    calls.touch()
    stub = tmp_path / "bin" / "kubectl"
    stub.parent.mkdir()
    stub.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n')
    stub.chmod(0o755)
    kit_file = tmp_path / "kit"
    kit_file.write_text("OMOP_BACKEND=snowflake\n" + kit)
    result = subprocess.run(
        ["make", *flags, "-C", str(CHART_DIR), target, "KIT=SF", f"KIT_FILE={kit_file}", "KUBE_CONTEXT=test"],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}"},
    )
    return result, calls.read_text()


def test_the_token_file_becomes_the_secret_the_chart_mounts(tmp_path):
    token = tmp_path / "pat"
    token.write_text(TOKEN + "\n")
    result, calls = _make(tmp_path, "snowflake-pat-secret", f"SNOWFLAKE_PAT_FILE={token}\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "create secret generic trust-release-flip-trust-snowflake-pat" in calls
    assert f"--from-file=token={token}" in calls
    assert TOKEN not in result.stdout + result.stderr + calls


@pytest.mark.parametrize("content", [None, "", "\n", "-----BEGIN A KEY-----\nabc\n", "two tokens\n"])
def test_a_file_that_is_not_one_token_is_refused(tmp_path, content):
    token = tmp_path / "pat"
    if content is not None:
        token.write_text(content)
    result, calls = _make(tmp_path, "snowflake-pat-secret", f"SNOWFLAKE_PAT_FILE={token}\n")
    assert result.returncode != 0
    assert "does not hold one access token" in result.stdout
    assert "secret" not in calls


def test_a_kit_with_a_key_and_a_token_is_refused(tmp_path):
    kit = "SNOWFLAKE_PRIVATE_KEY_FILE=/etc/flip/key\nSNOWFLAKE_PAT_FILE=/etc/flip/pat\n"  # pragma: allowlist secret
    result, calls = _make(tmp_path, "snowflake-pat-secret", kit)
    assert result.returncode != 0
    assert "keep one" in result.stdout
    assert "secret" not in calls


@pytest.mark.parametrize(
    ("line", "target"),
    [("SNOWFLAKE_PAT_FILE", "snowflake-pat-secret"), ("SNOWFLAKE_PRIVATE_KEY_FILE", "snowflake-key-secret")],
)
def test_a_deploy_installs_the_credential_the_kit_names(tmp_path, line, target):
    """The choice deploy-release makes, read from make's own expansion of its recipe."""
    result, _ = _make(tmp_path, "deploy-release", f"{line}=/etc/flip/credential\n", "-pn")
    recipe = [text for text in result.stdout.splitlines() if "--no-print-directory snowflake-" in text]
    assert [text for text in recipe if text.rstrip().endswith(target)], recipe
