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

import logging
from contextlib import ExitStack
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from flip_api.db.models.main_models import FLJob
from flip_api.domain.interfaces.fl import (
    IJobResponse,
    INetDetails,
    IRequiredTrainingInformation,
    ISchedulerResponse,
)
from flip_api.domain.schemas.status import JobStatus, ModelStatus, NetStatus
from flip_api.domain.schemas.trusts import UpgradeReportState
from flip_api.domain.schemas.types import FLBackend, FLLogEvent
from flip_api.fl_services.services import fl_scheduler_service
from flip_api.utils.exceptions import DatabaseError, JobAbortedError, NotFoundError


@pytest.fixture
def fake_session():
    return MagicMock()


@pytest.fixture(autouse=True)
def disable_retired_clients():
    """The call to the FL server before a submission, which has its own tests (test_fl_service.py)."""
    with patch.object(fl_scheduler_service, "disable_retired_clients") as mock:
        yield mock


@pytest.fixture
def model_id():
    return uuid4()


@pytest.fixture
def fl_job_id():
    return uuid4()


@pytest.fixture
def scheduler_id():
    return uuid4()


def test_prepare_and_start_training_success(fake_session, model_id, fl_job_id):
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS  # the job is still being prepared
    with (
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.bundle_nvflare_application",
            return_value="s3://dest/model",
        ) as mock_bundle,
        patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id") as mock_get_net,
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.unavailable_clients", return_value=[]
        ) as mock_validate_clients,
        patch("flip_api.fl_services.services.fl_scheduler_service.get_bundle_urls", return_value=["url1", "url2"]),
        patch("flip_api.fl_services.services.fl_scheduler_service.start_training") as mock_start,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
    ):
        # The net self-reports its backend, so resolve_backend(session, net) returns it
        # without touching the DB or any boot-time env var.
        mock_get_net.return_value = INetDetails(endpoint="endpoint", name="net-name", fl_backend=FLBackend.NVFLARE)

        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            trust_ids=[uuid4()],
            session=fake_session,
        )

        assert started is True
        mock_bundle.assert_called_once_with(model_id)
        mock_validate_clients.assert_called_once()
        mock_start.assert_called_once()
        mock_log.assert_called()


@pytest.mark.parametrize("fl_backend", [FLBackend.NVFLARE, FLBackend.FLOWER])
def test_prepare_and_start_training_submits_despite_an_offline_trust(
    fake_session, model_id, fl_job_id, fl_backend, disable_retired_clients
):
    """An offline trust is logged on the model by its hub name and the job is still submitted (#1133)."""
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    # The slot lookup, then the hub names of the offline slots.
    fake_session.exec.return_value.all.side_effect = [["Trust_1", "Trust_2"], ["KCH"]]
    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.bundle_nvflare_application", return_value="s3://d"),
        patch("flip_api.fl_services.services.fl_scheduler_service.bundle_flower_application", return_value="s3://d"),
        patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id") as mock_get_net,
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.unavailable_clients", return_value=["Trust_2"]
        ) as mock_unavailable,
        patch("flip_api.fl_services.services.fl_scheduler_service.get_bundle_urls", return_value=["url1"]),
        patch("flip_api.fl_services.services.fl_scheduler_service.start_training") as mock_start,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
    ):
        mock_get_net.return_value = INetDetails(endpoint="endpoint", name="net-1", fl_backend=fl_backend)

        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4(), uuid4()], session=fake_session
        )

    assert started is True
    # The FL boundary is addressed by slot name, never by the hub name.
    mock_unavailable.assert_called_once_with(["Trust_1", "Trust_2"], "endpoint")
    assert mock_start.call_args.kwargs["clients"] == ["Trust_1", "Trust_2"]
    # The submit's wait and parameters are the net's backend's.
    assert mock_start.call_args.kwargs["fl_backend"] == fl_backend
    # Only an NVFLARE server is told to refuse the slots of deleted trusts (#2550).
    if fl_backend == FLBackend.NVFLARE:
        disable_retired_clients.assert_called_once_with(fake_session, "endpoint")
    else:
        disable_retired_clients.assert_not_called()
    mock_log.assert_called_with(
        model_id, fl_scheduler_service.offline_trusts_message(["KCH"], "net-1", fl_backend), fake_session
    )
    mock_remove.assert_not_called()
    mock_status.assert_not_called()


@patch("flip_api.fl_services.services.fl_scheduler_service.get_settings")
def test_offline_trusts_message_says_what_each_backend_does(mock_settings):
    # The wait FLARE gets is the hub's start timeout, so a site that changes it sees its own value.
    mock_settings.return_value.FL_JOB_START_TIMEOUT_MINUTES = 90
    nvflare = fl_scheduler_service.offline_trusts_message(["GSTT", "KCH"], "net-1", FLBackend.NVFLARE)
    flower = fl_scheduler_service.offline_trusts_message(["GSTT"], "net-2", FLBackend.FLOWER)

    assert nvflare.startswith("Not connected to 'net-1' when training was submitted: GSTT, KCH. FLARE starts")
    assert "within 90 minutes, the model fails" in nvflare
    assert flower == (
        "Not connected to 'net-2' when training was submitted: GSTT. "
        "Flower starts the job once as many trusts are connected as were selected."
    )


def test_prepare_and_start_training_failure(fake_session, model_id, fl_job_id):
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS  # the job is still being prepared
    with (
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.bundle_nvflare_application",
            side_effect=Exception("bundle failed"),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id") as mock_get_net,
        patch("flip_api.fl_services.services.fl_scheduler_service._stop_submitted_run", return_value=True),
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
    ):
        # Net reports nvflare so the nvflare bundler (patched to raise) is the path taken.
        mock_get_net.return_value = INetDetails(endpoint="endpoint", name="net-name", fl_backend=FLBackend.NVFLARE)
        with (
            patch("flip_api.fl_services.services.fl_scheduler_service.release_scheduler_for_model") as mock_release,
            pytest.raises(Exception, match="bundle failed"),
        ):
            fl_scheduler_service.prepare_and_start_training(
                model_id=model_id,
                fl_job_id=fl_job_id,
                trust_ids=[uuid4()],
                session=fake_session,
            )

        mock_remove.assert_called_once_with(fl_job_id, fake_session)
        mock_status.assert_called_once_with(model_id, ModelStatus.ERROR, fake_session)
        mock_log.assert_called_once_with(
            model_id,
            f"Training could not be started; the platform team has the details (job {fl_job_id}).",
            fake_session,
            success=False,
        )
        # The failure handler must actually free the BUSY net, not leave it to the watchdog.
        mock_release.assert_called_once_with(model_id, fake_session)


