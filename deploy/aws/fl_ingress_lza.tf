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

# Ingress plumbing (FLIP#749 WP3), the workload-account half of the
# two-tier design proven end-to-end by the e2e harness (FLIP#829/#830), from
# which this file is ported:
#
#   FL:  trust FL client → internet-facing edge NLB :{FL_SERVER_PORT}
#        (networking account) → central firewall → TGW → the INTERNAL NLB
#        below → fl-server ECS task. An internet-facing NLB is impossible
#        in-account (no IGW + VPC BPA); this internal NLB is the STATIC-IP anchor —
#        its per-subnet IPs are assigned (not discovered) via subnet_mapping,
#        so the networking account registers them once, with no sync
#        machinery.
#   Web: CloudFront + WAF → relay NLB (networking account) → firewall → TGW
#        → the SAME internal NLB below on :{WEB_LISTENER_PORT} → flip-api ECS task.
#        There is no ALB: ALB IPs rotate, which forced the networking account
#        to run a target-sync Lambda per environment; the NLB's assigned IPs do
#        not, so the relay registers them once — the FL leg's contract, shared
#        by both legs.

# Per-subnet detail for the static IP assignment below. Read at plan time
# (the subnets pre-exist), unlike an ENI-discovery data source, which would
# defer to apply and break for_each on the first plan.
data "aws_subnet" "lza_app" {
  for_each = toset(data.aws_subnets.lza_app.ids)
  id       = each.value
}

# The prod VPC's TGW attachment — read to filter the PUBLISHED FL NLB IPs to
# AZs whose return path exists (AWS drops TGW traffic in AZs where the
# attachment has no ENI). Since lza#45 the attachment spans both AZs, so this
# publishes everything today; the filter keeps a future third AZ from being
# registered before its attachment subnet lands.
data "aws_ec2_transit_gateway_vpc_attachment" "lza" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.lza.id]
  }

  filter {
    name   = "state"
    values = ["available"]
  }
}

data "aws_subnet" "lza_tgw_attachment" {
  for_each = toset(data.aws_ec2_transit_gateway_vpc_attachment.lza.subnet_ids)
  id       = each.value
}

locals {
  # The FL NLB's private IPs are ASSIGNED via subnet_mapping rather than
  # discovered from its ENIs afterwards: known at plan time, stable by
  # construction, and publishable to the networking account before apply.
  # One map is the static-IP contract with the networking account; the
  # subnet_mapping and both published lists derive from it, so the address a
  # subnet gets is written in exactly one place.
  lza_fl_nlb_ip_by_subnet = {
    for id in local.app_subnet_ids : id => cidrhost(data.aws_subnet.lza_app[id].cidr_block, var.lza_fl_nlb_host_num)
  }

  lza_fl_nlb_private_ips = values(local.lza_fl_nlb_ip_by_subnet)

  lza_tgw_attachment_azs = distinct([
    for s in values(data.aws_subnet.lza_tgw_attachment) : s.availability_zone
  ])

  lza_fl_nlb_published_ips = [
    for id, ip in local.lza_fl_nlb_ip_by_subnet : ip
    if contains(local.lza_tgw_attachment_azs, data.aws_subnet.lza_app[id].availability_zone)
  ]

  web_listener_certificate_arn = var.manage_dns ? one(aws_acm_certificate.flip[*].arn) : one(data.aws_acm_certificate.web_listener[*].arn)
}

# The web listener's certificate where this stack keeps no zone: the platform
# issues it into the account and validates it in the zone it keeps
# (aicentre-lza-iac#99), so it must be ISSUED before the first apply. A missing
# or pending certificate fails the plan here.
data "aws_acm_certificate" "web_listener" {
  count = var.manage_dns ? 0 : 1

  domain      = var.hub_domain
  statuses    = ["ISSUED"]
  most_recent = true
}

module "fl_internal_nlb_security_group" {
  source      = "./modules/secgroup"
  name        = "flip-fl-internal-nlb-sg"
  vpc_id      = local.vpc_id
  description = "Internal FL NLB - FL TCP from the networking-account edge path and in-VPC callers"
  # Only the networking account's edge path, no VPC-wide range (FLIP#2168): an in-VPC caller
  # would otherwise skip the edge (CloudFront's WAF and logs for web, the central firewall for
  # FL). fl-api, the one in-VPC caller, gets a rule naming its security group below. No CIDRs
  # (a standalone apply) means no rules, since the module refuses a rule without a source.
  ingress_rules = length(var.networking_ingress_cidrs) == 0 ? [] : [
    {
      # The edge-NLB → firewall → TGW path, and a site-to-site VPN's. A VPN trust sends its
      # API polling through the tunnel too, so the range its traffic arrives from belongs in
      # networking_ingress_cidrs, which both rules share.
      port        = var.FL_SERVER_PORT
      description = "FL TCP from the networking-account edge NLB path"
      cidr_blocks = var.networking_ingress_cidrs
    },
    {
      # Web leg: the networking-account relay NLB (CloudFront VPC origin →
      # relay → firewall → TGW) dials the internal NLB's web listener, as does a
      # VPN trust's trust-api through the tunnel.
      port        = var.WEB_LISTENER_PORT
      description = "Web from the networking-account relay NLB path"
      cidr_blocks = var.networking_ingress_cidrs
    }
  ]
  tags = { FlipSG = "true" }
}

