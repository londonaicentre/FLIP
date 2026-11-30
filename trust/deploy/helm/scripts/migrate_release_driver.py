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
"""Move a trust's Helm release record from Secrets to ConfigMaps, so the upgrade agent can see it (FLIP#1997).

The in-cluster upgrade agent runs Helm with ``HELM_DRIVER=configmap`` and has no ``secrets`` verbs, so a
release recorded with Helm's default Secret driver is invisible to it. Every k8s trust deployed before
automatic upgrades existed is recorded that way.

This rewrites the release *record* only. It creates, changes or deletes no workload, Service, PVC or
StatefulSet, so no pod restarts and no volume moves. What it does, in order:

1. Reads every revision of the release from its ``sh.helm.release.v1.<release>.v<N>`` Secrets.
2. Cleans each revision, because a Secret-driver release kept the trust's passwords in two places that a
   ConfigMap must not carry (the agent can read ConfigMaps):
   - the values: ``secrets.data`` is dropped and ``secrets`` becomes ``create: false`` with
     ``existingName`` set to the live Secret;
   - the manifest: the chart's own Secret (``templates/secrets.yaml``) is removed, so Helm no longer
     treats that Secret as its own and a later upgrade with ``secrets.create=false`` leaves it alone
     rather than deleting it;
   - the stored chart: ``values-secrets.yaml`` is dropped from ``chart.files`` and ``chart.templates``.
     Every release packaged from a checkout whose ``.helmignore`` did not yet exclude that file carries
     the whole kit — every live credential — base64, inside the record.
3. Marks the live trust Secret ``helm.sh/resource-policy: keep``, as a second guard against step 2.
4. Writes one ConfigMap per revision, with the same name and labels.
   ``helm upgrade --reuse-values`` also folds the previous values into the stored chart's defaults
   (``chart.values``), so ``secrets.data`` is emptied there as well.
5. Checks, before writing and again after, that no value of the live trust Secret (plain, base64,
   JSON-escaped, or inside a file the record has packaged) is anywhere in a cleaned record, and that
   ``helm history`` reads the same revisions through both drivers.
6. Only then deletes the Secret records.

It is a plan by default; ``--apply`` makes the changes. Running it again is safe: a release already in
ConfigMaps is reported and left alone, and a run that stopped part-way is finished. Whichever step it
stopped in — ``kubectl create`` failing on revision k of N leaves ConfigMaps a subset of the Secrets,
``kubectl delete`` failing partway leaves the Secrets a subset of the ConfigMaps — the records it did
write must match a fresh clean of the Secrets exactly, the missing ones are written, and the Secret
records still present are removed. A revision recorded in both stores with any other content is put
there by something else, and is refused.

After it, deploy that trust with ``AUTO_UPGRADE=1`` (or ``K8S_AUTO_UPGRADE=true`` in its kit), which applies
the trust Secret with kubectl and keeps it out of the release.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import copy
import gzip
import json
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

PREFIX = "sh.helm.release.v1."
GZIP_MAGIC = b"\x1f\x8b\x08"
SECRET_TEMPLATE = "templates/secrets.yaml"  # pragma: allowlist secret
# `scripts/generate_values.py` writes the kit's live credentials to this chart-directory file, which
# `.helmignore` keeps out of the package. A release packaged before that rule existed carries it anyway,
# and `chart.files` is where a packaged non-template file lands.
SECRETS_VALUES_FILE = "values-secrets.yaml"  # pragma: allowlist secret
KEEP = "helm.sh/resource-policy"
# Helm marks an operation in flight with these; rewriting a record under one would race it.
PENDING = ("pending-install", "pending-upgrade", "pending-rollback", "uninstalling")

Runner = Callable[[list[str], str | None], str]


class Refused(Exception):
    """The migration must not run; the message says why and what to do."""


def run_command(argv: list[str], stdin: str | None = None) -> str:
    out = subprocess.run(argv, input=stdin, capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise Refused(f"`{shlex.join(argv)}` failed: {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout


# --- Helm's record encoding -------------------------------------------------------------------------
# A record's `release` field is base64(gzip(json)) in a ConfigMap. A Secret holds the same string, and
# the API base64s it once more as Secret data.


def decode_record(text: str) -> dict:
    raw = base64.b64decode(text)
    if raw.startswith(GZIP_MAGIC):
        raw = gzip.decompress(raw)
    return json.loads(raw)


def encode_record(release: dict) -> str:
    # mtime=0 keeps the encoding deterministic, so a resumed run can compare what it would write.
    return base64.b64encode(gzip.compress(json.dumps(release).encode(), mtime=0)).decode()


def revision_of(name: str) -> int:
    return int(name.rpartition(".v")[2])


# --- Cleaning one revision --------------------------------------------------------------------------


def _documents(manifest: str) -> list[str]:
    """The manifest's YAML documents, split the way Helm joins them (`---` lines)."""
    docs, current = [], []
    for line in manifest.splitlines(keepends=True):
        if line.rstrip() == "---":
            docs.append("".join(current))
            current = []
        else:
            current.append(line)
    docs.append("".join(current))
    return docs


