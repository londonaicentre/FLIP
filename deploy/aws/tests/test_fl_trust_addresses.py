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
"""``make admit-trust-address``, ``trust-addresses`` and ``remove-trust-address`` (FLIP#2538).

The tests run the real targets with ``aws`` stubbed on PATH (no credentials, no network). The stub
keeps a prefix list in a JSON file and, as EC2 does, refuses a change made against a stale version.
It answers for the list only to the role's session, in the list's region.
"""

import json
import shutil
from pathlib import Path

import pytest
from stub_make import StubRun, run_make_with_stubs

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required")

STUB_AWS = """#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    calls.write(" ".join(args) + "\\n")
path = os.environ["PREFIX_LIST_STATE"]
with open(path) as handle:
    state = json.load(handle)
command = args[1]
if args[0] == "ec2":
    session = (os.environ.get("AWS_SESSION_TOKEN"), os.environ.get("AWS_REGION"), os.environ.get("AWS_PROFILE"))
    if session != ("editor-session", "eu-west-2", None):
        sys.exit(f"UnauthorizedOperation: {session}")
if command == "get-parameter":
    if not state["handoff"]:
        sys.exit("An error occurred (ParameterNotFound) when calling the GetParameter operation")
    print(json.dumps({"Parameter": {"Value": json.dumps(state["handoff"])}}))
elif command == "get-caller-identity":
    print(json.dumps({"Arn": "arn:aws:sts::111111111111:assumed-role/AWSReservedSSO_FLIPAdminAccess_x/admin.name"}))
elif command == "assume-role":
    if not state["may_assume"]:
        sys.exit("An error occurred (AccessDenied) when calling the AssumeRole operation")
    keys = {"AccessKeyId": "stub", "SessionToken": "editor-session"}
    keys["SecretAccessKey"] = "stub"  # pragma: allowlist secret
    print(json.dumps({"Credentials": keys}))
elif command == "describe-managed-prefix-lists":
    print(json.dumps({"PrefixLists": [state["list"]]}))
elif command == "get-managed-prefix-list-entries":
    print(json.dumps({"Entries": state["entries"]}))
elif command == "modify-managed-prefix-list":
    if args[args.index("--current-version") + 1] != str(state["list"]["Version"]):
        sys.exit("PrefixListVersionMismatch")
    if "--add-entries" in args:
        state["entries"] += json.loads(args[args.index("--add-entries") + 1])
    if "--remove-entries" in args:
        gone = {entry["Cidr"] for entry in json.loads(args[args.index("--remove-entries") + 1])}
        state["entries"] = [entry for entry in state["entries"] if entry["Cidr"] not in gone]
    state["list"]["Version"] += 1
    with open(path, "w") as handle:
        json.dump(state, handle)
    print("{}")
else:
    sys.exit(f"unexpected aws call: {args}")
"""


HANDOFF = {
    "prefix_list_arn": "arn:aws:ec2:eu-west-2:222222222222:prefix-list/pl-0probe",
    "role_arn": "arn:aws:iam::222222222222:role/FLIPTrustListEditor-stag",
}


class Hub:
    """A stubbed hub account, and its trust list in a stubbed Network account."""

    def __init__(
        self,
        tmp_path: Path,
        entries: dict[str, str],
        max_entries: int = 20,
        handoff: dict[str, str] | None = HANDOFF,
        may_assume: bool = True,
    ) -> None:
        self.tmp_path = tmp_path
        self.state = tmp_path / "prefix-list.json"
        one = {"PrefixListId": "pl-0probe", "MaxEntries": max_entries, "Version": 4, "State": "modify-complete"}
        self.state.write_text(
            json.dumps(
                {
                    "handoff": handoff,
                    "may_assume": may_assume,
                    "list": one,
                    "entries": [{"Cidr": cidr, "Description": site} for cidr, site in entries.items()],
                }
            )
        )

    def make(self, target: str, **variables: str) -> StubRun:
        return run_make_with_stubs(
            self.tmp_path, target, {"aws": STUB_AWS}, {"PREFIX_LIST_STATE": str(self.state)}, **variables
        )

    @property
    def entries(self) -> dict[str, str]:
        return {entry["Cidr"]: entry.get("Description", "") for entry in json.loads(self.state.read_text())["entries"]}


