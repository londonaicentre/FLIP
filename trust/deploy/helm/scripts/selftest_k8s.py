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
"""Self-test of a deployed flip-trust release (FLIP#1390): `make -C trust/deploy/helm selftest`.

The Kubernetes form of the node checks every trust shape runs (trust/deploy/scripts/node_checks.py, whose
`ROWS` lists them): services ready, the FL kit, the three APIs, OMOP and Orthanc, a real C-STORE into XNAT
(smoke-cstore.sh), a dcm2niix conversion, the FL client, the hub heartbeat, the two egress rows, and drift. A
row that needs sample data the release does not load is skipped, saying why. Without `--hub` it needs no hub:
the heartbeat row is skipped, and an unreachable hub or FL server is not a failure. It runs from the operator's
machine through kubectl, as `status` and `smoke-cstore` do, and writes the report every trust check writes.

The checks run in pods the release already has, so the self-test adds no RBAC and no NetworkPolicy exception to
the trust. Drift alone is read from outside, with the operator's own helm and kubectl (`kubectl diff`). Unless
Orthanc is empty it sends one study to XNAT, which stays in the prearchive, and the conversion check starts one
dcm2niix Job, the same way a cohort pull does, in a throwaway XNAT project it deletes afterwards.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR.parents[1] / "scripts"))

import gpu_driver  # noqa: E402 — whether this machine's NVIDIA driver answers (FLIP#2309)
import node_checks  # noqa: E402 — the checks themselves, shared with the Compose node (FLIP#1449)
import trust_checks  # noqa: E402 — the result type and report every trust check shares
from store_senders import store_senders  # noqa: E402 — pacs.storeSenders, read as the smoke-cstore target reads it
from trust_checks import Check, failed, passed  # noqa: E402


class Cluster(node_checks.Node, Protocol):
    """A node that is a Helm release: the shared checks' Node, plus the workloads its readiness is read from."""

    def workloads(self) -> list[dict]: ...
    def manifest(self) -> str: ...
    def manifest_diff(self, manifest: str) -> tuple[int, str]: ...
    def manifest_objects(self, manifest: str) -> list[dict] | None: ...
    def manifest_documents(self, manifest: str) -> list[dict]: ...


def _is_ready(pod: dict) -> bool:
    conditions = pod.get("status", {}).get("conditions", [])
    return any(c.get("type") == "Ready" and c.get("status") == "True" for c in conditions)


