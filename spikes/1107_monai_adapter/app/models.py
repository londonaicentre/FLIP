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

"""Server-side model for both arms of the FLIP#1107 spike.

``FlipFedAvgRecipe`` builds its persistor and model locator from ``models.get_model``, and a
pure-config bundle ships no ``models.py``. This shim builds the bundle's ``network_def`` instead, which
means the hub instantiates part of the bundle. The production adapter (FLIP#1108) needs a
bundle-aware persistor that does this only after the seal step has checked the bundle.
"""

from __future__ import annotations

import os

import torch
from monai.bundle import ConfigParser


def get_model() -> torch.nn.Module:
    parser = ConfigParser()
    parser.read_config(os.path.join(os.environ["SPIKE_BUNDLE_ROOT"], "configs", "train.json"))
    return parser.get_parsed_content("network_def")
