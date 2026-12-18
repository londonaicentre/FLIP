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

"""Integration coverage of the abort → net release flow against the throwaway Postgres (#787, #2553).

Covers the pre-running abort, an abort of a finished or already-removed job, a Stop that lands
during the submit request, and which net a re-started model's abort asks. The SQL-shaped parts
that pass silently under mocked sessions are the FLScheduler→FLJob join in
``release_net_for_job``, the newest-job lookups (``get_submitted_job``,
``get_net_by_job_id``, ``_run_may_be_live``), and the assumption that ``FLScheduler.job_id``
survives the job's flip to DELETED (so the scheduler is still findable after
``remove_job_from_queue``).
"""

from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from sqlmodel import select

from flip_api.db.models.main_models import FLJob, FLLogs, FLNets, FLScheduler, Model
from flip_api.domain.interfaces.fl import IJobMetaData, IRequiredTrainingInformation
from flip_api.domain.schemas.status import JobStatus, ModelStatus, NetStatus, ProjectStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.fl_services.run_jobs import _recover_stale_busy_schedulers
from flip_api.fl_services.services.fl_scheduler_service import (
    prepare_and_start_training,
    release_net_for_job,
)
from flip_api.fl_services.services.fl_service import abort_model_training, get_submitted_job
from flip_api.fl_services.watch_jobs import JobWatchdog


@pytest.fixture
def scheduled_pre_running_job(session, user_factory, project_factory, model_factory):
    """A model in the pre-running window: INITIATED, job IN_PROGRESS, net BUSY, never submitted.

    Mirrors the state left by ``check_for_available_net`` + ``check_for_queued_jobs`` right
    before ``prepare_and_start_training`` completes: the scheduler is BUSY and pinned to the
    job, but ``fl_backend_job_id`` is still NULL.
    """
    user = user_factory()
    project = project_factory.build(owner_id=user.id, status=ProjectStatus.APPROVED, deleted=False)
    session.add(project)
    session.flush()

    model = model_factory.build(
        project_id=project.id,
        owner_id=user.id,
        status=ModelStatus.INITIATED,
        deleted=False,
    )
    session.add(model)
    session.flush()

    net = FLNets(name=f"net-{uuid4()}", endpoint=f"http://fl-api-{uuid4()}:5000", fl_backend=FLBackend.NVFLARE)
    session.add(net)
    session.flush()

    job = FLJob(model_id=model.id, status=JobStatus.IN_PROGRESS, fl_backend_job_id=None)
    session.add(job)
    session.flush()

    scheduler = FLScheduler(net_id=net.id, status=NetStatus.BUSY, job_id=job.id)
    session.add(scheduler)
    session.commit()

    return {"model": model, "job": job, "scheduler": scheduler, "net": net, "user": user, "project": project}


def test_abort_pre_running_job_deletes_job_and_frees_net(session, scheduled_pre_running_job):
    """Aborting a scheduled-but-never-submitted job DELETEs it and returns the net to AVAILABLE.

    This is the #787 core: the net is freed at once, not left BUSY for the stale-BUSY watchdog.
    """
    ctx = scheduled_pre_running_job

    abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE
    assert scheduler.job_id is None


def test_release_ignores_a_net_busy_with_another_job(session, scheduled_pre_running_job):
    ctx = scheduled_pre_running_job
    other_job = FLJob(model_id=ctx["model"].id, status=JobStatus.DELETED)
    session.add(other_job)
    session.commit()

    assert not release_net_for_job(other_job.id, session)

    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.BUSY, ctx["job"].id)


def test_release_frees_the_net_of_a_deleted_job(session, scheduled_pre_running_job):
    """The net is still released after ``remove_job_from_queue`` has set its job DELETED."""
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    assert job is not None
    job.status = JobStatus.DELETED
    session.commit()

    assert release_net_for_job(ctx["job"].id, session)

    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE
    assert scheduler.job_id is None


def test_abort_re_queued_model_with_job_history_frees_net(session, scheduled_pre_running_job):
    """A second pre-running abort works after a re-queue (abort → STOPPED → INITIATED → abort).

    The re-queue keeps the first attempt's DELETED job row, so the model holds two FLJob rows.
    The lookup must read only the newest row: anything but ValueError or NotFoundError from it
    would fail the abort and leak the BUSY net.
    """
    ctx = scheduled_pre_running_job

    earlier_attempt = FLJob(
        model_id=ctx["model"].id,
        status=JobStatus.DELETED,
        fl_backend_job_id=None,
        created=datetime.utcnow() - timedelta(minutes=5),
    )
    session.add(earlier_attempt)
    session.commit()

    abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE
    assert scheduler.job_id is None