def _start_training_raising(error, requeued=True, run_stopped=True):
    """The patches for a prepare that reaches start_training, which raises ``error``, keyed by what they patch."""
    return {
        "bundle_nvflare_application": patch.object(
            fl_scheduler_service, "bundle_nvflare_application", return_value="s3://d"
        ),
        "get_net_by_job_id": patch.object(
            fl_scheduler_service,
            "get_net_by_job_id",
            return_value=INetDetails(endpoint="http://fl-api-net-1:8000", name="net-1", fl_backend=FLBackend.NVFLARE),
        ),
        "unavailable_clients": patch.object(fl_scheduler_service, "unavailable_clients", return_value=[]),
        "get_bundle_urls": patch.object(fl_scheduler_service, "get_bundle_urls", return_value=["url1"]),
        "start_training": patch.object(fl_scheduler_service, "start_training", side_effect=error),
        "requeue_job": patch.object(fl_scheduler_service, "requeue_job", return_value=requeued),
        "release_scheduler_for_model": patch.object(fl_scheduler_service, "release_scheduler_for_model"),
        "log_queue_positions": patch.object(fl_scheduler_service, "log_queue_positions"),
        "remove_job": patch.object(fl_scheduler_service, "remove_job"),
        "add_log": patch.object(fl_scheduler_service, "add_log"),
        "update_model_status": patch.object(fl_scheduler_service, "update_model_status"),
        "_stop_submitted_run": patch.object(fl_scheduler_service, "_stop_submitted_run", return_value=run_stopped),
    }


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("Connection refused"), httpx.ConnectTimeout("timed out")], ids=["refused", "timeout"]
)
def test_prepare_and_start_training_requeues_when_the_fl_api_cannot_be_reached(
    fake_session, model_id, fl_job_id, error, caplog
):
    """FLIP#1962: the request never reached the FL API, so nothing started; the job waits for the next pass."""
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    patches = _start_training_raising(error)
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(p) for name, p in patches.items()}
        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4()], session=fake_session
        )

    assert started is False
    mocks["requeue_job"].assert_called_once_with(fl_job_id, fake_session)
    mocks["release_scheduler_for_model"].assert_called_once_with(model_id, fake_session)
    mocks["remove_job"].assert_not_called()
    mocks["update_model_status"].assert_not_called()
    mocks["add_log"].assert_not_called()
    # The pickup moved every queued model up one place; the requeue moves them back.
    mocks["log_queue_positions"].assert_called_once_with(fake_session)
    assert "back in the queue for the next pass" in caplog.text


def test_prepare_and_start_training_does_not_bring_back_a_job_aborted_meanwhile(fake_session, model_id, fl_job_id):
    """The requeue finds the job no longer IN_PROGRESS (a user abort): it stays aborted and the net is freed."""
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    patches = _start_training_raising(httpx.ConnectError("Connection refused"), requeued=False)
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(p) for name, p in patches.items()}
        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4()], session=fake_session
        )

    assert started is False
    mocks["release_scheduler_for_model"].assert_called_once_with(model_id, fake_session)
    mocks["update_model_status"].assert_not_called()
    mocks["log_queue_positions"].assert_not_called()


def test_prepare_and_start_training_fails_the_model_when_the_fl_api_stops_answering_mid_request(
    fake_session, model_id, fl_job_id
):
    """A read timeout means the request was sent and may have been acted on, so it is not retried."""
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    patches = _start_training_raising(httpx.ReadTimeout("timed out"))
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(p) for name, p in patches.items()}
        with pytest.raises(httpx.ReadTimeout):
            fl_scheduler_service.prepare_and_start_training(
                model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4()], session=fake_session
            )

    mocks["requeue_job"].assert_not_called()
    mocks["remove_job"].assert_called_once_with(fl_job_id, fake_session)
    mocks["update_model_status"].assert_called_once_with(model_id, ModelStatus.ERROR, fake_session)


def test_prepare_and_start_training_aborted_mid_prepare_returns_false(fake_session, model_id, fl_job_id):
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS  # passes the first gate
    with (
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.bundle_nvflare_application",
            return_value="s3://dest/model",
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id") as mock_get_net,
        patch("flip_api.fl_services.services.fl_scheduler_service.unavailable_clients", return_value=[]),
        patch("flip_api.fl_services.services.fl_scheduler_service.get_bundle_urls", return_value=["url1"]),
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.start_training",
            side_effect=JobAbortedError("aborted"),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service._stop_submitted_run", return_value=True) as mock_stop,
        patch("flip_api.fl_services.services.fl_scheduler_service.release_scheduler_for_model") as mock_release,
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
    ):
        mock_get_net.return_value = INetDetails(endpoint="endpoint", name="net-name", fl_backend=FLBackend.NVFLARE)

        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            trust_ids=[uuid4()],
            session=fake_session,
        )

    # A user abort mid-prepare is not a scheduler error: no re-raise, no ERROR status, and the
    # job is already DELETED so remove_job must not run (it would also null `started`).
    assert started is False
    mock_remove.assert_not_called()
    mock_status.assert_not_called()
    # A run the submit created is aborted before the net is freed (#2553).
    mock_stop.assert_called_once_with(model_id, fl_job_id, "endpoint", fake_session)
    mock_release.assert_called_once_with(model_id, fake_session)


@pytest.mark.parametrize(
    "error", [JobAbortedError("aborted"), httpx.ReadTimeout("timed out")], ids=["job-ended", "other-failure"]
)
def test_prepare_and_start_training_keeps_the_net_held_for_a_run_it_could_not_abort(
    fake_session, model_id, fl_job_id, error
):
    """#2553: the submit created a run that could not be aborted, so its net is held for it, not released."""
    fake_session.exec.return_value.one_or_none.return_value = JobStatus.IN_PROGRESS
    patches = _start_training_raising(error, run_stopped=False)
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(p) for name, p in patches.items()}
        if isinstance(error, JobAbortedError):
            started = fl_scheduler_service.prepare_and_start_training(
                model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4()], session=fake_session
            )
            assert started is False
        else:
            with pytest.raises(httpx.ReadTimeout):
                fl_scheduler_service.prepare_and_start_training(
                    model_id=model_id, fl_job_id=fl_job_id, trust_ids=[uuid4()], session=fake_session
                )

    mocks["_stop_submitted_run"].assert_called_once_with(model_id, fl_job_id, "http://fl-api-net-1:8000", fake_session)
    mocks["release_scheduler_for_model"].assert_not_called()


@pytest.fixture
def stop_mocks(fake_session, model_id):
    """A job submitted as run ``backend-1``, in a project whose id is the NVFLARE study."""
    fake_session.exec.return_value.one_or_none.return_value = "backend-1"
    fake_session.get.return_value = MagicMock(project_id="project-1")
    with (
        patch.object(fl_scheduler_service, "abort_job") as abort,
        patch.object(fl_scheduler_service, "hold_net_for_run", return_value=True) as hold,
        patch.object(fl_scheduler_service, "add_log") as add_log,
    ):
        yield MagicMock(abort=abort, hold=hold, add_log=add_log)


def test_stop_submitted_run_aborts_the_run(fake_session, model_id, fl_job_id, stop_mocks):
    assert fl_scheduler_service._stop_submitted_run(model_id, fl_job_id, "http://net-1", fake_session) is True

    stop_mocks.abort.assert_called_once_with("http://net-1", "backend-1", study="project-1")
    stop_mocks.hold.assert_not_called()
    stop_mocks.add_log.assert_not_called()


