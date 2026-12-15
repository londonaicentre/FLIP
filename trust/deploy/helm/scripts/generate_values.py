#!/usr/bin/env python3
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
"""
generate_values.py - Env-to-Helm-values mapping script.

Reads a .env file and generates:
  - values-override.yaml  (non-sensitive Helm values)
  - values-secrets.yaml   (sensitive values, never printed to stdout)

Usage (from the repo root):
  python3 trust/deploy/helm/scripts/generate_values.py \\
      --env-file trust/.env.<CODE>.<env> \\
      --output-dir build --secrets-file trust/deploy/helm/values-secrets.yaml

values-override.yaml goes to the gitignored build/: the chart's own copy is tracked, and the deploy does not read
the generated one.

No third-party dependencies (stdlib only, like trust/deploy/scripts/trust_kit_lib.py, which reads the kit).
"""

import argparse
import json
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "scripts"))

import trust_kit_lib  # noqa: E402 — the one Python reader of a kit file

# Map of env-var name -> (YAML path as dotted key, is_sensitive)
ENV_VAR_MAP = {
    "CENTRAL_HUB_API_URL": ("trustApi.env.CENTRAL_HUB_API_URL", False),
    "TRUST_NAME": ("trustName", False),
    "TRUST_NUMBER": ("trustNumber", False),
    "AWS_REGION": ("awsRegion", False),
    "LOG_LEVEL": ("logLevel", False),
    "ENV": ("environment", False),
    "FL_BACKEND": ("flBackend", False),
    # FL_KIT_DIR is not mapped: build_values always renders flClient.kitHostPath (kit_host_path).
    "OMOP_VOCAB_DIR": ("omopDb.vocabLoad.hostPath", False),
    "TRUST_DATA_VERSION": ("trustData.version", False),
    # The release this site runs (FLIP#1204): the kit's Hub-shared DOCKER_TAG is the one
    # pin every FLIP-built image follows (templates/_helpers.tpl flip-trust.imageTag).
    # Absent from a dev kit (Hub-shared block commented out) → the chart's own tags apply.
    "DOCKER_TAG": ("global.image.tag", False),
    # The compose opt-outs (`${OMOP_DB_TAG:-${DOCKER_TAG}}` etc.), so a kit that holds one
    # image back from the release pin does so on Kubernetes too.
    "OMOP_DB_TAG": ("omopDb.image.pin", False),
    "ORTHANC_TAG": ("orthanc.image.pin", False),
    "XNAT_TAG": ("xnat.image.pin", False),
}

# The compose stack runs the FL client at DOCKER_FL_TAG outright; the chart follows it only
# when it names an immutable, pullable image — a release (vX.Y.Z) or a CI sha- tag. A dev
# kit's `dev` (a locally built tag) or the floating `stag` would otherwise pin a kind
# deployment to an image the registry never serves, so those leave the client on the
# release pin / the chart's own tag. Same shape as trust/deploy/scripts/site_upgrade.py's is_image_tag.
IMMUTABLE_IMAGE_TAG = re.compile(r"^(?:v\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.-]+)?|sha-[0-9a-f]{7})$")


def fl_client_pin(env: dict) -> str:
    """The kit's DOCKER_FL_TAG when it is an immutable image tag, else empty (no pin)."""
    tag = (env.get("DOCKER_FL_TAG") or "").strip()
    return tag if IMMUTABLE_IMAGE_TAG.match(tag) else ""


# The canonical FLIP kit path on the node: every shipped kit sets FL_KIT_DIR to it, the Ansible
# EC2/on-prem plays stage to it, and the chart Makefile's stage-kit falls back to it for a kit that sets
# neither FLIP_DATA_ROOT nor FL_KIT_DIR.
DEFAULT_KIT_HOST_PATH = "/opt/flip/fl-kit"


def kit_host_path(env: dict[str, str]) -> str:
    """flClient.kitHostPath for this kit, where the chart Makefile's stage-kit puts the kit and its deploys mount it.

    fl-kit/ under the kit's FLIP_DATA_ROOT (FLIP#2113), over FL_KIT_DIR, which every kit made from
    trust/.env.example sets. Without a root, FL_KIT_DIR, else DEFAULT_KIT_HOST_PATH. The Makefile's KIT_PATH reads
    the kit the same way (FLIP#2042), and both generators of a Helm override (this script and
    sync_k8s_kit.render_override) call this, so all three agree.
    """
    root = env.get("FLIP_DATA_ROOT", "").strip().rstrip("/")
    return f"{root}/fl-kit" if root else (env.get("FL_KIT_DIR", "").strip() or DEFAULT_KIT_HOST_PATH)


