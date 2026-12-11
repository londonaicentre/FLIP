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
# Adapted from
# https://github.com/yoviny/MambaX-Net/blob/main/mambax_net/utilities/train_helpers.py

import gc
import math
from contextlib import nullcontext
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F
from einops import rearrange
from monai.metrics import DiceMetric
from tqdm.auto import tqdm

from app.models import split_deep_supervision_outputs


class AverageMeter:
    """Computes and stores the average and current value, ignoring NaN updates.

    Adapted from MambaX-Net's metrics/utils.py. monai.metrics.CumulativeAverage isn't a drop-in
    replacement: it doesn't skip NaNs and its aggregate() does a distributed all-gather.

    The running values live on the CPU, so it works whatever device the model is on.

    Attributes:
        val (torch.Tensor): Most recently added value (a tensor at reset, a Python float after update() is called).
        avg (torch.Tensor): Running average of all values added so far, excluding NaNs (a tensor
            at reset, a Python float after update() is called).
        sum (torch.Tensor): Running sum of all values added so far, excluding NaNs.
        count (torch.Tensor): Running count of samples represented by non-NaN updates.
        nan_count (torch.Tensor): Number of times update() was called with a NaN value.
    """

    def __init__(self) -> None:
        """Computes and stores the average and current value."""
        self.reset()

    def reset(self) -> None:
        """Resets all statistics."""
        self.val = torch.tensor(0.0)
        self.avg = torch.tensor(0.0)
        self.sum = torch.tensor(0.0)
        self.count = torch.tensor(0)
        self.nan_count = torch.tensor(0)

    def update(self, val: torch.Tensor, n: int = 1) -> None:
        """Updates the meter with the new value.

        Args:
            val (torch.Tensor): The new value to add.
            n (int, optional): The number of samples represented by the new value. Defaults to 1.
        """
        val = val.item()
        self.val = val

        if math.isnan(val):
            self.nan_count += 1

        # sum only if the value is not NaN
        if not math.isnan(val):
            self.sum += val * n
            self.count += n

        if self.count != 0:
            self.avg = (self.sum / self.count).detach().cpu().item()
        else:
            self.avg = float("nan")


def possible_patch_size(
    image_size: tuple[int, int, int],
    suggested_patch_sz: tuple[int, int, int],
    patch_sizes: tuple[int, ...] = (64, 128, 256, 512),
) -> tuple[tuple[int, int], list[tuple[int, int, int]]]:
    """Determines a padded in-plane crop size and the candidate patch sizes it fits

    image_size[1] (the in-plane dimension) is padded up to the next even
    number to give the crop's x/y extent, and each candidate in patch_sizes
    that evenly divides that extent is kept as a possible in-plane patch
    size, paired with the suggested z patch size.

    Adapted from MambaX-Net's nifti_utilities.py.

    Args:
        image_size (tuple[int, int, int]): size of the image
        suggested_patch_sz (tuple[int, int, int]): suggested patch size,
            whose first element (z) is used
        patch_sizes (tuple[int, ...]): candidate in-plane patch sizes to test

    Returns:
        crop_size (tuple[int, int]): padded (x, y) crop size, rounded up to even
        sizes (list[tuple[int, int, int]]): (patch_size, patch_size, z)
            tuples for each candidate patch size that evenly divides the
            padded x/y extent
    """
    x_remainder = image_size[1] % 2

    suggested_z_patch = suggested_patch_sz[0]

    new_x = int(image_size[1] + x_remainder)
    new_y = new_x
    new_z = suggested_z_patch

    sizes = []
    for patch_size in patch_sizes:
        if new_x % patch_size == 0:
            sizes.append((patch_size, patch_size, new_z))
    return (new_x, new_y), sizes


def _to_network_layout(
    batch: dict[str, Any], device: torch.device, dual_scan: bool, channels_last: bool = False
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor | None]:
    """Split the dual-scan mask and move a batch to BCDHW float tensors on device.

    Args:
        batch: Collated batch with "image" and "mask" (B, C, H, W, D).
        device: Target device.
        dual_scan: If True, mask channels 3: are returned as the previous-scan mask.
        channels_last: If True, return tensors in channels_last_3d memory format.

    Returns:
        (image, mask, mask_prev); mask_prev is None unless dual_scan.
    """
    image, mask, mask_prev = batch["image"], batch["mask"], None
    if dual_scan:
        mask, mask_prev = mask[:, :3, ...], mask[:, 3:, ...]

    def _prep(t: torch.Tensor) -> torch.Tensor:
        t = rearrange(t, "b c h w d -> b c d h w").float().to(device)
        return t.contiguous(memory_format=torch.channels_last_3d) if channels_last else t

    return _prep(image), _prep(mask), (_prep(mask_prev) if mask_prev is not None else None)


