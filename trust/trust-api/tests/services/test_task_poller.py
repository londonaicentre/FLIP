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

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.exceptions import InvalidTag

import trust_api.services.task_poller as task_poller
from trust_api.services.task_poller import (
    _maybe_announce_identity,
    _poll_for_tasks,
    _process_task,
    _report_task_result,
    _send_heartbeat,
    run_poller,
)
from trust_api.utils.encryption import encrypt, task_context


@pytest.fixture(autouse=True)
def _reset_identity_logged():
    """The poller caches "identity announced" in a module global; reset per test."""
    task_poller._identity_logged = False
    yield
    task_poller._identity_logged = False


# ---- _maybe_announce_identity (EXPECTED_TRUST_ID self-check) ----


def test_announce_identity_logs_and_continues_when_no_expected_id(caplog):
    """With EXPECTED_TRUST_ID unset, the hub-resolved identity is just logged."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", ""), caplog.at_level("INFO"):
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
    assert any("Authenticated to hub as trust" in r.message for r in caplog.records)


def test_announce_identity_continues_when_expected_id_matches():
    """A matching EXPECTED_TRUST_ID must not exit the process."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", "abc-123"):
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
    # no SystemExit raised


def test_announce_identity_exits_on_expected_id_mismatch():
    """A mismatched EXPECTED_TRUST_ID means the wrong kit — the poller must exit."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", "expected-id"):
        with pytest.raises(SystemExit):
            _maybe_announce_identity({"trust_id": "different-id", "trust_name": "Some Trust"})


@pytest.mark.parametrize("typed", ["ABC-123", " abc-123 \n", "Abc-123\t"])
def test_announce_identity_matches_an_id_typed_in_another_case_or_with_spaces(typed):
    """The hub's id is a lower-case UUID; a kit line in upper case or with trailing whitespace is the
    same trust, and must not stop a correctly deployed trust-api (FLIP#2047)."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", typed):
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
    assert task_poller._identity_logged


def test_announce_identity_still_exits_on_a_different_id_after_normalising():
    with patch.object(task_poller, "EXPECTED_TRUST_ID", " ABC-124 "):
        with pytest.raises(SystemExit):
            _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Some Trust"})


def test_announce_identity_treats_a_padded_placeholder_as_unset():
    with patch.object(task_poller, "EXPECTED_TRUST_ID", " <run-make-register-trust> "):
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
    assert task_poller._identity_logged


def test_announce_identity_treats_a_kit_placeholder_as_unset(caplog):
    """A kit registration has not filled yet names no trust: the check is off, with one warning (FLIP#2047)."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", "<run-make-register-trust>"), caplog.at_level("INFO"):
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
        _maybe_announce_identity({"trust_id": "abc-123", "trust_name": "Open Trust (EC2)"})
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "placeholder" in warnings[0].getMessage()
    assert "self-check is off" in warnings[0].getMessage()
    assert any("Authenticated to hub as trust" in r.message for r in caplog.records)


def test_announce_identity_ignores_response_without_identity():
    """A response body lacking trust_id/trust_name is not an identity check."""
    with patch.object(task_poller, "EXPECTED_TRUST_ID", "expected-id"):
        _maybe_announce_identity({"message": "Heartbeat recorded"})  # no exit


# ---- _poll_for_tasks ----


@pytest.mark.asyncio
async def test_poll_for_tasks_success():
    """Should return the ``tasks`` list from the hub's identity-bearing response."""
    mock_client = AsyncMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "trust_id": "trust-uuid-1",
        "trust_name": "Open Trust (EC2)",
        "tasks": [
            {"id": "task-1", "task_type": "cohort_query", "payload": '{"query": "SELECT 1"}'},
        ],
    }
    mock_client.get.return_value = mock_response

    tasks = await _poll_for_tasks(mock_client)

    assert len(tasks) == 1
    assert tasks[0]["id"] == "task-1"
    assert tasks[0]["task_type"] == "cohort_query"
    # The poll URL has no trust-name segment — identity is the API key.
    assert mock_client.get.call_args[0][0].endswith("/tasks/pending")


@pytest.mark.asyncio
async def test_poll_for_tasks_empty():
    """Should return an empty list when the hub reports no pending tasks."""
    mock_client = AsyncMock()
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "trust_id": "trust-uuid-1",
        "trust_name": "Open Trust (EC2)",
        "tasks": [],
    }
    mock_client.get.return_value = mock_response

    tasks = await _poll_for_tasks(mock_client)

    assert tasks == []


