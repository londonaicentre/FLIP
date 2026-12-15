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

"""`make preflight` on values the chart refuses shows helm's error (FLIP#2467).

A trust with NVFLARE job pods in its platform values was switched to Flower: the chart refused the
render, and the preflight said only that it did not render. This runs the real target with such
values against a stub kubectl.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("helm", "make", "bash")), reason="helm, make and bash are required"
)

KUBECTL_STUB = """#!/bin/sh
case "$1 $2" in
  "version "*) echo 'Client Version: v1.31.0'; echo 'Server Version: v1.31.0' ;;
  "config current-context") echo stub ;;
esac
exit 0
"""


def test_the_preflight_prints_helms_error_and_the_command_that_repeats_the_render(tmp_path):
    stub = tmp_path / "kubectl"
    stub.write_text(KUBECTL_STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    override = tmp_path / "k8s-trust-SITE.yaml"
    override.write_text(
        "flBackend: flower\nflClient:\n  kitHostPath: /opt/flip/fl-kit\n  nvflare:\n    jobPods:\n      enabled: true\n"
    )
    result = subprocess.run(
        ["make", "-C", str(CHART_DIR), "preflight", f"OVERRIDES_FILE={override}"],
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(Path.home())},
    )
    assert result.returncode != 0
    assert "The chart does not render with these values" in result.stdout
    assert "so it needs flBackend: nvflare." in result.stdout
    assert f"make -C trust/deploy/helm template OVERRIDES_FILE={override}" in result.stdout
    assert "kind:" not in result.stdout + result.stderr
