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

"""Chest-X-ray data loading and label extraction for FLIP."""

import json
from collections.abc import Sequence
from logging import INFO, WARNING
from pathlib import Path

import pydicom
import torch
from flip import FLIP
from flip.constants import ResourceType
from flip.flower.identity import SPLIT_NAMES, accession_key, cohort_splits
from flip.studies import StudyFetcher
from flwr.common import Context, log
from pandas import Series
from pydantic import BaseModel

SEED = 42


class Lesion(BaseModel):
    id: int
    lesion: str


class LesionDict(BaseModel):
    items: Sequence[Lesion]

    def contains(self, element_value: str) -> bool:
        """Return True if any lesion has this name."""
        return any(item.lesion == element_value for item in self.items)

    def get_lesion_list(self) -> list[str]:
        """Return all lesion names in declaration order."""
        return [item.lesion for item in self.items]


def get_labels_from_radiology_row(
    radiology_row: Series,
    lesions: LesionDict,
    value_to_numerical: dict,
    normal_label: str = "Lungs in normal arrangement",
) -> dict:
    """Convert a dataframe row into a {lesion_name: 0/1/-1} label dict.

    Args:
        radiology_row (Series): One row from the FLIP cohort dataframe.
        lesions (LesionDict): The lesions to score.
        value_to_numerical (dict): Maps {0: "No", 1: "Yes"} (or whatever string
            values appear in the dataframe) so we can recover the binary label.
        normal_label (str): When this column is "Yes", every lesion is forced
            to negative regardless of its own column.

    Returns:
        dict: ``{lesion_name: 0|1|-1}``. -1 marks unknown / not annotated;
        the BCE loss masks these out.
    """
    yes_str, no_str = value_to_numerical[1], value_to_numerical[0]
    columns = radiology_row.keys()
    override_negative = normal_label in columns and radiology_row[normal_label] == yes_str
    binary = {yes_str: 1, no_str: 0}

    out_dict = {}
    for lesion in lesions.items:
        if override_negative:
            out_dict[lesion.lesion] = 0
        elif lesion.lesion in columns:
            out_dict[lesion.lesion] = binary.get(radiology_row[lesion.lesion], -1)
    return out_dict


def get_lesion_label(in_batch: dict, lesions: LesionDict) -> torch.Tensor:
    """Stack per-lesion label scalars into a [batch_size, n_lesions] tensor."""
    out_tensor = [in_batch[les.lesion] for les in sorted(lesions.items, key=lambda x: x.id)]
    return torch.stack(out_tensor, dim=1).float()


class FLIP_BASE:
    """Wraps FLIP cohort + image fetching for chest-X-ray training.

    Mirrors the spleen tutorial's FLIP_BASE shape so the base server_app and
    the per-tutorial client_app stay symmetric across tutorials.
    """

    def __init__(self) -> None:
        self.project_id: str = ""
        self.query: str = ""
        self.dataframe = None
        self.flip = FLIP()
        # MIN_FETCHED_FRACTION in app/config.json, if set, overrides flip.studies' default floor.
        config = json.loads((Path(__file__).parent / "config.json").read_text())
        self.min_fetched_fraction = config.get("MIN_FETCHED_FRACTION")
        self.fetcher: StudyFetcher | None = None
        # The ClientApp's Context, set by client_app: cohort_splits keeps the run's split in its state.
        self.context: Context | None = None

    def fetch_dataframe(self) -> None:
        """Populate ``self.dataframe`` from the FLIP cohort query.

        Reads ``self.project_id`` and ``self.query`` set by the caller (mirrors
        the spleen tutorial's call shape).
        """
        log(INFO, f"Fetching FLIP dataframe project_id={self.project_id} query={self.query}")
        self.dataframe = self.flip.get_dataframe(project_id=self.project_id, query=self.query)
        log(INFO, f"FLIP dataframe has {len(self.dataframe)} rows.")

    def get_image_and_label_list(
        self,
        lesions: LesionDict,
        value_to_numerical: dict,
        normal_key: str,
        val_split: float,
        test_split: float,
        is_test: bool = False,
    ):
        """Return train/val (or test) datalists of {"image": dcm_path, **labels}.

        Walks the FLIP-supplied cohort dataframe, pulls each accession's DICOM
        files, and pairs every readable .dcm with the row's lesion labels.

        Every accession's split is fixed before anything is fetched, by patient, and kept for the
        run (``flip.flower.identity.cohort_splits``); an accession that cannot be used is dropped
        from its own split. Splitting the items that survived the fetch would let one skipped study
        move other cases, and a test case could be trained on (FLIP#1407).

        Args:
            lesions (LesionDict): Active lesions to score.
            value_to_numerical (dict): {0: "No", 1: "Yes"} mapping for the
                dataframe's string-valued columns.
            normal_key (str): Column name that, when "Yes", forces all lesions
                negative for that row.
            val_split (float): Validation fraction (0–1).
            test_split (float): Test fraction (0–1).
            is_test (bool): Return only the test split when True; otherwise
                return ``(train_datalist, val_datalist)``.

        Returns:
            list | tuple[list, list]: Either the test datalist or a
            ``(train, val)`` pair, depending on ``is_test``.
        """
        if self.dataframe is None:
            raise RuntimeError("FLIP_BASE.dataframe not populated; call flip.get_dataframe first.")

        if self.context is None:
            log(WARNING, "No ClientApp Context on this loader: the split is made afresh on every call, not kept.")
        split_of = cohort_splits(self.dataframe, val_split, test_split, seed=SEED, context=self.context)
        datalists: dict[str, list[dict]] = {name: [] for name in SPLIT_NAMES}
        usable: set[str] = set()
        self.fetcher = StudyFetcher(self.flip, self.project_id, [ResourceType.DICOM], self.min_fetched_fraction)
        # Row by row, not study by study: each row carries its own labels. A study on several rows is
        # loaded once per row, so its images repeat in its split (the README says so).
        for _, row in self.dataframe.iterrows():
            accession_id = row["accession_id"]
            pathology_dict = get_labels_from_radiology_row(row, lesions, value_to_numerical, normal_key)

            accession_folder_path = self.fetcher.fetch(accession_id)
            if accession_folder_path is None:
                continue

            all_images = list(accession_folder_path.rglob("*.dcm"))

            for img in all_images:
                try:
                    _ = pydicom.dcmread(str(img), stop_before_pixels=True)
                except Exception as e:
                    log(INFO, f"Problem loading header of base image {str(img)}: {e}")
                    continue

                item_ = {"image": str(img)}
                item_.update(pathology_dict)
                datalists[split_of[accession_key(accession_id)]].append(item_)
                usable.add(accession_key(accession_id))

        self.fetcher.check()
        skipped = {
            name: sum(1 for accession, split in split_of.items() if split == name and accession not in usable)
            for name in SPLIT_NAMES
        }
        train_datalist, val_datalist, test_datalist = (datalists[name] for name in SPLIT_NAMES)
        log(INFO, "Dataset ready: %d image/label pairs", sum(len(items) for items in datalists.values()))
        log(
            INFO,
            f"Split: {len(train_datalist)} train, {len(val_datalist)} val, {len(test_datalist)} test; "
            "skipped accessions: " + ", ".join(f"{name}={skipped[name]}" for name in SPLIT_NAMES) + ".",
        )

        if is_test:
            return test_datalist
        return train_datalist, val_datalist
