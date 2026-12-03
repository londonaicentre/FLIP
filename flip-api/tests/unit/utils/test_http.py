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

from unittest.mock import MagicMock, patch

import httpx
import pytest

from flip_api.utils import http
from flip_api.utils.http import http_delete, http_get, http_post

# What every FL API call must carry: the key, in its configured header (fl-api requires it on every route but /health).
KEY_HEADER = {"X-FL-API-Key": "test-fl-api-key"}

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fl_api_key_settings():
    settings = MagicMock(FL_API_KEY_HEADER="X-FL-API-Key", FL_API_KEY="test-fl-api-key")
    with patch.object(http, "get_settings", return_value=settings):
        yield


@pytest.fixture
def json_response():
    mock = MagicMock()
    mock.json.return_value = {"status": "ok"}
    mock.raise_for_status.return_value = None
    return mock


@pytest.fixture
def text_response():
    mock = MagicMock()
    mock.json.side_effect = ValueError("not json")
    mock.text = "plain text"
    mock.raise_for_status.return_value = None
    return mock


@pytest.fixture
def error_response():
    mock = MagicMock()
    mock.raise_for_status.side_effect = httpx.HTTPStatusError(
        "404 Not Found", request=MagicMock(), response=MagicMock()
    )
    return mock


# ---------------------------------------------------------------------------
# All verbs: response decoding and error propagation
# ---------------------------------------------------------------------------

VERBS = [
    pytest.param("get", http_get, "http://example.com/resource", id="get"),
    pytest.param("post", http_post, "http://example.com/resource", id="post"),
    pytest.param("delete", http_delete, "http://example.com/resource/1", id="delete"),
]


@pytest.mark.parametrize(("method", "call", "url"), VERBS)
def test_returns_json(method, call, url, json_response):
    kwargs = {"data": {"key": "value"}} if method == "post" else {}
    with patch.object(httpx.Client, method, return_value=json_response):
        result = call(url, **kwargs)
    assert result == {"status": "ok"}


@pytest.mark.parametrize(("method", "call", "url"), VERBS)
def test_returns_text_when_no_json(method, call, url, text_response):
    with patch.object(httpx.Client, method, return_value=text_response):
        result = call(url)
    assert result == "plain text"


@pytest.mark.parametrize(("method", "call", "url"), VERBS)
def test_raises_on_http_status_error(method, call, url, error_response):
    with patch.object(httpx.Client, method, return_value=error_response):
        with pytest.raises(httpx.HTTPStatusError):
            call(url)


@pytest.mark.parametrize(("method", "call", "url"), VERBS)
def test_raises_on_request_error(method, call, url):
    with patch.object(httpx.Client, method, side_effect=httpx.ConnectError("connection refused")):
        with pytest.raises(httpx.RequestError):
            call(url)


# ---------------------------------------------------------------------------
# http_get
# ---------------------------------------------------------------------------


def test_http_get_passes_request_id_header(json_response):
    with patch.object(httpx.Client, "get", return_value=json_response) as mock_get:
        http_get("http://example.com/resource", request_id="req-1")
    mock_get.assert_called_once_with("http://example.com/resource", headers={**KEY_HEADER, "x-request-id": "req-1"})


def test_http_get_no_request_id_sends_only_the_key(json_response):
    with patch.object(httpx.Client, "get", return_value=json_response) as mock_get:
        http_get("http://example.com/resource")
    mock_get.assert_called_once_with("http://example.com/resource", headers=KEY_HEADER)


def test_http_get_passes_timeout_when_provided(json_response):
    with patch.object(httpx.Client, "get", return_value=json_response) as mock_get:
        http_get("http://example.com/resource", timeout=5.0)
    mock_get.assert_called_once_with(
        "http://example.com/resource",
        headers=KEY_HEADER,
        timeout=5.0,
    )


def test_http_get_omits_timeout_when_none(json_response):
    with patch.object(httpx.Client, "get", return_value=json_response) as mock_get:
        http_get("http://example.com/resource", timeout=None)
    assert "timeout" not in mock_get.call_args.kwargs


