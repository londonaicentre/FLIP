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
"""The XNAT data accounts: one per FLIP project, a Member of that project alone (FLIP#2011)."""

import asyncio
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

import pytest
from fastapi import HTTPException

from imaging_api.config import get_settings
from imaging_api.routers.schemas import Project
from imaging_api.services import data_account
from imaging_api.services.data_account import DataAccountState

XNAT_A, HUB_A = "6d3c7c9e-7a51-4b1a-9c2e-0d7f2f0f6a11", "11111111-2222-4333-8444-555555555555"
XNAT_B, HUB_B = "0b7e8c43-2a54-4d39-a1a3-3f1f9b6a2c55", "66666666-7777-4888-9999-aaaaaaaaaaaa"
USER_A = "flip_data_11111111222243338444555555555555"
ADMIN = {"Cookie": "JSESSIONID=admin"}


def _project(xnat_id: str, hub_id: str) -> Project:
    return Project(ID=xnat_id, secondary_ID=hub_id, name=xnat_id, pi_firstname="", pi_lastname="", URI=f"/p/{xnat_id}")


PROJECT_A, PROJECT_B = _project(XNAT_A, HUB_A), _project(XNAT_B, HUB_B)


def _response(status: int, body=None) -> MagicMock:
    response = MagicMock(status_code=status, text="")
    response.json.return_value = body
    return response


class FakeXnat:
    """The account routes ``ensure_account`` uses, with what XNAT 1.10.2.1 was seen to do: a PUT on roles adds
    and does not replace, and adding a user XNAT does not have to a project answers 200 and adds nobody."""

    def __init__(self) -> None:
        self.users: dict[str, dict] = {}
        self.sessions: list[str] = []

    def request(self, method, url, headers, json=None, timeout=None):
        self.sessions.append(headers["Cookie"])
        parts = [unquote(part) for part in url.split("://", 1)[1].split("/")[1:]]
        match method, parts:
            case "POST", ["xapi", "users"]:
                if json["username"] in self.users:
                    return _response(409)
                self.users[json["username"]] = {**json, "roles": {"SiteUser"}, "groups": set()}
                return _response(201)
            case _, ["xapi", "users", name, *_] if name not in self.users:
                return _response(404)
            case "GET", ["xapi", "users", name]:
                return _response(200, self.users[name])
            case "PUT", ["xapi", "users", name]:
                self.users[name].update(json)
                return _response(200)
            case "PUT", ["xapi", "users", name, "enabled", flag]:
                self.users[name]["enabled"] = flag == "true"
                return _response(200)
            case "PUT", ["xapi", "users", name, "roles"]:
                self.users[name]["roles"] |= set(json)
                return _response(200)
            case "GET", ["xapi", "users", name, kind]:
                return _response(200, sorted(self.users[name][kind]))
            case "DELETE", ["xapi", "users", name, kind, value]:
                self.users[name][kind].discard(value)
                return _response(200)
            case "PUT", ["data", "projects", project, "users", "Members", name]:
                if name in self.users:
                    self.users[name]["groups"].add(f"{project}_member")
                rows = [
                    {"login": u, "displayname": "Members"}
                    for u, v in self.users.items()
                    if f"{project}_member" in v["groups"]
                ]
                return _response(200, {"ResultSet": {"Result": [{"login": "admin", "displayname": "Owners"}, *rows]}})
        raise AssertionError(f"unexpected XNAT call: {method} {url}")


@pytest.fixture
def xnat(monkeypatch):
    fake = FakeXnat()
    monkeypatch.setattr(data_account.requests, "request", fake.request)
    return fake


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(data_account, "_state", DataAccountState.PENDING)
    monkeypatch.setattr(data_account, "_sessions", {})


class TestIdentity:
    def test_the_name_comes_from_the_hub_project_id_and_keeps_an_underscore(self):
        assert data_account.username_for(HUB_A) == USER_A

    def test_an_id_that_is_not_a_uuid_has_no_account(self):
        with pytest.raises(ValueError, match="badly formed"):
            data_account.username_for("../admin")

    def test_each_project_has_its_own_password_which_does_not_show_the_provisioning_one(self):
        a, b = data_account._password(USER_A), data_account._password(data_account.username_for(HUB_B))
        assert a != b
        assert get_settings().XNAT_SERVICE_PASSWORD not in a

    def test_the_password_follows_the_provisioning_password(self, monkeypatch):
        before = data_account._password(USER_A)
        monkeypatch.setattr(get_settings(), "XNAT_SERVICE_PASSWORD", "rotated")
        assert data_account._password(USER_A) != before


