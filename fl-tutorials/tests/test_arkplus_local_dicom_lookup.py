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

"""In the simulator, an Ark+ study's images are the DICOMs in its own folder, ``<images_dir>/<accession_id>/``.

Any wider match would give another study's images this row's labels.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from arkplus_sim_cap_contract import load_app

ARKPLUS_APPS = [
    "nvflare_arkplus_fine_tuning",
    "nvflare_arkplus_baseline_evaluation",
    "nvflare_arkplus_multimodel_evaluation",
]


@pytest.mark.parametrize("app_id", ARKPLUS_APPS)
def test_a_study_reads_only_its_own_folder(app_id: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_utils = load_app(app_id)
    monkeypatch.setattr(data_utils, "_is_local_dev", lambda: True)
    for accession_id in ("ACC10", "ACC2"):
        (tmp_path / accession_id).mkdir()
        (tmp_path / accession_id / f"{accession_id}.dcm").write_bytes(b"")

    assert data_utils._dicoms_for_accession("ACC10", images_dir=str(tmp_path)) == [tmp_path / "ACC10" / "ACC10.dcm"]
    assert data_utils._dicoms_for_accession("ACC1", images_dir=str(tmp_path)) == []
