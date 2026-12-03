# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

from fastapi import APIRouter

from trust_api.services import fl_enrolment, hub_status
from trust_api.utils.background import dead_background_tasks
from trust_api.utils.version import build_identity

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("")
async def health_check() -> dict[str, object]:
    """
    Health check endpoint for the Trust API

    Reports ``degraded`` when a background service (task poller, health collector)
    has died: the process still answers HTTP, but it has stopped polling the hub
    and/or collecting container health, and a plain "ok" would keep the container
    in rotation while it does nothing.

    Returns:
        dict[str, object]: The service status, its version (the same contract as
        the sibling trust services' /health), any dead background tasks, and what
        the hub said about itself on the last accepted heartbeat — ``hub_version`` (the
        release a site upgrade defaults to), ``hub_key_match`` (whether the AES key this
        process runs with matches the hub's) and ``hub_key_fingerprint`` (the hub's key
        digest, so a refreshed kit can be checked before the recreate). All ``None`` until
        a reply has been seen, after a failed heartbeat, or when a reply omits them or
        carries them as null; ``hub_key_match`` also when this trust's own key cannot be
        fingerprinted.
        The on-prem readiness checklist reads them. ``fl_enrolment`` is ``None`` with FL enrolment
        off, else ``{status, fingerprint, expires_at}`` of the FL client's credential (FLIP#1851):
        the fingerprint is what the operator reads to the hub admin who approves it.
    """
    dead = dead_background_tasks()

    return {
        "status": "degraded" if dead else "ok",
        "version": build_identity(),
        **hub_status.current(),
        "fl_enrolment": fl_enrolment.current(),
        "dead_tasks": sorted(dead),
    }