class TestEnsureAccount:
    def test_a_new_account_is_a_member_of_its_project_and_nothing_else(self, xnat):
        data_account.ensure_account(PROJECT_A, ADMIN)
        user = xnat.users[USER_A]
        assert user["roles"] == {"SiteUser", "non_expiring"}
        assert user["groups"] == {f"{XNAT_A}_member"}
        assert user["enabled"] is True
        assert user["password"] == data_account._password(USER_A)
        assert set(xnat.sessions) == {"JSESSIONID=admin"}

    def test_an_account_that_drifted_is_brought_back(self, xnat):
        data_account.ensure_account(PROJECT_A, ADMIN)
        xnat.users[USER_A].update(password="stale", enabled=False)  # pragma: allowlist secret
        xnat.users[USER_A]["roles"].add("Administrator")
        xnat.users[USER_A]["groups"] |= {"ALL_DATA_ADMIN", f"{XNAT_B}_member", f"{XNAT_A}_owner"}

        data_account.ensure_account(PROJECT_A, ADMIN)

        user = xnat.users[USER_A]
        assert user["roles"] == {"SiteUser", "non_expiring"}
        assert user["groups"] == {f"{XNAT_A}_member"}
        assert user["enabled"] is True
        assert user["password"] == data_account._password(USER_A)

    def test_an_account_of_that_name_it_did_not_create_is_never_taken_over(self, xnat):
        theirs = {
            "username": USER_A,
            "email": "someone@nhs.example",
            "password": "theirs",  # pragma: allowlist secret
            "roles": set(),
            "groups": set(),
        }
        xnat.users[USER_A] = dict(theirs)
        with pytest.raises(data_account.DataAccountConflictError):
            data_account.ensure_account(PROJECT_A, ADMIN)
        assert xnat.users[USER_A] == theirs

    def test_a_200_that_added_nobody_is_an_error(self, xnat):
        real = xnat.request

        def drops_the_member(method, url, headers, **kwargs):
            if "/users/Members/" in url:
                return _response(200, {"ResultSet": {"Result": [{"login": "admin", "displayname": "Owners"}]}})
            return real(method, url, headers, **kwargs)

        with (
            patch.object(data_account.requests, "request", drops_the_member),
            pytest.raises(Exception, match="Members"),
        ):
            data_account.ensure_account(PROJECT_A, ADMIN)

    def test_a_role_xnat_will_not_remove_is_an_error(self, xnat):
        real = xnat.request

        def keeps_roles(method, url, headers, **kwargs):
            if method == "DELETE" and "/roles/" in url:
                return _response(200)
            return real(method, url, headers, **kwargs)

        data_account.ensure_account(PROJECT_A, ADMIN)
        xnat.users[USER_A]["roles"].add("Administrator")
        with patch.object(data_account.requests, "request", keeps_roles), pytest.raises(Exception, match="roles"):
            data_account.ensure_account(PROJECT_A, ADMIN)

    def test_a_group_xnat_will_not_remove_is_an_error(self, xnat):
        real = xnat.request

        def keeps_groups(method, url, headers, **kwargs):
            if method == "DELETE" and "/groups/" in url:
                return _response(200)
            return real(method, url, headers, **kwargs)

        data_account.ensure_account(PROJECT_A, ADMIN)
        xnat.users[USER_A]["groups"].add("ALL_DATA_ADMIN")
        with patch.object(data_account.requests, "request", keeps_groups), pytest.raises(Exception, match="groups"):
            data_account.ensure_account(PROJECT_A, ADMIN)

    def test_a_refusal_carries_the_status(self, xnat):
        with (
            patch.object(data_account.requests, "request", return_value=_response(500)),
            pytest.raises(Exception, match="500"),
        ):
            data_account.ensure_account(PROJECT_A, ADMIN)


class TestDisable:
    def test_a_deleted_projects_account_is_disabled_and_its_session_dropped(self, xnat):
        data_account.ensure_account(PROJECT_A, ADMIN)
        data_account._sessions[USER_A] = MagicMock()
        data_account.disable_account(PROJECT_A, ADMIN)
        assert xnat.users[USER_A]["enabled"] is False
        assert USER_A not in data_account._sessions

    def test_a_project_with_no_account_is_not_an_error(self, xnat):
        data_account.disable_account(PROJECT_A, ADMIN)
        data_account.disable_account(_project("BY_HAND", "hub-1"), ADMIN)
        assert xnat.users == {}


