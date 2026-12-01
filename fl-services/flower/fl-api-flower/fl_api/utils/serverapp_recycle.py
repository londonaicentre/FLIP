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

"""fl-api replaces the ECS ServerApp task around each Flower run (#2162).

The ServerApp container's own supervisor ends it once the run's ServerApp process has gone, but that process runs
the run's code, which shares the container. So on ECS fl-api makes sure from outside: it stops the ServerApp
service's tasks before an upload writes any file of the next bundle, starts a run only once every task of the
service started after the latest stop (an older one is stopped and waited out), and stops the task again when the
run ends. The ECS service starts each replacement.

Enabled when ``SERVERAPP_ECS_CLUSTER`` and ``SERVERAPP_ECS_SERVICE`` are both set (the ECS fl-api task). The Compose
hub sets neither, so there the container's own supervisor is the only thing that replaces it.
"""

import functools
import os
import time
from collections import deque
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, status

from fl_api.utils.logger import logger

if TYPE_CHECKING:
    from mypy_boto3_ecs import ECSClient

CLUSTER_ENV = "SERVERAPP_ECS_CLUSTER"
SERVICE_ENV = "SERVERAPP_ECS_SERVICE"
FRESH_TIMEOUT_ENV = "SERVERAPP_FRESH_TIMEOUT_SECONDS"
FRESH_TIMEOUT_DEFAULT = 180.0
# Fargate gives a stopped task's containers 30 s (no stopTimeout is set) before it kills them; the rest is margin.
STOPPED_TIMEOUT_SECONDS = 120.0
POLL_SECONDS = 3.0
_CONNECT_TIMEOUT_SECONDS = 3
_READ_TIMEOUT_SECONDS = 10
_ATTEMPTS = 2
# The longest one ECS call can take, derived from the client's connect and read timeouts, its attempts and the
# backoff between them (under 2 s): 2 x (3 + 10) + 2 = 28, rounded up. flip-api's fl_service.py counts ECS calls at
# this in its submit wait: keep the two in step.
ECS_CALL_MAX_SECONDS = 30.0
_STOPPED_STATUSES = ("DEPROVISIONING", "STOPPED")

# The tasks this process has stopped, so that one ECS still lists as running is never taken for a fresh one,
# whatever its clock says. Bounded: a run stops one or two.
_stopped_arns: deque[str] = deque(maxlen=64)

# Seams for the tests.
_monotonic = time.monotonic
_sleep = time.sleep


def recycle_enabled() -> bool:
    """Whether fl-api replaces the ServerApp's ECS task around each run, read per call so a test can change it."""
    return bool(os.getenv(CLUSTER_ENV, "").strip() and os.getenv(SERVICE_ENV, "").strip())


@functools.cache
def _ecs_client() -> "ECSClient":
    """The ECS client, created on first use; its region is the task's (``AWS_REGION`` or ``AWS_DEFAULT_REGION``)."""
    config = Config(
        connect_timeout=_CONNECT_TIMEOUT_SECONDS,
        read_timeout=_READ_TIMEOUT_SECONDS,
        retries={"mode": "standard", "total_max_attempts": _ATTEMPTS},
    )
    region = os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or None
    return boto3.client("ecs", region_name=region, config=config)


def _cluster() -> str:
    return os.environ[CLUSTER_ENV].strip()


def _service_tasks(client: "ECSClient", desired: Literal["RUNNING", "STOPPED"]) -> list[str]:
    """The ARNs of the service's tasks whose desired status is ``desired`` (RUNNING includes starting ones)."""
    pages = client.get_paginator("list_tasks").paginate(
        cluster=_cluster(), serviceName=os.environ[SERVICE_ENV].strip(), desiredStatus=desired
    )
    return [arn for page in pages for arn in page["taskArns"]]


def _describe(client: "ECSClient", arns: list[str]) -> tuple[list[Any], list[str]]:
    """The tasks ECS describes, and the ARNs it could not describe."""
    arns = list(dict.fromkeys(arns))
    tasks: list[Any] = []
    failed: list[str] = []
    for start in range(0, len(arns), 100):  # DescribeTasks takes at most 100
        reply = client.describe_tasks(cluster=_cluster(), tasks=arns[start : start + 100])
        tasks += reply["tasks"]
        failed += [failure["arn"] for failure in reply.get("failures", []) if "arn" in failure]
    return tasks, failed


def _stop(client: "ECSClient", arns: list[str]) -> None:
    for arn in arns:
        client.stop_task(cluster=_cluster(), task=arn, reason="FLIP: new run")
        _stopped_arns.append(arn)