@pytest.mark.asyncio
async def test_poll_for_tasks_error():
    """Should return empty list on error."""
    mock_client = AsyncMock()
    mock_client.get.side_effect = Exception("Connection refused")

    tasks = await _poll_for_tasks(mock_client)

    assert tasks == []


@pytest.mark.asyncio
async def test_poll_for_tasks_non_200():
    """Should return empty list on non-200 status."""
    mock_client = AsyncMock()
    mock_response = MagicMock()
    mock_response.status_code = 500
    mock_client.get.return_value = mock_response

    tasks = await _poll_for_tasks(mock_client)

    assert tasks == []


# ---- _send_heartbeat ----


@pytest.mark.asyncio
async def test_send_heartbeat_success():
    """Should POST to the heartbeat endpoint."""
    mock_client = AsyncMock()
    mock_client.post.return_value = MagicMock(is_success=True)

    await _send_heartbeat(mock_client)

    mock_client.post.assert_called_once()
    call_args = mock_client.post.call_args
    assert "/heartbeat" in call_args[0][0]


@pytest.mark.asyncio
async def test_send_heartbeat_records_what_the_hub_says_about_itself():
    """The reply's hub_version / aes_key_fingerprint land in hub_status (FLIP#1204)."""
    mock_client = AsyncMock()
    response = MagicMock(is_success=True)
    response.json.return_value = {"trust_id": "abc", "trust_name": "T", "hub_version": "v0.7.0"}
    mock_client.post.return_value = response

    with patch("trust_api.services.task_poller.hub_status") as recorder:
        await _send_heartbeat(mock_client)

    recorder.record.assert_called_once_with(response.json.return_value)


@pytest.mark.asyncio
async def test_send_heartbeat_forgets_the_hub_status_when_rejected_or_unreachable():
    """A hub that rotated its key rejects the heartbeat; the last "key matches" must not outlive that."""
    rejected = AsyncMock()
    rejected.post.return_value = MagicMock(is_success=False, status_code=401, text="bad key")
    unreachable = AsyncMock()
    unreachable.post.side_effect = ConnectionError("refused")

    for client in (rejected, unreachable):
        with patch("trust_api.services.task_poller.hub_status") as recorder:
            await _send_heartbeat(client)
        recorder.forget.assert_called_once_with()
        recorder.record.assert_not_called()


@pytest.mark.asyncio
async def test_send_heartbeat_posts_no_body_before_first_collection():
    """Until the health collector has a snapshot, the heartbeat must stay bodyless —
    the exact wire behavior of pre-collector trust-api builds."""
    mock_client = AsyncMock()
    mock_client.post.return_value = MagicMock(is_success=True)

    with patch("trust_api.services.task_poller.current_snapshot", return_value=None):
        await _send_heartbeat(mock_client)

    assert "json" not in mock_client.post.call_args.kwargs


@pytest.mark.asyncio
async def test_send_heartbeat_attaches_health_snapshot_body():
    """Once a snapshot exists, it rides along as the heartbeat JSON body."""
    snapshot = {
        "services": {"trust-api": {"status": "healthy", "version": "0.3.0", "response_ms": None}},
        "collected_at": "2026-08-06T12:00:00+00:00",
    }
    mock_client = AsyncMock()
    mock_client.post.return_value = MagicMock(is_success=True)

    with patch("trust_api.services.task_poller.current_snapshot", return_value=snapshot):
        await _send_heartbeat(mock_client)

    assert mock_client.post.call_args.kwargs["json"] == snapshot


@pytest.mark.asyncio
async def test_send_heartbeat_retries_bodyless_when_hub_rejects_snapshot():
    """A hub 422 on the snapshot must not cost liveness: telemetry is optional,
    last_heartbeat is not. The poller retries once without the body so the trust
    keeps reading Online while the rejection is investigated from the error log."""
    snapshot = {
        "services": {"trust-api": {"status": "healthy", "version": "0.3.0", "response_ms": None}},
        "collected_at": "2026-08-06T12:00:00+00:00",
    }
    mock_client = AsyncMock()
    mock_client.post.side_effect = [
        MagicMock(is_success=False, status_code=422, text='{"detail": "bad snapshot"}'),
        MagicMock(is_success=True),
    ]

    with patch("trust_api.services.task_poller.current_snapshot", return_value=snapshot):
        await _send_heartbeat(mock_client)

    assert mock_client.post.call_count == 2
    assert mock_client.post.call_args_list[0].kwargs["json"] == snapshot
    assert "json" not in mock_client.post.call_args_list[1].kwargs


