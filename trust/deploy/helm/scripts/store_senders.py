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
"""Print a release's pacs.storeSenders as the comma-separated list the XNAT init job gets (FLIP#1143).

Reads ``helm get values --all -o json`` on stdin. A list value is joined, as the init job template joins it.
"""

import json
import sys


def store_senders(values: dict) -> str:
    """The sender whitelist a release configures, empty when it is off."""
    senders = (values.get("pacs") or {}).get("storeSenders") or ""
    if isinstance(senders, list):
        senders = ",".join(str(s) for s in senders)
    return ",".join(e.strip() for e in str(senders).split(",") if e.strip())


if __name__ == "__main__":
    print(store_senders(json.load(sys.stdin)))
