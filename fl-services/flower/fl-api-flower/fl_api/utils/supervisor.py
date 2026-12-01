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
so each Flower run gets a SuperLink that admits only its selected trusts' SuperNodes. Every start of the SuperLink
has its own lifetime id, which ``GET {SUPERVISOR_URL}/lifetime`` reports for the SuperLink running now.

A net without ``SUPERVISOR_URL`` runs nothing unless the operator opts out with ``FLOWER_SUPERVISOR_DISABLED=1``:
an unscoped net is a visible choice, never a missing variable.
"""

import json
import os
import urllib.error
import urllib.request
from typing import Any, NamedTuple

from fastapi import HTTPException, status

from fl_api.utils.logger import logger

SUPERVISOR_URL_ENV = "SUPERVISOR_URL"
KEY_ENV = "FLOWER_SUPERVISOR_KEY"
DISABLED_ENV = "FLOWER_SUPERVISOR_DISABLED"
KEY_HEADER = "X-Flower-Supervisor-Key"
# A reset's wait is a function of the slots it registers (reset_timeout_seconds): it covers the supervisor's worst
# case on its defaults, two stops (SIGTERM 10 s, then up to 10 s after SIGKILL) and two waits for the SuperLink to
# answer (SUPERLINK_READY_TIMEOUT_SECONDS, 60 s, overrunning by up to one poll and one check), one being the restart
# after a failure, plus up to 30 s per key it registers. A reset to every key counts the keys fl-api expects the
# supervisor to hold (fl_api/app.py `_reset`).
RESET_TIMEOUT_BASE_SECONDS = 180.0
RESET_TIMEOUT_PER_SLOT_SECONDS = 30.0
# How long fl-api waits for GET /lifetime.
LIFETIME_TIMEOUT_SECONDS = 10.0


class SuperLinkLifetime(NamedTuple):
    """A SuperLink lifetime as the supervisor reports it: its id and node map, null and empty while none is ready;
    ``slots``, the selection a run lifetime was started with, None for an idle one (every key); and ``keys``, the
    slot of every key file the supervisor holds (``read_lifetime`` only)."""

    lifetime: str | None
    nodes: dict[str, str]
    ready: bool
    slots: list[str] | None = None
    keys: tuple[str, ...] = ()


def _slot_list(value: Any) -> list[str] | None:
    """``value`` when it is a list of slot names, else None."""
    if isinstance(value, list) and all(isinstance(slot, str) for slot in value):
        return value
    return None


def reset_timeout_seconds(slots: int) -> float:
    """How long fl-api waits for a reset that registers ``slots`` keys."""
    return RESET_TIMEOUT_BASE_SECONDS + RESET_TIMEOUT_PER_SLOT_SECONDS * slots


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


def reset_superlink(slots: list[str] | None, *, idle_slots: int = 0) -> SuperLinkLifetime:
    """Restart the SuperLink holding exactly the given slots' keys.

    Args:
        slots: The kit slots (``Trust_<N>``) whose SuperNodes the new lifetime admits, or None for every key.
        idle_slots: For ``None``, how many keys fl-api expects the supervisor to register; the wait grows with it.

    Returns:
        The new lifetime: its id and each registered slot's Flower node id.

    Raises:
        HTTPException: 400 when the supervisor refuses the selection (nothing was restarted); 502 when the reset
            failed, the supervisor could not be asked, or it registered a slot that was not asked for. After a 502
            the SuperLink's keys are unknown, and the caller returns it to idle.
    """
    timeout = reset_timeout_seconds(len(slots) if slots is not None else idle_slots)
    try:
        reply = _call("/reset", {"slots": slots}, timeout)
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

    lifetime = reply.get("lifetime") if isinstance(reply, dict) else None
    nodes = reply.get("nodes") if isinstance(reply, dict) else None
    if not isinstance(nodes, dict) or not isinstance(lifetime, str) or not lifetime or "slots" not in reply:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor answered without a lifetime, node map and selection: {reply!r}",
        )
    selection = _slot_list(reply["slots"])
    # The new lifetime must be of the kind asked for: idle for None, else exactly that selection.
    if reply["slots"] is not None if slots is None else selection is None or set(selection) != set(slots):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor started a lifetime for {reply['slots']!r}, not for {slots!r}.",
        )
    registered = {str(slot): str(node_id) for slot, node_id in nodes.items()}
    if slots is not None and (unasked := sorted(set(registered) - set(slots))):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor registered slots the run did not select: {', '.join(unasked)}",
        )
    return SuperLinkLifetime(lifetime, registered, True, selection)


def read_lifetime() -> SuperLinkLifetime:
    """Ask the supervisor which SuperLink lifetime is running now.

    Raises:
        HTTPException: 502 when the supervisor could not be asked or answered with anything but a lifetime.
    """
    try:
        reply = _call("/lifetime", None, LIFETIME_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as err:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor did not report its lifetime ({err.code}): {_detail(err)}",
        ) from err
    fields = reply if isinstance(reply, dict) else {}
    lifetime, nodes, ready = fields.get("lifetime"), fields.get("nodes"), fields.get("ready")
    slots, keys = _slot_list(fields.get("slots")), _slot_list(fields.get("keys"))
    if (
        not isinstance(nodes, dict)
        or not isinstance(ready, bool)
        or (ready and not isinstance(lifetime, str))
        or "slots" not in fields
        or (slots is None and fields["slots"] is not None)
        or keys is None
    ):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor answered without a lifetime: {reply!r}",
        )
    if not ready:
        return SuperLinkLifetime(None, {}, False, None, tuple(keys))
    registered = {str(slot): str(node_id) for slot, node_id in nodes.items()}
    return SuperLinkLifetime(lifetime, registered, True, slots, tuple(keys))


def _call(path: str, body: dict[str, Any] | None, timeout: float) -> Any:
    """Send one request to the supervisor with the key and return its JSON reply.

    Raises:
        urllib.error.HTTPError: The supervisor answered with an error status.
        HTTPException: 502 when the key is unset, or the supervisor did not answer or sent no JSON.
    """
    url = os.getenv(SUPERVISOR_URL_ENV, "").strip().rstrip("/") + path
    key = os.getenv(KEY_ENV, "")
    if not key:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"{KEY_ENV} is not set: the SuperLink's supervisor cannot be asked.",
        )
    headers = {KEY_HEADER: key}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method="GET" if body is None else "POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError:
        raise
    except (OSError, ValueError) as err:  # URLError and timeouts are OSErrors; a body that is not JSON a ValueError
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"The SuperLink's supervisor at {url} did not answer: {err}",
        ) from err


def _detail(err: urllib.error.HTTPError) -> str:
    """The supervisor's ``detail``, or its raw body when it sent no JSON object."""
    body = err.read().decode(errors="replace")
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    return str(parsed.get("detail", body)) if isinstance(parsed, dict) else body