@pytest.fixture
def hub(tmp_path: Path) -> Hub:
    return Hub(tmp_path, {"9.9.9.9/32": "KCL"})


def _modified(run: StubRun) -> bool:
    return any("modify-managed-prefix-list" in call for call in run.calls)


def test_an_address_is_admitted_as_the_hubs_editor_role_under_the_callers_name(hub: Hub) -> None:
    run = hub.make("admit-trust-address", CIDR="1.1.1.1/32", SITE="BDMS")

    assert run.returncode == 0, run.output
    assert hub.entries == {"9.9.9.9/32": "KCL", "1.1.1.1/32": "BDMS"}
    assert "admitted 1.1.1.1/32 for BDMS (2 of 20)" in run.output
    assert any("--current-version 4" in call for call in run.calls), run.calls
    assume = next(call for call in run.calls if "assume-role" in call)
    assert f"--role-arn {HANDOFF['role_arn']}" in assume
    assert "--role-session-name admin.name" in assume


@pytest.mark.parametrize(
    ("cidr", "entry"),
    [
        pytest.param("1.1.1.1", "1.1.1.1/32", id="a bare address is a /32"),
        pytest.param("1.1.1.0/24", "1.1.1.0/24", id="a provider's published range"),
    ],
)
def test_a_bare_address_or_a_published_range_is_admitted(hub: Hub, cidr: str, entry: str) -> None:
    run = hub.make("admit-trust-address", CIDR=cidr, SITE="Snowflake-euw2-a")

    assert run.returncode == 0, run.output
    assert hub.entries[entry] == "Snowflake-euw2-a"


def test_the_version_a_change_is_made_against_is_read_before_the_entries(hub: Hub) -> None:
    run = hub.make("admit-trust-address", CIDR="1.1.1.1", SITE="BDMS")

    ec2 = [call.split()[1] for call in run.calls if call.startswith("ec2 ")]
    assert ec2 == [
        "describe-managed-prefix-lists",
        "get-managed-prefix-list-entries",
        "modify-managed-prefix-list",
        "describe-managed-prefix-lists",
    ]


# One address per range that aicentre-lza-iac's modules/flip_fl_trust_list/entries.guard reports, so
# that the command never admits what the platform's control then alerts on.
@pytest.mark.parametrize(
    ("cidr", "reason"),
    [
        ("0.0.0.0/0", "wider than /24"),
        ("1.1.0.0/16", "wider than /24"),
        ("10.20.30.40", "not a public address"),
        ("0.1.2.3", "not a public address"),
        ("127.0.0.1", "not a public address"),
        ("224.0.0.0/24", "not a public address"),
        ("239.1.1.1", "not a public address"),
        ("240.0.0.1", "not a public address"),
        ("100.64.0.1", "not a public address"),
        ("169.254.1.1", "not a public address"),
        ("172.16.0.1", "not a public address"),
        ("192.0.0.1", "not a public address"),
        ("192.0.2.1", "not a public address"),
        ("192.168.1.0/24", "not a public address"),
        ("198.18.0.1", "not a public address"),
        ("198.51.100.1", "not a public address"),
        ("203.0.113.1", "not a public address"),
        ("2606:4700::1111", "IPv6"),
        ("1.1.1.1/24", "not an address or a CIDR"),
        ("kcl.example", "not an address or a CIDR"),
    ],
)
def test_an_address_that_would_open_the_endpoint_or_admit_nobody_is_refused(hub: Hub, cidr: str, reason: str) -> None:
    run = hub.make("admit-trust-address", CIDR=cidr, SITE="KCL")

    assert run.returncode != 0
    assert reason in run.output, run.output
    assert run.calls == [], "refused before any AWS call"
    assert hub.entries == {"9.9.9.9/32": "KCL"}


