#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0.3"]
#
# [tool.uv]
# exclude-newer = "3 days"
# ///
#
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

"""Sync a registered FLIP trust *kit* into the Kubernetes Helm deployment.

This is the glue between the hub-side registration flow and the trust-side
Helm chart. It does NOT register anything with the hub — registration is done
once, centrally, by the DB-backed `register_trust` CLI:

    make new-trust TRUST_CODE=<CODE> TRUST_NAME="..."
    make -C deploy/aws register-trusts KIT=<CODE> HUB=<env>
    make sync-trust-kit KIT=<CODE> HUB=<env>       # fills the Hub-shared block

…which mints the per-trust credentials and writes them, together with the
Hub-shared block (AES key, hub URL, FL settings), into the kit file
``trust/.env.<CODE>.<env>``.

This script reads that kit file and:
  1. Patches the trust's per-trust secrets (trust-api-key,
     trust-internal-service-key[-header], aes-key-base64) into the chart's
     Kubernetes Secret — only the keys the kit actually carries, leaving the
     infrastructure secrets (XNAT / OMOP / S3) created by the chart untouched.
  2. Writes a Helm values override (``k8s-trust-<CODE>.yaml``) carrying the
     non-secret, deployment-specific settings the chart needs: the hub URL,
     FL backend, AWS region, trust number, where the FL kit sits on the node,
     the release image pins, where the OMOP vocabulary is staged on the node
     (``OMOP_VOCAB_DIR``, FLIP#923), the FL-server
     egress port and — when the kit names one — the trust's governance
     document (FLIP#1259), read from its ``ACCESS_POLICY_FILE`` and embedded
     whole (a path on the deploy host means nothing inside a pod).

The plaintext keys are never written to disk — they go straight from the kit
file into the Kubernetes Secret over kubectl's TLS channel. The generated
override file (``k8s-trust-*.yaml``) is gitignored and contains no secrets.

Usage:
  python3 sync_k8s_kit.py --kit Trust_K8s --env stag
  python3 sync_k8s_kit.py --kit Trust_2                 # no HUB set: the development kit

``--env`` is the ``trust/.env.<KIT>.<suffix>`` token: ``$HUB`` (``deploy/env_mode.mk``), or
``development`` when HUB is unset. The chart Makefile passes it, and ``--kit-file`` with the
kit it resolved, which may still carry its pre-FLIP#1479 name.
"""

import argparse
import base64
import functools
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[3]

# Maps kit env-var name -> Kubernetes Secret key. Only the per-trust secrets
# the kit owns; infra secrets (xnat-*, omop-*, s3-*) are left as the chart
# created them.
KIT_TO_SECRET_KEY = {  # maps env-var name -> Secret key (names only, no values)
    "TRUST_API_KEY": "trust-api-key",  # pragma: allowlist secret
    "TRUST_INTERNAL_SERVICE_KEY": "trust-internal-service-key",  # pragma: allowlist secret
    "TRUST_INTERNAL_SERVICE_KEY_HEADER": "trust-internal-service-key-header",  # pragma: allowlist secret
    "AES_KEY_BASE64": "aes-key-base64",  # pragma: allowlist secret
}

# Kit keys that must hold a real value (not a scaffolding placeholder) before a
# deployment can poll the hub. AES_KEY_BASE64 and CENTRAL_HUB_API_URL live in
# the Hub-shared block filled by `make sync-trust-kit`.
REQUIRED_KIT_KEYS = ("TRUST_API_KEY", "AES_KEY_BASE64", "CENTRAL_HUB_API_URL")

# The chart names its Secret "<release>-flip-trust-secrets" (fullname + suffix).
# Stripping the suffix recovers the Helm release name, used to stamp ownership
# metadata so `helm upgrade --install` can adopt a Secret this script created.
_SECRET_NAME_SUFFIX = "-flip-trust-secrets"


def derive_release_name(secret_name: str) -> str:
    """Best-effort Helm release name from the chart Secret name (FLIP#595)."""
    return secret_name.removesuffix(_SECRET_NAME_SUFFIX)


def _is_placeholder(value: str) -> bool:
    """True if a kit value is empty or still a scaffolding placeholder (<...>)."""
    v = value.strip()
    return not v or (v.startswith("<") and v.endswith(">"))


def read_env_vars(env_path: Path) -> dict[str, str]:
    """The kit file as every Python reader reads it (``trust_kit_lib.read_kit``); empty when there is none."""
    if not env_path.exists():
        return {}
    kit: dict[str, str] = _kit_lib().read_kit(env_path)
    return kit


#: The kubectl invocation every call below starts from. `--kube-context` appends
#: `--context <ctx>` so the whole sync acts on one named cluster rather than whichever
#: cluster kubectl currently points at (a workstation with several kind clusters).
KUBECTL: list[str] = ["kubectl"]


#: An immutable, pullable image tag — a release or a CI sha tag (trust/deploy/scripts/site_upgrade.py).
IMMUTABLE_IMAGE_TAG = re.compile(r"^(?:v\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.-]+)?|sha-[0-9a-f]{7})$")


class GovernanceDocumentError(RuntimeError):
    """The kit's governance configuration cannot be deployed: its document is unreadable or
    invalid, or its site privacy filter is invalid or one this trust's backend would not
    enforce."""


def _site_policy() -> ModuleType:
    """``flip.nvflare.site_policy``, loaded by path — stdlib-only, and the loader the fl-client runs."""
    path = REPO_ROOT / "flip-utils" / "flip" / "nvflare" / "site_policy.py"
    spec = importlib.util.spec_from_file_location("_flip_site_policy", path)
    if spec is None or spec.loader is None:
        raise GovernanceDocumentError(f"cannot load the site privacy validator from {path}")
    module = importlib.util.module_from_spec(spec)
    # @dataclass resolves its own module through sys.modules, so register before executing.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as e:
        del sys.modules[spec.name]
        raise _needs_newer_python(e) from None
    return module


def _needs_newer_python(e: ModuleNotFoundError) -> GovernanceDocumentError:
    return GovernanceDocumentError(
        f"validating the kit's governance configuration needs Python 3.11 or newer (tomllib), and this "
        f"python3 is {sys.version.split()[0]} ({e})"
    )


