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

"""fl-api's client of the SuperLink supervisor (#2162).

The supervisor runs inside the SuperLink container. ``POST {SUPERVISOR_URL}/reset`` restarts the SuperLink, whose
state lives in memory, and registers exactly the SuperNode keys of the slots it is given (``None`` for every key),
so each Flower run gets a SuperLink that admits only its selected trusts' SuperNodes.

A net without ``SUPERVISOR_URL`` runs nothing unless the operator opts out with ``FLOWER_SUPERVISOR_DISABLED=1``:
an unscoped net is a visible choice, never a missing variable.
"""

import json
import os
import urllib.error
import urllib.request
from typing import Any

from fastapi import HTTPException, status

from fl_api.utils.logger import logger

SUPERVISOR_URL_ENV = "SUPERVISOR_URL"
KEY_ENV = "FLOWER_SUPERVISOR_KEY"
DISABLED_ENV = "FLOWER_SUPERVISOR_DISABLED"
KEY_HEADER = "X-Flower-Supervisor-Key"
# Bounds the supervisor's own worst case: stopping the SuperLink, waiting for it to answer, registering each key.
RESET_TIMEOUT_SECONDS = 180.0


def supervisor_enabled() -> bool:
    """Whether this net's SuperLink is supervised, read per call so a test can change it."""
    return bool(os.getenv(SUPERVISOR_URL_ENV, "").strip())


def _opted_out() -> bool:
    return os.getenv(DISABLED_ENV) == "1"


def warn_if_supervision_off() -> None:
    """Report an unsupervised net where an operator looks first: the boot log."""
    if supervisor_enabled():
        return
    if _opted_out():
        logger.warning(
            "%s=1 and %s is not set: Flower runs on this net are not scoped to their selected trusts, and every "
            "SuperNode key registered with the SuperLink can join any run.",
            DISABLED_ENV,
            SUPERVISOR_URL_ENV,
        )
    else:
        logger.error(
            "%s is not set: every Flower submit is refused until it is, or until %s=1 opts this net out of "
            "scoping runs to their selected trusts.",
            SUPERVISOR_URL_ENV,
            DISABLED_ENV,
        )


def require_supervisor_or_opt_out() -> None:
    """Refuse a submit on a net that is neither supervised nor explicitly opted out.

    Raises:
        HTTPException: 503 naming both settings.
    """
    if not supervisor_enabled() and not _opted_out():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"{SUPERVISOR_URL_ENV} is not set, so this net cannot limit a run to its selected trusts. Set it to "
                f"the SuperLink supervisor's address, or set {DISABLED_ENV}=1 to run every job unscoped."
            ),
        )


def reset_superlink(slots: list[str] | None) -> dict[str, str]:
    """Restart the SuperLink holding exactly the given slots' keys.

    Args:
        slots: The kit slots (``Trust_<N>``) whose SuperNodes the new lifetime admits, or None for every key.

    Returns:
        Each registered slot's Flower node id.

    Raises:
        HTTPException: 400 when the supervisor refuses the selection (nothing was restarted); 502 when the reset
            failed, the supervisor could not be asked, or it registered a slot that was not asked for. After a 502
            the SuperLink's keys are unknown, and the caller returns it to idle.
    """
    url = os.getenv(SUPERVISOR_URL_ENV, "").strip().rstrip("/") + "/reset"
    key = os.getenv(KEY_ENV, "")
    if not key:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"{KEY_ENV} is not set: the SuperLink's supervisor cannot be asked to reset it.",
        )
    request = urllib.request.Request(
        url,
        data=json.dumps({"slots": slots}).encode(),
        method="POST",
        headers={"Content-Type": "application/json", KEY_HEADER: key},
    )
    try:
        with urllib.request.urlopen(request, timeout=RESET_TIMEOUT_SECONDS) as response:
            reply: Any = json.load(response)
    except urllib.error.HTTPError as err:
        detail = _detail(err)
        if err.code == status.HTTP_400_BAD_REQUEST:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"The SuperLink's supervisor refused the selection: {detail}",
            ) from err
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor could not reset it ({err.code}): {detail}",
        ) from err
    except (OSError, ValueError) as err:  # URLError and timeouts are OSErrors; a body that is not JSON a ValueError
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor at {url} did not answer: {err}",
        ) from err

    nodes = reply.get("nodes") if isinstance(reply, dict) else None
    if not isinstance(nodes, dict):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor answered without a node map: {reply!r}",
        )
    registered = {str(slot): str(node_id) for slot, node_id in nodes.items()}
    if slots is not None and (unasked := sorted(set(registered) - set(slots))):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor registered slots the run did not select: {', '.join(unasked)}",
        )
    return registered


def _detail(err: urllib.error.HTTPError) -> str:
    """The supervisor's ``detail``, or its raw body when it sent no JSON object."""
    body = err.read().decode(errors="replace")
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    return str(parsed.get("detail", body)) if isinstance(parsed, dict) else body
