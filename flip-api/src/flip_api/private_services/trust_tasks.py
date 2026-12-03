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

"""Trust ↔ hub private endpoints.

**Identity is the API key.** ``Depends(authenticate_trust)`` returns the resolved
``Trust`` row directly; routes use ``trust.id`` for joins and ``trust.name`` for
logs without an extra DB lookup. The trust-api never has to know its own name —
the hub tells it via the response body, and the trust-api self-checks against an
opt-in ``EXPECTED_TRUST_ID`` from its kit file.
"""

import json
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlmodel import Session, col, select

from flip_api.auth.access_manager import authenticate_trust
from flip_api.db.database import get_session
from flip_api.db.models.main_models import Trust, TrustTask
from flip_api.domain.schemas.private import TaskResultInput, TrustHeartbeatInput, TrustTaskResponse
from flip_api.domain.schemas.status import TaskStatus, TaskType
from flip_api.private_services.imaging_notifications import handle_imaging_task_completed
from flip_api.private_services.receive_cohort_results import _redact_trust_error
from flip_api.private_services.snapshot_notifications import handle_snapshot_task_completed
from flip_api.utils.encryption import aes_key_fingerprint, encrypt, task_context
from flip_api.utils.logger import logger
from flip_api.utils.rate_limiter import limiter
from flip_api.utils.version import build_identity

router = APIRouter(tags=["private_services"])

# Max tasks returned per poll to prevent unbounded responses
PENDING_TASKS_LIMIT = 50


# The task types that run cohort SQL at the trust, so a failure's text can quote its database.
_COHORT_SQL_TASK_TYPES: frozenset[TaskType] = frozenset({TaskType.COHORT_QUERY, TaskType.PERSIST_COHORT})


def _failure_category(reported: str | None) -> str:
    """Reduce a failed cohort task's reported result to what the hub keeps.

    Args:
        reported (str | None): The ``result`` the trust sent: JSON carrying ``error`` and,
            when the failure had one, ``status_code``.

    Returns:
        str: JSON with the error collapsed to a category, and the status code when it is one.
    """
    try:
        result = json.loads(reported) if reported else {}
    except ValueError:
        result = {}
    if not isinstance(result, dict):
        result = {}
    error = result.get("error")
    kept: dict[str, object] = {"error": _redact_trust_error(error if isinstance(error, str) else None)}
    if isinstance(result.get("status_code"), int):
        kept["status_code"] = result["status_code"]
    return json.dumps(kept)


def _trust_identity(trust: Trust) -> dict[str, str]:
    """The identity block embedded in trust-facing response bodies.

    Lets the trust-api log which trust the hub resolved it as, and verify
    that resolution against an opt-in ``EXPECTED_TRUST_ID`` from the kit file.
    """
    return {"trust_id": str(trust.id), "trust_name": trust.name}


# ---------------------------------------------------------------------------
# Core handlers. Each route function below is a thin wrapper that calls one
# of these.
# ---------------------------------------------------------------------------


def _get_pending_tasks(trust: Trust, db: Session) -> dict[str, object]:
    """Return up to ``PENDING_TASKS_LIMIT`` pending tasks for ``trust``, marking them in-progress.

    Args:
        trust (Trust): The authenticated trust.
        db (Session): Database session.

    Returns:
        dict[str, object]: ``{trust_id, trust_name, tasks: [TrustTaskResponse, ...]}``.

    Raises:
        HTTPException: 500 on any DB error.
    """
    logger.debug(f"Trust '{trust.name}' polling for pending tasks")
    try:
        # NOTE: no row-level locking — each trust is assumed to run a single poller replica.
        # If multiple replicas poll concurrently, add .with_for_update(skip_locked=True).
        tasks = db.exec(
            select(TrustTask)
            .where(TrustTask.trust_id == trust.id)
            .where(TrustTask.status == TaskStatus.PENDING)
            .order_by(col(TrustTask.created_at))
            .limit(PENDING_TASKS_LIMIT)
        ).all()

        if not tasks:
            logger.debug(f"No pending tasks for trust '{trust.name}'")
            return {**_trust_identity(trust), "tasks": []}

        now = datetime.now(timezone.utc)
        response: list[TrustTaskResponse] = []
        for task in tasks:
            task.status = TaskStatus.IN_PROGRESS
            task.updated_at = now
            response.append(
                TrustTaskResponse(
                    id=task.id,
                    task_type=task.task_type,
                    # Sealed for this task type: task_type rides beside the payload unauthenticated, so
                    # binding it into the tag is what stops a hop re-targeting the payload at another handler.
                    payload=encrypt(task.payload, context=task_context(task.task_type)),
                    created_at=task.created_at,
                )
            )
        db.commit()
        logger.info(f"Dispatched {len(response)} tasks to trust '{trust.name}'")
        return {**_trust_identity(trust), "tasks": response}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error fetching pending tasks for trust '{trust.name}': {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        )


