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
"""The hub's Flower composes run each net's ServerApp apart from its SuperLink (#2162).

Per net N, the SuperLink (``fl-server-net-N``) runs under its supervisor on ``fl-control-net-N`` alone, an
internal network shared only with fl-api and the two proxies. The ServerApp runs in its own container
(``fl-serverapp-net-N``), read-only and recycled after each run, on ``fl-runtime-net-N``, where its one route
to the SuperLink is the runtime proxy serving the Runtime API routes alone. Key registration is the
supervisor's, so no one-shot registers keys any more.

Usage:
    python3 tests/test_flower_hub_isolation.py
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[1]
COMPOSES = (
    REPO / "deploy/compose/compose.development.flower.yml",
    REPO / "deploy/compose/compose.prod.flower.yml",
)


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text())


def nets(service: dict[str, Any]) -> set[str]:
    """The networks a service joins, from either the list or the map form."""
    return set(service.get("networks") or {"default"})


def aliases(service: dict[str, Any], net: str) -> set[str]:
    networks = service.get("networks") or {}
    return set(((networks.get(net) or {}) if isinstance(networks, dict) else {}).get("aliases") or [])


def env(service: dict[str, Any]) -> dict[str, str]:
    raw = service.get("environment") or {}
    if isinstance(raw, dict):
        return {k: str(v) for k, v in raw.items()}
    return dict(item.split("=", 1) if "=" in item else (item, "") for item in raw)


def on_net(services: dict[str, Any], net: str) -> set[str]:
    return {name for name, svc in services.items() if net in nets(svc)}


def net_numbers(services: dict[str, Any]) -> list[str]:
    return sorted(m.group(1) for name in services if (m := re.fullmatch(r"fl-server-net-(\d+)", name)))


class FlowerHubIsolation(unittest.TestCase):
    def each_net(self):
        """Yield (file name, services, top-level networks, N) for every Flower net of every hub compose."""
        for path in COMPOSES:
            doc = _load(path)
            services = doc["services"]
            numbers = net_numbers(services)
            assert numbers, f"{path.name}: no fl-server-net-<N> service, so these checks would assert over nothing"
            for n in numbers:
                yield path.name, services, doc.get("networks") or {}, n

    def test_superlink_is_only_on_the_control_net(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                superlink = svc[f"fl-server-net-{n}"]
                assert nets(superlink) == {f"fl-control-net-{n}"}, nets(superlink)
                assert f"fl-superlink-net-{n}" in aliases(superlink, f"fl-control-net-{n}")

    def test_serverapp_never_shares_a_net_with_the_superlink(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                assert not nets(svc[f"fl-serverapp-net-{n}"]) & nets(svc[f"fl-server-net-{n}"])

    def test_only_fl_api_and_proxies_are_on_the_control_net(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                assert on_net(svc, f"fl-control-net-{n}") == {
                    f"fl-server-net-{n}",
                    f"fl-api-net-{n}",
                    f"fl-fleet-proxy-net-{n}",
                    f"fl-runtime-proxy-net-{n}",
                }

    def test_only_the_serverapp_and_the_runtime_proxy_are_on_the_runtime_net(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                assert on_net(svc, f"fl-runtime-net-{n}") == {f"fl-serverapp-net-{n}", f"fl-runtime-proxy-net-{n}"}

    def test_control_and_runtime_nets_are_internal(self):
        for where, _, networks, n in self.each_net():
            for net in (f"fl-control-net-{n}", f"fl-runtime-net-{n}"):
                with self.subTest(where, net=net):
                    assert (networks.get(net) or {}).get("internal") is True, networks.get(net)
                    assert not networks[net].get("external"), "declared here, so it exists only with this stack"

    def test_superlink_runs_serverapps_out_of_process_with_a_secret(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                superlink, serverapp = svc[f"fl-server-net-{n}"], svc[f"fl-serverapp-net-{n}"]
                command = superlink["command"]
                assert command[command.index("--isolation") + 1] == "process", command
                for service in (superlink, serverapp):
                    assert env(service).get("FLOWER_SUPEREXEC_SECRET") == "${FLOWER_SUPEREXEC_SECRET}"
                    assert service.get("init") is True

    def test_every_hub_superlink_is_supervised(self):
        """Only the standalone dev composes may run the SuperLink unsupervised (FLOWER_SUPERVISOR_DISABLED)."""
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                superlink, fl_api = env(svc[f"fl-server-net-{n}"]), env(svc[f"fl-api-net-{n}"])
                assert superlink.get("FLOWER_SUPERVISOR_KEY") == "${FLOWER_SUPERVISOR_KEY}"
                assert "FLOWER_SUPERVISOR_DISABLED" not in superlink
                assert fl_api.get("FLOWER_SUPERVISOR_KEY") == "${FLOWER_SUPERVISOR_KEY}"
                assert fl_api.get("SUPERVISOR_URL") == f"http://fl-superlink-net-{n}:8100"
                assert "FLOWER_SUPERVISOR_DISABLED" not in fl_api

    def test_superlink_mounts_only_its_certificates_and_keys(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                volumes = svc[f"fl-server-net-{n}"]["volumes"]
                assert sorted(v.split(":")[1] for v in volumes) == ["/certs", "/keys"], volumes
                assert all(v.endswith(":ro") for v in volumes), volumes

    def test_serverapp_container_is_read_only_and_recycled(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                serverapp = svc[f"fl-serverapp-net-{n}"]
                assert serverapp.get("read_only") is True
                assert serverapp.get("tmpfs") == ["/tmp"]
                assert serverapp.get("restart") == "always"
                assert serverapp["volumes"]
                assert all(v.endswith(":ro") for v in serverapp["volumes"]), serverapp["volumes"]
                assert serverapp["entrypoint"] == [
                    "python",
                    "/opt/flip/supervisors/serverapp_supervisor.py",
                    "--",
                    "flower-superexec",
                ]
                command = serverapp["command"]
                assert command[command.index("--runtime-api-address") + 1] == f"fl-runtime-proxy-net-{n}:9091"

    def test_runtime_proxy_serves_the_runtime_map(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                proxy = svc[f"fl-runtime-proxy-net-{n}"]
                assert env(proxy) | {
                    "FLEET_PROXY_ROUTES_MAP": "/etc/nginx/runtime-routes.map",
                    "FLEET_PROXY_LISTEN_PORT": "9091",
                    "FLEET_PROXY_UPSTREAM": f"fl-superlink-net-{n}:8000",
                    "FLEET_PROXY_UPSTREAM_TLS_NAME": f"fl-server-net-{n}",
                } == env(proxy)
                assert not proxy.get("ports"), "the Runtime API is never published"

    def test_fleet_proxy_leaves_the_hub_network_where_a_trust_net_exists(self):
        for where, svc, _, n in self.each_net():
            with self.subTest(where, net=n):
                proxy = nets(svc[f"fl-fleet-proxy-net-{n}"])
                assert f"fl-runtime-net-{n}" not in proxy
                if f"fl-net-{n}" in proxy:
                    assert proxy == {f"fl-control-net-{n}", f"fl-net-{n}"}, proxy

    def test_no_key_registration_one_shot_remains(self):
        for path in COMPOSES:
            with self.subTest(path.name):
                assert not [n for n in _load(path)["services"] if n.startswith("register-supernode-keys")]


if __name__ == "__main__":
    unittest.main()