def _is_chart_secret(doc: str) -> bool:
    # Helm heads every rendered template with `# Source: <chart>/<path>`; the kind check guards against a
    # future template of that name rendering something else.
    lines = [line.strip() for line in doc.splitlines()]
    from_template = any(line.startswith("# Source:") and line.endswith("/" + SECRET_TEMPLATE) for line in lines)
    return from_template and "kind: Secret" in lines


def clean_manifest(manifest: str) -> str:
    """The manifest without the chart's Secret; every other document is kept byte for byte."""
    return "---\n".join(doc for doc in _documents(manifest) if not _is_chart_secret(doc))


def packaged_files(chart: dict) -> list[dict]:
    """The chart files and templates a release record carries, each as ``{"name", "data"}``."""
    return [entry for key in ("files", "templates") for entry in chart.get(key) or []]


def _is_secrets_values_file(entry: dict) -> bool:
    # Helm names a packaged file by its chart-relative path; a template carries a nested path too.
    return entry.get("name", "").rsplit("/", 1)[-1] == SECRETS_VALUES_FILE


def clean_release(release: dict, secret_name: str) -> dict:
    """The revision as a ConfigMap may hold it: no secret values, and no chart-owned Secret."""
    out = copy.deepcopy(release)
    config = out.get("config") or {}
    config["secrets"] = {"create": False, "existingName": secret_name}
    out["config"] = config
    # `helm upgrade --reuse-values` folds the previous release's values into the stored chart's defaults, so a
    # revision made that way carries secrets.data there too.
    chart = out.get("chart") or {}
    chart_secrets = (chart.get("values") or {}).get("secrets")
    if isinstance(chart_secrets, dict):
        chart_secrets["create"] = False
        chart_secrets["data"] = dict.fromkeys(chart_secrets.get("data") or {}, "")
    for key in ("files", "templates"):
        if isinstance(chart.get(key), list):
            chart[key] = [entry for entry in chart[key] if not _is_secrets_values_file(entry)]
    out["manifest"] = clean_manifest(release.get("manifest", ""))
    return out


# Shorter values (`admin`, a port) would match by accident; every generated password and key is longer.
MIN_SECRET_LENGTH = 8


def _b64_text(text: str) -> str | None:
    """``text`` decoded as Helm's packaged-file encoding, or None when it is not one."""
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    if raw.startswith(GZIP_MAGIC):
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            return None
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return None


def _record_texts(release: dict) -> list[str]:
    """Everything a reader of the record can see as text: the JSON, and each packaged file decoded.

    A packaged file is base64 of its bytes, so a secret inside one is invisible to a search of the JSON
    and its base64 form only sometimes lines up; decoding first is what finds it.
    """
    texts = [json.dumps(release)]
    chart = release.get("chart") or {}
    texts += [decoded for decoded in map(_b64_text, (f.get("data", "") for f in packaged_files(chart))) if decoded]
    if chart.get("schema"):
        decoded = _b64_text(chart["schema"])
        if decoded is not None:
            texts.append(decoded)
    return texts


