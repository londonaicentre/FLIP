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

"""Which Container Service converters xnat-init registers, rendered (FLIP#2637).

``export_mask`` comes with MONAI Label and ``nifti_to_seg`` with ``xnat.niftiToSeg.enabled``, as
``MONAI_LABEL`` and ``NIFTI_TO_SEG`` gate them on Compose. Both run after configure-dcm2niix.sh, which
registers the backend they launch on. Skipped without helm.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
MONAI_LABEL = ("monailabel.enabled=true", "monailabel.publicUrl=https://10.0.0.5:30445")
NIFTI_TO_SEG = ("xnat.niftiToSeg.enabled=true",)

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _helm(*sets: str) -> subprocess.CompletedProcess[str]:
    args = [arg for item in ("flClient.kitHostPath=/opt/flip/fl-kit", *sets) for arg in ("--set", item)]
    cmd = ["helm", "template", "trust-release", str(CHART_DIR), "--show-only", "templates/xnat-init-job.yaml", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


def _scripts(*sets: str) -> list[str]:
    """The configure scripts the job's container runs, in order."""
    rendered = _helm(*sets)
    assert rendered.returncode == 0, rendered.stderr
    (container,) = yaml.safe_load(rendered.stdout)["spec"]["template"]["spec"]["containers"]
    assert {e["name"]: e.get("value") for e in container["env"]}["XNAT_CS_BACKEND"] == "kubernetes"
    return [line.removeprefix("bash ") for line in container["command"][-1].splitlines() if line.startswith("bash ")]


@pytest.mark.parametrize(
    ("sets", "converters"),
    [
        ((), []),
        (MONAI_LABEL, ["configure-export-mask.sh"]),
        (NIFTI_TO_SEG, ["configure-nifti-to-seg.sh"]),
        (MONAI_LABEL + NIFTI_TO_SEG, ["configure-export-mask.sh", "configure-nifti-to-seg.sh"]),
    ],
    ids=["neither", "monailabel", "nifti_to_seg", "both"],
)
def test_xnat_init_registers_the_converters_the_values_turn_on(sets: tuple, converters: list[str]) -> None:
    assert _scripts(*sets) == ["configure-dcm2niix.sh", *converters]


def test_the_schema_refuses_a_misspelt_nifti_to_seg_key() -> None:
    assert _helm("xnat.niftiToSeg.enable=true").returncode != 0