@pytest.mark.asyncio
async def test_send_heartbeat_does_not_retry_on_non_422_rejection():
    """Auth/availability rejections (401/500) are not snapshot problems — a bodyless
    retry would just duplicate the failure and mask the real error."""
    snapshot = {"services": {}, "collected_at": "2026-08-06T12:00:00+00:00"}
    mock_client = AsyncMock()
    mock_client.post.return_value = MagicMock(is_success=False, status_code=401, text="Invalid API key")

    with patch("trust_api.services.task_poller.current_snapshot", return_value=snapshot):
        await _send_heartbeat(mock_client)

    assert mock_client.post.call_count == 1


@pytest.mark.asyncio
async def test_send_heartbeat_error():
    """Should not raise on transport error."""
    mock_client = AsyncMock()
    mock_client.post.side_effect = Exception("Network error")

    # Should not raise
    await _send_heartbeat(mock_client)


@pytest.mark.asyncio
async def test_send_heartbeat_logs_non_2xx_response(caplog):
    """A 401/403/404 from the hub must surface as an error in the trust log.
    httpx only raises on transport errors — without an explicit status check
    the trust silently believes the heartbeat landed while the hub never
    updates last_heartbeat, so Connection Status reports the trust 'offline'
    while it polls normally."""
    mock_client = AsyncMock()
    mock_client.post.return_value = MagicMock(
        is_success=False,
        status_code=401,
        text="Invalid API key",
    )

    with caplog.at_level("ERROR"):
        await _send_heartbeat(mock_client)

    assert any("Heartbeat rejected" in r.message and "401" in r.message for r in caplog.records)


# ---- _report_task_result ----


def _ok_client() -> AsyncMock:
    """An httpx-like client whose POST answers 200."""
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response
    return mock_client


@pytest.mark.asyncio
async def test_report_task_result_success():
    """Should POST result to hub."""
    mock_client = _ok_client()

    await _report_task_result(mock_client, "task-123", {"success": True, "result": "data"})

    mock_client.post.assert_called_once()
    call_args = mock_client.post.call_args
    assert "task-123" in call_args[0][0]
    assert call_args[1]["json"]["success"] is True


@pytest.mark.asyncio
async def test_report_task_result_error():
    """Should not raise on error, retries then gives up."""
    mock_client = AsyncMock()
    mock_client.post.side_effect = Exception("Network error")

    # Should not raise
    with patch("trust_api.services.task_poller.asyncio.sleep", new_callable=AsyncMock):
        await _report_task_result(mock_client, "task-123", {"success": True})
    # Should have retried 3 times
    assert mock_client.post.call_count == 3


@pytest.mark.asyncio
async def test_report_task_result_non_200_retries_then_gives_up():
    """Should retry on non-200 status and give up after max retries."""
    mock_response = AsyncMock()
    mock_response.status_code = 500
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_response

    with patch("trust_api.services.task_poller.asyncio.sleep", new_callable=AsyncMock):
        await _report_task_result(mock_client, "task-123", {"success": True})

    assert mock_client.post.call_count == 3


@pytest.mark.asyncio
async def test_report_task_result_failure_carries_error_and_no_null_status_code():
    """A failed task's error reaches the hub in the result field, and a handler that reports
    no status code must not gain a null one."""
    mock_client = _ok_client()

    await _report_task_result(mock_client, "task-123", {"success": False, "error": "Something went wrong"})

    payload = mock_client.post.call_args[1]["json"]
    assert payload["success"] is False
    assert "Something went wrong" in payload["result"]
    assert "status_code" not in json.loads(payload["result"])


@pytest.mark.asyncio
async def test_report_task_result_forwards_status_code():
    """The hub classifies a failed imaging-status refresh on the upstream status code (FLIP#1022),
    so it has to survive the trip through the result payload."""
    mock_client = _ok_client()

    await _report_task_result(
        mock_client,
        "task-123",
        {"success": False, "error": "404: Project not found", "status_code": 404},
    )

    payload = json.loads(mock_client.post.call_args[1]["json"]["result"])
    assert payload["status_code"] == 404
    assert payload["error"] == "404: Project not found"


# ---- _process_task ----


