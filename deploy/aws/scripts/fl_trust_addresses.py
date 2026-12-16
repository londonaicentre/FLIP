#!/usr/bin/env python3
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
"""Admit, list and remove the addresses a hub's FL endpoint accepts trusts from (FLIP#2538).

The hub's edge load balancer admits FL connections only from the entries of the hub's prefix list,
which sits beside the load balancer in the platform's Network account. This script edits the
entries, so admitting a trust is one command and takes effect in seconds.

The platform's Terraform creates the list and a role that may edit only that list, and leaves both
ARNs in the hub account's `/flip/networking/fl_trust_list` parameter. The script reads the
parameter with the hub's profile, then assumes the role.

It admits a public IPv4 address or a range no wider than /24. AWS Config checks the same in the
Network account, but only reports an entry once it is in.

Run through `make -C deploy/aws admit-trust-address | trust-addresses | remove-trust-address`,
which pick the AWS profile for HUB.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
import time

HANDOFF_PARAMETER = "/flip/networking/fl_trust_list"
# The widest range admitted. /24 is what a cloud provider publishes for a region's egress.
WIDEST_PREFIX = 24
SITE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
MODIFY_TIMEOUT_SECONDS = 60


class Refused(Exception):
    """The request cannot be carried out; the message says why."""


def parse_cidr(text: str) -> ipaddress.IPv4Network:
    """The address or range to admit, as a network.

    Args:
        text (str): An IPv4 address (admitted as a /32) or a CIDR.

    Returns:
        ipaddress.IPv4Network: The network to enter in the list.

    Raises:
        Refused: Not IPv4, host bits set, wider than /24, or not a public address.
    """
    try:
        network = ipaddress.ip_network(text.strip())
    except ValueError as error:
        raise Refused(f"'{text}' is not an address or a CIDR: {error}") from None
    if not isinstance(network, ipaddress.IPv4Network):
        raise Refused(f"{network} is IPv6: the FL endpoint listens on IPv4 only")
    if network.prefixlen < WIDEST_PREFIX:
        raise Refused(f"{network} is wider than /{WIDEST_PREFIX}: admit the site's own egress address or addresses")
    if not network.is_global:
        raise Refused(f"{network} is not a public address: send the address the site's traffic leaves from")
    return network


def parse_site(text: str) -> str:
    """The label stored beside an address: the trust code, or the site several trusts leave from.

    Args:
        text (str): The label as typed.

    Returns:
        str: The label.

    Raises:
        Refused: Empty, too long, or with characters other than letters, digits, `.`, `_` and `-`.
    """
    if not SITE.fullmatch(text):
        raise Refused(
            f"SITE='{text}' must be 1 to 63 letters, digits, '.', '_' or '-', and start with a letter or digit"
        )
    return text


def aws(*args: str, env: dict[str, str] | None = None) -> dict:
    """Run `aws <args>` and return its JSON.

    Args:
        *args (str): The service, the subcommand and its arguments.
        env (dict[str, str] | None): The process environment; the caller's own when None.

    Returns:
        dict: The parsed response.

    Raises:
        Refused: The CLI is missing or the call failed; the message carries the CLI's own error.
    """
    try:
        proc = subprocess.run(["aws", *args, "--output", "json"], capture_output=True, text=True, env=env)
    except FileNotFoundError:
        raise Refused("the AWS CLI (aws) is not installed") from None
    if proc.returncode != 0:
        raise Refused(f"aws {args[0]} {args[1]} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout or "{}")


def editor_environment(role_arn: str, region: str) -> dict[str, str]:
    """The environment that runs the AWS CLI as the role that edits the hub's list.

    The session carries the caller's own session name, so the Network account's CloudTrail says who
    made each change.

    Args:
        role_arn (str): The role to assume, with the hub profile's credentials.
        region (str): The list's region, which the role's session does not take from the profile.

    Returns:
        dict[str, str]: The caller's environment, with the role's credentials in place of the profile.

    Raises:
        Refused: The caller may not assume the role.
    """
    caller = aws("sts", "get-caller-identity")["Arn"].rsplit("/", 1)[-1]
    try:
        session = aws("sts", "assume-role", "--role-arn", role_arn, "--role-session-name", caller)["Credentials"]
    except Refused as refusal:
        raise Refused(f"only the hub's FLIPAdminAccess can change or list its trust addresses: {refusal}") from None
    env = {name: value for name, value in os.environ.items() if name not in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE")}
    env.update(
        AWS_ACCESS_KEY_ID=session["AccessKeyId"],
        AWS_SECRET_ACCESS_KEY=session["SecretAccessKey"],
        AWS_SESSION_TOKEN=session["SessionToken"],
        AWS_REGION=region,
    )
    return env


class TrustList:
    """The hub's prefix list in the Network account, reached through the role that edits it."""

    def __init__(self) -> None:
        """Find the list and assume its role, with the hub profile.

        Raises:
            Refused: The hub account does not say where its list is, or the role cannot be assumed.
        """
        try:
            parameter = aws("ssm", "get-parameter", "--name", HANDOFF_PARAMETER)["Parameter"]["Value"]
        except Refused as refusal:
            if "ParameterNotFound" not in str(refusal):
                raise
            raise Refused(
                f"this account has no {HANDOFF_PARAMETER} parameter, so its hub has no trust list. The platform's "
                "Terraform creates both (aicentre-lza-iac, FLIP#2538): check the AWS profile, then that it has been "
                "applied"
            ) from None
        handoff = json.loads(parameter)
        arn = handoff["prefix_list_arn"]
        self.id = arn.rsplit("/", 1)[-1]
        self._env = editor_environment(handoff["role_arn"], region=arn.split(":")[3])

    def _ec2(self, *args: str) -> dict:
        return aws("ec2", *args, "--prefix-list-id", self.id, env=self._env)

    def describe(self) -> dict:
        """The list's version, state and size, as `describe-managed-prefix-lists` returns them."""
        return aws("ec2", "describe-managed-prefix-lists", "--prefix-list-ids", self.id, env=self._env)["PrefixLists"][
            0
        ]

    def entries(self) -> dict[str, str]:
        """The label of each address in the list, by CIDR."""
        found = self._ec2("get-managed-prefix-list-entries")
        return {entry["Cidr"]: entry.get("Description", "") for entry in found.get("Entries", [])}

    def modify(self, change: str, entry: dict) -> None:
        """Add or remove one entry and wait until the list has taken it.

        Args:
            change (str): `--add-entries` or `--remove-entries`.
            entry (dict): The entry, in the API's shape.

        Raises:
            Refused: The list is mid-change, the call failed, or the change did not complete.
        """
        now = self.describe()
        if not now["State"].endswith("-complete"):
            raise Refused(f"the list is {now['State']}: wait a few seconds and run this again")
        self._ec2("modify-managed-prefix-list", "--current-version", str(now["Version"]), change, json.dumps([entry]))
        deadline = time.monotonic() + MODIFY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            now = self.describe()
            if now["State"] == "modify-complete":
                return
            if now["State"] == "modify-failed":
                raise Refused(f"the change failed: {now.get('StateMessage', 'no reason given')}")
            time.sleep(2)
        raise Refused(f"the change had not completed after {MODIFY_TIMEOUT_SECONDS} s: check it with the list command")


