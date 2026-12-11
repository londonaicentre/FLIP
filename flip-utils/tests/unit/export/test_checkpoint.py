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

"""``flip.export.checkpoint`` reads both checkpoint shapes the way FLARE's own manager does (FLIP#1047)."""

from __future__ import annotations

from pathlib import Path

import pytest
import torch
from safetensors.torch import save_file

from flip.export.checkpoint import describe_checkpoint, load_checkpoint, save_safetensors, state_dict_from

persistence_format = pytest.importorskip("nvflare.app_opt.pt.model_persistence_format_manager")

WEIGHTS = {"layer.weight": torch.ones(2, 2), "bn.num_batches_tracked": torch.tensor(3.0)}

CHECKPOINTS = {
    "bare": dict(WEIGHTS),
    "persistence": {"model": dict(WEIGHTS), "train_conf": {"epochs": 2}, "meta_props": {"round": 1}},
    "persistence-empty-conf": {"model": dict(WEIGHTS), "train_conf": {}},
}


@pytest.mark.parametrize("name", CHECKPOINTS)
def test_reads_like_flare(name: str):
    data = CHECKPOINTS[name]
    manager = persistence_format.PTModelPersistenceFormatManager(data, default_train_conf=None)

    facts = describe_checkpoint(data, Path("model.pt"))

    assert state_dict_from(data) is manager.var_dict
    assert facts.is_persistence_format == (manager.PERSISTENCE_KEY_MODEL in data)
    assert facts.train_conf == manager.train_conf
    assert facts.meta_props == manager.meta


@pytest.mark.parametrize("name", CHECKPOINTS)
def test_safetensors_round_trips_either_shape(name: str, tmp_path: Path):
    """``save_safetensors`` then ``load_checkpoint`` gives back the checkpoint, persistence blocks included."""
    data = CHECKPOINTS[name]
    path = tmp_path / "model.safetensors"
    save_safetensors(data, path)

    loaded = load_checkpoint(path)

    assert loaded.keys() == data.keys()
    assert state_dict_from(loaded).keys() == WEIGHTS.keys()
    for key, tensor in WEIGHTS.items():
        assert torch.equal(state_dict_from(loaded)[key], tensor)
    for block in ("train_conf", "meta_props"):
        assert loaded.get(block) == data.get(block)


def test_the_safetensors_suffix_is_read_in_any_case(tmp_path: Path):
    """The hub lowercases a name before matching it, so ``MODEL.SAFETENSORS`` is safetensors here too."""
    path = tmp_path / "MODEL.SAFETENSORS"
    save_file(dict(WEIGHTS), path)

    assert load_checkpoint(path).keys() == WEIGHTS.keys()


def test_safetensors_metadata_that_is_not_a_persistence_block_leaves_a_bare_state_dict(tmp_path: Path):
    """A file written elsewhere (here, with the provenance keys the Hugging Face copies carry) loads bare."""
    path = tmp_path / "model.safetensors"
    save_file(dict(WEIGHTS), path, metadata={"format": "pt", "source": "org/repo@abc/model.pt"})

    assert load_checkpoint(path).keys() == WEIGHTS.keys()


def test_save_safetensors_refuses_a_state_dict_holding_more_than_tensors(tmp_path: Path):
    with pytest.raises(TypeError, match="tensors only"):
        save_safetensors({"layer.weight": torch.ones(1), "step": 3}, tmp_path / "model.safetensors")
