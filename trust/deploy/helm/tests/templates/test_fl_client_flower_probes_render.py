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

"""The Flower SuperNode's ClientAppIo API binds loopback, and its probes check the SuperNode's retry loop.

The API has no authentication and its ClientApps run as subprocesses of the SuperNode, so nothing outside the
fl-client container needs it (FLIP#1017). The probes do not dial it either (#2162): a trust a run did not select is
refused all run long and its SuperNode listens only between retries, so the probes check the heartbeat file that
supernode-loop.sh touches every retry interval. Skipped without helm; the chart workflow's helm-template job runs it.
"""

import os
import shutil
import subprocess
import sys
import time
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
def test_the_flower_probes_check_the_retry_loops_heartbeat(probe):
    container = _container(
        "--set",
        "flBackend=flower",
        "--set",
        "flClient.flower.heartbeatFile=/tmp/beat",
        "--set",
        "flClient.flower.heartbeatMaxAgeSeconds=12",
    )
    rendered = container[probe]
    assert "tcpSocket" not in rendered, rendered
    command = rendered["exec"]["command"]
    assert command[0] == "python"
    assert "9094" not in " ".join(command)
    assert command[-2:] == ["/tmp/beat", "12"]
    # The loop beats where the probes look.
    assert {"name": "FLIP_SUPERNODE_HEARTBEAT_FILE", "value": "/tmp/beat"} in container["env"]


@pytest.mark.parametrize(("age", "passes"), [(0, True), (9, True), (11, False)])
def test_the_flower_probe_command_fails_on_a_stale_heartbeat(tmp_path, age, passes):
    command = _container("--set", "flBackend=flower", "--set", f"flClient.flower.heartbeatFile={tmp_path}/beat")[
        "livenessProbe"
    ]["exec"]["command"]
    beat = tmp_path / "beat"
    beat.touch()
    stamp = time.time() - age
    os.utime(beat, (stamp, stamp))
    result = subprocess.run([sys.executable, *command[1:]], capture_output=True, timeout=30)
    assert (result.returncode == 0) is passes


def test_the_flower_probe_command_fails_without_a_heartbeat(tmp_path):
    command = _container("--set", "flBackend=flower", "--set", f"flClient.flower.heartbeatFile={tmp_path}/beat")[
        "readinessProbe"
    ]["exec"]["command"]
    assert subprocess.run([sys.executable, *command[1:]], capture_output=True, timeout=30).returncode != 0


def test_the_nvflare_probes_are_unchanged():
    container = _container("--set", "flBackend=nvflare")
    for probe in ("livenessProbe", "readinessProbe"):
        assert container[probe]["exec"]["command"][-1] == (
            "pgrep -f nvflare.private.fed.app.client.client_train > /dev/null"
        )
    assert not [e for e in container.get("env", []) if e["name"] == "FLIP_SUPERNODE_HEARTBEAT_FILE"]


def test_an_operator_exec_probe_still_wins():
    container = _container("--set", "flBackend=flower", "--set", "flClient.probes.liveness.exec.command={/bin/true}")
    assert container["livenessProbe"]["exec"]["command"] == ["/bin/true"]
