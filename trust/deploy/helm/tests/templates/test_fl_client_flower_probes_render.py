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

"""The Flower SuperNode's ClientAppIo API binds loopback, and its probes reach it from inside the container.

The API has no authentication and its ClientApps run as subprocesses of the SuperNode, so nothing outside the
fl-client container needs it. A tcpSocket probe is dialled against the pod IP and cannot reach a loopback listener
(FLIP#1017), so the chart renders an ``exec`` probe instead. Skipped without helm; the chart workflow's
helm-template job runs it.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _container(*extra: str) -> dict:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--set", "flClient.kitHostPath=/opt/flip/fl-kit"]
    result = subprocess.run([*args, *extra], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, f"helm template failed: {result.stderr}"
    for doc in yaml.safe_load_all(result.stdout):
        if (
            doc
            and doc.get("kind") == "Deployment"
            and doc["metadata"]["labels"].get("app.kubernetes.io/component") == "fl-client"
        ):
            return next(c for c in doc["spec"]["template"]["spec"]["containers"] if c["name"] == "fl-client")
    raise AssertionError("no fl-client Deployment in the render")


def test_the_clientappio_api_binds_loopback_by_default():
    args = _container("--set", "flBackend=flower")["args"]
    assert args[args.index("--host") + 1] == "127.0.0.1"


@pytest.mark.parametrize("probe", ["livenessProbe", "readinessProbe"])
def test_the_flower_probes_connect_from_inside_the_container(probe):
    container = _container("--set", "flBackend=flower", "--set", f"flClient.probes.{probe[:-5]}.port=9123")
    rendered = container[probe]
    assert "tcpSocket" not in rendered, rendered
    command = rendered["exec"]["command"]
    assert command[0] == "python"
    assert "('127.0.0.1', 9123)" in command[-1]


def test_an_operator_exec_probe_still_wins():
    container = _container("--set", "flBackend=flower", "--set", "flClient.probes.liveness.exec.command={/bin/true}")
    assert container["livenessProbe"]["exec"]["command"] == ["/bin/true"]
