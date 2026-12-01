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
"""``make upgrade-agent-tick`` (FLIP#2173): one tick now, from the trust's own CronJob, against a stub kubectl."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "upgrade-agent-tick.sh"

FAKE_KUBECTL = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state = os.environ["FAKE_DIR"]
if args[2:4] == ["get", "cronjob"]:
    print(os.environ.get("FAKE_CRONJOB", ""))
elif args[2:4] == ["create", "job"]:
    print(json.dumps({"spec": {"template": {"spec": {"containers": [{"args": ["tick", "--hub", "stag"]}]}}}}))
elif args[2:4] == ["create", "-f"]:
    open(os.path.join(state, "created.json"), "w").write(sys.stdin.read())
elif args[2:4] == ["get", "pod"]:
    print("Succeeded")
elif args[2] == "logs":
    print("SKIP: automatic upgrades are off")
elif args[2:4] == ["get", "job"]:
    field = "succeeded" if "succeeded" in args[-1] else "failed"
    print("1" if os.environ["FAKE_RESULT"] == field else "")
"""


def _run(
    tmp_path: Path, *flags: str, cronjob="cronjob.batch/trust-release-flip-trust-upgrade-agent", result="succeeded"
):
    kubectl = tmp_path / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    env = {**os.environ, "KUBECTL": str(kubectl), "FAKE_DIR": str(tmp_path), "FAKE_CRONJOB": cronjob}
    env["FAKE_RESULT"] = result
    out = subprocess.run(
        [str(SCRIPT), "--namespace", "flip-trust", *flags], env=env, text=True, capture_output=True, timeout=60
    )
    created = tmp_path / "created.json"
    args = (
        json.loads(created.read_text())["spec"]["template"]["spec"]["containers"][0]["args"]
        if created.exists()
        else None
    )
    return out, args


def test_a_tick_runs_the_cronjobs_own_arguments(tmp_path):
    out, args = _run(tmp_path)
    assert out.returncode == 0, out.stderr
    assert args == ["tick", "--hub", "stag"]
    assert "SKIP: automatic upgrades are off" in out.stdout


def test_a_dry_run_only_adds_the_agents_dry_run_flag(tmp_path):
    out, args = _run(tmp_path, "--dry-run")
    assert out.returncode == 0, out.stderr
    assert args == ["tick", "--hub", "stag", "--dry-run"]


def test_a_failed_tick_fails_the_target(tmp_path):
    out, _ = _run(tmp_path, result="failed")
    assert out.returncode == 1
    assert "failed" in out.stderr


@pytest.mark.parametrize("cronjob", ["", "cronjob.batch/trust-release-flip-trust-backup"])
def test_no_agent_is_a_clear_error(tmp_path, cronjob):
    out, args = _run(tmp_path, cronjob=cronjob)
    assert out.returncode == 1
    assert "autoUpgrade.enabled" in out.stderr
    assert args is None
