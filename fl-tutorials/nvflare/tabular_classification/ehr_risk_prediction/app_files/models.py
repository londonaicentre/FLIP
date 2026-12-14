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

"""Model factory for the EHR risk-prediction tutorial.

Kept byte-identical between the FLARE and Flower copies (each sits next to its own
``config.json``) — drift-checked by ``scripts/check_tutorial_sync.sh``.
"""

from __future__ import annotations

import json
from pathlib import Path

from torch import nn

MODELS = ("mlp", "logistic")


def _config() -> dict:
    # Both frameworks call get_model() with no arguments (FLARE's PTFileModelPersistor references
    # "models.get_model" directly), so the model reads its own settings from the config.json that
    # is uploaded beside it. Sizing the input layer from the FEATURES list keeps the model and the
    # feature engineering from drifting apart: adding or removing a feature is a one-place change.
    config_path = Path(__file__).resolve().parent / "config.json"
    with open(config_path) as fh:
        return json.load(fh)


def get_model(n_features: int | None = None, model: str | None = None) -> nn.Module:
    """The risk model ``config.json``'s ``MODEL`` key names, logits out.

    ``mlp`` is one hidden layer of 32 units (about 420 parameters on the eleven shipped features);
    ``logistic`` is logistic regression, the same model without the hidden layer. Both are plain
    torch modules, so both backends exchange and average their state-dicts the same way.

    Args:
        n_features (int | None): Input width. Defaults to the length of ``config.json``'s
            ``FEATURES`` list.
        model (str | None): ``"mlp"`` or ``"logistic"``. Defaults to ``config.json``'s ``MODEL``
            key, and to ``"mlp"`` when the config has none.

    Returns:
        nn.Module: ``[N, n_features] -> [N, 1]`` logits; apply sigmoid (or use
        ``BCEWithLogitsLoss``) downstream.

    Raises:
        ValueError: If the model name is not one of ``MODELS``.
    """
    if n_features is None or model is None:
        config = _config()
        n_features = len(config["FEATURES"]) if n_features is None else n_features
        model = config.get("MODEL", "mlp") if model is None else model
    if model == "logistic":
        return nn.Sequential(nn.Linear(n_features, 1))
    if model == "mlp":
        return nn.Sequential(
            nn.Linear(n_features, 32),
            nn.ReLU(),
            nn.Dropout(0.2),
            nn.Linear(32, 1),
        )
    raise ValueError(f"config.json MODEL must be one of {MODELS}, got {model!r}")
