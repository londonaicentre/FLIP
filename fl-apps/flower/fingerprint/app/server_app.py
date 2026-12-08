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

"""fingerprint-app: the ServerApp of the fingerprint job type.

The standard template's ServerApp on the fingerprint strategy. Nothing is trained: a round pools
the sites' histograms, and the saved "model" is the pooled fingerprint. The results bundle keeps
the standard template's shape (model file and results JSON) so the platform handles it unchanged.
"""

import json
import os
from logging import INFO
from pathlib import Path

import torch
from flip import FLIP
from flip.constants import PTConstants
from flip.constants.flip_constants import ModelStatus
from flip.flower.selection import parse_best_model_run_config
from flip.flower.strategy import min_clients_from_run_config
from flwr.app import ArrayRecord, Context
from flwr.common import log
from flwr.serverapp import Grid, ServerApp

from app.models import get_model
from app.strategy import (
    FedAvgWithClientMetrics,
    IncompleteFingerprintError,
    per_client_eval_metrics,
    per_client_train_metrics,
)

FinalModelFilename = PTConstants.PTFileModelName
BestModelFilename = PTConstants.PTBestFileModelName
CrossValResultsJsonFilename = PTConstants.CrossValResultsJsonFilename


# Create ServerApp
app = ServerApp()


