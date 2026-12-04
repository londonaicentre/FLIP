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

"""`make status` judges an NVFLARE job-pod trust's GPUs by what it lends its jobs (FLIP#2217).

In job-pod mode the fl-client holds no GPU by design (the chart refuses both), so reading its
NUM_AVAILABLE_GPUS warned "no GPUs allocated" on every such trust.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "check_status.py"
_spec = importlib.util.spec_from_file_location("check_status", SCRIPT)
check_status = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_status)


def _values(enabled=True, max_gpus=1, backend="nvflare"):
    return {"flBackend": backend, "flClient": {"nvflare": {"jobPods": {"enabled": enabled, "maxGpus": max_gpus}}}}


@pytest.mark.parametrize(
    ("values", "lent"),
    [
        (_values(), 1),
        (_values(max_gpus=0), 0),
        (_values(enabled=False), None),  # jobs run in the fl-client's process: its own GPUs count
        (_values(backend="flower"), None),  # Flower has no job pods
        (None, None),  # values unreadable: fall back to the fl-client's own count
        (_values(max_gpus="2"), 0),  # not a count the chart would accept
    ],
)
def test_the_gpus_lent_to_job_pods(values, lent):
    assert check_status.job_pod_gpus(values) == lent


STUB = """#!/bin/sh
case "$*" in
  *"config current-context"*) echo kind-current ;;
  *"get nodes -o name"*) echo node/n1 ;;
  *"get ns "*) echo "flip-trust Active" ;;
  *"get values"*) cat "$VALUES" ;;
  *"NUM_AVAILABLE_GPUS"*) echo 0 ;;
  *"-o name"*) echo pod/p1 ;;
  *"list -n"*) echo "[]" ;;
esac
"""


def _gpu_lines(tmp_path, values):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("kubectl", "helm"):
        (bin_dir / name).write_text(STUB)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "values.json").write_text(json.dumps(values))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--skip-endpoints"],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "VALUES": str(tmp_path / "values.json")},
        timeout=120,
    )
    return [line for line in result.stdout.splitlines() if "GPU" in line]


def test_a_job_pod_trust_is_not_told_its_fl_client_has_no_gpu(tmp_path):
    lines = _gpu_lines(tmp_path, _values(max_gpus=1))

    assert any("NVFLARE job pods may use up to 1 GPU(s)" in line for line in lines), lines
    assert not any("fl-client has no GPUs allocated" in line for line in lines), lines


def test_a_job_pod_trust_lending_no_gpu_is_warned(tmp_path):
    lines = _gpu_lines(tmp_path, _values(max_gpus=0))

    assert any("get no GPU (jobPods.maxGpus is 0)" in line for line in lines), lines


def test_an_in_process_trust_is_still_judged_by_the_fl_clients_own_gpus(tmp_path):
    lines = _gpu_lines(tmp_path, _values(enabled=False))

    assert any("fl-client has no GPUs allocated" in line for line in lines), lines