@pytest.mark.parametrize(("backend_id", "endpoint"), [(None, "http://net-1"), ("backend-1", None)])
def test_stop_submitted_run_has_nothing_to_abort_without_a_run_or_a_net(
    fake_session, model_id, fl_job_id, stop_mocks, backend_id, endpoint
):
    fake_session.exec.return_value.one_or_none.return_value = backend_id

    assert fl_scheduler_service._stop_submitted_run(model_id, fl_job_id, endpoint, fake_session) is True

    stop_mocks.abort.assert_not_called()
    stop_mocks.hold.assert_not_called()


@pytest.mark.parametrize("log_fails", [False, True], ids=["logged", "log-fails"])
def test_stop_submitted_run_holds_the_net_when_the_abort_fails(
    fake_session, model_id, fl_job_id, stop_mocks, log_fails
):
    stop_mocks.abort.side_effect = httpx.ReadTimeout("timed out")
    if log_fails:
        stop_mocks.add_log.side_effect = RuntimeError("db down")

    assert fl_scheduler_service._stop_submitted_run(model_id, fl_job_id, "http://net-1", fake_session) is False

    stop_mocks.hold.assert_called_once_with(fl_job_id, "http://net-1", fake_session)
    assert stop_mocks.add_log.call_args.kwargs == {"success": False}


def test_prepare_and_start_training_aborted_before_prepare_returns_false(fake_session, model_id, fl_job_id):
    """An abort landed between the pickup commit and this tick takes the clean aborted branch.

    Without the gate the unpinned net would surface as a "Failed to start training: Net not
    found" false alarm for what was a normal abort.
    """
    with (
        patch(
            "flip_api.fl_services.services.fl_scheduler_service._raise_if_job_aborted",
            side_effect=JobAbortedError("aborted"),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id") as mock_get_net,
        patch("flip_api.fl_services.services.fl_scheduler_service.release_scheduler_for_model") as mock_release,
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
    ):
        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            trust_ids=[uuid4()],
            session=fake_session,
        )

    assert started is False
    mock_get_net.assert_not_called()
    mock_remove.assert_not_called()
    mock_status.assert_not_called()
    mock_log.assert_not_called()
    mock_release.assert_called_once_with(model_id, fake_session)


def test_prepare_and_start_training_net_unpinned_by_concurrent_abort_reclassified(fake_session, model_id, fl_job_id):
    """An abort landing between the gate and the net lookup is reclassified, not a failure.

    The gate passes (job still alive), the abort then unpins the net so the lookup raises
    ``NotFoundError``, and the re-gate sees the now-DELETED job → clean aborted branch.
    """
    with (
        patch(
            "flip_api.fl_services.services.fl_scheduler_service._raise_if_job_aborted",
            side_effect=[None, JobAbortedError("aborted")],
        ) as mock_gate,
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id",
            side_effect=NotFoundError("Net not found"),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.release_scheduler_for_model") as mock_release,
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
    ):
        started = fl_scheduler_service.prepare_and_start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            trust_ids=[uuid4()],
            session=fake_session,
        )

    assert started is False
    assert mock_gate.call_count == 2
    mock_remove.assert_not_called()
    mock_status.assert_not_called()
    mock_log.assert_not_called()
    mock_release.assert_called_once_with(model_id, fake_session)


def test_prepare_and_start_training_genuine_net_not_found_still_errors(fake_session, model_id, fl_job_id):
    """A NotFoundError from the net lookup with the job still alive keeps the failure path.

    Pins that the abort reclassification did not swallow real net-resolution failures: the
    error is re-raised with the job removed, a failure log written, and ERROR status set.
    """
    with (
        patch("flip_api.fl_services.services.fl_scheduler_service._raise_if_job_aborted", return_value=None),
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.get_net_by_job_id",
            side_effect=NotFoundError("Net not found"),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.release_scheduler_for_model") as mock_release,
        patch("flip_api.fl_services.services.fl_scheduler_service.remove_job") as mock_remove,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
        pytest.raises(NotFoundError, match="Net not found"),
    ):
        fl_scheduler_service.prepare_and_start_training(
            model_id=model_id,
            fl_job_id=fl_job_id,
            trust_ids=[uuid4()],
            session=fake_session,
        )

    mock_remove.assert_called_once_with(fl_job_id, fake_session)
    mock_log.assert_called_once_with(
        model_id,
        f"Training could not be started; the platform team has the details (job {fl_job_id}).",
        fake_session,
        success=False,
    )
    mock_status.assert_called_once_with(model_id, ModelStatus.ERROR, fake_session)
    mock_release.assert_called_once_with(model_id, fake_session)


def test_update_fl_scheduler_success(fake_session, model_id, fl_job_id):
    job = MagicMock()
    job.id = fl_job_id
    scheduler = MagicMock()

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(first=MagicMock(return_value=scheduler)),
    ]

    fl_scheduler_service.update_fl_scheduler(model_id, fake_session)

    assert job.status == JobStatus.COMPLETED
    assert job.completed is not None
    assert scheduler.status == NetStatus.AVAILABLE
    fake_session.commit.assert_called_once()


def test_update_fl_scheduler_no_job(fake_session, model_id):
    fake_session.exec.return_value.first.return_value = None
    fl_scheduler_service.update_fl_scheduler(model_id, fake_session)
    fake_session.commit.assert_called_once()


def test_remove_job_success(fake_session, fl_job_id):
    job = MagicMock()
    fake_session.get.return_value = job

    fl_scheduler_service.remove_job(fl_job_id, fake_session)

    assert job.status == JobStatus.DELETED
    assert job.started is None
    fake_session.commit.assert_called_once()


def test_remove_job_not_found(fake_session):
    fake_session.get.return_value = None
    missing_job_id = "missing-id"
    with pytest.raises(NotFoundError, match=f"FLJob with id {missing_job_id} not found"):
        fl_scheduler_service.remove_job(missing_job_id, fake_session)


def test_remove_job_from_queue(fake_session, model_id):
    job = MagicMock(status=JobStatus.QUEUED, completed=None)
    fake_session.exec.return_value.all.return_value = [job]

    # Patched so its batch commit doesn't skew the count asserted below;
    # the re-emission behaviour has its own tests in TestLogQueuePositions.
    with patch.object(fl_scheduler_service, "log_queue_positions"):
        removed = fl_scheduler_service.remove_job_from_queue(model_id, fake_session)

    assert removed == [JobStatus.QUEUED]
    assert job.status == JobStatus.DELETED
    assert job.completed is not None
    fake_session.commit.assert_called_once()


def test_remove_job_from_queue_keeps_when_a_finished_job_finished(fake_session, model_id):
    finished = datetime(2026, 1, 2, 3, 4, 5)
    job = MagicMock(status=JobStatus.COMPLETED, completed=finished)
    fake_session.exec.return_value.all.return_value = [job]

    with patch.object(fl_scheduler_service, "log_queue_positions"):
        removed = fl_scheduler_service.remove_job_from_queue(model_id, fake_session)

    assert removed == [JobStatus.COMPLETED]
    assert job.status == JobStatus.DELETED
    assert job.completed == finished


