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

"""Run one arm of the FLIP#1107 adapter spike in SimEnv under ``FlipFedAvgRecipe``.

Both arms get the same recipe, so the same server workflow and client filter chain as a FLIP job:
FedAvg over ``WEIGHT_DIFF``, ``PercentilePrivacy`` on every train result, and the spike's
``EgressProbe`` after it. Only the client script differs.

Usage (the Makefile passes these):
    python job.py --arm a --bundle_root <dir> --datalist_dir <dir> --run_dir <dir> [--num_rounds 2]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_APP_DIR = Path(__file__).parent / "app"
sys.path.insert(0, str(_APP_DIR))

from egress_probe import EgressProbe  # noqa: E402
from flip.nvflare.recipes import FlipFedAvgRecipe  # noqa: E402
from nvflare.job_config.defs import FilterType  # noqa: E402
from nvflare.recipe import SimEnv  # noqa: E402

SHARED_FILES = ["models.py", "egress_probe.py", "spike_common.py", "spike_guards.py", "spike_validator.py"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arm", choices=["a", "b"], required=True)
    parser.add_argument("--bundle_root", required=True)
    parser.add_argument("--datalist_dir", required=True)
    parser.add_argument("--run_dir", required=True)
    parser.add_argument("--n_clients", type=int, default=2)
    parser.add_argument("--num_rounds", type=int, default=2)
    parser.add_argument("--local_epochs", type=int, default=1)
    args = parser.parse_args()

    run_dir = Path(args.run_dir).resolve() / f"arm_{args.arm}"
    os.environ["SPIKE_ARM"] = f"arm_{args.arm}"
    os.environ["SPIKE_BUNDLE_ROOT"] = str(Path(args.bundle_root).resolve())
    os.environ.setdefault("SPIKE_REPORT_DIR", str(run_dir / "reports"))

    client_script = f"arm_{args.arm}_client.py"
    # TaskScriptRunner whitespace-splits these, so none of the paths may contain a space.
    train_args = (
        f"--bundle_root {os.environ['SPIKE_BUNDLE_ROOT']} --datalist_dir {Path(args.datalist_dir).resolve()} "
        f"--run_dir {run_dir} --local_epochs {args.local_epochs}"
    )
    recipe = FlipFedAvgRecipe(
        num_rounds=args.num_rounds,
        min_clients=args.n_clients,
        train_script=client_script,
        train_args=train_args,
    )
    # One per task: NVFLARE refuses a filter whose task set partly overlaps an existing chain's.
    for task in ("train", "validate"):
        recipe.job.to_clients(
            EgressProbe(), filter_type=FilterType.TASK_RESULT, tasks=[task], id=f"egress_probe_{task}"
        )
    for name in [*SHARED_FILES, client_script]:
        recipe.job.add_file_to_server(str(_APP_DIR / name))
        recipe.job.add_file_to_clients(str(_APP_DIR / name))

    env = SimEnv(num_clients=args.n_clients, num_threads=args.n_clients, workspace_root=str(run_dir / "workspace"))
    run = recipe.execute(env)
    print(f"Job status:  {run.get_status()}")
    print(f"Job results: {run.get_result()}")


if __name__ == "__main__":
    main()