class TestDataHeaders:
    def _login(self, token="t"):
        return patch.object(data_account.XnatTokenFactory, "get_xnat_cookie", autospec=True, return_value=token)

    def test_each_project_signs_in_as_its_own_account(self):
        with self._login() as login:
            assert data_account.data_headers(HUB_A)["Cookie"] == "JSESSIONID=t"
            data_account.data_headers(HUB_B)
            data_account.data_headers(HUB_A)
        factories = [call.args[0] for call in login.call_args_list]
        assert [f.username for f in factories] == [USER_A, data_account.username_for(HUB_B), USER_A]
        assert factories[0] is factories[2]  # one cached session per project
        assert factories[0].password == data_account._password(USER_A)
        assert factories[0].username != get_settings().XNAT_SERVICE_USER

    def test_an_id_that_is_not_a_uuid_is_a_404_and_xnat_is_not_called(self):
        with self._login() as login, pytest.raises(HTTPException) as e:
            data_account.data_headers("not-a-project")
        assert e.value.status_code == 404
        login.assert_not_called()

    @pytest.mark.parametrize(
        ("state", "status"),
        [(DataAccountState.READY, 404), (DataAccountState.PENDING, 503), (DataAccountState.UNAVAILABLE, 503)],
    )
    def test_a_refused_login_is_a_missing_project_only_once_the_accounts_are_in_place(self, monkeypatch, state, status):
        monkeypatch.setattr(data_account, "_state", state)
        refused = HTTPException(status_code=401, detail="no")
        with (
            patch.object(data_account.XnatTokenFactory, "get_xnat_cookie", side_effect=refused),
            pytest.raises(HTTPException) as e,
        ):
            data_account.data_headers(HUB_A)
        assert e.value.status_code == status

    def test_an_xnat_that_does_not_answer_keeps_its_own_status(self):
        timeout = HTTPException(status_code=504, detail="slow")
        with (
            patch.object(data_account.XnatTokenFactory, "get_xnat_cookie", side_effect=timeout),
            pytest.raises(HTTPException) as e,
        ):
            data_account.data_headers(HUB_A)
        assert e.value.status_code == 504


class _Stop(Exception):
    pass


def _run_passes(sleeps: int):
    """Run the reconcile loop until it has slept ``sleeps`` times."""
    naps = iter([None] * (sleeps - 1))

    async def nap(_):
        try:
            next(naps)
        except StopIteration:
            raise _Stop from None

    with patch.object(data_account.asyncio, "sleep", nap), pytest.raises(_Stop):
        asyncio.run(data_account.run_reconcile())


class TestReconcile:
    def test_every_flip_project_gets_its_account_and_hand_made_ones_are_left_alone(self, xnat):
        projects = [PROJECT_A, _project("BY_HAND", "hub-1"), _project(XNAT_B, "not-a-uuid"), PROJECT_B]
        with patch.object(data_account, "get_all_projects", return_value=projects):
            assert data_account.reconcile(ADMIN) == 2
        assert set(xnat.users) == {USER_A, data_account.username_for(HUB_B)}

    def test_a_pass_that_succeeds_marks_them_ready_and_is_not_repeated(self):
        with (
            patch.object(data_account, "get_xnat_auth_headers", return_value=ADMIN),
            patch.object(data_account, "reconcile", return_value=3) as reconcile,
        ):
            _run_passes(3)
        assert data_account.state() == DataAccountState.READY
        reconcile.assert_called_once_with(ADMIN)

    @pytest.mark.parametrize("failure", [HTTPException(status_code=401, detail="no"), Exception("XNAT is down")])
    def test_a_failed_pass_is_reported_and_tried_again(self, failure):
        with (
            patch.object(data_account, "get_xnat_auth_headers", return_value=ADMIN),
            patch.object(data_account, "reconcile", side_effect=[failure, 1]) as reconcile,
        ):
            _run_passes(1)
            assert data_account.state() == DataAccountState.UNAVAILABLE
            _run_passes(1)
        assert data_account.state() == DataAccountState.READY
        assert reconcile.call_count == 2

    def test_a_project_that_could_not_get_its_account_brings_another_pass(self):
        data_account.set_state(DataAccountState.READY)
        with (
            patch.object(data_account, "get_xnat_auth_headers", return_value=ADMIN),
            patch.object(data_account, "reconcile", return_value=1) as reconcile,
        ):
            _run_passes(1)
            reconcile.assert_not_called()
            data_account.set_state(DataAccountState.UNAVAILABLE)
            _run_passes(1)
        reconcile.assert_called_once()
        assert data_account.state() == DataAccountState.READY
