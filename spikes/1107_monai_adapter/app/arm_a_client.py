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

"""Arm A of the FLIP#1107 spike: a FLIP-owned round loop driving ``ConfigWorkflow`` directly.

No ``MonaiAlgo`` and no ``ExchangeObject``. Everything ``MonaiAlgo`` does for arm B is done here:
disabling checkpoint loaders, loading the global weights, advancing ``max_epochs`` one round at a time,
counting steps and computing the weight diff. That is the round-management FLIP would own.
"""

from __future__ import annotations

import nvflare.client as flare
import spike_guards
import spike_validator
import torch
from monai.bundle import ConfigWorkflow
from spike_common import config_files, parse_args, site_overrides

ARM = "arm_a"


def disable_checkpoint_loaders(workflow: ConfigWorkflow) -> None:
    """Disable every ``CheckpointLoader`` handler: training weights come only from the server."""
    for handlers_id in ("train#handlers", "validate#handlers"):
        if handlers_id in workflow.parser:
            for handler in workflow.parser[handlers_id]:
                if isinstance(handler, dict) and "CheckpointLoader" in str(handler.get("_target_", "")):
                    handler["_disabled_"] = True


def evaluate(evaluator, weights: dict[str, torch.Tensor], epoch: int) -> dict[str, float]:
    evaluator.network.load_state_dict(weights)
    evaluator.run(epoch)
    return {k: float(v) for k, v in evaluator.state.metrics.items()}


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

    for workflow in workflows.values():
        disable_checkpoint_loaders(workflow)
        workflow.initialize()
    trainer, evaluator = workflows["train"].trainer, workflows["eval"].evaluator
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
        global_weights = {k: torch.as_tensor(v) for k, v in input_model.params.items()}
        if flare.is_train():
            metrics = evaluate(evaluator, global_weights, trainer.state.epoch + 1)
            trainer.network.load_state_dict(global_weights)
            start = trainer.state.iteration
            trainer.state.max_epochs = trainer.state.epoch + args.local_epochs
            trainer.run()
            steps = trainer.state.iteration - start
            local = trainer.network.state_dict()
            diff = {k: (local[k].cpu() - global_weights[k]).numpy() for k in global_weights}
            flare.send(
                flare.FLModel(
                    params=diff,
                    params_type="DIFF",
                    metrics=metrics,
                    meta={"NUM_STEPS_CURRENT_ROUND": steps, "flip_stage": "train"},
                )
            )
            rounds.append({"round": input_model.current_round, "steps": steps, **metrics})
        elif flare.is_evaluate():
            metrics = evaluate(evaluator, global_weights, trainer.state.epoch + 1)
            flare.send(flare.FLModel(metrics=metrics))
            rounds.append({"round": "final", **metrics})
        spike_guards.write_report(ARM, site, rounds=rounds)
    for workflow in workflows.values():
        workflow.finalize()


if __name__ == "__main__":
    main()