def _validate_governance(kit: dict[str, str], document: Path | None) -> str | None:
    """Validate what the pods will enforce, with the services' own loaders, before deploying it.

    A chart-deployed trust otherwise learns of an invalid document from a crash-looping pod, and
    of a filter its backend ignores from nothing at all. Both loaders are stdlib-only.

    Args:
        kit: The trust's kit file as a mapping.
        document: The governance document, or ``None`` when the kit names none.

    Returns:
        str | None: sha256 of the fl-client's extracted section on FLARE (what rolls the
        fl-client), or ``None`` when there is no document or the backend is not FLARE.

    Raises:
        GovernanceDocumentError: On an invalid document, an invalid FL_SITE_PRIVACY_* value, a
            filter set in both, or a filter on a backend that does not enforce one.
    """
    env = {key: value for key, value in kit.items() if key.startswith("FL_SITE_PRIVACY_")}
    backend = (kit.get("FL_BACKEND", "").strip() or "nvflare").lower()
    floor = kit.get("COHORT_QUERY_THRESHOLD", "").strip() or "10"
    if not floor.isdigit() or int(floor) < 10:
        raise GovernanceDocumentError(f"COHORT_QUERY_THRESHOLD={floor!r} is not an integer of at least 10")
    if document is None and not any(value.strip() for value in env.values()):
        # Nothing to validate — and the validators need tomllib (3.11+), which a trust using
        # neither control must not: sync-kit runs on the deploy host's own python3.
        return None
    site_policy = _site_policy()

    if document is not None:
        service_root = str(REPO_ROOT / "trust" / "data-access-api")
        if service_root not in sys.path:
            sys.path.insert(0, service_root)
        try:
            from data_access_api.policy import AccessPolicyError, load_policy
        except ModuleNotFoundError as e:
            raise _needs_newer_python(e) from None

        try:
            load_policy(path=str(document), floor=int(floor))
        except AccessPolicyError as e:
            raise GovernanceDocumentError(str(e)) from None
        env["ACCESS_POLICY_FILE"] = str(document)

    try:
        site_policy.check_backend(env, backend)
        site_policy.resolve_policy(env)
        if document is None or backend != "nvflare":
            return None
        with tempfile.TemporaryDirectory() as tmp:
            extract = Path(tmp) / "governance.fl_privacy.toml"
            site_policy.extract(str(document), extract)
            return hashlib.sha256(extract.read_bytes()).hexdigest()
    except site_policy.SitePolicyError as e:
        raise GovernanceDocumentError(str(e)) from None


def _kubectl_ns(namespace: str) -> list[str]:
    """kubectl namespace args (empty for the default namespace)."""
    return ["-n", namespace] if namespace and namespace != "default" else []


def stamp_helm_ownership(secret_name: str, namespace: str, release_name: str) -> None:
    """Stamp Helm ownership metadata on a Secret so `helm upgrade --install`
    adopts it instead of aborting (FLIP#595).

    Without these, a fresh ``helm install`` errors:
        Secret "<name>" ... cannot be imported into the current release:
        missing key "app.kubernetes.io/managed-by": must be set to "Helm"

    Idempotent via ``--overwrite`` — also heals a Secret created by an earlier
    run of this script (or a prior chart version) that lacks the metadata.
    """
    ns = _kubectl_ns(namespace)
    rel_ns = namespace or "default"
    subprocess.run(
        [*KUBECTL, "label", "secret", secret_name, *ns, "app.kubernetes.io/managed-by=Helm", "--overwrite"],
        check=True,
    )
    subprocess.run(
        [
            *KUBECTL,
            "annotate",
            "secret",
            secret_name,
            *ns,
            f"meta.helm.sh/release-name={release_name}",
            f"meta.helm.sh/release-namespace={rel_ns}",
            "--overwrite",
        ],
        check=True,
    )


