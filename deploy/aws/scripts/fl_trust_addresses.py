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

The hub's edge load balancer admits FL connections only from the entries of one prefix list,
`flip-fl-trust-addresses`, in the hub's own AWS account. The platform's Terraform creates the list
and names it in the load balancer's security group; this script edits its entries, so admitting a
trust is one command and takes effect in seconds.

Nothing checks what the list holds (Security Hub's EC2.18 looks only for a rule open to the whole
internet), so the checks on an address are made here: a public IPv4 address or a range no wider
than /24.

Run through `make -C deploy/aws admit-trust-address | trust-addresses | remove-trust-address`,
which pick the AWS profile for HUB.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import subprocess
import sys
import time

LIST_NAME = "flip-fl-trust-addresses"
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


def aws(*args: str) -> dict:
    """Run `aws ec2 <args>` with the ambient profile and region, and return its JSON.

    Args:
        *args (str): The EC2 subcommand and its arguments.

    Returns:
        dict: The parsed response.

    Raises:
        Refused: The CLI is missing or the call failed; the message carries the CLI's own error.
    """
    try:
        proc = subprocess.run(["aws", "ec2", *args, "--output", "json"], capture_output=True, text=True)
    except FileNotFoundError:
        raise Refused("the AWS CLI (aws) is not installed") from None
    if proc.returncode != 0:
        raise Refused(f"aws ec2 {args[0]} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout or "{}")


def find_list() -> dict:
    """The hub account's trust list, as `describe-managed-prefix-lists` returns it.

    Returns:
        dict: The list's id, version, state and size.

    Raises:
        Refused: The account has no such list, or more than one.
    """
    found = aws("describe-managed-prefix-lists", "--filters", f"Name=prefix-list-name,Values={LIST_NAME}")
    lists = found.get("PrefixLists", [])
    if not lists:
        raise Refused(
            f"this account has no '{LIST_NAME}' prefix list. The platform's Terraform creates it "
            "(aicentre-lza-iac, FLIP#2538): check the AWS profile, then that it has been applied"
        )
    if len(lists) > 1:
        raise Refused(f"{len(lists)} prefix lists are named '{LIST_NAME}': {[item['PrefixListId'] for item in lists]}")
    return lists[0]


def entries_of(prefix_list: dict) -> dict[str, str]:
    """The list's entries, each CIDR with its label.

    Args:
        prefix_list (dict): The list, from `find_list`.

    Returns:
        dict[str, str]: Label by CIDR.
    """
    found = aws("get-managed-prefix-list-entries", "--prefix-list-id", prefix_list["PrefixListId"])
    return {entry["Cidr"]: entry.get("Description", "") for entry in found.get("Entries", [])}


def modify(prefix_list: dict, change: str, entry: dict) -> None:
    """Add or remove one entry and wait until the list has taken it.

    Args:
        prefix_list (dict): The list, from `find_list`.
        change (str): `--add-entries` or `--remove-entries`.
        entry (dict): The entry, in the API's shape.

    Raises:
        Refused: The list is mid-change, the call failed, or the change did not complete.
    """
    if not prefix_list["State"].endswith("-complete"):
        raise Refused(f"the list is {prefix_list['State']}: wait a few seconds and run this again")
    list_id = prefix_list["PrefixListId"]
    aws(
        "modify-managed-prefix-list",
        "--prefix-list-id",
        list_id,
        "--current-version",
        str(prefix_list["Version"]),
        change,
        json.dumps([entry]),
    )
    deadline = time.monotonic() + MODIFY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        now = aws("describe-managed-prefix-lists", "--prefix-list-ids", list_id)["PrefixLists"][0]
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
    prefix_list = find_list()
    entries = entries_of(prefix_list)
    if network in entries:
        if entries[network] == label:
            return f"{network} is already admitted for {label}"
        raise Refused(f"{network} is already admitted for {entries[network]}: remove it first to relabel it")
    if len(entries) >= prefix_list["MaxEntries"]:
        raise Refused(
            f"the list is full ({len(entries)} of {prefix_list['MaxEntries']}): remove an address that is no longer "
            "used, or raise max_entries for this hub in aicentre-lza-iac (ingress_flip_fl.tf)"
        )
    modify(prefix_list, "--add-entries", {"Cidr": network, "Description": label})
    return f"admitted {network} for {label} ({len(entries) + 1} of {prefix_list['MaxEntries']})"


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
    prefix_list = find_list()
    entries = entries_of(prefix_list)
    if network not in entries:
        raise Refused(f"{network} is not in the list")
    modify(prefix_list, "--remove-entries", {"Cidr": network})
    return f"removed {network} ({entries[network]}): its FL connections are refused from now on"


def listing() -> str:
    """The addresses the hub's FL endpoint admits.

    Returns:
        str: One line per address, with its label, and how full the list is.
    """
    prefix_list = find_list()
    entries = entries_of(prefix_list)
    lines = [f"{cidr:<20} {label}" for cidr, label in sorted(entries.items(), key=lambda item: (item[1], item[0]))]
    lines.append(f"{len(entries)} of {prefix_list['MaxEntries']} entries ({prefix_list['PrefixListId']})")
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
