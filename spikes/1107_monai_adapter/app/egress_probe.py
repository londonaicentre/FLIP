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

"""A client result filter that records what leaves each site (FLIP#1107 spike).

It sits where ``StatsPrivacy`` (FLIP#1117) and ``StagePercentilePrivacy`` will: a ``DXOFilter`` on the
client's ``TASK_RESULT``, after ``PercentilePrivacy``. Whatever an adapter puts on ``FLModel.meta`` or
``FLModel.metrics`` shows up in ``dxo.meta`` here, so a filter in this slot can rewrite or drop it.
It changes nothing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from nvflare.apis.dxo import DataKind
from nvflare.apis.dxo_filter import DXO, DXOFilter
from nvflare.apis.fl_constant import FLContextKey
from nvflare.apis.fl_context import FLContext
from nvflare.apis.shareable import Shareable
from nvflare.app_common.app_constant import AppConstants


class EgressProbe(DXOFilter):
    def __init__(self) -> None:
        kinds = [DataKind.WEIGHTS, DataKind.WEIGHT_DIFF, DataKind.METRICS]
        super().__init__(supported_data_kinds=kinds, data_kinds_to_filter=kinds)

    def process_dxo(self, dxo: DXO, shareable: Shareable, fl_ctx: FLContext) -> DXO | None:
        path = Path(os.environ.get("SPIKE_REPORT_DIR", "reports")) / "egress.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "arm": os.environ.get("SPIKE_ARM", "?"),
            "site": fl_ctx.get_identity_name(),
            "task": fl_ctx.get_prop(FLContextKey.TASK_NAME),
            "round": shareable.get_header(AppConstants.CURRENT_ROUND),
            "data_kind": dxo.data_kind,
            "meta": {k: v for k, v in dxo.meta.items() if isinstance(v, (int, float, str, dict, list))},
            "n_params": len(dxo.data or {}),
        }
        with path.open("a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        return None
