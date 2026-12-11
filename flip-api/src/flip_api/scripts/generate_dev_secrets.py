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

"""Generate the development hub's own secrets into the environment file.

``POSTGRES_PASSWORD`` (the hub database's), ``AES_KEY_BASE64`` (the hub↔trust payload key) and
``ADMIN_USER_PASSWORD`` (the password every built-in dev user signs in with) are left as ``<placeholders>`` in
``.env.development.example``. A first ``make up`` copies the example and runs this. A value that is missing, empty
or still a placeholder is generated, and any other is kept: there is no ``--force``, because a new AES key
strands every trust registered with the old one.

Usage:
    make generate-dev-secrets
"""

import argparse
import base64
import secrets
import sys
from collections.abc import Callable
from pathlib import Path

from flip_api.scripts.env_utils import update_or_append, write_env_file

REPO_ROOT = Path(__file__).resolve().parents[4]

# token_urlsafe never yields `#` or `$`, which make would cut or expand in an included env file.
GENERATORS: dict[str, Callable[[], str]] = {
    "POSTGRES_PASSWORD": lambda: secrets.token_urlsafe(24),
    "AES_KEY_BASE64": lambda: base64.b64encode(secrets.token_bytes(32)).decode(),
    "ADMIN_USER_PASSWORD": lambda: secrets.token_urlsafe(18),
}


def effective_value(lines: list[str], name: str) -> str | None:
    """Return the value make and compose use for *name*: its last assignment in the file.

    Args:
        lines (list[str]): Lines of the environment file.
        name (str): Variable name to look up.

    Returns:
        str | None: The last assigned value, or None if the file never assigns it.
    """
    values = [line.split("=", 1)[1].strip() for line in lines if line.startswith(f"{name}=")]
    return values[-1] if values else None


def is_placeholder(value: str | None) -> bool:
    """Whether *value* is unset, empty or one of the example's ``<placeholders>``.

    Args:
        value (str | None): The value to test.

    Returns:
        bool: True if the value still needs generating.
    """
    return not value or (value.startswith("<") and value.endswith(">"))


def main() -> None:
    """Generate the missing development secrets and update the environment file.

    Raises:
        SystemExit: If the env file is missing.
    """
    parser = argparse.ArgumentParser(description="Generate the development hub's secrets in an environment file.")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=REPO_ROOT / ".env.development",
        help="Path to the environment file to update (default: .env.development)",
    )
    env_file: Path = parser.parse_args().env_file

    if not env_file.exists():
        print(f"Error: {env_file} not found.")
        sys.exit(1)

    lines = env_file.read_text().splitlines()
    generated = [name for name in GENERATORS if is_placeholder(effective_value(lines, name))]
    if not generated:
        print(f"Development secrets already set in {env_file.name}")
        return
    for name in generated:
        lines = update_or_append(lines, name, GENERATORS[name]())
    write_env_file(env_file, lines)
    print(f"Generated {', '.join(generated)} in {env_file.name}")
    if "ADMIN_USER_PASSWORD" in generated:
        print(f"Sign in to the UI with the ADMIN_USER_PASSWORD in {env_file.name}")


if __name__ == "__main__":
    main()
