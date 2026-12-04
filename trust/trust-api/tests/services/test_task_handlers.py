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

import hashlib
import json
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from trust_api.services.task_handlers import (
    AES_KEY_BASE64,
    COHORT_ADMIN_KEY_HEADER,
    TASK_HANDLERS,
    TRUST_INTERNAL_SERVICE_KEY,
    TRUST_INTERNAL_SERVICE_KEY_HEADER,
    handle_cohort_query,
    handle_create_imaging,
    handle_delete_imaging,
    handle_get_imaging_status,
    handle_persist_cohort,
    handle_reimport_studies,
    handle_update_user_profile,
)
from trust_api.utils.http import INVALID_QUERY, REFUSAL_HEADER, UPSTREAM_ERROR_DETAIL


def _assert_trust_internal_auth_header(call_args) -> None:
    """Every trust-internal call (imaging-api, data-access-api) must carry the
    trust-internal service key header."""
    headers = call_args.kwargs.get("headers") or {}
    assert headers.get(TRUST_INTERNAL_SERVICE_KEY_HEADER) == TRUST_INTERNAL_SERVICE_KEY


def _assert_cohort_admin_header(call_args) -> None:
    """A cohort-DEFINING write (snapshot create/delete) must additionally carry the
    cohort-admin proof: the SHA-256 of AES_KEY_BASE64, never the key itself (FLIP#857)."""
    headers = call_args.kwargs.get("headers") or {}
    expected = hashlib.sha256(AES_KEY_BASE64.encode()).hexdigest()
    assert headers.get(COHORT_ADMIN_KEY_HEADER) == expected
    # Defence in depth: the raw key must never travel as a header value.
    assert AES_KEY_BASE64 not in headers.values()


IMAGING_PROJECT_ID = str(uuid4())
IMAGING_STATUS_PAYLOAD = {"imaging_project_id": IMAGING_PROJECT_ID, "encoded_query": "base64query"}


@pytest.fixture
def mock_make_request():
    with patch("trust_api.services.task_handlers.make_request", new_callable=AsyncMock) as mock:
        yield mock


# ---- Task handler registry ----


def test_task_handlers_registry():
    """All expected task types should be registered."""
    expected_types = {
        "cohort_query",
        "create_imaging",
        "delete_imaging",
        "get_imaging_status",
        "reimport_studies",
        "update_user_profile",
        "persist_cohort",
    }
    assert set(TASK_HANDLERS.keys()) == expected_types


# ---- Cohort query handler ----


@pytest.mark.asyncio
async def test_handle_cohort_query_success(mock_make_request):
    """Should call data-access-api then push results to hub."""
    mock_make_request.side_effect = [
        {"data": [{"name": "age", "results": [{"value": "30", "count": 5}]}]},  # data-access-api response
        {"message": "ok"},  # hub callback response
    ]

    payload = {
        "query": "SELECT 1",
        "query_name": "Test",
        "encrypted_project_id": "enc123",
        "query_id": "q1",
        "trust_id": "t1",
    }
    result = await handle_cohort_query(payload)

    assert result["success"] is True
    assert mock_make_request.call_count == 2

    # First call should be to data-access-api
    first_call = mock_make_request.call_args_list[0]
    assert first_call.kwargs["method"] == "POST"
    assert "/cohort" in first_call.kwargs["url"]
    # data-access-api now requires the trust-internal service key on /cohort.
    _assert_trust_internal_auth_header(first_call)
    # ...and, on the statistics route, the cohort-admin proof the fl-client cannot produce.
    _assert_cohort_admin_header(first_call)

    # Second call should be to central hub
    second_call = mock_make_request.call_args_list[1]
    assert second_call.kwargs["method"] == "POST"
    assert "/cohort/results" in second_call.kwargs["url"]


@pytest.mark.asyncio
async def test_handle_cohort_query_invalid_payload():
    """Should return failure on invalid payload."""
    result = await handle_cohort_query({"query": "SELECT 1"})

    assert result["success"] is False
    assert "validation error" in result["error"].lower()


