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

from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from flip_api.config import Settings
from flip_api.domain.interfaces.fl import IJobMetaData
from flip_api.domain.schemas.status import FLJobStatus, ModelStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.fl_services import watch_jobs
from flip_api.fl_services.services import fl_service
from flip_api.fl_services.watch_jobs import JobWatchdog, WatchedJob, why_job_is_dead

NOW = datetime(2026, 10, 14, 12, 0, 0)
PREPARE_TIMEOUT = timedelta(minutes=30)


def _job(
    fl_backend_job_id: str | None = "run-1",
    started: datetime | None = NOW - timedelta(hours=1),
    study: str | None = "study-a",
) -> WatchedJob:
    return WatchedJob(
        job_id=uuid4(),
        model_id=uuid4(),
        fl_backend_job_id=fl_backend_job_id,
        started=started,
        net_name="net-1",
        net_endpoint="http://fl-api-net-1:8000",
        study=study,
    )


def _listed(status: FLJobStatus, job_id: str = "run-1") -> list[IJobMetaData]:
    return [IJobMetaData(job_id=job_id, status=status)]


@pytest.mark.parametrize("status", [FLJobStatus.RUNNING, FLJobStatus.PENDING])
def test_a_running_or_waiting_job_is_alive(status):
    # PENDING covers FLARE waiting for resources (#1423), which can last ten scheduler tries.
    assert why_job_is_dead(_job(), _listed(status), NOW, PREPARE_TIMEOUT) is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (FLJobStatus.FAILED, "The FL server on net-1 reports this job failed before it reported a result."),
        (FLJobStatus.STOPPED, "The FL server on net-1 stopped this job before it reported a result."),
        (FLJobStatus.FINISHED, "The FL server on net-1 finished this job, but its result never reached FLIP."),
    ],
)
def test_a_job_the_backend_has_ended_is_dead(status, expected):
    assert why_job_is_dead(_job(), _listed(status), NOW, PREPARE_TIMEOUT) == expected


def test_a_job_the_backend_no_longer_lists_is_dead():
    reason = why_job_is_dead(_job(), _listed(FLJobStatus.RUNNING, job_id="another-run"), NOW, PREPARE_TIMEOUT)

    assert reason == "The FL server on net-1 no longer has this job, for example because it restarted."


def test_an_unreachable_fl_api_says_nothing():
    assert why_job_is_dead(_job(), None, NOW, PREPARE_TIMEOUT) is None


def test_any_live_record_keeps_the_job_alive():
    backend_jobs = _listed(FLJobStatus.FAILED) + _listed(FLJobStatus.RUNNING)

    assert why_job_is_dead(_job(), backend_jobs, NOW, PREPARE_TIMEOUT) is None


START_TIMEOUT = timedelta(minutes=60)


def test_a_job_the_backend_holds_unstarted_past_the_start_timeout_is_dead():
    """FLARE never tries to schedule a job while no client is connected, so it never gives up on it (FLIP#1133)."""
    job = _job(started=NOW - timedelta(minutes=61))

    reason = why_job_is_dead(job, _listed(FLJobStatus.PENDING), NOW, PREPARE_TIMEOUT, START_TIMEOUT)

    assert reason == (
        "The FL server on net-1 did not start this job within 60 minutes, "
        "for example because the selected trusts never connected."
    )


@pytest.mark.parametrize(
    ("status", "minutes_ago", "start_timeout"),
    [
        (FLJobStatus.PENDING, 59, START_TIMEOUT),
        (FLJobStatus.RUNNING, 600, START_TIMEOUT),
        (FLJobStatus.PENDING, 600, None),
    ],
)
def test_a_job_waiting_within_the_start_timeout_or_running_is_alive(status, minutes_ago, start_timeout):
    job = _job(started=NOW - timedelta(minutes=minutes_ago))

    assert why_job_is_dead(job, _listed(status), NOW, PREPARE_TIMEOUT, start_timeout) is None


def test_a_job_still_being_prepared_is_alive():
    job = _job(fl_backend_job_id=None, started=NOW - timedelta(minutes=29))

    assert why_job_is_dead(job, None, NOW, PREPARE_TIMEOUT) is None