@pytest.mark.parametrize("site", ["two words", "-KCL", "K" * 64])
def test_a_site_label_is_letters_digits_dot_underscore_or_hyphen(hub: Hub, site: str) -> None:
    run = hub.make("admit-trust-address", CIDR="1.1.1.1", SITE=site)

    assert run.returncode != 0
    assert "SITE=" in run.output, run.output
    assert not _modified(run)


def test_admitting_an_address_twice_for_the_same_site_changes_nothing(hub: Hub) -> None:
    run = hub.make("admit-trust-address", CIDR="9.9.9.9", SITE="KCL")

    assert run.returncode == 0, run.output
    assert "already admitted for KCL" in run.output
    assert not _modified(run)


def test_an_address_listed_for_another_site_is_not_relabelled(hub: Hub) -> None:
    run = hub.make("admit-trust-address", CIDR="9.9.9.9", SITE="GSTT")

    assert run.returncode != 0
    assert "already admitted for KCL" in run.output
    assert hub.entries == {"9.9.9.9/32": "KCL"}


def test_a_full_list_is_refused_with_where_to_raise_it(tmp_path: Path) -> None:
    hub = Hub(tmp_path, {"9.9.9.9/32": "KCL", "1.1.1.1/32": "BDMS"}, max_entries=2)

    run = hub.make("admit-trust-address", CIDR="8.8.8.8", SITE="GSTT")

    assert run.returncode != 0
    assert "the list is full (2 of 2)" in run.output
    assert "max_entries" in run.output
    assert "aicentre-lza-iac" in run.output
    assert not _modified(run)


def test_an_address_is_removed(hub: Hub) -> None:
    run = hub.make("remove-trust-address", CIDR="9.9.9.9")

    assert run.returncode == 0, run.output
    assert hub.entries == {}
    assert "removed 9.9.9.9/32 (KCL)" in run.output


def test_removing_an_address_that_is_not_listed_is_refused(hub: Hub) -> None:
    run = hub.make("remove-trust-address", CIDR="1.1.1.1")

    assert run.returncode != 0
    assert "1.1.1.1/32 is not in the list" in run.output
    assert not _modified(run)


def test_the_listing_names_each_address_its_site_and_how_full_the_list_is(tmp_path: Path) -> None:
    hub = Hub(tmp_path, {"9.9.9.9/32": "KCL", "1.1.1.0/24": "Snowflake-euw2-a"})

    run = hub.make("trust-addresses")

    assert run.returncode == 0, run.output
    lines = run.output.splitlines()
    assert [line.split() for line in lines[:2]] == [["9.9.9.9/32", "KCL"], ["1.1.1.0/24", "Snowflake-euw2-a"]]
    assert lines[2] == "2 of 20 entries (pl-0probe)"
    assert not _modified(run)


def test_a_caller_who_may_not_assume_the_role_is_told_who_can(tmp_path: Path) -> None:
    hub = Hub(tmp_path, {"9.9.9.9/32": "KCL"}, may_assume=False)

    run = hub.make("admit-trust-address", CIDR="1.1.1.1", SITE="BDMS")

    assert run.returncode != 0
    assert "only the hub's FLIPAdminAccess can change or list its trust addresses" in run.output
    assert "AccessDenied" in run.output
    assert hub.entries == {"9.9.9.9/32": "KCL"}


def test_a_hub_without_a_list_says_who_creates_it(tmp_path: Path) -> None:
    hub = Hub(tmp_path, {}, handoff=None)

    run = hub.make("admit-trust-address", CIDR="1.1.1.1", SITE="BDMS")

    assert run.returncode != 0
    assert "has no /flip/networking/fl_trust_list parameter" in run.output
    assert "aicentre-lza-iac" in run.output


@pytest.mark.parametrize(
    ("target", "variables"),
    [
        ("admit-trust-address", {"CIDR": "1.1.1.1"}),
        ("admit-trust-address", {"SITE": "BDMS"}),
        ("remove-trust-address", {}),
    ],
)
def test_a_missing_argument_is_named_before_any_aws_call(hub: Hub, target: str, variables: dict[str, str]) -> None:
    run = hub.make(target, **variables)

    assert run.returncode != 0
    assert "required" in run.output
    assert run.calls == []
