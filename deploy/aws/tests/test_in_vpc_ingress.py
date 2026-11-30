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

Requests to flip-api pass the edge (CloudFront, its WAF and its logs) on their way to the internal NLB's
web listener. A VPC-wide rule on either hop let anything in the VPC skip that edge, so each rule names the
security group of its one in-VPC caller: fl-server for flip-api's job callbacks, fl-api for the NLB's FL
listener (its FLARE admin kit dials the bare ``fl-server-net-1`` name, which resolves to the NLB).
"""

import re
from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_PROVIDER_DIR = Path(__file__).resolve().parent.parent
RULE = re.compile(r'resource "aws_security_group_rule" "(\w+)" \{(.*?)\n\}', re.DOTALL)


def _ingress_rules_on(security_group: str) -> dict[str, str]:
    """Every standalone ingress rule in the root that attaches to ``security_group``."""
    rules = {}
    for path in sorted(AWS_PROVIDER_DIR.glob("*.tf")):
        for name, body in RULE.findall(strip_comments(path.read_text())):
            target = re.search(r"(?<!source_)security_group_id\s*=\s*(\S+)", body)
            if target and target.group(1) == security_group and re.search(r'type\s*=\s*"ingress"', body):
                rules[name] = body
    return rules


def test_flip_api_admits_its_load_balancers_and_fl_server_never_a_cidr() -> None:
    rules = _ingress_rules_on("aws_security_group.ecs_flip_api.id")
    assert set(rules) == {
        "ecs_flip_api_ingress_alb_http",
        "ecs_flip_api_ingress_fl_server_http",
        "ecs_flip_api_ingress_internal_nlb",
    }, sorted(rules)
    for name, body in rules.items():
        assert "cidr_blocks" not in body, name
    callbacks = rules["ecs_flip_api_ingress_fl_server_http"]
    assert re.search(r"source_security_group_id\s*=\s*aws_security_group\.ecs_fl_server\.id", callbacks)


def test_the_callback_rule_is_replaced_without_a_gap() -> None:
    """The rule moves from a CIDR to a source SG, which replaces it: the new one must exist first."""
    source = strip_comments((AWS_PROVIDER_DIR / "ecs_sg.tf").read_text())
    rule = hcl_block(source, 'resource "aws_security_group_rule" "ecs_flip_api_ingress_fl_server_http"')
    assert re.search(r"create_before_destroy\s*=\s*true", rule), rule
    assert re.search(
        r"moved \{\s*from = aws_security_group_rule\.ecs_flip_api_ingress_vpc_http\s*"
        r"to   = aws_security_group_rule\.ecs_flip_api_ingress_fl_server_http\s*\}",
        source,
    )


def test_internal_nlb_admits_the_edge_path_and_fl_api_only() -> None:
    source = strip_comments((AWS_PROVIDER_DIR / "fl_ingress_lza.tf").read_text())
    module = hcl_block(source, 'module "fl_internal_nlb_security_group"')
    assert "vpc_cidr_block" not in module, module
    assert len(re.findall(r"cidr_blocks\s*=\s*var\.networking_ingress_cidrs\s*$", module, re.MULTILINE)) == 2
    # No networking CIDRs (a standalone apply) means no CIDR rules, never an open or empty one.
    assert "length(var.networking_ingress_cidrs) == 0 ? [] :" in module

    rules = _ingress_rules_on("module.fl_internal_nlb_security_group.security_group.id")
    assert set(rules) == {"fl_internal_nlb_ingress_fl_api"}, sorted(rules)
    fl_api = rules["fl_internal_nlb_ingress_fl_api"]
    assert re.search(r"source_security_group_id\s*=\s*aws_security_group\.ecs_fl_api\.id", fl_api)
    assert re.search(r"from_port\s*=\s*var\.FL_SERVER_PORT", fl_api)
    assert re.search(r"to_port\s*=\s*var\.FL_SERVER_PORT", fl_api)
