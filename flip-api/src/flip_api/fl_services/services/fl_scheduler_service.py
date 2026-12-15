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

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

import httpx
from sqlalchemy import Column, exists, or_, update
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from flip_api.config import get_settings
from flip_api.db.models.main_models import (
    FLJob,
    FLJobTrust,
    FLKitSlot,
    FLLogs,
    FLNets,
    FLScheduler,
    Model,
    Queries,
    Trust,
)
from flip_api.domain.interfaces.fl import (
    IJobResponse,
    INetDetails,
    IRequiredTrainingInformation,
    ISchedulerResponse,
)
from flip_api.domain.schemas.status import (
    JobStatus,
    ModelStatus,
    NetStatus,
)
from flip_api.domain.schemas.trusts import UpgradeReportState
from flip_api.domain.schemas.types import FLBackend, FLLogEvent
from flip_api.fl_services.services.fl_service import (
    ResearcherFacingError,
    _raise_if_job_aborted,
    abort_job,
    bundle_flower_application,
    bundle_nvflare_application,
    disable_retired_clients,
    fl_api_is_serving,
    get_bundle_urls,
    start_training,
    unavailable_clients,
)
from flip_api.model_services.services.model_service import add_log, update_model_status, validate_trust_ids
from flip_api.utils.exceptions import DatabaseError, JobAbortedError, NotFoundError
from flip_api.utils.http import fl_api_error_message
from flip_api.utils.logger import logger


def remove_job(job_id: UUID, session: Session) -> None:
    """
    Sets the job status to DELETED and clears the started timestamp.

    Args:
        job_id (UUID): The ID of the job to remove.
        session (Session): SQLModel session.

    Returns:
        None

    Raises:
        flip_api.utils.exceptions.NotFoundError: If no ``FLJob`` exists with the given ID.
        DatabaseError: If the update fails at the DB layer.
    """
    logger.info(f"Reverting job pickup: {job_id}")
    try:
        job = session.get(FLJob, job_id)
        if not job:
            logger.error(f"FLJob with id {job_id} not found")
            raise NotFoundError(f"FLJob with id {job_id} not found")

        job.status = JobStatus.DELETED
        job.started = None

        session.commit()

        logger.info("Reverted job pickup")

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error reverting job pickup: {e}")
        raise DatabaseError("Error reverting job pickup") from e


def requeue_job(job_id: UUID, session: Session) -> bool:
    """
    Put a job that is still being prepared back in the queue, at its old place (FLIP#1962).

    Its ``created`` time is kept, so it is the next job picked up. The UPDATE is conditional on ``IN_PROGRESS``: a job a
    user aborted (DELETED) or the watchdog completed in the meantime stays as it is.

    Args:
        job_id (UUID): The ID of the job.
        session (Session): SQLModel session.

    Returns:
        bool: True when the job is queued again; False when it was no longer being prepared.

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    try:
        result = session.execute(
            update(FLJob)
            .where(col(FLJob.id) == job_id, col(FLJob.status) == JobStatus.IN_PROGRESS)
            .values(status=JobStatus.QUEUED, started=None)
        )
        session.commit()
    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error putting job {job_id} back in the queue: {e}")
        raise DatabaseError("Error putting the job back in the queue") from e
    return result.rowcount == 1  # type: ignore[attr-defined]


def remove_job_from_queue(model_id: UUID, session: Session) -> list[JobStatus]:
    """
    Sets the job status to DELETED for all jobs associated with the given model ID.

    A finished job is removed too, which ends its callback credential (``auth.job_callback.reporting_jobs``). It
    keeps the time it finished.

    Args:
        model_id (UUID): The model ID whose jobs are to be removed.
        session (Session): SQLModel session.

    Returns:
        list[JobStatus]: The status each removed job had, empty when the model had no active job.

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    logger.info(f"Setting job status for model ({model_id}) to {JobStatus.DELETED}")
    try:
        statement = select(FLJob).where(FLJob.model_id == model_id, FLJob.status != JobStatus.DELETED)
        jobs = session.exec(statement).all()

        if not jobs:
            logger.warning(f"No active job found for model id: {model_id}")
            return []

        removed = [job.status for job in jobs]
        for job in jobs:
            job.status = JobStatus.DELETED
            job.completed = job.completed or datetime.utcnow()

        session.commit()
        logger.info("Set job(s) as deleted")

        # Deleting a queued job re-ranks everything behind it.
        log_queue_positions(session)
        return removed

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error removing job from queue: {e}")
        raise DatabaseError("Error removing job from queue") from e


