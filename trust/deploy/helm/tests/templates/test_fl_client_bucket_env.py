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

"""The fl-client gets no UPLOADED_FEDERATED_DATA_BUCKET: the bucket is flip-api's alone.

A job uploads its results through URLs flip-api presigns, so no FL image reads the variable
(trust/AGENTS.md). A site's stored Helm values may still hold ``uploadedFederatedDataBucket``:
the schema leaves the top level open, so the chart still renders, and the value reaches no pod.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parents[2]
BUCKET_ENV = "UPLOADED_FEDERATED_DATA_BUCKET"


def _fl_client_env(*extra: str) -> str:
    out = subprocess.run(
        [
            "helm",
            "template",
            "t",
            str(CHART_DIR),
            "--set",
            "flClient.enabled=true",
            "--set",
            "flClient.kitHostPath=/opt/flip/fl-kit",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "HELM_NAMESPACE": "flip-trust"},
    )
    return out.stdout


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize("backend", ["nvflare", "flower"])
@pytest.mark.parametrize("stored", [(), ("--set", "uploadedFederatedDataBucket=s3://example-bucket")])
def test_fl_client_has_no_bucket_env(backend, stored):
    assert BUCKET_ENV not in _fl_client_env("--set", f"flBackend={backend}", *stored)
