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

from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from imaging_api.config import get_settings
from imaging_api.main import app
from imaging_api.utils.internal_auth import authenticate_fl_client, authenticate_internal_service, fl_client_key

# fl_client_key("abc-123_x"), pinned alike in the services, the trust Makefile and the Helm chart.
PINNED_FL_CLIENT_KEY = "a388d819a22203daba57bef3eaa6fbd4abb10a6a720f7630a91756672adce472"  # pragma: allowlist secret

VALID_KEY = "trust-internal-key-abc123"
HEADER_NAME = get_settings().TRUST_INTERNAL_SERVICE_KEY_HEADER


def _patch_key(value: str):
    """Patch the configured key without rebuilding Settings."""
    return patch.object(get_settings(), "TRUST_INTERNAL_SERVICE_KEY", value)


def test_valid_key_passes():
    with _patch_key(VALID_KEY):
        # No exception means success
        authenticate_internal_service(api_key=VALID_KEY)


def test_missing_key_rejected():
    with _patch_key(VALID_KEY):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_internal_service(api_key=None)
        assert exc_info.value.status_code == 401
        assert "missing" in exc_info.value.detail.lower()


def test_empty_key_rejected():
    with _patch_key(VALID_KEY):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_internal_service(api_key="")
        assert exc_info.value.status_code == 401
        assert "missing" in exc_info.value.detail.lower()


def test_invalid_key_rejected():
    with _patch_key(VALID_KEY):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_internal_service(api_key="wrong-key")  # pragma: allowlist secret
        assert exc_info.value.status_code == 401
        assert "invalid" in exc_info.value.detail.lower()


def test_unconfigured_key_rejects_all_callers():
    """Fail-closed: even with a valid-looking key, a missing configured key blocks access."""
    with _patch_key(""):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_internal_service(api_key=VALID_KEY)
        assert exc_info.value.status_code == 401
        assert "not configured" in exc_info.value.detail.lower()


# ---- End-to-end: routers reject unauthenticated requests; /health stays open ----


def test_health_endpoint_does_not_require_auth():
    """/health must remain reachable for Docker healthchecks."""
    client = TestClient(app)
    with _patch_key(VALID_KEY):
        resp = client.get("/health")
    assert resp.status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/projects/abc"),
        ("PUT", "/users"),
        ("GET", "/imaging/ping_pacs/1"),
        ("GET", "/retrieval/import_status_count/abc?encoded_query=eA=="),
    ],
)
def test_protected_endpoints_reject_missing_header(method, path):
    """Routers must 401 when no header is sent — even before any handler logic runs."""
    client = TestClient(app)
    with _patch_key(VALID_KEY):
        resp = client.request(method, path)
    assert resp.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("DELETE", "/projects/abc"),
        ("PUT", "/users"),
    ],
)
def test_protected_endpoints_reject_wrong_key(method, path):
    client = TestClient(app)
    with _patch_key(VALID_KEY):
        resp = client.request(method, path, headers={HEADER_NAME: "wrong-key"})
    assert resp.status_code == 401


# ---- Each key opens only its caller's routes ----

FL_KEY = fl_client_key(VALID_KEY)


def test_fl_client_key_is_a_one_way_derivative():
    # The trust Makefile and the Helm chart compute the same value; pin it.
    assert fl_client_key("abc-123_x") == PINNED_FL_CLIENT_KEY
    assert FL_KEY != VALID_KEY


def test_fl_client_key_passes_fl_check():
    with _patch_key(VALID_KEY):
        authenticate_fl_client(api_key=FL_KEY)


def test_trust_internal_key_rejected_by_fl_check():
    with _patch_key(VALID_KEY):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_fl_client(api_key=VALID_KEY)
        assert exc_info.value.status_code == 401


def test_fl_check_fails_closed_when_unconfigured():
    with _patch_key(""):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_fl_client(api_key=fl_client_key(""))
        assert exc_info.value.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/projects/create-project-from-central-hub-project"),
        ("DELETE", "/projects/abc"),
        ("PUT", "/users"),
        ("GET", "/retrieval/import_status_count/abc"),
        ("GET", "/imaging/ping_pacs"),
        ("PUT", "/retrieval/reimport_imaging_project_studies/abc"),
    ],
)
def test_control_routes_refuse_the_fl_client_key(method, path):
    client = TestClient(app)
    with _patch_key(VALID_KEY):
        resp = client.request(method, path, headers={HEADER_NAME: FL_KEY})
    assert resp.status_code == 401


@pytest.mark.parametrize(("method", "path"), [("POST", "/download/images/net-1"), ("PUT", "/upload/images/net-1")])
def test_fl_routes_refuse_the_trust_internal_key(method, path):
    client = TestClient(app)
    with _patch_key(VALID_KEY):
        resp = client.request(method, path, headers={HEADER_NAME: VALID_KEY})
    assert resp.status_code == 401


def test_a_key_of_the_other_kind_is_named_in_the_log_and_not_in_the_reply():
    """A release mismatch (a caller started from another checkout) must not read as a wrong key in the log."""
    with _patch_key(VALID_KEY), patch("imaging_api.utils.internal_auth.logger") as log:
        with pytest.raises(HTTPException) as as_fl_client:
            authenticate_fl_client(api_key=VALID_KEY)
        with pytest.raises(HTTPException) as as_internal:
            authenticate_internal_service(api_key=fl_client_key(VALID_KEY))
    assert [call.args[0].rsplit(": ", 1)[1] for call in log.warning.call_args_list] == [
        "the caller sent the trust-internal key.",
        "the caller sent the fl-client's key.",
    ]
    assert as_fl_client.value.detail == as_internal.value.detail == "Invalid trust-internal service key."
