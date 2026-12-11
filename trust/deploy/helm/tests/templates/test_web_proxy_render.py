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

"""web-proxy: one HTTPS listener per trust web UI, each behind a Service of its own (FLIP#2549).

The image (trust/xnat/nginx) writes a listener for each WEB_PROXY_<NAME>_UPSTREAM it is given and
makes the certificate in /etc/nginx/tls unless the site's is there. Skipped without helm.
"""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
TEMPLATE = "templates/web-proxy.yaml"

# MONAI Label on, with what monailabel.yaml requires of it.
MONAILABEL = ("monailabel.enabled=true", "monailabel.publicUrl=https://10.0.0.5:30445")

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(*sets: str) -> list[dict]:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--set", "flClient.kitHostPath=/opt/flip/fl-kit"]
    for item in sets:
        args += ["--set", item]
    rendered = subprocess.run(
        [*args, "--show-only", TEMPLATE], capture_output=True, text=True, check=True, timeout=120
    ).stdout
    return [doc for doc in yaml.safe_load_all(rendered) if doc]


def _of(docs: list[dict], kind: str) -> list[dict]:
    return [d for d in docs if d["kind"] == kind]


def _pod(docs: list[dict]) -> dict:
    (deployment,) = _of(docs, "Deployment")
    return deployment["spec"]["template"]["spec"]


def _env(docs: list[dict]) -> dict[str, str]:
    (container,) = _pod(docs)["containers"]
    return {e["name"]: e.get("value") for e in container.get("env", [])}


def _tls_volume(docs: list[dict]) -> dict:
    pod = _pod(docs)
    (container,) = pod["containers"]
    (mount,) = [m for m in container["volumeMounts"] if m["mountPath"] == "/etc/nginx/tls"]
    return next(v for v in pod["volumes"] if v["name"] == mount["name"])


def test_a_service_per_enabled_listener():
    services = {s["metadata"]["name"]: s for s in _of(_render(), "Service")}

    assert set(services) == {"web-proxy-xnat", "web-proxy-orthanc"}, "MONAI Label is off by default"
    assert {s["spec"]["type"] for s in services.values()} == {"ClusterIP"}, "nothing is exposed by default"
    assert services["web-proxy-xnat"]["spec"]["ports"][0]["targetPort"] == 8443
    assert services["web-proxy-orthanc"]["spec"]["ports"][0]["targetPort"] == 8444


def test_monailabel_gets_its_listener_when_on():
    docs = _render(*MONAILABEL)

    assert "web-proxy-monailabel" in {s["metadata"]["name"] for s in _of(docs, "Service")}
    assert _env(docs)["WEB_PROXY_MONAILABEL_UPSTREAM"] == "monailabel:8030"


def test_each_listener_is_given_its_app():
    env = _env(_render())

    assert env["WEB_PROXY_XNAT_UPSTREAM"] == "xnat-web:8080"
    assert env["WEB_PROXY_ORTHANC_UPSTREAM"] == "orthanc:8042"
    assert "WEB_PROXY_MONAILABEL_UPSTREAM" not in env
    # A static upstream: the apps' Services exist before the pod, unlike Compose's other project.
    assert "WEB_PROXY_RESOLVER" not in env


def test_an_external_pacs_has_no_orthanc_listener():
    docs = _render("orthanc.enabled=false", "orthanc.external.host=pacs.example")

    assert "web-proxy-orthanc" not in {s["metadata"]["name"] for s in _of(docs, "Service")}
    assert "WEB_PROXY_ORTHANC_UPSTREAM" not in _env(docs)


def test_the_image_nginx_conf_is_used():
    """The chart's own plain-HTTP nginx.conf is gone: the image's includes the listeners."""
    docs = _render()
    (container,) = _pod(docs)["containers"]

    assert not _of(docs, "ConfigMap")
    assert all(m["mountPath"] != "/etc/nginx/nginx.conf" for m in container["volumeMounts"])


def test_the_generated_ca_is_kept_on_a_volume_of_its_own():
    """Clinicians install the generated CA: a restart, an upgrade or a rollback must not replace it."""
    docs = _render()
    (pvc,) = _of(docs, "PersistentVolumeClaim")

    assert pvc["metadata"]["name"] == "trust-release-flip-trust-web-proxy-tls"
    assert pvc["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
    assert _tls_volume(docs) == {"name": "tls", "persistentVolumeClaim": {"claimName": pvc["metadata"]["name"]}}
    assert _pod(docs)["securityContext"]["fsGroup"] == 101, "nginx (uid 101) writes the CA on a root-owned disk"


def test_a_new_pod_starts_after_the_old_one_lets_go_of_the_disk():
    """The CA disk is ReadWriteOnce: a rolling update on another node would wait on it forever."""
    (deployment,) = _of(_render(), "Deployment")

    assert deployment["spec"]["strategy"] == {"type": "Recreate"}


def test_a_site_certificate_comes_from_its_secret():
    docs = _render("webProxy.tls.existingSecret=site-web-tls")

    assert not _of(docs, "PersistentVolumeClaim")
    assert _tls_volume(docs)["secret"]["secretName"] == "site-web-tls"  # pragma: allowlist secret


def test_hostnames_reach_the_certificate_script():
    assert _env(_render("webProxy.tls.hostnames={xnat.site.example,10.0.0.5}"))["WEB_TLS_HOSTNAMES"] == (
        "xnat.site.example,10.0.0.5"
    )


def test_an_exposed_listener_keeps_its_node_port_and_the_client_address():
    docs = _render(
        "webProxy.listeners.xnat.service.type=NodePort",
        "webProxy.listeners.xnat.service.nodePort=30443",
        "webProxy.listeners.xnat.allowedCIDRs={10.1.0.0/16}",
    )
    (xnat,) = [s for s in _of(docs, "Service") if s["metadata"]["name"] == "web-proxy-xnat"]

    assert xnat["spec"]["type"] == "NodePort"
    assert xnat["spec"]["ports"][0]["nodePort"] == 30443
    # The NetworkPolicy matches the browser's address, which SNAT would replace with the node's.
    assert xnat["spec"]["externalTrafficPolicy"] == "Local"


def test_the_pod_lands_with_xnat_web():
    """With externalTrafficPolicy: Local the listeners answer on that node: one address for every UI."""
    (term,) = _pod(_render())["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]

    assert term["labelSelector"]["matchLabels"]["app.kubernetes.io/component"] == "xnat-web"


@pytest.mark.parametrize(("sets", "tag"), [((), "stag"), (("xnat.image.pin=v0.19.0",), "v0.19.0")])
def test_the_image_follows_the_xnat_pin(sets, tag):
    (container,) = _pod(_render(*sets))["containers"]

    assert container["image"] == f"ghcr.io/londonaicentre/web-proxy:{tag}"
