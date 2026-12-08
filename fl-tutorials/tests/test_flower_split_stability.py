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

"""Pin that a Flower image tutorial's train / val / test split holds for the whole run (FLIP#1407).

Each of these loaders is called again on every ``train()`` round and once more by ``evaluate()``.
Splitting the cases that *survive* the fetch lets an accession that is skipped in one call and not the
next move other cases between splits: a test case can be trained on, then scored as unseen. So does
splitting afresh a cohort that shrank between two calls, as it does when a patient opts out. Each
loader therefore takes its split from ``flip.flower.identity.cohort_splits``: per patient, before
anything is fetched, and kept in the ClientApp's ``context.state`` for the run. These tests hold every
loader to that.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import nibabel as nib
import numpy as np
import pandas as pd
import pytest
import requests
from tutorial_apps import TUTORIALS_ROOT, app_package

ACCESSIONS = [f"acc{index:02d}" for index in range(20)]
# Two studies per patient: a split is of patients, and both studies must land in it.
PATIENT_OF = {accession: index // 2 for index, accession in enumerate(ACCESSIONS)}
PATIENTS = len(set(PATIENT_OF.values()))
VAL_SPLIT = 0.2
TEST_SPLIT = 0.3


def _write_nifti(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros((2, 2, 2), dtype=np.uint8), np.eye(4)), str(path))


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


def _spleen_accession(folder: Path) -> None:
    _write_nifti(folder / "input_1.nii.gz")
    _write_nifti(folder / "label_1.nii.gz")


def _prostate_accession(folder: Path) -> None:
    for prefix in ("input", "label", "zonal"):
        _touch(folder / f"{prefix}_1.nii.gz")


def _xray_accession(folder: Path) -> None:
    # Two images per study: both must land in the study's split.
    _touch(folder / "a.dcm")
    _touch(folder / "b.dcm")


def _spleen_lists(flip_base: Any, _module: ModuleType, is_test: bool) -> Any:
    return flip_base.get_image_and_label_list(_val_split=VAL_SPLIT, _test_split=TEST_SPLIT, is_test=is_test)


def _prostate_lists(flip_base: Any, _module: ModuleType, is_test: bool) -> Any:
    return flip_base.get_case_list("t2w", VAL_SPLIT, TEST_SPLIT, is_test=is_test)


def _xray_lists(flip_base: Any, module: ModuleType, is_test: bool) -> Any:
    lesions = module.LesionDict(items=[module.Lesion(id=0, lesion="Effusion")])
    return flip_base.get_image_and_label_list(
        lesions, {1: "Yes", 0: "No"}, "Normal", val_split=VAL_SPLIT, test_split=TEST_SPLIT, is_test=is_test
    )


@dataclass(frozen=True)
class Loader:
    """One tutorial's loader: where it lives, what a pulled accession looks like, how to call it."""

    tutorial: str
    make_accession: Callable[[Path], None]
    lists: Callable[[Any, ModuleType, bool], Any]
    image_key: str = "image"
    images_per_accession: int = 1


LOADERS = [
    Loader("image_segmentation/3d_spleen_segmentation", _spleen_accession, _spleen_lists),
    Loader("image_segmentation/3d_prostate_segmentation", _prostate_accession, _prostate_lists),
    Loader("image_classification/xray_classification", _xray_accession, _xray_lists, images_per_accession=2),
]


