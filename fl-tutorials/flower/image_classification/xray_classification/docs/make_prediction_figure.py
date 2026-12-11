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


"""Draw the README figure: chest radiographs with their reference finding and what a trained model predicts.

Run in this tutorial's folder with the weights a simulator run stored (``best_FL_global_model.pt``):

    make prediction-figure WEIGHTS=<best_FL_global_model.pt>

The Makefile names the radiographs the figure shows. The script also scores the weights on the test split of
every simulated site, which it works out as the app does (``partition_cohort``, then ``cohort_splits`` with
``config.json``'s fractions), and prints the counts the README's "Expected performance" quotes.

Each reference finding is read from the cohort dataframe by the app's own ``get_labels_from_radiology_row``,
so a panel cannot carry a label the app would not train on; an accession the dataframe does not hold, one on
several rows, one with an unknown label, or one without exactly one DICOM file stops the script. Each
radiograph goes through the app's own validation transforms, and the figure shows the image those transforms
produce: what the model was given, at the size it was given it. The model has one output per finding in
``config.json``'s ``LESIONS``, in that order; the figure prints the sigmoid of each, and the test-split
counts call a finding present at 0.5 or more.
"""

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import torch  # noqa: E402

# The NVFLARE twin's docs/ is a symlink to this folder. resolve() follows it, so the script always finds the
# Flower tutorial and its app/ package (NVFLARE has app_files/, no app/) whichever path ran it.
TUTORIAL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUTORIAL_DIR))

from flip.flower.identity import cohort_splits, partition_cohort  # noqa: E402

from app.data_loading import SEED, Lesion, LesionDict, get_labels_from_radiology_row  # noqa: E402
from app.models import get_model  # noqa: E402
from app.transforms import get_xray_transforms  # noqa: E402

COLUMNS = 3
NEITHER = "Neither"
THRESHOLD = 0.5
CONFIG = json.loads((TUTORIAL_DIR / "app" / "config.json").read_text())


class Case(NamedTuple):
    """One radiograph: its accession, its DICOM file, and whether each finding is present in it."""

    accession: str
    path: Path
    present: dict[str, bool]

    @property
    def finding(self) -> str:
        """The findings present, in words."""
        return " and ".join(name for name, there in self.present.items() if there) or NEITHER


def findings() -> LesionDict:
    """The findings the model scores, in the order of its outputs."""
    by_id = {int(key): name for key, name in CONFIG["LESIONS"].items()}
    return LesionDict(items=[Lesion(id=key, lesion=name) for key, name in sorted(by_id.items()) if key >= 0])


def case_of(rows: pd.DataFrame, images_dir: Path, accession: str) -> Case:
    """The accession's radiograph and reference labels, or a stop if the app could not have trained on it."""
    if accession not in rows.index:
        raise SystemExit(f"{accession} is not in the cohort dataframe")
    row = rows.loc[accession]
    if isinstance(row, pd.DataFrame):
        raise SystemExit(f"{accession} is on several rows of the cohort dataframe: which labels are its reference?")
    value_to_numerical = {int(key): value for key, value in CONFIG["value_to_numerical"].items()}
    labels = get_labels_from_radiology_row(row, findings(), value_to_numerical, CONFIG["LESIONS"]["-1"])
    names = findings().get_lesion_list()
    unknown = [name for name in names if labels.get(name, -1) not in (0, 1)]
    if unknown:
        raise SystemExit(f"{accession} has no known label for {', '.join(unknown)}")
    files = sorted((images_dir / accession).rglob("*.dcm"))
    if len(files) != 1:
        raise SystemExit(f"{accession} has {len(files)} DICOM files under {images_dir}, not one")
    return Case(accession, files[0], {name: labels[name] == 1 for name in names})


def test_split(dataframe: pd.DataFrame, sites: int) -> list[str]:
    """The accessions in the test split of every simulated site, as the app splits them."""
    accessions = []
    for site in range(sites):
        context = SimpleNamespace(node_config={"partition-id": site, "num-partitions": sites})
        cohort = partition_cohort(dataframe, context)
        if sites > 1 and len(cohort) == len(dataframe):
            raise SystemExit("The cohort was not partitioned: run with LOCAL_DEV=true, as the simulator does")
        split_of = cohort_splits(cohort, float(CONFIG["VAL_SPLIT"]), float(CONFIG["TEST_SPLIT"]), seed=SEED)
        accessions += sorted(accession for accession, split in split_of.items() if split == "test")
    return accessions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--dataframe", type=Path, required=True, help="the cohort dataframe (DEV_DATAFRAME)")
    parser.add_argument("--images-dir", type=Path, required=True, help="one folder per accession (DEV_IMAGES_DIR)")
    parser.add_argument("--accession", action="append", required=True, help="one per panel, in panel order")
    parser.add_argument("--sites", type=int, default=0, help="simulated sites whose test splits to score; 0 for none")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "radiographs_and_predictions.png")
    args = parser.parse_args()

    dataframe = pd.read_csv(args.dataframe, dtype=str, keep_default_na=False)
    rows = dataframe.set_index("accession_id")
    names = findings().get_lesion_list()
    model = get_model()
    model.load_state_dict(torch.load(args.weights, weights_only=True, map_location="cpu"))
    model.eval()
    transforms = get_xray_transforms(is_validation=True)

    def scores_of(case: Case) -> tuple[torch.Tensor, dict[str, float]]:
        image = transforms({"image": str(case.path)})["image"]
        with torch.no_grad():
            return image, dict(zip(names, torch.sigmoid(model(image.unsqueeze(0)))[0].tolist()))

    if args.sites:
        tested = [case_of(rows, args.images_dir, accession) for accession in test_split(dataframe, args.sites)]
        called = [{name: score >= THRESHOLD for name, score in scores_of(case)[1].items()} for case in tested]
        for name in names:
            positives = sum(case.present[name] for case in tested)
            found = sum(case.present[name] and call[name] for case, call in zip(tested, called))
            false = sum(call[name] and not case.present[name] for case, call in zip(tested, called))
            print(f"{name}: {found} of {positives} found, {false} false positive(s)")
        right = sum(case.present == call for case, call in zip(tested, called))
        print(f"{len(tested)} test radiographs over {args.sites} sites: {right} right on every finding")

    cases = [case_of(rows, args.images_dir, accession) for accession in args.accession]
    count = -(-len(cases) // COLUMNS)
    figure, axes = plt.subplots(count, COLUMNS, figsize=(3.5 * COLUMNS, 3.95 * count), dpi=110, squeeze=False)
    for axis in axes.flat:
        axis.axis("off")
    for axis, case in zip(axes.flat, cases):
        image, scores = scores_of(case)
        predicted = ", ".join(f"{name.lower()} {score:.2f}" for name, score in scores.items())
        axis.imshow(image[0].numpy(), cmap="gray", vmin=0, vmax=1)
        axis.set_title(f"Reference: {case.finding.lower()}\nModel: {predicted}", fontsize=10)
        print(f"{case.accession}: reference {case.finding}, model {predicted}")
    figure.tight_layout()
    figure.savefig(args.output, facecolor="white")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