@pytest.mark.asyncio
async def test_handle_cohort_query_error(mock_make_request):
    """When data-access-api fails, the trust still reports an error result to
    the hub so the per-trust UI status leaves "running" and shows "error"."""
    # First call (to data-access-api) fails; second call (to hub) succeeds.
    mock_make_request.side_effect = [
        Exception("Connection refused"),
        {"message": "ok"},
    ]

    payload = {
        "query": "SELECT 1",
        "query_name": "Test",
        "encrypted_project_id": "enc123",
        "query_id": "q1",
        "trust_id": "t1",
    }
    result = await handle_cohort_query(payload)

    assert result["success"] is False
    assert "Connection refused" in result["error"]

    # An error report must have been posted to the hub.
    assert mock_make_request.call_count == 2
    hub_call = mock_make_request.call_args_list[1]
    assert "/cohort/results" in hub_call.kwargs["url"]
    body = hub_call.kwargs["json_body"]
    assert body["query_id"] == "q1"
    assert body["trust_id"] == "t1"
    assert body["record_count"] == 0
    assert body["data"] == []
    assert body["error"] == "Connection refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 500])
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_handle_cohort_query_reports_a_category_not_the_upstream_text(mock_client, caplog, status_code):
    """What data-access-api said about a failed query reaches neither the hub, the task result nor the log.

    ``make_request`` is real here; only the HTTP client is stubbed, so this follows the text from
    the data-access-api response to everything the handler sends on.
    """
    marker = "ROWMARK7"
    data_access_error = Mock(status_code=status_code, text=f'{{"detail":"The table \'{marker}\' does not exist."}}')
    hub_ok = Mock(status_code=200, json=Mock(return_value={"message": "ok"}))
    request = mock_client.return_value.__aenter__.return_value.request
    request.side_effect = [data_access_error, hub_ok]

    payload = {
        "query": "SELECT person_id FROM omop.person",
        "query_name": "Test",
        "encrypted_project_id": "enc123",
        "query_id": "q1",
        "trust_id": "t1",
    }
    with caplog.at_level("DEBUG"):
        result = await handle_cohort_query(payload)

    expected = f"{status_code}: {UPSTREAM_ERROR_DETAIL}"
    assert result == {"success": False, "error": expected}

    hub_call = request.call_args_list[1]
    assert hub_call.args[1].endswith("/cohort/results")
    assert hub_call.kwargs["json"]["error"] == expected
    assert "error_detail" not in hub_call.kwargs["json"]
    assert marker not in json.dumps(hub_call.kwargs["json"])
    assert marker not in caplog.text


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_handle_cohort_query_tells_the_hub_why_the_validator_refused(mock_client, caplog):
    """A refusal data-access-api marked as being about the query reaches the hub with its reason.

    ``make_request`` is real; only the HTTP client is stubbed.
    """
    reason = "'pg_sleep' is not an allowed function."
    refusal = Mock(status_code=400, headers={REFUSAL_HEADER: INVALID_QUERY}, json=Mock(return_value={"detail": reason}))
    hub_ok = Mock(status_code=200, json=Mock(return_value={"message": "ok"}))
    request = mock_client.return_value.__aenter__.return_value.request
    request.side_effect = [refusal, hub_ok]

    payload = {
        "query": "SELECT pg_sleep(1) FROM omop.person",
        "query_name": "Test",
        "encrypted_project_id": "enc123",
        "query_id": "q1",
        "trust_id": "t1",
    }
    result = await handle_cohort_query(payload)

    assert result == {"success": False, "error": INVALID_QUERY, "status_code": 400}
    hub_call = request.call_args_list[1]
    assert hub_call.args[1].endswith("/cohort/results")
    assert hub_call.kwargs["json"]["error"] == INVALID_QUERY
    assert hub_call.kwargs["json"]["error_detail"] == reason
    assert hub_call.kwargs["json"]["record_count"] == 0


@pytest.mark.asyncio
async def test_handle_cohort_query_error_swallows_hub_post_failure(mock_make_request):
    """If reporting the error to the hub also fails, the handler still returns
    the original error rather than masking it with the hub-post failure."""
    mock_make_request.side_effect = [
        Exception("Database connection failed"),
        Exception("Hub unreachable"),
    ]

    payload = {
        "query": "SELECT 1",
        "query_name": "Test",
        "encrypted_project_id": "enc123",
        "query_id": "q1",
        "trust_id": "t1",
    }
    result = await handle_cohort_query(payload)

    assert result["success"] is False
    assert "Database connection failed" in result["error"]


# ---- Create imaging handler ----


@pytest.mark.asyncio
async def test_handle_create_imaging_success(mock_make_request):
    """Should call imaging-api to create project."""
    mock_make_request.return_value = {"ID": "img-123", "name": "Test Project"}

    payload = {"project_id": str(uuid4()), "trust_id": str(uuid4()), "project_name": "Test"}
    result = await handle_create_imaging(payload)

    assert result["success"] is True
    mock_make_request.assert_called_once()
    call_args = mock_make_request.call_args
    assert call_args.kwargs["method"] == "POST"
    assert "create-project-from-central-hub-project" in call_args.kwargs["url"]
    _assert_trust_internal_auth_header(call_args)