def log_queue_positions(session: Session) -> None:
    """Emit one typed activity row per queued job whose queue position changed.

    The FL queue is ``FLJob`` rows in ``QUEUED`` status, ordered by ``created``
    ascending — exactly the order ``check_for_queued_jobs`` picks from, so
    position 1 is the next model to start when a net frees up. For each queued
    job the last logged ``QUEUE_POSITION`` row is compared (keyed by job id, so
    a re-initiated model always re-logs its first position); a row is written
    only when the position is new or changed, making the function idempotent —
    callers invoke it after any queue mutation without worrying about noise.
    Rows are batched into a single commit so a deep queue never costs O(N)
    commits per mutation.

    Idempotence holds for serialized callers only: emit-on-change is a
    read-then-write with nothing locked, so concurrent calls (the scheduler
    tick on its ``BackgroundScheduler`` thread vs a request thread, or a
    second flip-api replica) can both read the same prior rows and both
    write, leaving duplicate — or transiently contradictory — feed rows.
    That is tolerated: positions are a display nicety and the next mutation
    self-heals. The hub currently runs one flip-api replica with a single
    Uvicorn worker (ECS ``desired_count = 1``, no autoscaling; ``fastapi
    run`` without ``--workers``), so only in-process thread interleaving can
    race. Scaling flip-api out multiplies the emission sites per tick — close
    the race then with ``SELECT ... FOR UPDATE`` on the queued jobs or a
    partial unique index over the ``details`` (job_id, position) pair.

    Positions are a display nicety: any failure is logged, the batch is rolled
    back, and nothing is raised — an emission problem can never wedge the
    scheduler tick or the caller's queue mutation. **Precondition:** call this
    only after the caller has committed its own mutation; the failure-path
    rollback would otherwise discard the caller's uncommitted state.

    Args:
        session (Session): The database session.

    Returns:
        None
    """
    try:
        # id is the tiebreak on identical created timestamps so this ranking,
        # queued_positions_by_model and check_for_queued_jobs can never disagree.
        queued_jobs = session.exec(
            select(FLJob)
            .where(FLJob.status == JobStatus.QUEUED)
            .order_by(cast(Column, FLJob.created).asc(), cast(Column, FLJob.id).asc())
        ).all()
        if not queued_jobs:
            return

        # DISTINCT ON collapses each job's history to its newest row inside
        # Postgres, and only the compared details payload is fetched — a
        # model's QUEUE_POSITION rows accumulate for life (each drain of a
        # depth-N queue writes O(N^2) rows in total), so materialising every
        # historical row as a full ORM object would grow monotonically with
        # usage. If this scan ever shows up in slow-query logs regardless, the
        # next lever is an index on (model_id, event_type) in a future
        # Alembic revision.
        prior_job_id = col(FLLogs.details)["job_id"].astext
        prior_details = session.exec(
            select(cast(Column, FLLogs.details))
            .where(
                col(FLLogs.model_id).in_([job.model_id for job in queued_jobs]),
                FLLogs.event_type == FLLogEvent.QUEUE_POSITION.value,
            )
            .distinct(prior_job_id)
            .order_by(prior_job_id, cast(Column, FLLogs.log_date).desc())
        ).all()
        # Keyed by job id (not model id): a model can hold two QUEUED jobs (no
        # uniqueness on FLJob.model_id), and a model-keyed lookup would let the
        # newest row suppress one job while forcing the other to re-emit forever.
        # setdefault keeps first-seen-newest as defense in depth should the
        # query ever hand back more than one row per job.
        last_details_by_job: dict[str, dict] = {}
        for row_details in prior_details:
            row_job_id = (row_details or {}).get("job_id")
            if isinstance(row_job_id, str):
                last_details_by_job.setdefault(row_job_id, row_details or {})

        emitted = False
        for position, job in enumerate(queued_jobs, start=1):
            if last_details_by_job.get(str(job.id), {}).get("position") == position:
                continue
            # A non-None transaction makes add_log skip its per-row commit; the
            # whole batch lands in the single commit below.
            add_log(
                job.model_id,
                None,
                session,
                event_type=FLLogEvent.QUEUE_POSITION.value,
                details={"position": position, "job_id": str(job.id)},
                transaction=session,
            )
            emitted = True
        if emitted:
            session.commit()
    except Exception:
        logger.exception("Failed to emit queue-position logs")
        try:
            session.rollback()
        except Exception:
            # A session whose rollback failed raises PendingRollbackError on
            # every subsequent use — handed back to run_jobs_core it would fail
            # the training start and wedge the net. invalidate() discards the
            # broken connection without running ROLLBACK on it, leaving the
            # session reusable on a fresh connection.
            logger.exception("Failed to roll back queue-position emission; invalidating session")
            session.invalidate()


def revert_scheduler_pickup(scheduler_id: UUID, session: Session) -> None:
    """
    Sets the scheduler status to AVAILABLE and clears the job_id.

    Args:
        scheduler_id (UUID): The ID of the scheduler to revert.
        session (Session): SQLModel session.

    Returns:
        None

    Raises:
        flip_api.utils.exceptions.NotFoundError: If no ``FLScheduler`` exists with the given ID.
        DatabaseError: If the update fails at the DB layer.
    """
    logger.info("Reverting scheduler pickup")
    try:
        scheduler = session.get(FLScheduler, scheduler_id)
        if not scheduler:
            logger.error(f"FLScheduler with id {scheduler_id} not found")
            raise NotFoundError(f"FLScheduler with id {scheduler_id} not found")

        scheduler.status = NetStatus.AVAILABLE
        scheduler.job_id = None

        session.commit()

        logger.info("Reverted scheduler pickup")

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error reverting scheduler pickup: {e}")
        raise DatabaseError("Error reverting scheduler pickup") from e


def release_scheduler_for_model(model_id: UUID, session: Session) -> int:
    """
    Free any BUSY scheduler still pinned to one of this model's FL jobs.

    ``FLScheduler.job_id`` survives a job's flip to ``DELETED`` (``remove_job`` /
    ``remove_job_from_queue`` only change ``FLJob.status``), so the scheduler is found by joining
    through the model's job rows — no need to capture job ids before dequeueing. Only BUSY
    schedulers are touched, so a scheduler already reassigned to another model's job is never
    released by mistake. Idempotent: no matching scheduler is a no-op.

    Args:
        model_id (UUID): The model whose scheduler pickup should be reverted.
        session (Session): SQLModel session.

    Returns:
        int: Number of schedulers released.

    Raises:
        DatabaseError: If the lookup or the release fails at the DB layer.
    """
    try:
        statement = (
            select(FLScheduler).join(FLJob).where(FLJob.model_id == model_id, FLScheduler.status == NetStatus.BUSY)
        )
        schedulers = session.exec(statement).all()
    except SQLAlchemyError as e:
        logger.error(f"Error looking up BUSY scheduler for model {model_id}: {e}")
        raise DatabaseError("Error looking up BUSY scheduler for model") from e

    for scheduler in schedulers:
        revert_scheduler_pickup(scheduler.id, session)

    return len(schedulers)


