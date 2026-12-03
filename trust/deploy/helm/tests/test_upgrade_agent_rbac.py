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

"""The auto-upgrade agent's identity (#1644): what it may do, and that it still covers the chart.

The Role behind this CronJob is a permanent privilege concentration inside a trust namespace, so
three things are pinned rather than left to review:

* **Coverage cannot rot.** The Role enumerates the kinds the chart renders instead of `*`. A new
  template that renders a kind the Role does not list would only fail at 03:00 on a live trust, so
  the render below is compared against the Role's rules on every run.
* **It cannot read Secrets.** The agent gets the trust's API key through a projected volume with an
  `items:` list, which the kubelet mounts without consulting the ServiceAccount. Any `secrets` verb
  in this Role would hand the pod every credential in the namespace, so the absence is asserted, not
  assumed.
* **Two ticks cannot run at once.** Two agents racing for the lease waste an upgrade and the loser
  can misdate which release moved, so `concurrencyPolicy` and `backoffLimit` are pinned too.
"""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[1]

# Rendered kinds -> the (apiGroup, resource) the Role has to grant. Deliberately explicit: a kind
# missing from this map fails the test, so adding a template means deciding what the agent needs.
KIND_TO_RESOURCE = {
    "ConfigMap": ("", "configmaps"),
    "Service": ("", "services"),
    "ServiceAccount": ("", "serviceaccounts"),
    "PersistentVolumeClaim": ("", "persistentvolumeclaims"),
    "ResourceQuota": ("", "resourcequotas"),
    "Pod": ("", "pods"),
    "Deployment": ("apps", "deployments"),
    "StatefulSet": ("apps", "statefulsets"),
    "DaemonSet": ("apps", "daemonsets"),
    "Job": ("batch", "jobs"),
    "CronJob": ("batch", "cronjobs"),
    "NetworkPolicy": ("networking.k8s.io", "networkpolicies"),
    "Role": ("rbac.authorization.k8s.io", "roles"),
    "RoleBinding": ("rbac.authorization.k8s.io", "rolebindings"),
    "HorizontalPodAutoscaler": ("autoscaling", "horizontalpodautoscalers"),
    "PodDisruptionBudget": ("policy", "poddisruptionbudgets"),
}

# Everything an upgrade of a rendered object can need. `get`/`list` included because Helm compares
# the render against what is live before it applies.
WRITE_VERBS = {"get", "list", "create", "update", "patch", "delete"}

# Switching the agent on. XNAT is off in most variants only to keep the render small; the
# `with-xnat` variant below is the one that checks the Role against XNAT's kinds and the kinds of
# the pre-upgrade dump hook that runs beside it (FLIP#2071).
AGENT_ON = ("--set", "autoUpgrade.enabled=true", "--set", "xnat.enabled=false")

# The trust's per-image pins and the kit-derived values differ only in what they enable, so
# rendering each variant is what makes the coverage check mean something.
VARIANTS = [
    ("defaults", [*AGENT_ON]),
    (
        "optional-workloads",
        [
            *AGENT_ON,
            "--set",
            "autoscaling.enabled=true",
            "--set",
            "podDisruptionBudget.enabled=true",
        ],
    ),
    # The agent beside XNAT, which is every production trust: the Role has to cover XNAT's own
    # kinds and those of the xnat-db dump hook the upgrade runs (FLIP#2071).
    ("with-xnat", ["--set", "autoUpgrade.enabled=true", "--set", "xnat.enabled=true"]),
    # FL enrolment (FLIP#1851) adds trust-api's Role on one Secret: the Secret itself must stay out of the
    # render (the agent cannot write one) and that Role must not change between releases.
    ("fl-enrolment", [*AGENT_ON, "--set", "flClient.enrolment.enabled=true"]),
]