def train_seg(
    conf: dict[str, Any],
    model: nn.Module,
    optimizer: torch.optim.Optimizer,
    scheduler: torch.optim.lr_scheduler._LRScheduler,
    train_loader: torch.utils.data.DataLoader,
    val_loader: torch.utils.data.DataLoader,
    criterion: nn.Module,
    device: torch.device,
    dual_scan: bool = False,
):
    """Run one training epoch followed by validation for a segmentation model.

    Iterates over train_loader, computes the (optionally deep-supervised) loss via
    criterion, backpropagates with optional bf16 autocast, steps the OneCycle
    scheduler per batch if configured, tracks running Dice metrics (overall/WP/PZ/TZ),
    and tracks per-batch metrics. Then switches the model to
    eval mode and repeats the same forward/metric computation (without backprop) over
    val_loader. Supports dual-scan inputs (mask split into current and
    previous-scan channels) and channels_last_3d memory format when the model's
    parameters are already in that format.

    Args:
        conf (Dict[str, Any]): Training configuration (bf16, deep_supervision, max_norm,
            norm_type, scheduler, etc.).
        model (nn.Module): Segmentation model being trained.
        optimizer (torch.optim.Optimizer): Optimizer for the model parameters.
        scheduler (torch.optim.lr_scheduler._LRScheduler): LR scheduler; stepped per
            batch only when conf["scheduler"] == "OneCycle".
        train_loader (torch.utils.data.DataLoader): Training loader yielding
            {"image", "mask", "accession_id"} batches (monai.data.list_data_collate).
        val_loader (torch.utils.data.DataLoader): Validation loader with the same batch format.
        criterion (nn.Module): Loss function; called with a list of predictions/targets
            when deep supervision is enabled.
        device (torch.device): Device to move batches to.
        dual_scan (bool, optional): If True, splits mask into current and previous-scan
            channels and passes the previous scan mask to the model. Defaults to False.

    Returns:
        Tuple[float, float, Dict[str, float]]: Average training loss, average
        validation loss, and a dict of averaged train/val Dice metrics
        (e.g. "train/mean_dice_avg", "val/wp_dice_avg", ...) plus "train/loss_nan_count" and
        "val/loss_nan_count".

    Raises:
        RuntimeError: If the training loss or gradient norm is NaN/inf (raised before the step).
    """

    def _build_ds_targets(
        target_fullres: torch.Tensor,
        logits_list: list[torch.Tensor] | tuple[torch.Tensor, ...],
    ) -> list[torch.Tensor]:
        """Build one target per deep supervision output.

        DeepSupervisionWrapper expects a list of targets with the same length as
        the list of model outputs. We resize the full-resolution target to each
        output's spatial size using nearest-neighbor interpolation.
        """

        targets: list[torch.Tensor] = []
        with torch.no_grad():
            for pred in logits_list:
                if not isinstance(pred, torch.Tensor) or pred.ndim < 3:
                    targets.append(target_fullres)
                    continue

                # Expect [B, C, *spatial] for both prediction and target.
                if pred.ndim != target_fullres.ndim:
                    targets.append(target_fullres)
                    continue

                pred_spatial = tuple(pred.shape[2:])
                tgt_spatial = tuple(target_fullres.shape[2:])
                if pred_spatial == tgt_spatial:
                    targets.append(target_fullres)
                    continue

                resized = F.interpolate(
                    target_fullres.float(),
                    size=pred_spatial,
                    mode="nearest",
                )
                targets.append(resized.to(dtype=target_fullres.dtype))

        return targets

    model.train()

    # Detect if model uses channels_last_3d (e.g. SwinUNETR, SegMamba)
    _use_cl3d = any(p.is_contiguous(memory_format=torch.channels_last_3d) for p in model.parameters() if p.ndim == 5)

    train_loss = AverageMeter()
    train_mean_dice = AverageMeter()
    train_wp_dice = AverageMeter()
    train_pz_dice = AverageMeter()
    train_tz_dice = AverageMeter()

    train_dice_metric = DiceMetric(include_background=True, reduction="mean")
    train_dice_metric_batch = DiceMetric(include_background=True, reduction="mean_batch")

    train_bar = tqdm(train_loader, total=len(train_loader), disable=None)
    for batch in train_bar:
        image, mask, mask_prev = _to_network_layout(batch, device, dual_scan, channels_last=_use_cl3d)

        optimizer.zero_grad(set_to_none=True)

        amp_context = (
            torch.amp.autocast(device_type="cuda", dtype=torch.bfloat16)
            if conf.get("bf16", True) and device.type == "cuda"
            else nullcontext()
        )
        with amp_context:
            if dual_scan:
                logits = model(image, mask_prev)
            else:
                logits = model(image)

            if conf.get("deep_supervision", True):
                pred_list = split_deep_supervision_outputs(logits)
                loss = criterion(pred_list, _build_ds_targets(mask, pred_list))
                logits = pred_list[0]
            else:
                loss = criterion(logits, mask)

        logits = torch.sigmoid(logits)
        logits = (logits > 0.5).float()

        train_dice_metric(logits.detach(), mask.detach())
        train_dice_metric_batch(logits.detach(), mask.detach())

        # Stop instead of stepping on a NaN/inf loss. There is no GradScaler on the bf16 path to skip
        # a bad step, and FedAvg would average the broken weights into the global model.
        if not torch.isfinite(loss):
            raise RuntimeError(f"non-finite training loss ({loss.item()}) — not stepping the optimizer")
        loss.backward()
        if conf.get("max_norm", 12) is not None:
            torch.nn.utils.clip_grad_norm_(
                model.parameters(), conf.get("max_norm", 12), conf.get("norm_type", 2), error_if_nonfinite=True
            )
        optimizer.step()

        if conf.get("scheduler", "Polynomial") == "OneCycle":
            scheduler.step()

        train_loss.update(loss.detach())

        # Channels follow dataset.MASK_CHANNELS: wg, pz, tz.
        train_metric = train_dice_metric.aggregate()
        train_metric_wp, train_metric_pz, train_metric_tz = train_dice_metric_batch.aggregate().detach()
        train_dice_metric.reset()
        train_dice_metric_batch.reset()
        train_mean_dice.update(train_metric)
        train_wp_dice.update(train_metric_wp)
        train_pz_dice.update(train_metric_pz)
        train_tz_dice.update(train_metric_tz)

        train_bar.set_description(f"average train loss: {train_loss.avg:.5f}")

    model.eval()

    val_loss = AverageMeter()
    val_mean_dice = AverageMeter()
    val_wp_dice = AverageMeter()
    val_pz_dice = AverageMeter()
    val_tz_dice = AverageMeter()

    val_dice_metric = DiceMetric(include_background=True, reduction="mean")
    val_dice_metric_batch = DiceMetric(include_background=True, reduction="mean_batch")

    val_bar = tqdm(val_loader, total=len(val_loader), disable=None)
    for batch in val_bar:
        image, mask, mask_prev = _to_network_layout(batch, device, dual_scan, channels_last=_use_cl3d)

        with torch.no_grad():
            if dual_scan:
                logits = model(image, mask_prev)
            else:
                logits = model(image)

            if conf.get("deep_supervision", True):
                pred_list = split_deep_supervision_outputs(logits)
                loss = criterion(pred_list, _build_ds_targets(mask, pred_list))
                logits = pred_list[0]
            else:
                loss = criterion(logits, mask)

        logits = torch.sigmoid(logits)
        logits = (logits > 0.5).float()

        val_dice_metric(logits.detach(), mask.detach())
        val_dice_metric_batch(logits.detach(), mask.detach())

        val_metric = val_dice_metric.aggregate()
        val_metric_wp, val_metric_pz, val_metric_tz = val_dice_metric_batch.aggregate().detach()
        val_dice_metric.reset()
        val_dice_metric_batch.reset()

        val_loss.update(loss.detach())
        val_mean_dice.update(val_metric)
        val_wp_dice.update(val_metric_wp)
        val_pz_dice.update(val_metric_pz)
        val_tz_dice.update(val_metric_tz)

        val_bar.set_description(f"average val loss: {val_loss.avg:.5f}")

    torch.cuda.empty_cache()
    gc.collect()
    metrics = {
        "train/mean_dice_avg": train_mean_dice.avg,
        "train/wp_dice_avg": train_wp_dice.avg,
        "train/pz_dice_avg": train_pz_dice.avg,
        "train/tz_dice_avg": train_tz_dice.avg,
        "val/mean_dice_avg": val_mean_dice.avg,
        "val/wp_dice_avg": val_wp_dice.avg,
        "val/pz_dice_avg": val_pz_dice.avg,
        "val/tz_dice_avg": val_tz_dice.avg,
        "train/loss_nan_count": int(train_loss.nan_count),
        "val/loss_nan_count": int(val_loss.nan_count),
    }

    return train_loss.avg, val_loss.avg, metrics