def hold_net_for_run(fl_job_id: UUID, endpoint: str, session: Session) -> bool:
    """
    Hold a net for a run the hub has ended but could not abort, so that no other job is started on it.

    The job is set DELETED and the net BUSY with it. The stale-BUSY recovery leaves such a net alone
    (``run_jobs``), a Stop can still reach the run through it (``abort_model_training``), and the job
    watchdog retries the abort and frees the net once the FL server no longer runs the job
    (``watch_jobs``).

    Args:
        fl_job_id (UUID): The job, which has a backend job id.
        endpoint (str): The endpoint of the net the job was submitted to.
        session (Session): SQLModel session.

    Returns:
        bool: False if the net has meanwhile been taken by another job, and so could not be held.

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    try:
        job = session.get(FLJob, fl_job_id)
        if job is not None and job.status != JobStatus.DELETED:
            job.status = JobStatus.DELETED
            job.completed = job.completed or datetime.utcnow()
        scheduler = session.exec(
            select(FLScheduler).join(FLNets).where(FLNets.endpoint == endpoint).with_for_update()
        ).first()
        held = scheduler is not None and (scheduler.status == NetStatus.AVAILABLE or scheduler.job_id == fl_job_id)
        if scheduler is not None and held:
            scheduler.status = NetStatus.BUSY
            scheduler.job_id = fl_job_id
        session.commit()
    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error holding the net on {endpoint} for job {fl_job_id}: {e}")
        raise DatabaseError("Error holding the net for a run") from e
    return held


def release_held_net(scheduler_id: UUID, fl_job_id: UUID, session: Session) -> bool:
    """
    Free a net held for a job, unless it has been freed or has taken another job meanwhile.

    Args:
        scheduler_id (UUID): The net's scheduler.
        fl_job_id (UUID): The job the net was held for.
        session (Session): SQLModel session.

    Returns:
        bool: True when the net was freed.

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    try:
        result = session.execute(
            update(FLScheduler)
            .where(
                col(FLScheduler.id) == scheduler_id,
                col(FLScheduler.job_id) == fl_job_id,
                col(FLScheduler.status) == NetStatus.BUSY,
            )
            .values(status=NetStatus.AVAILABLE, job_id=None)
        )
        session.commit()
    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error freeing the net held for job {fl_job_id}: {e}")
        raise DatabaseError("Error freeing a held net") from e
    return result.rowcount == 1  # type: ignore[attr-defined]


def get_net_by_job_id(job_id: UUID, session: Session) -> INetDetails:
    """
    Get information for the net pinned to a job.

    A net stays pinned to the last job it ran until it takes another or is released.

    Args:
        job_id (UUID): The FL job ID.
        session (Session): SQLModel session.

    Returns:
        INetDetails: Details of the net.

    Raises:
        flip_api.utils.exceptions.NotFoundError: If no net is pinned to the job.
        DatabaseError: If the query fails at the DB layer.
    """
    logger.info("Getting the net endpoint via its job ID...")
    try:
        statement = (
            select(FLNets.endpoint, FLNets.name, FLNets.fl_backend)
            .join(FLScheduler)
            .where(FLScheduler.job_id == job_id)
        )
        result = session.exec(statement).first()

        if not result or not result[0]:
            # Not logged here: a job with no net is the normal case for an abort, and the
            # training start that treats it as a failure logs the exception itself.
            raise NotFoundError(f"Net not found for job ID: {job_id}")

        endpoint, name, fl_backend = result
        # The auto-mapped Enum column yields a real FLBackend at runtime; sqlmodel just types a
        # single-column select as str, so assert the type back.
        return INetDetails(endpoint=endpoint, name=name, fl_backend=cast("FLBackend", fl_backend))

    except SQLAlchemyError as e:
        logger.error(f"Error getting net by job ID: {e}")
        raise DatabaseError("Error getting net by job ID") from e


def get_net_by_id(net_id: UUID, session: Session) -> INetDetails | None:
    """
    Get information for a net by its id.

    Args:
        net_id (UUID): The id of the net.
        session (Session): SQLModel session.

    Returns:
        INetDetails | None: Details of the net, or None if there is no such net.

    Raises:
        DatabaseError: If the query fails at the DB layer.
    """
    try:
        statement = select(FLNets.endpoint, FLNets.name, FLNets.fl_backend).where(FLNets.id == net_id)
        result = session.exec(statement).first()
    except SQLAlchemyError as e:
        logger.error(f"Database error while getting net by id: {e}")
        raise DatabaseError("Database error while getting net by id") from e

    if not result:
        logger.error(f"Net {net_id} could not be found")
        return None
    endpoint, net_name, fl_backend = result
    return INetDetails(endpoint=endpoint, name=net_name, fl_backend=cast("FLBackend", fl_backend))