@pytest.mark.asyncio
async def test_process_task_dispatches_cohort_query():
    """Should dispatch to the correct handler based on task_type."""
    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS") as mock_handlers,
        patch("trust_api.services.task_poller.decrypt", side_effect=lambda x, **kwargs: x),
    ):
        mock_handler = AsyncMock(return_value={"success": True})
        mock_handlers.get.return_value = mock_handler

        task = {
            "id": "task-1",
            "task_type": "cohort_query",
            "payload": '{"query": "SELECT 1"}',
        }

        result = await _process_task(task)

        assert result["success"] is True
        mock_handler.assert_called_once_with({"query": "SELECT 1"})


@pytest.mark.asyncio
async def test_process_task_unknown_type():
    """Should return failure for unknown task type."""
    task = {
        "id": "task-1",
        "task_type": "unknown_type",
        "payload": "{}",
    }

    result = await _process_task(task)

    assert result["success"] is False
    assert "Unknown task type" in result["error"]


@pytest.mark.asyncio
async def test_process_task_invalid_payload():
    """Should return failure for invalid JSON payload."""
    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS") as mock_handlers,
        patch("trust_api.services.task_poller.decrypt", side_effect=lambda x, **kwargs: x),
    ):
        mock_handlers.get.return_value = AsyncMock()

        task = {
            "id": "task-1",
            "task_type": "cohort_query",
            "payload": "not valid json{{{",
        }

        result = await _process_task(task)

        assert result["success"] is False
        assert "Invalid payload" in result["error"]


@pytest.mark.asyncio
async def test_process_task_rejects_payload_that_fails_authentication():
    """A tampered payload, or one under another key, fails closed with a reason, not an empty error string."""
    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS") as mock_handlers,
        patch("trust_api.services.task_poller.decrypt", side_effect=InvalidTag()),
    ):
        handler = AsyncMock()
        mock_handlers.get.return_value = handler

        result = await _process_task({"id": "task-1", "task_type": "cohort_query", "payload": "tampered"})

        assert result["success"] is False
        assert "authentication" in result["error"].lower()
        handler.assert_not_called()


@pytest.mark.asyncio
async def test_process_task_rejects_payload_under_unknown_kid():
    """A payload whose envelope names a key this trust does not hold is reported, naming the kid."""
    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS") as mock_handlers,
        patch("trust_api.services.task_poller.decrypt", side_effect=KeyError("No key registered for kid 'trust-x'")),
    ):
        handler = AsyncMock()
        mock_handlers.get.return_value = handler

        result = await _process_task({"id": "task-1", "task_type": "cohort_query", "payload": "foreign"})

        assert result["success"] is False
        assert "trust-x" in result["error"]
        handler.assert_not_called()


@pytest.mark.asyncio
async def test_process_task_opens_a_payload_sealed_for_its_task_type():
    """End to end with the real cipher: the hub seals under ``task:<task_type>`` and the poller opens likewise."""
    key = os.urandom(32)
    sealed = encrypt(json.dumps({"query_id": "q1"}), key, context=task_context("cohort_query"))
    handler = AsyncMock(return_value={"success": True})

    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS", {"cohort_query": handler}),
        patch("trust_api.utils.encryption.get_aes_key", return_value=key),
    ):
        result = await _process_task({"id": "task-1", "task_type": "cohort_query", "payload": sealed})

    assert result["success"] is True
    handler.assert_awaited_once_with({"query_id": "q1"})


@pytest.mark.asyncio
async def test_process_task_rejects_a_payload_sealed_for_another_task_type():
    """Rewriting the unauthenticated ``task_type`` must not re-target a genuine payload at another handler."""
    key = os.urandom(32)
    sealed = encrypt(json.dumps({"imaging_project_id": "p1"}), key, context=task_context("get_imaging_status"))
    handler = AsyncMock()

    with (
        patch("trust_api.services.task_poller.TASK_HANDLERS", {"delete_imaging": handler}),
        patch("trust_api.utils.encryption.get_aes_key", return_value=key),
    ):
        result = await _process_task({"id": "task-1", "task_type": "delete_imaging", "payload": sealed})

    assert result["success"] is False
    assert "authentication" in result["error"].lower()
    handler.assert_not_called()


# ---- run_poller (integration) ----


