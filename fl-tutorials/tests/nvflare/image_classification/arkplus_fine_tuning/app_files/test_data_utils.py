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

"""Tests for ``nvflare/image_classification/arkplus_fine_tuning/app_files/data_utils.py``."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import requests
from arkplus_sim_cap_contract import CLASS_COLUMNS, NORMAL, ArkplusSimCapContract, cohort, load_app
from dicom_phantom import make_phantom, write_dicom
from flip.exceptions import TooFewStudiesError


class TestSimMaxSamples(ArkplusSimCapContract):
    """The simulator-only ``MAX_SAMPLES`` cap (see :mod:`arkplus_sim_cap_contract`)."""

    APP_ID = "nvflare_arkplus_fine_tuning"

    def test_capped_split_keeps_a_positive_per_lesion_in_train_and_val(self) -> None:
        """The default cap (128) still gives the label-aware split a positive of every lesion in val."""
        module = load_app(self.APP_ID)
        cfg = module.load_config()
        lesions = module.get_lesions(cfg)

        capped = module.cap_dataframe(cohort(rows_per_class=300), 128, CLASS_COLUMNS, ["Yes"], seed=42)
        datalist = [
            {
                "image": row["accession_id"],
                **module.get_labels_from_radiology_row(row, lesions, cfg["value_to_numerical"], NORMAL),
            }
            for _, row in capped.iterrows()
        ]
        train, val = module._label_aware_split(datalist, lesions.get_lesion_list(), float(cfg["VAL_SPLIT"]), seed=42)

        assert val, "the capped cohort left the validation split empty"
        for split in (train, val):
            for lesion in lesions.get_lesion_list():
                assert any(item[lesion] == 1 for item in split), f"no {lesion} positive in a split"


class TestUnfetchableStudies:
    """A study imaging-api has no images for is skipped and counted; too few studies stop the run (FLIP#677)."""

    @pytest.fixture
    def deployed(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """The deployed path, on a trust whose imaging-api answers 404 for the accession ids in ``missing``."""
        module = load_app("nvflare_arkplus_fine_tuning")
        full = cohort(rows_per_class=4)
        missing: set[str] = set()

        class _TrustAPI:
            def get_dataframe(self, project_id: str, query: str) -> pd.DataFrame:
                return full

            def get_by_accession_number(self, project_id: str, accession_id: str, resource_type: object) -> Path:
                if accession_id in missing:
                    response = requests.Response()
                    response.status_code = 404
                    raise requests.HTTPError("404 from imaging-api", response=response)
                folder = tmp_path / accession_id
                if not folder.exists():
                    write_dicom(folder / "image.dcm", make_phantom())
                return folder

        monkeypatch.setattr(module, "_is_local_dev", lambda: False)
        monkeypatch.setattr(module, "FLIP", _TrustAPI)
        return module, full, missing

    def test_a_minority_of_missing_studies_is_skipped_and_counted(self, deployed: tuple) -> None:
        module, full, missing = deployed
        missing.update(full["accession_id"].iloc[:3])
        fetcher = module.study_fetcher("p", module.load_config())

        train, val = module.build_datalist(site_name="site-1", project_id="p", query="q", fetcher=fetcher)

        assert len(train) + len(val) == len(full) - 3
        assert fetcher.metrics(training_samples=len(train)) == {
            "STUDIES_FETCHED": len(full) - 3,
            "STUDIES_SKIPPED": 3,
            "TRAINING_SAMPLES": len(train),
        }

    def test_too_many_missing_studies_stop_the_run(self, deployed: tuple) -> None:
        module, full, missing = deployed
        missing.update(full["accession_id"])

        with pytest.raises(TooFewStudiesError, match=f"0 of {len(full)}"):
            module.build_datalist(site_name="site-1", project_id="p", query="q")

    def test_an_error_not_about_one_study_is_raised(self, deployed: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
        module, _, _ = deployed

        class _BrokenTrustAPI(module.FLIP):
            def get_by_accession_number(self, project_id: str, accession_id: str, resource_type: object) -> Path:
                raise requests.ConnectionError("imaging-api down")

        monkeypatch.setattr(module, "FLIP", _BrokenTrustAPI)

        with pytest.raises(requests.ConnectionError):
            module.build_datalist(site_name="site-1", project_id="p", query="q")