def _render(*extra: str, chart: Path = CHART_DIR) -> list[dict]:
    """Render the chart and return its objects. ``--api-versions`` is not needed: no CRDs here."""
    cmd = [
        "helm",
        "template",
        "flip-trust",
        str(chart),
        "--namespace",
        "flip-trust",
        # The chart refuses to render without an FL kit path; the agent tests do not exercise it.
        "--set",
        "flClient.kitHostPath=/opt/flip/fl-kit",
        *extra,
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=CHART_DIR)
    assert out.returncode == 0, f"helm template failed:\n{out.stderr}"
    return [doc for doc in yaml.safe_load_all(out.stdout) if doc]


def _agent(docs: list[dict], kind: str) -> dict:
    found = [
        d
        for d in docs
        if d.get("kind") == kind and str(d.get("metadata", {}).get("name", "")).endswith("-upgrade-agent")
    ]
    assert len(found) == 1, f"expected exactly one {kind} named *-upgrade-agent, got {len(found)}"
    return found[0]


def _role_rules(docs: list[dict]) -> list[dict]:
    return _agent(docs, "Role")["rules"]


def _covers(rules: list[dict], group: str, resource: str) -> bool:
    return any(group in (rule.get("apiGroups") or []) and resource in (rule.get("resources") or []) for rule in rules)


def test_the_agent_is_absent_until_it_is_switched_on():
    names = {str(d.get("metadata", {}).get("name", "")) for d in _render()}
    assert not [n for n in names if n.endswith("-upgrade-agent")], (
        "the agent must render nothing unless autoUpgrade.enabled is set: enabling it hands a "
        "ServiceAccount the ability to rewrite every workload in the namespace"
    )


def test_the_agent_renders_a_service_account_a_role_a_binding_and_a_cronjob():
    docs = _render(*AGENT_ON)
    for kind in ("ServiceAccount", "Role", "RoleBinding", "CronJob"):
        assert _agent(docs, kind)["metadata"]["namespace"] == "flip-trust"


def test_the_role_never_grants_secrets():
    """A `secrets` verb here would let the agent read every credential in the trust's namespace."""
    rendered = str(_agent(_render(*AGENT_ON), "Role"))
    assert "secrets" not in rendered.lower(), (
        "the agent reads its API key from a projected volume, which needs no RBAC; any secrets rule "
        "reopens the exposure #1644 exists to avoid"
    )


def test_the_api_key_arrives_as_a_one_key_projection():
    cronjob = _agent(_render(*AGENT_ON), "CronJob")
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    (volume,) = [v for v in pod["volumes"] if v["name"] == "kit"]
    assert volume["name"] == "kit"
    assert volume["secret"]["items"] == [{"key": "trust-api-key", "path": "trust-api-key"}], (
        "only the trust's API key may be projected; anything else is a credential the pod has no use for"
    )
    assert volume["secret"]["secretName"] == "flip-trust-secrets"  # pragma: allowlist secret


def _kit_secret(*extra: str) -> str:
    cronjob = _agent(_render(*AGENT_ON, *extra), "CronJob")
    (volume,) = [v for v in cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"] if v["name"] == "kit"]
    return volume["secret"]["secretName"]


def _service_secret(docs: list[dict]) -> set[str]:
    """Every Secret name the trust-api Deployment reads an env var from."""
    (deploy,) = [d for d in docs if d.get("kind") == "Deployment" and d["metadata"]["name"].endswith("-trust-api")]
    names = set()
    for container in deploy["spec"]["template"]["spec"]["containers"]:
        for env in container.get("env", []):
            ref = env.get("valueFrom", {}).get("secretKeyRef")
            if ref:
                names.add(ref["name"])
    return names


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param((), id="default existing Secret"),
        pytest.param(("--set", "secrets.existingName=site-kit"), id="site-named existing Secret"),
    ],
)
def test_the_agent_reads_the_same_secret_as_the_trust_services(extra):
    """FLIP#1644: under any release name, the agent mounts the Secret trust-api reads, not a guessed name.

    Rendered with fullname ``site-release`` so ``<fullname>-secrets`` cannot coincide with the default
    ``secrets.existingName`` (it did for the release name ``flip-trust``, which hid a kind-cluster
    failure: the tick pod waited forever on a Secret that did not exist).
    """
    cmd = ("--set", "fullnameOverride=site-release", *extra)
    docs = _render(*AGENT_ON, *cmd)
    assert {_kit_secret(*cmd)} == _service_secret(docs)


