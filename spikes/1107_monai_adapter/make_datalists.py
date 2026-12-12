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

"""Split MSD Task09_Spleen into disjoint per-site datalists (``site-1.json``, ``site-2.json``, ...).

Usage: python make_datalists.py <Task09_Spleen dir> <out dir> [--sites 2] [--train 6] [--val 2]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--sites", type=int, default=2)
    parser.add_argument("--train", type=int, default=6)
    parser.add_argument("--val", type=int, default=2)
    args = parser.parse_args()

    images = sorted(p for p in (args.dataset_dir / "imagesTr").glob("*.nii.gz") if not p.name.startswith("."))
    pairs = [
        {"image": str(p.resolve()), "label": str((args.dataset_dir / "labelsTr" / p.name).resolve())} for p in images
    ]
    per_site = args.train + args.val
    if len(pairs) < per_site * args.sites:
        raise SystemExit(f"{len(pairs)} cases in {args.dataset_dir}, need {per_site * args.sites}")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for i in range(args.sites):
        cases = pairs[i * per_site : (i + 1) * per_site]
        datalist = {"training": cases[: args.train], "validation": cases[args.train :]}
        (args.out_dir / f"site-{i + 1}.json").write_text(json.dumps(datalist, indent=2) + "\n")
        print(f"site-{i + 1}: {args.train} training, {args.val} validation")


if __name__ == "__main__":
    main()
