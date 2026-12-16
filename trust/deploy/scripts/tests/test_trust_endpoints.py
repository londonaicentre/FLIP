#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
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
"""trust/deploy/endpoints.toml is the one list of what a trust node connects out to (FLIP#2076).

These tests hold the reader to the file's rules and the docs tables to the file, so a host added
to one and not the other fails here rather than at a site's firewall.

Usage:
    uv run --no-config trust/deploy/scripts/tests/test_trust_endpoints.py
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import trust_endpoints  # noqa: E402

DOCS = Path(__file__).resolve().parents[4] / "docs" / "source" / "deploy-flip"
# The example hub names the general table shows for the two endpoints whose host comes from the kit.
KIT_EXAMPLES = {"app.flip.aicentre.co.uk", "fl.app.flip.aicentre.co.uk"}
PASS = 0
FAIL = 0


def _assert(condition: bool, label: str, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        print(f"  ✅ {label}")
        PASS += 1
    else:
        print(f"  ❌ {label}")
        if detail:
            print(f"    {detail}")
        FAIL += 1


def _hosts(platform: str) -> set[str]:
    return {host for e in trust_endpoints.load() if e.platform == platform for host in e.hosts}


def _literals(text: str) -> set[str]:
    return set(re.findall(r"``([^`]+)``", text))


def _first_cells(page: str, heading: str) -> str:
    """The first cell of every row of the list-table under a heading: where a table names its destinations."""
    section = (DOCS / page).read_text().split(f"\n{heading}\n", 1)[1]
    table = section.split(".. list-table::", 1)[1]
    table = re.split(r"\n(?=\S)", table, maxsplit=1)[0]  # the table ends at the next unindented line
    cells = re.findall(r"^   \* - (.*(?:\n       .*)*)", table, flags=re.M)
    return "\n".join(cells[1:])  # the header row names no destination


def _rows(page: str, heading: str) -> list[list[str]]:
    """The cells of every body row of the list-table under a heading, each cell's lines joined."""
    section = (DOCS / page).read_text().split(f"\n{heading}\n", 1)[1]
    table = section.split(".. list-table::", 1)[1]
    table = re.split(r"\n(?=\S)", table, maxsplit=1)[0]
    rows = re.split(r"^   \* ", table, flags=re.M)[2:]  # [0] is the options, [1] the header row
    return [[" ".join(cell.split()) for cell in re.split(r"^\s*- ", "- " + row, flags=re.M)[1:]] for row in rows]


def _rejects(row: str, says: str) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "endpoints.toml"
        path.write_text(f"[[endpoint]]\n{row}\n")
        try:
            trust_endpoints.load(path)
        except ValueError as error:
            return says in str(error)
    return False


def test_the_file_loads_and_names_each_endpoint_once() -> None:
    endpoints = trust_endpoints.load()
    names = [e.name for e in endpoints]
    _assert(len(names) == len(set(names)), "endpoint names are unique", str(names))
    always = {e.name for e in endpoints if e.when == "always" and not e.platform}
    _assert(always == {"hub-api", "fl-server", "image-registry"}, "a running node needs three endpoints", str(always))
    _assert(
        trust_endpoints.endpoint("image-registry").hosts == ("ghcr.io", "pkg-containers.githubusercontent.com"),
        "the registry is both hosts: ghcr.io alone fails every pull",
    )


def test_the_egress_checks_sample_is_not_on_the_list() -> None:
    import node_checks

    declared = {host for e in trust_endpoints.load() for host in e.hosts}
    _assert(not declared & set(node_checks.UNDECLARED), "no sampled 'undeclared' host is a declared one")


