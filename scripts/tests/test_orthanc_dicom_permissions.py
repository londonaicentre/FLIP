#!/usr/bin/env python3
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
"""Orthanc grants XNAT's AE title only what XNAT uses, and no unknown AE may store (FLIP-SR-102).

A caller that named itself FLIP_XNAT read the whole PACS mirror and fetched images by C-GET. XNAT only
queries and retrieves by C-MOVE (which delivers to XNAT's own host), so the XNAT modality refuses C-GET and
C-STORE, and the image refuses C-STORE from an AE it does not know. The Helm chart and the Snowflake specs
carry the same modality; their own test trees check it. Run as a script (stdlib only).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
COMPOSES = [REPO / "trust" / "deploy" / "compose" / f"compose_trust.{env}.yml" for env in ("prod", "development")]
DOCKERFILE = REPO / "trust" / "orthanc" / "Dockerfile"


def modalities(path: Path) -> dict:
    """The ORTHANC__DICOM_MODALITIES block of a compose file, with ${...} references read as strings."""
    m = re.search(r"ORTHANC__DICOM_MODALITIES: \|\n\s+(\{.*\})\s*$", path.read_text(), re.M)
    if not m:
        raise ValueError(f"{path.name}: no ORTHANC__DICOM_MODALITIES block")
    return json.loads(re.sub(r"\$\{[^}]*\}", "X", m.group(1)))


def main() -> int:
    failures: list[str] = []
    try:
        for path in COMPOSES:
            xnat = modalities(path).get("XNAT", {})
            if xnat.get("AllowGet") is not False or xnat.get("AllowStore") is not False:
                failures.append(f"{path.name}: the XNAT modality must set AllowGet and AllowStore to false: {xnat}")
            if xnat.get("Host") != "xnat-web":
                failures.append(f"{path.name}: the XNAT modality must name xnat-web: {xnat}")
    except ValueError as exc:
        failures.append(str(exc))
    if not re.search(r"^ENV ORTHANC__DICOM_ALWAYS_ALLOW_STORE=false$", DOCKERFILE.read_text(), re.M):
        failures.append("trust/orthanc/Dockerfile must set ORTHANC__DICOM_ALWAYS_ALLOW_STORE=false")
    if failures:
        print("❌ Orthanc DICOM permission guards failed:\n")
        for f in failures:
            print(f"  - {f}\n")
        return 1
    print("✅ Orthanc DICOM permission guards passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