def test_a_chart_created_secret_is_refused_with_the_agent():
    """With secrets.create the passwords are release values, stored in the record the agent reads.

    The chart's own Secret would also need `secrets` verbs to upgrade. So the render stops, naming
    the setting, instead of producing an agent that leaks or cannot work.
    """
    cmd = [
        "helm",
        "template",
        "flip-trust",
        str(CHART_DIR),
        "--set",
        "flClient.kitHostPath=/opt/flip/fl-kit",
        "--set",
        "autoUpgrade.enabled=true",
        "--set",
        "secrets.create=true",
        "--set",
        "secrets.data.trust-api-key=x",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=CHART_DIR)
    assert out.returncode != 0
    assert "secrets.create=false" in out.stderr


def test_a_chart_created_secret_still_renders_without_the_agent():
    docs = _render("--set", "secrets.create=true", "--set", "secrets.data.trust-api-key=x")
    assert any(d.get("kind") == "Secret" for d in docs)


def test_the_agent_finishes_inside_the_job_deadline():
    """The agent's budget is under activeDeadlineSeconds, so it reports FAILED before it is killed."""
    spec = _agent(_render(*AGENT_ON), "CronJob")["spec"]["jobTemplate"]["spec"]
    deadline = spec["activeDeadlineSeconds"]
    pod = spec["template"]["spec"]
    args = pod["containers"][0]["args"]
    budget = int(args[args.index("--budget-seconds") + 1])
    assert budget == deadline - 300
    # SIGTERM on the deadline is the backstop: the grace period has to cover the report's retries.
    assert pod["terminationGracePeriodSeconds"] >= 120


def test_a_deadline_too_short_for_the_report_is_refused():
    cmd = [
        "helm",
        "template",
        "flip-trust",
        str(CHART_DIR),
        "--set",
        "flClient.kitHostPath=/opt/flip/fl-kit",
        *AGENT_ON,
        "--set",
        "autoUpgrade.activeDeadlineSeconds=600",
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=CHART_DIR)
    assert out.returncode != 0
    assert "activeDeadlineSeconds" in out.stderr