class KubectlCluster:
    """A release in a namespace, reached through kubectl (and helm for its values)."""

    def __init__(self, namespace: str, release: str, context: str | None) -> None:
        self.namespace = namespace
        self.release = release
        self.kubectl = ["kubectl", *(["--context", context] if context else []), "-n", namespace]
        self.helm = ["helm", *(["--kube-context", context] if context else []), "-n", namespace]
        self.values_error = ""  # helm's own words when values() could not read the release

    def _run(self, args: list[str], stdin: str | None = None, timeout: int = 120) -> tuple[bool, str]:
        try:
            result = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            # kubectl or helm is missing, unreachable or hung: the check could not run, which is not a failed node.
            raise RuntimeError(f"`{args[0]}` did not run: {e}") from e
        return result.returncode == 0, (result.stdout if result.returncode == 0 else result.stderr).strip()

    def _json(self, args: list[str]) -> dict | None:
        ok, out = self._run(args)
        if not ok:
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return None

    def values(self) -> dict | None:
        ok, out = self._run([*self.helm, "get", "values", self.release, "--all", "-o", "json"])
        if not ok:
            self.values_error = out
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            self.values_error = "helm get values did not print JSON"
            return None

    def workloads(self) -> list[dict]:
        found = self._json(
            [
                *self.kubectl,
                "get",
                "deploy,statefulset,daemonset",
                "-l",
                f"app.kubernetes.io/instance={self.release}",
                "-o",
                "json",
            ]
        )
        return (found or {}).get("items", [])

    def pod(self, component: str) -> str | None:
        found = self._json(
            [
                *self.kubectl,
                "get",
                "pods",
                "-l",
                f"app.kubernetes.io/instance={self.release},app.kubernetes.io/component={component}",
                "--field-selector=status.phase=Running",
                "-o",
                "json",
            ]
        )
        # A terminating pod still reports Running; never test the revision being replaced.
        items = [i for i in (found or {}).get("items", []) if not i["metadata"].get("deletionTimestamp")]
        ready = [i for i in items if _is_ready(i)]
        return (ready or items)[0]["metadata"]["name"] if items else None

    def _pod_json(self, pod: str) -> dict:
        return self._json([*self.kubectl, "get", "pod", pod, "-o", "json"]) or {}

    def container_port(self, pod: str) -> int | None:
        ports = self._pod_json(pod).get("spec", {}).get("containers", [{}])[0].get("ports", [])
        return ports[0].get("containerPort") if ports else None

    def container_state(self, pod: str) -> tuple[bool, int]:
        statuses = self._pod_json(pod).get("status", {}).get("containerStatuses", [])
        if not statuses:
            return False, -1
        return "running" in statuses[0].get("state", {}), int(statuses[0].get("restartCount", 0))

    def mounts(self, pod: str, container: str) -> list[dict]:
        containers = self._pod_json(pod).get("spec", {}).get("containers", [])
        return next((c.get("volumeMounts", []) for c in containers if c.get("name") == container), [])

    def orthanc_credentials(self) -> str | None:
        """user:password of the first Orthanc user, from the Secret its Deployment reads."""
        deploys = self._json(
            [
                *self.kubectl,
                "get",
                "deploy",
                "-l",
                f"app.kubernetes.io/instance={self.release},app.kubernetes.io/component=orthanc",
                "-o",
                "json",
            ]
        )
        for deploy in (deploys or {}).get("items", []):
            for env in deploy["spec"]["template"]["spec"]["containers"][0].get("env", []):
                ref = env.get("valueFrom", {}).get("secretKeyRef")
                if env.get("name") == "ORTHANC__REGISTERED_USERS" and ref:
                    secret = self._json([*self.kubectl, "get", "secret", ref["name"], "-o", "json"]) or {}
                    raw = secret.get("data", {}).get(ref["key"])
                    if not raw:
                        return None
                    users = json.loads(base64.b64decode(raw))
                    return next((f"{user}:{password}" for user, password in users.items()), None)
        return None

    def manifest(self) -> str:
        """The manifest Helm deployed (hooks excluded); raises when there is none to compare with."""
        ok, manifest = self._run([*self.helm, "get", "manifest", self.release])
        if not ok or not manifest.strip():
            raise RuntimeError(f"helm get manifest: {manifest[:200] or 'empty'}")
        return manifest

    def manifest_objects(self, manifest: str) -> list[dict] | None:
        """The release's objects as the cluster holds them, with who owns each field; None when they cannot be read."""
        # An object deleted by hand is not an unreadable release: kubectl diff names it as one to create.
        ok, out = self._run(
            [*self.kubectl, "get", "-f", "-", "-o", "json", "--show-managed-fields", "--ignore-not-found"],
            stdin=manifest,
        )
        try:
            found = json.loads(out) if ok else None
        except json.JSONDecodeError:
            return None
        return None if found is None else found.get("items", [found])

    def manifest_documents(self, manifest: str) -> list[dict]:
        """The manifest's objects as JSON, converted by kubectl with a client-side dry run that sends nothing.

        `create`, not `apply`: a client-side apply prints the manifest merged onto the live object, which would
        count every field added by hand as declared.
        """
        ok, out = self._run([*self.kubectl, "create", "--dry-run=client", "-o", "json", "-f", "-"], stdin=manifest)
        if not ok:
            raise RuntimeError(f"kubectl could not read the release's manifest: {out[:200]}")
        documents, decoder, at = [], json.JSONDecoder(), 0
        while at < len(out):  # one List, or one JSON object per manifest object
            found, end = decoder.raw_decode(out, at)
            documents += found["items"] if found.get("kind") == "List" else [found]
            at = len(out) - len(out[end:].lstrip())
        return documents

    def manifest_diff(self, manifest: str) -> tuple[int, str]:
        """`kubectl diff` of the release's own manifest against the cluster: (exit code, output).

        0 nothing differs, 1 something does, anything else the comparison did not run. A server-side dry run: it
        asks the API server what applying the manifest would change, and changes nothing. The diff program is
        pinned, whatever the operator's KUBECTL_EXTERNAL_DIFF, because DIFFED reads its header lines.
        """
        try:
            result = subprocess.run(
                [*self.kubectl, "diff", "-f", "-"],
                input=manifest,
                capture_output=True,
                text=True,
                timeout=300,
                env={**os.environ, "KUBECTL_EXTERNAL_DIFF": "diff -u -N"},
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return 2, str(e)
        return result.returncode, result.stdout if result.returncode == 1 else result.stderr

    def exec(self, pod: str, script: str, stdin: str | None = None) -> tuple[bool, str]:
        return self._run(
            [*self.kubectl, "exec", *(["-i"] if stdin is not None else []), pod, "--", "sh", "-c", script], stdin=stdin
        )

    def addresses(self, pod: str) -> list[str]:
        address = self._pod_json(pod).get("status", {}).get("podIP")
        return [address] if address else []

    def image(self, pod: str) -> str:
        return self._pod_json(pod).get("spec", {}).get("containers", [{}])[0].get("image", "")

    def logs(self, pod: str, lines: int) -> str:
        return self._run([*self.kubectl, "logs", f"--tail={lines}", pod])[1]


# ── the checks ──────────────────────────────────────────────────────────────────────


def rollout_gap(item: dict) -> str | None:
    """Why a workload has not finished rolling out, or None (the conditions `kubectl rollout status` waits for).

    Ready replicas alone are not enough: during an upgrade of a one-replica Deployment the old pod
    stays Ready while the new one crash-loops, so the count is met by the revision being replaced.
    """
    spec, status = item.get("spec", {}), item.get("status", {})
    if status.get("observedGeneration", 0) < item["metadata"].get("generation", 0):
        return "spec not yet observed"
    if item["kind"] == "DaemonSet":
        want = status.get("desiredNumberScheduled", 0)
        updated, ready = status.get("updatedNumberScheduled", 0), status.get("numberReady", 0)
    else:
        want = spec.get("replicas", 1)
        updated, ready = status.get("updatedReplicas", 0), status.get("readyReplicas", 0)
        if status.get("replicas", 0) > updated:
            return f"{status['replicas'] - updated} old replica(s) still running"
        if item["kind"] == "StatefulSet" and status.get("currentRevision") != status.get("updateRevision"):
            return "update revision not yet current"
    if updated < want:
        return f"{updated}/{want} updated"
    if ready < want:
        return f"{ready}/{want} ready"
    return None


def check_release_ready(cluster: Cluster) -> Check:
    """Every Deployment, StatefulSet and DaemonSet of the release has rolled out and is ready."""
    items = cluster.workloads()
    if not items:
        return failed("services ready", "the release has no workloads in this namespace")
    short = [f"{item['metadata']['name']} {gap}" for item in items if (gap := rollout_gap(item))]
    if short:
        return failed("services ready", "not ready: " + ", ".join(short))
    return passed("services ready", f"{len(items)} workloads ready")


DIFFED = re.compile(r"^diff -u.* \S*/LIVE-[^/]+/(\S+)", re.M)


# Field managers whose writes are not a change to what was deployed:
#   helm                      what was deployed
#   kube-controller-manager,  the cluster's own bookkeeping, such as the volume a claim was bound to. k3s runs its
#   kube-scheduler, kubelet,  controllers in one process and writes as `k3s` (seen on a k3s trust: every
#   k3s                       PersistentVolumeClaim's spec.volumeName)
#   kubectl-rollout           `kubectl rollout restart`, which only stamps a restartedAt annotation
OWN_MANAGERS = ("helm", "kube-controller-manager", "kube-scheduler", "kubelet", "k3s", "kubectl-rollout")


def _fields(tree: dict, path: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """Every field a managedFields entry names, as paths: its fieldsV1 tree flattened."""
    found = set()
    for key, below in tree.items():
        found |= _fields(below, (*path, key)) if below else {(*path, key)}
    return found


def _readable(path: tuple[str, ...]) -> str:
    """A field path as a person would write it: spec.template.spec.containers[trust-api].env[NAME]."""
    text = ""
    for key in path:
        if key.startswith("f:"):
            text += f".{key[2:]}"
        elif key.startswith("k:"):  # the API server writes these as a JSON object of the item's key fields
            text += f"[{next(iter(json.loads(key[2:]).values()))}]"
    return text.lstrip(".")


def _in_manifest(document: dict, path: tuple[str, ...]) -> bool:
    """Whether the manifest's own object sets the field a managedFields path names (``f:`` a key, ``k:`` a list
    item by its key fields, ``v:`` a list value)."""
    node: object = document
    for key in path:
        if key == ".":
            return True
        if key.startswith("f:") and isinstance(node, dict) and key[2:] in node:
            node = node[key[2:]]
        elif key.startswith("k:") and isinstance(node, list):
            want = json.loads(key[2:])
            node = next((i for i in node if isinstance(i, dict) and all(i.get(k) == v for k, v in want.items())), None)
            if node is None:
                return False
        elif key.startswith("v:") and isinstance(node, list):
            return json.loads(key[2:]) in node
        else:
            return False
    return True


def changed_by_hand(objects: list[dict], documents: list[dict]) -> list[str]:
    """Objects holding a field that the manifest does not set, from the API server's own record of who wrote what.

    `kubectl diff` shows what applying the manifest would change, so it misses what was only added (a new
    environment variable, say): applying the manifest would leave that in place. Kubernetes records who wrote each
    field (managedFields), which catches additions too. A field someone set by hand that the manifest also sets is
    not an addition, whoever owns it now (a `kubectl rollout undo` takes the fields it restores from Helm): if the
    two values differed, `kubectl diff` would say so.

    Not counted: status (the cluster writes it); labels and annotations (hand-added ones are deliberately left
    alone, and a changed chart label is `kubectl diff`'s to report); and a Secret's data, whose kit keys
    `patch-kit-secrets` writes with `kubectl patch` by design, taking them over from Helm for good on Helm 3.
    """
    declared = {(d.get("kind"), d.get("metadata", {}).get("name")): d for d in documents}
    found = []
    for item in objects:
        document = declared.get((item.get("kind"), item.get("metadata", {}).get("name")), {})
        managed = item.get("metadata", {}).get("managedFields")
        if not managed:
            raise RuntimeError(f"the cluster returned no field ownership for {item.get('kind')}: nothing was compared")
        secret = item.get("kind") == "Secret"
        ours = set().union(*(_fields(e.get("fieldsV1", {})) for e in managed if _own(e)))
        for entry in managed:
            added = sorted(
                path
                for path in _fields(entry.get("fieldsV1", {})) - ours
                # "." marks a list item as present; the fields under it say what was set.
                if path[0] not in ("f:status", "f:metadata")
                and path[-1] != "."
                and not (secret and path[0] == "f:data")
                and not _in_manifest(document, path)
            )
            if added and not _own(entry):
                more = f" and {len(added) - 1} more" if len(added) > 1 else ""
                found.append(
                    f"{item.get('kind')} {item['metadata'].get('name')}: {_readable(added[0])}{more} set by "
                    f"{entry.get('manager')} on {entry.get('time', 'an unrecorded date')}, not by Helm"
                )
    return found


def _own(entry: dict) -> bool:
    return entry.get("manager", "").startswith(OWN_MANAGERS)


# What a pass of the drift row does not show here (changed_by_hand says why).
DRIFT_LIMITS = (
    "Drift was compared for the objects of the Helm release. Labels and annotations added by hand, a Secret's data, "
    "and objects outside the release (job pods, anything created by hand) were not compared.",
    node_checks.DRIFT_BELOW_THE_NODE,
)


def check_drift(cluster: Cluster) -> Check:
    """Every object of the release still matches the manifest Helm deployed (FLIP#2078).

    Names the objects that differ and never prints the difference: it can hold a Secret's content. Unlike the other
    checks this one does not run in a pod: it reads the release through the operator's own kubectl and helm, and
    `kubectl diff` needs the right to dry-run a patch of each object.
    """
    manifest = cluster.manifest()
    objects = cluster.manifest_objects(manifest)
    if objects is None:
        raise RuntimeError("could not read the release's objects from the cluster")
    code, out = cluster.manifest_diff(manifest)
    if code not in (0, 1):
        raise RuntimeError(f"kubectl diff did not run: {out.strip()[:200]}")
    differing = []
    for path in DIFFED.findall(out) if code == 1 else []:
        parts = path.split(".")  # <group>.<version>.<Kind>.<namespace>.<name>, the group absent for core kinds
        kind = next((i for i, part in enumerate(parts) if part[:1].isupper()), 0)
        differing.append(f"{parts[kind]} {'.'.join(parts[kind + 2 :])} differs from the release's manifest")
    if code == 1 and not differing:
        # Never the output itself: it is the difference, and can hold a Secret's content.
        raise RuntimeError("kubectl diff reported a difference, but named no object this check could read")
    return node_checks.drift(
        differing + changed_by_hand(objects, cluster.manifest_documents(manifest)),
        f"all {len(objects)} objects of the release match its Helm manifest, and nothing but Helm and the "
        "cluster's own controllers has set a field it does not declare",
    )


def run_smoke(namespace: str, release: str, context: str | None) -> tuple[int, str, str]:
    """smoke-cstore.sh's exit code and output; a smoke that cannot start or overruns is a failure, not a crash."""
    env = {**os.environ, "NAMESPACE": namespace, "RELEASE_NAME": release, "KUBE_CONTEXT": context or ""}
    try:
        result = subprocess.run(
            ["bash", str(SCRIPTS_DIR / "smoke-cstore.sh")], env=env, capture_output=True, text=True, timeout=600
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)
    return result.returncode, result.stdout, result.stderr


# ── the report ──────────────────────────────────────────────────────────────────────


def write_report(
    checks: list[Check], out: Path, backend: str, started: str, finished: str, stamp: str, **identity: object
) -> None:
    """Write the JSON, markdown and HTML report, in the shape every trust check shares."""
    path = trust_checks.write_report(
        checks,
        out,
        stem=f"selftest-k8s-{backend}-{stamp}",
        latest=f"latest-k8s-{backend}",
        title=f"Kubernetes trust self-test: {backend}",
        started=started,
        finished=finished,
        shape="kubernetes",
        backend=backend,
        **identity,
    )
    print(f"Report: {path}")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def missing_sample_data(values: dict) -> tuple[str, str]:
    """Why OMOP, and why Orthanc, hold no sample data for the checks that need it: empty when the release seeds it.

    A real trust turns the seed off (trustData.seed.enabled, from the kit's TRUST_DATA_SEED, FLIP#1687), and the
    chart seeds Orthanc only with trustData.seed.orthanc, which is off by default.
    """
    seed = values.get("trustData", {}).get("seed", {})
    if not seed.get("enabled", True):
        reason = "trustData.seed.enabled=false, so the release holds no sample data"
        return reason, reason
    if values.get("dataAccessApi", {}).get("omop", {}).get("backend") == "snowflake":
        omop = "dataAccessApi.omop.backend=snowflake: OMOP is in the site's Snowflake, so the release has no omop-db"
    elif not values.get("omopDb", {}).get("enabled", True):
        omop = "omopDb.enabled=false: OMOP is in an external PostgreSQL, so the release has no omop-db"
    else:
        omop = "" if seed.get("omop", True) else "trustData.seed.omop=false, so OMOP holds no sample data"
    orthanc = "" if seed.get("orthanc", False) else "trustData.seed.orthanc=false, so Orthanc holds no sample studies"
    return omop, orthanc


def run_checks(
    cluster: Cluster,
    values: dict,
    smoke: Callable[[], tuple[int, str, str]],
    conversion_timeout: int,
    fl_settle_seconds: int,
    hub: bool = False,
    api_server: str | None = None,
) -> list[Check]:
    """The shared node checks against this release; a check with no data to work on is skipped.

    ``api_server`` is the kubeconfig's API server: the GPU row asks this machine's driver only when that is a loopback
    address or local socket (k3s's own kubeconfig, on the node) and the release asks for a GPU."""
    no_omop, no_orthanc = missing_sample_data(values)
    senders = store_senders(values)
    if not values.get("trustData", {}).get("seed", {}).get("enabled", True):
        # As TRUST_DATA_SEED=false on Compose: Orthanc holds the site's own studies, and none is sent anywhere.
        no_study = "trustData.seed.enabled=false: the release holds the site's own data, so no study is sent"
    elif senders:
        # The whitelist refuses a store from the trust's own Orthanc (FLIP#1143): working as configured.
        no_study = f"XNAT's sender whitelist is on (pacs.storeSenders: {senders}), and this check stores from Orthanc"
    else:
        no_study = ""
    if gpu_driver.helm_wants_gpu(values):
        no_gpu = gpu_driver.not_here(api_server)
    else:
        no_gpu = "the release asks for no GPU (not for the FL client, NVFLARE job pods or MONAI Label)"
    return node_checks.run_checks(
        cluster,
        backend=values.get("flBackend", "nvflare"),
        fl_enabled=values.get("flClient", {}).get("enabled", True),
        ready=lambda: check_release_ready(cluster),
        smoke=smoke,
        no_omop=no_omop,
        no_orthanc=no_orthanc,
        no_study=no_study,
        no_gpu=no_gpu,
        no_hub="" if hub else "not asked for: --hub checks the hub rows (heartbeat, endpoints, clock)",
        find_drift=lambda: check_drift(cluster),
        conversion_timeout=conversion_timeout,
        fl_settle_seconds=fl_settle_seconds,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--namespace", default="flip-trust")
    parser.add_argument("--release", default="trust-release")
    parser.add_argument("--context", default=None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fl-settle-seconds", type=int, default=45)
    parser.add_argument("--hub", action="store_true", help="also check trust-api's heartbeat to the hub")
    # A first conversion on a node pulls the dcm2niix image before it can start.
    parser.add_argument("--conversion-timeout", type=int, default=600)
    args = parser.parse_args(argv)

    cluster = KubectlCluster(args.namespace, args.release, args.context)
    try:
        values = cluster.values()
    except RuntimeError as error:
        print(f"❌ {error}", file=sys.stderr)
        return 2
    if values is None:
        why = cluster.values_error or "helm get values printed no values"
        print(f"❌ cannot read release {args.release} in {args.namespace}: {why}", file=sys.stderr)
        return 2
    backend = values.get("flBackend", "nvflare")

    started, stamp = now(), datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(f"== Kubernetes self-test ({backend}) of {args.release} in {args.namespace}, started {started}")
    checks = run_checks(
        cluster,
        values,
        lambda: run_smoke(args.namespace, args.release, args.context),
        args.conversion_timeout,
        args.fl_settle_seconds,
        args.hub,
        gpu_driver.kube_endpoint(args.context),
    )
    write_report(
        checks,
        args.out,
        backend,
        started,
        now(),
        stamp,
        not_covered=node_checks.not_covered(checks, {"no configuration drift": DRIFT_LIMITS}),
        namespace=args.namespace,
        helm_release=args.release,
        **node_checks.identity(cluster, hub=args.hub),
    )
    return trust_checks.exit_code(checks)


if __name__ == "__main__":
    sys.exit(main())
