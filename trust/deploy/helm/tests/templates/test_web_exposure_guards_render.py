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

"""A browser reaches the trust web UIs only through web-proxy, and only from the ranges a site lists (FLIP#2549).

xnat-web, orthanc and monailabel stay ClusterIP; a listener exposed outside the cluster needs its
allowedCIDRs, which its NetworkPolicy admits on the listener's port alone. Orthanc's DICOM port
can be exposed on a Service of its own. Skipped without helm.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

EXPOSED_XNAT = ("webProxy.listeners.xnat.service.type=NodePort", "webProxy.listeners.xnat.service.nodePort=30443")


def _render(*sets: str) -> subprocess.CompletedProcess:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--set", "flClient.kitHostPath=/opt/flip/fl-kit"]
    for item in sets:
        args += ["--set", item]
    return subprocess.run(args, capture_output=True, text=True, timeout=120)


def _docs(*sets: str) -> list[dict]:
    result = _render(*sets)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _named(docs: list[dict], kind: str, name: str) -> dict | None:
    return next((d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name), None)


def _refused(*sets: str) -> str:
    result = _render(*sets)
    assert result.returncode != 0, f"rendered with {sets}"
    return result.stderr


def test_exposed_listener_gets_scoped_policy():
    docs = _docs(*EXPOSED_XNAT, "webProxy.listeners.xnat.allowedCIDRs={10.0.0.0/8}", "networkPolicies.enabled=true")
    policy = _named(docs, "NetworkPolicy", "trust-release-flip-trust-allow-web-proxy-xnat-ingress")

    assert policy is not None
    assert policy["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "web-proxy"
    (rule,) = policy["spec"]["ingress"]
    assert rule["from"] == [{"ipBlock": {"cidr": "10.0.0.0/8"}}]
    assert rule["ports"] == [{"port": 8443, "protocol": "TCP"}], "the XNAT listener's port only"


def test_a_cluster_only_listener_gets_no_policy():
    docs = _docs()

    assert not [d for d in docs if d["kind"] == "NetworkPolicy" and "web-proxy" in d["metadata"]["name"]]


def test_exposed_listener_without_cidrs_fails():
    assert "webProxy.listeners.xnat.allowedCIDRs" in _refused(*EXPOSED_XNAT)


def test_wide_open_cidr_fails():
    assert "0.0.0.0/0" in _refused(*EXPOSED_XNAT, "webProxy.listeners.xnat.allowedCIDRs={0.0.0.0/0}")


def test_nodeport_without_fixed_port_fails():
    message = _refused(
        "webProxy.listeners.orthanc.service.type=NodePort", "webProxy.listeners.orthanc.allowedCIDRs={10.0.0.0/8}"
    )
    assert "webProxy.listeners.orthanc.service.nodePort" in message


@pytest.mark.parametrize(
    ("value", "listener"),
    [("xnat.web.service.type", "xnat"), ("orthanc.service.type", "orthanc"), ("monailabel.service.type", "monailabel")],
)
def test_backend_service_exposure_fails(value, listener):
    """Whatever pacs.host is: the app's own port is plain HTTP, and MONAI Label's is unauthenticated."""
    sets = [f"{value}=NodePort"]
    if listener == "monailabel":
        sets += ["monailabel.enabled=true", "monailabel.publicUrl=https://10.0.0.5:30445"]
    assert f"webProxy.listeners.{listener}" in _refused(*sets)


@pytest.mark.parametrize(
    ("old", "named"),
    [
        ("xnat.nginx.service.type=NodePort", "xnat.nginx"),
        ("monailabel.allowedIngressCIDRs={10.0.0.0/8}", "monailabel.allowedIngressCIDRs"),
        ("monailabel.service.allowExternalIngress=true", "monailabel.service.allowExternalIngress"),
        ("monailabel.service.nodePort=30030", "monailabel.service.nodePort"),
    ],
)
def test_old_keys_fail(old, named):
    """A site's values file that still sets them is told where they went, not silently ignored."""
    message = _refused(old)
    assert named in message
    assert "webProxy" in message