def test_remove_job_from_queue_no_jobs(fake_session, model_id):
    fake_session.exec.return_value.all.return_value = []

    assert fl_scheduler_service.remove_job_from_queue(model_id, fake_session) == []
    fake_session.commit.assert_not_called()


def test_revert_scheduler_pickup(fake_session, scheduler_id):
    scheduler = MagicMock()
    fake_session.get.return_value = scheduler

    fl_scheduler_service.revert_scheduler_pickup(scheduler_id, fake_session)

    assert scheduler.status == NetStatus.AVAILABLE
    assert scheduler.job_id is None
    fake_session.commit.assert_called_once()


def test_revert_scheduler_pickup_not_found(fake_session):
    fake_session.get.return_value = None
    missing_scheduler_id = "missing-id"
    with pytest.raises(NotFoundError, match=f"FLScheduler with id {missing_scheduler_id} not found"):
        fl_scheduler_service.revert_scheduler_pickup(missing_scheduler_id, fake_session)


def test_release_scheduler_for_model_releases_busy_scheduler(fake_session, model_id):
    scheduler = MagicMock()
    fake_session.exec.return_value.all.return_value = [scheduler]

    with patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert:
        released = fl_scheduler_service.release_scheduler_for_model(model_id, fake_session)

    mock_revert.assert_called_once_with(scheduler.id, fake_session)
    assert released == 1


def test_release_scheduler_for_model_none_found(fake_session, model_id):
    fake_session.exec.return_value.all.return_value = []

    with patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert:
        released = fl_scheduler_service.release_scheduler_for_model(model_id, fake_session)

    mock_revert.assert_not_called()
    assert released == 0


def test_release_scheduler_for_model_lookup_db_error(fake_session, model_id):
    fake_session.exec.side_effect = SQLAlchemyError("connection lost")

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert,
        pytest.raises(DatabaseError, match="Error looking up BUSY scheduler for model"),
    ):
        fl_scheduler_service.release_scheduler_for_model(model_id, fake_session)

    mock_revert.assert_not_called()


def test_get_net_by_job_id(fake_session, fl_job_id):
    fake_session.exec.return_value.first.return_value = ("endpoint", "name", FLBackend.NVFLARE)

    result = fl_scheduler_service.get_net_by_job_id(fl_job_id, fake_session)

    assert isinstance(result, INetDetails)
    assert result.endpoint == "endpoint"
    assert result.name == "name"
    assert result.fl_backend == FLBackend.NVFLARE


def test_get_net_by_job_id_not_found(fake_session, fl_job_id, caplog):
    fake_session.exec.return_value.first.return_value = None
    with pytest.raises(NotFoundError, match=f"Net not found for job ID: {fl_job_id}"):
        fl_scheduler_service.get_net_by_job_id(fl_job_id, fake_session)
    # The caller decides whether a missing net is an error; an abort expects it.
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_get_nets(fake_session):
    fake_session.exec.return_value.all.return_value = [
        ("endpoint", "net1", FLBackend.NVFLARE),
        ("endpoint2", "net2", FLBackend.FLOWER),
    ]

    results = fl_scheduler_service.get_nets(fake_session)

    assert len(results) == 2
    assert all(isinstance(net, INetDetails) for net in results)


def test_get_nets_no_results(fake_session):
    fake_session.exec.return_value.all.return_value = []
    with pytest.raises(Exception, match="No db response returned when querying for nets"):
        fl_scheduler_service.get_nets(fake_session)


def test_check_for_available_net(fake_session):
    scheduler = MagicMock()
    scheduler.id = uuid4()
    scheduler.net_id = uuid4()
    scheduler.status = NetStatus.BUSY

    fake_session.exec.return_value.first.return_value = scheduler

    result = fl_scheduler_service.check_for_available_net(fake_session)

    assert isinstance(result, ISchedulerResponse)
    assert result.id == scheduler.id
    assert result.netId == scheduler.net_id
    fake_session.commit.assert_called_once()


def test_check_for_available_net_none(fake_session):
    fake_session.exec.return_value.first.return_value = None
    result = fl_scheduler_service.check_for_available_net(fake_session)
    assert result is None


def test_check_for_available_net_leaves_out_the_excluded_nets(fake_session):
    fake_session.exec.return_value.first.return_value = None
    skipped = uuid4()

    fl_scheduler_service.check_for_available_net(fake_session, exclude_net_ids=[skipped])

    compiled = fake_session.exec.call_args.args[0].compile()
    assert "fl_scheduler.net_id NOT IN" in str(compiled)
    assert [skipped] in compiled.params.values()


def test_get_net_by_id(fake_session):
    fake_session.exec.return_value.first.return_value = ("http://fl-api-net-1:8000", "net-1", FLBackend.NVFLARE)

    net = fl_scheduler_service.get_net_by_id(uuid4(), fake_session)

    assert net == INetDetails(endpoint="http://fl-api-net-1:8000", name="net-1", fl_backend=FLBackend.NVFLARE)


def test_get_net_by_id_not_found(fake_session):
    fake_session.exec.return_value.first.return_value = None

    assert fl_scheduler_service.get_net_by_id(uuid4(), fake_session) is None


def test_get_net_by_id_db_error(fake_session):
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match="Database error while getting net by id"):
        fl_scheduler_service.get_net_by_id(uuid4(), fake_session)


def _scheduler():
    return ISchedulerResponse(id=uuid4(), netId=uuid4())


_NET_1 = INetDetails(endpoint="http://fl-api-net-1:8000", name="net-1", fl_backend=FLBackend.NVFLARE)
_NET_2 = INetDetails(endpoint="http://fl-api-net-2:8000", name="net-2", fl_backend=FLBackend.FLOWER)


_ANY_JOB_QUEUED = fl_scheduler_service._any_job_queued  # the real one, which the fixture below patches


@pytest.fixture(autouse=True)
def fl_api_outages():
    """A job is waiting unless a test says otherwise, and every test starts with no FL API outage on record."""
    fl_scheduler_service._fl_api_quiet_since.clear()
    fl_scheduler_service._fl_api_outage_alerted.clear()
    with patch.object(fl_scheduler_service, "_any_job_queued", return_value=True) as mock_queued:
        yield mock_queued
    fl_scheduler_service._fl_api_quiet_since.clear()
    fl_scheduler_service._fl_api_outage_alerted.clear()


def test_check_for_serving_net_returns_a_serving_net(fake_session):
    scheduler = _scheduler()
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", return_value=scheduler) as mock_available,
        patch.object(fl_scheduler_service, "get_net_by_id", return_value=_NET_1),
        patch.object(fl_scheduler_service, "fl_api_is_serving", return_value=True) as mock_serving,
        patch.object(fl_scheduler_service, "revert_scheduler_pickup") as mock_revert,
    ):
        assert fl_scheduler_service.check_for_serving_net(fake_session) == scheduler

    mock_available.assert_called_once_with(fake_session, exclude_net_ids=[])
    mock_serving.assert_called_once_with(_NET_1.endpoint, FLBackend.NVFLARE)
    mock_revert.assert_not_called()


