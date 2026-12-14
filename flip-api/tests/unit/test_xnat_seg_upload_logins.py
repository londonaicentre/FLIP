# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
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
"""Which XNAT login the SEG upload and the recorder's segment 3 use, since FLIP's administrator holds no data
access (FLIP#1569) and the service account owns every project the imaging import makes."""

import argparse
from pathlib import Path
from typing import Any

import pytest
import requests

from tests import xnat_seg_upload

KIT = """# a dev trust kit
XNAT_WEB_PORT=28105
XNAT_ADMIN_USER=flipAdmin
XNAT_ADMIN_PASSWORD=admin-pw
XNAT_SERVICE_USER=flipServiceAccount
XNAT_SERVICE_PASSWORD=service-pw
"""


@pytest.fixture
def trust_dir(tmp_path: Path) -> Path:
    (tmp_path / ".env.GSTT.development").write_text(KIT)
    return tmp_path


def test_the_service_account_comes_from_the_kit_that_publishes_the_port(trust_dir: Path) -> None:
    # xnat-web's loopback port is the web port + 10000 when the kit names none.
    login = xnat_seg_upload.kit_service_login("http://127.0.0.1:38105", trust_dir)
    assert login == ("flipServiceAccount", "service-pw")
    assert xnat_seg_upload.kit_service_login("http://127.0.0.1:9999", trust_dir) is None


class Recorder:
    """Stands in for requests.Session: one project mirroring FLIP project ``flip-1``."""

    def __init__(self, project_listed: bool = True, put_status: int = 200) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.auth: Any = None
        self.project_listed = project_listed
        self.put_status = put_status

    def get(self, url: str, timeout: int) -> Any:
        self.calls.append(("GET", url, self.auth))
        rows = [{"ID": "xnat-1", "secondary_ID": "flip-1"}] if self.project_listed else []
        return _Response(200, {"ResultSet": {"Result": rows}})

    def put(self, url: str, timeout: int) -> Any:
        self.calls.append(("PUT", url, self.auth))
        return _Response(self.put_status, {})


class _Response:
    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_grant_member_adds_the_user_as_the_service_account(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Recorder()
    monkeypatch.setattr(xnat_seg_upload.requests, "Session", lambda: session)
    project = xnat_seg_upload.grant_member("http://x", ("svc", "pw"), "flip-1", "flipAdmin")
    assert project == "xnat-1"
    assert session.calls[-1] == ("PUT", "http://x/data/projects/xnat-1/users/Members/flipAdmin", ("svc", "pw"))


def test_grant_member_waits_for_the_import(monkeypatch: pytest.MonkeyPatch) -> None:
    session = Recorder(project_listed=False)
    monkeypatch.setattr(xnat_seg_upload.requests, "Session", lambda: session)
    assert xnat_seg_upload.grant_member("http://x", ("svc", "pw"), "flip-1", "flipAdmin") is None
    assert [method for method, *_ in session.calls] == ["GET"]


def test_a_refused_membership_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xnat_seg_upload.requests, "Session", lambda: Recorder(put_status=403))
    with pytest.raises(xnat_seg_upload.SegUploadError, match="Members failed with HTTP 403"):
        xnat_seg_upload.grant_member("http://x", ("svc", "pw"), "flip-1", "flipAdmin")


@pytest.mark.parametrize(
    ("username", "password", "expected"),
    [
        (None, None, ("flipServiceAccount", "service-pw")),  # the default: the account that owns the project
        ("someone", "their-pw", ("someone", "their-pw")),  # an explicit login wins
        (None, "orphan-pw", ("flipServiceAccount", "service-pw")),  # a password alone names no one
    ],
)
def test_the_upload_signs_in_as_the_service_account_unless_told_otherwise(
    monkeypatch: pytest.MonkeyPatch, trust_dir: Path, username: str | None, password: str | None, expected: Any
) -> None:
    session = Recorder(project_listed=False)
    monkeypatch.setattr(xnat_seg_upload.requests, "Session", lambda: session)
    real = xnat_seg_upload.kit_service_login
    monkeypatch.setattr(xnat_seg_upload, "kit_service_login", lambda url: real(url, trust_dir))
    args = argparse.Namespace(xnat_username=username, xnat_password=password, flip_project_id="flip-1", limit=0)
    assert xnat_seg_upload.process_xnat("http://127.0.0.1:28105", args) == 0
    assert session.auth == expected


def test_no_kit_and_no_login_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xnat_seg_upload, "kit_service_login", lambda url: None)
    args = argparse.Namespace(xnat_username=None, xnat_password=None, flip_project_id="flip-1", limit=0)
    with pytest.raises(xnat_seg_upload.SegUploadError, match="no XNAT login"):
        xnat_seg_upload.process_xnat("http://127.0.0.1:9999", args)


def test_the_kit_names_its_trust(trust_dir: Path) -> None:
    values = xnat_seg_upload.kit_values("http://127.0.0.1:28105", trust_dir)
    assert values is not None
    assert values["_KIT_CODE"] == "GSTT"
