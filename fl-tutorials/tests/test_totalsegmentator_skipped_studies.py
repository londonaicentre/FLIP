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

"""The TotalSegmentator inference app reports the studies it left out (FLIP#1945, FLIP#2365).

A study whose DICOM the trust's XNAT has not converted yet has no ``input_*.nii.gz``, and one imaging-api holds
no images for answers 404. The app skips both and runs the rest, so a job started too early finishes on part of
the cohort. ``studies_skipped`` in the result is what shows that to the researcher. Any other fetch error is about
the trust, not the study, so it stops the run, as too few fetched studies do.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest
import requests
from flip.exceptions import TooFewStudiesError
from tutorial_apps import TUTORIALS_ROOT, load_module

APP_DIR = TUTORIALS_ROOT / "nvflare/image_inference/totalsegmentator_inference/app_files"
MODULE_NAME = "totalsegmentator_inference_under_test"


@pytest.fixture
def app():
    try:
        yield load_module(MODULE_NAME, APP_DIR / "inference.py")
    finally:
        sys.modules.pop(MODULE_NAME, None)


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} from imaging-api", response=response)


class FakeFlip:
    """Answers ``get_by_accession_number`` from a map of accession to folder, as imaging-api does: a 404 for an
    unknown accession, and ``status`` for every accession when one is given."""

    def __init__(self, folders: dict[str, Path], status: int | None = None) -> None:
        self.folders = folders
        self.status = status

    def get_by_accession_number(self, project_id: str, accession_id: str, resource_type=None) -> Path:
        if self.status:
            raise _http_error(self.status)
        if accession_id not in self.folders:
            raise _http_error(404)
        return self.folders[accession_id]


def _cohort(*accessions: str) -> pd.DataFrame:
    return pd.DataFrame({"accession_id": list(accessions)})


def _converted(folder: Path) -> Path:
    files = folder / "scans" / "1-CT" / "resources" / "NIFTI" / "files"
    files.mkdir(parents=True)
    (files / "input_000000_1.nii.gz").touch()
    return folder


def test_a_study_with_no_converted_image_is_counted_and_the_rest_are_found(app, tmp_path, caplog) -> None:
    empty = tmp_path / "ACC2"
    empty.mkdir()
    flip = FakeFlip({"ACC1": _converted(tmp_path / "ACC1"), "ACC2": empty})

    with caplog.at_level(logging.WARNING):
        images, skipped = app.find_images(flip, _cohort("ACC1", "ACC2", "ACC3"), "project", {})

    assert [item["accession_id"] for item in images] == ["ACC1"]
    assert skipped == 2
    warned = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert any("ACC2" in message and "no input_" in message for message in warned)
    assert any("ACC3" in message and "404" in message for message in warned)
    assert any("1 of 3 studies have no converted image" in message for message in warned)


def test_a_fully_converted_cohort_skips_nothing(app, tmp_path) -> None:
    flip = FakeFlip({"ACC1": _converted(tmp_path / "ACC1"), "ACC2": _converted(tmp_path / "ACC2")})

    images, skipped = app.find_images(flip, _cohort("ACC1", "ACC2"), "project", {})

    assert len(images) == 2
    assert skipped == 0


def test_a_cohort_with_no_converted_image_at_all_still_fails(app, tmp_path) -> None:
    (tmp_path / "ACC1").mkdir()
    (tmp_path / "ACC2").mkdir()
    flip = FakeFlip({"ACC1": tmp_path / "ACC1", "ACC2": tmp_path / "ACC2"})

    with pytest.raises(RuntimeError, match="No input_"):
        app.find_images(flip, _cohort("ACC1", "ACC2"), "project", {})


@pytest.mark.parametrize("status", [401, 503])
def test_a_fetch_error_other_than_404_stops_the_run(app, tmp_path, status) -> None:
    flip = FakeFlip({"ACC1": _converted(tmp_path / "ACC1")}, status=status)

    with pytest.raises(requests.HTTPError, match=str(status)):
        app.find_images(flip, _cohort("ACC1", "ACC2"), "project", {})


def test_too_few_fetched_studies_stop_the_run_unless_the_config_lowers_the_floor(app, tmp_path) -> None:
    flip = FakeFlip({"ACC1": _converted(tmp_path / "ACC1")})
    cohort = _cohort("ACC1", "ACC2", "ACC3")

    with pytest.raises(TooFewStudiesError, match="Only 1 of 3 studies"):
        app.find_images(flip, cohort, "project", {})

    images, skipped = app.find_images(flip, cohort, "project", {"MIN_FETCHED_FRACTION": 0.3})
    assert len(images) == 1
    assert skipped == 2


def test_the_result_carries_the_skipped_count(app, tmp_path, monkeypatch) -> None:
    mask = nib.Nifti1Image(np.ones((2, 2, 2), dtype=np.uint8), np.eye(4))
    monkeypatch.setattr(app, "predict", lambda image_path, options: mask)
    monkeypatch.setattr(app, "save_mask", lambda *args: True)
    images = [{"accession_id": "ACC1", "image": tmp_path / "input_000000_1.nii.gz"}]

    metrics = app.infer(flip=None, project_id="project", images=images, config={}, skipped=3)

    assert metrics == {
        "studies_predicted": 1.0,
        "studies_failed": 0.0,
        "studies_skipped": 3.0,
        "masks_saved": 1.0,
        "masks_empty": 0.0,
    }


class CountingFlip(FakeFlip):
    """A FakeFlip that counts the fetches."""

    def __init__(self, folders: dict[str, Path]) -> None:
        super().__init__(folders)
        self.fetches = 0

    def get_by_accession_number(self, project_id: str, accession_id: str, resource_type=None) -> Path:
        self.fetches += 1
        return super().get_by_accession_number(project_id, accession_id, resource_type)


def test_a_study_named_on_several_rows_is_fetched_and_predicted_once(app, tmp_path, caplog) -> None:
    # One row per series, as FLIP's OMOP image_occurrence gives it, plus a row with no study.
    study = _converted(tmp_path / "ACC1")
    for series in (2, 3):
        (study / "scans" / "1-CT" / "resources" / "NIFTI" / "files" / f"input_000000_{series}.nii.gz").touch()
    empty = tmp_path / "ACC2"
    empty.mkdir()
    flip = CountingFlip({"ACC1": study, "ACC2": empty})

    with caplog.at_level(logging.WARNING):
        images, skipped = app.find_images(flip, _cohort("ACC1", "ACC1", "ACC1", "ACC2", None), "project", {})

    assert flip.fetches == 2
    assert len(images) == 3
    assert len({item["image"] for item in images}) == 3
    assert skipped == 1
    warned = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert any("1 of 2 studies have no converted image" in message for message in warned)
    assert any("Passed over 1 cohort rows that have no accession id" in message for message in warned)


def test_the_error_for_no_converted_image_counts_studies_not_rows(app, tmp_path) -> None:
    (tmp_path / "ACC1").mkdir()
    flip = FakeFlip({"ACC1": tmp_path / "ACC1"})

    with pytest.raises(RuntimeError, match="across 1 studies"):
        app.find_images(flip, _cohort("ACC1", "ACC1", "ACC1"), "project", {})
