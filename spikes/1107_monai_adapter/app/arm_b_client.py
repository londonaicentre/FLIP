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

"""Arm B of the FLIP#1107 spike: NVFLARE Client API + ``MonaiAlgo``.

Follows NVFLARE's ``examples/advanced/monai/spleen_ct_segmentation/job_fedavg/client.py`` (2.9.1), with
two changes:

- The workflows are built here and handed to ``MonaiAlgo``, so the validator can run between building
  and initializing them. ``MonaiAlgo`` has no hook for this. Upstream, the same call would go inside
  ``MonaiAlgo.initialize()``, right after each ``ConfigWorkflow(...)``: an optional
  ``config_validator(parser)`` constructor argument.
- The reply follows FLIP's Client API contract (numpy ``DIFF`` plus ``NUM_STEPS_CURRENT_ROUND``, and the
  metrics of the received global model) rather than the example's FULL weights.
"""

from __future__ import annotations

import nvflare.client as flare
import spike_guards
import spike_validator
from monai.bundle import ConfigWorkflow
from monai.fl.client import MonaiAlgo
from monai.fl.utils.constants import ExtraItems, FlStatistics
from monai.fl.utils.exchange_object import ExchangeObject
from spike_common import config_files, parse_args, site_overrides

ARM = "arm_b"


def main() -> None:
    args = parse_args()
    flare.init()
    site = flare.get_site_name()
    spike_guards.install()

    overrides = site_overrides(args, site)
    train_files, eval_files = config_files(args.bundle_root)
    workflows = {
        "train": ConfigWorkflow(config_file=train_files, logging_file=False, workflow_type="train", **overrides),
        "eval": ConfigWorkflow(config_file=eval_files, logging_file=False, workflow_type="train", **overrides),
    }
    parsers = {name: wf.parser for name, wf in workflows.items()}
    validation = spike_validator.validate(parsers, args.bundle_root, overrides)

    algo = MonaiAlgo(
        bundle_root=args.bundle_root,
        local_epochs=args.local_epochs,
        send_weight_diff=True,
        train_workflow=workflows["train"],
        eval_workflow=workflows["eval"],
        disable_ckpt_loading=True,
    )
    algo.initialize(extra={ExtraItems.CLIENT_NAME: site})
    spike_guards.write_report(
        ARM,
        site,
        validation={k: v for k, v in validation.items() if k != "_snapshots"},
        execution_after_initialize=spike_guards.counts(),
        drift_after_initialize=spike_validator.drift(validation["_snapshots"], parsers),
    )

    rounds = []
    while flare.is_running():
        input_model = flare.receive()
        global_weights = ExchangeObject(weights=input_model.params)
        if flare.is_train():
            metrics = {k: float(v) for k, v in algo.evaluate(data=global_weights).metrics.items()}
            algo.train(data=global_weights)
            update = algo.get_weights()
            steps = update.statistics[FlStatistics.NUM_EXECUTED_ITERATIONS]
            flare.send(
                flare.FLModel(
                    params={k: v.numpy() for k, v in update.weights.items()},
                    params_type="DIFF",
                    metrics=metrics,
                    meta={"NUM_STEPS_CURRENT_ROUND": steps, "flip_stage": "train"},
                )
            )
            rounds.append({"round": input_model.current_round, "steps": steps, **metrics})
        elif flare.is_evaluate():
            metrics = {k: float(v) for k, v in algo.evaluate(data=global_weights).metrics.items()}
            flare.send(flare.FLModel(metrics=metrics))
            rounds.append({"round": "final", **metrics})
        spike_guards.write_report(ARM, site, rounds=rounds)
    algo.finalize()


if __name__ == "__main__":
    main()