def _channel_arg(*extra: str) -> str:
    args = _agent(_render(*AGENT_ON, *extra), "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    args = args["containers"][0]["args"]
    return args[args.index("--channel") + 1]


def test_the_channel_is_stable_unless_the_trust_opts_into_staging():
    """Only a trust that opts in takes staging candidates (FLIP#2173); the schema refuses anything else."""
    assert _channel_arg() == "stable"
    assert _channel_arg("--set", "autoUpgrade.channel=staging") == "staging"
    out = _render_result(*AGENT_ON, "--set", "autoUpgrade.channel=nightly")
    assert out.returncode != 0
    assert "channel" in out.stderr


def test_kit_secret_name_overrides_the_default():
    assert _kit_secret("--set", "autoUpgrade.kitSecretName=agent-only") == "agent-only"  # pragma: allowlist secret


@pytest.mark.parametrize(("variant", "extra"), VARIANTS)
def test_the_role_covers_every_kind_the_chart_renders(variant, extra):
    """The rot guard: a template that renders a kind the Role lacks fails here, not on a live trust."""
    docs = _render(*extra)
    rules = _role_rules(docs)
    missing = []
    for doc in docs:
        kind = doc.get("kind")
        if kind == "Secret":
            pytest.fail(
                "the chart renders a Secret, and this Role has no secrets verbs by design — the "
                "agent cannot upgrade a release that creates its own Secret (set secrets.create=false)"
            )
        if kind not in KIND_TO_RESOURCE:
            pytest.fail(f"{variant}: {kind} is not in KIND_TO_RESOURCE — decide what the agent needs for it")
        group, resource = KIND_TO_RESOURCE[kind]
        if not _covers(rules, group, resource):
            missing.append(f"{kind} ({group or 'core'}/{resource})")
    assert not missing, f"{variant}: the Role does not cover {', '.join(sorted(set(missing)))}"


def test_the_role_grants_the_verbs_an_upgrade_needs():
    rules = _role_rules(_render(*AGENT_ON))
    for rule in rules:
        verbs = set(rule["verbs"])
        if "pods" in rule["resources"]:
            assert verbs == {"get", "list"}, "pod access is read-only: the agent never creates one"
        else:
            assert WRITE_VERBS <= verbs, f"{rule['resources']} is missing {sorted(WRITE_VERBS - verbs)}"


def test_a_tick_cannot_overlap_the_next_one():
    spec = _agent(_render(*AGENT_ON), "CronJob")["spec"]
    assert spec["concurrencyPolicy"] == "Forbid"
    assert spec["jobTemplate"]["spec"]["backoffLimit"] == 0, (
        "a retry inside the same hour re-runs an hour-old decision; the hub's lease is then the only "
        "thing standing between two upgrades"
    )


def test_the_tick_deadline_is_under_the_hubs_lease():
    """The hub's lease is 2h. A tick that outlives it would die holding it, and the release would
    only be re-attempted after expiry."""
    spec = _agent(_render(*AGENT_ON), "CronJob")["spec"]["jobTemplate"]["spec"]
    assert 0 < spec["activeDeadlineSeconds"] < 2 * 60 * 60


def test_the_agent_runs_against_the_published_chart():
    cronjob = _agent(_render(*AGENT_ON), "CronJob")
    container = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    args = container["args"]
    # The agent is cluster-only, so it takes no mode switch; an old --mode would make argparse exit 2.
    assert "--mode" not in args
    for flag in ("--namespace", "--release", "--kit-name", "--hub", "--budget-seconds"):
        assert flag in args, flag
    assert "--chart-repository" in args
    assert args[args.index("--chart-repository") + 1].startswith("oci://")
    env = {e["name"]: e["value"] for e in container["env"]}
    assert env["HELM_DRIVER"] == "configmap", (
        "the agent and the deploy side must agree on the driver, or the release is invisible to it"
    )
    assert env["CENTRAL_HUB_API_URL"] == ""


def test_the_rendered_args_are_what_the_agent_accepts():
    """Run the agent's own argument parser on the CronJob's args: a renamed or removed flag exits 2 at 03:00."""
    agent = _agent_module()
    cronjob = _agent(_render(*AGENT_ON), "CronJob")
    args = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"]
    with mock.patch.object(agent, "tick", return_value=0) as tick, mock.patch.object(agent.signal, "signal"):
        assert agent.main([str(a) for a in args]) == 0
    cluster, dry_run = tick.call_args.args
    assert cluster.chart_repository.startswith("oci://")
    assert cluster.channel == "stable"
    assert dry_run is False
    agent.set_budget(None)


def test_the_agent_sheds_every_capability_it_does_not_need():
    pod = _agent(_render(*AGENT_ON), "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert pod["securityContext"]["runAsNonRoot"] is True


def test_the_agent_user_can_read_its_projected_key():
    """FLIP#1644: found on kind. The kubelet writes the key root-owned; at 0400 with no fsGroup the
    agent (uid 65534) got EACCES on every tick. fsGroup must hand the file to the pod's group, the
    mode must grant that group read, and nobody else."""
    pod = _agent(_render(*AGENT_ON), "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    ctx = pod["securityContext"]
    (volume,) = [v for v in pod["volumes"] if v["name"] == "kit"]
    mode = volume["secret"]["defaultMode"]
    assert ctx["runAsUser"] != 0
    assert ctx.get("fsGroup") == ctx.get("runAsGroup") == 65534
    assert mode & 0o040, f"group cannot read the key (mode {mode:o})"
    assert not mode & 0o007, f"others can read the key (mode {mode:o})"


def test_the_agent_reads_health_from_the_trust_api_service():
    """FLIP#1644: the pod's loopback has no trust-api; the URL must name the Service the chart renders."""
    docs = _render(*AGENT_ON, "--set", "trustApi.service.port=8123")
    pod = _agent(docs, "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
    services = [d for d in docs if d.get("kind") == "Service" and d["metadata"]["name"] == "trust-api"]
    assert len(services) == 1, "the URL below names a Service called trust-api"
    port = services[0]["spec"]["ports"][0]["port"]
    assert env["TRUST_API_URL"] == f"http://trust-api.flip-trust.svc:{port}"
    assert port == 8123


def test_a_read_only_root_still_gets_a_writable_tmp_and_helm_home():
    """FLIP#1644, found on kind: with readOnlyRootFilesystem and no /tmp volume the upgrade died with
    "No usable temporary directory" after claiming the lease. Every path helm and tempfile write to
    must sit on a pod-scoped emptyDir."""
    pod = _agent(_render(*AGENT_ON), "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert "emptyDir" in volumes[mounts["/tmp"]], "/tmp must be a pod-scoped emptyDir"
    env = {e["name"]: e.get("value") for e in container["env"]}
    for var in ("HOME", "HELM_CACHE_HOME", "HELM_CONFIG_HOME", "HELM_DATA_HOME"):
        assert env.get(var, "").startswith("/tmp"), f"{var} must be under the writable /tmp"


def _render_result(*extra: str) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "flip-trust", str(CHART_DIR), "--namespace", "flip-trust"]
    cmd += ["--set", "flClient.kitHostPath=/opt/flip/fl-kit", *extra]
    return subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=CHART_DIR)


def test_the_agent_runs_on_a_trust_that_runs_xnat():
    """FLIP#2071: the agent runs xnat-init, and the chart dumps xnat-db before a major change, so
    an XNAT trust — which is every production trust — is upgraded like any other."""
    assert _render_result("--set", "autoUpgrade.enabled=true", "--set", "xnat.enabled=true").returncode == 0
    docs = _render("--set", "autoUpgrade.enabled=true", "--set", "xnat.enabled=true")
    names = {str(d["metadata"]["name"]) for d in docs}
    assert any(n.endswith("-upgrade-agent") for n in names)
    assert any(n.endswith("-xnat-web") for n in names)
    assert any(n.endswith("-xnat-db-migrate") for n in names), "the dump hook renders beside the agent"


def test_xnat_alone_and_the_agent_without_xnat_still_render():
    assert _render_result("--set", "xnat.enabled=true").returncode == 0
    assert _render_result(*AGENT_ON).returncode == 0


# The job-pod launcher's Role holds rules the agent never will (secrets), so it is in the mix.
RBAC_VARIANTS = [*VARIANTS, ("job-pods", [*AGENT_ON, "--set", "flClient.nvflare.jobPods.enabled=true"])]


def _rbac(docs: list[dict]) -> dict[tuple[str, str], dict]:
    return {(d["kind"], d["metadata"]["name"]): d for d in docs if d.get("kind") in ("Role", "RoleBinding")}


def _release_chart(tmp_path: Path, version: str) -> Path:
    """A copy of the chart packaged as another release: only Chart.yaml's version and appVersion differ."""
    chart = tmp_path / version / "flip-trust"
    shutil.copytree(CHART_DIR, chart, ignore=shutil.ignore_patterns("tests", "charts"))
    meta = yaml.safe_load((chart / "Chart.yaml").read_text())
    meta.update(version=version, appVersion=f"v{version}")
    (chart / "Chart.yaml").write_text(yaml.safe_dump(meta))
    return chart


@pytest.mark.parametrize(("variant", "extra"), RBAC_VARIANTS)
def test_rbac_does_not_change_between_releases(variant, extra, tmp_path):
    """Kubernetes lets only a holder of a Role's rules write it, so an upgrade must leave it untouched (FLIP#2185).

    Two releases of the chart render every Role and RoleBinding the same, labels and annotations included.
    """
    old, new = (
        _rbac(_render(*extra, "--set", f"global.image.tag=v{v}", chart=_release_chart(tmp_path, v)))
        for v in ("0.16.2", "0.17.0")
    )
    assert old == new, variant


def _agent_module():
    spec = importlib.util.spec_from_file_location(
        "trust_upgrade_agent", CHART_DIR.parents[2] / "scripts" / "trust_upgrade_agent.py"
    )
    agent = importlib.util.module_from_spec(spec)
    # dataclasses resolves annotations through sys.modules, so the module has to be registered first.
    with mock.patch.dict(sys.modules, {"trust_upgrade_agent": agent}):
        spec.loader.exec_module(agent)
    return agent


def _as_live(doc: dict) -> dict:
    """The object as the API server returns it after Helm created it."""
    meta = {
        **doc["metadata"],
        "uid": "u",
        "resourceVersion": "1",
        "annotations": {
            **(doc["metadata"].get("annotations") or {}),
            "meta.helm.sh/release-name": "flip-trust",
            "meta.helm.sh/release-namespace": "flip-trust",
        },
    }
    return {**doc, "metadata": meta}


@pytest.mark.parametrize(("variant", "extra"), RBAC_VARIANTS)
def test_the_agent_sees_no_rbac_change_between_releases(variant, extra, tmp_path):
    """The agent's own check on the real chart: two releases, a live cluster on the first, nothing to write."""
    agent = _agent_module()

    def manifest(version):
        docs = _render(*extra, "--set", f"global.image.tag=v{version}", chart=_release_chart(tmp_path, version))
        return [d for d in docs if "helm.sh/hook" not in (d["metadata"].get("annotations") or {})]

    deployed, target = manifest("0.16.2"), manifest("0.17.0")
    live = [_as_live(d) for d in deployed if d["kind"] in ("Role", "RoleBinding")]
    assert agent.rbac_change(deployed, target, live) == [], variant
    # The one move every trust makes by hand: from a release whose RBAC labels carried versions.
    versioned = [
        {**d, "metadata": {**d["metadata"], "labels": {**d["metadata"]["labels"], "helm.sh/chart": "x"}}} for d in live
    ]
    assert len(agent.rbac_change(versioned, target, versioned)) == len(live), variant


def _holds(rules: list[dict], group: str, resource: str, verb: str) -> bool:
    return any(
        group in (r.get("apiGroups") or []) and resource in (r.get("resources") or []) and verb in r.get("verbs", [])
        for r in rules
    )


@pytest.mark.parametrize(("variant", "extra"), RBAC_VARIANTS)
def test_the_agent_holds_every_rule_of_a_hook_role(variant, extra):
    """Helm recreates a hook's Role on every upgrade, which Kubernetes allows only to a holder of its rules."""
    docs = _render(*extra)
    agent = _role_rules(docs)
    for (kind, name), doc in _rbac(docs).items():
        if kind != "Role" or "helm.sh/hook" not in (doc["metadata"].get("annotations") or {}):
            continue
        for rule in doc["rules"]:
            for group in rule.get("apiGroups") or []:
                for resource in rule.get("resources") or []:
                    for verb in rule["verbs"]:
                        assert _holds(agent, group, resource, verb), f"{variant}: {name} needs {verb} {resource}"
