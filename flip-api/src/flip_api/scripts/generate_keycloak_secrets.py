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

"""Generate the dev Keycloak's two secrets into the environment file.

``KEYCLOAK_ADMIN_PASSWORD`` is the Keycloak admin console's password, and ``KEYCLOAK_ADMIN_CLIENT_SECRET`` the
secret of the realm's ``flip-api-admin`` client, shared by the realm import and flip-api. The dev compose has no
default for either, so ``make up`` mints them before compose runs. An existing value is kept unless ``--force``,
except the old shipped defaults, which are replaced.

Usage:
    make generate-keycloak-secrets
    make generate-keycloak-secrets FORCE=1
"""

import argparse
import secrets
import sys
from pathlib import Path

from flip_api.scripts.env_utils import read_env_value, update_or_append, write_env_file

REPO_ROOT = Path(__file__).resolve().parents[4]

# Each secret, with the default the compose used to give it: a checkout that copied that value into its env file
# gets a fresh one too.
SECRETS = {
    "KEYCLOAK_ADMIN_PASSWORD": "admin",  # pragma: allowlist secret
    "KEYCLOAK_ADMIN_CLIENT_SECRET": "flip-dev-admin-secret",  # pragma: allowlist secret
}


def main() -> None:
    """Generate the missing Keycloak secrets and update the environment file.

    Raises:
        SystemExit: If the env file is missing.
    """
    parser = argparse.ArgumentParser(description="Generate the dev Keycloak secrets in an environment file.")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=REPO_ROOT / ".env.development",
        help="Path to the environment file to update (default: .env.development)",
    )
    parser.add_argument("--force", action="store_true", help="Regenerate both secrets even if they are set.")
    args = parser.parse_args()
    env_file: Path = args.env_file

    if not env_file.exists():
        print(f"Error: {env_file} not found.")
        sys.exit(1)

    lines = env_file.read_text().splitlines()
    minted = []
    for name, old_default in SECRETS.items():
        current = read_env_value(lines, name)
        if current and current != old_default and not args.force:
            continue
        lines = update_or_append(lines, name, secrets.token_urlsafe(32))
        minted.append(name)

    if not minted:
        print(f"Keycloak secrets already set in {env_file.name}")
        return
    write_env_file(env_file, lines)
    print(f"Generated {', '.join(minted)} in {env_file.name}")


if __name__ == "__main__":
    main()