def test_a_job_never_submitted_after_the_timeout_is_dead():
    job = _job(fl_backend_job_id=None, started=NOW - timedelta(minutes=31))

    reason = why_job_is_dead(job, None, NOW, PREPARE_TIMEOUT)

    assert reason == "Training never reached the FL server on net-1: it was still being prepared after 30 minutes."


# --- A Flower job's limits grow with its trusts (#2162) ---

CONFIGURED_PREPARE = timedelta(minutes=45)
CONFIGURED_START = timedelta(minutes=60)


def test_an_nvflare_job_keeps_the_configured_limits():
    job = replace(_job(), fl_backend=FLBackend.NVFLARE, trusts=30)

    assert watch_jobs.job_timeouts(job, CONFIGURED_PREPARE, CONFIGURED_START) == (CONFIGURED_PREPARE, CONFIGURED_START)


@pytest.mark.parametrize("trusts", [1, 5, 6, 20, 100])
def test_a_flower_job_is_given_longer_to_reach_its_fl_server_than_upload_and_submit_may_take(trusts):
    """Not failed while the hub still waits for the submit that would start it; the margin is for bundling."""
    job = replace(_job(), fl_backend=FLBackend.FLOWER, trusts=trusts)

    prepare, start = watch_jobs.job_timeouts(job, CONFIGURED_PREPARE, CONFIGURED_START)

    waits = fl_service.UPLOAD_APP_TIMEOUT_SECONDS + fl_service.flower_submit_timeout_seconds(trusts)
    assert prepare.total_seconds() - waits >= 300
    assert prepare >= CONFIGURED_PREPARE
    # A job that reaches its FL server late is still given the configured time to start there.
    assert start is not None
    assert start - prepare >= CONFIGURED_START - CONFIGURED_PREPARE


def test_on_the_defaults_every_flower_job_gets_its_own_limit():
    """The docs say so: about 47 minutes plus 1.5 per trust, past the 30-minute default."""
    configured = timedelta(minutes=Settings.model_fields["FL_JOB_PREPARE_TIMEOUT_MINUTES"].default)
    one, two = (
        watch_jobs.job_timeouts(replace(_job(), fl_backend=FLBackend.FLOWER, trusts=n), configured, None)[0]
        for n in (1, 2)
    )

    assert one > configured
    assert two - one == timedelta(seconds=90)
    assert timedelta(minutes=48) < one < timedelta(minutes=50)


def test_a_flower_job_never_gets_less_than_the_configured_limits():
    job = replace(_job(), fl_backend=FLBackend.FLOWER, trusts=1)

    assert watch_jobs.job_timeouts(job, timedelta(hours=5), timedelta(hours=6)) == (
        timedelta(hours=5),
        timedelta(hours=6),
    )


def test_a_flower_job_with_no_start_limit_still_has_none():
    job = replace(_job(), fl_backend=FLBackend.FLOWER, trusts=20)

    assert watch_jobs.job_timeouts(job, CONFIGURED_PREPARE, None)[1] is None


def test_the_watchdog_gives_each_job_its_own_prepare_limit():
    """An hour into preparing, a 20-trust Flower job may still be waiting for its submit; an NVFLARE job is not."""
    started = NOW - timedelta(minutes=60)
    flower = replace(_job(fl_backend_job_id=None, started=started), fl_backend=FLBackend.FLOWER, trusts=20)
    nvflare = replace(_job(fl_backend_job_id=None, started=started), fl_backend=FLBackend.NVFLARE, trusts=20)
    with (
        patch("flip_api.fl_services.watch_jobs.find_watched_jobs", return_value=[flower, nvflare]),
        patch("flip_api.fl_services.watch_jobs._fail_job", return_value=True),
    ):
        failed = JobWatchdog(strikes=1, prepare_timeout=CONFIGURED_PREPARE).tick(MagicMock(), NOW)

    assert failed == [nvflare.model_id]


@pytest.fixture
def watched():
    job = _job()
    with (
        patch("flip_api.fl_services.watch_jobs.find_watched_jobs", return_value=[job]) as find,
        patch("flip_api.fl_services.watch_jobs.list_backend_jobs") as list_jobs,
        patch("flip_api.fl_services.watch_jobs._fail_job", return_value=True) as fail,
    ):
        yield {"job": job, "find": find, "list_jobs": list_jobs, "fail": fail}