def test_check_for_serving_net_releases_a_net_whose_fl_api_does_not_answer_and_tries_the_next(fake_session, caplog):
    """FLIP#1962: a net whose FL API is (re)starting keeps no queued job; the next available net is tried."""
    down, up = _scheduler(), _scheduler()
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", side_effect=[down, up]) as mock_available,
        patch.object(fl_scheduler_service, "get_net_by_id", side_effect=[_NET_1, _NET_2]),
        patch.object(fl_scheduler_service, "fl_api_is_serving", side_effect=[False, True]),
        patch.object(fl_scheduler_service, "revert_scheduler_pickup") as mock_revert,
    ):
        assert fl_scheduler_service.check_for_serving_net(fake_session) == up

    mock_revert.assert_called_once_with(down.id, fake_session)
    assert mock_available.call_args_list[1].kwargs == {"exclude_net_ids": [down.netId]}
    assert "net-1's FL API is not answering" in caplog.text


def test_check_for_serving_net_returns_none_when_no_fl_api_answers(fake_session):
    first, second = _scheduler(), _scheduler()
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", side_effect=[first, second, None]),
        patch.object(fl_scheduler_service, "get_net_by_id", side_effect=[_NET_1, _NET_2]),
        patch.object(fl_scheduler_service, "fl_api_is_serving", return_value=False),
        patch.object(fl_scheduler_service, "revert_scheduler_pickup") as mock_revert,
    ):
        assert fl_scheduler_service.check_for_serving_net(fake_session) is None

    assert [c.args[0] for c in mock_revert.call_args_list] == [first.id, second.id]


@pytest.mark.parametrize("net", [None, INetDetails(endpoint="", name="net-1", fl_backend=FLBackend.NVFLARE)])
def test_check_for_serving_net_leaves_a_net_it_cannot_probe_to_prepare(fake_session, net):
    """A missing net or endpoint is not a restart to wait out: prepare_and_start_training fails the run as before."""
    scheduler = _scheduler()
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", return_value=scheduler),
        patch.object(fl_scheduler_service, "get_net_by_id", return_value=net),
        patch.object(fl_scheduler_service, "fl_api_is_serving") as mock_serving,
        patch.object(fl_scheduler_service, "revert_scheduler_pickup") as mock_revert,
    ):
        assert fl_scheduler_service.check_for_serving_net(fake_session) == scheduler

    mock_serving.assert_not_called()
    mock_revert.assert_not_called()


def test_check_for_serving_net_does_not_probe_with_an_empty_queue(fake_session, fl_api_outages):
    """Nothing to hand over: the net is returned unprobed and the job pickup releases it, so an idle hub sends no
    request to its FL APIs and a stopped net logs nothing. An outage on record is forgotten: nothing waits on it."""
    fl_api_outages.return_value = False
    fl_scheduler_service._fl_api_quiet_since[uuid4()] = datetime.utcnow()
    scheduler = _scheduler()
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", return_value=scheduler) as mock_available,
        patch.object(fl_scheduler_service, "fl_api_is_serving") as mock_serving,
    ):
        assert fl_scheduler_service.check_for_serving_net(fake_session) == scheduler

    mock_available.assert_called_once_with(fake_session)
    mock_serving.assert_not_called()
    assert fl_scheduler_service._fl_api_quiet_since == {}


_NET_1_ID = uuid4()


def _probe_net_1(fake_session, serving, now):
    """One pass that finds only net-1 available, probing it at ``now``."""
    scheduler = ISchedulerResponse(id=uuid4(), netId=_NET_1_ID)
    with (
        patch.object(fl_scheduler_service, "check_for_available_net", side_effect=[scheduler, None]),
        patch.object(fl_scheduler_service, "get_net_by_id", return_value=_NET_1),
        patch.object(fl_scheduler_service, "fl_api_is_serving", return_value=serving),
        patch.object(fl_scheduler_service, "revert_scheduler_pickup"),
        patch.object(fl_scheduler_service, "datetime") as mock_datetime,
    ):
        mock_datetime.utcnow.return_value = now
        fl_scheduler_service.check_for_serving_net(fake_session)


def test_an_fl_api_outage_is_logged_once_at_error_when_it_outlasts_the_alert_time(fake_session, caplog):
    """Queued jobs wait on an outage without an error of their own, so a long one must reach the hub's errors."""
    start = datetime(2026, 11, 19, 12, 0)
    alert = fl_scheduler_service.FL_API_OUTAGE_ALERT_AFTER
    with caplog.at_level(logging.INFO):
        _probe_net_1(fake_session, False, start)
        _probe_net_1(fake_session, False, start + alert / 2)
        errors_before = [r for r in caplog.records if r.levelno == logging.ERROR]
        _probe_net_1(fake_session, False, start + alert)
        _probe_net_1(fake_session, False, start + alert * 2)
        _probe_net_1(fake_session, True, start + alert * 3)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "net-1" in r.getMessage()]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert warnings == ["net-1's FL API is not answering; queued jobs wait for a pass that finds it serving"]
    assert errors_before == []
    assert errors == [
        "net-1's FL API has not answered for 10 min, and queued jobs are waiting on it: check the FL API and its FL "
        "server (FLIP#1962)"
    ]
    assert "net-1's FL API answers again after 30 min" in caplog.text
    assert fl_scheduler_service._fl_api_quiet_since == {}
    assert fl_scheduler_service._fl_api_outage_alerted == set()


@pytest.mark.parametrize(("first", "queued"), [(uuid4(), True), (None, False)], ids=["a-job-waits", "empty"])
def test_any_job_queued(fake_session, first, queued):
    fake_session.exec.return_value.first.return_value = first

    assert _ANY_JOB_QUEUED(fake_session) is queued


def test_any_job_queued_db_error(fake_session):
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match="Error checking for queued jobs"):
        _ANY_JOB_QUEUED(fake_session)


@pytest.mark.parametrize(("rowcount", "requeued"), [(1, True), (0, False)], ids=["in-progress", "aborted"])
def test_requeue_job_only_puts_back_a_job_still_being_prepared(fake_session, rowcount, requeued):
    """The UPDATE is conditional on IN_PROGRESS, so a job a user aborted meanwhile stays DELETED."""
    fake_session.execute.return_value.rowcount = rowcount
    job_id = uuid4()

    assert fl_scheduler_service.requeue_job(job_id, fake_session) is requeued

    compiled = fake_session.execute.call_args.args[0].compile()
    assert str(compiled).startswith("UPDATE fl_job SET status=:status, started=:started WHERE fl_job.id = :id_1 AND")
    assert compiled.params == {
        "status": JobStatus.QUEUED,
        "started": None,
        "id_1": job_id,
        "status_1": JobStatus.IN_PROGRESS,
    }
    fake_session.commit.assert_called_once()


