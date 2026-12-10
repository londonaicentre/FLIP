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
#
"""More than one PACS on the rendered chart (FLIP#2015).

``pacs.*`` describes the default PACS and ``pacs.additional`` lists the others. The xnat-init job hands
the list to configure-xnat.sh as the JSON in ``PACS_ADDITIONAL``; trust/xnat/tests covers what the
script does with it. Skipped without helm.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

# The default PACS as the chart ships it, and as a trust with one PACS has always rendered it.
SINGLE_PACS_ENV = {
    "PACS_HOST": "orthanc",
    "PACS_AETITLE": "ORTHANC",
    "PACS_QR_PORT": "4242",
    "PACS_LABEL": "Test PACS instance",
    "PACS_SUPPORTS_EXTENDED_NEGOTIATIONS": "true",
    "PACS_STORE_SENDERS": "",
    "PACS_AVAILABILITY_DAYS": "MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY,SATURDAY,SUNDAY",
    "PACS_AVAILABILITY_START": "00:00",
    "PACS_AVAILABILITY_END": "24:00",
    "PACS_THREADS": "1",
    "PACS_UTILIZATION_PERCENT": "100",
    "DQR_MAX_PACS_REQUEST_ATTEMPTS": "100",
    "DQR_RETRY_WAIT_SECONDS": "300",
}

TWO_MORE_PACS = [
    {
        "name": "hospital",
        "aeTitle": "HOSPITAL_PACS",
        "host": "pacs.example.org",
        "qrPort": 104,
        "label": "Hospital PACS",
        "supportsExtendedNegotiations": False,
        "availability": {
            "days": "MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY",
            "start": "19:00",
            "end": "24:00",
            "threads": 2,
            "utilizationPercent": 50,
        },
    },
    {"name": "archive", "aeTitle": "ARCHIVE", "host": "archive.example.org", "qrPort": 11112},
]


def _init_env(*args: str) -> dict[str, str]:
    """The environment the xnat-init job gives configure-xnat.sh, for the values passed to helm."""
    rendered = subprocess.run(
        [
            "helm",
            "template",
            "trust-release",
            str(CHART_DIR),
            "--set",
            "flClient.kitHostPath=/opt/flip/fl-kit",
            "--show-only",
            "templates/xnat-init-job.yaml",
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert rendered.returncode == 0, rendered.stderr
    (job,) = [doc for doc in yaml.safe_load_all(rendered.stdout) if doc]
    (container,) = [c for c in job["spec"]["template"]["spec"]["initContainers"] if c["name"] == "configure-xnat-web"]
    return {entry["name"]: entry["value"] for entry in container["env"] if "value" in entry}


def test_a_single_pacs_chart_renders_as_before_and_declares_no_other():
    env = _init_env()

    assert {name: env[name] for name in SINGLE_PACS_ENV} == SINGLE_PACS_ENV
    assert json.loads(env["PACS_ADDITIONAL"]) == []


def test_a_values_file_with_more_pacs_reaches_the_init_job_as_json(tmp_path):
    values = tmp_path / "values-two-pacs.yaml"
    values.write_text(yaml.safe_dump({"pacs": {"additional": TWO_MORE_PACS}}))

    env = _init_env("-f", str(values))

    assert json.loads(env["PACS_ADDITIONAL"]) == TWO_MORE_PACS
    assert {name: env[name] for name in SINGLE_PACS_ENV} == SINGLE_PACS_ENV, "the default PACS changed"


def test_a_null_list_renders_as_an_empty_one():
    """``additional:`` left bare in a values file is null; the script takes a list."""
    assert json.loads(_init_env("--set", "pacs.additional=null")["PACS_ADDITIONAL"]) == []
