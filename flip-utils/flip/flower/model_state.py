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

"""The model state a FLIP Flower app sends between the ServerApp and the sites.

Only the floating-point entries of the ``state_dict`` are sent. Integer buffers, such as
BatchNorm's ``num_batches_tracked`` step counters, stay with the model that owns them. A site's
counter reveals how many steps it trained, and so roughly how much data it holds; clipping and
noise cannot privatise an integer, so Flower's DP helpers refuse one (flwr >= 1.45) and ask for it
to be kept local. PyTorch reads the counter only when a BatchNorm layer has ``momentum=None``.

Use the pair on both sides of every exchange::

    model_record = exchange_arrays(model)        # what the ServerApp or a ClientApp sends
    load_exchange_arrays(model, msg.content["arrays"])  # what the other side loads
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from flwr.app import ArrayRecord

if TYPE_CHECKING:
    import torch

__all__ = ["exchange_arrays", "load_exchange_arrays"]


def exchange_arrays(model: torch.nn.Module) -> ArrayRecord:
    """Return the model's floating-point state as the ArrayRecord to send.

    Args:
        model (torch.nn.Module): The model whose state is sent.

    Returns:
        ArrayRecord: The ``state_dict`` entries with a floating-point dtype, in their usual order.
    """
    return ArrayRecord({key: value for key, value in model.state_dict().items() if value.is_floating_point()})


def load_exchange_arrays(model: torch.nn.Module, arrays: ArrayRecord) -> None:
    """Load received state into the model, keeping its own integer buffers.

    Args:
        model (torch.nn.Module): The model to update in place.
        arrays (ArrayRecord): The state received from the other side of the exchange.

    Raises:
        RuntimeError: If the record lacks a floating-point entry of the model or carries a key the
            model does not have: the two sides built different architectures.
    """
    local_only = {key for key, value in model.state_dict().items() if not value.is_floating_point()}
    result = model.load_state_dict(arrays.to_torch_state_dict(), strict=False)
    missing = sorted(set(result.missing_keys) - local_only)
    if missing or result.unexpected_keys:
        raise RuntimeError(
            "The received model state does not match this model's architecture: "
            f"missing {missing}, unexpected {sorted(result.unexpected_keys)}."
        )
