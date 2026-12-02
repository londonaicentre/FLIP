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
"""The XNAT data accounts: the identities the download and upload routes use (FLIP#2011).

imaging-api's provisioning account (``XNAT_SERVICE_USER``) is a site administrator and does everything except the
data routes. Each FLIP project has a data account of its own: no site role, no all-data group, a **Member** of that
one project. The download and upload routes, which the fl-client and so researcher code reach, sign every XNAT
request as the account of the project they were asked for, so a flaw on one is bounded by what a member of that
project can do: read and upload within it, never delete, never reach another project, never create users or query
the PACS.

imaging-api owns the accounts end to end, on the provisioning session, as it does the researchers' accounts:

- ``ensure_account`` creates or converges one when the hub creates the project;
- ``run_reconcile`` does the same for every FLIP project at each start, which covers projects that predate the
  accounts and a rotated service password, and again after a failure;
- deleting a project disables its account.

An account's name comes from the hub's project id and its password from the provisioning password, so nothing new
is stored or delivered to the trust, and an upgrade needs no operator step.
"""

import asyncio
import base64
import enum
import hashlib
import hmac
import uuid
from typing import Any

import requests
from fastapi import HTTPException, status
from fastapi.concurrency import run_in_threadpool

from imaging_api.config import get_settings
from imaging_api.routers.schemas import Project
from imaging_api.services.projects import get_all_projects
from imaging_api.utils.auth import get_xnat_auth_headers
from imaging_api.utils.logger import logger
from imaging_api.utils.xnat_token import XnatTokenFactory
from imaging_api.utils.xnat_url import XNAT_REQUEST_TIMEOUT, xnat_url

# An underscore keeps these names apart from people's accounts: imaging-api names a member's account after their
# email address with every underscore removed (services/users.py).
USERNAME_PREFIX = "flip_data_"
# The roles every such account holds. SiteUser is every XNAT account's; without non_expiring XNAT expires the
# password a year after it was set and refuses the session.
ROLES = {"SiteUser", "non_expiring"}
RECONCILE_RETRY_SECONDS = 60


class DataAccountState(enum.StrEnum):
    """What ``/health`` reports as ``xnat_data_account``."""

    PENDING = "pending"  # no pass over the projects has finished since the start
    READY = "ready"  # every FLIP project has its account
    UNAVAILABLE = "unavailable"  # the last attempt to set an account up failed; it is tried again


class DataAccountConflictError(Exception):
    """XNAT has an account of this name that imaging-api did not create; it is never taken over."""


_state = DataAccountState.PENDING
_sessions: dict[str, XnatTokenFactory] = {}


def state() -> DataAccountState:
    return _state


def set_state(new: DataAccountState) -> None:
    global _state
    _state = new


def username_for(central_hub_project_id: str) -> str:
    """The data account of a hub project.

    Raises:
        ValueError: The id is not a UUID, so it is not a FLIP project's.
    """
    return USERNAME_PREFIX + uuid.UUID(central_hub_project_id).hex


def _email(username: str) -> str:
    """The placeholder address that marks an account as one imaging-api created."""
    return f"{username}@example.com"


def _password(username: str) -> str:
    """The account's password, derived from the provisioning password, which it does not reveal.

    Whoever holds the provisioning password is an XNAT administrator already, so being able to work this out from
    it gives them nothing. It changes when that password does, and the next start sets it in XNAT.
    """
    key = get_settings().XNAT_SERVICE_PASSWORD.encode()
    digest = hmac.new(key, f"flip-xnat-data-account:{username}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _xnat(
    method: str, url: str, headers: dict[str, str], expected: tuple[int, ...] = (200,), json: Any = None
) -> requests.Response:
    response = requests.request(method, url, headers=headers, json=json, timeout=XNAT_REQUEST_TIMEOUT)
    if response.status_code not in expected:
        raise Exception(f"XNAT {method} {url} failed: {response.status_code} - {response.text[:200]}")
    return response


def _is_flip_project(project: Project) -> bool:
    """FLIP's projects have a UUID for both ids (``to_create_project``); one made by hand is left alone."""
    try:
        uuid.UUID(project.ID)
        uuid.UUID(project.secondary_ID)
    except ValueError:
        return False
    return True


