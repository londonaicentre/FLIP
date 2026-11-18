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

from trust_api.utils.http import UPSTREAM_ERROR_DETAIL, make_request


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