def admit(cidr: str, site: str) -> str:
    """Admit an address at the hub's FL endpoint.

    Args:
        cidr (str): The address or range the site's traffic leaves from.
        site (str): The trust code, or a label for a site several trusts share.

    Returns:
        str: What was done, for the operator.

    Raises:
        Refused: The address or label is refused, the address is listed under another label,
            or the list is full.
    """
    network, label = str(parse_cidr(cidr)), parse_site(site)
    trust_list = TrustList()
    entries = trust_list.entries()
    if network in entries:
        if entries[network] == label:
            return f"{network} is already admitted for {label}"
        raise Refused(f"{network} is already admitted for {entries[network]}: remove it first to relabel it")
    size = trust_list.describe()["MaxEntries"]
    if len(entries) >= size:
        raise Refused(
            f"the list is full ({len(entries)} of {size}): remove an address that is no longer "
            "used, or raise max_entries for this hub in aicentre-lza-iac (ingress_flip_fl.tf)"
        )
    trust_list.modify("--add-entries", {"Cidr": network, "Description": label})
    return f"admitted {network} for {label} ({len(entries) + 1} of {size})"


def remove(cidr: str) -> str:
    """Stop admitting an address at the hub's FL endpoint.

    Args:
        cidr (str): The address or range, as listed.

    Returns:
        str: What was done, for the operator.

    Raises:
        Refused: The address is not in the list.
    """
    try:
        network = str(ipaddress.ip_network(cidr.strip()))
    except ValueError as error:
        raise Refused(f"'{cidr}' is not an address or a CIDR: {error}") from None
    trust_list = TrustList()
    entries = trust_list.entries()
    if network not in entries:
        raise Refused(f"{network} is not in the list")
    trust_list.modify("--remove-entries", {"Cidr": network})
    return f"removed {network} ({entries[network]}): its FL connections are refused from now on"


def listing() -> str:
    """The addresses the hub's FL endpoint admits.

    Returns:
        str: One line per address, with its label, and how full the list is.
    """
    trust_list = TrustList()
    entries = trust_list.entries()
    lines = [f"{cidr:<20} {label}" for cidr, label in sorted(entries.items(), key=lambda item: (item[1], item[0]))]
    lines.append(f"{len(entries)} of {trust_list.describe()['MaxEntries']} entries ({trust_list.id})")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    admit_parser = commands.add_parser("admit", help="admit an address")
    admit_parser.add_argument("--cidr", required=True)
    admit_parser.add_argument("--site", required=True)
    remove_parser = commands.add_parser("remove", help="stop admitting an address")
    remove_parser.add_argument("--cidr", required=True)
    commands.add_parser("list", help="show the admitted addresses")
    args = parser.parse_args(argv)
    try:
        if args.command == "admit":
            print(f"✅ {admit(args.cidr, args.site)}")
        elif args.command == "remove":
            print(f"✅ {remove(args.cidr)}")
        else:
            print(listing())
    except Refused as refusal:
        print(f"❌ {refusal}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