def patch_k8s_secret(secret_name: str, namespace: str, entries: dict[str, str], release_name: str) -> None:
    """Create or merge-patch a Kubernetes Secret with the given entries.

    Values are passed to kubectl directly — never written to disk. The Secret is
    stamped with Helm ownership metadata (see :func:`stamp_helm_ownership`) so a
    later ``helm upgrade --install`` adopts it rather than failing (FLIP#595).

    Args:
        secret_name: Secret resource name (chart default: ``<release>-flip-trust-secrets``).
        namespace: Kubernetes namespace.
        entries: Mapping of Secret key -> plaintext value.
        release_name: Helm release name to record as the Secret's owner.
    """
    ns = _kubectl_ns(namespace)
    exists = (
        subprocess.run(
            [*KUBECTL, "get", "secret", secret_name, *ns],
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )

    if exists:
        data = {k: base64.b64encode(v.encode()).decode() for k, v in entries.items()}
        patch = json.dumps({"data": data})
        subprocess.run(
            [*KUBECTL, "patch", "secret", secret_name, *ns, "--type", "merge", "-p", patch],
            check=True,
        )
        verb = "Patched"
    else:
        args = [*KUBECTL, "create", "secret", "generic", secret_name, *ns]
        for k, v in entries.items():
            args += ["--from-literal", f"{k}={v}"]
        subprocess.run(args, check=True)
        verb = "Created"

    stamp_helm_ownership(secret_name, namespace, release_name)

    print(f"  ✓ {verb} Kubernetes Secret entries (Helm-owned by release '{release_name}').")
    print("    Plaintext values went straight to Kubernetes — not persisted to disk.")


#: The generated Helm secrets values file, alongside the chart. It is the OTHER writer of
#: the same Secret keys (scripts/generate_values.py renders it from the kit), which is what
#: makes `align_values_secrets` necessary — see its docstring.
VALUES_SECRETS_NAME = "values-secrets.yaml"  # pragma: allowlist secret


@functools.cache
def _generate_values() -> ModuleType:
    """``scripts/generate_values.py``, loaded by path — it is a script, not an installed module.

    ``values-secrets.yaml`` has two writers: that script renders the whole file from the kit,
    and ``align_values_secrets`` patches the kit-owned slots in place. Sharing its
    ``yaml_quote`` keeps both writers quoting and escaping identically, so a value carrying a
    quote or a backslash cannot produce YAML one writer accepts and the other mangles.
    """
    path = Path(__file__).resolve().parent / "scripts" / "generate_values.py"
    spec = importlib.util.spec_from_file_location("_flip_generate_values", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the values generator from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@functools.cache
def _kit_lib() -> ModuleType:
    """``trust/deploy/scripts/trust_kit_lib.py`` (stdlib only), loaded by path: its ``read_kit`` and
    ``trust_data_seed`` are the one Python reader of a kit file and of its TRUST_DATA_SEED. Located from this
    file, as ``_generate_values`` is, so every kit read finds it even with ``REPO_ROOT`` pointed at another tree."""
    path = Path(__file__).resolve().parents[1] / "scripts" / "trust_kit_lib.py"
    spec = importlib.util.spec_from_file_location("_flip_trust_kit_lib", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the kit library from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def yaml_quote(value: str) -> str:
    """``generate_values.yaml_quote`` — the one quoting rule both writers of the file use."""
    quoted: str = _generate_values().yaml_quote(value)
    return quoted


class ValuesSecretsError(RuntimeError):
    """``values-secrets.yaml`` is a shape this script cannot realign safely.

    Raised instead of writing a file whose parsed result would not be the one slot the
    chart renders — a duplicate key, or a slot whose value continues on the lines below it.
    Silence there is
    the worst outcome: the operator is told the realign succeeded, and the next
    ``helm upgrade`` still dies on the SSA conflict (or, worse, deploys a wrong credential).
    """


def _is_comment(line: str) -> bool:
    """A whole-line YAML comment. These never end a block — they sit inside one."""
    return line.lstrip().startswith("#")


def _slot_pattern(secret_key: str) -> re.Pattern[str]:
    """The key's own line in ``secrets.data``.

    ``(\\s.*)?$`` rather than ``\\s.*$``: a hand-filled file routinely carries an EMPTY slot
    (``trust-api-key:`` with nothing after the colon), which the stricter form did not match
    — so the key was treated as absent, a second copy was inserted above it, and
    ``yaml.safe_load`` then read the *last* one: ``None``.
    """
    return re.compile(rf"^(\s*){re.escape(secret_key)}:(\s.*)?$")


@functools.cache
def _yaml() -> ModuleType:
    """PyYAML, imported on use — the realign is verified by parsing, not by more regex.

    The Makefile runs this script with ``uv run``, which installs PyYAML from the inline metadata
    at the top; a bare ``python3`` without it reaches the refusal below. This one step needs a
    real parser: the only trustworthy statement about a hand-edited file is what
    ``yaml.safe_load`` makes of it, because that is what Helm reads. Without it we cannot
    tell whether the file we are about to write says what we meant, so we refuse rather than
    write an unverified credentials file.
    """
    try:
        import yaml
    except ModuleNotFoundError as e:  # pragma: no cover - environment-dependent
        raise ValuesSecretsError(
            f"{VALUES_SECRETS_NAME} cannot be verified: PyYAML is not installed. The realign is "
            "checked by parsing the result (not by matching lines), so without it this script "
            "will not write the file. Install it (`pip install pyyaml`) and re-run."
        ) from e
    return yaml


def _continues_below(lines: list[str], i: int, end: int) -> bool:
    """Does the slot at ``lines[i]`` carry its value on the lines below it?

    A single-line rewrite of such a slot orphans the continuation, which then parses as a
    sibling mapping, as part of the *new* value, or as a syntax error — in every case the
    file says something we did not mean, and the operator is told "Realigned".

    Indentation is the whole test, deliberately: it holds for block scalars with any
    indicator or tag (``|``, ``>-``, ``|2-``, ``!!str |``) and for continued quoted or plain
    scalars alike, so there is no list of forms to keep widening. Blank lines and comments
    are skipped — they belong to whatever follows them, not to this slot.
    """
    for j in range(i + 1, end):
        if not lines[j].strip() or _is_comment(lines[j]):
            continue
        slot_indent = len(lines[i]) - len(lines[i].lstrip())
        return (len(lines[j]) - len(lines[j].lstrip())) > slot_indent
    return False


def _data_mapping_node(text: str) -> object | None:
    """The composed ``secrets.data`` mapping node — duplicate keys still present.

    ``safe_load`` applies YAML's last-one-wins and so cannot report a duplicate; the node
    tree ``compose`` returns keeps every key, which is what makes the occurrence count
    below a fact about the file rather than about our own regex.
    """
    yaml = _yaml()
    try:
        root = yaml.compose(text)
    except yaml.YAMLError:
        return None
    if not isinstance(root, yaml.MappingNode):
        return None
    for key, value in root.value:
        if getattr(key, "value", None) == "secrets" and isinstance(value, yaml.MappingNode):
            for inner_key, inner_value in value.value:
                if getattr(inner_key, "value", None) == "data" and isinstance(inner_value, yaml.MappingNode):
                    return inner_value
    return None


def _verify_realigned(path: Path, text: str, entries: dict[str, str]) -> None:
    """Refuse unless the edited text *parses* as the values we meant to write.

    This replaces the line-matching duplicate check, which could only ever see the shapes
    its own pattern matched: a quoted key (``"trust-api-key": old``), a space before the
    colon, or an explicit ``? key`` / ``: value`` pair all went unmatched, so a second copy
    was inserted and YAML's last-one-wins handed the chart the stale value — the operator
    reading "Realigned" while the next ``helm upgrade`` died on the same SSA conflict.

    Parsing the result answers the only question that matters — *what will Helm read?* — in
    one place, for every quoting, spacing and key style at once.

    Raises:
        ValuesSecretsError: The parse failed, the block went missing, a kit-owned key does
            not read back as the value just patched, or a key appears more than once.
    """
    yaml = _yaml()
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ValuesSecretsError(f"{path}: the realigned file is not valid YAML ({e}). Nothing was written.") from e

    data = (parsed or {}).get("secrets", {}).get("data") if isinstance(parsed, dict) else None
    if not isinstance(data, dict):
        raise ValuesSecretsError(
            f"{path}: after the realign the file has no `secrets.data` mapping, so the chart would "
            "render none of the keys just patched. Nothing was written."
        )

    node = _data_mapping_node(text)
    occurrences: dict[str, int] = {}
    if node is not None:
        for key_node, _ in node.value:  # type: ignore[attr-defined]
            name = getattr(key_node, "value", None)
            if isinstance(name, str):
                occurrences[name] = occurrences.get(name, 0) + 1

    for secret_key, value in entries.items():
        if occurrences.get(secret_key, 0) > 1:
            raise ValuesSecretsError(
                f"{path}: `{secret_key}` appears more than once under `secrets.data` (it parses as "
                f"{occurrences[secret_key]} entries — quoting and spacing do not change that). YAML keeps "
                "the last one, so the chart would render a value this sync did not set. Delete the "
                "duplicate slots, leaving one, and re-run."
            )
        if data.get(secret_key) != value:
            raise ValuesSecretsError(
                f"{path}: after the realign `{secret_key}` does not parse as the value just patched into "
                "the cluster, so the next `helm upgrade` would still conflict on it. Rewrite the slot as a "
                "single-line `key: value` entry (the generated file always does) and re-run."
            )


def _secrets_data_block(lines: list[str]) -> tuple[int, int, str] | None:
    """Locate the ``secrets:`` -> ``data:`` mapping in ``values-secrets.yaml``.

    ``align_values_secrets`` must only ever touch that block. A key name such as
    ``trust-api-key`` is free to appear elsewhere in the file (another top-level section, a
    comment-led example), and a blind first-match regex would rewrite the wrong line — and
    write a secret into a slot the chart does not read.

    Comments are part of the block, not the end of it. A hand-edited file commonly carries a
    note at column 0 (or at the ``data:`` indent) between the slots; treating it as a
    boundary cut the block short, hid the real slot below it, and a duplicate was inserted
    whose *stale* neighbour then won the parse. Trailing comments on the two header lines
    (``secrets:  # generated``) are allowed for the same reason: without that, the whole
    block went unfound and the realign silently did nothing.

    Args:
        lines: The file's lines.

    Returns:
        ``(start, end, indent)`` — the half-open line range of the block's entries and the
        indent its existing entries use (so an inserted slot matches the file's own layout
        rather than a hardcoded four spaces). ``None`` when the file carries no such block.
    """
    secrets_at = next((i for i, line in enumerate(lines) if re.match(r"^secrets:\s*(#.*)?$", line)), None)
    if secrets_at is None:
        return None
    # The entries of `secrets:` are indented; the section ends at the next line at column 0 —
    # a comment there is a note about the block, not the start of a new top-level key.
    section_end = next(
        (
            i
            for i in range(secrets_at + 1, len(lines))
            if lines[i].strip() and not lines[i][:1].isspace() and not _is_comment(lines[i])
        ),
        len(lines),
    )
    data_match = next(
        ((i, m) for i in range(secrets_at + 1, section_end) if (m := re.match(r"^(\s+)data:\s*(#.*)?$", lines[i]))),
        None,
    )
    if data_match is None:
        return None
    data_at, m = data_match
    data_indent = m.group(1)
    # Entries of `data:` are indented deeper than `data:` itself; the block ends at the first
    # non-blank, non-comment line that is not.
    end = next(
        (
            i
            for i in range(data_at + 1, section_end)
            if lines[i].strip() and not _is_comment(lines[i]) and not lines[i].startswith(data_indent + " ")
        ),
        section_end,
    )
    entry_indents = [
        re.match(r"^(\s+)", lines[i]).group(1)  # type: ignore[union-attr]
        for i in range(data_at + 1, end)
        if lines[i].strip() and not _is_comment(lines[i])
    ]
    indent = entry_indents[0] if entry_indents else data_indent + "  "
    return data_at + 1, end, indent


def _write_atomically(path: Path, text: str) -> None:
    """Replace ``path`` in one step, never leaving a half-written credentials file.

    ``path.write_text`` truncates and then writes, and this runs *after* the cluster has
    been patched: an interruption in that window leaves the file empty, which is not a stale
    file but no file at all — ``templates/secrets.yaml`` omits an empty slot, so the next
    deploy would roll out pods with no trust credentials.

    The temp file is created in the same directory (``os.replace`` is only atomic within a
    filesystem) with mode 0600, so the file ends 0600 whatever mode it had before: it holds
    the trust's credentials, like the 0600 file ``generate_values.py`` writes. It is
    fsynced before the rename so the rename cannot land ahead of the data. The parent
    directory is fsynced after the rename too, so the rename itself survives a power loss
    rather than leaving the old file behind while the operator has been told the realign is done.
    """
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    dir_fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def align_values_secrets(path: Path, entries: dict[str, str]) -> list[str]:
    """Write the kit's per-trust secrets into ``values-secrets.yaml`` as well (FLIP#1366).

    Helm 4 applies the release server-side, and SSA raises a conflict when an apply would
    *change* a field another manager owns. `patch-kit-secrets` writes
    ``.data.{aes-key-base64,trust-api-key,trust-internal-service-key}`` with field manager
    ``kubectl-patch``; the chart templates those same keys from ``values-secrets.yaml``. So
    the next ``helm upgrade`` dies with::

        Apply failed with 3 conflicts: conflict with "kubectl-patch" using v1: .data.trust-api-key

    — but only when the two disagree. That conflict is therefore not noise: it is the API
    server reporting that the cluster's live keys and the chart's rendered keys have drifted,
    and the release stays on its last working revision rather than overwriting live
    credentials. The fix is to remove the *disagreement*, not to silence the report:

    * ``--force-conflicts`` on the upgrade would hand ownership back by overwriting the live
      keys with whatever ``values-secrets.yaml`` holds — a stale value, or none at all, since
      ``templates/secrets.yaml`` omits an empty slot. A redeploy would silently revert the
      trust's API key and the trust would poll the hub with a dead credential.
    * Re-patching with ``--field-manager=helm`` does NOT help: the patch is an *Update*
      operation, a different managedFields entry from helm's *Apply*, so the conflict is
      merely re-reported as ``conflict with "helm"`` (verified against Helm 4.3 on Kubernetes
      1.37).
    * ``kubectl apply --server-side`` of the three keys as ``helm`` is worse still: a partial
      apply prunes every key that manager owns and did not list, emptying the XNAT/OMOP/
      Orthanc slots out of the same Secret (also verified).

    Keeping the generated values file in step with what we just patched means helm's apply
    is a no-op on those fields, so SSA raises nothing, the kit stays the single source of
    truth, and no redeploy can revert a key. Only the slots the kit owns are touched; every
    other slot and comment is preserved, and the file is left 0600.

    Args:
        path: Path to ``values-secrets.yaml``. A missing file is not an error — the chart
            then renders ``secrets.create: false`` and manages no Secret of its own.
        entries: Secret key -> plaintext value, as patched into the cluster.

    Returns:
        list[str]: The Secret key NAMES realigned (never values), for the operator log.

    Raises:
        ValuesSecretsError: The file cannot be realigned into a state the chart would render
            as the values just patched — a slot whose value continues on the lines below it,
            or a key that still parses as more than one entry (or as the wrong value)
            afterwards. Nothing is written in that case.
    """
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    block = _secrets_data_block(lines)
    if block is None:
        # Not an error (the operator may deliberately manage the Secret elsewhere), but it
        # cannot pass silently either: the keys were just patched into the cluster, so the
        # chart's rendered values now disagree with the live ones.
        print(f"  ⚠  {path} has no `secrets:` -> `data:` block — nothing was realigned.")
        print("     The keys just patched into the cluster are NOT in this file, so the next")
        print("     `helm upgrade` will conflict on them (server-side apply). Regenerate it with")
        print("     scripts/generate_values.py, or add the block by hand and re-run.")
        return []
    start, end, indent = block

    aligned: list[str] = []
    for secret_key, value in entries.items():
        pattern = _slot_pattern(secret_key)
        for i in range(start, end):
            match = pattern.match(lines[i])
            if match:
                if _continues_below(lines, i, end):
                    # The value runs on below this line — a block scalar with any indicator
                    # or tag, or a continued quoted/plain scalar. Rewriting the line alone
                    # orphans the rest, and the orphan parses as a sibling mapping, as part
                    # of the new value, or as a syntax error. Refuse rather than guess how
                    # far it runs.
                    raise ValuesSecretsError(
                        f"{path}: the `{secret_key}` slot's value continues on the line(s) below it "
                        "(a block scalar, or a value wrapped across lines). Rewrite it as a single-line "
                        "value (the generated file always does) and re-run."
                    )
                replacement = f"{match.group(1)}{secret_key}: {yaml_quote(value)}"
                if lines[i] != replacement:
                    lines[i] = replacement
                    aligned.append(secret_key)
                break
        else:
            # The slot is absent (an older generated file, or a kit that did not carry the
            # key when it was generated). Add it under secrets.data rather than leaving the
            # chart to render a Secret without it.
            lines.insert(start, f"{indent}{secret_key}: {yaml_quote(value)}")
            end += 1
            aligned.append(secret_key)

    # Everything above is a line edit; this is the check that it *means* what we intended.
    # Parsing the result is the only statement about a hand-edited file that holds for every
    # quoting, spacing and key style at once — a line-matching duplicate check could only
    # ever see the shapes its own pattern matched. Run before anything is written.
    text = "\n".join(lines) + "\n"
    _verify_realigned(path, text, entries)

    if aligned:
        # Replace in one step, as a 0600 file.
        _write_atomically(path, text)
    return aligned


# Kit line -> key under dataAccessApi.omop.snowflake, for a trust whose OMOP is in Snowflake. The credential
# is not here: it travels as a Secret of its own (`make snowflake-key-secret` or `snowflake-pat-secret`).
SNOWFLAKE_OMOP_VALUES = (
    ("SNOWFLAKE_ACCOUNT", "account"),
    ("SNOWFLAKE_WAREHOUSE", "warehouse"),
    ("SNOWFLAKE_DATABASE", "database"),
    ("SNOWFLAKE_ROLE", "role"),
    ("SNOWFLAKE_USER", "user"),
)


def omop_values(kit: dict[str, str]) -> list[str]:
    """The ``omop:`` lines of the override's dataAccessApi block: empty for a trust on the local omop-db.

    Raises:
        ValueError: ``OMOP_BACKEND`` is neither ``postgres`` nor ``snowflake``, or it is ``snowflake`` and a
            line the service needs is unset or still a placeholder, or it names two credentials.
    """
    backend = kit.get("OMOP_BACKEND", "").strip() or "postgres"
    if backend == "postgres":
        return []
    if backend != "snowflake":
        raise ValueError(f"OMOP_BACKEND must be postgres or snowflake, not {backend!r}")
    missing = [key for key, _ in SNOWFLAKE_OMOP_VALUES if _is_placeholder(kit.get(key, ""))]
    has_key = not _is_placeholder(kit.get("SNOWFLAKE_PRIVATE_KEY_FILE", ""))
    has_pat = not _is_placeholder(kit.get("SNOWFLAKE_PAT_FILE", ""))
    if has_key and has_pat:
        raise ValueError("set SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PAT_FILE, not both")
    if not (has_key or has_pat):
        missing.append("SNOWFLAKE_PRIVATE_KEY_FILE or SNOWFLAKE_PAT_FILE")
    if missing:
        raise ValueError(f"OMOP_BACKEND=snowflake needs {', '.join(missing)}")
    lines = ["  omop:", "    backend: snowflake", "    snowflake:"]
    lines += [f"      {value_key}: {yaml_quote(kit[key].strip())}" for key, value_key in SNOWFLAKE_OMOP_VALUES]
    if has_pat:
        lines.append("      auth: pat")
    # Optional: the chart's default, OMOP, stands when the kit leaves it out.
    schema = kit.get("SNOWFLAKE_SCHEMA", "").strip()
    if not _is_placeholder(schema):
        lines.append(f"      schema: {yaml_quote(schema)}")
    return lines


def external_omop_values(kit: dict[str, str]) -> list[str]:
    """The ``omopDb:`` lines for an OMOP in a PostgreSQL outside the cluster: empty for any other trust.

    Raises:
        ValueError: The kit names an external PostgreSQL and Snowflake.
    """
    host = kit.get("OMOP_EXTERNAL_HOST", "").strip()
    if _is_placeholder(host):
        return []
    if kit.get("OMOP_BACKEND", "").strip() == "snowflake":
        raise ValueError("set OMOP_BACKEND=snowflake or OMOP_EXTERNAL_HOST, not both")
    lines = ["  enabled: false", "  external:", f"    host: {yaml_quote(host)}"]
    for kit_key, value_key in (("OMOP_EXTERNAL_PORT", "port"), ("OMOP_EXTERNAL_SSLMODE", "sslmode")):
        value = kit.get(kit_key, "").strip()
        if not _is_placeholder(value):
            lines.append(f"    {value_key}: {value}")
    return lines


def fl_client_key(internal_key: str) -> str:
    """The fl-client's key, derived as templates/secrets.yaml and the services' fl_client_key() do."""
    return hashlib.sha256(f"flip-fl-client:{internal_key}".encode()).hexdigest()


def build_secret_entries(kit: dict[str, str]) -> dict[str, str]:
    """Pick the per-trust secret keys the kit carries with real values."""
    entries: dict[str, str] = {}
    for kit_key, secret_key in KIT_TO_SECRET_KEY.items():
        value = kit.get(kit_key, "")
        if not _is_placeholder(value):
            entries[secret_key] = value
    return entries


def render_override(
    kit: dict[str, str], code: str, aws_region: str, trust_dir: Path | None = None, vocab_load: bool = True
) -> str:
    """Render the Helm values override (no secrets) from kit settings.

    Args:
        kit: The trust's kit file as a mapping.
        code: Trust CODE, used in the generated comments.
        aws_region: AWS region for the S3-backed Jobs.
        trust_dir: Directory a relative ``ACCESS_POLICY_FILE`` resolves against — the trust
            tree, which is what Compose's ``--project-directory trust`` does for its own
            mount of the same file. Only consulted when the kit names a document.
        vocab_load: Emit the ``omopDb.vocabLoad`` block for a staged ``OMOP_VOCAB_DIR``; False leaves
            the vocabulary load off even when the kit names a directory.

    Returns:
        str: The override file's contents.

    Raises:
        GovernanceDocumentError: If the kit's governance configuration cannot be deployed — an
            ``ACCESS_POLICY_FILE`` that cannot be read or is invalid, or a site privacy filter
            that is invalid or would be ignored by this trust's backend.
        ValueError: If ``TRUST_DATA_SEED`` is neither ``true`` nor ``false``.
    """
    trust_name = kit.get("TRUST_NAME", code)
    slot_number = kit.get("FL_KIT_SLOT_NUMBER", "").strip()
    hub_url = kit.get("CENTRAL_HUB_API_URL", "")
    fl_backend = kit.get("FL_BACKEND", "nvflare").strip() or "nvflare"
    # Where the operator staged the OMOP core vocabulary ON THE NODE (make stage-vocab, FLIP#923).
    # A still-scaffolded `<...>` value counts as unset: emitted, it would mount a path that does
    # not exist, and the vocab-load hook failing fails the whole release.
    vocab_dir = kit.get("OMOP_VOCAB_DIR", "").strip()
    if _is_placeholder(vocab_dir):
        vocab_dir = ""
    # Where the operator placed this trust's kit ON THE NODE: generate_values.kit_host_path, the path
    # the chart Makefile's stage-kit copies to (FLIP#2042), so one kit field serves both shapes.
    kit_host_path = _generate_values().kit_host_path(kit)

    lines = [
        "# ── Generated by sync_k8s_kit.py — DO NOT edit by hand ────────────────",
        f"# Per-deployment override for trust '{code}' (kit: trust/.env.{code}.<env>).",
        "# Contains no secrets — the per-trust keys live in the Kubernetes Secret,",
        "# patched into the cluster by the same sync-kit run. Regenerate by re-running",
        "#   make -C trust/deploy/helm sync-kit KIT=" + code + " HUB=<env>",
        "",
        f"trustName: {trust_name}",
    ]
    if slot_number:
        lines.append(f"trustNumber: {slot_number}")
    lines += [
        f"awsRegion: {aws_region}",
        f"flBackend: {fl_backend}",
        "",
    ]
    # The release this site runs (FLIP#1204): the kit's Hub-shared DOCKER_TAG pins every
    # FLIP-built image via global.image.tag. A dev kit (Hub-shared block commented out)
    # carries none, and the chart's per-service tags apply. `make upgrade-trust-k8s TAG=`
    # overrides this with --set at deploy time and site_upgrade.py rewrites the kit, so
    # the two stay in step.
    docker_tag = kit.get("DOCKER_TAG", "").strip()
    if docker_tag:
        lines += [
            "global:",
            "  image:",
            f"    tag: {docker_tag}",
            "",
        ]
    # The compose opt-outs (OMOP_DB_TAG / ORTHANC_TAG / XNAT_TAG) hold one image back from
    # the release pin; the chart's `image.pin` values are their Kubernetes twin.
    for kit_key, values_key in (("ORTHANC_TAG", "orthanc"), ("XNAT_TAG", "xnat")):
        pin = kit.get(kit_key, "").strip()
        if pin:
            lines += [f"{values_key}:", "  image:", f"    pin: {pin}", ""]
    # The FL client follows the kit's DOCKER_FL_TAG (as the compose stack does) only when it
    # names an immutable image the registry serves — vX.Y.Z or sha-…; a dev kit's locally
    # built `dev` or the floating `stag` leaves it on the release pin (generate_values.py
    # fl_client_pin applies the same rule).
    fl_tag = kit.get("DOCKER_FL_TAG", "").strip()
    # The port the fl-client dials: the site's own FL_EDGE_PORT_OVERRIDE (FLIP#2051), else the hub's
    # FL_EDGE_PORT, which differs from FL_SERVER_PORT behind an edge that remaps it (LZA staging dials
    # :8003, FLIP#1365); a kit synced before that carries no FL_EDGE_PORT.
    fl_port = (
        kit.get("FL_EDGE_PORT_OVERRIDE", "").strip()
        or kit.get("FL_EDGE_PORT", "").strip()
        or kit.get("FL_SERVER_PORT", "").strip()
    )
    fl_host = kit.get("NLB_SUBDOMAIN", "").strip()
    fl_client_pin = fl_tag if IMMUTABLE_IMAGE_TAG.match(fl_tag) else ""
    lines += [
        "trustApi:",
        "  env:",
        f"    CENTRAL_HUB_API_URL: {hub_url}",
    ]
    # The hub's key header, as the Compose trust-api gets it. Unset (a dev kit) or still a
    # placeholder, the chart's value stands.
    header = kit.get("TRUST_API_KEY_HEADER", "")
    if not _is_placeholder(header):
        lines.append(f"    TRUST_API_KEY_HEADER: {yaml_quote(header.strip())}")
    # The wrong-host self-check, passed on as is: trust-api warns on a placeholder, as on every shape.
    expected_trust_id = kit.get("EXPECTED_TRUST_ID", "").strip()
    if expected_trust_id:
        lines.append(f"    EXPECTED_TRUST_ID: {yaml_quote(expected_trust_id)}")
    lines.append("")

    # OMOP core vocabulary (FLIP#842/843): the licensed bundle cannot be mirrored
    # publicly, so the chart runs its vocab-load hook only when a staged bundle is
    # named — the chart default is empty, and a release installed without this
    # has NO vocabulary (cohort queries joining omop.concept return nothing).
    # The mock-data partition the seed hook loads (trustData.seed.sourceTrust). The chart falls back
    # to the slot number wrapped round the data's two partitions (FLIP#2234); a trust that wants a
    # particular one names it in its kit (SOURCE_TRUST, as for the Compose stack) — FLIP#1390.
    # A real trust turns the hook off with the kit's TRUST_DATA_SEED=false, as on Compose (FLIP#1687);
    # unset or true leaves the chart's value, and anything else is refused.
    seed = _kit_lib().trust_data_seed(kit)
    source_trust = kit.get("SOURCE_TRUST", "").strip()
    seed_values = ([] if seed else ["    enabled: false"]) + (
        [f'    sourceTrust: "{source_trust}"'] if source_trust else []
    )
    if seed_values:
        lines += ["trustData:", "  seed:", *seed_values, ""]

    # One omopDb block: YAML keeps the last of two, so a second one would drop the first's lines.
    omop_db = external_omop_values(kit)
    if omop_db_pin := kit.get("OMOP_DB_TAG", "").strip():
        omop_db += ["  image:", f"    pin: {omop_db_pin}"]
    if vocab_dir and vocab_load:
        omop_db += ["  vocabLoad:", f"    hostPath: {yaml_quote(vocab_dir)}"]
    if omop_db:
        lines += ["omopDb:", *omop_db, ""]

    # The chart does not fetch the participant kit — a trust holds no FLIP AWS
    # credentials, and the kit reaches the operator out-of-band (trust/README.md).
    # It is provisioned onto the node before the workload starts, so all the kit
    # override carries is where to find it. On kind, `make stage-kit` does:
    #   docker cp <kit>/. <cluster>-control-plane:/opt/flip/fl-kit/
    fl_section = [
        "flClient:",
        f"  kitHostPath: {kit_host_path}",
    ]
    if fl_client_pin:
        fl_section += ["  image:", f"    pin: {fl_client_pin}"]
    # The kit's FL_SITE_PRIVACY_* (FLIP#851) reach the chart's flClient.nvflare.sitePrivacy, as
    # they reach the Compose client, so check-governance's view of the filter is what runs.
    site_privacy = [
        (value_key, kit.get(kit_key, "").strip())
        for value_key, kit_key in (
            ("policy", "FL_SITE_PRIVACY_POLICY"),
            ("percentile", "FL_SITE_PRIVACY_PERCENTILE"),
            ("gamma", "FL_SITE_PRIVACY_GAMMA"),
        )
    ]
    nvflare = []
    if any(value for _, value in site_privacy):
        nvflare += ["    sitePrivacy:"]
        nvflare += [f'      {value_key}: "{value}"' for value_key, value in site_privacy if value]
    # NVFLARE reads the server port only from the kit's fed_client.json; fl-client-init writes it there.
    if fl_backend != "flower" and fl_port:
        nvflare += [f'    serverPort: "{fl_port}"']
    if nvflare:
        fl_section += ["  nvflare:", *nvflare]
    # A Flower SuperNode dials the same edge address the Compose client does.
    if fl_backend == "flower" and fl_host and fl_port:
        fl_section += ["  flower:", f'    superlink: "{fl_host}:{fl_port}"']
    lines += fl_section

    # The trust's own disclosure floor. The chart passed none before, so every chart-deployed
    # trust ran at the default 10 while check-governance validated against the kit's value.
    # Where OMOP lives travels in the same block: for Snowflake the chart then runs no omop-db.
    threshold = kit.get("COHORT_QUERY_THRESHOLD", "").strip()
    refresh_days = kit.get("COHORT_REFRESH_DAYS", "").strip()
    data_access = [f"  cohortQueryThreshold: {threshold}"] if threshold else []
    data_access += [f"  cohortRefreshDays: {refresh_days}"] if refresh_days else []
    data_access += omop_values(kit)
    if data_access:
        lines += ["", "dataAccessApi:", *data_access]

    # FL-server egress (FLIP#593 pt.3): the default-deny egress NetworkPolicy
    # drops the fl-client's outbound connection to the FL server unless its dial port
    # is allow-listed. The FL server sits behind an internet-facing NLB with
    # AWS-managed IPs that rotate on recreation (and DNS returns a reordered
    # subset), so pinning resolved /32s would relocate the very drift it tries to
    # fix. Instead emit a PORT-ONLY egress rule: add the dial port to
    # allowedEgressPorts (the template supports a no-CIDR port entry). This is
    # immune to NLB IP churn — K8s NetworkPolicy can't match DNS names anyway —
    # and re-running sync-kit regenerates it deterministically rather than
    # silently dropping a hand-added block and severing FL training.
    #
    # Helm replaces (not merges) list values across `-f` files, so the override's
    # allowedEgressPorts must restate the chart defaults (DNS/HTTP/HTTPS, kept in
    # sync with values.yaml) alongside the FL-server port — otherwise the
    # override would wipe the default egress allowlist.
    if fl_port:
        lines += [
            "",
            "networkPolicies:",
            "  # Restates the chart-default egress ports (values.yaml) plus the",
            "  # fl-client → fl-server port; Helm replaces this list wholesale.",
            "  allowedEgressPorts:",
            "    - port: 53",
            "      protocol: UDP",
            "    - port: 53",
            "      protocol: TCP",
            "    - port: 80",
            "      protocol: TCP",
            "    - port: 443",
            "      protocol: TCP",
            f"    - port: {fl_port}  # fl-client → fl-server (FL dial port)",
            "      protocol: TCP",
        ]

    # The trust's governance document (FLIP#1259). The kit names a *path* — the same
    # ACCESS_POLICY_FILE the Compose stack mounts — but a path on the deploy host means
    # nothing inside a pod, so what travels is the document itself, which the chart renders
    # into a read-only ConfigMap that data-access-api mounts and the FLARE fl-client's
    # governance-extract init container reads (the client itself sees its section only). A
    # relative path resolves against the trust tree, as Compose's --project-directory trust
    # resolves its own mount. Unreadable is a hard error rather than an omission: the release
    # would otherwise install clean and quietly keep the platform defaults the operator
    # believes their rules replaced.
    policy_ref = kit.get("ACCESS_POLICY_FILE", "").strip()
    policy_path: Path | None = None
    document = ""
    if policy_ref:
        policy_path = Path(policy_ref)
        if not policy_path.is_absolute():
            policy_path = ((trust_dir or Path("trust")) / policy_path).resolve()
        try:
            document = policy_path.read_text()
        except OSError as e:
            raise GovernanceDocumentError(
                f"ACCESS_POLICY_FILE={policy_ref!r} (resolved to {policy_path}) could not be read: {e}"
            ) from None
    fl_privacy_checksum = _validate_governance(kit, policy_path)
    if policy_path is not None:
        lines += ["", f"# The governance document itself, read from {policy_ref}:", "governance:"]
        if fl_privacy_checksum:
            # Rolls the fl-client only when its own section changes (templates/fl-client.yaml).
            lines.append(f"  flPrivacyChecksum: {fl_privacy_checksum}")
        lines.append("  document: |")
        lines += [f"    {line}" if line.strip() else "" for line in document.splitlines()]

    lines.append("")
    return "\n".join(lines)


def main(
    code: str,
    env: str,
    namespace: str,
    secret_name: str,
    output_dir: Path,
    aws_region: str,
    apply_secret: bool,
    write_override: bool = True,
    release_name: str | None = None,
    kit_file: Path | None = None,
    vocab_load: bool = True,
    kube_context: str = "",
    next_step: bool = True,
) -> None:
    release_name = release_name or derive_release_name(secret_name)
    repo_root = REPO_ROOT
    kit_path = kit_file or repo_root / "trust" / f".env.{code}.{env}"
    hub = "" if env == "development" else f" HUB={env}"

    print(f"🔧 Syncing K8s trust kit: {code}  (env={env})")
    print(f"   Kit file:  {kit_path}")
    print(f"   Namespace: {namespace}")
    print()

    if not kit_path.exists():
        print(f"❌ Kit file not found: {kit_path}")
        print("   Register the trust first:")
        print(f'     make new-trust TRUST_CODE={code} TRUST_NAME="..."')
        print(f"     make -C deploy/aws register-trusts KIT={code}{hub}")
        print(f"     make sync-trust-kit KIT={code}{hub}")
        sys.exit(1)

    kit = read_env_vars(kit_path)

    missing = [k for k in REQUIRED_KIT_KEYS if _is_placeholder(kit.get(k, ""))]
    if missing:
        print(f"❌ Kit {kit_path.name} is missing real values for: {', '.join(missing)}")
        print("   These come from registration + the Hub-shared block. Run:")
        print(f"     make -C deploy/aws register-trusts KIT={code}{hub}")
        print(f"     make sync-trust-kit KIT={code}{hub}")
        sys.exit(1)

    # ── 1. Patch the per-trust secrets into the cluster ──────────────────
    entries = build_secret_entries(kit)
    if apply_secret:
        ns_present = (
            subprocess.run(
                [*KUBECTL, "get", "ns", namespace],
                capture_output=True,
                text=True,
            ).returncode
            == 0
        )
        if ns_present:
            print("🔐 Patching per-trust secrets into the Kubernetes Secret…")
            # A rotated trust-internal key must reach the fl-client's derived key in the same
            # patch; the chart renders the same value, so the next upgrade agrees with it.
            cluster_entries = dict(entries)
            if "trust-internal-service-key" in entries:
                cluster_entries["trust-fl-client-key"] = fl_client_key(entries["trust-internal-service-key"])
            patch_k8s_secret(secret_name, namespace, cluster_entries, release_name)
            # Keep the chart's own view of these keys identical, or the next Helm 4
            # `upgrade` conflicts on them (server-side apply) — see align_values_secrets.
            try:
                realigned = align_values_secrets(output_dir / VALUES_SECRETS_NAME, entries)
            except ValuesSecretsError as e:
                print(f"❌ {e}")
                print("   The cluster Secret WAS patched; only the values file was left untouched.")
                print("   Fix the file and re-run this command — it is idempotent.")
                sys.exit(1)
            except OSError as e:
                # The write itself failed (read-only mount, full disk, no permission). The
                # same message matters even more here: the cluster is already patched, and
                # a bare traceback would not say so.
                print(f"❌ Could not write {output_dir / VALUES_SECRETS_NAME}: {e}")
                print("   The cluster Secret WAS patched; only the values file was left untouched.")
                print("   Fix the permissions or free the space and re-run — it is idempotent.")
                sys.exit(1)
            if realigned:
                # Static message on purpose: CodeQL's clear-text-logging query treats anything
                # derived from the secrets mapping, or a name containing "secret", as sensitive.
                print("  ✓ Realigned the kit-owned slots in values-secrets.yaml")  # pragma: allowlist secret
                print("    (so the next `helm upgrade` applies the same values and raises no SSA conflict)")
            print()
        else:
            print(f"ⓘ  Namespace '{namespace}' not found — skipping Secret patch.")
            print("   Deploy the chart first (it creates the namespace + Secret), then re-run.")
            print()
    else:
        print("ⓘ  --no-apply-secret: skipping the Kubernetes Secret patch.")
        print("   Per-trust secret fields would be patched.")
        print()

    # ── 2. Write the (secret-free) Helm values override ──────────────────
    rel_override = f"k8s-trust-{code}.yaml"
    if write_override:
        output_dir.mkdir(parents=True, exist_ok=True)
        override_path = output_dir / rel_override
        try:
            override = render_override(kit, code, aws_region, trust_dir=repo_root / "trust", vocab_load=vocab_load)
        except GovernanceDocumentError as e:
            print(f"❌ {e}")
            print("   Nothing was deployed. A relative ACCESS_POLICY_FILE resolves against trust/, as the")
            print("   Compose stack's --project-directory trust does. `make -C trust check-governance")
            print(f"   KIT={code}{hub}` validates the document and the kit's FL_SITE_PRIVACY_* in full.")
            sys.exit(1)
        except ValueError as e:
            print(f"❌ {e} (in {kit_path.name}). Nothing was deployed.")
            sys.exit(1)
        override_path.write_text(override)
        print(f"  ✓ Wrote values override: {override_path}")
        print()
        if next_step:
            # The cluster, namespace and release this run was pointed at, so the line works as printed.
            selectors = "".join(
                f" {name}={value}"
                for name, value, default in (
                    ("KUBE_CONTEXT", kube_context, ""),
                    ("NAMESPACE", namespace, "flip-trust"),
                    ("RELEASE_NAME", release_name, "trust-release"),
                )
                if value != default
            )
            print("─" * 64)
            print("📦 Deploy the chart (KIT= keeps the kit's platform values and seed switch, and patches its keys):")
            print(f"     make -C trust/deploy/helm deploy-trust-k8s KIT={code}{hub}{selectors}")
            print("─" * 64)
    else:
        # patch-kit-secrets: the last step of the deploy-trust-k8s the banner above recommends.
        print(f"ⓘ  --no-write-override: skipping override file write (existing {rel_override} preserved).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync a registered FLIP trust kit into the Kubernetes Helm deployment")
    parser.add_argument("--kit", required=True, help="Trust CODE (e.g. Trust_K8s, Trust_2)")
    parser.add_argument(
        "--env",
        default=None,
        help="Deployment env suffix (the trust/.env.<KIT>.<suffix> token: stag, prod or "
        "development). Default: $HUB, else development.",
    )
    parser.add_argument(
        "--kit-file",
        type=Path,
        default=None,
        help="Kit file to read (default: trust/.env.<KIT>.<env>); the chart Makefile passes the one it resolved",
    )
    parser.add_argument("--namespace", default="flip-trust", help="Kubernetes namespace")
    parser.add_argument(
        "--secret-name",
        default="trust-release-flip-trust-secrets",
        help="Chart-created Secret name (default for release 'trust-release')",
    )
    parser.add_argument(
        "--release-name",
        default=None,
        help="Helm release name for Secret ownership stamping (default: derived from --secret-name)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Directory for the generated values override",
    )
    parser.add_argument("--aws-region", default="eu-west-2", help="AWS region for S3 access")
    parser.add_argument(
        "--kube-context",
        default="",
        help="kubectl context to act on (default: kubectl's current context)",
    )
    parser.add_argument(
        "--no-apply-secret",
        dest="apply_secret",
        action="store_false",
        help="Only write the override; do not patch the Kubernetes Secret",
    )
    parser.add_argument(
        "--no-write-override",
        dest="write_override",
        action="store_false",
        help="Only patch the Kubernetes Secret; do not overwrite the values override file",
    )
    parser.add_argument(
        "--no-next-step",
        dest="next_step",
        action="store_false",
        help="Do not print the deploy command to run next (the caller is that deploy, or an upgrade)",
    )
    parser.add_argument(
        "--no-vocab-load",
        dest="vocab_load",
        action="store_false",
        help="Never turn on the omop-db vocab-load hook, whatever OMOP_VOCAB_DIR says (e.g. a managed node pool)",
    )
    args = parser.parse_args()
    if args.kube_context:
        KUBECTL += ["--context", args.kube_context]
    # Run directly, nothing else has checked the selector, so refuse what env_mode.mk refuses.
    if os.environ.get("PROD"):
        sys.exit("❌ PROD is replaced by HUB (FLIP#1479): unset PROD and pass HUB=prod or HUB=stag.")
    if os.environ.get("HUB", "") not in ("", "stag", "prod"):
        sys.exit(f"❌ HUB must be unset, stag or prod — got {os.environ['HUB']!r}.")

    main(
        code=args.kit,
        env=args.env or os.environ.get("HUB") or "development",
        namespace=args.namespace,
        secret_name=args.secret_name,
        output_dir=args.output_dir,
        aws_region=args.aws_region,
        apply_secret=args.apply_secret,
        write_override=args.write_override,
        release_name=args.release_name,
        kit_file=args.kit_file,
        vocab_load=args.vocab_load,
        kube_context=args.kube_context,
        next_step=args.next_step,
    )
