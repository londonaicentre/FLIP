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

"""Every hub task definition runs on ARM64 Fargate (FLIP#2199).

A task definition with no ``runtime_platform`` runs on x86, at the x86 price. The task definitions
are discovered from source, so one added later is covered without editing this file.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
TASK_DEFINITION = re.compile(r'resource "aws_ecs_task_definition" "(\w+)"')
ARM64 = re.compile(
    r'runtime_platform\s*\{\s*cpu_architecture\s*=\s*"ARM64"\s*operating_system_family\s*=\s*"LINUX"\s*\}'
)

TASK_DEFINITIONS = {
    name: hcl_block(source, match[0])
    for path in sorted(AWS_DIR.rglob("*.tf"))
    if ".terraform" not in path.parts
    for source in [strip_comments(path.read_text())]
    for match in TASK_DEFINITION.finditer(source)
    for name in [match[1]]
}


def test_discovery_finds_the_hub_task_definitions() -> None:
    assert {"flip_api", "fl_api_net_1", "fl_server_net_1", "fl_serverapp_net_1", "efs_provision"} <= set(
        TASK_DEFINITIONS
    )


@pytest.mark.parametrize("name", sorted(TASK_DEFINITIONS))
def test_task_definition_runs_on_arm64(name: str) -> None:
    assert ARM64.search(TASK_DEFINITIONS[name]), f"{name} sets no ARM64 runtime_platform"
