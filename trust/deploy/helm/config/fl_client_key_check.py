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

"""Refuse an upgrade whose fl-client could not start: the trust Secret must carry the fl-client's key.

The fl-client reads `trust-fl-client-key`, the hex SHA-256 of `flip-fl-client:<trust-internal-service-key>`.
The chart renders it into a Secret it owns. A Secret kept outside the release (an operator's
`secrets.existingName`, an auto-upgrade trust's) is not the chart's to change, and an upgrade onto
one without the entry leaves the fl-client pod in CreateContainerConfigError. This runs as a
pre-install and pre-upgrade hook over the Secret's two entries, mounted as files, and fails the
hook, and with it the upgrade, before anything is changed.

Standard library only. The values are compared, never printed.
"""

from __future__ import annotations

import hashlib
import hmac
import sys
from pathlib import Path

FIX = (
    "Run `make -C trust/deploy/helm apply-trust-secret KIT=<CODE> HUB=<env>` from this release's checkout, "
    "or set the entry in your own Secret to the hex SHA-256 of `flip-fl-client:<trust-internal-service-key>`. "
    "Then upgrade again."
)


def _read(path: Path) -> str:
    return path.read_text() if path.is_file() else ""


def check(secret_dir: Path) -> str:
    """Why the Secret mounted at ``secret_dir`` cannot start the fl-client; empty when it can."""
    internal_key = _read(secret_dir / "trust-internal-service-key")
    fl_client_key = _read(secret_dir / "trust-fl-client-key")
    if not internal_key:
        return "the trust Secret has no `trust-internal-service-key`."
    if not fl_client_key:
        return f"the trust Secret has no `trust-fl-client-key`, which the fl-client reads. {FIX}"
    expected = hashlib.sha256(f"flip-fl-client:{internal_key}".encode()).hexdigest()
    if not hmac.compare_digest(fl_client_key.encode(), expected.encode()):
        return (
            "the trust Secret's `trust-fl-client-key` was not derived from its `trust-internal-service-key` "
            f"(rotated without it?), so imaging-api and data-access-api would refuse the fl-client. {FIX}"
        )
    return ""


def main(argv: list[str]) -> int:
    problem = check(Path(argv[1]))
    if problem:
        print(f"❌ {problem}", file=sys.stderr)
        return 1
    print("✓ the trust Secret carries the fl-client's key")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
