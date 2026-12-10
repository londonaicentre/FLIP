# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#      http://www.apache.org/licenses/LICENSE-2.0
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Static guards on who inside the hub VPC reaches flip-api and the internal NLB (FLIP#2168).

Requests to flip-api should pass the edge (CloudFront, its WAF and its logs). VPC-wide rules on flip-api's
task port and on the internal NLB let anything in the VPC skip it, so in-VPC callers are named by security
group instead: fl-server on flip-api (job callbacks; on Flower also the ServerApp task, which runs the
ServerApp outside the SuperLink's container, #2162), and fl-api on the NLB's FL listener (its FLARE admin
kit dials the bare ``fl-server-net-1`` name, which resolves to the NLB).

The checks work on the whole root, so a rule added in another file, or written another way, still fails.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

AWS_PROVIDER_DIR = Path(__file__).resolve().parent.parent
FLIP_API_SG = "aws_security_group.ecs_flip_api.id"
NLB_SG = "module.fl_internal_nlb_security_group.security_group.id"
RULE_HEADER = re.compile(r'resource "aws_security_group_rule" "([\w-]+)"')


def _sources() -> dict[str, str]:
    return {path.name: strip_comments(path.read_text()) for path in sorted(AWS_PROVIDER_DIR.glob("*.tf"))}


def _ingress_rules_on(security_group: str) -> dict[str, str]:
    """Every standalone ingress rule in the root that attaches to ``security_group``."""
    rules = {}
    for source in _sources().values():
        for name in RULE_HEADER.findall(source):
            body = hcl_block(source, f'resource "aws_security_group_rule" "{name}"')
            target = re.search(r"(?<!source_)security_group_id\s*=\s*(\S+)", body)
            if target and target.group(1) == security_group and re.search(r'type\s*=\s*"ingress"', body):
                rules[name] = body
    return rules


def test_every_reference_to_the_two_groups_is_accounted_for() -> None:
    """A rule the discovery above cannot see (another resource type, a local, inline) still fails here."""
    allowed = {
        # flip-api SG: four ingress rules (one Flower-only), one egress rule, a source for RDS, RDS Proxy and
        # fl-api, two attachments (the service and the one-shot database role task).
        FLIP_API_SG: 4 + 1 + 3 + 2,
        # NLB SG: the fl-api rule, the two targets that admit it, its one attachment.
        NLB_SG: 1 + 2 + 1,
    }
    for group, expected in allowed.items():
        found = sum(source.count(group) for source in _sources().values())
        assert found == expected, f"{group}: {found} references, expected {expected}; account for the new one"


def test_no_ingress_written_outside_aws_security_group_rule() -> None:
    for name, source in _sources().items():
        assert "aws_vpc_security_group_ingress_rule" not in source, name
    flip_api_sg = hcl_block(_sources()["ecs_sg.tf"], 'resource "aws_security_group" "ecs_flip_api"')
    assert not re.search(r"^\s*ingress\b", flip_api_sg, re.MULTILINE), flip_api_sg


@pytest.mark.parametrize(
    ("file", "header", "attachment"),
    [
        ("ecs_services.tf", 'resource "aws_ecs_service" "flip_api"', FLIP_API_SG),
        ("fl_ingress_lza.tf", 'module "fl_server_internal_nlb"', NLB_SG),
    ],
)
def test_each_group_is_the_only_one_attached(file: str, header: str, attachment: str) -> None:
    """A second group on the task or the NLB would carry rules these checks never look at."""
    block = hcl_block(_sources()[file], header)
    assert re.search(rf"security_groups\s*=\s*\[{re.escape(attachment)}\]", block), block


def test_flip_api_admits_its_load_balancers_and_fl_server_never_a_cidr() -> None:
    rules = _ingress_rules_on(FLIP_API_SG)
    # alb_http: a leftover with no ALB behind it (main.tf); drop it here when the rule goes.
    assert set(rules) == {
        "ecs_flip_api_ingress_alb_http",
        "ecs_flip_api_ingress_fl_server_http",
        "ecs_flip_api_ingress_fl_serverapp_http",
        "ecs_flip_api_ingress_internal_nlb",
    }, sorted(rules)
    for name, body in rules.items():
        assert "cidr_blocks" not in body, name
        assert "prefix_list_ids" not in body, name
    callbacks = rules["ecs_flip_api_ingress_fl_server_http"]
    assert re.search(r"source_security_group_id\s*=\s*aws_security_group\.ecs_fl_server\.id", callbacks)
    assert re.search(r"from_port\s*=\s*local\.api_container_port", callbacks)
    assert re.search(r"to_port\s*=\s*local\.api_container_port", callbacks)
    # On Flower the callbacks come from the ServerApp task (#2162): Flower-only, same port, a group not a CIDR.
    serverapp = rules["ecs_flip_api_ingress_fl_serverapp_http"]
    assert re.search(r'count\s*=\s*var\.fl_backend\s*==\s*"flower"\s*\?\s*1\s*:\s*0', serverapp), serverapp
    assert re.search(r"source_security_group_id\s*=\s*aws_security_group\.ecs_fl_serverapp\[0\]\.id", serverapp)
    assert re.search(r"from_port\s*=\s*local\.api_container_port", serverapp)
    assert re.search(r"to_port\s*=\s*local\.api_container_port", serverapp)
    assert re.search(r"create_before_destroy\s*=\s*true", serverapp), serverapp


def test_the_callback_rule_is_replaced_without_a_gap() -> None:
    """A changed source replaces the rule: the new one must exist before the old one goes."""
    source = _sources()["ecs_sg.tf"]
    rule = hcl_block(source, 'resource "aws_security_group_rule" "ecs_flip_api_ingress_fl_server_http"')
    assert re.search(r"create_before_destroy\s*=\s*true", rule), rule
    # The FLIP#2168 rename; drop this assertion with the moved block.
    assert re.search(
        r"moved\s*\{\s*from\s*=\s*aws_security_group_rule\.ecs_flip_api_ingress_vpc_http\s*"
        r"to\s*=\s*aws_security_group_rule\.ecs_flip_api_ingress_fl_server_http\s*\}",
        source,
    )


def test_internal_nlb_cidr_rules_are_the_edge_path_only() -> None:
    module = hcl_block(_sources()["fl_ingress_lza.tf"], 'module "fl_internal_nlb_security_group"')
    rules = module[module.index("ingress_rules =") :]
    cidr_lines = re.findall(r"cidr_blocks\s*=\s*(.+)$", rules, re.MULTILINE)
    assert cidr_lines == ["var.networking_ingress_cidrs"] * 2, cidr_lines
    ports = re.findall(r"port\s*=\s*(\S+)", rules)
    assert sorted(ports) == ["var.FL_SERVER_PORT", "var.WEB_LISTENER_PORT"], ports
    assert "source_security_group_id" not in rules
    assert "prefix_list_ids" not in rules
    # No networking CIDRs (a standalone apply) means no rules, never an empty one the module refuses.
    assert re.search(r"length\(var\.networking_ingress_cidrs\)\s*==\s*0\s*\?\s*\[\]", module), module


def test_fl_api_reaches_the_nlb_fl_port_on_nvflare_only() -> None:
    rules = _ingress_rules_on(NLB_SG)
    assert set(rules) == {"fl_internal_nlb_ingress_fl_api"}, sorted(rules)
    fl_api = rules["fl_internal_nlb_ingress_fl_api"]
    assert re.search(r'count\s*=\s*var\.fl_backend\s*==\s*"nvflare"\s*\?\s*1\s*:\s*0', fl_api), fl_api
    assert re.search(r"source_security_group_id\s*=\s*aws_security_group\.ecs_fl_api\.id", fl_api)
    assert re.search(r"from_port\s*=\s*var\.FL_SERVER_PORT", fl_api)
    assert re.search(r"to_port\s*=\s*var\.FL_SERVER_PORT", fl_api)
