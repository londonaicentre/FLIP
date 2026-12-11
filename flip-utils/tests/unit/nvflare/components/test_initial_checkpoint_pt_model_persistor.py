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

import pytest

from flip.nvflare.components.pt_model_persistor import InitialCheckpointPTModelPersistor


def _fl_ctx(app_dir: str):
    fl_ctx = MagicMock()
    fl_ctx.get_peer_context.return_value = None
    ws = MagicMock()
    ws.get_app_dir.return_value = app_dir
    fl_ctx.get_engine.return_value.get_workspace.return_value = ws
    fl_ctx.get_job_id.return_value = "job-123"
    return fl_ctx


def _persistor_with_module():
    """Build the persistor without invoking PTFileModelPersistor.__init__ (which needs a real
    model + torch runtime); we only exercise load_model's backbone-resolution/merge logic."""
    p = InitialCheckpointPTModelPersistor.__new__(InitialCheckpointPTModelPersistor)
    p._model_id_arg = "model-abc"
    p.model = MagicMock(spec=__import__("torch").nn.Module)
    p.model.load_state_dict.return_value = ([], [])  # (missing, unexpected)
    p.log_info = MagicMock()
    p.log_error = MagicMock()
    return p


def _write_config(app_dir: str, config: dict):
    custom = os.path.join(app_dir, "custom")
    os.makedirs(custom, exist_ok=True)
    with open(os.path.join(custom, "config.json"), "w") as f:
        json.dump(config, f)
    return custom