def _needles(value: str) -> list[str]:
    """The shapes a value takes in a record: itself, JSON-escaped, and base64."""
    escaped = json.dumps(value)[1:-1]
    return [value, escaped, base64.b64encode(value.encode()).decode()]


def leaks(release: dict, secret_values: list[str] = ()) -> list[str]:
    """What in a cleaned revision would still hand the agent a secret; empty when it is clean.

    Beyond the places this script cleans, the whole record is searched for every value of the live trust
    Secret — plain, JSON-escaped and base64, and again inside every file the record has packaged — so a
    copy Helm kept somewhere unexpected is caught rather than published.
    """
    found = []
    secrets = (release.get("config") or {}).get("secrets") or {}
    if "data" in secrets or secrets.get("create"):
        found.append(f"revision {release.get('version')}: values still set secrets.data / secrets.create")
    texts = _record_texts(release)
    hits = sum(
        1
        for value in secret_values
        if len(value) >= MIN_SECRET_LENGTH and any(n in text for n in _needles(value) for text in texts)
    )
    if hits:
        found.append(f"revision {release.get('version')}: {hits} value(s) of the trust Secret are still in the record")
    if any(_is_chart_secret(doc) for doc in _documents(release.get("manifest", ""))):
        found.append(f"revision {release.get('version')}: manifest still renders the chart's Secret")
    if any(_is_secrets_values_file(entry) for entry in packaged_files(release.get("chart") or {})):
        found.append(f"revision {release.get('version')}: the packaged chart still carries {SECRETS_VALUES_FILE}")
    return found


# --- Talking to the cluster -------------------------------------------------------------------------


@dataclass
class Cluster:
    kubectl: list[str]
    helm: list[str]
    namespace: str
    run: Runner = run_command

    def k(self, *args: str, stdin: str | None = None) -> str:
        return self.run([*self.kubectl, "-n", self.namespace, *args], stdin)

    def records(self, kind: str, release: str) -> dict[int, dict]:
        """Every record of ``release`` in ``kind`` (secrets or configmaps), by revision."""
        items = json.loads(self.k("get", kind, "-l", f"owner=helm,name={release}", "-o", "json"))["items"]
        out = {}
        for item in items:
            name = item["metadata"]["name"]
            if name.startswith(f"{PREFIX}{release}.v"):
                out[revision_of(name)] = item
        return out

    def history(self, release: str, driver: str) -> list[tuple]:
        text = self.run(
            ["env", f"HELM_DRIVER={driver}", *self.helm, "history", release, "-n", self.namespace, "-o", "json"],
            None,
        )
        fields = ("revision", "status", "chart", "app_version", "description")
        return sorted(tuple(h.get(f) for f in fields) for h in json.loads(text))


def record_text(item: dict) -> str:
    """The release record a Secret-driver record carries: base64 of Helm's gzip(json), as a string."""
    return base64.b64decode(item["data"]["release"]).decode()


def configmap_for(item: dict, release: dict) -> dict:
    meta = item["metadata"]
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": meta["name"], "namespace": meta["namespace"], "labels": dict(meta.get("labels") or {})},
        "data": {"release": encode_record(release)},
    }


def _chart_secret_document(manifest: str) -> str | None:
    """The chart's own Secret as the release rendered it, when it rendered one."""
    return next((doc for doc in _documents(manifest) if _is_chart_secret(doc)), None)


def _metadata_name(doc: str) -> str | None:
    """``metadata.name`` of one rendered document, read without a YAML parser."""
    lines = doc.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "metadata:"), None)
    if start is None:
        return None
    for line in lines[start + 1 :]:
        if line.strip() and not line[:1].isspace():
            break  # the next top-level key: metadata has no name
        entry = line.strip()
        if entry.startswith("name:"):
            return entry.split(":", 1)[1].strip().strip("\"'")
    return None