def test_backend_job_id_lookup_returns_newest_job(session, scheduled_pre_running_job):
    """With a stale DELETED row carrying an old backend id, the lookup returns the newest job and its backend id."""
    ctx = scheduled_pre_running_job

    earlier_attempt = FLJob(
        model_id=ctx["model"].id,
        status=JobStatus.DELETED,
        fl_backend_job_id="stale-backend-job-id",
        created=datetime.utcnow() - timedelta(minutes=5),
    )
    session.add(earlier_attempt)
    current = session.get(FLJob, ctx["job"].id)
    assert current is not None
    current.fl_backend_job_id = "current-backend-job-id"
    session.commit()

    assert get_submitted_job(ctx["model"].id, session) == (ctx["job"].id, "current-backend-job-id")


def test_abort_finished_model_leaves_no_activity(session, scheduled_pre_running_job):
    """Deleting a project aborts each finished model: its job is removed and its activity gains nothing.

    The net here no longer points at the finished job, as once it has been released or taken
    another job, so the abort finds no net and has nothing to ask the FL server.
    """
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert scheduler is not None
    job.status = JobStatus.COMPLETED
    job.fl_backend_job_id = "finished-backend-job-id"
    scheduler.status = NetStatus.AVAILABLE
    scheduler.job_id = None
    session.commit()

    abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert not session.exec(select(FLLogs).where(FLLogs.model_id == ctx["model"].id)).all()


def test_abort_finished_model_with_its_fl_server_down(session, scheduled_pre_running_job):
    """A finished job's net stays pinned to it; deleting the model does not need that net's FL server.

    The job is removed, which ends its callback credential, and keeps the time it finished.
    """
    ctx = scheduled_pre_running_job
    finished = datetime(2026, 1, 2, 3, 4, 5)
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert scheduler is not None
    job.status = JobStatus.COMPLETED
    job.completed = finished
    job.fl_backend_job_id = "finished-backend-job-id"
    scheduler.status = NetStatus.AVAILABLE
    session.commit()

    with patch("flip_api.fl_services.services.fl_service.fetch_server_status", return_value=None):
        abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert job.completed == finished
    assert not session.exec(select(FLLogs).where(FLLogs.model_id == ctx["model"].id)).all()


@pytest.mark.parametrize(
    ("job_status", "model_status"),
    [(JobStatus.COMPLETED, ModelStatus.ERROR), (JobStatus.DELETED, ModelStatus.RUNNING)],
    ids=["run-may-outlive-its-job", "earlier-abort-request-failed"],
)
def test_abort_needs_the_fl_server_while_the_run_may_be_live(
    session, scheduled_pre_running_job, job_status, model_status
):
    """With the FL server down the abort fails, and frees nothing, whenever the run may still be going.

    A run can outlive a job completed with its model in ERROR, and a DELETED job whose net is
    still BUSY with it is one whose abort request failed.
    """
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    model = session.get(Model, ctx["model"].id)
    assert job is not None
    assert model is not None
    job.status = job_status
    job.completed = datetime.utcnow()
    job.fl_backend_job_id = "backend-job-id"
    model.status = model_status
    session.commit()

    with (
        patch("flip_api.fl_services.services.fl_service.fetch_server_status", return_value=None),
        pytest.raises(ValueError, match="FL Server not running"),
    ):
        abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == job_status
    assert scheduler is not None
    assert scheduler.status == NetStatus.BUSY
    assert scheduler.job_id == job.id


def test_failed_abort_leaves_the_running_job_for_a_retry(session, scheduled_pre_running_job):
    """A Stop that cannot reach the FL server changes nothing, so the retry still aborts the job."""
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    assert job is not None
    job.fl_backend_job_id = "running-backend-job-id"
    session.commit()
    svc = "flip_api.fl_services.services.fl_service"

    with (
        patch(f"{svc}.fetch_server_status", return_value=None),
        pytest.raises(ValueError, match="FL Server not running"),
    ):
        abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.IN_PROGRESS
    assert scheduler is not None
    assert scheduler.status == NetStatus.BUSY
    assert scheduler.job_id == job.id

    with (
        patch(f"{svc}.fetch_server_status", return_value={"status": "started"}),
        patch(f"{svc}.extract_current_job_data", return_value=object()),
        patch(f"{svc}.abort_job") as abort,
    ):
        abort_model_training(ctx["model"].id, session)

    abort.assert_called_once_with(ctx["net"].endpoint, "running-backend-job-id", study=str(ctx["project"].id))
    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE


@pytest.mark.parametrize("current_net_reused", [False, True], ids=["still-pinned", "net-reused"])
def test_abort_asks_only_the_net_of_the_newest_job(session, scheduled_pre_running_job, current_net_reused):
    """A model started twice can have an old job still pinned to another net: that net is never asked (#2553).

    The backend job id and the net come from the newest job. Once that job's net has taken another
    job there is no net left to ask, and the old job's net never ran this id.
    """
    ctx = scheduled_pre_running_job
    old_net = FLNets(name=f"net-{uuid4()}", endpoint=f"http://fl-api-{uuid4()}:5000", fl_backend=FLBackend.NVFLARE)
    session.add(old_net)
    old_job = FLJob(
        model_id=ctx["model"].id,
        status=JobStatus.COMPLETED,
        fl_backend_job_id="old-backend-job-id",
        created=datetime.utcnow() - timedelta(minutes=5),
    )
    session.add(old_job)
    session.flush()
    session.add(FLScheduler(net_id=old_net.id, status=NetStatus.AVAILABLE, job_id=old_job.id))
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert scheduler is not None
    job.fl_backend_job_id = "current-backend-job-id"
    if current_net_reused:
        scheduler.job_id = None
    session.commit()
    svc = "flip_api.fl_services.services.fl_service"

    with (
        patch(f"{svc}.fetch_server_status", return_value={"status": "started"}) as server,
        patch(f"{svc}.extract_current_job_data", return_value=object()),
        patch(f"{svc}.abort_job") as abort,
    ):
        abort_model_training(ctx["model"].id, session)

    if current_net_reused:
        server.assert_not_called()
        abort.assert_not_called()
    else:
        server.assert_called_once_with(ctx["net"].endpoint)
        abort.assert_called_once_with(ctx["net"].endpoint, "current-backend-job-id", study=str(ctx["project"].id))


def test_abort_deleted_job_on_a_free_net_does_not_need_the_fl_server(session, scheduled_pre_running_job):
    """A finished job that a later Stop removed stays pinned to its free net; deleting the model still works.

    Only a DELETED job whose net is still BUSY with it is one an abort request failed on.
    """
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert scheduler is not None
    job.status = JobStatus.DELETED
    job.completed = datetime.utcnow()
    job.fl_backend_job_id = "finished-backend-job-id"
    scheduler.status = NetStatus.AVAILABLE
    session.commit()

    with patch("flip_api.fl_services.services.fl_service.fetch_server_status", return_value=None):
        abort_model_training(ctx["model"].id, session)

    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert not session.exec(select(FLLogs).where(FLLogs.model_id == ctx["model"].id)).all()


def test_abort_needs_the_fl_server_for_a_removed_job_whose_run_may_outlive_it(session, scheduled_pre_running_job):
    """A job completed with its model in ERROR, then removed by a Stop whose abort failed, may still be running.

    Its net is free, so nothing but the grace rule says the run may be live; a retry with the
    FL server down must fail as it does while the job is still COMPLETED.
    """
    ctx = scheduled_pre_running_job
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    model = session.get(Model, ctx["model"].id)
    assert job is not None
    assert scheduler is not None
    assert model is not None
    job.status = JobStatus.DELETED
    job.completed = datetime.utcnow()
    job.fl_backend_job_id = "backend-job-id"
    scheduler.status = NetStatus.AVAILABLE
    model.status = ModelStatus.ERROR
    session.commit()

    with (
        patch("flip_api.fl_services.services.fl_service.fetch_server_status", return_value=None),
        pytest.raises(ValueError, match="FL Server not running"),
    ):
        abort_model_training(ctx["model"].id, session)