# ---- Delete imaging handler ----


@pytest.mark.asyncio
async def test_handle_delete_imaging_success(mock_make_request):
    """Should call imaging-api to delete project."""
    mock_make_request.return_value = {"status": "deleted"}

    imaging_project_id = str(uuid4())
    result = await handle_delete_imaging({"imaging_project_id": imaging_project_id})

    assert result["success"] is True
    mock_make_request.assert_awaited_once()
    call_args = mock_make_request.call_args
    assert call_args.kwargs["method"] == "DELETE"
    assert call_args.kwargs["url"].endswith(f"/projects/{imaging_project_id}")
    assert "params" not in call_args.kwargs
    _assert_trust_internal_auth_header(call_args)


@pytest.mark.asyncio
async def test_handle_delete_imaging_rejects_non_uuid_id(mock_make_request):
    """Should refuse an id that is not a UUID instead of interpolating it into the URL path."""
    result = await handle_delete_imaging({"imaging_project_id": "../other-resource"})

    assert result["success"] is False
    assert "imaging_project_id" in result["error"]
    mock_make_request.assert_not_called()


# ---- Get imaging status handler ----


@pytest.mark.asyncio
async def test_handle_get_imaging_status_success(mock_make_request):
    """Should call imaging-api status endpoint."""
    mock_make_request.return_value = {"import_status": {"total": 10, "imported": 8}}

    result = await handle_get_imaging_status(
        {
            "imaging_project_id": IMAGING_PROJECT_ID,
            "encoded_query": "base64query",
        }
    )

    assert result["success"] is True
    call_args = mock_make_request.call_args
    assert call_args.kwargs["method"] == "GET"
    assert "import_status_count" in call_args.kwargs["url"]
    _assert_trust_internal_auth_header(call_args)


# ---- Reimport studies handler ----


@pytest.mark.asyncio
async def test_handle_reimport_studies_success(mock_make_request):
    """Should call imaging-api reimport endpoint."""
    mock_make_request.return_value = {"status": "reimporting"}

    result = await handle_reimport_studies(
        {
            "imaging_project_id": IMAGING_PROJECT_ID,
            "encoded_query": "base64query",
        }
    )

    assert result["success"] is True
    call_args = mock_make_request.call_args
    assert call_args.kwargs["method"] == "PUT"
    assert "reimport" in call_args.kwargs["url"]
    _assert_trust_internal_auth_header(call_args)


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [handle_get_imaging_status, handle_reimport_studies])
async def test_imaging_status_and_reimport_reject_non_uuid_id(handler, mock_make_request):
    """Should refuse an id that is not a UUID instead of interpolating it into the URL path."""
    result = await handler({"imaging_project_id": "../other-resource", "encoded_query": "base64query"})

    assert result["success"] is False
    assert "imaging_project_id" in result["error"]
    mock_make_request.assert_not_called()


# ---- Update user profile handler ----


@pytest.mark.asyncio
async def test_handle_update_user_profile_success(mock_make_request):
    """Should call imaging-api users endpoint."""
    mock_make_request.return_value = {"status": "updated"}

    result = await handle_update_user_profile(
        {
            "email": "user@test.com",
            "enabled": True,
        }
    )

    assert result["success"] is True
    call_args = mock_make_request.call_args
    assert call_args.kwargs["method"] == "PUT"
    assert "/users" in call_args.kwargs["url"]
    _assert_trust_internal_auth_header(call_args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "payload"),
    [
        pytest.param(
            handle_create_imaging,
            {"project_id": str(uuid4()), "trust_id": str(uuid4()), "project_name": "Test"},
            id="create_imaging",
        ),
        pytest.param(handle_delete_imaging, {"imaging_project_id": str(uuid4())}, id="delete_imaging"),
        pytest.param(handle_get_imaging_status, IMAGING_STATUS_PAYLOAD, id="get_imaging_status"),
        pytest.param(handle_reimport_studies, IMAGING_STATUS_PAYLOAD, id="reimport_studies"),
        pytest.param(handle_update_user_profile, {"email": "user@test.com", "enabled": True}, id="update_user_profile"),
    ],
)
async def test_handler_reports_failure_on_error(mock_make_request, handler, payload):
    """Any upstream failure is reported as success=False with the original error text."""
    mock_make_request.side_effect = Exception("Service unavailable")

    result = await handler(dict(payload))

    assert result["success"] is False
    assert "Service unavailable" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "detail"),
    [(404, "Project not found"), (502, "Failed to connect")],
    ids=["project_gone_404", "xnat_unreachable_502"],
)
async def test_handle_get_imaging_status_reports_http_status_code(mock_make_request, status_code, detail):
    """Report the imaging-api status code structurally so the hub need not sniff the error string (FLIP#1022):
    404 means the XNAT project is gone; 502 is make_request's mapping of a transport failure, an unreachable XNAT."""
    mock_make_request.side_effect = HTTPException(status_code=status_code, detail=detail)

    result = await handle_get_imaging_status(dict(IMAGING_STATUS_PAYLOAD))

    assert result["success"] is False
    assert result["status_code"] == status_code