def live_resource_name(releases: dict[int, dict], release_name: str) -> str:
    """The name of the trust Secret the release's pods read: from the latest values, else what the chart rendered."""
    latest = releases[max(releases)]
    settings = (latest.get("config") or {}).get("secrets") or {}
    if settings.get("create", True) is False and settings.get("existingName"):
        return settings["existingName"]
    # The sturdier source is the Secret document the release itself rendered: its metadata.name is what the
    # templates produced, whatever `nameOverride` and `_helpers.tpl`'s `contains $name .Release.Name` rule
    # made of it, and whatever the release is called.
    rendered = _chart_secret_document(latest.get("manifest", ""))
    name = _metadata_name(rendered) if rendered else None
    if name:
        return name
    # No document (the release renders none when `secrets.create` is off): fall back to the chart's rule,
    # which names it `<fullname>-secrets`, with fullname `<release>-flip-trust` unless overridden.
    full = (latest.get("config") or {}).get("fullnameOverride") or f"{release_name}-flip-trust"
    return f"{full}-secrets"


# --- The migration ----------------------------------------------------------------------------------


def plan(cluster: Cluster, release: str) -> tuple[str, dict]:
    """``("done" | "migrate" | "resume", context)`` or raise Refused."""
    legacy = cluster.records("secrets", release)
    in_configmaps = cluster.records("configmaps", release)
    if not legacy and not in_configmaps:
        raise Refused(f"no release named {release} is recorded in namespace {cluster.namespace}")
    if not legacy:
        return "done", {"configmaps": sorted(in_configmaps)}

    releases = {rev: decode_record(record_text(item)) for rev, item in legacy.items()}
    pending = [f"v{rev} {r['info']['status']}" for rev, r in releases.items() if r["info"]["status"] in PENDING]
    if pending:
        raise Refused(f"a Helm operation is in flight ({', '.join(pending)}); let it finish or roll it back first")
    resource_name = live_resource_name(releases, release)
    cleaned = {rev: clean_release(r, resource_name) for rev, r in releases.items()}
    written = {rev: decode_record(item["data"]["release"]) for rev, item in in_configmaps.items()}
    ctx = {
        "records": legacy,
        "wanted": {rev: configmap_for(legacy[rev], cleaned[rev]) for rev in legacy},
        "cleaned": cleaned,
        # Still to write: a run of this script may have stopped partway through creating the records.
        "create": sorted(set(cleaned) - set(written)),
        # A ConfigMap revision with no Secret is one whose Secret record a stopped run already deleted; its
        # content can no longer be compared against a Secret, so it is left alone and reported.
        "extra": sorted(set(written) - set(cleaned)),
        "resource": resource_name,
    }

    if not in_configmaps:
        return "migrate", ctx
    # Both stores: a run of this script that stopped part-way may be finished, whichever step it stopped in
    # (`kubectl create` failing on revision k leaves ConfigMaps a subset of the Secrets; `kubectl delete`
    # failing partway leaves the Secrets a subset of the ConfigMaps) — but only what this migration writes
    # may be there.
    wrong = sorted(rev for rev in set(written) & set(cleaned) if written[rev] != cleaned[rev])
    if wrong or not set(written) & set(cleaned):
        detail = (
            f"the ConfigMap records for revision(s) {wrong} are not what this migration writes"
            if wrong
            else "no revision is recorded in both stores, which a run of this migration cannot leave behind"
        )
        raise Refused(
            f"{release} is recorded in both Secrets (revisions {sorted(legacy)}) and ConfigMaps "
            f"(revisions {sorted(in_configmaps)}), and {detail}. "
            "Something else wrote them; find out which record carries the live release before changing either."
        )
    return "resume", ctx


def trust_secret_values(cluster: Cluster, name: str) -> list[str]:
    """The live trust Secret's values, held only to search the new records for them."""
    data = json.loads(cluster.k("get", "secret", name, "-o", "json")).get("data") or {}
    return [base64.b64decode(v).decode(errors="replace") for v in data.values()]


def check_clean(cluster: Cluster, ctx: dict) -> None:
    """Refuse before writing anything if a cleaned revision would still carry a secret."""
    values = trust_secret_values(cluster, ctx["resource"])
    problems = [p for rev in sorted(ctx["cleaned"]) for p in leaks(ctx["cleaned"][rev], values)]
    if problems:
        raise Refused("the cleaned records would still carry secrets, so nothing was written: " + "; ".join(problems))


