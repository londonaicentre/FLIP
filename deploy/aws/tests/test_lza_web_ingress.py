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

"""Static guards on the LZA web-ingress shape (FLIP#749).

The web leg is CloudFront (networking account) -> relay NLB -> firewall/TGW -> the
workload account's INTERNAL FL NLB on :443 -> flip-api. The NLB's per-subnet IPs are
assigned via subnet_mapping, so the networking side registers them once; there is no
ALB (its IPs rotate and needed a target-sync Lambda). Nothing in the runtime suites can
see this wiring, so the invariants are asserted over the ``.tf`` source:

* the internal NLB carries a ``web-listener`` on ``var.WEB_LISTENER_PORT`` forwarding
  to the flip-api target group, which is TCP and health-checked on ``/api/health``;
* that listener is TLS (FLIP#1797), with a policy that keeps TLS 1.2 and, without a
  zone, the certificate the platform issues into the account;
* every TLS policy in the stack offers post-quantum key exchange, and on stag the NLB logs
  the key exchange of each TLS connection (FLIP#2519);
* the flip-api ECS service registers with that target group;
* no ALB module or listener rule comes back;
* the SSM handoff no longer publishes an ALB DNS name (the networking relay must
  not be able to fall back to resolving a rotating address);
* every resource made unconditional by FLIP#1479 has a moved block from its old [0].
"""

import re
from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_PROVIDER_DIR = Path(__file__).resolve().parent.parent
FL_INGRESS_LZA_TF = (AWS_PROVIDER_DIR / "fl_ingress_lza.tf").read_text()
MAIN_TF = (AWS_PROVIDER_DIR / "main.tf").read_text()
ECS_SERVICES_TF = (AWS_PROVIDER_DIR / "ecs_services.tf").read_text()
ALL_TF = "\n".join(p.read_text() for p in AWS_PROVIDER_DIR.glob("*.tf"))

EXPECTED_ECS_TARGET_GROUP = "aws_lb_target_group.ecs_flip_api.arn"


def test_internal_nlb_has_web_listener_on_https_port():
    nlb = strip_comments(hcl_block(FL_INGRESS_LZA_TF, 'module "fl_server_internal_nlb"'))
    listener = hcl_block(nlb, '"web-listener"')
    assert re.search(r"port\s*=\s*var\.WEB_LISTENER_PORT", listener)
    assert EXPECTED_ECS_TARGET_GROUP in listener


def test_web_listener_is_tls_whatever_manage_dns_says():
    """manage_dns stays false on LZA, so it must not decide the protocol (FLIP#1797)."""
    nlb = strip_comments(hcl_block(FL_INGRESS_LZA_TF, 'module "fl_server_internal_nlb"'))
    listener = hcl_block(nlb, '"web-listener"')
    assert re.search(r'protocol\s*=\s*"TLS"', listener)
    assert re.search(r"certificate_arn\s*=\s*local\.web_listener_certificate_arn", listener)
    # The edge's VPC origin may offer only TLS 1.2, so a TLS 1.3-only policy could fail every handshake.
    assert re.search(r'ssl_policy\s*=\s*"ELBSecurityPolicy-TLS13-1-2-[^"]+"', listener)


def test_every_tls_policy_offers_post_quantum_key_exchange():
    """A recorded session must not be readable by a future quantum computer (FLIP#2519).

    Only the key exchange is at risk from harvest now, decrypt later, and only the ELB policies named
    -PQ- offer the hybrid X25519MLKEM768 on TLS 1.3, preferring it; a client without it gets X25519.
    """
    policies = re.findall(r'ssl_policy\s*=\s*"([^"]+)"', strip_comments(ALL_TF))
    assert policies, "no ssl_policy found: the TLS listeners moved, so this guard no longer sees them"
    classical = [policy for policy in policies if "-PQ-" not in policy]
    assert not classical, f"TLS policies without post-quantum key exchange: {classical}"


def test_web_listener_certificate_is_looked_up_only_without_a_zone():
    """On LZA the platform issues the certificate; with a zone this stack issues its own."""
    lookup = strip_comments(hcl_block(FL_INGRESS_LZA_TF, 'data "aws_acm_certificate" "web_listener"'))
    assert re.search(r"count\s*=\s*var\.manage_dns \? 0 : 1", lookup)
    assert re.search(r"domain\s*=\s*var\.hub_domain", lookup)
    assert re.search(r'statuses\s*=\s*\["ISSUED"\]', lookup)
    assert re.search(
        r"web_listener_certificate_arn\s*=\s*var\.manage_dns \? one\(aws_acm_certificate\.flip\[\*\]\.arn\)"
        r" : one\(data\.aws_acm_certificate\.web_listener\[\*\]\.arn\)",
        FL_INGRESS_LZA_TF,
    )