def get_slot_names_by_trust_ids(trust_ids: list[UUID], session: Session) -> dict[UUID, str]:
    """Map each trust id to the slot_name of its bound FL kit slot.

    The FL protocol identifies participants by the slot identity (the CN baked into the
    kit's cert), which is independent of the trust's display name on the hub. Callers that
    need to talk to / compare against an FL participant must look up the slot name rather
    than using ``Trust.name`` — admin-chosen display names can change without rotating
    the kit, and don't carry into the FL protocol.

    Args:
        trust_ids (list[UUID]): Trust ids to resolve. Empty input → empty mapping.
        session (Session): SQLModel session.

    Returns:
        dict[UUID, str]: ``trust_id → slot_name``. Trusts without an assigned slot are
        absent from the result; callers should treat a miss as "no FL identity yet".
    """
    if not trust_ids:
        return {}
    rows = session.exec(
        select(FLKitSlot.assigned_to_trust_id, FLKitSlot.slot_name).where(
            col(FLKitSlot.assigned_to_trust_id).in_(trust_ids)
        )
    ).all()
    return {trust_id: slot_name for trust_id, slot_name in rows if trust_id is not None}


def get_nets(session: Session) -> list[INetDetails]:
    """
    Fetches all nets from the database.

    Args:
        session (Session): The database session.

    Returns:
        list[INetDetails]: A list of all nets.

    Raises:
        flip_api.utils.exceptions.NotFoundError: If no nets are registered in the database.
        DatabaseError: If the query fails at the DB layer.
    """
    logger.info("Getting net info from db...")
    try:
        statement = select(FLNets.endpoint, FLNets.name, FLNets.fl_backend)
        results = session.exec(statement).all()

        if not results:
            error_message = "No db response returned when querying for nets"
            logger.error(error_message)
            raise NotFoundError(error_message)

        return [
            INetDetails(endpoint=endpoint, name=name, fl_backend=cast("FLBackend", fl_backend))
            for endpoint, name, fl_backend in results
        ]

    except SQLAlchemyError as e:
        logger.error(f"Error getting nets: {e}")
        raise DatabaseError("Error getting nets") from e


def resolve_backend(session: Session, net: INetDetails | None = None) -> FLBackend:
    """Resolve the active FL backend at runtime from the nets (never from a static env var).

    Every net carries a non-null ``fl_backend`` set at seed time from FL_BACKEND. That seeded
    value is canonical — there is no runtime reconciliation — so resolution always reads the DB.

    Args:
        session (Session): SQLModel session (used when no net is given).
        net (INetDetails | None): When given, use this net's backend (the job is already pinned
            to it). When ``None`` (e.g. at model creation, before scheduling), use any net's
            backend — all nets run the same backend in single-backend mode.

    Returns:
        FLBackend: The resolved backend (``nvflare`` or ``flower``).

    Raises:
        ValueError: If no FL nets are registered at all (empty NET_ENDPOINTS / misconfig).
    """
    if net is not None:
        return net.fl_backend

    backend = session.exec(select(FLNets.fl_backend)).first()
    if backend is not None:
        # Auto-mapped Enum column; sqlmodel types the single-column select as str, assert it back.
        return cast("FLBackend", backend)

    raise ValueError(
        "Cannot determine the active FL backend: no FL nets are registered. Check NET_ENDPOINTS and that seeding ran."
    )