def test_stop_aborts_a_job_submitted_between_its_lookup_and_its_dequeue(session, scheduled_pre_running_job):
    """The submit can return just after a Stop found no backend job id; the Stop then aborts the run (#2553).

    The scheduler's gate may already have passed by then, so the Stop must not dequeue the job
    as if nothing ran. It re-reads the job under a lock and takes the submitted-job path.
    """
    ctx = scheduled_pre_running_job
    svc = "flip_api.fl_services.services.fl_service"
    real_lookup = get_submitted_job
    calls = []

    def lookup_then_submit_returns(model_id, db):
        calls.append(model_id)
        if len(calls) > 1:
            return real_lookup(model_id, db)
        job = db.get(FLJob, ctx["job"].id)
        job.fl_backend_job_id = "late-backend-job-id"
        db.commit()
        raise ValueError("No backend job ID found")

    with (
        patch(f"{svc}.get_submitted_job", side_effect=lookup_then_submit_returns),
        patch(f"{svc}.fetch_server_status", return_value={"status": "started"}),
        patch(f"{svc}.extract_current_job_data", return_value=object()),
        patch(f"{svc}.abort_job") as abort,
    ):
        abort_model_training(ctx["model"].id, session)

    abort.assert_called_once_with(ctx["net"].endpoint, "late-backend-job-id", study=str(ctx["project"].id))
    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE


def _prepare_with_a_stop_mid_submit(session, ctx, abort_error=None):
    """Run the scheduler's prepare and start, with a Stop landing inside the submit request.

    The Stop finds no backend job id, so it removes the job and frees the net without asking the
    server. The submit then returns the run's id ``backend-job-id``.

    Returns:
        tuple: What ``prepare_and_start_training`` returned, and the mock of the abort it sent.
    """
    model_id, job_id = ctx["model"].id, ctx["job"].id
    sched = "flip_api.fl_services.services.fl_scheduler_service"
    svc = "flip_api.fl_services.services.fl_service"

    def stop_lands_mid_submit(*args, **kwargs):
        abort_model_training(model_id, session)
        return "backend-job-id"

    with (
        patch(
            f"{sched}.get_required_training_details",
            return_value=IRequiredTrainingInformation(project_id=str(ctx["project"].id), cohort_query="SELECT 1"),
        ),
        patch(f"{sched}.bundle_nvflare_application", return_value="s3://bundle"),
        patch(f"{sched}.unavailable_clients", return_value=[]),
        patch(f"{sched}.get_bundle_urls", return_value=["url"]),
        patch(f"{svc}.upload_app", return_value={}),
        patch(f"{svc}.http_post", side_effect=stop_lands_mid_submit),
        patch(f"{sched}.abort_job", side_effect=abort_error) as abort,
    ):
        started = prepare_and_start_training(model_id, job_id, [], session)
    return started, abort


def test_stop_during_the_submit_request_aborts_the_run(session, scheduled_pre_running_job):
    """A Stop that lands while the job is being submitted ends with the run aborted on the FL server (#2553)."""
    ctx = scheduled_pre_running_job

    started, abort = _prepare_with_a_stop_mid_submit(session, ctx)

    assert started is False
    abort.assert_called_once_with(ctx["net"].endpoint, "backend-job-id", study=str(ctx["project"].id))
    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert job.fl_backend_job_id == "backend-job-id"
    assert scheduler is not None
    assert scheduler.status == NetStatus.AVAILABLE
    assert scheduler.job_id is None


def test_a_run_whose_abort_failed_holds_its_net_until_it_is_stopped(session, scheduled_pre_running_job):
    """If the run created during a Stop cannot be aborted, its net stays BUSY with the job (#2553).

    The stale-BUSY recovery leaves it so, and a retried Stop reaches the run through it.
    """
    ctx = scheduled_pre_running_job
    svc = "flip_api.fl_services.services.fl_service"

    started, _ = _prepare_with_a_stop_mid_submit(session, ctx, abort_error=httpx.ReadTimeout("slow"))

    assert started is False
    session.expire_all()
    job = session.get(FLJob, ctx["job"].id)
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert job is not None
    assert job.status == JobStatus.DELETED
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.BUSY, job.id)
    failures = session.exec(
        select(FLLogs).where(FLLogs.model_id == ctx["model"].id, FLLogs.success == False)  # noqa: E712
    ).all()
    assert len(failures) == 1
    assert "may still be going" in failures[0].log

    assert _recover_stale_busy_schedulers(session) == 0

    with (
        patch(f"{svc}.fetch_server_status", return_value={"status": "started"}),
        patch(f"{svc}.extract_current_job_data", return_value=object()),
        patch(f"{svc}.abort_job") as abort,
    ):
        abort_model_training(ctx["model"].id, session)

    abort.assert_called_once_with(ctx["net"].endpoint, "backend-job-id", study=str(ctx["project"].id))
    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.AVAILABLE, None)