@app.main()
def main(grid: Grid, context: Context, flip: FLIP = FLIP()) -> None:
    """Main entry point for the ServerApp."""

    run_config = context.run_config
    model_id = run_config.get("flip-model-id", "monai-flower-tutorial-model")
    num_rounds = int(run_config.get("num-server-rounds", 1))

    flip.update_status(model_id, ModelStatus.INITIATED)

    # Best-model selection is opt-in: an unset or blank metric leaves behaviour unchanged
    # (final-round-only evaluation, no best checkpoint). Parsing lives in flip.flower — a
    # coerced metric key or a quoted TOML boolean would otherwise enable selection on a key
    # the clients never report, or silently invert the selection direction.
    try:
        best_model_metric, best_model_metric_minimize = parse_best_model_run_config(run_config, num_rounds=num_rounds)
        min_clients = min_clients_from_run_config(run_config)
    except ValueError as err:
        # Fail the run rather than mislabel a model. ERROR is the only channel the researcher
        # can actually see — the ServerApp log stream is not surfaced through the platform.
        log(INFO, f"✗ {err}")
        flip.update_status(model_id, ModelStatus.ERROR)
        raise

    model = get_model()
    flip.update_status(model_id, ModelStatus.PREPARED)

    arrays = ArrayRecord(model.state_dict())

    # Use FedAvg strategy with per-client metrics tracking.
    # FlipFedAvg rejects a quorum below 1, and that check runs in the constructor — outside the
    # try above, which only covers reading the value. An injected flip-min-clients=0 would
    # therefore raise here unhandled, leaving the model at PREPARED and the net BUSY, so the
    # construction needs the same handling as the read.
    try:
        strategy = FedAvgWithClientMetrics(
            flip=flip,
            model_id=model_id,
            min_clients=min_clients,
            fraction_train=1.0,
            fraction_evaluate=1.0,
            best_model_metric=best_model_metric,
            best_model_metric_minimize=best_model_metric_minimize,
        )
    except ValueError as err:
        log(INFO, f"✗ {err}")
        flip.update_status(model_id, ModelStatus.ERROR)
        raise

    try:
        result = strategy.start(
            grid=grid,
            initial_arrays=arrays,
            num_rounds=num_rounds,
        )
    except IncompleteFingerprintError as err:
        # Nothing is saved or uploaded: a fingerprint of part of the federation is not one.
        log(INFO, f"✗ {err}")
        flip.update_status(model_id, ModelStatus.ERROR)
        raise

    log(INFO, f"\n{'=' * 60}")
    log(INFO, "Fingerprint pooled from every site")
    log(INFO, f"{'=' * 60}")

    # Get output directory from constants
    working_dir = os.getenv("WORKING_DIR", "/app/runs")
    output_dir = Path(f"{working_dir}/{model_id}/training_outputs")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Save final model to disk using constant filename
    log(INFO, "Saving %s to %s...", FinalModelFilename, output_dir)
    try:
        state_dict = result.arrays.to_torch_state_dict()
        torch.save(state_dict, output_dir / FinalModelFilename)
        log(INFO, "✓ Pooled fingerprint saved to %s", output_dir / FinalModelFilename)
    except Exception as e:
        log(INFO, "Failed to save the pooled fingerprint: %s", str(e))
        flip.update_status(model_id, ModelStatus.ERROR)
        return

    # Save the best model alongside it when a selection actually happened — nothing is
    # fabricated from the final model otherwise. Deliberately outside the try above: the
    # best checkpoint is optional and is a second full-size write (the one likely to hit
    # ENOSPC), so failing it must not discard an intact final model and its results.
    best_model_saved = False
    if strategy.best_model_arrays is not None:
        try:
            torch.save(strategy.best_model_arrays.to_torch_state_dict(), output_dir / BestModelFilename)
            best_model_saved = True
            log(
                INFO,
                "✓ Best model (round %s, %s=%s) saved to %s",
                strategy.best_model_round,
                best_model_metric,
                strategy.best_model_metric_value,
                output_dir / BestModelFilename,
            )
        except Exception as e:
            log(INFO, "⚠ Failed to save best model — the final model is unaffected: %s", str(e))

    # Save cross-validation results JSON with aggregated and per-client metrics
    eval_metrics_aggregated = {}
    if result.evaluate_metrics_clientapp:
        # Get the last round's aggregated evaluation metrics
        last_agg_round = max(result.evaluate_metrics_clientapp.keys())
        eval_metrics_aggregated = dict(result.evaluate_metrics_clientapp[last_agg_round])

    # Structure training metrics per round with aggregated + per-client
    train_metrics = {}
    for round_num, metrics in result.train_metrics_clientapp.items():
        train_metrics[str(round_num)] = {"aggregated": dict(metrics)}
        # Add per-client training metrics for this round
        if round_num in per_client_train_metrics:
            for site_name, site_metrics in per_client_train_metrics[round_num].items():
                train_metrics[str(round_num)][site_name] = site_metrics

    # Structure evaluation metrics: aggregated + per-client at same level
    evaluation_metrics = {"aggregated": eval_metrics_aggregated}

    # Add per-client metrics from the last evaluated round (the final round —
    # best-model selection also evaluates earlier rounds, but the cross-site
    # table reports the final model)
    if per_client_eval_metrics:
        last_eval_round = max(per_client_eval_metrics.keys())
        for site_name, metrics in per_client_eval_metrics[last_eval_round].items():
            evaluation_metrics[site_name] = metrics

    cross_val_results = {
        "num_rounds": num_rounds,
        "final_model": FinalModelFilename,
        "train_metrics": train_metrics,
        "evaluation_metrics": evaluation_metrics,
    }
    # Keyed on the write succeeding, not on a selection happening, so the JSON never names
    # a checkpoint that is missing from the results bundle.
    if best_model_saved:
        cross_val_results["best_model"] = BestModelFilename
        cross_val_results["best_round"] = strategy.best_model_round
        cross_val_results["best_metric"] = {
            "name": best_model_metric,
            "value": strategy.best_model_metric_value,
            "minimize": best_model_metric_minimize,
        }

    json_path = output_dir / CrossValResultsJsonFilename
    with open(json_path, "w") as f:
        json.dump(cross_val_results, f, indent=2)
    log(INFO, "✓ Cross-validation results saved to %s", json_path)

    try:
        flip.upload_results_to_s3(output_dir, model_id)
        flip.update_status(model_id, ModelStatus.RESULTS_UPLOADED)
    except Exception as e:
        log(INFO, "Failed to upload results to S3: %s", str(e))
        flip.update_status(model_id, ModelStatus.ERROR)
        return

    log(INFO, "\n✓ Fingerprint job complete. All outputs saved to %s", output_dir)
    log(INFO, "  - Pooled fingerprint: %s", FinalModelFilename)
    log(INFO, "  - Results JSON: %s", CrossValResultsJsonFilename)
