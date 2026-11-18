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

from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from fastapi import HTTPException

from trust_api.utils.http import (
    INVALID_QUERY,
    MAX_REFUSAL_DETAIL,
    REFUSAL_HEADER,
    UPSTREAM_ERROR_DETAIL,
    UpstreamRefusal,
    make_request,
)


# Mock httpx.AsyncClient
@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_success(mock_client):
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = Mock(return_value={"message": "success"})
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    result = await make_request("GET", "http://example.com")
    assert result == {"message": "success"}


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_request_error(mock_client):
    # Simulate a transport-layer error (DNS/connect timeout/etc.)
    req = httpx.Request("GET", "http://example.com")
    mock_client.return_value.__aenter__.return_value.request.side_effect = httpx.RequestError(
        "Connection failed", request=req
    )

    with pytest.raises(HTTPException) as exc_info:
        await make_request("GET", "http://example.com")

    assert exc_info.value.status_code == 502
    assert "Failed to connect to remote service:" in exc_info.value.detail


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_http_status_error(mock_client):
    # No exception raised by client.request; instead we get a 4xx response.
    mock_response = AsyncMock()
    mock_response.status_code = 404
    mock_response.text = "Not Found"
    # json() won't be called because status_code >= 400 triggers early raise.
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    with pytest.raises(HTTPException) as exc_info:
        await make_request("GET", "http://example.com")

    # The status code is kept (the hub tells failures apart by it, FLIP#1022); the body is not.
    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == UPSTREAM_ERROR_DETAIL


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_error_with_empty_body_gets_the_same_detail(mock_client):
    mock_response = AsyncMock()
    mock_response.status_code = 503
    mock_response.text = ""
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    with pytest.raises(HTTPException) as exc_info:
        await make_request("GET", "http://example.com")

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == UPSTREAM_ERROR_DETAIL


# Stands in for a value an upstream service read from its database and quoted in an error.
_ROW_MARKER = "ROWMARK7"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 403, 422, 500, 503])
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_neither_forwards_nor_logs_an_upstream_error_body(mock_client, caplog, status_code):
    """An upstream error is a status code and a fixed detail: its body reaches neither the caller nor the log."""
    mock_response = AsyncMock()
    mock_response.status_code = status_code
    mock_response.text = f'{{"detail":"The table \'{_ROW_MARKER}\' does not exist."}}'
    mock_response.json = Mock(return_value={"detail": f"The table '{_ROW_MARKER}' does not exist."})
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as exc_info:
        await make_request("POST", "http://data-access-api:8000/cohort", json_body={"query": "SELECT 1"})

    assert exc_info.value.status_code == status_code
    assert exc_info.value.detail == UPSTREAM_ERROR_DETAIL
    assert _ROW_MARKER not in caplog.text
    assert str(status_code) in caplog.text


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_does_not_log_a_non_json_body(mock_client, caplog):
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.text = f"<html>{_ROW_MARKER}</html>"
    mock_response.json = Mock(side_effect=ValueError("not JSON"))
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as exc_info:
        await make_request("GET", "http://example.com")

    assert exc_info.value.status_code == 502
    assert _ROW_MARKER not in caplog.text


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_non_json_response_is_a_502(mock_client):
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.text = "<html>gateway</html>"
    mock_response.json = Mock(side_effect=ValueError("not JSON"))
    mock_client.return_value.__aenter__.return_value.request.return_value = mock_response

    with pytest.raises(HTTPException) as exc_info:
        await make_request("GET", "http://example.com")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "External API returned non-JSON response"


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_forwards_arguments_without_mutating_headers(mock_client):
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.json = Mock(return_value={})
    request = mock_client.return_value.__aenter__.return_value.request
    request.return_value = mock_response
    headers = {"X-Key": "k"}

    await make_request("POST", "http://example.com", json_body={"a": 1}, params={"q": "1"}, headers=headers)

    request.assert_called_once_with(
        "POST", "http://example.com", json={"a": 1}, params={"q": "1"}, headers={"X-Key": "k"}
    )
    assert request.call_args.kwargs["headers"] is not headers


def _error_response(status_code: int, detail: object, *, marked: str | None = None) -> Mock:
    """An upstream error response, optionally carrying the refusal header."""
    response = Mock()
    response.status_code = status_code
    response.headers = {REFUSAL_HEADER: marked} if marked else {}
    response.json = Mock(return_value={"detail": detail})
    response.text = f'{{"detail": "{detail}"}}'
    return response


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_relays_a_marked_refusal_the_caller_asked_for(mock_client, caplog):
    """A validation refusal from data-access-api reaches the caller with its reason and its kind."""
    reason = "'pg_sleep' is not an allowed function."
    mock_client.return_value.__aenter__.return_value.request.return_value = _error_response(
        400, reason, marked=INVALID_QUERY
    )

    with caplog.at_level("DEBUG"), pytest.raises(UpstreamRefusal) as exc_info:
        await make_request("POST", "http://data-access-api:8000/cohort", relay_refusals=frozenset({INVALID_QUERY}))

    assert exc_info.value.status_code == 400
    assert exc_info.value.kind == INVALID_QUERY
    assert exc_info.value.detail == reason
    # The reason is the submitter's to read, not the log's.
    assert "pg_sleep" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marked", "relay"),
    [
        (None, frozenset({INVALID_QUERY})),
        (INVALID_QUERY, frozenset()),
        ("something_else", frozenset({INVALID_QUERY})),
    ],
    ids=["unmarked", "not-asked-for", "another-kind"],
)
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_make_request_relays_nothing_else(mock_client, caplog, marked, relay):
    """Recognised by the header and the caller's request for that kind: never by the body's wording."""
    mock_client.return_value.__aenter__.return_value.request.return_value = _error_response(
        400, f"The table '{_ROW_MARKER}' does not exist.", marked=marked
    )

    with caplog.at_level("DEBUG"), pytest.raises(HTTPException) as exc_info:
        await make_request("POST", "http://data-access-api:8000/cohort", relay_refusals=relay)

    assert not isinstance(exc_info.value, UpstreamRefusal)
    assert exc_info.value.detail == UPSTREAM_ERROR_DETAIL
    assert _ROW_MARKER not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail", [None, "", 42, ["a"], {"msg": "x"}], ids=["none", "empty", "number", "list", "object"]
)
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_a_marked_refusal_without_a_string_detail_falls_back_to_the_fixed_one(mock_client, detail):
    mock_client.return_value.__aenter__.return_value.request.return_value = _error_response(
        400, detail, marked=INVALID_QUERY
    )

    with pytest.raises(HTTPException) as exc_info:
        await make_request("POST", "http://example.com", relay_refusals=frozenset({INVALID_QUERY}))

    assert exc_info.value.detail == UPSTREAM_ERROR_DETAIL


@pytest.mark.asyncio
@patch("trust_api.utils.http.httpx.AsyncClient")
async def test_a_relayed_refusal_is_bounded_and_printable(mock_client):
    mock_client.return_value.__aenter__.return_value.request.return_value = _error_response(
        400, "bad\x1b[4mtoken\n" + "x" * 2000, marked=INVALID_QUERY
    )

    with pytest.raises(UpstreamRefusal) as exc_info:
        await make_request("POST", "http://example.com", relay_refusals=frozenset({INVALID_QUERY}))

    assert len(exc_info.value.detail) == MAX_REFUSAL_DETAIL
    assert exc_info.value.detail.isprintable()