def check_for_available_net(session: Session, exclude_net_ids: Collection[UUID] = ()) -> ISchedulerResponse | None:
    """
    Checks for any available nets and marks one as busy if found.

    Args:
        session (Session): The database session.
        exclude_net_ids (Collection[UUID]): Nets not to pick, e.g. ones already found not serving this pass.

    Returns:
        ISchedulerResponse | None: The scheduler response if an available net is found, otherwise None.

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    logger.info("Checking for any available nets...")

    try:
        # Select one available scheduler
        scheduler_stmt = select(FLScheduler).where(FLScheduler.status == NetStatus.AVAILABLE)
        if exclude_net_ids:
            scheduler_stmt = scheduler_stmt.where(col(FLScheduler.net_id).not_in(exclude_net_ids))
        scheduler_stmt = scheduler_stmt.limit(1).with_for_update(skip_locked=True)

        scheduler = session.exec(scheduler_stmt).first()

        if scheduler:
            scheduler.status = NetStatus.BUSY
            session.commit()
            session.refresh(scheduler)
            return ISchedulerResponse(id=scheduler.id, netId=scheduler.net_id)

        return None

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error checking for available net: {e}")
        raise DatabaseError("Error checking for available net") from e


FL_API_OUTAGE_ALERT_AFTER = timedelta(minutes=10)
# When each net's FL API was first found not answering, while jobs wait on it. Process memory is enough: the hub runs
# one flip-api replica (see log_queue_positions), and a restart only resets the clock.
_fl_api_quiet_since: dict[UUID, datetime] = {}
_fl_api_outage_alerted: set[UUID] = set()


def _any_job_queued(session: Session) -> bool:
    try:
        return session.exec(select(FLJob.id).where(FLJob.status == JobStatus.QUEUED).limit(1)).first() is not None
    except SQLAlchemyError as e:
        logger.error(f"Error checking for queued jobs: {e}")
        raise DatabaseError("Error checking for queued jobs") from e


def _note_fl_api_answer(net_id: UUID, net_name: str, serving: bool) -> None:
    """Log a net's FL API going quiet, once at ERROR when that outlasts FL_API_OUTAGE_ALERT_AFTER, and its return."""
    now = datetime.utcnow()
    since = _fl_api_quiet_since.get(net_id)
    if since is None:
        if not serving:
            _fl_api_quiet_since[net_id] = now
            logger.warning(f"{net_name}'s FL API is not answering; queued jobs wait for a pass that finds it serving")
        return
    minutes = int((now - since).total_seconds() // 60)
    if serving:
        del _fl_api_quiet_since[net_id]
        _fl_api_outage_alerted.discard(net_id)
        logger.info(f"{net_name}'s FL API answers again after {minutes} min")
    elif now - since >= FL_API_OUTAGE_ALERT_AFTER and net_id not in _fl_api_outage_alerted:
        _fl_api_outage_alerted.add(net_id)
        logger.error(
            f"{net_name}'s FL API has not answered for {minutes} min, and queued jobs are waiting on it: check the FL "
            "API and its FL server (FLIP#1962)"
        )


def check_for_serving_net(session: Session) -> ISchedulerResponse | None:
    """
    Pick an available net whose FL API answers, marking it busy (FLIP#1962).

    A net whose FL API is starting or restarting (a staging start, a deploy, ECS replacing the task) would fail any
    job handed to it before the job reached it, so it is released for this pass and the next available net is tried.
    No job has been picked up yet, so a queued job simply waits for a pass that finds a serving net. An outage that
    outlasts ``FL_API_OUTAGE_ALERT_AFTER`` is logged once at ERROR, since the jobs behind it wait without an error.

    A net is only probed when a job is waiting: with an empty queue the net is returned as is, and the job pickup
    releases it. A net that cannot be probed (no such net, no endpoint) is also returned as is: that is a
    misconfiguration, and preparing the job reports it as before.

    Args:
        session (Session): The database session.

    Returns:
        ISchedulerResponse | None: The scheduler of a serving net, or None when no available net is serving.

    Raises:
        DatabaseError: If a lookup or update fails at the DB layer.
    """
    if not _any_job_queued(session):
        # Nothing waits on an outage now, so a later one starts its own clock.
        _fl_api_quiet_since.clear()
        _fl_api_outage_alerted.clear()
        return check_for_available_net(session)
    not_serving: list[UUID] = []
    while (scheduler := check_for_available_net(session, exclude_net_ids=not_serving)) is not None:
        net = get_net_by_id(scheduler.netId, session)
        if net is None or not net.endpoint:
            return scheduler
        serving = fl_api_is_serving(net.endpoint, resolve_backend(session, net))
        _note_fl_api_answer(scheduler.netId, net.name, serving)
        if serving:
            return scheduler
        revert_scheduler_pickup(scheduler.id, session)
        not_serving.append(scheduler.netId)
    return None


def _retire_job_with_unapproved_trusts(job: FLJob, scheduler_id: UUID, session: Session) -> None:
    """Retire a queued job whose trusts are not approved for its model, and free the scheduler.

    Args:
        job (FLJob): The queued job at the head of the queue, already loaded in this session.
        scheduler_id (UUID): The scheduler that picked the job up.
        session (Session): The database session.

    Returns:
        None
    """
    logger.error(
        f"Job {job.id} references trust ids not approved for model {job.model_id}; "
        "retiring it so it cannot block the queue"
    )
    job.status = JobStatus.DELETED

    # Commit the retirement on its own, before the bookkeeping below. Everything after this
    # point can raise — add_log rolls the session back and re-raises on failure — and a
    # rollback would discard an uncommitted DELETED, returning the job to QUEUED. It is the
    # globally-earliest queued job, so the next tick would select it again: the FLIP#894
    # wedge, restored by the code meant to end it. Committing here also stops the
    # self-exclusion in the query below depending on autoflush.
    session.commit()

    # A model can have been retried while this older job was waiting in the queue. Do not
    # transition the model to ERROR in that case: update_model_status(ERROR) releases the
    # latest non-deleted job for the model, which would silently complete the valid retry.
    active_job = session.exec(
        select(FLJob.id)
        .where(
            FLJob.model_id == job.model_id,
            col(FLJob.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS)),
        )
        .limit(1)
    ).first()
    if not active_job:
        update_model_status(job.model_id, ModelStatus.ERROR, session)
    add_log(
        job.model_id,
        "Training could not start: the selected trusts are not approved for this model.",
        session,
        success=False,
    )
    session.commit()
    revert_scheduler_pickup(scheduler_id, session)


def _held_by_upgrade(trust: Trust, now: datetime) -> bool:
    """Whether an upgrade keeps jobs off ``trust``: a live lease, or a FAILED attempt no operator has cleared."""
    leased = trust.upgrade_lease_expires_at is not None and trust.upgrade_lease_expires_at > now
    return leased or trust.last_upgrade_state == UpgradeReportState.FAILED