def _draining(tasks: list[Any]) -> list[str]:
    """The tasks ECS is stopping whose containers may still run."""
    return [
        t["taskArn"]
        for t in tasks
        if t.get("desiredStatus") != "RUNNING" and t.get("lastStatus") not in _STOPPED_STATUSES
    ]


def _is_fresh(task: Any, after: datetime) -> bool:
    """Whether a task started (or, still starting, was created) after ``after`` and was never stopped by fl-api."""
    if task["taskArn"] in _stopped_arns:
        return False
    when = task.get("startedAt") or task.get("createdAt")
    return when is not None and when > after


def stop_serverapp_tasks(*, wait: bool = False) -> datetime:
    """Stop every task of the ServerApp service; the service then starts a fresh one.

    Args:
        wait: Return only once no stopped task of the service has containers left running (at most
            ``STOPPED_TIMEOUT_SECONDS``), so that nothing written afterwards is seen by them.

    Returns:
        The UTC time just before the tasks were listed: a task started after it never ran beside an earlier run.

    Raises:
        HTTPException: 502 when ECS could not be asked; 503 when a stopped task's containers had not ended in time.
    """
    before = datetime.now(UTC)
    try:
        client = _ecs_client()
        arns = _service_tasks(client, "RUNNING")
        _stop(client, arns)
    except (BotoCoreError, ClientError) as err:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not stop the ServerApp's ECS task: {err}",
        ) from err
    logger.info("Stopped the ServerApp's ECS task(s): %s", ", ".join(arns) or "none was running")
    if wait:
        _wait_until_drained(client, arns)
    return before


def _wait_until_drained(client: "ECSClient", arns: list[str]) -> None:
    """Wait until no task of the service that ECS is stopping, these ``arns`` or an earlier stop's, still runs.

    A task ECS lists or was just asked to stop but cannot describe counts as still running.
    """
    deadline = _monotonic() + STOPPED_TIMEOUT_SECONDS
    while True:
        try:
            tasks, failed = _describe(client, [*arns, *_service_tasks(client, "STOPPED")])
            running = [*_draining(tasks), *failed]
        except (BotoCoreError, ClientError) as err:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not see whether the ServerApp's ECS task has stopped: {err}",
            ) from err
        if not running:
            return
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"The ServerApp's ECS task had not stopped after {STOPPED_TIMEOUT_SECONDS:g} s: {running}",
            )
        _sleep(min(POLL_SECONDS, remaining))


def wait_for_fresh_serverapp(after: datetime, timeout_s: float) -> None:
    """Wait until the ServerApp service runs only tasks started after ``after``, one of them running.

    A task of the service that is not fresh (started at or before ``after``, or stopped by fl-api) is stopped, not
    ignored, and the wait goes on until its containers have ended too, so the run can reach no other task; so does
    a task ECS lists but cannot describe. ECS errors are retried until the deadline.

    Args:
        after: The time the latest ``stop_serverapp_tasks`` returned.
        timeout_s: How long to wait (``SERVERAPP_FRESH_TIMEOUT_SECONDS``).

    Raises:
        HTTPException: 503 when that is not so within ``timeout_s``.
    """
    deadline = _monotonic() + timeout_s
    last_error = ""
    while True:
        try:
            client = _ecs_client()
            tasks, failed = _describe(client, [*_service_tasks(client, "RUNNING"), *_service_tasks(client, "STOPPED")])
            live = [t for t in tasks if t.get("desiredStatus") == "RUNNING"]
            stale = [t["taskArn"] for t in live if not _is_fresh(t, after)]
            if stale:
                logger.info("Stopping ServerApp task(s) older than the last stop: %s", ", ".join(stale))
                _stop(client, stale)
            elif failed:
                logger.info("ECS could not describe ServerApp task(s) %s; looking again.", ", ".join(failed))
            elif not _draining(tasks) and (running := [t for t in live if t.get("lastStatus") == "RUNNING"]):
                logger.info("ServerApp task %s is fresh; the run starts on it.", running[0]["taskArn"])
                return
        except (BotoCoreError, ClientError) as err:
            last_error = f" (last ECS error: {err})"
            logger.warning("Could not look at the ServerApp's ECS tasks: %s", err)
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"The ServerApp service was not running a fresh task alone after {timeout_s:g} s, so the run "
                f"was not started{last_error}.",
            )
        _sleep(min(POLL_SECONDS, remaining))