# The chart's credential slots, as (env var name, Secret key name) pairs. Both
# sides are identifiers; no value appears here, which is why the entries
# detect-secrets' keyword rule matches carry an inline pragma. Nothing in this
# file is ever a credential.
#
# The pairs are kept here, rather than inline in SECRET_VAR_MAP below, so that
# the "which slots are unfilled" report in main() can be built from a plain list
# of names that never held a value and cannot be confused - by a reader or by a
# static analyser - with the map the values are read into.
#
# No AWS slots: the fl-client holds no AWS credentials and never fetches its own
# kit (FLIP#965) — it is staged onto the node and mounted from flClient.kitHostPath.
# templates/secrets.yaml renders no s3-access-key-id / s3-secret-access-key /
# aws-session-token key, so a pair here would be a slot with nowhere to land, and
# test_chart_secrets.test_secret_var_map_targets_exist_in_the_secret_template
# fails on exactly that.
CHART_KEY_SLOTS = (
    ("AES_KEY_BASE64", "aes-key-base64"),
    ("TRUST_API_KEY", "trust-api-key"),  # pragma: allowlist secret
    ("TRUST_INTERNAL_SERVICE_KEY_HEADER", "trust-internal-service-key-header"),  # pragma: allowlist secret
    ("TRUST_INTERNAL_SERVICE_KEY", "trust-internal-service-key"),  # pragma: allowlist secret
    ("OMOP_POSTGRES_PASSWORD", "omop-postgres-password"),  # pragma: allowlist secret
    ("DATA_ACCESS_POSTGRES_PASSWORD", "data-access-postgres-password"),  # pragma: allowlist secret
    ("ORTHANC_REGISTERED_USERS", "orthanc-registered-users"),
    ("XNAT_ADMIN_PASSWORD", "xnat-admin-password"),  # pragma: allowlist secret
    ("XNAT_SERVICE_USER", "xnat-service-user"),
    ("XNAT_SERVICE_PASSWORD", "xnat-service-password"),  # pragma: allowlist secret
    ("XNAT_DATASOURCE_PASSWORD", "xnat-datasource-password"),  # pragma: allowlist secret
    ("XNAT_DATASOURCE_ADMIN_PASSWORD", "xnat-datasource-admin-password"),  # pragma: allowlist secret
    ("GRAFANA_ADMIN_PASSWORD", "grafana-admin-password"),  # pragma: allowlist secret
)

SECRET_VAR_MAP = dict(CHART_KEY_SLOTS)


def deep_set(d: dict[str, Any], key_path: str, value: Any) -> None:
    """Set a nested dict value from a dotted key path like 'a.b.c'."""
    parts = key_path.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def parse_env_file(path: str) -> dict[str, str]:
    """The kit file as every Python reader reads it (``trust_kit_lib.read_kit``); empty, with a warning, if absent."""
    if not os.path.isfile(path):
        print("WARNING: Env file not found: {}".format(path), file=sys.stderr)
        return {}
    return trust_kit_lib.read_kit(path)