def check_for_queued_jobs(scheduler_id: UUID, session: Session) -> IJobResponse | None:
    """
    Checks for any queued jobs for a given scheduler.

    Args:
        scheduler_id (UUID): The ID of the scheduler to check.
        session (Session): The database session.

    Returns:
        IJobResponse | None: The job response if a queued job is found, otherwise None. Also None
            when the job at the head of the queue is retired for referencing trusts that are not
            approved for its model — it is removed rather than raised on, so the queue drains.

    Raises:
        flip_api.utils.exceptions.NotFoundError: If the scheduler referenced by ``scheduler_id`` cannot be found.
        DatabaseError: If the query or update fails at the DB layer.
    """
    logger.info("Checking for any queued jobs...")

    try:
        # Find the earliest queued job. The id tiebreak on identical created
        # timestamps keeps the pickup order in exact agreement with the ranks
        # shown by log_queue_positions / queued_positions_by_model.
        # A trust that holds an upgrade lease (trust auto-upgrade) is being recreated, and one whose last upgrade
        # FAILED is left half-upgraded on purpose (nothing is rolled back): no job that involves either is assigned
        # until the lease is released or expires, or an operator restores the site and clears the failure in the
        # portal. The job stays QUEUED and the jobs behind it still run.
        held_trust = (
            select(FLJobTrust.fl_job_id)
            .join(Trust, col(Trust.id) == col(FLJobTrust.trust_id))
            .where(col(FLJobTrust.fl_job_id) == col(FLJob.id))
            .where(
                or_(
                    col(Trust.upgrade_lease_expires_at) > datetime.utcnow(),
                    col(Trust.last_upgrade_state) == UpgradeReportState.FAILED,
                )
            )
        )
        job_stmt = (
            select(FLJob)
            .where(FLJob.status == JobStatus.QUEUED)
            .where(~exists(held_trust))
            .order_by(cast(Column, FLJob.created).asc(), cast(Column, FLJob.id).asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )

        job = session.exec(job_stmt).first()

        if not job:
            logger.info("No jobs queued, making the scheduler available again...")
            revert_scheduler_pickup(scheduler_id, session)
            return None

        job_trust_ids = [t.id for t in job.trusts]
        # Take the trusts' row locks, the ones an upgrade claim takes, and look again: a claim that committed
        # after the query above is seen here, and one that has not yet committed makes this wait for it. Either
        # way a job is never assigned to a trust that has just been claimed (the claim re-checks for a running
        # job under the same lock). populate_existing is what makes the re-read actually re-read: `job.trusts`
        # above put these rows in the session, and a FOR UPDATE select returns those cached attributes unless
        # it is told to refresh them, which would let a lease committed in between go unseen.
        if job_trust_ids:
            locked = session.exec(
                select(Trust)
                .where(col(Trust.id).in_(job_trust_ids))
                .order_by(col(Trust.id))
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all()
            now = datetime.utcnow()
            if any(_held_by_upgrade(t, now) for t in locked):
                logger.info("A trust of the next queued job is being upgraded or its upgrade failed, leaving it queued")
                revert_scheduler_pickup(scheduler_id, session)
                return None

        # Update job status and start time
        job.status = JobStatus.IN_PROGRESS
        job.started = datetime.utcnow()

        # Validate trusts. A job that references trusts not approved for its model can never run,
        # so retire it here rather than raising: the raise left the job QUEUED (the status write
        # above rolls back with the transaction), and because this query always picks the
        # globally-earliest queued job, the same unrunnable job was re-selected on every tick and
        # blocked every job behind it, on every net, indefinitely (FLIP#894). initiate_training now
        # rejects these at the boundary, so reaching this branch means a job predating that check
        # or one whose model approvals changed after it was queued.
        if not validate_trust_ids(job.model_id, job_trust_ids, session):
            _retire_job_with_unapproved_trusts(job, scheduler_id, session)
            return None

        # Assign job to scheduler
        scheduler = session.get(FLScheduler, scheduler_id)
        if not scheduler:
            logger.error(f"Scheduler with id {scheduler_id} not found")
            raise NotFoundError(f"Scheduler with id {scheduler_id} not found")

        scheduler.job_id = job.id

        session.commit()

        return IJobResponse(id=job.id, model_id=job.model_id, trust_ids=job_trust_ids)

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error checking for queued jobs: {e}")
        revert_scheduler_pickup(scheduler_id, session)
        raise DatabaseError("Error checking for queued jobs") from e


def offline_trusts_message(trust_names: list[str], net_name: str, fl_backend: FLBackend) -> str:
    """Say which selected trusts were not connected at submission, and what the backend does about it (#1133).

    Args:
        trust_names (list[str]): The hub names of the trusts that were not connected.
        net_name (str): The net the job was submitted to.
        fl_backend (FLBackend): The net's backend.

    Returns:
        str: The model log line.
    """
    waits = (
        "FLARE starts the job once every selected trust is connected. If they have not connected within "
        f"{get_settings().FL_JOB_START_TIMEOUT_MINUTES} minutes, the model fails."
        if fl_backend == FLBackend.NVFLARE
        else "Flower starts the job once as many trusts are connected as were selected."
    )
    return f"Not connected to '{net_name}' when training was submitted: {', '.join(trust_names)}. {waits}"


def _stop_submitted_run(model_id: UUID, fl_job_id: UUID, endpoint: str | None, session: Session) -> bool:
    """
    Abort the run of a job that was submitted but is not to be left running (#2553).

    Args:
        model_id (UUID): The job's model.
        fl_job_id (UUID): The job.
        endpoint (str | None): The endpoint of the net the job was given, None if it was not looked up.
        session (Session): The database session.

    Returns:
        bool: True when the job has no run or its run was aborted. False when the abort failed: the
            net is then held for the run (``hold_net_for_run``), and must not be released.
    """
    fl_backend_job_id = session.exec(select(FLJob.fl_backend_job_id).where(FLJob.id == fl_job_id)).one_or_none()
    if fl_backend_job_id is None or endpoint is None:
        return True

    model = session.get(Model, model_id)
    study = str(model.project_id) if model is not None and model.project_id is not None else None
    try:
        abort_job(endpoint, fl_backend_job_id, study=study)
        logger.info(f"Aborted run {fl_backend_job_id} of job {fl_job_id}, which was not to be left running.")
        return True
    except Exception:
        logger.exception(f"Could not abort run {fl_backend_job_id} of model {model_id} on {endpoint}")

    if not hold_net_for_run(fl_job_id, endpoint, session):
        logger.error(f"The net on {endpoint} took another job; run {fl_backend_job_id} is left on it unwatched.")
    try:
        add_log(
            model_id,
            "The FL server did not confirm that it stopped this model's run, which may still be going. FLIP keeps "
            "asking it to; until then the run's net takes no other job.",
            session,
            success=False,
        )
    except Exception:
        logger.exception(f"Could not log the unconfirmed abort on model {model_id}")
    return False


def prepare_and_start_training(model_id: UUID, fl_job_id: UUID, trust_ids: list[UUID], session: Session) -> bool:
    """
    Prepares and starts the training process for a given model.

    Args:
        model_id (UUID): The ID of the model to train.
        fl_job_id (UUID): The ID of the federated learning job.
        trust_ids (list[UUID]): The trust ids participating in the training. Names are looked up
            from the `trust` table here — at the FL backend boundary, which is the only place
            the FL protocol's name-based addressing matters.
        session (Session): The database session.

    Returns:
        bool: True when the job was submitted to the fl-server and left running. False when it was
            not, and the net is released: a concurrent abort (#787) deleted the job before or during
            prepare (an abort gate at the top of the function catches aborts landed since the pickup
            commit) or during the submit, whose run is then aborted (#2553; if that abort fails, the
            net is held for the run instead, ``hold_net_for_run``); or a request to the FL
            API could not connect (#1962) — it never reached the FL API, so nothing started, and the
            job goes back in the queue for the next pass.

    Raises:
        Exception: If the FL backend is unsupported, the net endpoint cannot be resolved, or
            training fails to start. A selected trust that is not connected is not a failure: it is
            logged on the model and the backend waits for it (#1133). On failure the job is
            removed, the model is marked as errored, a run the submit created is aborted, the net
            is released (held instead if that abort fails), and the original exception is re-raised.
    """
    endpoint: str | None = None
    try:
        logger.debug("Attempting to prepare and start training...")

        # Abort gate (#787): a user abort between the job pickup commit and this tick has
        # already DELETEd the job and released the net — take the clean aborted branch below
        # instead of surfacing the unpinned net as a "Failed to start training" false alarm.
        _raise_if_job_aborted(fl_job_id, session)

        # Resolve the backend from the net this job is pinned to. The value is the net's
        # canonical seeded backend (FLNets.fl_backend), read from the DB, never a boot-time env var.
        try:
            net_details = get_net_by_job_id(fl_job_id, session)
        except NotFoundError:
            # The abort can land between the gate above and this lookup and unpin the net;
            # reclassify if so, otherwise a missing net is a genuine error.
            _raise_if_job_aborted(fl_job_id, session)
            raise
        if not net_details.endpoint:
            raise Exception("Failed to get the net endpoint")
        endpoint = net_details.endpoint

        fl_backend = resolve_backend(session, net_details)

        # NOTE folder structure of the bundle will be different depending on whether it's a FLARE / Flower app
        if fl_backend == FLBackend.NVFLARE:
            # Copies base application + user-uploaded model files into a destination bucket on S3
            dest_bucket_s3_path = bundle_nvflare_application(model_id)
            logger.info(f"Bundled the app for [nvflare] to '{dest_bucket_s3_path}'.")

        elif fl_backend == FLBackend.FLOWER:
            # Copies base application + user-uploaded model files into a destination bucket on S3
            dest_bucket_s3_path = bundle_flower_application(model_id)
            logger.info(f"Bundled the app for [flower] to '{dest_bucket_s3_path}'.")

        else:
            error_msg = f"Unsupported FL backend: {fl_backend}"
            logger.error(error_msg)
            raise Exception(error_msg)

        # Resolve FL kit slot names at the FL boundary. The FL protocol (FLARE/Flower)
        # identifies participants by the CN baked into the kit's cert at provisioning
        # time — that's the slot name, NOT the trust's friendly hub-side name, which the
        # FL server never sees.
        slot_names = list(
            session.exec(select(FLKitSlot.slot_name).where(col(FLKitSlot.assigned_to_trust_id).in_(trust_ids))).all()
        )

        if fl_backend == FLBackend.NVFLARE:
            disable_retired_clients(session, net_details.endpoint)

        # An offline trust does not stop the submission (#1133): the backend waits for it.
        offline_slots = unavailable_clients(slot_names, net_details.endpoint)

        # Get presigned URLs from the files in the destination bucket on S3
        bundle_urls = get_bundle_urls(dest_bucket_s3_path)

        start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            clients=slot_names,
            endpoint=net_details.endpoint,
            bundle_urls=bundle_urls,
            session=session,
            fl_backend=fl_backend,
        )

        add_log(model_id, f"Model training assigned to '{net_details.name}'", session)
        if offline_slots:
            offline = session.exec(
                select(Trust.name)
                .join(FLKitSlot, col(FLKitSlot.assigned_to_trust_id) == Trust.id)
                .where(col(FLKitSlot.slot_name).in_(offline_slots))
            ).all()
            add_log(model_id, offline_trusts_message(list(offline), net_details.name, fl_backend), session)
        return True

    except JobAbortedError:
        # The job stopped being IN_PROGRESS while it was prepared or submitted (a Stop, #787, or
        # the watchdog): not a scheduler error. Abort any run the submit created, then make sure
        # the net is free (usually released already; this is idempotent).
        logger.info(f"Job {fl_job_id} for model {model_id} ended while it was prepared or submitted; not started.")
        if _stop_submitted_run(model_id, fl_job_id, endpoint, session):
            release_scheduler_for_model(model_id, session)
        return False

    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        # The FL API stopped answering after check_for_serving_net found it serving (FLIP#1962). A request that could
        # not connect never reached it, so nothing was started and nothing needs undoing; a retry re-mints the job
        # credential and re-uploads the app, which both FL APIs overwrite. A read timeout is not caught here: that
        # request was sent and may have been acted on.
        requeued = requeue_job(fl_job_id, session)
        if requeued:
            logger.warning(
                f"The FL API could not be reached ({e!r}); job {fl_job_id} for model {model_id} is back in the queue "
                "for the next pass"
            )
        else:
            logger.info(f"Job {fl_job_id} for model {model_id} is no longer being prepared; skipping submission.")
        release_scheduler_for_model(model_id, session)
        if requeued:
            # The pickup moved every queued model up one place; the requeue moves them back.
            log_queue_positions(session)
        return False

    except Exception as e:
        logger.exception("Failed to start training for model %s (job %s)", model_id, fl_job_id)
        # A failed query leaves the transaction aborted; the clean-up below needs a usable session.
        session.rollback()
        # A failure after the submit (the gate's query, a log line) must not leave the run going unwatched.
        run_stopped = _stop_submitted_run(model_id, fl_job_id, endpoint, session)
        if isinstance(e, httpx.HTTPStatusError):
            error_message = fl_api_error_message(e)
        elif isinstance(e, ResearcherFacingError):
            error_message = str(e)
        else:
            error_message = f"Training could not be started; the platform team has the details (job {fl_job_id})."
        remove_job(fl_job_id, session)
        add_log(model_id, error_message, session, success=False)
        update_model_status(model_id, ModelStatus.ERROR, session)
        # update_model_status(ERROR) can't free the net (its scheduler lookup only considers
        # non-DELETED jobs and remove_job just DELETEd this one), so release it explicitly,
        # unless it is held for a run that could not be aborted.
        if run_stopped:
            release_scheduler_for_model(model_id, session)

        logger.debug("Reverted job and released scheduler pickup")
        raise


def get_required_training_details(model_id: UUID, session: Session) -> IRequiredTrainingInformation:
    """
    Fetches the necessary details for training a model, including the project ID and the latest cohort query.

    Args:
        model_id (UUID): The ID of the model to train.
        session (Session): The database session.

    Returns:
        IRequiredTrainingInformation: The required training information.

    Raises:
        flip_api.utils.exceptions.NotFoundError: If the model or its associated cohort query cannot be found.
        DatabaseError: If the query fails at the DB layer.
    """
    logger.info(f"Getting required details for training for model: {model_id}")

    try:
        # Fetch the model and associated project ID
        model = session.exec(select(Model).where(Model.id == model_id)).first()
        if not model:
            raise NotFoundError(f"Model with ID {model_id} not found")

        project_id = model.project_id

        # Fetch the latest query for the project
        latest_query = session.exec(
            select(Queries)
            .where(Queries.project_id == project_id)
            .order_by(cast(Column, Queries.created).desc())
            .limit(1)
        ).first()

        if not latest_query:
            raise NotFoundError("No cohort query found for this project")

        return IRequiredTrainingInformation(project_id=str(project_id), cohort_query=latest_query.query)

    except SQLAlchemyError as e:
        logger.error(f"Error getting required training details: {e}")
        raise DatabaseError("Error getting required training details") from e


def update_fl_scheduler(model_id: UUID, session: Session) -> None:
    """
    Updates the FL job status to COMPLETED and sets the associated scheduler status to AVAILABLE.

    Args:
        model_id (UUID): The ID of the model to update.
        session (Session): The database session.

    Returns:
        None

    Raises:
        DatabaseError: If the update fails at the DB layer.
    """
    try:
        logger.debug(f"Attempting to update the FL job to {JobStatus.COMPLETED} for model: {model_id}")

        # Get the latest non-deleted job for this model. Use created DESC so a
        # model that has been retried (multiple jobs) always releases the
        # scheduler pinned to the most recent job, not a stale earlier one.
        job_stmt = (
            select(FLJob)
            .where(FLJob.model_id == model_id, FLJob.status != JobStatus.DELETED)
            .order_by(cast(Column, FLJob.created).desc())
            .limit(1)
        )
        job = session.exec(job_stmt).first()
        if job:
            job.status = JobStatus.COMPLETED
            job.completed = datetime.utcnow()
            session.add(job)

            # Only query for the scheduler if job is present
            scheduler_stmt = select(FLScheduler).where(FLScheduler.job_id == job.id)
            scheduler = session.exec(scheduler_stmt).first()
            if scheduler:
                scheduler.status = NetStatus.AVAILABLE
                session.add(scheduler)

        session.commit()

        if job:
            # Completing a still-QUEUED job (e.g. a queued model stopped or
            # errored) re-ranks everything behind it; for a job already picked
            # up this normally emits nothing (emit-on-change), though it also
            # self-heals rows a previously failed emission rolled back.
            log_queue_positions(session)

        if job and scheduler:
            logger.info(
                "FL job %s set to COMPLETED, scheduler %s released to AVAILABLE.",
                job.id,
                scheduler.id,
            )
        elif job:
            logger.warning(
                "FL job %s set to COMPLETED, but no scheduler found for job_id=%s "
                "(scheduler may have already been reassigned).",
                job.id,
                job.id,
            )
        else:
            logger.info("No active FL job found for model; scheduler status unchanged.")

    except SQLAlchemyError as e:
        session.rollback()
        logger.error(f"Error updating FL scheduler: {e}")
        raise DatabaseError("Error updating FL scheduler") from e
