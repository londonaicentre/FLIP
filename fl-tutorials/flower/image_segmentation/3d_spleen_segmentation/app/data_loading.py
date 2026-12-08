# Copyright (c) 2026 Flower Labs GmbH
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

"""Spleen Segmentation: Data loading and transform functions (training-only)."""

import json
from logging import INFO, WARNING
from pathlib import Path

import nibabel as nib
from flip import FLIP
from flip.constants import ResourceType
from flip.flower.identity import SPLIT_NAMES, accession_key, cohort_splits
from flip.studies import StudyFetcher
from flwr.common import Context, log
from tqdm import tqdm

SEED = 42


class FLIP_BASE:
    def __init__(self):
        self.project_id = ""
        self.query = ""
        self.dataframe = None

        # --- Core FLIP object ---
        self.flip = FLIP()
        # MIN_FETCHED_FRACTION in app/config.json, if set, overrides flip.studies' default floor.
        config = json.loads((Path(__file__).parent / "config.json").read_text())
        self.min_fetched_fraction = config.get("MIN_FETCHED_FRACTION")
        self.fetcher: StudyFetcher | None = None
        # The ClientApp's Context, set by client_app: cohort_splits keeps the run's split in its state.
        self.context: Context | None = None

    def get_image_and_label_list(self, _val_split: float, _test_split: float, is_test: bool = False):
        """
        Returns train, val, and test lists of dicts.

        Each dict contains the path to an image and its corresponding label.

        Every accession's split is fixed before anything is fetched, by patient, and kept for the
        run (``flip.flower.identity.cohort_splits``); an accession that cannot be used is dropped
        from its own split. Splitting the items that survived the fetch would let one skipped study
        move other cases, and a test case could be trained on (FLIP#1407).

        Args:
            _val_split (float): Fraction of the dataset to use for validation.
            _test_split (float): Fraction of the dataset to use for testing.
            is_test (bool): If True, only return the test set. Otherwise, return train and val sets.

        Returns:
            If is_test is True:
                test_datalist (list): List of dicts containing image and label paths for the test set.
            If is_test is False:
                train_datalist (list): List of dicts containing image and label paths for the training set.
                val_datalist (list): List of dicts containing image and label paths for the validation set.
        """

        if self.context is None:
            log(WARNING, "No ClientApp Context on this loader: the split is made afresh on every call, not kept.")
        split_of = cohort_splits(self.dataframe, _val_split, _test_split, seed=SEED, context=self.context)
        datalists: dict[str, list[dict[str, str]]] = {name: [] for name in SPLIT_NAMES}
        usable: set[str] = set()
        self.fetcher = StudyFetcher(self.flip, self.project_id, [ResourceType.NIFTI], self.min_fetched_fraction)
        images_found = 0
        # loop over each accession id of the cohort, once: a study named on several rows is one case
        for accession_id in tqdm(self.dataframe["accession_id"].unique(), desc="Preparing dataset", unit="accession"):
            accession_folder_path = self.fetcher.fetch(accession_id)
            if accession_folder_path is None:
                continue

            log(INFO, str(accession_folder_path))

            # get all images in the accession folder that match the pattern "input_*.nii.gz"
            all_images = list(accession_folder_path.rglob("input_*.nii.gz"))
            images_found += len(all_images)

            for img in all_images:
                # for each image, find the corresponding segmentation mask
                seg = str(img).replace("/input_", "/label_")

                if not Path(seg).exists():
                    log(INFO, "⚠️ No matching segmentation for %s", img.name)
                    continue

                try:
                    img_header = nib.load(str(img))
                    seg_header = nib.load(seg)
                except nib.filebasedimages.ImageFileError as err:
                    log(INFO, "⚠️ Invalid image pair for %s: %s", img.name, err)
                    continue

                # Some QC checks to ensure the image and segmentation are valid and match
                # check is 3D and at least 128x128x128 in size and seg is the same shape as the image
                if len(img_header.shape) != 3:
                    log(INFO, "⚠️ Skipping non-3D image %s", img.name)
                    continue

                if img_header.shape != seg_header.shape:
                    log(
                        INFO,
                        "⚠️ Shape mismatch for %s: image=%s label=%s",
                        img.name,
                        img_header.shape,
                        seg_header.shape,
                    )
                    continue

                datalists[split_of[accession_key(accession_id)]].append({"image": str(img), "label": seg})
                usable.add(accession_key(accession_id))

        self.fetcher.check()
        skipped = {
            name: sum(1 for accession, split in split_of.items() if split == name and accession not in usable)
            for name in SPLIT_NAMES
        }
        log(
            INFO,
            "Dataset ready: %d image/label pairs (%s); skipped accessions: %s",
            sum(len(pairs) for pairs in datalists.values()),
            ", ".join(f"{name}={len(datalists[name])}" for name in SPLIT_NAMES),
            ", ".join(f"{name}={skipped[name]}" for name in SPLIT_NAMES),
        )

        # Fail here rather than letting an empty dataset surface downstream as torch's opaque
        # "num_samples should be a positive integer value, but got num_samples=0".
        if not usable:
            raise RuntimeError(
                f"No image/label pairs found: {images_found} input_*.nii.gz image(s) across "
                f"{self.dataframe['accession_id'].nunique()} accession(s), none with a matching label_*.nii.gz. "
                "Supervised training needs a label beside each image in XNAT — was the data-enrichment step "
                "run, and did it run after DICOM-to-NIfTI conversion? See the Data Enrichment user guide."
            )

        if is_test:
            return datalists["test"]

        return datalists["train"], datalists["val"]
