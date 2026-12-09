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
"""The Compose trust's log stack keeps to itself and collects only its own trust (FLIP#2397).

Loki has no authentication and Alloy's HTTP API can reload the collector. On the trust network every
trust service could read the logs, write to them and reconfigure the collector, and an unfiltered
Alloy put the logs of everything else on the Docker host into this trust's Loki. So Loki, Alloy and
Grafana sit on the `logging` network alone, Loki's host port is loopback only, and Alloy asks the
daemon for two Compose projects by name. Run as a script, like the rest of scripts/tests (stdlib only).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_container_identity import parse_services  # noqa: E402
from test_fl_client_network import networks  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
COMPOSE_DIR = REPO / "trust" / "deploy" / "compose"
SHARED = [COMPOSE_DIR / f"compose_trust.{env}.yml" for env in ("prod", "development")]
ALLOY_CONFIG = REPO / "trust" / "observability" / "alloy" / "config.alloy"
LOKI_CONFIGS = [
    REPO / "trust" / "observability" / "loki" / "loki-config.yml",
    REPO / "trust" / "deploy" / "helm" / "config" / "loki-config.yaml",
]
LOGGING_NETWORK = "logging"
LOG_STACK = {"loki", "alloy", "grafana"}


def check_the_log_stack_is_alone_on_its_network(failures: list[str]) -> None:
    for path in SHARED:
        text = path.read_text()
        declared = re.search(rf"^networks:\n(?:.*\n)*?^  {LOGGING_NETWORK}:(.*)$", text, re.M)
        if not declared or "external" in declared.group(1):
            failures.append(f"{path.name}: must declare the `{LOGGING_NETWORK}` network, compose-owned (not external)")
        services = {s.name: s for s in parse_services(path)}
        for name in sorted(LOG_STACK):
            if name not in services:
                failures.append(f"{path.name}: no {name} service found; the guard would assert over nothing")
            elif networks(services[name]) != [LOGGING_NETWORK]:
                failures.append(
                    f"{path.name}: {name} networks {networks(services[name])} — it must list {LOGGING_NETWORK} "
                    "alone (the trust network would give every trust service an unauthenticated Loki)"
                )
    for path in sorted(COMPOSE_DIR.glob("compose_trust*.yml")):
        for svc in parse_services(path):
            if svc.name not in LOG_STACK and LOGGING_NETWORK in (networks(svc) or []):
                failures.append(f"{path.name}: {svc.name} joins {LOGGING_NETWORK}; only Loki, Alloy and Grafana may")


def check_loki_and_alloy_listen_on_loopback(failures: list[str]) -> None:
    for path in SHARED:
        text = path.read_text()
        loki_ports = re.findall(r"^\s*- \"?([^\"\n]*:3100)\"?\s*$", text, re.M)
        if loki_ports != ["127.0.0.1:${LOKI_PORT}:3100"]:
            failures.append(f"{path.name}: Loki publishes {loki_ports}; it must be on 127.0.0.1 always")
        listen = re.findall(r"--server\.http\.listen-addr=(\S+)", text)
        if listen != ["127.0.0.1:12345"]:
            failures.append(f"{path.name}: Alloy's HTTP API listens on {listen}; it must be 127.0.0.1:12345")
        for var in ("TRUST_PROJECT: ${COMPOSE_PROJECT_NAME}", "XNAT_PROJECT: ${XNAT_PROJECT_NAME:-}"):
            if var not in text:
                failures.append(f"{path.name}: alloy must be given `{var}`, the projects config.alloy collects from")
    if "XNAT_PROJECT_NAME=$(XNAT_STACK)" not in (REPO / "trust" / "Makefile").read_text():
        failures.append("trust/Makefile: TRUST_VARS must hand compose XNAT_PROJECT_NAME=$(XNAT_STACK)")


def check_alloy_collects_two_projects_by_name(failures: list[str]) -> None:
    text = ALLOY_CONFIG.read_text()
    blocks = re.findall(r'^discovery\.docker "(\w+)" \{\n(.*?)^\}', text, re.M | re.S)
    wanted = {"trust": "TRUST_PROJECT", "xnat": "XNAT_PROJECT"}
    if {name for name, _ in blocks} != set(wanted):
        failures.append(f"config.alloy: discovery.docker blocks are {[n for n, _ in blocks]}, not {sorted(wanted)}")
    for name, body in blocks:
        expected = f'values = ["com.docker.compose.project=" + sys.env("{wanted.get(name)}")]'
        if expected not in body:
            failures.append(f"config.alloy: discovery.docker.{name} has no project filter (`{expected}`)")
    targets = re.findall(r"^  targets\s*=\s*(.*)$", text.split("loki.source.docker", 1)[-1], re.M)[:1]
    if targets != ["array.concat(discovery.docker.trust.targets, discovery.docker.xnat.targets)"]:
        failures.append("config.alloy: loki.source.docker must read the two filtered discoveries and nothing else")


def check_loki_has_no_delete_api(failures: list[str]) -> None:
    for path in LOKI_CONFIGS:
        if not re.search(r"^limits_config:\n(?:  .*\n)*?  deletion_mode: disabled$", path.read_text(), re.M):
            failures.append(f"{path.relative_to(REPO)}: limits_config must set `deletion_mode: disabled`")


def main() -> int:
    failures: list[str] = []
    try:
        check_the_log_stack_is_alone_on_its_network(failures)
        check_loki_and_alloy_listen_on_loopback(failures)
        check_alloy_collects_two_projects_by_name(failures)
        check_loki_has_no_delete_api(failures)
    except ValueError as exc:
        failures.append(str(exc))
    if failures:
        print("❌ Log stack guards failed:\n")
        for f in failures:
            print(f"  - {f}\n")
        return 1
    print("✅ Log stack guards passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