def test_requeue_job_db_error_rolls_back(fake_session):
    fake_session.execute.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match="Error putting the job back in the queue"):
        fl_scheduler_service.requeue_job(uuid4(), fake_session)

    fake_session.rollback.assert_called_once()


def test_check_for_queued_jobs_success(fake_session, scheduler_id, model_id):
    trust_id = uuid4()
    trust = MagicMock(id=trust_id)
    job = MagicMock()
    job.id = uuid4()
    job.model_id = model_id
    job.trusts = [trust]

    scheduler = MagicMock()

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[])),  # the trusts' row locks: no upgrade lease held
    ]
    fake_session.get.return_value = scheduler

    with patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=True) as v:
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert isinstance(result, IJobResponse)
    assert result.model_id == job.model_id
    assert result.trust_ids == [trust_id]
    v.assert_called_once_with(model_id, [trust_id], fake_session)
    fake_session.commit.assert_called()


def test_check_for_queued_jobs_retires_a_job_with_unapproved_trusts(fake_session, scheduler_id, model_id):
    """A job that can never run must be retired, not re-raised.

    It previously raised a bare Exception, which check_for_queued_jobs does not catch (its only
    handler is SQLAlchemyError). The status write above the raise rolled back with the
    transaction, so the job went back to QUEUED — and because the dequeue always picks the
    globally-earliest queued job, the same unrunnable job was re-selected on every tick and
    blocked FL training on every net indefinitely (FLIP#894).
    """
    trust = MagicMock(id=uuid4())
    job = MagicMock()
    job.id = uuid4()
    job.model_id = model_id
    job.trusts = [trust]

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[])),  # the trusts' row locks: no upgrade lease held
        MagicMock(first=MagicMock(return_value=None)),
    ]

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=False),
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log") as mock_add_log,
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert,
    ):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    # No job dispatched, and the tick ends cleanly rather than propagating.
    assert result is None
    # Retired, so the next tick reaches the job behind it.
    assert job.status == JobStatus.DELETED
    # The retirement is committed — an uncommitted status change would roll back and the job
    # would be picked again, which is the whole bug.
    fake_session.commit.assert_called()
    mock_status.assert_called_once_with(model_id, ModelStatus.ERROR, fake_session)
    # The researcher needs to know why their training never started.
    assert mock_add_log.call_args.kwargs["success"] is False
    mock_revert.assert_called_once()


def test_check_for_queued_jobs_preserves_a_newer_valid_retry_when_retiring_an_invalid_job(
    fake_session, scheduler_id, model_id
):
    """Retiring an old invalid job must not complete a later valid retry for the same model."""
    invalid_trust = MagicMock(id=uuid4())
    invalid_job = MagicMock(id=uuid4(), model_id=model_id, trusts=[invalid_trust])
    valid_retry = MagicMock(id=uuid4(), model_id=model_id, status=JobStatus.QUEUED)

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=invalid_job)),
        MagicMock(all=MagicMock(return_value=[])),  # the trusts' row locks: no upgrade lease held
        MagicMock(first=MagicMock(return_value=valid_retry)),
    ]

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=False),
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status") as mock_status,
        patch("flip_api.fl_services.services.fl_scheduler_service.add_log"),
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert,
    ):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert result is None
    assert invalid_job.status == JobStatus.DELETED
    mock_status.assert_not_called()
    mock_revert.assert_called_once()


def test_check_for_queued_jobs_commits_the_retirement_before_any_bookkeeping(fake_session, scheduler_id, model_id):
    """The retirement must be durable before anything that can roll the session back runs.

    On the valid-retry branch update_model_status is deliberately skipped, so add_log used to be
    the first thing to commit — and add_log rolls back and re-raises on failure. That rollback
    discarded the uncommitted DELETED, the job returned to QUEUED, and the next tick selected the
    same globally-earliest unrunnable job: the FLIP#894 wedge, restored by its own fix.
    """
    invalid_job = MagicMock(id=uuid4(), model_id=model_id, trusts=[MagicMock(id=uuid4())])
    valid_retry = MagicMock(id=uuid4(), model_id=model_id, status=JobStatus.QUEUED)

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=invalid_job)),
        MagicMock(all=MagicMock(return_value=[])),  # the trusts' row locks: no upgrade lease held
        MagicMock(first=MagicMock(return_value=valid_retry)),
    ]
    commits_before_add_log = []

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=False),
        patch("flip_api.fl_services.services.fl_scheduler_service.update_model_status"),
        patch(
            "flip_api.fl_services.services.fl_scheduler_service.add_log",
            side_effect=lambda *a, **kw: commits_before_add_log.append(fake_session.commit.call_count),
        ),
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup"),
    ):
        fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert invalid_job.status == JobStatus.DELETED
    # The load-bearing assertion: at least one commit had already happened by the time add_log ran,
    # so a rollback inside it cannot resurrect the job.
    assert commits_before_add_log == [1]


def test_check_for_queued_jobs_none(fake_session, scheduler_id):
    fake_session.exec.return_value.first.return_value = None

    with patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as mock_revert:
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)
        assert result is None
        mock_revert.assert_called_once()


def test_get_required_training_details(fake_session, model_id):
    model = MagicMock()
    model.project_id = uuid4()

    latest_query = MagicMock()
    latest_query.query = "SELECT * FROM patients"

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=model)),
        MagicMock(first=MagicMock(return_value=latest_query)),
    ]

    result = fl_scheduler_service.get_required_training_details(model_id, fake_session)

    assert isinstance(result, IRequiredTrainingInformation)
    assert result.project_id == str(model.project_id)
    assert result.cohort_query == latest_query.query


def test_get_required_training_details_no_model(fake_session, model_id):
    fake_session.exec.return_value.first.return_value = None

    with pytest.raises(NotFoundError, match=f"Model with ID {model_id} not found"):
        fl_scheduler_service.get_required_training_details(model_id, fake_session)


def test_get_required_training_details_no_query(fake_session, model_id):
    model = MagicMock()
    model.project_id = uuid4()

    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=model)),
        MagicMock(first=MagicMock(return_value=None)),
    ]

    with pytest.raises(NotFoundError, match="No cohort query found for this project"):
        fl_scheduler_service.get_required_training_details(model_id, fake_session)


# get_slot_names_by_trust_ids — added in the connection-status PR.


def test_get_slot_names_by_trust_ids_empty_input_returns_empty(fake_session):
    """An empty input is a "no trusts to resolve" sentinel — return {} without
    issuing a DB query.
    """
    result = fl_scheduler_service.get_slot_names_by_trust_ids([], fake_session)

    assert result == {}
    fake_session.exec.assert_not_called()


def test_get_slot_names_by_trust_ids_maps_assigned_slots(fake_session):
    """Rows from FLKitSlot are folded into a {trust_id: slot_name} map; rows
    whose trust_id is NULL are filtered out (slot exists but is unassigned).
    """
    trust_a = uuid4()
    trust_b = uuid4()
    fake_session.exec.return_value.all.return_value = [
        (trust_a, "Trust_1"),
        (None, "Trust_unassigned"),
        (trust_b, "Trust_2"),
    ]

    result = fl_scheduler_service.get_slot_names_by_trust_ids([trust_a, trust_b], fake_session)

    assert result == {trust_a: "Trust_1", trust_b: "Trust_2"}