def test_a_dead_job_is_failed_on_the_third_tick(watched):
    watched["list_jobs"].return_value = _listed(FLJobStatus.FAILED)
    watchdog = JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT)

    assert watchdog.tick(MagicMock(), NOW) == []
    assert watchdog.tick(MagicMock(), NOW) == []
    assert watchdog.tick(MagicMock(), NOW) == [watched["job"].model_id]
    watched["fail"].assert_called_once()
    assert watched["fail"].call_args.args[1] == (
        "The FL server on net-1 reports this job failed before it reported a result."
    )


@pytest.mark.parametrize("abort_error", [None, RuntimeError("FL API down")])
def test_the_watchdog_aborts_and_fails_a_job_its_backend_never_started(watched, abort_error):
    """The backend still holds the job, so it is aborted first, or it would start once a trust connects. A failed
    abort does not stop the model being failed."""
    # The fixture's job was picked up an hour ago, so a 30-minute start timeout has passed.
    watched["list_jobs"].return_value = _listed(FLJobStatus.PENDING)
    watchdog = JobWatchdog(strikes=1, prepare_timeout=PREPARE_TIMEOUT, start_timeout=timedelta(minutes=30))

    with patch("flip_api.fl_services.watch_jobs.abort_job", side_effect=abort_error) as abort:
        assert watchdog.tick(MagicMock(), NOW) == [watched["job"].model_id]

    # In the job's own study: the FL API reaches a job only through its study's session (FLIP#1678).
    abort.assert_called_once_with("http://fl-api-net-1:8000", "run-1", "study-a")
    assert "did not start this job within 30 minutes" in watched["fail"].call_args.args[1]


def test_a_job_the_backend_has_ended_is_not_aborted(watched):
    watched["list_jobs"].return_value = _listed(FLJobStatus.FAILED)

    with patch("flip_api.fl_services.watch_jobs.abort_job") as abort:
        JobWatchdog(strikes=1, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    abort.assert_not_called()


def test_a_live_tick_resets_the_count(watched):
    watchdog = JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT)
    for status in (FLJobStatus.FAILED, FLJobStatus.FAILED, FLJobStatus.RUNNING, FLJobStatus.FAILED, FLJobStatus.FAILED):
        watched["list_jobs"].return_value = _listed(status)
        watchdog.tick(MagicMock(), NOW)

    watched["fail"].assert_not_called()


def test_an_unreachable_fl_api_never_fails_a_job(watched):
    # Review Focus 1: an FL API down for many ticks (a redeploy, an outage) fails nothing.
    watched["list_jobs"].return_value = None
    watchdog = JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT)

    for _ in range(10):
        assert watchdog.tick(MagicMock(), NOW) == []
    watched["fail"].assert_not_called()


def test_each_net_is_listed_once_per_tick_with_its_jobs_studies(watched):
    # Each NVFLARE study only shows its own jobs, so the net is asked for every study it runs, once each.
    jobs = [_job(study="study-b"), _job(fl_backend_job_id="run-2", study="study-a"), _job(fl_backend_job_id="run-3")]
    watched["find"].return_value = jobs
    watched["list_jobs"].return_value = _listed(FLJobStatus.RUNNING) + _listed(FLJobStatus.RUNNING, job_id="run-2")

    JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    watched["list_jobs"].assert_called_once_with("http://fl-api-net-1:8000", ["study-a", "study-b"])


def test_a_net_with_only_unsubmitted_jobs_is_not_listed(watched):
    watched["find"].return_value = [_job(fl_backend_job_id=None)]

    JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    watched["list_jobs"].assert_not_called()


def test_a_job_that_ends_on_its_own_is_forgotten(watched):
    watched["list_jobs"].return_value = _listed(FLJobStatus.FAILED)
    watchdog = JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT)
    watchdog.tick(MagicMock(), NOW)
    watchdog.tick(MagicMock(), NOW)

    # Its own terminal callback arrived: the hub no longer watches it.
    watched["find"].return_value = []
    watchdog.tick(MagicMock(), NOW)
    watched["find"].return_value = [watched["job"]]
    watchdog.tick(MagicMock(), NOW)

    watched["fail"].assert_not_called()


