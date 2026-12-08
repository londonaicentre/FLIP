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

"""The fingerprint job's strategy: FedAvg with per-client metrics, every site or none, and the pooled count."""

from collections.abc import Iterable

import numpy as np
from flip.flower.strategy import FlipFedAvg
from flwr.app import Array, ArrayRecord, Message, MetricRecord
from flwr.common import ConfigRecord
from flwr.serverapp import Grid

# Dictionary to store per-client metrics
per_client_train_metrics: dict[int, dict[str, dict]] = {}
per_client_eval_metrics: dict[int, dict[str, dict]] = {}


def _record_per_client_metrics(msg: Message, server_round: int, store: dict[int, dict[str, dict]]) -> None:
    """Capture one client's metrics into the per-round store for output artifacts."""
    if msg.has_error() or not msg.content.get("metrics"):
        return

    client_metrics = dict(msg.content["metrics"])

    # Extract site name from config (not metrics, as MetricRecord only accepts numeric values)
    site_name = f"unknown_{msg.metadata.src_node_id}"
    if msg.content.get("config") and "site" in msg.content["config"]:
        site_name = msg.content["config"]["site"]

    # Add site name to metrics for output
    client_metrics["site"] = site_name

    # Store per-client metrics using site name as key
    store.setdefault(server_round, {})[site_name] = client_metrics


class IncompleteFingerprintError(RuntimeError):
    """Not every site that was asked returned its fingerprint."""


class FedAvgWithClientMetrics(FlipFedAvg):
    """FedAvg strategy that captures per-client train and evaluation metrics.

    All Central Hub telemetry (status, metric/exception forwarding, round
    events) is inherited from ``FlipFedAvg``, as is best-model selection. This
    subclass adds the app-specific behaviour: capturing per-client metrics
    for output, running evaluation on the final round only — unless
    best-model selection is on, which needs every round evaluated — and the
    fingerprint's two rules on aggregation (see ``aggregate_train``).
    """

    _train_dispatched = 0

    def configure_train(
        self, server_round: int, arrays: ArrayRecord, config: ConfigRecord, grid: Grid
    ) -> Iterable[Message]:
        """Dispatch the round's train tasks, remembering how many sites were asked."""
        messages = list(super().configure_train(server_round, arrays, config, grid))
        self._train_dispatched = len(messages)
        return messages

    def configure_evaluate(
        self, server_round: int, arrays: ArrayRecord, config: ConfigRecord, grid: Grid
    ) -> Iterable[Message]:
        """Configure evaluation on the final round, or every round when selecting a best model."""
        # Best-model selection scores each round's aggregated model, so it needs
        # the evaluate phase every round; otherwise only the final round matters.
        if server_round != self.num_rounds and not self.best_model_selection_enabled:
            return []

        return super().configure_evaluate(server_round, arrays, config, grid)

    def aggregate_train(
        self,
        server_round: int,
        replies: Iterable[Message],
    ) -> tuple[ArrayRecord | None, MetricRecord | None]:
        """Aggregate the sites' histograms, refusing a fingerprint that is missing a site.

        FedAvg leaves an error reply out of the mean, so a site that refused (fewer cases than the
        release floor) or failed would otherwise drop out of the pooled fingerprint without a word.
        Every site that was asked, and at least ``min_train_nodes``, must have replied.

        The mean of the sites' ``site_cases`` is not the pooled count, so it is replaced by the sum
        of the counts the sites reported.

        Raises:
            IncompleteFingerprintError: Fewer sites returned a fingerprint than were asked.
        """
        replies = list(replies)

        # Store per-client training metrics before aggregation; hub forwarding
        # happens in FlipFedAvg.
        for msg in replies:
            _record_per_client_metrics(msg, server_round, per_client_train_metrics)

        # The parent forwards the sites' errors to the hub before the refusal below.
        arrays, metrics = super().aggregate_train(server_round, replies)

        fingerprints = [msg for msg in replies if not msg.has_error()]
        expected = max(self._train_dispatched, self.min_train_nodes)
        if arrays is None or len(fingerprints) < expected:
            raise IncompleteFingerprintError(
                f"{len(fingerprints)} of {expected} sites returned a fingerprint; a plan from part of the "
                "federation would not describe the data the training job sees (each site's log says why)"
            )
        total = sum(int(msg.content["metrics"]["num-examples"]) for msg in fingerprints)
        arrays["site_cases"] = Array(np.array([total], dtype=np.float32))
        return arrays, metrics

    def aggregate_evaluate(
        self,
        server_round: int,
        replies: Iterable[Message],
    ) -> MetricRecord | None:
        """Aggregate evaluation metrics while capturing per-client results."""
        replies = list(replies)

        # Store per-client metrics before aggregation; hub forwarding happens
        # in FlipFedAvg.
        for msg in replies:
            _record_per_client_metrics(msg, server_round, per_client_eval_metrics)

        # Call parent method for hub telemetry + standard aggregation
        return super().aggregate_evaluate(server_round, replies)
