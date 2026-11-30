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

"""Static guard: a security group an ECS service runs in can be replaced while the task holds it (FLIP#2093).

v0.16.0's production apply changed ``ecs_fl_api``'s description, which AWS cannot do in place. Under
a fixed ``name`` Terraform deleted the old group first: its rules went, the delete failed on the
running task's network interface, and flip-api could not reach the FL API until the service was
scaled down by hand. A group a service runs in therefore needs:

* ``name_prefix``, not ``name``, so its replacement can exist beside it;
* ``create_before_destroy``, so the service moves onto the replacement before the old group goes;

and every ``aws_security_group_rule`` that names it needs ``create_before_destroy`` too, or the old
rules are deleted before the replacement exists.

Groups and rules are discovered from source, so a fourth service is covered without editing this file.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

AWS_PROVIDER_DIR = Path(__file__).resolve().parent.parent

SERVICE_HEADER = re.compile(r'resource\s+"aws_ecs_service"\s+"([A-Za-z0-9_-]+)"')
RULE_HEADER = re.compile(r'resource\s+"aws_security_group_rule"\s+"([A-Za-z0-9_-]+)"')
SERVICE_GROUP = re.compile(r"aws_security_group\.([A-Za-z0-9_-]+)\.id")
CREATE_BEFORE_DESTROY = re.compile(r"create_before_destroy\s*=\s*true")

# The services' groups discovery must find, so a rename that breaks the scan fails here.
EXPECTED_GROUPS = {"ecs_flip_api", "ecs_fl_api", "ecs_fl_server"}


def _sources() -> dict[str, str]:
    return {
        str(p.relative_to(AWS_PROVIDER_DIR)): strip_comments(p.read_text())
        for p in sorted(AWS_PROVIDER_DIR.rglob("*.tf"))
        if ".terraform" not in p.parts
    }


def _service_groups() -> set[str]:
    groups = set()
    for source in _sources().values():
        for name in SERVICE_HEADER.findall(source):
            network = hcl_block(hcl_block(source, f'resource "aws_ecs_service" "{name}"'), "network_configuration")
            groups.update(SERVICE_GROUP.findall(network))
    return groups


def _group_body(group: str) -> tuple[str, str]:
    header = f'resource "aws_security_group" "{group}"'
    for path, source in _sources().items():
        if header in source:
            return path, hcl_block(source, header)
    raise AssertionError(f"{header} not found")


def _rules_naming(groups: set[str]) -> list[tuple[str, str, str]]:
    """Return ``(path, rule name, body)`` for every rule whose target or source is one of ``groups``."""
    found = []
    for path, source in _sources().items():
        for name in RULE_HEADER.findall(source):
            body = hcl_block(source, f'resource "aws_security_group_rule" "{name}"')
            if set(SERVICE_GROUP.findall(body)) & groups:
                found.append((path, name, body))
    return found


def _lifecycle(body: str) -> str:
    return hcl_block(body, "lifecycle") if re.search(r"^\s*lifecycle\s*\{", body, re.MULTILINE) else ""


def test_discovery_finds_the_service_groups() -> None:
    assert EXPECTED_GROUPS <= _service_groups()


@pytest.mark.parametrize("group", sorted(_service_groups()))
def test_service_group_is_replaced_create_first(group: str) -> None:
    path, body = _group_body(group)
    assert re.search(r"^\s*name_prefix\s*=", body, re.MULTILINE), (
        f'{path}: aws_security_group "{group}" has a fixed name, so its replacement cannot be created '
        "beside it (FLIP#2093)"
    )
    assert CREATE_BEFORE_DESTROY.search(_lifecycle(body)), (
        f'{path}: aws_security_group "{group}" lacks create_before_destroy, so a replacement deletes it '
        "first and fails on the running task's interface (FLIP#2093)"
    )


@pytest.mark.parametrize(
    ("path", "name", "body"),
    [pytest.param(path, name, body, id=f"{path}:{name}") for path, name, body in _rules_naming(_service_groups())],
)
def test_rule_naming_a_service_group_is_replaced_create_first(path: str, name: str, body: str) -> None:
    assert CREATE_BEFORE_DESTROY.search(_lifecycle(body)), (
        f'{path}: aws_security_group_rule "{name}" names an ECS service group but lacks '
        "create_before_destroy, so a replacement of that group deletes it first (FLIP#2093)"
    )
