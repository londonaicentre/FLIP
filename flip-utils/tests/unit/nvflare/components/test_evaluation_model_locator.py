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

import json
import os
import tempfile
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import torch
from nvflare.apis.dxo import DataKind

from flip.constants import FlipMetaKey
from flip.export.checkpoint import save_safetensors
from flip.nvflare.components.pt_model_locator import EvaluationModelLocator


def _fl_ctx_for(tmpdir: str) -> MagicMock:
    fl_ctx = MagicMock()
    fl_ctx.get_peer_context.return_value = None
    workspace = MagicMock()
    workspace.get_app_dir.return_value = tmpdir
    # A real (absent) path, as FLARE's Workspace answers — never a bare MagicMock, which open()
    # would take for file descriptor 1.
    workspace.get_job_meta_path.return_value = os.path.join(tmpdir, "meta.json")
    fl_ctx.get_engine.return_value.get_workspace.return_value = workspace
    fl_ctx.get_job_id.return_value = "job-123"
    return fl_ctx


def _write_config(tmpdir: str, config: dict) -> str:
    custom_dir = os.path.join(tmpdir, "custom")
    os.makedirs(custom_dir, exist_ok=True)
    with open(os.path.join(custom_dir, "config.json"), "w") as f:
        json.dump(config, f)
    return custom_dir