def ensure_account(project: Project, headers: dict[str, str]) -> None:
    """Create the project's data account, or bring an existing one back to what it must be.

    Afterwards it is enabled, has the derived password, holds only ``ROLES``, and belongs to one group: the
    project's Members. Each step is judged by what XNAT holds afterwards, since XNAT answers 200 to some requests
    it does not carry out (adding a user it does not have to a project, seen on 1.10.2.1).

    Args:
        project (Project): The XNAT project; its ``secondary_ID`` is the hub's project id.
        headers (dict[str, str]): The provisioning account's XNAT headers.

    Raises:
        DataAccountConflictError: An account of that name exists that imaging-api did not create.
        Exception: XNAT refused a step, or the account is not as required afterwards.
    """
    username = username_for(project.secondary_ID)
    account = {"password": _password(username), "enabled": True, "verified": True}
    user_url = xnat_url("xapi", "users", username)
    created = _xnat(
        "POST",
        xnat_url("xapi", "users"),
        headers,
        expected=(200, 201, 409),
        json={**account, "username": username, "email": _email(username), "firstName": "FLIP", "lastName": "Data"},
    )
    if created.status_code == 409:
        if _xnat("GET", user_url, headers).json().get("email") != _email(username):
            raise DataAccountConflictError(f"XNAT has an account named {username} that imaging-api did not create")
        _xnat("PUT", user_url, headers, json=account)

    # PUT on roles adds and does not replace (XNAT 1.10.2.1), so any other role is removed one by one.
    roles_url = xnat_url("xapi", "users", username, "roles")
    _xnat("PUT", roles_url, headers, json=sorted(ROLES))
    for role in set(_xnat("GET", roles_url, headers).json()) - ROLES:
        _xnat("DELETE", xnat_url("xapi", "users", username, "roles", role), headers)
    roles = set(_xnat("GET", roles_url, headers).json())
    if roles != ROLES:
        raise Exception(f"{username} holds the roles {sorted(roles)}, not {sorted(ROLES)}")

    members = _xnat("PUT", xnat_url("data", "projects", project.ID, "users", "Members", username), headers)
    rows = members.json()["ResultSet"]["Result"]
    if username not in {row.get("login") for row in rows if row.get("displayname") == "Members"}:
        raise Exception(f"XNAT did not add {username} to the Members of project {project.ID}")
    # A project's groups are <project>_<role>; anything else, an all-data group included, is taken away.
    own_group = f"{project.ID}_member"
    groups_url = xnat_url("xapi", "users", username, "groups")
    for group in set(_xnat("GET", groups_url, headers).json()) - {own_group}:
        _xnat("DELETE", xnat_url("xapi", "users", username, "groups", group), headers)
    groups = set(_xnat("GET", groups_url, headers).json())
    if groups != {own_group}:
        raise Exception(f"{username} is in the groups {sorted(groups)}, not only {own_group}")


def disable_account(project: Project, headers: dict[str, str]) -> None:
    """Disable a deleted project's data account (XNAT has no call that deletes a user) and drop its session."""
    if not _is_flip_project(project):
        return
    username = username_for(project.secondary_ID)
    _sessions.pop(username, None)
    _xnat("PUT", xnat_url("xapi", "users", username, "enabled", "false"), headers, expected=(200, 404))


def data_headers(central_hub_project_id: str) -> dict[str, str]:
    """The XNAT headers of a project's data account, for the download and upload routes.

    Raises:
        HTTPException: 404 if the project is not one this trust holds; 503 if its account may not be set up yet;
            XNAT's own status if it cannot be reached.
    """
    not_found = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"Resource not found: this trust's XNAT has no project for {central_hub_project_id}",
    )
    try:
        username = username_for(central_hub_project_id)
    except ValueError:
        raise not_found from None
    factory = _sessions.setdefault(
        username, XnatTokenFactory(url=get_settings().XNAT_URL, username=username, password=_password(username))
    )
    try:
        token = factory.get_xnat_cookie()
    except HTTPException as e:
        if e.status_code not in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
            raise
        # XNAT refuses the account. With every project's account in place, that means the project is not here.
        if state() == DataAccountState.READY:
            raise not_found from None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"XNAT refused the data account of project {central_hub_project_id}, and imaging-api has not "
                f"finished setting the data accounts up (xnat_data_account: {state().value}). It tries again every "
                f"{RECONCILE_RETRY_SECONDS} s; its log says what fails."
            ),
        ) from None
    return {"Cookie": f"JSESSIONID={token}", "Content-Type": "application/json"}


def reconcile(headers: dict[str, str]) -> int:
    """Give every FLIP project its data account; returns how many there were."""
    projects = [p for p in get_all_projects(headers) if _is_flip_project(p)]
    for project in projects:
        ensure_account(project, headers)
    return len(projects)


async def run_reconcile() -> None:
    """Runs for the app's lifetime: one pass at start, and another whenever the state is not ``ready``.

    The pass at start covers the projects that predate the accounts and a changed provisioning password. Project
    creation sets the state to ``unavailable`` when it could not set its account up, which brings the next pass.
    """
    while True:
        if state() != DataAccountState.READY:
            try:
                headers = await run_in_threadpool(get_xnat_auth_headers)
                count = await run_in_threadpool(reconcile, headers)
            except Exception as e:
                detail = e.detail if isinstance(e, HTTPException) else e
                set_state(DataAccountState.UNAVAILABLE)
                logger.error(f"Setting up the XNAT data accounts failed ({type(e).__name__}: {detail}); trying again")
            else:
                set_state(DataAccountState.READY)
                logger.info(f"XNAT data accounts are in place for {count} FLIP project(s)")
        await asyncio.sleep(RECONCILE_RETRY_SECONDS)
