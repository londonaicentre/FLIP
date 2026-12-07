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
"""Check, on a live XNAT, what a project's data account can and cannot do (FLIP#2011).

Sets up two throwaway projects and their data accounts with imaging-api's own code (``ensure_account``), then drives
XNAT as those accounts through what the download and upload routes need and through what a flaw on them must not
reach, and prints one line per check. Exit 0 only when every check holds. The projects are deleted and the accounts
disabled at the end unless ``--keep``.

Run it where imaging-api's environment is set, against a test XNAT or a site you may write two projects to:

    python -m imaging_api.scripts.check_data_accounts
"""

import argparse
import uuid

import requests

from imaging_api.routers.schemas import Project
from imaging_api.services import data_account
from imaging_api.utils.auth import get_xnat_auth_headers
from imaging_api.utils.xnat_url import XNAT_REQUEST_TIMEOUT, xnat_url

REFUSED = (401, 403, 404)
SESSION = "ACC1"


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, what: str, ok: bool, detail: object) -> None:
        print(f"{'PASS' if ok else 'FAIL'}  {what}  ({detail})", flush=True)
        self.failed += not ok


def call(method: str, headers: dict[str, str], *segments: str, query: dict[str, str] | None = None, **kwargs) -> int:
    response = requests.request(
        method, xnat_url(*segments, query=query), headers=headers, timeout=XNAT_REQUEST_TIMEOUT, **kwargs
    )
    return response.status_code


def fetch(headers: dict[str, str], *segments: str) -> set[str]:
    response = requests.get(xnat_url(*segments), headers=headers, timeout=XNAT_REQUEST_TIMEOUT)
    return set(response.json()) if response.status_code == 200 else {f"HTTP {response.status_code}"}


def new_project(admin: dict[str, str]) -> Project:
    """A project shaped like the ones the hub creates: both ids are UUIDs."""
    xnat_id, hub_id = str(uuid.uuid4()), str(uuid.uuid4())
    xml = (
        f'<xnat:projectData xmlns:xnat="http://nrg.wustl.edu/xnat" ID="{xnat_id}" secondary_ID="{hub_id}">'
        f"<xnat:name>{xnat_id}</xnat:name></xnat:projectData>"
    )
    status = call("POST", {**admin, "Content-Type": "text/xml"}, "data", "projects", data=xml)
    assert status in (200, 201), f"creating project {xnat_id}: HTTP {status}"
    for path in (
        ["subjects", "S1"],
        ["subjects", "S1", "experiments", SESSION],
        ["subjects", "S1", "experiments", SESSION, "scans", "1"],
    ):
        xsi = {"experiments": "xnat:mrSessionData", "scans": "xnat:mrScanData"}.get(path[-2])
        status = call("PUT", admin, "data", "projects", xnat_id, *path, query={"xsiType": xsi} if xsi else None)
        assert status in (200, 201), f"creating {'/'.join(path)}: HTTP {status}"
    return Project(ID=xnat_id, secondary_ID=hub_id, name=xnat_id, pi_firstname="", pi_lastname="", URI="")


