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


"""Draw the README figure: one CT slice, its reference spleen mask, and the mask a trained model predicts.

Run in this tutorial's folder with the weights a run stored (``best_FL_global_model.pt`` in its results):

    make prediction-figure WEIGHTS=<best_FL_global_model.pt>

The Makefile names the scan the figure shows and the scans of the run's test split. The script prints the
Dice of each test scan and their range, median and mean: the numbers the README's "Expected performance"
quotes. It stops on an accession the cohort dataframe does not hold, on one without exactly one
``input_*.nii.gz`` and one ``label_*.nii.gz``, on a label that is not on its image's voxel grid, and on an
empty label.

Each scan goes through the app's own validation transforms and sliding-window inferer, and the figure is
drawn on the volume those transforms produce: it shows what the model was given, at the intensity window
and voxel spacing it was given it. Each Dice is one scan's, over its whole volume.
"""

import argparse
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import nibabel as nib  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import torch  # noqa: E402

# The NVFLARE twin's docs/ is a symlink to this folder. resolve() follows it, so the script always finds the
# Flower tutorial and its app/ package (NVFLARE has app_files/, no app/) whichever path ran it.
TUTORIAL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUTORIAL_DIR))

from app.models import get_model  # noqa: E402
from app.transforms import get_sliding_window_inferer, get_val_transforms  # noqa: E402

REFERENCE_COLOUR = "#22c55e"
PREDICTION_COLOUR = "#f59e0b"


def image_and_label(dataframe: Path, images_dir: Path, accession: str) -> tuple[Path, Path]:
    """The accession's CT and reference mask, checked against the cohort dataframe and against each other."""
    if accession not in set(pd.read_csv(dataframe, dtype=str)["accession_id"]):
        raise SystemExit(f"{accession} is not in {dataframe}")
    images = sorted((images_dir / accession).rglob("input_*.nii.gz"))
    labels = sorted((images_dir / accession).rglob("label_*.nii.gz"))
    if len(images) != 1 or len(labels) != 1:
        raise SystemExit(f"{accession} has {len(images)} input_ and {len(labels)} label_ files, not one of each")
    image, label = nib.load(str(images[0])), nib.load(str(labels[0]))
    if image.shape != label.shape or not np.allclose(image.affine, label.affine, atol=1e-3):
        raise SystemExit(f"{labels[0].name} is not on the voxel grid of {images[0].name}")
    if not np.asanyarray(label.dataobj).any():
        raise SystemExit(f"{labels[0].name} marks no spleen")
    return images[0], labels[0]


def load_model(weights: Path) -> tuple[torch.nn.Module, torch.device]:
    """The app's network with a run's weights, on the GPU when there is one."""
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = get_model()
    model.load_state_dict(torch.load(weights, weights_only=True, map_location="cpu"))
    return model.to(device).eval(), device


def predict(
    model: torch.nn.Module, device: torch.device, image: Path, label: Path
) -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple[float, ...]]:
    """The transformed CT, its reference mask, the predicted mask, and the voxel spacing of all three."""
    case = get_val_transforms()({"image": str(image), "label": str(label)})
    with torch.no_grad():
        logits = get_sliding_window_inferer(device)(case["image"].unsqueeze(0).to(device), model)
    predicted = logits.argmax(dim=1)[0].cpu().numpy().astype(bool)
    spacing = tuple(float(size) for size in case["image"].pixdim)
    return case["image"][0].numpy(), case["label"][0].numpy() > 0, predicted, spacing


def dice(reference: np.ndarray, predicted: np.ndarray) -> float:
    """The Dice of two masks of one scan."""
    return float(2 * (reference & predicted).sum() / max(reference.sum() + predicted.sum(), 1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--dataframe", type=Path, required=True, help="the cohort dataframe (DEV_DATAFRAME)")
    parser.add_argument("--images-dir", type=Path, required=True, help="one folder per accession (DEV_IMAGES_DIR)")
    parser.add_argument("--accession", required=True, help="the scan the figure shows")
    parser.add_argument("--test-accession", action="append", default=[], help="a test scan to score; repeat")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "ct_reference_and_prediction.png")
    args = parser.parse_args()

    model, device = load_model(args.weights)

    scores = {}
    for accession in args.test_accession:
        _, reference, predicted, _ = predict(
            model, device, *image_and_label(args.dataframe, args.images_dir, accession)
        )
        scores[accession] = dice(reference, predicted)
        print(f"{accession}: Dice {scores[accession]:.4f}")
    if scores:
        values = sorted(scores.values())
        print(
            f"{len(values)} test scans: Dice {values[0]:.2f} to {values[-1]:.2f}, "
            f"median {statistics.median(values):.2f}, mean {statistics.fmean(values):.2f}"
        )

    image, label = image_and_label(args.dataframe, args.images_dir, args.accession)
    ct, reference, predicted, spacing = predict(model, device, image, label)
    figure_dice = dice(reference, predicted)

    # The axial slice holding the most spleen. The volume is RAS, so its first axis runs from the patient's
    # left to their right and its second from back to front: turned and mirrored, anterior is up and the
    # patient's left is on the right of the picture, as an axial CT is read.
    slice_index = int(reference.sum(axis=(0, 1)).argmax())

    def axial(volume: np.ndarray) -> np.ndarray:
        return np.rot90(volume[:, :, slice_index])[:, ::-1]

    titles = ("CT (input)", "Reference mask", f"Predicted mask (Dice {figure_dice:.2f} for this scan)")
    overlays = (None, (reference, REFERENCE_COLOUR), (predicted, PREDICTION_COLOUR))
    figure, axes = plt.subplots(1, 3, figsize=(11, 4.2), dpi=110)
    for axis, title, overlay in zip(axes, titles, overlays):
        axis.imshow(axial(ct), cmap="gray", vmin=0, vmax=1, aspect=spacing[1] / spacing[0])
        if overlay is not None:
            mask, colour = overlay
            shown = np.ma.masked_where(~axial(mask), axial(mask))
            axis.imshow(shown, cmap=matplotlib.colors.ListedColormap([colour]), alpha=0.45, interpolation="nearest")
            axis.contour(axial(mask), levels=[0.5], colors=[colour], linewidths=1.2)
        axis.set_title(title, fontsize=10)
        axis.axis("off")
    figure.tight_layout()
    figure.savefig(args.output, facecolor="white")
    print(f"Wrote {args.output} from {args.accession}: Dice {figure_dice:.4f}, axial slice {slice_index}")


if __name__ == "__main__":
    main()
