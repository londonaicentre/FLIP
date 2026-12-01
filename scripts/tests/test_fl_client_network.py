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
"""The Compose FL client sits on its own network, never on the trust network (FLIP-SR-102).

The client runs researcher-supplied training code. On the trust network that code reached every trust
service, and read the whole PACS mirror from Orthanc's DICOM port by calling itself FLIP_XNAT. The client
calls only imaging-api and data-access-api, so those two join its network and nothing else does. Run as a
script, like the rest of scripts/tests (stdlib only).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_container_identity import Service, parse_services  # noqa: E402

COMPOSE_DIR = Path(__file__).resolve().parents[2] / "trust" / "deploy" / "compose"
SHARED = [COMPOSE_DIR / f"compose_trust.{env}.yml" for env in ("prod", "development")]
BACKENDS = [
    COMPOSE_DIR / f"compose_trust.{env}.{be}.yml" for env in ("prod", "development") for be in ("nvflare", "flower")
]
FL_NETWORK = "fl-clients"
FL_API_CALLEES = {"imaging-api", "data-access-api"}


def networks(service: Service) -> list[str] | None:
    """The service's block-list ``networks:`` entries, or None when it declares none (the default network)."""
    found: list[str] | None = None
    for line in service.lines:
        if re.match(r"\s{4}networks:", line):
            found = []
            continue
        if found is not None:
            entry = re.match(r"\s{6}-\s*([A-Za-z0-9_.-]+)\s*$", line)
            if entry:
                found.append(entry.group(1))
            elif re.match(r"\s{0,4}\S", line):
                break
    return found


def network_mode(service: Service) -> str | None:
    for line in service.lines:
        m = re.match(r"\s{4}network_mode:\s*(\S+)", line)
        if m:
            return m.group(1)
    return None


def check_fl_clients_are_off_the_trust_network(failures: list[str]) -> None:
    for path in BACKENDS:
        clients = [s for s in parse_services(path) if s.name.startswith("fl-client-net-")]
        if not clients:
            failures.append(f"{path.name}: no fl-client-net-* service found; the guard would assert over nothing")
        for svc in clients:
            nets = networks(svc)
            if nets is None or FL_NETWORK not in nets or "default" in nets:
                failures.append(
                    f"{path.name}: {svc.name} networks {nets} — it must list {FL_NETWORK} and never `default` "
                    "(the trust network: Orthanc's and XNAT's DICOM ports, OMOP, Loki)"
                )
        for svc in parse_services(path):
            if svc.name.startswith("fl-") and not svc.name.startswith("fl-client-net-") and network_mode(svc) != "none":
                failures.append(f"{path.name}: {svc.name} is an FL init container and must keep network_mode: none")


def check_only_the_fl_callees_join_the_fl_network(failures: list[str]) -> None:
    for path in SHARED:
        text = path.read_text()
        declared = re.search(rf"^networks:\n(?:.*\n)*?^  {FL_NETWORK}:(.*)$", text, re.M)
        if not declared or "external" in declared.group(1):
            failures.append(f"{path.name}: must declare the `{FL_NETWORK}` network, compose-owned (not external)")
        joined = {s.name for s in parse_services(path) if FL_NETWORK in (networks(s) or [])}
        if joined != FL_API_CALLEES:
            failures.append(f"{path.name}: services on {FL_NETWORK} are {sorted(joined)}, not {sorted(FL_API_CALLEES)}")
        for svc in parse_services(path):
            if svc.name in FL_API_CALLEES and "default" not in (networks(svc) or []):
                failures.append(f"{path.name}: {svc.name} must stay on `default` too: trust-api reaches it there")
    for path in sorted(COMPOSE_DIR.glob("compose_trust*.yml")):
        if path in SHARED or path in BACKENDS:
            continue
        for svc in parse_services(path):
            if FL_NETWORK in (networks(svc) or []):
                failures.append(f"{path.name}: {svc.name} joins {FL_NETWORK}; only the FL client and its two APIs may")


def main() -> int:
    failures: list[str] = []
    try:
        check_fl_clients_are_off_the_trust_network(failures)
        check_only_the_fl_callees_join_the_fl_network(failures)
    except ValueError as exc:
        failures.append(str(exc))
    if failures:
        print("❌ FL client network guards failed:\n")
        for f in failures:
            print(f"  - {f}\n")
        return 1
    print("✅ FL client network guards passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
