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
"""The Helm trust's log stack collects its own namespace and Loki takes only its two clients (FLIP#2397).

Loki has no authentication, so from anywhere in the namespace a pod could read the trust's logs, write to
them and ask for them to be deleted; and Alloy tailed every pod on the node with the node's /var/log and
/var/lib mounted. These tests evaluate the rendered NetworkPolicies for Loki and pin what Alloy mounts,
collects and listens on.
"""

import hashlib
from pathlib import Path

import pytest
from test_fl_workload_network_render import SHAPES, _docs, _pods, _reachable

LOKI_CLIENTS = {"alloy", "grafana"}


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_only_alloy_and_grafana_reach_loki(shape):
    docs = _docs(*shape)
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    pods = _pods(docs)
    assert LOKI_CLIENTS | {"loki"} <= set(pods), sorted(pods)
    for name, labels in pods.items():
        assert _reachable(policies, labels, pods["loki"]) is (name in LOKI_CLIENTS), f"{name} -> loki"


def _alloy(docs: list[dict]) -> dict:
    return next(d for d in docs if d["kind"] == "DaemonSet")["spec"]["template"]["spec"]


def test_alloy_mounts_the_pod_logs_and_nothing_else_of_the_node():
    spec = _alloy(_docs())
    assert [v["hostPath"]["path"] for v in spec["volumes"] if "hostPath" in v] == ["/var/log/pods"]
    mounts = {m["name"]: m for m in spec["containers"][0]["volumeMounts"]}
    assert mounts["podlogs"]["mountPath"] == "/var/log/pods"
    assert mounts["podlogs"]["readOnly"] is True


def test_alloy_collects_its_own_namespace():
    docs = _docs()
    env = {e["name"]: e for e in _alloy(docs)["containers"][0]["env"]}
    assert env["POD_NAMESPACE"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.namespace"
    config = next(d for d in docs if d["kind"] == "ConfigMap" and "config.alloy" in d["data"])["data"]["config.alloy"]
    paths = [line.strip() for line in config.splitlines() if "__path__ =" in line]
    assert paths == ['{__path__ = "/var/log/pods/" + sys.env("POD_NAMESPACE") + "_*/*/*.log"},']


def test_alloy_api_is_on_loopback_with_no_service():
    docs = _docs()
    container = _alloy(docs)["containers"][0]
    assert "--server.http.listen-addr=127.0.0.1:12345" in container["args"]
    assert "ports" not in container
    assert not [d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "alloy"]


def test_a_changed_loki_config_restarts_loki():
    loki = next(d for d in _docs() if d["kind"] == "StatefulSet" and d["metadata"]["name"].endswith("-loki"))
    config = (Path(__file__).parents[2] / "config" / "loki-config.yaml").read_bytes()
    assert loki["spec"]["template"]["metadata"]["annotations"]["checksum/config"] == hashlib.sha256(config).hexdigest()
