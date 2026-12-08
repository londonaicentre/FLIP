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

"""Client-side differential privacy for FLIP's Flower apps.

FLIP's FLARE apps privatise every training result before it leaves the client, via the
``PercentilePrivacy`` result filter wired into ``config_fed_client.json``. This module is the
Flower counterpart: a ``Mod`` that clips the local update to a fixed L2 norm and adds calibrated
Gaussian noise **on the SuperNode**, so the fl-server only ever receives a privatised update.
Unlike the FLARE filter — percentile sparsification with no noise — this is a real
(epsilon, delta) mechanism.

The mechanism is Flower's own ``flwr.clientapp.mod.LocalDpMod``. This module wraps it to add:

* **A config toggle.** Mods are constructed at import time, before ``run_config`` exists, so a bare
  ``LocalDpMod(...)`` bakes its parameters into the module source. Reading them from
  ``context.run_config`` on each call gives the same ergonomics as the FLARE filter's ``off``
  flag: DP-on and DP-off runs use an identical app, with no component added or removed.
* **Fail-closed checks and a clipping report.** A non-finite update or one equal to the global
  model is not released, and the pre-clip norm is logged with a warning when clipping scales the
  update below a tenth (#1754).
* **Failures the hub sees.** A reply ``LocalDpMod`` cannot privatise raises here instead of
  becoming ``LocalDpMod``'s own error reply. That reply answers the app's reply rather than the
  ServerApp's message, so a deployed SuperNode rejects it ("Unexpected source node ID") and the
  round waits out its timeout without hearing of the failure. A raised exception leaves the
  ClientApp as Flower's own error reply, addressed to the ServerApp, which reports it to the hub.

The update must carry floating-point arrays only: ``LocalDpMod`` raises on an integer array such
as BatchNorm's ``num_batches_tracked`` (flwr >= 1.45). Send and load model state with
``flip.flower.model_state``, which keeps those counters on the site. A reply that still carries
them, as one built from the full ``state_dict`` does, has them dropped before the update leaves.

Usage — training only, mirroring the scope of the FLARE filter::

    from flip.flower.privacy import flip_local_dp_mod

    app = ClientApp()

    @app.train(mods=[flip_local_dp_mod])
    def train(msg: Message, context: Context) -> Message:
        ...

Like ``flip.flower.strategy``, importing this module requires the ``flwr`` package (present in the
Flower FL images).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from logging import INFO, WARNING
from typing import Any

import numpy as np
from flwr.app import ArrayRecord, Context, Message
from flwr.clientapp.mod import LocalDpMod
from flwr.clientapp.typing import ClientAppCallable
from flwr.common import MessageType
from flwr.common.logger import log
from flwr.supercore.differential_privacy import get_norm

__all__ = ["LocalDpConfig", "flip_local_dp_mod"]

# ``run_config`` keys, as declared under ``[tool.flwr.app.config]`` in the app's pyproject.toml.
CONFIG_ENABLED = "dp-enabled"
CONFIG_CLIPPING_NORM = "dp-clipping-norm"
CONFIG_SENSITIVITY = "dp-sensitivity"
CONFIG_EPSILON = "dp-epsilon"
CONFIG_DELTA = "dp-delta"

# Clipping that scales an update below this fraction is reported as a WARNING (#1754).
OVER_CLIPPING_SCALE = 0.1


@dataclass(frozen=True)
class LocalDpConfig:
    """Parameters of the local (epsilon, delta) mechanism, with FLIP's defaults.

    The defaults are placeholders, not a defensible privacy budget. ``clipping_norm`` is absolute,
    so size it to the model's update norm, which the mod logs each round (#1754). A real budget
    calibrates ``sensitivity`` to the local dataset (``2 * clipping_norm / |D|`` for an
    average-of-examples update) and accounts for composition across rounds, neither of which this
    mechanism does — each round spends the budget again (#1760).

    Attributes:
        enabled (bool): Whether to privatise the update at all. False makes the mod a pass-through,
            mirroring the ``off`` flag on FLIP's FLARE ``PercentilePrivacy`` filter. Defaults to
            True — DP is on by default.
        clipping_norm (float): L2 norm the update is clipped to before noise is added. Defaults
            to 1.0.
        sensitivity (float): Sensitivity of the local update, i.e. how much one training example
            can move it. Defaults to 1e-4.
        epsilon (float): Privacy budget. Smaller means more privacy and more noise. Defaults
            to 10.0.
        delta (float): Probability that the guarantee fails outright. Defaults to 1e-5.
    """

    enabled: bool = True
    clipping_norm: float = 1.0
    sensitivity: float = 1e-4
    epsilon: float = 10.0
    delta: float = 1e-5

    def __post_init__(self) -> None:
        """Reject parameter values that have no valid mechanism.

        Raises:
            ValueError: If any parameter is outside its permitted range.
        """
        # The isfinite guards are load-bearing: NaN compares False against everything, so a bare
        # range check would wave `nan` through and poison the noise stddev; inf would silently
        # disable clipping (clipping_norm) or zero the noise (epsilon). Delta needs no guard —
        # NaN and inf both fail its interval comparison already.
        if not math.isfinite(self.clipping_norm) or self.clipping_norm <= 0:
            raise ValueError(f"{CONFIG_CLIPPING_NORM} must be positive and finite, got {self.clipping_norm}.")
        if not math.isfinite(self.sensitivity) or self.sensitivity < 0:
            raise ValueError(f"{CONFIG_SENSITIVITY} must be non-negative and finite, got {self.sensitivity}.")
        # Stricter than Flower's LocalDpMod, which permits epsilon == 0 and then divides by it.
        if not math.isfinite(self.epsilon) or self.epsilon <= 0:
            raise ValueError(f"{CONFIG_EPSILON} must be positive and finite, got {self.epsilon}.")
        if not 0 < self.delta < 1:
            raise ValueError(f"{CONFIG_DELTA} must lie in (0, 1), got {self.delta}.")

    @classmethod
    def from_run_config(cls, run_config: Mapping[str, Any]) -> LocalDpConfig:
        """Build a config from a Flower ``run_config``, falling back to the defaults per key.

        Args:
            run_config (Mapping[str, Any]): The app's ``context.run_config``. Keys absent from it
                take this class's default, so an app that declares none still gets DP on.

        Returns:
            LocalDpConfig: The validated configuration for this run.

        Raises:
            ValueError: If a declared key holds a value of the wrong type, or a value outside its
                permitted range.
        """
        defaults = cls()
        return cls(
            enabled=_config_bool(run_config, CONFIG_ENABLED, defaults.enabled),
            clipping_norm=_config_float(run_config, CONFIG_CLIPPING_NORM, defaults.clipping_norm),
            sensitivity=_config_float(run_config, CONFIG_SENSITIVITY, defaults.sensitivity),
            epsilon=_config_float(run_config, CONFIG_EPSILON, defaults.epsilon),
            delta=_config_float(run_config, CONFIG_DELTA, defaults.delta),
        )

    @property
    def noise_stddev(self) -> float:
        """Standard deviation of the Gaussian noise added to the clipped update.

        The analytic Gaussian mechanism's ``sensitivity * sqrt(2 * ln(1.25 / delta)) / epsilon``,
        the same expression Flower's ``LocalDpMod`` uses.

        Returns:
            float: The noise standard deviation, in the units of the model parameters.
        """
        return self.sensitivity * math.sqrt(2 * math.log(1.25 / self.delta)) / self.epsilon


def flip_local_dp_mod(msg: Message, context: Context, call_next: ClientAppCallable) -> Message:
    """Clip and noise the local model update before it leaves the SuperNode.

    Builds Flower's ``LocalDpMod`` from the run config and runs the app through it. Non-training
    messages, disabled configs and error replies all pass straight through. A reply that is not
    exactly one ArrayRecord with the global model's keys raises, so a malformed update is never
    released and the failure reaches the hub.

    Args:
        msg (Message): The message received from the ServerApp, carrying the global arrays.
        context (Context): The ClientApp context; ``run_config`` supplies the DP parameters.
        call_next (ClientAppCallable): The next mod, or the ClientApp itself.

    Returns:
        Message: The reply, with its update clipped and noised unless DP was skipped.

    Raises:
        ValueError: If the DP parameters are invalid, the reply does not carry exactly one
            ArrayRecord with the global model's keys, or the update is non-finite, unchanged from
            the global model or carries a non-floating array.
    """
    # ``@app.train(mods=[...])`` already scopes this to training, but the guard makes the scope
    # structural for an app that instead registers the mod on the whole ClientApp: only training
    # results are privatised, matching the FLARE filter's "train" task scope. Note that a query
    # reply CAN carry an ArrayRecord — an app that serves the model over query must not rely on
    # this mod to privatise it. Message types are "<category>" or "<category>.<action>", so
    # compare the category alone.
    if msg.metadata.message_type.split(".")[0] != MessageType.TRAIN:
        return call_next(msg, context)

    config = LocalDpConfig.from_run_config(context.run_config)
    if not config.enabled:
        # WARNING, not INFO: a raw update leaving the trust is the event an operator audits for.
        log(WARNING, "FLIP local DP is off (%s=false): the update is released unprivatised.", CONFIG_ENABLED)
        return call_next(msg, context)
    if config.noise_stddev == 0.0:
        log(
            WARNING,
            "FLIP local DP noise stddev is 0 (%s=0): the update will be clipped but NOT noised — "
            "clipping alone carries no (epsilon, delta) guarantee.",
            CONFIG_SENSITIVITY,
        )

    def checked_call_next(message: Message, ctx: Context) -> Message:
        reply = call_next(message, ctx)
        if not reply.has_error():
            _check_and_report(message, reply, config)
        return reply

    mod = LocalDpMod(config.clipping_norm, config.sensitivity, config.epsilon, config.delta)
    return mod(msg, context, checked_call_next)


def _check_and_report(msg: Message, reply: Message, config: LocalDpConfig) -> None:
    """Refuse an update ``LocalDpMod`` cannot privatise, and log how hard clipping will bite.

    Runs between the app and ``LocalDpMod``'s clip, and raises for every reply ``LocalDpMod`` would
    turn into an error reply, because that reply cannot be routed (see the module docstring).

    Args:
        msg (Message): The message from the ServerApp; ``LocalDpMod`` has checked it carries one
            ArrayRecord.
        reply (Message): The app's reply, not an error.
        config (LocalDpConfig): This run's DP parameters.

    Raises:
        ValueError: If the reply does not carry exactly one ArrayRecord, its keys differ from the
            global model's, it carries a non-floating array, or its norm is non-finite or zero.
    """
    if len(reply.content.array_records) != 1:
        raise ValueError(
            "FLIP local DP: the reply must carry exactly one ArrayRecord, the model update; it carries "
            f"{len(reply.content.array_records)}."
        )
    global_record = next(iter(msg.content.array_records.values()))
    reply_name, reply_record = next(iter(reply.content.array_records.items()))
    reply_record = _keep_integer_buffers_on_site(global_record, reply_record)
    reply.content[reply_name] = reply_record
    if list(global_record.keys()) != list(reply_record.keys()):
        missing = [k for k in global_record if k not in reply_record]
        unexpected = [k for k in reply_record if k not in global_record]
        raise ValueError(
            "FLIP local DP: the update must carry the global model's keys, in the same order (missing "
            f"{missing}, unexpected {unexpected}). Send it with flip.flower.model_state.exchange_arrays."
        )

    updates = reply_record.to_numpy_ndarrays()
    non_float_keys = [
        k for k, a in zip(reply_record.keys(), updates, strict=True) if not np.issubdtype(a.dtype, np.floating)
    ]
    if non_float_keys:
        raise ValueError(
            f"FLIP local DP: the update carries non-floating arrays ({non_float_keys}), which clipping and "
            "noise cannot privatise. Send model state with flip.flower.model_state.exchange_arrays, which "
            "keeps integer buffers such as num_batches_tracked on the site."
        )
    pre_clip_norm = get_norm(
        [np.subtract(u, b) for u, b in zip(updates, global_record.to_numpy_ndarrays(), strict=True)]
    )
    # min(1, C/nan) is 1, so LocalDpMod would release a NaN update unclipped.
    if not math.isfinite(pre_clip_norm):
        raise ValueError(
            f"FLIP local DP: the update's L2 norm is non-finite ({pre_clip_norm}): training diverged, so the "
            "update is not being released."
        )
    if pre_clip_norm == 0.0:
        raise ValueError(
            "FLIP local DP: the update is identical to the global model (L2 norm 0): did this site train on any "
            "data? Nothing is being released."
        )
    scale = min(1.0, config.clipping_norm / pre_clip_norm)
    log(
        INFO,
        "FLIP local DP: update pre-clip L2 norm %.4f clipped to %.4f (scaled by %.4f); Gaussian noise of "
        "stddev %.3e added.",
        pre_clip_norm,
        config.clipping_norm,
        scale,
        config.noise_stddev,
    )
    if scale < OVER_CLIPPING_SCALE:
        # A smaller learning rate in disguise: the run looks healthy and learns nothing (#1754).
        log(
            WARNING,
            "FLIP local DP: clipping scaled this update by %.4f; raise %s towards the pre-clip norm above.",
            scale,
            CONFIG_CLIPPING_NORM,
        )


def _keep_integer_buffers_on_site(global_record: ArrayRecord, reply_record: ArrayRecord) -> ArrayRecord:
    """The reply without the non-floating entries the global model does not carry.

    The ServerApp sends floating-point state only (``flip.flower.model_state``). An app written
    before that, which replies with the full ``state_dict``, also returns BatchNorm's
    ``num_batches_tracked`` counters. Leaving them out of the reply keeps them on the site, as
    ``exchange_arrays`` does, so that app runs without being uploaded again.

    Args:
        global_record (ArrayRecord): The arrays the ServerApp sent.
        reply_record (ArrayRecord): The app's update. It is not changed: the app may hold the same
            record elsewhere, in ``context.state`` say.

    Returns:
        ArrayRecord: ``reply_record`` itself when nothing is left out, else a copy without those entries.
    """
    local_only = [
        key
        for key, array in reply_record.items()
        if key not in global_record and not np.issubdtype(array.numpy().dtype, np.floating)
    ]
    if not local_only:
        return reply_record
    log(
        INFO,
        "FLIP local DP: %d non-floating entries the global model does not carry (%s, ...) stay on the site; "
        "send the update with flip.flower.model_state.exchange_arrays.",
        len(local_only),
        local_only[0],
    )
    return ArrayRecord({key: array for key, array in reply_record.items() if key not in local_only})


def _config_bool(run_config: Mapping[str, Any], key: str, default: bool) -> bool:
    """Read a boolean from ``run_config``.

    Args:
        run_config (Mapping[str, Any]): The app's run config.
        key (str): Key to read.
        default (bool): Value to use when the key is absent.

    Returns:
        bool: The configured value, or the default.

    Raises:
        ValueError: If the key holds a non-boolean.
    """
    value = run_config.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean, got {value!r}.")
    return value


def _config_float(run_config: Mapping[str, Any], key: str, default: float) -> float:
    """Read a float from ``run_config``, accepting an int for values written without a decimal.

    Args:
        run_config (Mapping[str, Any]): The app's run config.
        key (str): Key to read.
        default (float): Value to use when the key is absent.

    Returns:
        float: The configured value, or the default.

    Raises:
        ValueError: If the key holds something that is not a number. Booleans are rejected even
            though Python treats them as ints.
    """
    value = run_config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{key} must be a number, got {value!r}.")
    return float(value)