def verify(cluster: Cluster, release: str, ctx: dict) -> None:
    in_configmaps = cluster.records("configmaps", release)
    values = trust_secret_values(cluster, ctx["resource"])
    problems = []
    for rev in ctx["records"]:
        if rev not in in_configmaps:
            problems.append(f"revision {rev} has no ConfigMap record")
            continue
        problems += leaks(decode_record(in_configmaps[rev]["data"]["release"]), values)
    for rev in ctx["extra"]:
        if rev in in_configmaps:
            problems += leaks(decode_record(in_configmaps[rev]["data"]["release"]), values)
    if problems:
        raise Refused("the ConfigMap records are not safe to switch to: " + "; ".join(problems))
    legacy_history = cluster.history(release, "secret")
    configmap_history = cluster.history(release, "configmap")
    # With every Secret record still there, the two histories must agree exactly. A stopped delete leaves
    # ConfigMap-only revisions whose Secret is already gone, so the ConfigMap history then only has to
    # contain the Secret's.
    missing = [h for h in legacy_history if h not in configmap_history]
    unexplained = [] if ctx["extra"] else [h for h in configmap_history if h not in legacy_history]
    if missing or unexplained:
        raise Refused(
            "helm history differs between the drivers; the Secret records were left in place.\n"
            f"  secret:    {legacy_history}\n  configmap: {configmap_history}"
        )


def migrate(cluster: Cluster, release: str, apply: bool, say: Callable[[str], None] = print) -> int:
    state, ctx = plan(cluster, release)
    if state == "done":
        say(f"{release}: already recorded in ConfigMaps (revisions {ctx['configmaps']}); nothing to do.")
        return 0

    revs = sorted(ctx["records"])
    say(f"{release}: recorded in Secrets, revisions {revs}.")
    # The Secret itself is not named here: the value is a resource name, never one of its values, but
    # it is derived from the rendered document and every identifier on that path is Secret-flavoured,
    # which the static analysis reads as a logged secret. `kubectl -n <ns> get secret` names it.
    say("  the live trust Secret is kept, and leaves the release record")
    for rev in revs:
        # What the cleaning removes from this revision, in the three places it kept a copy.
        say(f"  v{rev}: the values, the manifest and the packaged chart lose their secret material")
    if state == "resume":
        if ctx["create"]:
            say(f"  a previous run stopped part-way: revision(s) {ctx['create']} still to write")
        if ctx["extra"]:
            say(f"  revision(s) {ctx['extra']} have no Secret record (a previous run removed it); left as they are")
        if not ctx["create"] and not ctx["extra"]:
            say("  ConfigMap records already match a clean copy: a previous run stopped before removing the Secrets.")
    check_clean(cluster, ctx)
    say("  no value of the trust Secret is left in any cleaned revision")
    if not apply:
        say("Plan only. Re-run with --apply (make migrate-release-driver ... CONFIRM=1) to make these changes.")
        return 0

    cluster.k("annotate", "secret", ctx["resource"], f"{KEEP}=keep", "--overwrite")
    if ctx["create"]:
        for rev in ctx["create"]:
            cluster.k("create", "-f", "-", stdin=json.dumps(ctx["wanted"][rev]))
        say(f"  wrote {len(ctx['create'])} ConfigMap record(s)")
    verify(cluster, release, ctx)
    say("  helm history matches through both drivers; ConfigMap records carry no secret values")
    for rev in revs:
        cluster.k("delete", "secret", ctx["records"][rev]["metadata"]["name"])
    say(f"  removed {len(revs)} Secret record(s). Deploy this trust with AUTO_UPGRADE=1 from now on.")
    return 0


def main(argv: list[str] | None = None, run: Runner = run_command) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", required=True)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--kubectl", default="kubectl", help="kubectl command, e.g. 'kubectl --context gstt'")
    parser.add_argument("--helm", default="helm", help="helm command, e.g. 'helm --kube-context gstt'")
    parser.add_argument("--apply", action="store_true", help="make the changes (default: print the plan)")
    args = parser.parse_args(argv)
    cluster = Cluster(shlex.split(args.kubectl), shlex.split(args.helm), args.namespace, run)
    try:
        return migrate(cluster, args.release, args.apply)
    except Refused as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