class TestEvaluationModelLocator:
    def test_init(self):
        locator = EvaluationModelLocator()
        assert locator.models is None

    @patch("flip.nvflare.components.pt_model_locator.torch")
    @patch("flip.nvflare.components.pt_model_locator.load_checkpoint")
    def test_get_model_names_reads_config(self, mock_load, mock_torch):
        config = {"models": {"monai_spleen_unet": {"checkpoint": "model.pt", "path": "unet"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_load.return_value = {"state_dict": "data"}

        with tempfile.TemporaryDirectory() as tmpdir:
            custom_dir = _write_config(tmpdir, config)
            # checkpoint must exist for it to be loaded
            open(os.path.join(custom_dir, "model.pt"), "w").close()

            locator = EvaluationModelLocator()
            names = locator.get_model_names(_fl_ctx_for(tmpdir))

        assert names == ["monai_spleen_unet"]

    @patch("flip.nvflare.components.pt_model_locator.torch")
    @patch("flip.nvflare.components.pt_model_locator.PTModelPersistenceFormatManager")
    @patch("flip.nvflare.components.pt_model_locator.model_learnable_to_dxo")
    @patch("flip.nvflare.components.pt_model_locator.load_checkpoint")
    def test_locate_model_returns_weights_dxo(self, mock_load, mock_to_dxo, mock_persistence_cls, mock_torch):
        config = {"models": {"monai_spleen_unet": {"checkpoint": "model.pt", "path": "unet"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_load.return_value = {"layer.weight": "data"}
        mock_persistence_cls.return_value.to_model_learnable.return_value = MagicMock()
        weights_dxo = MagicMock()
        weights_dxo.data_kind = DataKind.WEIGHTS
        mock_to_dxo.return_value = weights_dxo

        with tempfile.TemporaryDirectory() as tmpdir:
            custom_dir = _write_config(tmpdir, config)
            open(os.path.join(custom_dir, "model.pt"), "w").close()

            locator = EvaluationModelLocator()
            fl_ctx = _fl_ctx_for(tmpdir)
            result = locator.locate_model("monai_spleen_unet", fl_ctx)

        # A single WEIGHTS DXO (not a COLLECTION) is what CrossSiteModelEval broadcasts as one FLModel.
        assert result is weights_dxo
        assert result.data_kind == DataKind.WEIGHTS
        # The model name must ride in the DXO meta — the MODEL_OWNER header does not survive the
        # Client-API FLModel conversion, and Client-API evaluators attribute the weights by this key.
        weights_dxo.set_meta_prop.assert_called_once_with(FlipMetaKey.EVAL_MODEL_NAME, "monai_spleen_unet")
        # The key must be a plain str: FOBS serialises meta keys by type and rejects a StrEnum member
        # ("Type 'FlipMetaKey' is not allowed"), failing every validate task. A StrEnum compares equal
        # to its value, so assert on the type, not just equality.
        meta_key = weights_dxo.set_meta_prop.call_args.args[0]
        assert type(meta_key) is str

    @patch("flip.nvflare.components.pt_model_locator.torch")
    @patch("flip.nvflare.components.pt_model_locator.load_checkpoint")
    def test_locate_unknown_model_returns_none(self, mock_load, mock_torch):
        config = {"models": {"monai_spleen_unet": {"checkpoint": "model.pt", "path": "unet"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_load.return_value = {"state_dict": "data"}

        with tempfile.TemporaryDirectory() as tmpdir:
            custom_dir = _write_config(tmpdir, config)
            open(os.path.join(custom_dir, "model.pt"), "w").close()

            locator = EvaluationModelLocator()
            locator.log_error = MagicMock()
            result = locator.locate_model("does_not_exist", _fl_ctx_for(tmpdir))

        assert result is None
        locator.log_error.assert_called_once()

    def test_missing_models_key_logs_error(self):
        config = {"no_models": True}
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_config(tmpdir, config)
            locator = EvaluationModelLocator()
            locator.log_error = MagicMock()
            names = locator.get_model_names(_fl_ctx_for(tmpdir))

        assert names == []
        locator.log_error.assert_called_once()
        assert "models" in str(locator.log_error.call_args)

    def test_an_entry_with_no_checkpoint_is_located_with_empty_weights(self):
        """A model whose weights are at the trusts still gets a task: named, with nothing to load."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _write_config(tmpdir, {"models": {"totalsegmentator": {}}})
            locator = EvaluationModelLocator()
            fl_ctx = _fl_ctx_for(tmpdir)
            names = locator.get_model_names(fl_ctx)
            dxo = locator.locate_model("totalsegmentator", fl_ctx)

        assert names == ["totalsegmentator"]
        assert dxo.data_kind == DataKind.WEIGHTS
        assert dxo.data == {}
        assert dxo.get_meta_prop(FlipMetaKey.EVAL_MODEL_NAME.value) == "totalsegmentator"

    @patch("flip.nvflare.components.pt_model_locator.torch")
    def test_missing_checkpoint_is_skipped(self, mock_torch):
        config = {"models": {"m": {"checkpoint": "missing.pt", "path": "unet"}}}
        mock_torch.cuda.is_available.return_value = False

        with tempfile.TemporaryDirectory() as tmpdir:
            _write_config(tmpdir, config)  # no missing.pt on disk
            locator = EvaluationModelLocator()
            locator.log_error = MagicMock()
            names = locator.get_model_names(_fl_ctx_for(tmpdir))

        assert names == []
        locator.log_error.assert_called()
        assert "not found" in str(locator.log_error.call_args_list[0])

    @patch("flip.nvflare.components.pt_model_locator.FlipConstants")
    @patch("flip.nvflare.components.pt_model_locator.torch")
    @patch("flip.nvflare.components.pt_model_locator.load_checkpoint")
    def test_falls_back_to_staged_server_checkpoint(self, mock_load, mock_torch, mock_constants):
        """Checkpoint absent from custom/ is loaded from <SERVER_CHECKPOINT_ROOT>/<model_id>/
        (the FL API's de-bundled staging volume), with model_id resolved lazily from meta.json
        custom_props — the production path where the checkpoint never reaches the clients."""
        from nvflare.apis.fl_constant import FLContextKey

        model_id = "0a1b2c3d-1111-2222-3333-444455556666"
        config = {"models": {"arkplus": {"checkpoint": "model.pt", "path": "swin"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_load.return_value = {"state_dict": "data"}
        mock_constants.LOCAL_DEV = False

        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as shared_root:
            mock_constants.SERVER_CHECKPOINT_ROOT = shared_root
            _write_config(tmpdir, config)  # no model.pt in custom/
            staged_dir = os.path.join(shared_root, model_id)
            os.makedirs(staged_dir)
            staged_path = os.path.join(staged_dir, "model.pt")
            open(staged_path, "w").close()

            fl_ctx = _fl_ctx_for(tmpdir)
            fl_ctx.get_prop = MagicMock(
                side_effect=lambda key, default=None: (
                    {"custom_props": {"model_id": model_id}} if key == FLContextKey.JOB_META else default
                )
            )

            locator = EvaluationModelLocator()
            names = locator.get_model_names(fl_ctx)

        assert names == ["arkplus"]
        mock_load.assert_called_once_with(staged_path, device="cpu")

    @patch("flip.nvflare.components.pt_model_locator.FlipConstants")
    @patch("flip.nvflare.components.pt_model_locator.torch")
    @patch("flip.nvflare.components.pt_model_locator.load_checkpoint")
    def test_staged_fallback_missing_everywhere_logs_error_and_skips(self, mock_load, mock_torch, mock_constants):
        """model_id resolves but the checkpoint is neither bundled nor staged → the error names both
        candidate paths and the model is skipped (no crash)."""
        from nvflare.apis.fl_constant import FLContextKey

        model_id = "0a1b2c3d-1111-2222-3333-444455556666"
        config = {"models": {"arkplus": {"checkpoint": "model.pt", "path": "swin"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_constants.LOCAL_DEV = False

        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as shared_root:
            mock_constants.SERVER_CHECKPOINT_ROOT = shared_root
            _write_config(tmpdir, config)  # no model.pt in custom/ and nothing staged on the volume
            fl_ctx = _fl_ctx_for(tmpdir)
            fl_ctx.get_prop = MagicMock(
                side_effect=lambda key, default=None: (
                    {"custom_props": {"model_id": model_id}} if key == FLContextKey.JOB_META else default
                )
            )

            locator = EvaluationModelLocator()
            locator.log_error = MagicMock()
            names = locator.get_model_names(fl_ctx)

        assert names == []
        mock_load.assert_not_called()
        locator.log_error.assert_called_once()
        assert "Tried bundled path" in str(locator.log_error.call_args)

    @patch("flip.nvflare.components.pt_model_locator.FlipConstants")
    @patch("flip.nvflare.components.pt_model_locator.torch")
    def test_staged_fallback_without_model_id_logs_error(self, mock_torch, mock_constants):
        """No bundled checkpoint and no resolvable model_id → error logged, model skipped (no crash)."""
        config = {"models": {"arkplus": {"checkpoint": "model.pt", "path": "swin"}}}
        mock_torch.cuda.is_available.return_value = False
        mock_constants.LOCAL_DEV = False

        with tempfile.TemporaryDirectory() as tmpdir, tempfile.TemporaryDirectory() as shared_root:
            mock_constants.SERVER_CHECKPOINT_ROOT = shared_root
            _write_config(tmpdir, config)  # no model.pt in custom/
            fl_ctx = _fl_ctx_for(tmpdir)
            fl_ctx.get_prop = MagicMock(return_value=None)  # no JOB_META → no custom_props

            locator = EvaluationModelLocator()
            locator.log_error = MagicMock()
            names = locator.get_model_names(fl_ctx)

        assert names == []
        locator.log_error.assert_called_once()
        assert "model_id" in str(locator.log_error.call_args)


class TestEvaluationModelLocatorReadsBothFormats:
    """Unmocked: a .safetensors checkpoint reaches the clients as the same weights as its .pt twin (FLIP#2547)."""

    WEIGHTS = {"layer.weight": torch.arange(4.0).reshape(2, 2), "bn.num_batches_tracked": torch.tensor(3)}

    @pytest.mark.parametrize(
        "checkpoint",
        [dict(WEIGHTS), {"model": dict(WEIGHTS), "train_conf": {"train": {"model": "Net"}}}],
        ids=["bare", "persistence"],
    )
    def test_safetensors_and_pt_broadcast_the_same_weights(self, checkpoint):
        broadcasts = {}
        for file_name in ("model.pt", "model.safetensors"):
            with tempfile.TemporaryDirectory() as tmpdir:
                custom_dir = _write_config(tmpdir, {"models": {"m": {"checkpoint": file_name}}})
                path = os.path.join(custom_dir, file_name)
                if file_name.endswith(".pt"):
                    torch.save(checkpoint, path)
                else:
                    save_safetensors(checkpoint, path)
                dxo = EvaluationModelLocator().locate_model("m", _fl_ctx_for(tmpdir))
            broadcasts[file_name] = dxo.data

        pt, st = broadcasts["model.pt"], broadcasts["model.safetensors"]
        assert pt.keys() == st.keys() == self.WEIGHTS.keys()
        for key in pt:
            np.testing.assert_array_equal(pt[key], st[key])