def test_a_row_that_is_not_one_clear_destination_is_refused() -> None:
    base = 'name = "x"\nwhy = "y"\n'
    _assert(_rejects(base + 'when = "sometimes"\nhosts = ["a"]\nport = 1', "when must be"), "an unknown when")
    _assert(_rejects(base + 'when = "always"\nport = 1', "either hosts or host_from_kit"), "no host at all")
    _assert(
        _rejects(
            base + 'when = "always"\nhosts = ["a"]\nhost_from_kit = "K"\nport = 1', "either hosts or host_from_kit"
        ),
        "a literal host and a kit host together",
    )
    _assert(_rejects(base + 'when = "always"\nhosts = ["a"]', "either port or port_from_kit"), "no port")
    ok = base + 'when = "always"\nhosts = ["a"]\n'
    _assert(_rejects(ok + 'port = "443"', "port must be a number"), "a port that is not a number")
    _assert(_rejects(ok + "port = true", "port must be a number"), "a port that is a boolean")
    _assert(
        _rejects(base + 'when = "always"\nhosts = "ghcr.io"\nport = 1', "hosts must be a list"), "hosts as one string"
    )
    _assert(
        _rejects(ok + 'port = 1\nplatform = "azure"', "platform must be one of"), "a platform the file does not know"
    )
    _assert(_rejects(ok + "port = 1\nprot = 2", "x: "), "an unknown key, naming the row")
    _assert(_rejects(ok + "port = 1\n[[endpoint]]\n" + ok + "port = 2", "named twice"), "a name used twice")


def test_asking_for_hosts_that_are_not_there_says_so() -> None:
    for name in ("no-such-endpoint", "hub-api", "aks-platform", "snowflake-omop"):
        try:
            trust_endpoints.endpoint(name)
            _assert(False, f"{name}: raises")
        except KeyError as error:
            _assert(name in str(error), f"{name}: no literal hosts is an error naming it")


def test_the_general_table_gives_each_rows_port_and_when() -> None:
    """Each docs row that names literal hosts states the file's port and when for them."""
    when = {"Always": "always", "First install": "first-install", "Provisioning and updates": "provisioning"}
    by_host = {host: e for e in trust_endpoints.load() if not e.platform for host in e.hosts}
    rows = _rows("deploy-trust-node.rst", "Network requirements\n********************")
    checked = 0
    for row in rows:
        hosts = _literals(row[0]) - KIT_EXAMPLES
        if not hosts:
            continue
        endpoints = {by_host[host].name: by_host[host] for host in hosts if host in by_host}
        _assert(len(endpoints) == 1, f"{sorted(hosts)}: one endpoint of the file", str(sorted(endpoints)))
        for endpoint in endpoints.values():
            _assert(row[1] == str(endpoint.port), f"{endpoint.name}: docs port {row[1]}, file {endpoint.port}")
            _assert(when.get(row[2]) == endpoint.when, f"{endpoint.name}: docs '{row[2]}', file {endpoint.when}")
        checked += 1
    _assert(checked == len({e.name for e in by_host.values()}), "every general endpoint has a docs row")


def test_the_docs_tables_name_exactly_the_files_hosts() -> None:
    general = (
        _literals(_first_cells("deploy-trust-node.rst", "Network requirements\n********************")) - KIT_EXAMPLES
    )
    _assert(
        general == _hosts(""),
        "the general table",
        f"docs only: {general - _hosts('')}; file only: {_hosts('') - general}",
    )
    kubernetes = _literals(
        _first_cells("deploy-flip-node-kubernetes.rst", "Extra network egress\n====================")
    )
    _assert(kubernetes == _hosts("kubernetes"), "the Kubernetes extras table", str(kubernetes ^ _hosts("kubernetes")))
    azure = (DOCS / "deploy-flip-node-azure.rst").read_text().split("three first-boot extras on the VM:", 1)[1]
    azure = _literals(azure.split("**What leaves the site.**", 1)[0])
    _assert(azure == _hosts("azure-vm"), "the Azure VM first-boot extras", str(azure ^ _hosts("azure-vm")))


def main() -> None:
    # The file's one reader is the checklist, which needs 3.11 (tomllib); on the hosts' oldest Python (3.10)
    # loading the module above is the test, as install_kit.py imports it there.
    if sys.version_info < (3, 11):
        print(f"⏭️  module loads on Python {sys.version.split()[0]}; reading the file needs 3.11, skipped")
        return
    test_the_file_loads_and_names_each_endpoint_once()
    test_the_egress_checks_sample_is_not_on_the_list()
    test_a_row_that_is_not_one_clear_destination_is_refused()
    test_asking_for_hosts_that_are_not_there_says_so()
    test_the_docs_tables_name_exactly_the_files_hosts()
    test_the_general_table_gives_each_rows_port_and_when()
    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
