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

import torch
from monai.networks.nets.densenet import DenseNet121
from torch import nn


def get_model() -> nn.Module:
    """Return a fresh chest-X-ray DenseNet for FLIP.

    The base bundle's ``server_app.py`` calls this to seed the initial weights;
    the per-tutorial signature must stay zero-arg.
    """
    return DenseNet()


class DenseNet(nn.Module):
    """Wraps MONAI's DenseNet121 for 2D chest-X-ray multi-label classification.

    ``pretrained=False``, deliberately: FL apps never download at run time (FLIP#1206 — the user
    guide's *Model Files* section has the why). The xray tutorial README records why the ImageNet
    initialisation was dropped rather than shipped, and that it cost nothing measurable here.
    """

    def __init__(self):
        super().__init__()
        self.net = DenseNet121(spatial_dims=2, in_channels=1, out_channels=2, init_features=128, pretrained=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)