# A sender's range on Orthanc's DICOM port, which an exposed orthanc-dicom Service needs.
SENDERS_4242 = (
    "networkPolicies.allowedIngressCIDRsWithPorts[0].cidrs={10.2.0.0/16}",
    "networkPolicies.allowedIngressCIDRsWithPorts[0].port=4242",
)


def test_orthanc_dicom_service():
    docs = _docs("orthanc.dicomService.type=LoadBalancer", *SENDERS_4242)
    dicom = _named(docs, "Service", "orthanc-dicom")
    orthanc = _named(docs, "Service", "orthanc")

    assert dicom is not None
    assert [p["port"] for p in dicom["spec"]["ports"]] == [4242], "DICOM only, never the HTTP API"
    assert dicom["spec"]["externalTrafficPolicy"] == "Local"
    assert orthanc["spec"]["type"] == "ClusterIP"
    assert sorted(p["port"] for p in orthanc["spec"]["ports"]) == [4242, 8042]
    assert _named(_docs(), "Service", "orthanc-dicom") is None, "not rendered by default"


def test_exposed_orthanc_dicom_needs_its_senders_ranges():
    """Orthanc answers C-FIND/C-MOVE to XNAT's AE title from anyone, so 4242 opens only to listed ranges."""
    assert "4242" in _refused("orthanc.dicomService.type=LoadBalancer")


def test_exposed_orthanc_dicom_refuses_every_source():
    message = _refused(
        "orthanc.dicomService.type=LoadBalancer",
        "networkPolicies.allowedIngressCIDRsWithPorts[0].cidrs={0.0.0.0/0}",
        "networkPolicies.allowedIngressCIDRsWithPorts[0].port=4242",
    )

    assert "0.0.0.0/0" in message


def test_orthanc_dicom_node_port_is_fixed():
    assert "orthanc.dicomService.nodePort" in _refused("orthanc.dicomService.type=NodePort", *SENDERS_4242)


def test_pacs_ingress_covers_orthanc():
    """The site's PACS-ingress entries may name Orthanc's DICOM port, so the policy selects that pod too."""
    docs = _docs(*SENDERS_4242)
    policy = _named(docs, "NetworkPolicy", "trust-release-flip-trust-allow-pacs-ingress")
    (expression,) = policy["spec"]["podSelector"]["matchExpressions"]

    assert expression["key"] == "app.kubernetes.io/component"
    assert sorted(expression["values"]) == ["orthanc", "xnat-web"]


def test_monailabel_is_only_behind_the_proxy():
    docs = _docs("monailabel.enabled=true", "monailabel.publicUrl=https://10.0.0.5:30445")

    assert _named(docs, "Service", "monailabel")["spec"]["type"] == "ClusterIP"
    assert _named(docs, "NetworkPolicy", "trust-release-flip-trust-monailabel-ingress") is None


def test_monailabel_public_url_is_the_proxy_address():
    assert "web-proxy" in _refused("monailabel.enabled=true")


def test_monailabel_public_url_is_https():
    """The viewer is https, so it blocks an http MONAI Label as mixed content: refuse it, not lose it."""
    assert "https" in _refused("monailabel.enabled=true", "monailabel.publicUrl=http://10.0.0.5:30030")


@pytest.mark.parametrize(
    "exposure",
    [
        (*EXPOSED_XNAT, "webProxy.listeners.xnat.allowedCIDRs={10.0.0.0/8}"),
        ("orthanc.dicomService.type=LoadBalancer", *SENDERS_4242),
    ],
)
def test_exposure_needs_the_policies_that_scope_it(exposure):
    """The allowed ranges are enforced only by NetworkPolicies, so an exposure without them is open to every source."""
    assert "networkPolicies.enabled" in _refused(*exposure, "networkPolicies.enabled=false")


def test_app_ports_stay_cluster_only_without_web_proxy():
    """Turning web-proxy off does not turn the guard off: the app's own port is still plain HTTP."""
    assert "webProxy.listeners.xnat" in _refused("webProxy.enabled=false", "xnat.web.service.type=NodePort")
