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

# Security groups for the ECS Fargate services. Each SG is a
# standalone aws_security_group with standalone aws_security_group_rule
# resources — never inline rules — to prevent AWS provider drift between
# plan and apply cycles.
#
# A running task holds its group, so a group that must be deleted before its
# replacement exists (a fixed `name`) cannot be replaced at all: the delete
# fails with DependencyViolation after the rules are already gone (FLIP#2093).
# Each group therefore takes a `name_prefix` and creates its replacement first;
# the service moves onto it in place and the old group goes last, once its task
# has stopped. The rules that name a group (here, efs.tf, rds_proxy.tf,
# fl_ingress_lza.tf) are created first too, so the old ones are not deleted
# until the new ones exist. They still go before the old task stops, so a
# replacement costs a minute or two while the new task starts. A rule edit that
# keeps a port and source of the rule it replaces fails on InvalidPermission.Duplicate
# before anything is removed: split it into a new rule and a removal.
# scripts/check-sg-replacement.sh holds any plan that would replace a group the
# other way.

############################
# flip-api
############################

resource "aws_security_group" "ecs_flip_api" {
  name_prefix = "ecs-flip-api-"
  description = "ECS flip-api task - inbound HTTP from ALB"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_flip_api_ingress_alb_http" {
  type                     = "ingress"
  description              = "HTTP from ALB"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_flip_api.id
  source_security_group_id = module.alb_security_group.security_group.id

  lifecycle {
    create_before_destroy = true
  }
}

# The job callbacks (FLIP_API_INTERNAL_URL over Cloud Map) are the only calls from inside the
# VPC: from fl-server, and on Flower from the ServerApp task (rule below). Every other request
# comes through the internal NLB's web listener, so it has passed the edge. A VPC-wide rule let anything in the VPC
# skip the edge (FLIP#2168). The ALB rule above is a leftover with no ALB behind it (main.tf).
resource "aws_security_group_rule" "ecs_flip_api_ingress_fl_server_http" {
  type                     = "ingress"
  description              = "HTTP from fl-server task (job callbacks via Service Discovery)"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_flip_api.id
  source_security_group_id = aws_security_group.ecs_fl_server.id

  # A changed source replaces the rule: create the new one first, so job callbacks never meet a gap.
  lifecycle {
    create_before_destroy = true
  }
}

# On Flower the job callbacks come from the ServerApp task, which runs the ServerApp outside
# the SuperLink's container (#2162), so it is flip-api's second caller inside the VPC.
resource "aws_security_group_rule" "ecs_flip_api_ingress_fl_serverapp_http" {
  count                    = var.fl_backend == "flower" ? 1 : 0
  type                     = "ingress"
  description              = "HTTP from the Flower ServerApp task (job callbacks via Service Discovery)"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_flip_api.id
  source_security_group_id = aws_security_group.ecs_fl_serverapp[0].id

  lifecycle {
    create_before_destroy = true
  }
}

# FLIP#2168 rename. Safe to remove once both LZA states have been applied.
moved {
  from = aws_security_group_rule.ecs_flip_api_ingress_vpc_http
  to   = aws_security_group_rule.ecs_flip_api_ingress_fl_server_http
}

resource "aws_security_group_rule" "ecs_flip_api_egress_all" {
  type              = "egress"
  description       = "Allow all outbound (NAT for AWS API calls, RDS, VPC endpoints)"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_flip_api.id
  cidr_blocks       = ["0.0.0.0/0"]

  lifecycle {
    create_before_destroy = true
  }
}

############################
# fl-api-net-1
############################

resource "aws_security_group" "ecs_fl_api" {
  name_prefix = "ecs-fl-api-"
  description = "ECS fl-api-net-1 task - inbound HTTP from flip-api"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }

  lifecycle {
    create_before_destroy = true
  }
}

# The FL API drives the whole net (submit, abort, shut down), and its one caller, flip-api
# (NET_ENDPOINTS), is the only source this rule admits; nothing else in the VPC reaches it.
resource "aws_security_group_rule" "ecs_fl_api_ingress_flip_api_http" {
  type                     = "ingress"
  description              = "HTTP from flip-api task"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_api.id
  source_security_group_id = aws_security_group.ecs_flip_api.id

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_fl_api_egress_all" {
  type              = "egress"
  description       = "Allow all outbound"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_fl_api.id
  cidr_blocks       = ["0.0.0.0/0"]

  lifecycle {
    create_before_destroy = true
  }
}

############################
# fl-server-net-1
############################

resource "aws_security_group" "ecs_fl_server" {
  name_prefix = "ecs-fl-server-"
  description = "ECS fl-server-net-1 task - inbound gRPC from NLB + HTTP from VPC"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }

  lifecycle {
    create_before_destroy = true
  }
}

# fl-api is the FLARE admin client (admin and client traffic share port 8002). Its admin kit
# dials the bare `fl-server-net-1` name, which resolves to the internal NLB, so on LZA it
# arrives through ecs_fl_server_ingress_internal_nlb and needs fl_internal_nlb_ingress_fl_api
# (fl_ingress_lza.tf). This direct rule only serves a caller that uses the Cloud Map name.
resource "aws_security_group_rule" "ecs_fl_server_ingress_fl_api_admin" {
  type                     = "ingress"
  description              = "NVFLARE admin from fl-api task (direct, not via NLB)"
  from_port                = 8002
  to_port                  = 8002
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_server.id
  source_security_group_id = aws_security_group.ecs_fl_api.id

  lifecycle {
    create_before_destroy = true
  }
}

