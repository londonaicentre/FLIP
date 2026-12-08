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
"""The live check of the XNAT data accounts (FLIP#2011), run here against a model of XNAT's permissions.

What matters about a checker is that it can fail: on an XNAT that refuses nothing, it must say so.
"""

import re
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import pytest
from fastapi import HTTPException

from imaging_api.scripts import check_data_accounts
from imaging_api.services import data_account
from tests.services.test_data_account import FakeXnat, _response

ADMIN = "admin"


class FakeSite(FakeXnat):
    """``FakeXnat``'s accounts, plus projects and who may do what in them.

    A session's cookie is the account's name. The administrator may do anything. Any other account may read and
    PUT inside the projects it is a Member of, and nothing else, unless ``refuses_nothing``.
    """

    def __init__(self, refuses_nothing: bool = False) -> None:
        super().__init__()
        self.refuses_nothing = refuses_nothing
        self.projects: dict[str, str] = {}  # XNAT id -> hub id
        self.deleted: list[str] = []
        self.subjects: set[tuple[str, str]] = set()

    def get(self, url, headers, timeout=None):
        return self.request("GET", url, headers)

    def request(self, method, url, headers, json=None, timeout=None, data=None):
        who = headers["Cookie"].removeprefix("JSESSIONID=")
        parts = [unquote(part) for part in urlsplit(url).path.split("/")[1:]]
        if who != ADMIN and not self.refuses_nothing:
            return self._as_member(who, method, parts)
        match method, parts:
            case "POST", ["data", "projects"]:
                xnat_id, hub_id = re.search(r'ID="([^"]+)" secondary_ID="([^"]+)"', data).groups()
                self.projects[xnat_id] = hub_id
                return _response(200)
            case "GET", ["data", "projects"]:
                return self._listing()
            case "DELETE", ["data", "projects", project]:
                self.deleted.append(project)
                return _response(200)
            case "PUT", ["data", "projects", project, "users", "Owners", name]:
                self.users[name]["groups"].add(f"{project}_owner")
                return _response(200)
            case "PUT", ["data", "projects", project, "subjects", subject]:
                self.subjects.add((project, subject))
                return _response(200)
            case "GET", ["data", "projects", project, "subjects", subject]:
                return _response(200 if (project, subject) in self.subjects else 404)
            case "PUT", ["xapi", "users", name, ("roles" | "groups") as kind, value]:
                self.users[name][kind].add(value)
                return _response(200)
            case _, ["xapi", "users", *_] | ["data", "projects", _, "users", "Members", _]:
                return super().request(method, f"http://xnat/{'/'.join(parts)}", {"Cookie": ADMIN}, json=json)
        return _response(200)

    def _listing(self):
        rows = [{"ID": xnat_id, "secondary_ID": hub_id} for xnat_id, hub_id in self.projects.items()]
        return _response(200, {"ResultSet": {"Result": rows}})

    def _as_member(self, who, method, parts):
        match method, parts:
            case "GET", ["data", "projects"]:
                return self._listing()
            case "POST", ["xapi", "users"]:
                return _response(201)  # XNAT's answer to a non-admin, who creates nobody
            case (("GET" | "PUT"), ["data", "projects", project, *rest]) if "users" not in rest:
                return _response(200 if f"{project}_member" in self.users[who]["groups"] else 404)
        return _response(403)

    def login(self, factory) -> str:
        user = self.users.get(factory.username)
        usable = user and user["password"] == factory.password and (user["enabled"] or self.refuses_nothing)
        if not usable:
            raise HTTPException(status_code=401, detail="refused")
        return factory.username


@pytest.fixture
def site(monkeypatch, request):
    fake = FakeSite(**getattr(request, "param", {}))
    monkeypatch.setattr(check_data_accounts.requests, "request", fake.request)
    monkeypatch.setattr(check_data_accounts.requests, "get", fake.get)
    monkeypatch.setattr(check_data_accounts, "get_xnat_auth_headers", lambda: {"Cookie": f"JSESSIONID={ADMIN}"})
    monkeypatch.setattr(data_account, "_state", data_account.DataAccountState.PENDING)
    monkeypatch.setattr(data_account, "_sessions", {})
    with patch.object(data_account.XnatTokenFactory, "get_xnat_cookie", autospec=True, side_effect=fake.login):
        yield fake


def _lines(capsys, prefix: str) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith(prefix)]


def test_every_check_holds_on_an_xnat_that_keeps_members_to_their_project(site, capsys):
    assert check_data_accounts.run(keep=False) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out
    assert out.count("PASS") == 25
    assert "all checks hold" in out


@pytest.mark.parametrize("site", [{"refuses_nothing": True}], indirect=True)
def test_it_fails_on_an_xnat_that_refuses_nothing(site, capsys):
    assert check_data_accounts.run(keep=False) == 1
    failed = " ".join(_lines(capsys, "FAIL"))
    for check in (
        "cannot delete a session",
        "cannot delete its project",
        "cannot read another FLIP project",
        "cannot write to another FLIP project",
        "the other project's account cannot read this one",
        "cannot make itself an Owner",
        "cannot give itself a site role",
        "cannot query the PACS",
        "a disabled account cannot sign in",
    ):
        assert check in failed


def test_it_leaves_nothing_behind(site):
    check_data_accounts.run(keep=False)
    assert sorted(site.deleted) == sorted(site.projects)
    assert [user["enabled"] for name, user in site.users.items() if name.startswith("flip_data_")] == [False, False]


def test_keep_leaves_the_projects_and_one_working_account(site):
    check_data_accounts.run(keep=True)
    assert site.deleted == []
    # The other project's account was disabled by the check of a deleted project's account, not by the clean-up.
    assert sorted(user["enabled"] for name, user in site.users.items() if name.startswith("flip_data_")) == [
        False,
        True,
    ]


def test_main_passes_the_flag_and_returns_the_exit_code(monkeypatch):
    monkeypatch.setattr("sys.argv", ["check_data_accounts", "--keep"])
    with patch.object(check_data_accounts, "run", return_value=1) as run:
        assert check_data_accounts.main() == 1
    run.assert_called_once_with(True)
