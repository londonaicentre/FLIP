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

############################
# flip-api
############################

resource "aws_security_group" "ecs_flip_api" {
  name        = "ecs-flip-api"
  description = "ECS flip-api task - inbound HTTP from ALB"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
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
}

resource "aws_security_group_rule" "ecs_flip_api_ingress_vpc_http" {
  type              = "ingress"
  description       = "HTTP from VPC (fl-server callbacks via Service Discovery)"
  from_port         = local.api_container_port
  to_port           = local.api_container_port
  protocol          = "tcp"
  security_group_id = aws_security_group.ecs_flip_api.id
  cidr_blocks       = [local.vpc_cidr_block]
}

resource "aws_security_group_rule" "ecs_flip_api_egress_all" {
  type              = "egress"
  description       = "Allow all outbound (NAT for AWS API calls, RDS, VPC endpoints)"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_flip_api.id
  cidr_blocks       = ["0.0.0.0/0"]
}

############################
# fl-api-net-1
############################

resource "aws_security_group" "ecs_fl_api" {
  name        = "ecs-fl-api"
  description = "ECS fl-api-net-1 task - inbound HTTP from flip-api"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }
}

# The FL API drives the whole net (submit, abort, shut down), so only its caller reaches it:
# flip-api (NET_ENDPOINTS). A VPC-wide rule handed every route to anything in the VPC, the
# optional cloud trust EC2 included.
resource "aws_security_group_rule" "ecs_fl_api_ingress_flip_api_http" {
  type                     = "ingress"
  description              = "HTTP from flip-api task"
  from_port                = local.api_container_port
  to_port                  = local.api_container_port
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_api.id
  source_security_group_id = aws_security_group.ecs_flip_api.id
}

resource "aws_security_group_rule" "ecs_fl_api_egress_all" {
  type              = "egress"
  description       = "Allow all outbound"
  from_port         = 0
  to_port           = 0
  protocol          = "-1"
  security_group_id = aws_security_group.ecs_fl_api.id
  cidr_blocks       = ["0.0.0.0/0"]
}

############################
# fl-server-net-1
############################

resource "aws_security_group" "ecs_fl_server" {
  name        = "ecs-fl-server"
  description = "ECS fl-server-net-1 task - inbound gRPC from NLB + HTTP from VPC"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }
}

# fl-api (the FLARE admin client) connects directly to fl-server on the
# admin port (same 8002 as the client port; FLARE serves admin and client
# traffic on one port). It does NOT go through the
# NLB - that path is reserved for off-VPC FL clients on trusts. Without
# this rule fl-api startup hangs in `try_connect` until the 20s timeout.
resource "aws_security_group_rule" "ecs_fl_server_ingress_fl_api_admin" {
  type                     = "ingress"
  description              = "NVFLARE admin from fl-api task (direct, not via NLB)"
  from_port                = 8002
  to_port                  = 8002
  protocol                 = "tcp"
  security_group_id        = aws_security_group.ecs_fl_server.id
  source_security_group_id = aws_security_group.ecs_fl_api.id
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
}

# NVFLARE only. On Flower this port is the SuperLink's Control and Runtime API,
# which open-source Flower does not authenticate, so it is open to its one caller
# alone, the fl-api (ecs_fl_server_ingress_fl_api_flower_exec); the ServerApp reaches
# the Runtime API through the runtime proxy (9091) instead.
# A VPC-wide rule would hand it to anything in the VPC and route around the fleet
# proxy (FLIP#1517), including the optional cloud trust EC2.
resource "aws_security_group_rule" "ecs_fl_server_ingress_vpc_http" {
  count             = var.fl_backend == "flower" ? 0 : 1
  type              = "ingress"
  description       = "HTTP from VPC (internal API calls)"
  from_port         = local.api_container_port
  to_port           = local.api_container_port
  protocol          = "tcp"
  security_group_id = aws_security_group.ecs_fl_server.id
  cidr_blocks       = [local.vpc_cidr_block]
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
}

############################
# fl-serverapp-net-1 (Flower only)
############################

# No ingress: nothing dials the ServerApp. It reaches the SuperLink's runtime proxy
# (ecs_fl_server_ingress_serverapp_runtime), flip-api over Cloud Map for its
# callbacks, S3 through URLs flip-api presigns, and EFS (efs.tf).
resource "aws_security_group" "ecs_fl_serverapp" {
  count       = var.fl_backend == "flower" ? 1 : 0
  name        = "ecs-fl-serverapp"
  description = "ECS fl-serverapp-net-1 task - no inbound"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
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
}