def test_flip_api_target_group_is_tcp_with_http_health_check():
    tg = strip_comments(hcl_block(MAIN_TF, 'resource "aws_lb_target_group" "ecs_flip_api"'))
    assert not re.search(r"^\s*count\s*=", tg, re.M), "the flip-api TG must not be gated"
    assert re.search(r'protocol\s*=\s*"TCP"', tg)
    assert re.search(r'name\s*=\s*"ecs-flip-api-lza"', tg), "the name the live states hold (ForceNew)"
    assert re.search(r'target_type\s*=\s*"ip"', tg)
    health = hcl_block(tg, "health_check")
    assert re.search(r'protocol\s*=\s*"HTTP"', health)
    assert re.search(r'path\s*=\s*"/api/health"', health)
    assert re.search(r'matcher\s*=\s*"200"', health)


def test_ecs_flip_api_registers_with_nlb_target_group():
    service = strip_comments(hcl_block(ECS_SERVICES_TF, 'resource "aws_ecs_service" "flip_api"'))
    lb = hcl_block(service, "load_balancer")
    assert EXPECTED_ECS_TARGET_GROUP in lb


def test_no_alb_or_public_nlb_comes_back():
    stripped = strip_comments(ALL_TF)
    for header in ('module "alb"', 'module "fl_server_nlb"', 'resource "aws_lb_listener_rule" "api_routing"'):
        assert header not in stripped, header
    assert "lza_managed_network" not in stripped


def test_nlb_security_group_admits_web_port_from_networking_ingress():
    sg = strip_comments(hcl_block(FL_INGRESS_LZA_TF, 'module "fl_internal_nlb_security_group"'))
    assert re.search(r"port\s*=\s*var\.WEB_LISTENER_PORT", sg)
    rules = re.findall(r"cidr_blocks\s*=\s*var\.networking_ingress_cidrs\s*$", sg, re.MULTILINE)
    assert len(rules) == 2, "both the FL and the web rule admit the relay path"


def test_flip_api_task_admits_the_internal_nlb():
    rule = strip_comments(
        hcl_block(FL_INGRESS_LZA_TF, 'resource "aws_security_group_rule" "ecs_flip_api_ingress_internal_nlb"')
    )
    assert "module.fl_internal_nlb_security_group.security_group.id" in rule
    assert "aws_security_group.ecs_flip_api.id" in rule
    assert re.search(r"from_port\s*=\s*local\.api_container_port", rule)


def test_ssm_handoff_publishes_nlb_dns_not_alb_dns():
    stripped = strip_comments(ALL_TF)
    assert "/flip/networking/alb_dns_name" not in stripped
    assert "/flip/networking/web_nlb_dns_name" in stripped
    assert 'resource "aws_security_group_rule" "alb_ingress_web_from_networking"' not in stripped


#: Addresses FLIP#1479 made unconditional: each was ``<address>[0]`` in both LZA states.
UNGATED = (
    "module.fl_internal_nlb_security_group",
    "aws_ssm_parameter.lza_fl_nlb_private_ips",
    "aws_ssm_parameter.lza_fl_port",
    "aws_ssm_parameter.lza_web_nlb_dns_name",
    "aws_ssm_parameter.lza_web_port",
    "aws_security_group_rule.ecs_fl_server_ingress_internal_nlb",
    "aws_security_group_rule.ecs_flip_api_ingress_internal_nlb",
    "aws_route53_zone.fl_server_bare_name",
    "aws_route53_record.fl_server_bare_name_apex",
    "aws_iam_role_policy.ecs_task_execution_ecr_pull_through",
)


def test_each_ungated_address_moves_from_its_old_index():
    """Without the moved block, dropping the count plans a destroy and recreate of a live LZA resource."""
    stripped = strip_comments(ALL_TF)
    for address in UNGATED:
        assert re.search(
            r"moved\s*\{\s*from\s*=\s*" + re.escape(address) + r"\[0\]\s*to\s*=\s*" + re.escape(address) + r"\s*\}",
            stripped,
        ), address


def test_nlb_access_logs_are_on_for_stag_only():
    """They record CloudFront's key exchange with the web-listener (FLIP#2519); prod keeps them off.

    The bucket is read off the bucket policy, so the policy that lets the NLB write is applied first.
    """
    logging_tf = strip_comments((AWS_PROVIDER_DIR / "s3_logging.tf").read_text())
    assert re.search(r'nlb_access_logs\s*=\s*var\.environment == "stag"', logging_tf)
    nlb = strip_comments(hcl_block(FL_INGRESS_LZA_TF, 'module "fl_server_internal_nlb"'))
    assert re.search(r"access_logs\s*=\s*local\.nlb_access_logs \?", nlb)
    assert "bucket = aws_s3_bucket_policy.flip_access_logs_https_only.bucket" in nlb
    policy = hcl_block(logging_tf, 'resource "aws_s3_bucket_policy" "flip_access_logs_https_only"')
    assert re.search(r"local\.nlb_access_logs \? \[", policy), "the delivery statements are not stag-only"
    assert "/${local.nlb_access_logs_prefix}/AWSLogs/${data.aws_caller_identity.current.account_id}/*" in policy
