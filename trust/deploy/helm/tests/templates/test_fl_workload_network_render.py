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
"""Training pods reach imaging-api and data-access-api, and a job pod its parent; nothing else (FLIP-SR-102).

From anywhere in the namespace, training code read Orthanc's whole PACS mirror over DICOM by calling itself
FLIP_XNAT. These tests evaluate the rendered NetworkPolicies for in-namespace ingress: every workload the chart
renders is a target, the fl-client and an NVFLARE job pod are the sources. ipBlock rules are left out, since
they admit addresses outside the cluster, not pods.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
NAMESPACE = "flip-trust"
FL_LABEL = "flip/fl-workload"
FL_CALLEES = {"imaging-api", "data-access-api"}

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

SHAPES = {
    "nvflare": (),
    "nvflare-job-pods": ("flClient.nvflare.jobPods.enabled=true",),
    "flower": ("flBackend=flower",),
    "monailabel": (
        "monailabel.enabled=true",
        "monailabel.publicUrl=http://node:30030",
        "monailabel.allowedIngressCIDRs={10.0.0.0/8}",
    ),
}


def _docs(*sets: str) -> list[dict]:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--namespace", NAMESPACE]
    for item in ("flClient.kitHostPath=/opt/flip/fl-kit", *sets):
        args += ["--set", item]
    result = subprocess.run(args, capture_output=True, text=True, check=True)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _pods(docs: list[dict]) -> dict[str, dict[str, str]]:
    """Every pod the release runs, by component: workload pod templates, plus the NVFLARE job-pod template."""
    pods = {}
    for doc in docs:
        if doc["kind"] in ("Deployment", "StatefulSet", "DaemonSet", "Job"):
            labels = doc["spec"]["template"]["metadata"].get("labels", {})
            pods[labels.get("app.kubernetes.io/component", doc["metadata"]["name"])] = labels
        if doc["kind"] == "ConfigMap" and "job-pod.yaml" in doc.get("data", {}):
            labels = yaml.safe_load(doc["data"]["job-pod.yaml"])["metadata"]["labels"]
            pods[labels["app.kubernetes.io/component"]] = labels
    return pods


def _selects(selector: dict, labels: dict[str, str]) -> bool:
    if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
        return False
    for expr in selector.get("matchExpressions", []):
        key, op, values = expr["key"], expr["operator"], expr.get("values", [])
        if op == "In" and labels.get(key) not in values:
            return False
        if op == "NotIn" and labels.get(key) in values:
            return False
        if op == "Exists" and key not in labels:
            return False
        if op == "DoesNotExist" and key in labels:
            return False
    return True


def _peer_admits(peer: dict, source: dict[str, str]) -> bool:
    if "ipBlock" in peer:
        return False
    if "namespaceSelector" in peer and not _selects(
        peer["namespaceSelector"], {"kubernetes.io/metadata.name": NAMESPACE}
    ):
        return False
    return _selects(peer.get("podSelector", {}), source)


def _reachable(policies: list[dict], source: dict[str, str], target: dict[str, str]) -> bool:
    """Whether in-namespace ingress from ``source`` to ``target`` is allowed, on any port."""
    selecting = [
        p for p in policies if _selects(p["spec"]["podSelector"], target) and "Ingress" in p["spec"]["policyTypes"]
    ]
    if not selecting:
        return True
    return any(
        _peer_admits(peer, source)
        for p in selecting
        for rule in p["spec"].get("ingress", [])
        for peer in rule.get("from", [])
    )


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_training_pods_reach_only_their_two_apis_and_a_job_pod_its_parent(shape):
    docs = _docs(*shape)
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    pods = _pods(docs)
    fl = {name: labels for name, labels in pods.items() if labels.get(FL_LABEL) == "true"}
    assert "fl-client" in fl, sorted(pods)
    for source_name, source in fl.items():
        for target_name, target in pods.items():
            # A job pod dials its parent's cell; nothing dials a job pod, and job pods never reach one another.
            allowed = target_name in FL_CALLEES or (source_name, target_name) == ("fl-job", "fl-client")
            assert _reachable(policies, source, target) is allowed, f"{source_name} -> {target_name}"


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_the_rest_of_the_trust_still_reaches_every_pod(shape):
    """The narrowing applies to training pods only: imaging-api still reaches XNAT, trust-api the APIs, and so on.

    Loki is the one exception, held to its two clients by test_log_stack_render.py.
    """
    docs = _docs(*shape)
    policies = [d for d in docs if d["kind"] == "NetworkPolicy"]
    pods = _pods(docs)
    for source_name, source in pods.items():
        if source.get(FL_LABEL):
            continue
        for target_name, target in pods.items():
            if target_name != "loki":
                assert _reachable(policies, source, target), f"{source_name} -> {target_name}"


def test_only_training_pods_carry_the_label():
    pods = _pods(_docs(*SHAPES["nvflare-job-pods"]))
    assert {name for name, labels in pods.items() if FL_LABEL in labels} == {"fl-client", "fl-job"}


def test_the_label_never_enters_the_fl_client_selector():
    """A Deployment's selector cannot change on upgrade, so the label lives on the pod template alone."""
    deployment = next(
        d
        for d in _docs()
        if d["kind"] == "Deployment"
        and d["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/component") == "fl-client"
    )
    assert FL_LABEL not in deployment["spec"]["selector"]["matchLabels"]


def test_a_job_pod_reaches_only_its_own_nets_parent_on_the_parent_port():
    """Scoped to this release's net and the cell port: no other port, no other net's client."""
    docs = _docs(*SHAPES["nvflare-job-pods"])
    [policy] = [d for d in docs if d["kind"] == "NetworkPolicy" and "fl-job-to-parent" in d["metadata"]["name"]]
    assert policy["spec"]["podSelector"]["matchLabels"]["flip/network"] == "net-1"
    assert policy["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "fl-client"
    [rule] = policy["spec"]["ingress"]
    [peer] = rule["from"]
    assert peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "fl-job"
    assert peer["podSelector"]["matchLabels"]["flip/network"] == "net-1"
    assert rule["ports"] == [{"port": "fl-parent", "protocol": "TCP"}]


def test_no_job_pod_rule_without_job_pods():
    assert not [d for d in _docs() if d["kind"] == "NetworkPolicy" and "fl-job-to-parent" in d["metadata"]["name"]]