def build_values(env: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """Build (values_overrides, secrets_dict) from parsed env vars."""
    overrides: dict[str, Any] = {}
    for env_var, (yaml_path, _) in ENV_VAR_MAP.items():
        if env_var not in env or not env[env_var]:
            continue
        val = env[env_var]
        # Normalise flBackend: accept any casing
        if env_var == "FL_BACKEND":
            val = val.lower().replace(" ", "")
        deep_set(overrides, yaml_path, val)

    # flClient.kitHostPath is `required` by the chart, so it is always rendered, never dropped like an absent value.
    deep_set(overrides, "flClient.kitHostPath", kit_host_path(env))
    if fl_client_pin(env):
        deep_set(overrides, "flClient.image.pin", fl_client_pin(env))

    secrets: dict[str, str] = {}
    for env_var, secret_key in SECRET_VAR_MAP.items():
        if env_var not in env or not env[env_var]:
            continue
        secrets[secret_key] = env[env_var]
    # A kit carries Orthanc's one user as ORTHANC_USERNAME/ORTHANC_PASSWORD; Compose builds the
    # same map from them (trust/deploy/compose/compose_trust.*.yml).
    user, password = env.get("ORTHANC_USERNAME"), env.get("ORTHANC_PASSWORD")
    if "orthanc-registered-users" not in secrets and user and password:
        secrets["orthanc-registered-users"] = json.dumps({user: password})
    return overrides, secrets


def yaml_quote(value: Any) -> str:
    """Return a YAML-safe quoted string for a scalar value."""
    # Python bool is a subclass of int; check type first.
    if isinstance(value, bool):
        return "true" if value else "false"
    s = str(value)
    needs_quoting = (
        not s
        or " " in s
        or "#" in s
        or ":" in s
        or s[0] in "'\""
        or s in ("true", "false", "yes", "no", "on", "off", "null", "~")
    )
    if needs_quoting:
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return '"{}"'.format(escaped)
    return s


def yaml_dump(data: Any, indent: int = 0) -> str:
    """Simple YAML serializer for dict/list/scalar structures (stdlib only)."""
    lines: list[str] = []
    prefix = "  " * indent
    if isinstance(data, dict):
        for key, val in data.items():
            k = str(key)
            if " " in k or ":" in k or "#" in k:
                k = '"{}"'.format(k)
            if isinstance(val, dict):
                lines.append("{}{}:".format(prefix, k))
                lines.append(yaml_dump(val, indent + 1))
            elif isinstance(val, list):
                lines.append("{}{}:".format(prefix, k))
                for item in val:
                    if isinstance(item, dict):
                        lines.append("{}  - ".format(prefix))
                        lines.append(yaml_dump(item, indent + 2))
                    else:
                        lines.append("{}  - {}".format(prefix, yaml_quote(item)))
            else:
                lines.append("{}{}: {}".format(prefix, k, yaml_quote(val)))
    elif isinstance(data, list):
        for item in data:
            lines.append("{}- {}".format(prefix, yaml_quote(item)))
    return "\n".join(lines)


def write_yaml(data: Any, path: str, permissions: int = 0o644) -> None:
    """Write a YAML file using the stdlib serializer with given file permissions."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, permissions)
    # os.open applies the mode only to a file it creates, and an existing one keeps its own: a 0644
    # values-secrets.yaml would stay world-readable. Set it before any content is written.
    os.fchmod(fd, permissions)
    with os.fdopen(fd, "w") as f:
        f.write(yaml_dump(data))
        f.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Helm values override file(s) from a .env file.")
    parser.add_argument(
        "--env-file",
        default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", ".env.development")),
        help="Path to the .env file (default: .env.development at the repo root)",
    )
    parser.add_argument(
        "--output-dir",
        default=".",
        help="Output directory for generated YAML files (default: current dir)",
    )
    parser.add_argument(
        "--secrets-file",
        default=None,
        help="Output path for secrets values file (default: <output-dir>/values-secrets.yaml)",
    )
    args = parser.parse_args()

    env = parse_env_file(args.env_file)
    if not env:
        print("ERROR: No env vars found. Exiting.", file=sys.stderr)
        sys.exit(1)

    overrides, secrets = build_values(env)

    if not overrides and not secrets:
        print("WARNING: No recognised env vars found in the file.", file=sys.stderr)
        sys.exit(0)

    # Write non-sensitive overrides (safe to echo path)
    overrides_path = os.path.join(args.output_dir, "values-override.yaml")
    write_yaml(overrides, overrides_path)
    print("Wrote non-sensitive overrides to: {}".format(overrides_path))

    # Write secrets file (never echo contents)
    secrets_path = args.secrets_file or os.path.join(args.output_dir, "values-secrets.yaml")
    if secrets:
        write_yaml({"secrets": {"create": True, "data": secrets}}, secrets_path, permissions=0o600)
        print("Wrote secrets values to: {} (permissions: 0o600)".format(secrets_path))
        print("WARNING: values-secrets.yaml contains sensitive data.", file=sys.stderr)
        print(
            "   Do not commit it. Inside this repository .gitignore already matches "
            "**/values-secrets.yaml; elsewhere, add the same rule.",
            file=sys.stderr,
        )

        # Say which slots the env file could not fill. templates/secrets.yaml omits
        # an empty key, so the pod that mounts it dies with CreateContainerConfigError
        # — better to hear it here than from a crash-looping container.
        unfilled = sorted(key for _env_var, key in CHART_KEY_SLOTS if key not in secrets)
        if unfilled:
            print(
                "WARNING: no value in the env file for: {}".format(", ".join(unfilled)),
                file=sys.stderr,
            )
            print(
                "   Fill by hand whichever your deployment needs — an omitted key fails the pod "
                "at container creation, not at render.",
                file=sys.stderr,
            )
    else:
        print("No secrets env vars found; no secrets file written.")

    # Print helm invocation hint
    print()
    print("---")
    chart_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    print("To deploy with the Makefile, which reads values-secrets.yaml from the chart directory and takes the")
    print("non-sensitive values from the kit itself (it does not read values-override.yaml):")
    if secrets and os.path.abspath(secrets_path) != os.path.join(chart_dir, "values-secrets.yaml"):
        print("  first move {} to {}/, or re-run with --output-dir {}".format(secrets_path, chart_dir, chart_dir))
    print("  make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>")
    print()
    print("To use with helm directly:")
    print("  helm upgrade --install trust-release . \\")
    print("    -f {} \\".format(overrides_path))
    if secrets:
        print("    -f {}".format(secrets_path))
    else:
        print("    # (no secrets file)")
    print()


if __name__ == "__main__":
    main()