def test_stopping_a_later_job_does_not_free_the_net_an_earlier_run_holds(session, scheduled_pre_running_job):
    """The model is queued again while its first run still holds a net; stopping the new job leaves that net held."""
    ctx = scheduled_pre_running_job
    _prepare_with_a_stop_mid_submit(session, ctx, abort_error=httpx.ReadTimeout("slow"))
    session.add(FLJob(model_id=ctx["model"].id, status=JobStatus.QUEUED))
    session.commit()

    abort_model_training(ctx["model"].id, session)

    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.BUSY, ctx["job"].id)


def test_the_watchdog_frees_a_held_net_once_its_run_has_ended(session, scheduled_pre_running_job):
    """The job watchdog asks again to abort a held run while it runs, and frees its net once it has ended."""
    ctx = scheduled_pre_running_job
    _prepare_with_a_stop_mid_submit(session, ctx, abort_error=httpx.ReadTimeout("slow"))
    watchdog = JobWatchdog(strikes=3, prepare_timeout=timedelta(minutes=30))
    watch = "flip_api.fl_services.watch_jobs"

    with (
        patch(f"{watch}.list_backend_jobs", return_value=[IJobMetaData(job_id="backend-job-id", status="RUNNING")]),
        patch(f"{watch}.abort_job") as abort,
    ):
        watchdog.tick(session, datetime.utcnow())

    abort.assert_called_once_with(ctx["net"].endpoint, "backend-job-id", str(ctx["project"].id))
    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    assert scheduler is not None
    assert scheduler.status == NetStatus.BUSY

    with patch(f"{watch}.list_backend_jobs", return_value=[IJobMetaData(job_id="backend-job-id", status="STOPPED")]):
        watchdog.tick(session, datetime.utcnow())

    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    model = session.get(Model, ctx["model"].id)
    logs = session.exec(select(FLLogs).where(FLLogs.model_id == ctx["model"].id)).all()
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.AVAILABLE, None)
    assert model is not None
    assert model.status == ModelStatus.STOPPED
    assert any(log.log == "The job for this model has been stopped." and log.success is False for log in logs)


def test_the_watchdog_leaves_a_requeued_model_running_when_an_earlier_stopped_run_ends(
    session, scheduled_pre_running_job
):
    """If the model was queued again before its earlier stopped run finished, settling that run only frees its net."""
    ctx = scheduled_pre_running_job
    _prepare_with_a_stop_mid_submit(session, ctx, abort_error=httpx.ReadTimeout("slow"))
    session.add(
        FLJob(model_id=ctx["model"].id, status=JobStatus.QUEUED, created=datetime.utcnow() + timedelta(seconds=1))
    )
    ctx["model"].status = ModelStatus.INITIATED
    session.commit()
    watchdog = JobWatchdog(strikes=3, prepare_timeout=timedelta(minutes=30))
    watch = "flip_api.fl_services.watch_jobs"

    with patch(f"{watch}.list_backend_jobs", return_value=[IJobMetaData(job_id="backend-job-id", status="STOPPED")]):
        watchdog.tick(session, datetime.utcnow())

    session.expire_all()
    scheduler = session.get(FLScheduler, ctx["scheduler"].id)
    model = session.get(Model, ctx["model"].id)
    logs = session.exec(select(FLLogs).where(FLLogs.model_id == ctx["model"].id)).all()
    assert scheduler is not None
    assert (scheduler.status, scheduler.job_id) == (NetStatus.AVAILABLE, None)
    assert model is not None
    assert model.status == ModelStatus.INITIATED
    assert all(log.log != "The job for this model has been stopped." for log in logs)


def test_abort_stopped_model_ignores_late_results_upload(session, scheduled_pre_running_job):
    """After an abort, a late RESULTS_UPLOADED callback must not overwrite STOPPED (#787).

    The user decision is that a stopped model expects no results; only re-initiation
    (STOPPED → INITIATED) is allowed to move it on.
    """
    from flip_api.model_services.services.model_service import update_model_status

    ctx = scheduled_pre_running_job
    abort_model_training(ctx["model"].id, session)
    update_model_status(ctx["model"].id, ModelStatus.STOPPED, session)

    result = update_model_status(ctx["model"].id, ModelStatus.RESULTS_UPLOADED, session)

    session.expire_all()
    model = session.get(Model, ctx["model"].id)
    assert result == ModelStatus.STOPPED
    assert model is not None
    assert model.status == ModelStatus.STOPPED