def _queued_job(model_id=None):
    return FLJob(id=uuid4(), model_id=model_id or uuid4())


def _position_details(job_id, position):
    """One details payload, as the DISTINCT ON dedup query returns them (JSONB dicts, not rows)."""
    return {"position": position, "job_id": str(job_id)}


def _exec_returning(*result_lists):
    """One MagicMock per session.exec(...) call, whose .all() yields the given list."""
    return [MagicMock(all=MagicMock(return_value=list(results))) for results in result_lists]


class TestLogQueuePositions:
    """log_queue_positions writes one typed row per queued job whose position changed.

    Emit-on-change keyed by job id makes the helper idempotent, so every queue
    mutation site can call it unconditionally without spamming the feed.
    """

    def test_empty_queue_emits_nothing(self, fake_session):
        fake_session.exec.side_effect = _exec_returning([])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        mock_add_log.assert_not_called()
        fake_session.commit.assert_not_called()

    @pytest.mark.parametrize(
        ("n_jobs", "prior", "emitted_index", "position"),
        [
            pytest.param(1, [], 0, 1, id="new_job_gets_its_position_logged"),
            pytest.param(1, [(0, 2)], 0, 1, id="moved_job_logs_its_new_position"),
            pytest.param(2, [(0, 1)], 1, 2, id="second_of_two_queued_jobs_gets_position_two"),
        ],
    )
    def test_changed_position_is_logged(self, fake_session, n_jobs, prior, emitted_index, position):
        # prior: (job_index, position) pairs, each the job's OWN latest row (keyed by job id).
        jobs = [_queued_job() for _ in range(n_jobs)]
        fake_session.exec.side_effect = _exec_returning(jobs, [_position_details(jobs[i].id, p) for i, p in prior])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        emitted = jobs[emitted_index]
        mock_add_log.assert_called_once_with(
            emitted.model_id,
            None,
            fake_session,
            event_type=FLLogEvent.QUEUE_POSITION.value,
            details={"position": position, "job_id": str(emitted.id)},
            transaction=fake_session,
        )
        # The rows are batched: one commit for the whole emission, not one per row.
        fake_session.commit.assert_called_once()

    def test_unchanged_position_is_not_relogged(self, fake_session):
        job = _queued_job()
        fake_session.exec.side_effect = _exec_returning([job], [_position_details(job.id, 1)])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        mock_add_log.assert_not_called()
        fake_session.commit.assert_not_called()

    def test_two_queued_jobs_of_the_same_model_do_not_oscillate(self, fake_session):
        # FLJob has no uniqueness on model_id, so a double initiate can queue the
        # same model twice. The last-row lookup is keyed by job id, so each job
        # compares against its own latest row — a model-keyed lookup would let the
        # newest row suppress one job and re-emit the other forever (oscillation).
        model_id = uuid4()
        job_a, job_b = _queued_job(model_id), _queued_job(model_id)
        newer = _position_details(job_b.id, 2)
        older = _position_details(job_a.id, 1)
        fake_session.exec.side_effect = _exec_returning([job_a, job_b], [newer, older])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        mock_add_log.assert_not_called()
        fake_session.commit.assert_not_called()

    def test_reinitiated_model_relogs_even_at_the_same_position(self, fake_session):
        # Same model, new job: the prior row belongs to the model's previous run,
        # so its matching position must not suppress the new run's first row.
        job = _queued_job()
        fake_session.exec.side_effect = _exec_returning([job], [_position_details(uuid4(), 1)])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        mock_add_log.assert_called_once()

    def test_only_the_latest_prior_row_counts(self, fake_session):
        # DISTINCT ON should hand back one row per job, but the Python fold keeps
        # first-seen (newest, per the query's ordering) as defense in depth: an
        # older matching row behind a newer different one must not suppress emission.
        job = _queued_job()
        newer = _position_details(job.id, 2)
        older = _position_details(job.id, 1)
        fake_session.exec.side_effect = _exec_returning([job], [newer, older])
        with patch.object(fl_scheduler_service, "add_log") as mock_add_log:
            fl_scheduler_service.log_queue_positions(fake_session)
        mock_add_log.assert_called_once()

    def test_batched_rows_land_in_a_single_commit(self, fake_session):
        # add_log deliberately unpatched: transaction= must make it defer its
        # per-row commit so the whole emission lands in the one batch commit.
        first, second = _queued_job(), _queued_job()
        fake_session.exec.side_effect = _exec_returning([first, second], [])
        fl_scheduler_service.log_queue_positions(fake_session)
        assert fake_session.add.call_count == 2
        fake_session.commit.assert_called_once()

    def test_emission_failure_never_raises_and_rolls_back(self, fake_session):
        job = _queued_job()
        fake_session.exec.side_effect = _exec_returning([job], [])
        with patch.object(fl_scheduler_service, "add_log", side_effect=Exception("db down")):
            fl_scheduler_service.log_queue_positions(fake_session)  # must not raise
        fake_session.rollback.assert_called_once()
        fake_session.commit.assert_not_called()
        fake_session.invalidate.assert_not_called()

    def test_emission_failure_with_failing_rollback_still_never_raises(self, fake_session):
        job = _queued_job()
        fake_session.exec.side_effect = _exec_returning([job], [])
        fake_session.rollback.side_effect = Exception("rollback failed")
        with patch.object(fl_scheduler_service, "add_log", side_effect=Exception("db down")):
            fl_scheduler_service.log_queue_positions(fake_session)  # must not raise
        # A failed rollback leaves the session raising PendingRollbackError on
        # every subsequent use; invalidate() is what hands the caller back a
        # session that works on a fresh connection.
        fake_session.invalidate.assert_called_once()

    def test_update_fl_scheduler_reemits_queue_positions(self, fake_session, model_id, fl_job_id):
        """Completing a still-QUEUED job (stopped/errored queued model) re-ranks the tail."""
        job = MagicMock()
        job.id = fl_job_id
        fake_session.exec.side_effect = [
            MagicMock(first=MagicMock(return_value=job)),
            MagicMock(first=MagicMock(return_value=MagicMock())),
        ]
        with patch.object(fl_scheduler_service, "log_queue_positions") as mock_positions:
            fl_scheduler_service.update_fl_scheduler(model_id, fake_session)
        mock_positions.assert_called_once_with(fake_session)

    def test_update_fl_scheduler_without_a_job_does_not_reemit(self, fake_session, model_id):
        fake_session.exec.return_value.first.return_value = None
        with patch.object(fl_scheduler_service, "log_queue_positions") as mock_positions:
            fl_scheduler_service.update_fl_scheduler(model_id, fake_session)
        mock_positions.assert_not_called()

    def test_remove_job_from_queue_reemits_queue_positions(self, fake_session, model_id):
        """Deleting a queued job (stop/abort of a queued model) re-ranks everything behind it."""
        fake_session.exec.return_value.all.return_value = [MagicMock()]
        with patch.object(fl_scheduler_service, "log_queue_positions") as mock_positions:
            fl_scheduler_service.remove_job_from_queue(model_id, fake_session)
        mock_positions.assert_called_once_with(fake_session)

    def test_remove_job_from_queue_without_jobs_does_not_reemit(self, fake_session, model_id):
        fake_session.exec.return_value.all.return_value = []
        with patch.object(fl_scheduler_service, "log_queue_positions") as mock_positions:
            fl_scheduler_service.remove_job_from_queue(model_id, fake_session)
        mock_positions.assert_not_called()


