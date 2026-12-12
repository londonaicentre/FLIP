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

"""Probes for the governance questions of FLIP#1107. Spike instrumentation, never production code.

``install()`` patches, once per process:

- ``ConfigComponent.instantiate`` and ``ConfigExpression.evaluate``: every ``_target_`` built and every
  ``$``-expression run (``$import`` goes through ``evaluate`` too), counted per thread, so the two SimEnv
  clients that share one process keep separate counts;
- ``socket.socket.connect``/``connect_ex`` and ``socket.getaddrinfo``: anything that is not loopback is
  recorded and refused, so a bundle that downloads fails loudly instead of quietly succeeding;
- ``torch.load``: every call is recorded with the ``weights_only`` it was given.

Each client writes what it saw to ``$SPIKE_REPORT_DIR/<arm>_<site>.json`` for ``check_reports.py``.
"""

from __future__ import annotations

import functools
import ipaddress
import json
import os
import socket
import threading
import traceback
from pathlib import Path
from typing import Any

_local = threading.local()
_lock = threading.Lock()
_installed = False
NETWORK_EVENTS: list[dict[str, Any]] = []
TORCH_LOADS: list[dict[str, Any]] = []


def _thread_counts() -> dict[str, int]:
    counts = getattr(_local, "counts", None)
    if counts is None:
        counts = _local.counts = {"instantiate": 0, "evaluate": 0}
    return counts


def counts() -> dict[str, int]:
    """Bundle-controlled execution so far on this thread: ``_target_`` instantiations and ``$`` evaluations."""
    return dict(_thread_counts())


def _is_loopback_host(host: Any) -> bool:
    if host is None or host in ("localhost", "", b"localhost"):
        return True
    try:
        return ipaddress.ip_address(host.decode() if isinstance(host, bytes) else host).is_loopback
    except ValueError:
        return False


def _is_local(address: Any) -> bool:
    if isinstance(address, (str, bytes)):  # AF_UNIX
        return True
    return _is_loopback_host(address[0])


def _caller() -> str:
    frames = [f for f in traceback.extract_stack()[:-2] if "spike_guards" not in f.filename]
    return f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "?"


def install() -> None:
    """Patch MONAI, socket and torch once for the whole process. Safe to call from every client."""
    global _installed
    with _lock:
        if _installed:
            return
        _installed = True

        import torch
        from monai.bundle import config_item

        instantiate = config_item.ConfigComponent.instantiate
        evaluate = config_item.ConfigExpression.evaluate

        @functools.wraps(instantiate)
        def counted_instantiate(self: Any, *args: Any, **kwargs: Any) -> Any:
            _thread_counts()["instantiate"] += 1
            return instantiate(self, *args, **kwargs)

        @functools.wraps(evaluate)
        def counted_evaluate(self: Any, *args: Any, **kwargs: Any) -> Any:
            _thread_counts()["evaluate"] += 1
            return evaluate(self, *args, **kwargs)

        config_item.ConfigComponent.instantiate = counted_instantiate  # type: ignore[method-assign]
        config_item.ConfigExpression.evaluate = counted_evaluate  # type: ignore[method-assign]

        connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

        def _refuse(kind: str, target: Any) -> None:
            NETWORK_EVENTS.append({"kind": kind, "target": repr(target), "caller": _caller()})
            raise OSError(f"spike offline guard: refused {kind} to {target!r}")

        def guarded_connect(self: socket.socket, address: Any) -> Any:
            if not _is_local(address):
                _refuse("connect", address)
            return connect(self, address)

        def guarded_connect_ex(self: socket.socket, address: Any) -> Any:
            if not _is_local(address):
                _refuse("connect_ex", address)
            return connect_ex(self, address)

        def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            if not _is_loopback_host(host):
                _refuse("getaddrinfo", host)
            return getaddrinfo(host, *args, **kwargs)

        socket.socket.connect = guarded_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign]
        socket.getaddrinfo = guarded_getaddrinfo

        load = torch.load

        @functools.wraps(load)
        def recorded_load(*args: Any, **kwargs: Any) -> Any:
            TORCH_LOADS.append({"weights_only": kwargs.get("weights_only", "default"), "caller": _caller()})
            return load(*args, **kwargs)

        torch.load = recorded_load


def write_report(arm: str, site: str, **fields: Any) -> None:
    """Merge ``fields`` into this client's report, together with the process-wide network and load events."""
    report_dir = Path(os.environ.get("SPIKE_REPORT_DIR", "reports"))
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"{arm}_{site}.json"
    with _lock:
        report = json.loads(path.read_text()) if path.exists() else {"arm": arm, "site": site}
        report.update(fields)
        report["network_events"] = NETWORK_EVENTS
        report["torch_loads"] = TORCH_LOADS
        path.write_text(json.dumps(report, indent=2, default=str) + "\n")