def test_the_scheduled_task_ticks_with_the_configured_watchdog():
    watch_jobs._watchdog.cache_clear()
    with (
        patch.object(watch_jobs, "get_settings") as settings,
        patch.object(watch_jobs, "get_engine"),
        patch.object(watch_jobs, "Session"),
        patch.object(watch_jobs.JobWatchdog, "tick") as tick,
    ):
        settings.return_value.FL_JOB_WATCHDOG_STRIKES = 5
        settings.return_value.FL_JOB_PREPARE_TIMEOUT_MINUTES = 45
        settings.return_value.FL_JOB_START_TIMEOUT_MINUTES = 90
        watch_jobs.watch_fl_jobs_scheduled_task()

    tick.assert_called_once()
    assert watch_jobs._watchdog().strikes == 5
    assert watch_jobs._watchdog().prepare_timeout == timedelta(minutes=45)
    assert watch_jobs._watchdog().start_timeout == timedelta(minutes=90)
    watch_jobs._watchdog.cache_clear()


def test_the_scheduled_task_never_raises():
    with (
        patch.object(watch_jobs, "get_engine"),
        patch.object(watch_jobs, "Session", side_effect=RuntimeError("database down")),
    ):
        watch_jobs.watch_fl_jobs_scheduled_task()


def _on_net_2(job: WatchedJob) -> WatchedJob:
    return replace(job, net_name="net-2", net_endpoint="http://fl-api-net-2:8000")