# ---------------------------------------------------------------------------
# http_post
# ---------------------------------------------------------------------------


def test_http_post_passes_request_id_header(json_response):
    with patch.object(httpx.Client, "post", return_value=json_response) as mock_post:
        http_post("http://example.com/resource", request_id="req-2", data={"x": 1})
    mock_post.assert_called_once_with(
        "http://example.com/resource",
        headers={**KEY_HEADER, "Content-Type": "application/json", "x-request-id": "req-2"},
        json={"x": 1},
    )


def test_http_post_no_request_id_omits_x_request_id_header(json_response):
    with patch.object(httpx.Client, "post", return_value=json_response) as mock_post:
        http_post("http://example.com/resource", data={"x": 1})
    call_headers = mock_post.call_args.kwargs["headers"]
    assert "x-request-id" not in call_headers
    assert call_headers["Content-Type"] == "application/json"


def test_http_post_passes_timeout_when_provided(json_response):
    with patch.object(httpx.Client, "post", return_value=json_response) as mock_post:
        http_post("http://example.com/resource", data={}, timeout=5.0)
    mock_post.assert_called_once_with(
        "http://example.com/resource",
        headers={**KEY_HEADER, "Content-Type": "application/json"},
        json={},
        timeout=5.0,
    )


def test_http_post_omits_timeout_when_none(json_response):
    with patch.object(httpx.Client, "post", return_value=json_response) as mock_post:
        http_post("http://example.com/resource", data={}, timeout=None)
    assert "timeout" not in mock_post.call_args.kwargs


# ---------------------------------------------------------------------------
# http_delete
# ---------------------------------------------------------------------------


def test_http_delete_passes_request_id_header(json_response):
    with patch.object(httpx.Client, "delete", return_value=json_response) as mock_del:
        http_delete("http://example.com/resource/1", request_id="req-3")
    mock_del.assert_called_once_with("http://example.com/resource/1", headers={**KEY_HEADER, "x-request-id": "req-3"})


def test_http_delete_no_request_id_sends_only_the_key(json_response):
    with patch.object(httpx.Client, "delete", return_value=json_response) as mock_del:
        http_delete("http://example.com/resource/1")
    mock_del.assert_called_once_with("http://example.com/resource/1", headers=KEY_HEADER)


# ---------------------------------------------------------------------------
# http_put
# ---------------------------------------------------------------------------


def test_http_put_sends_the_key_and_the_json_body(json_response):
    with patch.object(httpx.Client, "put", return_value=json_response) as mock_put:
        http.http_put("http://example.com/supernode_keys/Trust_1", {"public_key": "KEY"}, timeout=30)
    mock_put.assert_called_once_with(
        "http://example.com/supernode_keys/Trust_1",
        headers={**KEY_HEADER, "Content-Type": "application/json"},
        json={"public_key": "KEY"},
        timeout=30,
    )


def test_http_put_raises_on_an_error_status(error_response):
    with patch.object(httpx.Client, "put", return_value=error_response), pytest.raises(httpx.HTTPStatusError):
        http.http_put("http://example.com/supernode_keys/Trust_1", {"public_key": "KEY"})


# --- query parameters (the FL API's ?study=, repeated per study) ---------------------------------

STUDY_PARAMS = [("study", "a"), ("study", "b")]


def test_http_get_forwards_params(json_response):
    with patch.object(httpx.Client, "get", return_value=json_response) as mock_get:
        http_get("http://example.com/resource", params=STUDY_PARAMS)
    assert mock_get.call_args.kwargs["params"] == STUDY_PARAMS


def test_http_post_forwards_params(json_response):
    with patch.object(httpx.Client, "post", return_value=json_response) as mock_post:
        http_post("http://example.com/resource", params=STUDY_PARAMS)
    assert mock_post.call_args.kwargs["params"] == STUDY_PARAMS


def test_http_delete_forwards_params(json_response):
    with patch.object(httpx.Client, "delete", return_value=json_response) as mock_delete:
        http_delete("http://example.com/resource", params=STUDY_PARAMS)
    assert mock_delete.call_args.kwargs["params"] == STUDY_PARAMS