def test_check_for_queued_jobs_leaves_a_job_queued_while_its_trust_is_being_upgraded(
    fake_session, scheduler_id, model_id
):
    """A trust that holds an upgrade lease gets no job: the job stays QUEUED and the net is released."""
    trust = MagicMock(
        id=uuid4(), upgrade_lease_expires_at=datetime.utcnow() + timedelta(hours=1), last_upgrade_state=None
    )
    job = MagicMock(id=uuid4(), model_id=model_id, trusts=[trust], status=JobStatus.QUEUED)
    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[trust])),
    ]

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids") as validate,
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as revert,
    ):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert result is None
    assert job.status == JobStatus.QUEUED
    revert.assert_called_once_with(scheduler_id, fake_session)
    validate.assert_not_called()


def test_check_for_queued_jobs_leaves_a_job_queued_while_its_trust_has_an_uncleared_failed_upgrade(
    fake_session, scheduler_id, model_id
):
    """A FAILED upgrade releases the lease but leaves the site half-upgraded: it gets no job until cleared."""
    trust = MagicMock(id=uuid4(), upgrade_lease_expires_at=None, last_upgrade_state=UpgradeReportState.FAILED)
    job = MagicMock(id=uuid4(), model_id=model_id, trusts=[trust], status=JobStatus.QUEUED)
    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[trust])),
    ]

    with (
        patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids") as validate,
        patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup") as revert,
    ):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert result is None
    assert job.status == JobStatus.QUEUED
    revert.assert_called_once_with(scheduler_id, fake_session)
    validate.assert_not_called()


@pytest.mark.parametrize("state", [None, UpgradeReportState.SUCCEEDED, UpgradeReportState.BLOCKED])
def test_check_for_queued_jobs_assigns_a_trust_whose_last_upgrade_did_not_fail(
    fake_session, scheduler_id, model_id, state
):
    trust = MagicMock(id=uuid4(), upgrade_lease_expires_at=None, last_upgrade_state=state)
    job = MagicMock(id=uuid4(), model_id=model_id, trusts=[trust])
    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[trust])),
    ]
    fake_session.get.return_value = MagicMock()

    with patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=True):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert isinstance(result, IJobResponse)


def test_the_queued_job_query_excludes_trusts_with_a_failed_upgrade(fake_session, scheduler_id):
    """The first query, not only the lock re-check, skips them, so the jobs behind still run."""
    fake_session.exec.return_value.first.return_value = None
    with patch("flip_api.fl_services.services.fl_scheduler_service.revert_scheduler_pickup"):
        fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    sql = str(fake_session.exec.call_args_list[0].args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "last_upgrade_state = 'FAILED'" in sql
    assert "upgrade_lease_expires_at >" in sql


def test_check_for_queued_jobs_ignores_an_expired_lease(fake_session, scheduler_id, model_id):
    trust = MagicMock(
        id=uuid4(), upgrade_lease_expires_at=datetime.utcnow() - timedelta(minutes=1), last_upgrade_state=None
    )
    job = MagicMock(id=uuid4(), model_id=model_id, trusts=[trust])
    fake_session.exec.side_effect = [
        MagicMock(first=MagicMock(return_value=job)),
        MagicMock(all=MagicMock(return_value=[trust])),
    ]
    fake_session.get.return_value = MagicMock()

    with patch("flip_api.fl_services.services.fl_scheduler_service.validate_trust_ids", return_value=True):
        result = fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    assert isinstance(result, IJobResponse)


@pytest.mark.parametrize(
    ("function", "arg", "message", "rolls_back"),
    [
        ("remove_job", uuid4(), "Error reverting job pickup", True),
        ("remove_job_from_queue", uuid4(), "Error removing job from queue", True),
        ("revert_scheduler_pickup", uuid4(), "Error reverting scheduler pickup", True),
        ("update_fl_scheduler", uuid4(), "Error updating FL scheduler", True),
        ("get_net_by_job_id", uuid4(), "Error getting net by job ID", False),
        ("get_required_training_details", uuid4(), "Error getting required training details", False),
    ],
)
def test_db_failure_is_raised_as_database_error(fake_session, function, arg, message, rolls_back):
    """Writers roll back before raising; readers have nothing to roll back."""
    fake_session.get.side_effect = SQLAlchemyError("db down")
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match=message):
        getattr(fl_scheduler_service, function)(arg, fake_session)

    assert fake_session.rollback.called is rolls_back
    fake_session.commit.assert_not_called()


def test_get_nets_db_error(fake_session):
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match="Error getting nets"):
        fl_scheduler_service.get_nets(fake_session)


def test_check_for_available_net_db_error_rolls_back(fake_session):
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with pytest.raises(DatabaseError, match="Error checking for available net"):
        fl_scheduler_service.check_for_available_net(fake_session)

    fake_session.rollback.assert_called_once()


def test_check_for_queued_jobs_db_error_frees_the_scheduler(fake_session, scheduler_id):
    """The net was marked BUSY for this pickup, so a failed lookup must hand it back."""
    fake_session.exec.side_effect = SQLAlchemyError("db down")

    with (
        patch.object(fl_scheduler_service, "revert_scheduler_pickup") as mock_revert,
        pytest.raises(DatabaseError, match="Error checking for queued jobs"),
    ):
        fl_scheduler_service.check_for_queued_jobs(scheduler_id, fake_session)

    fake_session.rollback.assert_called_once()
    mock_revert.assert_called_once_with(scheduler_id, fake_session)


def test_resolve_backend_uses_the_given_net_without_querying(fake_session):
    net = INetDetails(endpoint="endpoint", name="net-1", fl_backend=FLBackend.FLOWER)

    assert fl_scheduler_service.resolve_backend(fake_session, net) == FLBackend.FLOWER
    fake_session.exec.assert_not_called()


def test_resolve_backend_reads_any_net_when_none_given(fake_session):
    fake_session.exec.return_value.first.return_value = FLBackend.NVFLARE

    assert fl_scheduler_service.resolve_backend(fake_session) == FLBackend.NVFLARE


def test_resolve_backend_without_nets_raises(fake_session):
    fake_session.exec.return_value.first.return_value = None

    with pytest.raises(ValueError, match="no FL nets are registered"):
        fl_scheduler_service.resolve_backend(fake_session)
