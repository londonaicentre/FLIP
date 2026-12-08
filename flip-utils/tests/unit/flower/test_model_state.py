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

"""Tests for flip.flower.model_state — the state a Flower app sends, without integer buffers."""

import numpy as np
import pytest
import torch
from flwr.app import ArrayRecord, Context, Message, RecordDict
from flwr.common import MessageType

from flip.flower.model_state import exchange_arrays, load_exchange_arrays
from flip.flower.privacy import CONFIG_SENSITIVITY, flip_local_dp_mod

COUNTER = "1.num_batches_tracked"


def _model() -> torch.nn.Module:
    """A conv layer and a BatchNorm, whose state carries an int64 step counter."""
    return torch.nn.Sequential(torch.nn.Conv1d(1, 2, 3), torch.nn.BatchNorm1d(2))


def _train_one_step(model: torch.nn.Module) -> None:
    """One forward pass in train mode, which updates the running stats and the counter."""
    model.train()
    model(torch.randn(4, 1, 8))


def test_exchange_arrays_leaves_out_the_integer_buffers():
    model = _model()

    record = exchange_arrays(model)

    assert COUNTER not in record
    assert list(record.keys()) == [k for k in model.state_dict() if k != COUNTER]
    assert all(np.issubdtype(a.dtype, np.floating) for a in record.to_numpy_ndarrays())


def test_load_keeps_the_local_counter_and_takes_every_float_entry():
    sender, receiver = _model(), _model()
    _train_one_step(sender)
    _train_one_step(receiver)
    _train_one_step(receiver)

    load_exchange_arrays(receiver, exchange_arrays(sender))

    for key, value in sender.state_dict().items():
        if key == COUNTER:
            assert receiver.state_dict()[key] == 2
        else:
            torch.testing.assert_close(receiver.state_dict()[key], value)


def test_load_accepts_a_full_state_dict():
    """A record that still carries the counters (an older sender) loads too."""
    sender, receiver = _model(), _model()
    _train_one_step(sender)
    full = exchange_arrays(sender)
    full_with_counter = type(full)(sender.state_dict())

    load_exchange_arrays(receiver, full_with_counter)

    assert receiver.state_dict()[COUNTER] == 1


@pytest.mark.parametrize(
    ("other", "named_key"),
    [
        (torch.nn.Sequential(torch.nn.Conv1d(1, 2, 3)), "'1.weight'"),  # a float entry is missing
        (torch.nn.Sequential(torch.nn.Conv1d(1, 2, 3), torch.nn.BatchNorm1d(2), torch.nn.Linear(2, 2)), "'2.weight'"),
    ],
)
def test_load_refuses_another_architecture(other, named_key):
    with pytest.raises(RuntimeError, match="does not match") as raised:
        load_exchange_arrays(_model(), exchange_arrays(other))
    assert named_key in str(raised.value)


def test_a_batchnorm_update_passes_through_flips_local_dp():
    """The round trip the tutorials make: send float state, train, reply float state through DP."""
    server, client = _model(), _model()
    msg = Message(
        content=RecordDict({"arrays": exchange_arrays(server)}), dst_node_id=1, message_type=MessageType.TRAIN
    )
    context = Context(run_id=1, node_id=1, node_config={}, state=RecordDict(), run_config={CONFIG_SENSITIVITY: 0.0})

    def train(m: Message, c: Context) -> Message:
        load_exchange_arrays(client, m.content["arrays"])
        _train_one_step(client)
        with torch.no_grad():
            client[0].weight.add_(1.0)
        return Message(content=RecordDict({"arrays": exchange_arrays(client)}), reply_to=m)

    reply = flip_local_dp_mod(msg, context, train)

    assert not reply.has_error()
    load_exchange_arrays(server, reply.content["arrays"])
    assert server.state_dict()[COUNTER] == 0


def test_a_pre_v018_batchnorm_app_still_trains_under_flips_local_dp():
    """The round trip a v0.17 client makes: strict load, train, reply with the full state_dict.

    The strict load passes, because PyTorch fills in the counter the float-only record lacks. The
    reply's counter is dropped by the mod, so the update carries the global model's keys and only
    floating-point state leaves the site.
    """
    server, client = _model(), _model()
    msg = Message(
        content=RecordDict({"arrays": exchange_arrays(server)}), dst_node_id=1, message_type=MessageType.TRAIN
    )
    context = Context(run_id=1, node_id=1, node_config={}, state=RecordDict(), run_config={CONFIG_SENSITIVITY: 0.0})

    def train(m: Message, c: Context) -> Message:
        client.load_state_dict(m.content["arrays"].to_torch_state_dict())
        _train_one_step(client)
        with torch.no_grad():
            client[0].weight.add_(1.0)
        return Message(content=RecordDict({"arrays": ArrayRecord(client.state_dict())}), reply_to=m)

    reply = flip_local_dp_mod(msg, context, train)

    assert not reply.has_error()
    assert list(reply.content["arrays"].keys()) == list(exchange_arrays(server).keys())
    assert client.state_dict()[COUNTER] == 1
