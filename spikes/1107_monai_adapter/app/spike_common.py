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

"""Inputs both arms of the FLIP#1107 spike share, so the arms differ only in how they drive the bundle.

The data binding here is a static per-site datalist. How FLIP builds one from a cohort and XNAT is a
separate question (``flip.monai.build_datalist``, FLIP#1106) that the spike must not try to answer.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle_root", required=True)
    parser.add_argument("--datalist_dir", required=True)
    parser.add_argument("--run_dir", required=True)
    parser.add_argument("--local_epochs", type=int, default=1)
    return parser.parse_args()


def config_files(bundle_root: str) -> tuple[list[str], list[str]]:
    """The train config, and train + evaluate for evaluation: ``MonaiAlgo``'s ``"default"`` pair."""
    configs = Path(bundle_root) / "configs"
    return [str(configs / "train.json")], [str(configs / "train.json"), str(configs / "evaluate.json")]


def site_overrides(args: argparse.Namespace, site: str) -> dict[str, Any]:
    """FLIP's overrides: this site's data, and outputs under the run directory, never inside the bundle.

    Left alone, the bundle's ``CheckpointSaver`` and ``TensorBoardStatsHandler`` write to
    ``@bundle_root + '/models'`` and ``'/eval'``, i.e. into the shared bundle directory.
    """
    datalist = json.loads((Path(args.datalist_dir) / f"{site}.json").read_text())
    out = Path(args.run_dir) / site
    return {
        "dataset_dir": str(Path(args.datalist_dir)),
        "train#dataset#data": datalist["training"],
        "validate#dataset#data": datalist["validation"],
        "train#dataset#num_workers": 2,
        "train#dataloader#num_workers": 2,
        "validate#dataloader#num_workers": 2,
        "ckpt_dir": str(out / "models"),
        "output_dir": str(out / "eval"),
    }
