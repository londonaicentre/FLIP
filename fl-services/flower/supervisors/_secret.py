# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Hands a secret from the environment to a Flower process as a private file (#2162)."""

import os
import tempfile
from pathlib import Path


def write_secret_file(env_name: str) -> Path:
    """Write the value of an environment variable to a new file only its owner can read.

    Flower reads `--superexec-auth-secret-file` as exact raw bytes, so the value is written as it is,
    with no trailing newline.

    Args:
        env_name: The environment variable holding the secret.

    Returns:
        The path of the file, under the temporary directory (``$TMPDIR``), mode 0600.

    Raises:
        ValueError: If the variable is unset or empty.
    """
    value = os.environ.get(env_name, "")
    if not value:
        raise ValueError(f"{env_name} is not set")
    # mkstemp creates the file 0600, so the secret is never readable by anyone else, even briefly.
    fd, path = tempfile.mkstemp(prefix="flip-secret-")
    with os.fdopen(fd, "wb") as f:
        f.write(value.encode())
    return Path(path)