@pytest.mark.asyncio
async def test_handle_get_imaging_status_omits_status_code_for_non_http_errors(mock_make_request):
    """A non-HTTP failure has no meaningful status code — omit the key rather than invent one."""
    mock_make_request.side_effect = Exception("Service unavailable")

    result = await handle_get_imaging_status(
        {
            "imaging_project_id": IMAGING_PROJECT_ID,
            "encoded_query": "base64query",
        }
    )

    assert result["success"] is False
    assert "status_code" not in result


# ---- Persist cohort handler (FLIP#857) ----


@pytest.mark.asyncio
async def test_handle_persist_cohort_freezes_via_data_access_and_returns_facts(mock_make_request):
    """Forwards the snapshot request to data-access-api and returns its response as the result."""
    snapshot_facts = {
        "row_count": 24,
        "columns": ["modality", "accession_id"],
        "has_accessions": True,
        "snapshot_at": "2026-08-26T00:00:00+00:00",
        "query_hash": "abc123",
    }
    mock_make_request.return_value = snapshot_facts

    payload = {
        "project_id": str(uuid4()),
        "trust_id": str(uuid4()),
        "encrypted_project_id": "enc123",
        "query": "SELECT * FROM omop.image_occurrence",
        "query_id": str(uuid4()),
    }
    result = await handle_persist_cohort(payload)

    assert result["success"] is True
    assert json.loads(result["result"]) == snapshot_facts

    call = mock_make_request.call_args_list[0]
    assert call.kwargs["method"] == "POST"
    assert call.kwargs["url"].endswith("/cohort/snapshot")
    # Only the encrypted id + query go to data-access-api (its DataframeQuery schema).
    assert call.kwargs["json_body"] == {"encrypted_project_id": "enc123", "query": payload["query"]}
    _assert_trust_internal_auth_header(call)
    # Snapshot creation is a cohort-DEFINING write: it must also carry the cohort-admin proof
    # (FLIP#857), which fl-client cannot produce.
    _assert_cohort_admin_header(call)


@pytest.mark.asyncio
async def test_handle_persist_cohort_invalid_payload():
    """A malformed task payload fails validation before any request is made."""
    result = await handle_persist_cohort({"query": "SELECT 1"})

    assert result["success"] is False
    assert "validation error" in result["error"].lower()


@pytest.mark.asyncio
async def test_handle_persist_cohort_reports_data_access_failure(mock_make_request):
    """A refused snapshot (e.g. below-threshold 403) marks the task FAILED at the hub."""
    mock_make_request.side_effect = Exception("403: Cohort is too small for row-level data to be released.")

    payload = {
        "project_id": str(uuid4()),
        "trust_id": str(uuid4()),
        "encrypted_project_id": "enc123",
        "query": "SELECT * FROM omop.image_occurrence",
    }
    result = await handle_persist_cohort(payload)

    assert result["success"] is False
    assert "too small" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 403, 413, 503])
@patch("trust_api.services.task_handlers.make_request")
async def test_handle_persist_cohort_relays_the_refusal_status_code(mock_make_request, status_code):
    """The hub maps the status code to a category (refused / rejected / ...) instead of a generic failure."""
    mock_make_request.side_effect = HTTPException(status_code=status_code, detail="refused")

    payload = {
        "project_id": str(uuid4()),
        "trust_id": str(uuid4()),
        "encrypted_project_id": "enc123",
        "query": "SELECT * FROM omop.image_occurrence",
    }
    result = await handle_persist_cohort(payload)

    assert result["success"] is False
    assert result["status_code"] == status_code
