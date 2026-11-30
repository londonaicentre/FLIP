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
"""Print the newest published staging candidate of the trust chart, as ``vX.Y.Z-dev.N`` (FLIP#2173).

compose-ci-env.sh runs this when staging's AUTO_UPGRADE_TARGET_RELEASE is ``latest-candidate``.
It prints nothing when no candidate has been published yet: the hub then offers no target and the
trusts' agents skip. The chart is public, so the registry is read anonymously. Stdlib only.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request

REPOSITORY = "londonaicentre/charts/flip-trust"
CANDIDATE = re.compile(r"^(\d+)\.(\d+)\.(\d+)-dev\.(\d+)$")


def newest(tags: list[str]) -> str | None:
    """The highest ``X.Y.Z-dev.N`` among ``tags``, as a release tag, or None."""
    found = [(tuple(int(g) for g in m.groups()), tag) for tag in tags if (m := CANDIDATE.match(tag))]
    return f"v{max(found)[1]}" if found else None


def _get(url: str, token: str | None = None) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def published_tags() -> list[str]:
    token = _get(f"https://ghcr.io/token?scope=repository:{REPOSITORY}:pull")["token"]
    return _get(f"https://ghcr.io/v2/{REPOSITORY}/tags/list?n=10000", token).get("tags") or []


if __name__ == "__main__":
    print(newest(published_tags()) or "")
    sys.exit(0)