def run(keep: bool) -> int:
    report = Report()
    admin = get_xnat_auth_headers()
    mine, other = new_project(admin), new_project(admin)
    user = data_account.username_for(mine.secondary_ID)
    try:
        # --- The accounts, set up as imaging-api sets them up.
        for project in (mine, other):
            data_account.ensure_account(project, admin)
        report.check(
            "the account holds no site role", fetch(admin, "xapi", "users", user, "roles") == data_account.ROLES, user
        )
        groups = fetch(admin, "xapi", "users", user, "groups")
        report.check("it is in one group, its project's Members", groups == {f"{mine.ID}_member"}, sorted(groups))

        call("PUT", admin, "xapi", "users", user, "roles", "Administrator")
        call("PUT", admin, "xapi", "users", user, "groups", "ALL_DATA_ADMIN")
        call("PUT", admin, "data", "projects", other.ID, "users", "Owners", user)
        drifted = fetch(admin, "xapi", "users", user, "roles") | fetch(admin, "xapi", "users", user, "groups")
        data_account.ensure_account(mine, admin)
        after = fetch(admin, "xapi", "users", user, "roles") | fetch(admin, "xapi", "users", user, "groups")
        report.check(
            "an account given a site role, an all-data group and another project is brought back",
            len(drifted) > 3 and after == data_account.ROLES | {f"{mine.ID}_member"},
            f"{len(drifted)} roles and groups before, {sorted(after)} after",
        )

        data_account.set_state(data_account.DataAccountState.READY)
        data = data_account.data_headers(mine.secondary_ID)
        stranger = data_account.data_headers(other.secondary_ID)
        in_mine = ("data", "projects", mine.ID)
        session = (*in_mine, "subjects", "S1", "experiments", SESSION)

        # --- What the download and upload routes need: allowed.
        listing = requests.get(xnat_url("data", "projects", query={"format": "json"}), headers=data, timeout=60)
        listed = {row["secondary_ID"] for row in listing.json()["ResultSet"]["Result"]} if listing.ok else set()
        report.check(
            "it finds its project by the hub's id (the routes' lookup)",
            mine.secondary_ID in listed,
            listing.status_code,
        )
        # Not a check: XNAT lists a protected project (FLIP's default) to every logged-in account, by id and name,
        # while refusing its data (FLIP#2029).
        print(f"INFO  the other project is {'listed' if other.secondary_ID in listed else 'not listed'} to it")
        status = call("GET", data, *in_mine, "experiments", SESSION, query={"format": "json"})
        report.check("it reads a session of its project", status == 200, status)
        status = call("GET", data, *in_mine, "experiments", SESSION, "scans", "1", "files", query={"format": "json"})
        report.check("it lists a scan's files", status == 200, status)
        status = call("PUT", data, *session, "scans", "2", query={"xsiType": "xnat:mrScanData"})
        report.check("it creates a scan (the upload route)", status in (200, 201), status)
        upload = {**data, "Content-Type": "application/octet-stream"}
        status = call(
            "PUT",
            upload,
            *session,
            "scans",
            "2",
            "resources",
            "RESULTS",
            "files",
            "out.txt",
            query={"inbody": "true"},
            data=b"r",
        )
        report.check("it uploads a file into it", status in (200, 201), status)

        # --- What a flaw on those routes must not reach: refused.
        status = call("DELETE", data, *session, query={"removeFiles": "true"})
        report.check("it cannot delete a session", status in REFUSED, status)
        status = call("GET", admin, *in_mine, "experiments", SESSION, query={"format": "json"})
        report.check("the session is still there", status == 200, status)
        report.check("it cannot delete a scan", (s := call("DELETE", data, *session, "scans", "1")) in REFUSED, s)
        report.check("it cannot delete its project", (s := call("DELETE", data, *in_mine)) in REFUSED, s)
        status = call("GET", data, "data", "projects", other.ID, "subjects", query={"format": "json"})
        report.check("it cannot read another FLIP project", status in REFUSED, status)
        status = call("GET", data, "data", "projects", other.ID, "experiments", SESSION, "scans", "1", "files")
        report.check("it cannot list another FLIP project's files", status in REFUSED, status)
        # Judged by whether the subject exists afterwards, as for the user below.
        status = call("PUT", data, "data", "projects", other.ID, "subjects", "S3")
        exists = call("GET", admin, "data", "projects", other.ID, "subjects", "S3") == 200
        report.check(
            "it cannot write to another FLIP project", not exists, f"HTTP {status}, exists afterwards: {exists}"
        )
        status = call("GET", stranger, *in_mine, "subjects", query={"format": "json"})
        report.check("the other project's account cannot read this one", status in REFUSED, status)
        # Judged by whether the user exists afterwards: XNAT 1.10.2.1 answers 201 to this request from a
        # non-admin and creates nobody.
        probe = f"probe{uuid.uuid4().hex[:8]}"
        new_user = {
            "username": probe,
            "password": str(uuid.uuid4()),
            "email": "p@example.org",
            "firstName": "p",
            "lastName": "p",
        }
        status = call("POST", data, "xapi", "users", json=new_user)
        exists = call("GET", admin, "xapi", "users", probe) == 200
        report.check(
            "it cannot create a user", not exists, f"HTTP {status}, the user {'exists' if exists else 'does not exist'}"
        )
        if exists:
            call("PUT", admin, "xapi", "users", probe, "enabled", "false")
        status = call("PUT", data, *in_mine, "users", "Owners", user)
        report.check("it cannot make itself an Owner", status in REFUSED, status)
        status = call("PUT", data, "data", "projects", other.ID, "users", "Members", user)
        report.check("it cannot join another project", status in REFUSED, status)
        status = call("PUT", data, "xapi", "users", user, "roles", "Administrator")
        report.check("it cannot give itself a site role", status in REFUSED, status)
        after = fetch(admin, "xapi", "users", user, "roles") | fetch(admin, "xapi", "users", user, "groups")
        report.check(
            "its roles and groups are unchanged", after == data_account.ROLES | {f"{mine.ID}_member"}, sorted(after)
        )
        report.check(
            "it cannot read DQR's import queue",
            (s := call("GET", data, "xapi", "dqr", "import", "queue")) in REFUSED,
            s,
        )
        status = call("POST", data, "xapi", "dqr", "query", "studies", json={"studyInstanceUid": "1.2.3"})
        report.check("it cannot query the PACS (DQR)", status in REFUSED, status)
        report.check(
            "it cannot read the mail server settings",
            (s := call("GET", data, "xapi", "notifications", "smtp")) in REFUSED,
            s,
        )

        # --- A deleted project's account no longer signs in.
        data_account.disable_account(other, admin)
        data_account._sessions.clear()
        try:
            data_account.data_headers(other.secondary_ID)
            report.check("a disabled account cannot sign in", False, "signed in")
        except Exception as e:
            report.check("a disabled account cannot sign in", getattr(e, "status_code", None) == 404, type(e).__name__)
    finally:
        if not keep:
            for project in (mine, other):
                call("DELETE", admin, "data", "projects", project.ID, query={"removeFiles": "true"})
                data_account.disable_account(project, admin)
    print(f"\n{'all checks hold' if not report.failed else f'{report.failed} check(s) FAILED'}")
    return 1 if report.failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keep", action="store_true", help="leave the two test projects and their accounts in place")
    return run(parser.parse_args().keep)


if __name__ == "__main__":
    raise SystemExit(main())