def test_one_net_that_cannot_be_listed_does_not_stop_the_others(watched):
    # A non-HTTP error for one net (here a malformed endpoint) must not disable the watchdog for every net.
    other = _on_net_2(_job(fl_backend_job_id="run-2"))
    watched["find"].return_value = [watched["job"], other]

    def list_jobs(endpoint: str, studies: list[str]) -> list[IJobMetaData]:
        if endpoint == "http://fl-api-net-1:8000":
            raise httpx.InvalidURL("bad endpoint")
        return _listed(FLJobStatus.FAILED, job_id="run-2")

    watched["list_jobs"].side_effect = list_jobs

    failed = JobWatchdog(strikes=1, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    assert failed == [other.model_id]


def test_one_job_that_cannot_be_failed_does_not_stop_the_others(watched):
    other = _job(fl_backend_job_id="run-2")
    watched["find"].return_value = [watched["job"], other]
    watched["list_jobs"].return_value = _listed(FLJobStatus.FAILED) + _listed(FLJobStatus.FAILED, job_id="run-2")
    watched["fail"].side_effect = [RuntimeError("database hiccup"), True]
    session = MagicMock()

    failed = JobWatchdog(strikes=1, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    assert failed == [other.model_id]
    session.rollback.assert_called_once()


def test_a_job_that_could_not_be_failed_is_retried_on_the_next_tick(watched):
    watched["list_jobs"].return_value = _listed(FLJobStatus.FAILED)
    watched["fail"].side_effect = [RuntimeError("database hiccup"), True]
    watchdog = JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT)

    results = [watchdog.tick(MagicMock(), NOW) for _ in range(4)]

    assert results == [[], [], [], [watched["job"].model_id]]


# --- jobs whose abort failed, which still hold their net (#2553) ------------------------------------


@pytest.fixture
def unaborted():
    job = _job()
    with (
        patch("flip_api.fl_services.watch_jobs.find_watched_jobs", return_value=[]),
        patch("flip_api.fl_services.watch_jobs.find_unaborted_jobs", return_value=[job]),
        patch("flip_api.fl_services.watch_jobs.list_backend_jobs") as list_jobs,
        patch("flip_api.fl_services.watch_jobs.abort_job") as abort,
        patch("flip_api.fl_services.watch_jobs.release_net_for_job") as release,
    ):
        yield SimpleNamespace(job=job, list_jobs=list_jobs, abort=abort, release=release)


@pytest.mark.parametrize("status", [FLJobStatus.RUNNING, FLJobStatus.PENDING])
@pytest.mark.parametrize("abort_error", [None, RuntimeError("FL API down")], ids=["aborted", "abort-fails"])
def test_an_unaborted_job_the_backend_still_holds_is_aborted_again(unaborted, status, abort_error):
    unaborted.list_jobs.return_value = _listed(status)
    unaborted.abort.side_effect = abort_error

    JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    unaborted.list_jobs.assert_called_once_with("http://fl-api-net-1:8000", ["study-a"])
    unaborted.abort.assert_called_once_with("http://fl-api-net-1:8000", "run-1", "study-a")
    unaborted.release.assert_not_called()


@pytest.mark.parametrize("listed", [_listed(FLJobStatus.STOPPED), []], ids=["ended", "not-listed"])
def test_the_net_of_an_unaborted_job_is_freed_once_the_backend_has_ended_it(unaborted, listed):
    unaborted.list_jobs.return_value = listed
    session = MagicMock()

    JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    unaborted.abort.assert_not_called()
    unaborted.release.assert_called_once_with(unaborted.job.job_id, session)


def test_an_unaborted_job_keeps_its_net_while_the_fl_api_cannot_say(unaborted):
    unaborted.list_jobs.return_value = None

    JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(MagicMock(), NOW)

    unaborted.abort.assert_not_called()
    unaborted.release.assert_not_called()


def _ended_stop_session(model_status: ModelStatus | None, newest_job_id):
    session = MagicMock()
    model = None if model_status is None else SimpleNamespace(status=model_status)
    model_result = MagicMock()
    model_result.first.return_value = model
    newest_result = MagicMock()
    newest_result.first.return_value = newest_job_id
    session.exec.side_effect = [model_result, newest_result]
    return session


@pytest.mark.parametrize("status", [ModelStatus.INITIATED, ModelStatus.PREPARED, ModelStatus.RUNNING])
@pytest.mark.parametrize("listed", [_listed(FLJobStatus.STOPPED), []], ids=["ended", "not-listed"])
def test_an_ended_stopped_job_sets_a_still_running_model_to_stopped(unaborted, status, listed):
    unaborted.list_jobs.return_value = listed
    session = _ended_stop_session(status, unaborted.job.job_id)

    with (
        patch("flip_api.fl_services.watch_jobs.update_model_status") as update_status,
        patch("flip_api.fl_services.watch_jobs.add_log") as add_log,
    ):
        JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    update_status.assert_called_once_with(unaborted.job.model_id, ModelStatus.STOPPED, session)
    unaborted.release.assert_called_once_with(unaborted.job.job_id, session)
    add_log.assert_called_once_with(
        unaborted.job.model_id, "The job for this model has been stopped.", session, success=False
    )


def test_an_ended_stopped_job_leaves_a_requeued_model_alone(unaborted):
    unaborted.list_jobs.return_value = _listed(FLJobStatus.STOPPED)
    session = _ended_stop_session(ModelStatus.INITIATED, uuid4())

    with (
        patch("flip_api.fl_services.watch_jobs.update_model_status") as update_status,
        patch("flip_api.fl_services.watch_jobs.add_log") as add_log,
    ):
        JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    update_status.assert_not_called()
    add_log.assert_not_called()
    session.rollback.assert_called_once()
    unaborted.release.assert_called_once_with(unaborted.job.job_id, session)


@pytest.mark.parametrize(
    "status",
    [None, ModelStatus.STOPPED, ModelStatus.ERROR, ModelStatus.RESULTS_UPLOADED],
    ids=["missing", "stopped", "error", "results-uploaded"],
)
def test_an_ended_stopped_job_does_not_overwrite_a_terminal_model(unaborted, status):
    unaborted.list_jobs.return_value = _listed(FLJobStatus.STOPPED)
    session = _ended_stop_session(status, unaborted.job.job_id)

    with (
        patch("flip_api.fl_services.watch_jobs.update_model_status") as update_status,
        patch("flip_api.fl_services.watch_jobs.add_log") as add_log,
    ):
        JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    update_status.assert_not_called()
    add_log.assert_not_called()
    session.rollback.assert_called_once()
    unaborted.release.assert_called_once_with(unaborted.job.job_id, session)


def test_one_ended_stopped_job_error_does_not_stop_settling_others(unaborted):
    other = _job(fl_backend_job_id="run-2")
    unaborted.find_unaborted = [unaborted.job, other]
    unaborted.list_jobs.return_value = _listed(FLJobStatus.STOPPED) + _listed(FLJobStatus.STOPPED, job_id="run-2")
    session = MagicMock()
    session.exec.side_effect = [RuntimeError("database hiccup"), MagicMock(first=MagicMock(return_value=None))]

    with patch("flip_api.fl_services.watch_jobs.find_unaborted_jobs", return_value=[unaborted.job, other]):
        JobWatchdog(strikes=3, prepare_timeout=PREPARE_TIMEOUT).tick(session, NOW)

    assert session.rollback.call_count == 2
    unaborted.release.assert_called_once_with(other.job_id, session)