@pytest.mark.asyncio
async def test_run_poller_processes_tasks_and_reports_results():
    """Should poll for tasks, process them, report results, then loop."""
    with (
        patch("trust_api.services.task_poller._send_heartbeat", new_callable=AsyncMock) as mock_heartbeat,
        patch("trust_api.services.task_poller._poll_for_tasks", new_callable=AsyncMock) as mock_poll,
        patch("trust_api.services.task_poller._process_task", new_callable=AsyncMock) as mock_process,
        patch("trust_api.services.task_poller._report_task_result", new_callable=AsyncMock) as mock_report,
        # The first sleep raises, breaking the infinite loop after one iteration.
        patch("trust_api.services.task_poller.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        mock_poll.return_value = [
            {"id": "task-1", "task_type": "cohort_query", "payload": "{}"},
        ]
        mock_process.return_value = {"success": True}

        with pytest.raises(asyncio.CancelledError):
            await run_poller()

        mock_heartbeat.assert_called_once()
        mock_poll.assert_called_once()
        mock_process.assert_called_once()
        mock_report.assert_called_once_with(mock_report.call_args[0][0], "task-1", {"success": True})


@pytest.mark.asyncio
async def test_run_poller_reports_error_on_task_exception():
    """Should report error result when a task processing raises an exception."""
    with (
        patch("trust_api.services.task_poller._send_heartbeat", new_callable=AsyncMock),
        patch("trust_api.services.task_poller._poll_for_tasks", new_callable=AsyncMock) as mock_poll,
        patch(
            "trust_api.services.task_poller._process_task",
            new_callable=AsyncMock,
            side_effect=Exception("handler crashed"),
        ),
        patch("trust_api.services.task_poller._report_task_result", new_callable=AsyncMock) as mock_report,
        patch("trust_api.services.task_poller.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        mock_poll.return_value = [{"id": "task-1", "task_type": "cohort_query", "payload": "{}"}]

        with pytest.raises(asyncio.CancelledError):
            await run_poller()

        # Should have reported an error result
        mock_report.assert_called_once()
        result_arg = mock_report.call_args[0][2]
        assert result_arg["success"] is False
        assert "handler crashed" in result_arg["error"]


@pytest.mark.asyncio
async def test_run_poller_continues_on_polling_error():
    """Should catch errors in the polling loop and continue."""
    with (
        patch(
            "trust_api.services.task_poller._send_heartbeat",
            new_callable=AsyncMock,
            side_effect=Exception("heartbeat failed"),
        ),
        patch("trust_api.services.task_poller.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        # Should not raise (exception is caught), but CancelledError from sleep breaks the loop
        with pytest.raises(asyncio.CancelledError):
            await run_poller()


@pytest.mark.asyncio
async def test_run_poller_ticks_fl_enrolment_with_the_hub_auth_headers():
    """FL enrolment (FLIP#1851) rides the poll loop, authenticated as the trust."""
    with (
        patch("trust_api.services.task_poller._send_heartbeat", new_callable=AsyncMock),
        patch("trust_api.services.task_poller._poll_for_tasks", new_callable=AsyncMock, return_value=[]) as mock_poll,
        patch("trust_api.services.task_poller.fl_enrolment.tick", new_callable=AsyncMock) as mock_tick,
        patch("trust_api.services.task_poller.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_poller()

    mock_tick.assert_awaited_once_with(mock_tick.call_args[0][0], task_poller._auth_headers())
    mock_poll.assert_called_once()


@pytest.mark.asyncio
async def test_run_poller_still_polls_when_fl_enrolment_cannot_reach_its_store(tmp_path):
    """An enrolment fault is logged by tick() itself and never costs the task poll."""
    from types import SimpleNamespace

    from trust_api.services import fl_enrolment

    broken = SimpleNamespace(
        FL_ENROLMENT=True,
        FL_BACKEND="nvflare",
        FL_ENROLMENT_STORE="k8s-secret",
        FL_ENROLMENT_SECRET_NAME="absent",  # pragma: allowlist secret
        FL_ENROLMENT_DIR=str(tmp_path),
        CENTRAL_HUB_API_URL="http://hub/api",
    )
    fl_enrolment.reset()
    with (
        patch.object(fl_enrolment, "get_settings", return_value=broken),
        patch("trust_api.services.task_poller._send_heartbeat", new_callable=AsyncMock),
        patch("trust_api.services.task_poller._poll_for_tasks", new_callable=AsyncMock, return_value=[]) as mock_poll,
        patch("trust_api.services.task_poller.asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_poller()
    fl_enrolment.reset()

    mock_poll.assert_called_once()