# fl-api's FLARE admin kit dials the bare `fl-server-net-1` name, which resolves to this NLB
# (fl_server_bare_name below), so fl-api is the one in-VPC caller of the FL listener. NVFLARE
# only: Flower's fl-api reaches the SuperLink over Cloud Map.
resource "aws_security_group_rule" "fl_internal_nlb_ingress_fl_api" {
  count                    = var.fl_backend == "nvflare" ? 1 : 0
  type                     = "ingress"
  description              = "FLARE admin from fl-api task (bare fl-server-net-1 name)"
  from_port                = var.FL_SERVER_PORT
  to_port                  = var.FL_SERVER_PORT
  protocol                 = "tcp"
  security_group_id        = module.fl_internal_nlb_security_group.security_group.id
  source_security_group_id = aws_security_group.ecs_fl_api.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

module "fl_server_internal_nlb" {
  source             = "terraform-aws-modules/alb/aws"
  version            = "~> 10.0"
  name               = "flip-fl-internal-nlb"
  load_balancer_type = "network"
  vpc_id             = local.vpc_id
  internal           = true

  # Static private IP per subnet (see local.lza_fl_nlb_ip_by_subnet above).
  subnet_mapping = [
    for id, ip in local.lza_fl_nlb_ip_by_subnet : {
      subnet_id            = id
      private_ipv4_address = ip
    }
  ]

  create_security_group = false
  security_groups       = [module.fl_internal_nlb_security_group.security_group.id]

  # Stag only (s3_logging.tf). The bucket is read off the bucket policy so the policy that lets the
  # NLB write is in place first: AWS checks it when logging is turned on.
  access_logs = local.nlb_access_logs ? {
    bucket = aws_s3_bucket_policy.flip_access_logs_https_only.bucket
    prefix = local.nlb_access_logs_prefix
  } : null
  # Security Hub ELB.6 (FLIP#1796). The networking account registers this NLB's static IPs, so a
  # change that would replace it fails the apply instead; turn this off first to replace or destroy it.
  enable_deletion_protection = true

  # Forwards to the standalone Fargate TGs in main.tf, not the module's
  # target_groups map — same rationale as
  # aws_lb_target_group.ecs_fl_server_tcp there.
  listeners = {
    "fl-server-tcp-listener" = {
      port     = var.FL_SERVER_PORT
      protocol = "TCP"
      forward = {
        target_group_arn = aws_lb_target_group.ecs_fl_server_tcp.arn
      }
    }

    # Web leg (FLIP#749): CloudFront's relay dials this listener. TLS
    # (FLIP#1797): the relay passes it through, so the client is CloudFront's
    # VPC origin, which must be https-only (aicentre-lza-iac ingress_web.tf,
    # origin_tls). Its origin_ssl_protocols names a minimum, TLS 1.2, and
    # CloudFront negotiates TLS 1.3 with an origin that offers it, so the policy
    # offers both. A -PQ- policy (FLIP#2519): on TLS 1.3 it prefers the hybrid
    # post-quantum key exchange X25519MLKEM768. TLS ends here: the hop to the
    # task stays HTTP, like fl-server's job callbacks on the same port.
    "web-listener" = {
      port            = var.WEB_LISTENER_PORT
      protocol        = "TLS"
      certificate_arn = local.web_listener_certificate_arn
      ssl_policy      = "ELBSecurityPolicy-TLS13-1-2-Res-PQ-2025-09"
      forward = {
        target_group_arn = aws_lb_target_group.ecs_flip_api.arn
      }
    }
  }

  target_groups = {}
}

# SSM handoff parameters — the contract with the networking account's edge
# configuration (aicentre-lza-iac), replacing the e2e harness's
# /flip-e2e/networking/ prefix with the real one.
resource "aws_ssm_parameter" "lza_fl_nlb_private_ips" {
  # checkov:skip=CKV2_AWS_34:non-secret networking value read CROSS-ACCOUNT by the networking account's edge stack (aicentre-lza-iac) — an AWS-managed CMK cannot be decrypted from another account
  name        = "/flip/networking/fl_nlb_private_ips"
  description = "Internal NLB static private IPs (comma-separated, assigned via subnet_mapping so they are stable by construction; TGW-reachable AZs only) - registered ONCE as IP targets on the networking account's edge NLB FL listener AND its web relay target group"
  type        = "StringList"
  value       = join(",", local.lza_fl_nlb_published_ips)
}

resource "aws_ssm_parameter" "lza_fl_port" {
  # checkov:skip=CKV2_AWS_34:non-secret networking value read CROSS-ACCOUNT by the networking account's edge stack (aicentre-lza-iac) — an AWS-managed CMK cannot be decrypted from another account
  name        = "/flip/networking/fl_port"
  description = "Workload-side FL ingress port (internal NLB listener) - consumed by the networking account's edge configuration"
  type        = "String"
  value       = tostring(var.FL_SERVER_PORT)
}

resource "aws_ssm_parameter" "lza_web_nlb_dns_name" {
  # checkov:skip=CKV2_AWS_34:non-secret networking value read CROSS-ACCOUNT by the networking account's edge stack (aicentre-lza-iac) — an AWS-managed CMK cannot be decrypted from another account
  name        = "/flip/networking/web_nlb_dns_name"
  description = "Internal NLB DNS name - informational; the networking-account edge does not consume it - it targets the static IPs in fl_nlb_private_ips"
  type        = "String"
  value       = module.fl_server_internal_nlb.dns_name
}

resource "aws_ssm_parameter" "lza_web_port" {
  # checkov:skip=CKV2_AWS_34:non-secret networking value read CROSS-ACCOUNT by the networking account's edge stack (aicentre-lza-iac) — an AWS-managed CMK cannot be decrypted from another account
  name        = "/flip/networking/web_port"
  description = "Workload-side web ingress port (the internal NLB's TLS web listener) - the relay NLB's target port on the networking side"
  type        = "String"
  value       = tostring(var.WEB_LISTENER_PORT)
}

# Task-side admission for the internal NLB: without it the fl-server task admits
# nothing on its FL port -- the NLB's health checks park the target at unhealthy
# and ECS churns replacements forever.
resource "aws_security_group_rule" "ecs_fl_server_ingress_internal_nlb" {
  type        = "ingress"
  description = "gRPC from the internal FL NLB (edge-relayed FL clients + health checks)"
  # Backend-dependent container port (Flower: the fleet proxy's 9092, FLIP#1517) -- the
  # NLB forwards its FL_SERVER_PORT listener here.
  from_port                = local.fl_server_container_port
  to_port                  = local.fl_server_container_port
  protocol                 = "tcp"
  source_security_group_id = module.fl_internal_nlb_security_group.security_group.id
  security_group_id        = aws_security_group.ecs_fl_server.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

# Same admission for flip-api: the internal NLB's web listener (relayed
# CloudFront traffic + its HTTP health checks) reaches the task on the API
# port. Without it the TG parks the task unhealthy exactly as the fl-server
# rule above describes.
resource "aws_security_group_rule" "ecs_flip_api_ingress_internal_nlb" {
  type                     = "ingress"
  description              = "HTTP from the internal NLB web listener (edge-relayed CloudFront traffic + health checks)"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  source_security_group_id = module.fl_internal_nlb_security_group.security_group.id
  security_group_id        = aws_security_group.ecs_flip_api.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

# The FLARE admin kit (provisioned from net-1_project_prod.yml) targets the
# bare host `fl-server-net-1` — a SAN on the server cert alongside the public
# FQDN. The LZA-managed VPC cannot carry a flip.local DHCP search domain, and Fargate's awsvpc
# network mode rejects extraHosts — so publish the bare name as a
# single-label private hosted zone whose apex A records are the internal FL
# NLB's deterministic static IPs. A bare-name lookup exhausts the VPC search
# domains and then matches this zone's apex, landing on the NLB → fl-server.
resource "aws_route53_zone" "fl_server_bare_name" {
  name    = "fl-server-net-1"
  comment = "LZA: resolve the NVFLARE admin kit's bare fl-server host inside the workload VPC (FLIP#749)"

  vpc {
    vpc_id = local.vpc_id
  }
}

resource "aws_route53_record" "fl_server_bare_name_apex" {
  zone_id = aws_route53_zone.fl_server_bare_name.zone_id
  name    = "fl-server-net-1"
  type    = "A"
  ttl     = 60
  records = local.lza_fl_nlb_private_ips
}

# FLIP#1479: unconditional now that LZA is the only network, so each address loses
# its [0]. Safe to remove once both LZA states have been applied.
moved {
  from = module.fl_internal_nlb_security_group[0]
  to   = module.fl_internal_nlb_security_group
}

moved {
  from = aws_ssm_parameter.lza_fl_nlb_private_ips[0]
  to   = aws_ssm_parameter.lza_fl_nlb_private_ips
}

moved {
  from = aws_ssm_parameter.lza_fl_port[0]
  to   = aws_ssm_parameter.lza_fl_port
}

moved {
  from = aws_ssm_parameter.lza_web_nlb_dns_name[0]
  to   = aws_ssm_parameter.lza_web_nlb_dns_name
}

moved {
  from = aws_ssm_parameter.lza_web_port[0]
  to   = aws_ssm_parameter.lza_web_port
}

moved {
  from = aws_security_group_rule.ecs_fl_server_ingress_internal_nlb[0]
  to   = aws_security_group_rule.ecs_fl_server_ingress_internal_nlb
}

moved {
  from = aws_security_group_rule.ecs_flip_api_ingress_internal_nlb[0]
  to   = aws_security_group_rule.ecs_flip_api_ingress_internal_nlb
}

moved {
  from = aws_route53_zone.fl_server_bare_name[0]
  to   = aws_route53_zone.fl_server_bare_name
}

moved {
  from = aws_route53_record.fl_server_bare_name_apex[0]
  to   = aws_route53_record.fl_server_bare_name_apex
}
