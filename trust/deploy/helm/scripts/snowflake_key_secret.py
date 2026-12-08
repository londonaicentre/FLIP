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

"""Write the Snowflake service user's private key as the Secret data-access-api mounts.

For a trust whose OMOP is in Snowflake (OMOP_BACKEND=snowflake in the kit). The kit names the key as a
path on this machine (SNOWFLAKE_PRIVATE_KEY_FILE; a relative one resolves against trust/), which means
nothing inside a pod, so the key itself travels: as `private-key`, with `passphrase` beside it when the
kit sets SNOWFLAKE_PRIVATE_KEY_PASSPHRASE. It is a Secret of its own, outside the release, so the key is
in no values file and no release record. Prints the Secret as YAML for `kubectl apply -f -`.

Usage:
    python3 scripts/snowflake_key_secret.py --kit-file <kit> --name <secret> --namespace <ns>
"""

from __future__ import annotations

import argparse
import base64
import re
import sys
from pathlib import Path

TRUST_DIR = Path(__file__).resolve().parents[3]
PEM_PRIVATE_KEY = re.compile(
    rb"-----BEGIN (?:ENCRYPTED )?PRIVATE KEY-----.+-----END (?:ENCRYPTED )?PRIVATE KEY-----", re.S
)


def read_kit(path: Path) -> dict[str, str]:
    """The kit's KEY=VALUE lines; the last line for a key wins and surrounding quotes are dropped."""
    kit: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            kit[key.strip()] = value.strip().strip("\"'")
    return kit


def secret_data(kit: dict[str, str], trust_dir: Path = TRUST_DIR) -> dict[str, bytes]:
    """The Secret's entries for this kit.

    Raises:
        ValueError: The kit does not read OMOP from Snowflake, names no key, or names a file that is
            not a PKCS#8 PEM private key (the only form the service loads).
    """
    if kit.get("OMOP_BACKEND", "").strip() != "snowflake":
        raise ValueError("the kit does not set OMOP_BACKEND=snowflake, so it has no Snowflake key to install")
    ref = kit.get("SNOWFLAKE_PRIVATE_KEY_FILE", "").strip()
    if not ref:
        raise ValueError("SNOWFLAKE_PRIVATE_KEY_FILE is not set: it names the service user's PEM private key")
    path = Path(ref).expanduser()
    if not path.is_absolute():
        path = trust_dir / path
    try:
        key = path.read_bytes()
    except OSError as e:
        raise ValueError(f"SNOWFLAKE_PRIVATE_KEY_FILE={ref!r} (resolved to {path}) could not be read: {e}") from None
    if not PEM_PRIVATE_KEY.search(key):
        raise ValueError(
            f"{path} is not a PKCS#8 PEM private key (-----BEGIN PRIVATE KEY----- or "  # pragma: allowlist secret
            "-----BEGIN ENCRYPTED PRIVATE KEY-----). Convert one with: openssl pkcs8 -topk8 -in <key> -out <file>"
        )
    data = {"private-key": key}
    passphrase = kit.get("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "")
    if passphrase:
        data["passphrase"] = passphrase.encode()
    return data


def render(name: str, namespace: str, data: dict[str, bytes]) -> str:
    """The Secret as YAML (keys and base64 need no quoting)."""
    lines = [
        "apiVersion: v1",
        "kind: Secret",
        "type: Opaque",
        "metadata:",
        f"  name: {name}",
        f"  namespace: {namespace}",
        "  labels:",
        "    app.kubernetes.io/component: data-access-api",
        "data:",
    ]
    lines += [f"  {key}: {base64.b64encode(value).decode()}" for key, value in sorted(data.items())]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kit-file", type=Path, required=True, help="the trust's kit file")
    parser.add_argument("--name", required=True, help="Secret name (dataAccessApi.omop.snowflake.keySecretName)")
    parser.add_argument("--namespace", required=True)
    args = parser.parse_args()

    if not args.kit_file.is_file():
        print(f"❌ no kit file at {args.kit_file}", file=sys.stderr)
        return 1
    try:
        data = secret_data(read_kit(args.kit_file))
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    sys.stdout.write(render(args.name, args.namespace, data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