# Flower control plane (fl_backend=flower only): the fl-api submits runs to
# the SuperLink's HTTP APIs (8000: Control, and /health for status) and asks
# its supervisor (8100) to reset it for each run (#2162), over Cloud Map —
# direct task-to-task, never via the NLB.
resource "aws_security_group_rule" "ecs_fl_server_ingress_fl_api_flower_exec" {
  count                    = var.fl_backend == "flower" ? 1 : 0
  type                     = "ingress"
  description              = "Flower SuperLink Control API from fl-api task"
  from_port                = local.flower_superlink_control_port
  to_port                  = local.flower_superlink_control_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_server.id
  source_security_group_id = aws_security_group.ecs_fl_api.id

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_fl_server_ingress_fl_api_supervisor" {
  count                    = var.fl_backend == "flower" ? 1 : 0
  type                     = "ingress"
  description              = "Flower SuperLink supervisor from fl-api task"
  from_port                = local.flower_supervisor_port
  to_port                  = local.flower_supervisor_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_server.id
  source_security_group_id = aws_security_group.ecs_fl_api.id

  lifecycle {
    create_before_destroy = true
  }
}

# The ServerApp's one route to the SuperLink: the runtime proxy sidecar, which
# serves the Runtime API routes alone (#2162).
resource "aws_security_group_rule" "ecs_fl_server_ingress_serverapp_runtime" {
  count                    = var.fl_backend == "flower" ? 1 : 0
  type                     = "ingress"
  description              = "Flower runtime proxy from the ServerApp task"
  from_port                = local.flower_runtime_proxy_port
  to_port                  = local.flower_runtime_proxy_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_server.id
  source_security_group_id = aws_security_group.ecs_fl_serverapp[0].id

  lifecycle {
    create_before_destroy = true
  }
}

# NVFLARE only. On Flower this port is the SuperLink's Control and Runtime API, which
# Flower serves without authentication; the fl-api alone reaches it
# (ecs_fl_server_ingress_fl_api_flower_exec), the ServerApp reaches the Runtime API
# through the runtime proxy (9091), and trusts reach the SuperLink through the fleet
# proxy (FLIP#1517) alone.
resource "aws_security_group_rule" "ecs_fl_server_ingress_vpc_http" {
  count             = var.fl_backend == "flower" ? 0 : 1
  type              = "ingress"
  description       = "HTTP from VPC (internal API calls)"
  from_port         = local.api_container_port
  to_port           = local.api_container_port
  protocol          = "tcp"
  security_group_id = aws_security_group.ecs_fl_server.id
  cidr_blocks       = [local.vpc_cidr_block]

  lifecycle {
    create_before_destroy = true
  }
}

# State migration for the count added above (FLIP#1517), so the NVFLARE estates plan
# no change. Safe to remove once every live state file has been migrated.
moved {
  from = aws_security_group_rule.ecs_fl_server_ingress_vpc_http
  to   = aws_security_group_rule.ecs_fl_server_ingress_vpc_http[0]
}

resource "aws_security_group_rule" "ecs_fl_server_egress_all" {
  type              = "egress"
  description       = "Allow all outbound (NAT for AWS API calls, Service Discovery)"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_fl_server.id
  cidr_blocks       = ["0.0.0.0/0"]

  lifecycle {
    create_before_destroy = true
  }
}

############################
# fl-serverapp-net-1 (Flower only)
############################

# No ingress: nothing dials the ServerApp. It reaches the SuperLink's runtime proxy
# (ecs_fl_server_ingress_serverapp_runtime), flip-api over Cloud Map for its
# callbacks, S3 through URLs flip-api presigns, and EFS (efs.tf).
resource "aws_security_group" "ecs_fl_serverapp" {
  count       = var.fl_backend == "flower" ? 1 : 0
  name_prefix = "ecs-fl-serverapp-"
  description = "ECS fl-serverapp-net-1 task - no inbound"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_fl_serverapp_egress_all" {
  count             = var.fl_backend == "flower" ? 1 : 0
  type              = "egress"
  description       = "Allow all outbound (flip-api callbacks, S3 uploads, EFS)"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_fl_serverapp[0].id
  cidr_blocks       = ["0.0.0.0/0"]

  lifecycle {
    create_before_destroy = true
  }
}

############################
# fl-signer (NVFLARE only)
############################

# The signer issues a certificate to whoever reaches it with a valid approver token or
# renewal, so flip-api is the only source admitted (FLIP#1851).
resource "aws_security_group" "ecs_fl_signer" {
  count       = local.fl_signer_enabled ? 1 : 0
  name_prefix = "ecs-fl-signer-"
  description = "ECS fl-signer task - inbound HTTP from flip-api only"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_fl_signer_ingress_flip_api_http" {
  count                    = local.fl_signer_enabled ? 1 : 0
  type                     = "ingress"
  description              = "HTTP from flip-api task"
  from_port                = local.fl_signer_port
  to_port                  = local.fl_signer_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_signer[0].id
  source_security_group_id = aws_security_group.ecs_flip_api.id

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "ecs_fl_signer_egress_all" {
  count             = local.fl_signer_enabled ? 1 : 0
  type              = "egress"
  description       = "Allow all outbound (KMS and the identity provider signing keys)"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_fl_signer[0].id
  cidr_blocks       = ["0.0.0.0/0"]

  lifecycle {
    create_before_destroy = true
  }
}