class TestInitialCheckpointPTModelPersistor:
    def test_init_stores_model_id_and_passes_stock_kwargs_through(self):
        """__init__ is a thin pass-through: model_id is kept for the shared-volume fallback and the
        stock PTFileModelPersistor kwargs reach the base class untouched."""
        p = InitialCheckpointPTModelPersistor(model_id="model-abc", global_model_file_name="g.pt")
        assert p._model_id_arg == "model-abc"
        assert p.model is None
        assert p.global_model_file_name == "g.pt"

    @pytest.mark.parametrize(
        "config_text",
        [None, "{not json", json.dumps({"GLOBAL_ROUNDS": 3})],
        ids=["absent", "malformed", "no_server_checkpoint"],
    )
    def test_no_backbone_declared_is_stock_behaviour(self, tmp_path, config_text):
        """custom/config.json missing, malformed, or readable without SERVER_CHECKPOINT → no backbone
        resolution; delegates straight to the stock persistor (safe for jobs that carry no config at
        all, and for every other standard training job)."""
        if config_text is not None:
            (tmp_path / "custom").mkdir()
            (tmp_path / "custom" / "config.json").write_text(config_text)

        p = _persistor_with_module()
        fl_ctx = _fl_ctx(str(tmp_path))

        with (
            patch("flip.nvflare.components.pt_model_persistor.load_checkpoint") as mock_load,
            patch(
                "nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="STOCK"
            ) as mock_super,
        ):
            result = p.load_model(fl_ctx)

        assert result == "STOCK"
        mock_load.assert_not_called()
        p.model.load_state_dict.assert_not_called()
        mock_super.assert_called_once()

    @patch("flip.nvflare.components.pt_model_persistor.FlipConstants")
    def test_declared_but_missing_in_local_dev_logs_error_and_delegates(self, mock_constants):
        """LOCAL_DEV: declared but not bundled → error mentions the skipped shared-volume fetch,
        no load, still delegates to stock (which will use the bare model weights)."""
        mock_constants.LOCAL_DEV = True
        with tempfile.TemporaryDirectory() as tmp:
            _write_config(tmp, {"SERVER_CHECKPOINT": "backbone.pt"})  # not bundled

            p = _persistor_with_module()
            fl_ctx = _fl_ctx(tmp)

            with (
                patch("flip.nvflare.components.pt_model_persistor.load_checkpoint") as mock_load,
                patch("nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="L"),
            ):
                p.load_model(fl_ctx)

            mock_load.assert_not_called()
            p.log_error.assert_called_once()
            assert "LOCAL_DEV" in str(p.log_error.call_args)

    def test_loads_bundled_backbone_into_model(self):
        """SERVER_CHECKPOINT present in custom/ → backbone loaded (strict=False) into the model,
        then the stock load path captures self.model.state_dict()."""
        with tempfile.TemporaryDirectory() as tmp:
            custom = _write_config(tmp, {"SERVER_CHECKPOINT": "backbone.pt"})
            open(os.path.join(custom, "backbone.pt"), "wb").close()

            p = _persistor_with_module()
            fl_ctx = _fl_ctx(tmp)

            with (
                patch("flip.nvflare.components.pt_model_persistor.load_checkpoint", return_value={"w": 1}) as mock_load,
                patch(
                    "nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="LEARNABLE"
                ) as mock_super,
            ):
                result = p.load_model(fl_ctx)

            assert result == "LEARNABLE"
            mock_load.assert_called_once()
            assert mock_load.call_args[0][0] == os.path.join(custom, "backbone.pt")
            p.model.load_state_dict.assert_called_once_with({"w": 1}, strict=False)
            # source_ckpt must NOT be set — we merge into the model, not use FLARE's raw-ckpt path.
            mock_super.assert_called_once()

    @patch("flip.nvflare.components.pt_model_persistor.FlipConstants")
    def test_loads_backbone_from_shared_volume_in_prod(self, mock_constants):
        """custom/ absent + LOCAL_DEV false → resolve the shared-volume path and load it."""
        mock_constants.LOCAL_DEV = False
        mock_constants.SERVER_CHECKPOINT_ROOT = "/shared-checkpoints"
        with tempfile.TemporaryDirectory() as tmp:
            _write_config(tmp, {"SERVER_CHECKPOINT": "backbone.pt"})  # no backbone.pt in custom/
            shared = os.path.join("/shared-checkpoints", "model-abc", "backbone.pt")

            p = _persistor_with_module()
            fl_ctx = _fl_ctx(tmp)

            with (
                patch("flip.nvflare.components.pt_model_persistor.os.path.isfile", side_effect=lambda x: x == shared),
                patch("flip.nvflare.components.pt_model_persistor.get_flip_model_id", return_value="model-abc"),
                patch("flip.nvflare.components.pt_model_persistor.load_checkpoint", return_value={"w": 1}) as mock_load,
                patch("nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="L"),
            ):
                p.load_model(fl_ctx)

            mock_load.assert_called_once()
            assert mock_load.call_args[0][0] == shared
            p.model.load_state_dict.assert_called_once_with({"w": 1}, strict=False)

    @patch("flip.nvflare.components.pt_model_persistor.FlipConstants")
    def test_declared_but_missing_everywhere_logs_error_and_delegates(self, mock_constants):
        """Declared but found neither bundled nor on the shared volume (prod) → log error, no load,
        still delegate to stock (which will use the bare model weights)."""
        mock_constants.LOCAL_DEV = False
        mock_constants.SERVER_CHECKPOINT_ROOT = "/shared-checkpoints"
        with tempfile.TemporaryDirectory() as tmp:
            _write_config(tmp, {"SERVER_CHECKPOINT": "backbone.pt"})

            p = _persistor_with_module()
            fl_ctx = _fl_ctx(tmp)

            with (
                patch("flip.nvflare.components.pt_model_persistor.os.path.isfile", return_value=False),
                patch("flip.nvflare.components.pt_model_persistor.get_flip_model_id", return_value="model-abc"),
                patch("flip.nvflare.components.pt_model_persistor.load_checkpoint") as mock_load,
                patch("nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="L"),
            ):
                p.load_model(fl_ctx)

            mock_load.assert_not_called()
            p.log_error.assert_called()
            assert "not found" in str(p.log_error.call_args)

    def test_a_safetensors_backbone_in_the_persistence_format_reaches_the_model(self):
        """Unmocked load (FLIP#2547): the backbone's weights land in the model, not under a "model" key."""
        import torch

        from flip.export.checkpoint import save_safetensors

        with tempfile.TemporaryDirectory() as tmp:
            custom = _write_config(tmp, {"SERVER_CHECKPOINT": "backbone.safetensors"})
            weights = {"layer.weight": torch.full((2, 2), 7.0)}
            save_safetensors(
                {"model": weights, "train_conf": {"train": {"model": "Net"}}},
                os.path.join(custom, "backbone.safetensors"),
            )

            p = _persistor_with_module()
            with patch("nvflare.app_opt.pt.file_model_persistor.PTFileModelPersistor.load_model", return_value="L"):
                p.load_model(_fl_ctx(tmp))

            loaded, kwargs = p.model.load_state_dict.call_args
            assert kwargs == {"strict": False}
            assert loaded[0].keys() == {"layer.weight"}
            assert torch.equal(loaded[0]["layer.weight"], weights["layer.weight"])