def _submit_task_result(trust: Trust, task_id: UUID, task_result: TaskResultInput, db: Session) -> dict[str, object]:
    """Record the outcome of a task that this trust owns.

    Args:
        trust (Trust): The authenticated trust.
        task_id (UUID): The task whose result is being submitted.
        task_result (TaskResultInput): The reported outcome.
        db (Session): Database session.

    Returns:
        dict[str, object]: ``{trust_id, trust_name, message}``.

    Raises:
        HTTPException: 404 if the task is missing, 403 if it belongs to a
            different trust, 409 if it is not currently ``IN_PROGRESS``, 500 on
            any other error.
    """
    logger.info(f"Received result for task {task_id} from trust '{trust.name}'")
    try:
        task = db.exec(select(TrustTask).where(TrustTask.id == task_id)).first()
        if task is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task {task_id} not found",
            )
        if task.trust_id != trust.id:
            logger.warning(
                f"Trust '{trust.name}' attempted to submit result for task {task_id} which belongs to a different trust"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Task {task_id} does not belong to trust '{trust.name}'",
            )
        if task.status != TaskStatus.IN_PROGRESS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Task {task_id} is not in progress (current status: {task.status})",
            )

        needs_post_processing = task_result.success and task.task_type in (
            TaskType.CREATE_IMAGING,
            TaskType.PERSIST_COHORT,
        )

        task.status = TaskStatus.COMPLETED if task_result.success else TaskStatus.FAILED
        task.result = task_result.result
        if not task_result.success and task.task_type in _COHORT_SQL_TASK_TYPES:
            task.result = _failure_category(task_result.result)
        task.updated_at = datetime.now(timezone.utc)
        task.needs_post_processing = needs_post_processing
        db.commit()

        # Post-process by type: imaging creation persists status + sends credential emails;
        # cohort snapshots record the frozen-cohort audit row and surface membership drift.
        if needs_post_processing:
            try:
                if task.task_type == TaskType.CREATE_IMAGING:
                    handle_imaging_task_completed(task, db)
                else:
                    handle_snapshot_task_completed(task, db)
                task.needs_post_processing = False
                db.commit()
            except Exception as post_err:
                logger.error(
                    f"Failed post-processing for {task.task_type} task {task_id}: {post_err}. "
                    "The stale task recovery job will retry this."
                )

        logger.info(f"Task {task_id} marked as {task.status}")
        return {**_trust_identity(trust), "message": f"Task {task_id} result recorded"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error submitting result for task {task_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        )


def _key_fingerprint_or_none() -> str | None:
    """The hub's AES-key fingerprint for the heartbeat reply, or None when the key cannot be loaded.

    Liveness must not depend on the key: a hub whose key material is unreadable already
    fails every task, and taking the heartbeat down with it would turn one visible fault
    into every trust showing Offline.
    """
    try:
        return aes_key_fingerprint()
    except Exception as e:
        logger.error(f"Could not fingerprint the AES key for the heartbeat reply: {type(e).__name__}: {e}")
        return None


def _record_heartbeat(trust: Trust, db: Session, heartbeat: TrustHeartbeatInput | None = None) -> dict[str, object]:
    """Stamp the trust row with the current UTC time and store any health snapshot.

    Args:
        trust (Trust): The authenticated trust.
        db (Session): Database session.
        heartbeat (TrustHeartbeatInput | None): Optional per-service health snapshot.
            None when the trust-api has no snapshot to send (before its first collection
            cycle, after a failed one, or on its bodyless retry after a 422).

    Returns:
        dict[str, object]: ``{trust_id, trust_name, message, hub_version, aes_key_fingerprint}``.
        The last two (FLIP#1204) let the trust see whether it is current: ``hub_version``
        is the build the hub runs — the release a site upgrade defaults to — and
        ``aes_key_fingerprint`` is a short digest of the hub's key, which the trust
        compares with its own so a kit whose key was rotated under it is reported from
        the trust's ``/health`` instead of by every task failing to decrypt.

    Raises:
        HTTPException: 500 on any error.
    """
    logger.debug(f"Heartbeat received from trust '{trust.name}'")
    try:
        trust.last_heartbeat = datetime.now(timezone.utc)
        if heartbeat is not None:
            trust.services_health = heartbeat.model_dump(mode="json")["services"]
            # Server-stamped: the payload's collected_at is never trusted for staleness.
            trust.services_health_at = datetime.now(timezone.utc)
        db.commit()
        return {
            **_trust_identity(trust),
            "message": "Heartbeat recorded",
            "hub_version": build_identity(),
            "aes_key_fingerprint": _key_fingerprint_or_none(),
        }
    except Exception as e:
        db.rollback()
        logger.error(f"Error recording heartbeat for trust '{trust.name}': {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        )


# ---------------------------------------------------------------------------
# Routes.
# ---------------------------------------------------------------------------


@router.get(
    "/tasks/pending",
    summary="Get pending tasks for the authenticated trust",
    status_code=status.HTTP_200_OK,
)
@limiter.limit("30/minute")
def get_pending_tasks(
    request: Request,
    db: Session = Depends(get_session),
    authenticated_trust: Trust = Depends(authenticate_trust),
) -> dict[str, object]:
    """Poll for queued tasks for the authenticated trust.

    Args:
        request (Request): The FastAPI request, used by the rate limiter.
        db (Session): Database session.
        authenticated_trust (Trust): The trust resolved from the API key.

    Returns:
        dict[str, object]: ``{trust_id, trust_name, tasks: [...]}``. ``tasks`` is
        bounded by ``PENDING_TASKS_LIMIT``; each task's payload is encrypted for
        transport.
    """
    return _get_pending_tasks(authenticated_trust, db)


@router.post(
    "/tasks/{task_id}/result",
    summary="Submit task result",
    status_code=status.HTTP_200_OK,
)
@limiter.limit("60/minute")
def submit_task_result(
    request: Request,
    task_id: UUID,
    task_result: TaskResultInput = Body(...),
    db: Session = Depends(get_session),
    authenticated_trust: Trust = Depends(authenticate_trust),
) -> dict[str, object]:
    """Submit the result of a previously-dispatched task.

    Args:
        request (Request): The FastAPI request, used by the rate limiter.
        task_id (UUID): The task whose result is being submitted.
        task_result (TaskResultInput): The reported outcome.
        db (Session): Database session.
        authenticated_trust (Trust): The trust resolved from the API key.

    Returns:
        dict[str, object]: ``{trust_id, trust_name, message}``.
    """
    return _submit_task_result(authenticated_trust, task_id, task_result, db)


@router.post(
    "/trust/heartbeat",
    summary="Trust heartbeat",
    status_code=status.HTTP_200_OK,
)
@limiter.limit("30/minute")
def trust_heartbeat(
    request: Request,
    body: dict | None = Body(default=None),
    db: Session = Depends(get_session),
    authenticated_trust: Trust = Depends(authenticate_trust),
) -> dict[str, object]:
    """Record a heartbeat for the authenticated trust.

    The snapshot is validated in-hand rather than by the route signature so the
    rejection can be logged **hub-side**, naming the trust. FastAPI's automatic 422
    leaves no application log, and the sender is an unattended process whose own
    logs live inside another institution — so without this, a trust whose telemetry
    is being rejected is indistinguishable, from the hub, from one that never
    reported at all. The 422 itself is preserved: the trust-api sees it and retries
    bodyless, so a bad snapshot still cannot cost the trust its liveness.

    Args:
        request (Request): The FastAPI request, used by the rate limiter.
        body (dict | None): Optional per-service health snapshot; absent when the
            trust-api has no snapshot to send (see ``_record_heartbeat``).
        db (Session): Database session.
        authenticated_trust (Trust): The trust resolved from the API key.

    Returns:
        dict[str, object]: ``{trust_id, trust_name, message, hub_version, aes_key_fingerprint}``
        (see ``_record_heartbeat``).

    Raises:
        HTTPException: 422 when a body is present but is not a valid snapshot.
    """
    heartbeat = None
    if body is not None:
        try:
            heartbeat = TrustHeartbeatInput.model_validate(body)
        except ValidationError as e:
            logger.error(
                f"Rejected health snapshot from trust '{authenticated_trust.name}' "
                f"({authenticated_trust.id}): {e.errors(include_url=False)[:3]}"
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=jsonable_encoder(e.errors(include_url=False)),
            ) from e

    return _record_heartbeat(authenticated_trust, db, heartbeat)