class Site:
    """One site's run: a pulled cohort on disk, the run's Context, and a switch to make a fetch 404."""

    def __init__(self, loader: Loader, module: ModuleType, root: Path) -> None:
        self.loader = loader
        self.module = module
        self.root = root
        self.failing: set[str] = set()
        self.log = MagicMock()
        module.log = self.log
        if hasattr(module, "pydicom"):
            module.pydicom = MagicMock()  # the header read; a touched file is not a DICOM
        for accession in ACCESSIONS:
            loader.make_accession(root / accession)
        self.cohort = pd.DataFrame(
            {"accession_id": ACCESSIONS, "person_id": [PATIENT_OF[a] for a in ACCESSIONS], "Effusion": "Yes"}
        )
        # One Context for the whole run: Flower hands every round and evaluate() the same state.
        self.context = SimpleNamespace(state={})

    def _fetch(self, _project: str, accession: str, **_kwargs: Any) -> Path:
        if accession in self.failing:
            # imaging-api's 404 is the one failure a loader skips a study for (flip.studies.StudyFetcher).
            response = requests.Response()
            response.status_code = 404
            raise requests.HTTPError("404 from imaging-api", response=response)
        return self.root / accession

    def flip_base(self) -> Any:
        """A fresh loader over the cohort as it stands, as client_app builds one per message."""
        flip_base = self.module.FLIP_BASE()
        flip_base.context = self.context
        flip_base.project_id = "proj"
        flip_base.dataframe = self.cohort
        flip_base.flip = MagicMock()
        flip_base.flip.get_by_accession_number.side_effect = self._fetch
        return flip_base

    def _accessions(self, datalist: list[dict]) -> list[str]:
        return [Path(item[self.loader.image_key]).relative_to(self.root).parts[0] for item in datalist]

    def splits(self) -> dict[str, list[str]]:
        """The accession of every item in each split, as train() and then evaluate() would build them."""
        train, val = self.loader.lists(self.flip_base(), self.module, False)
        test = self.loader.lists(self.flip_base(), self.module, True)
        return {"train": self._accessions(train), "val": self._accessions(val), "test": self._accessions(test)}

    def logged(self) -> str:
        lines = []
        for call in self.log.call_args_list:
            _level, message, *args = call.args
            lines.append(message % tuple(args) if args else message)
        return "\n".join(lines)


@pytest.fixture(params=LOADERS, ids=lambda loader: loader.tutorial.rsplit("/", 1)[-1])
def site(request: pytest.FixtureRequest, tmp_path: Path) -> Site:
    loader: Loader = request.param
    with app_package(TUTORIALS_ROOT / "flower" / loader.tutorial):
        yield Site(loader, importlib.import_module("app.data_loading"), tmp_path)


def test_splits_are_disjoint_and_cover_the_cohort(site: Site) -> None:
    splits = site.splits()
    per_accession = site.loader.images_per_accession

    assert len(splits["test"]) == int(TEST_SPLIT * PATIENTS) * 2 * per_accession
    assert len(splits["val"]) == int(VAL_SPLIT * PATIENTS) * 2 * per_accession
    members = {name: set(accessions) for name, accessions in splits.items()}
    assert not members["train"] & members["val"]
    assert not members["train"] & members["test"]
    assert not members["val"] & members["test"]
    assert members["train"] | members["val"] | members["test"] == set(ACCESSIONS)
    patients = {name: {PATIENT_OF[accession] for accession in accessions} for name, accessions in members.items()}
    assert not patients["train"] & patients["val"]
    assert not patients["train"] & patients["test"]
    assert not patients["val"] & patients["test"]


@pytest.mark.parametrize("failing_split", ["train", "val", "test"])
def test_a_failed_fetch_moves_no_other_case(site: Site, failing_split: str) -> None:
    """The regression: the accession fails only on the second call, and nothing else changes split."""
    before = site.splits()
    victim = before[failing_split][0]

    site.failing = {victim}
    after = site.splits()

    for name, accessions in before.items():
        assert after[name] == [accession for accession in accessions if accession != victim]


@pytest.mark.parametrize("leaving_split", ["train", "val", "test"])
def test_a_patient_leaving_the_cohort_moves_no_other_case(site: Site, leaving_split: str) -> None:
    """Each round fetches the cohort again, and an opt-out is gone from it: the rest keep their split.

    Splitting the smaller cohort afresh moves the boundaries with its size, and validation cases land
    in training.
    """
    before = site.splits()

    for victim in before[leaving_split][:3]:
        site.cohort = site.cohort[site.cohort["accession_id"] != victim]
        gone = set(ACCESSIONS) - set(site.cohort["accession_id"])
        after = site.splits()
        for name, accessions in before.items():
            assert after[name] == [accession for accession in accessions if accession not in gone]


def test_an_accession_with_no_usable_item_only_leaves_its_own_split(site: Site) -> None:
    """The fetch succeeds but the folder holds nothing to train on: counted as skipped, nobody moves."""
    before = site.splits()
    victim = before["val"][0]
    for file in (site.root / victim).iterdir():
        file.unlink()
    site.log.reset_mock()

    after = site.splits()

    for name, accessions in before.items():
        assert after[name] == [accession for accession in accessions if accession != victim]
    assert "train=0, val=1, test=0" in site.logged()


def test_a_skipped_accession_is_logged_against_its_split(site: Site) -> None:
    victim = site.splits()["val"][0]
    site.failing = {victim}
    site.log.reset_mock()

    site.loader.lists(site.flip_base(), site.module, False)

    assert "train=0, val=1, test=0" in site.logged()
