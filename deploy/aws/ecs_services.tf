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

# ECS Fargate services — one per Central Hub component. Each service:
#   - Runs the corresponding task definition from ecs_tasks.tf
#   - Registers with AWS Cloud Map (Service Discovery) under flip.local, but the
#     Flower ServerApp, which nothing dials
#   - Runs in the app subnets (AWS APIs and image pulls via the estate's central endpoints)
#   - Assigns a public IP only if explicitly enabled (never by default)

############################
# Task-definition revision tracking (FLIP#751)
############################
# `make deploy-centralhub` rolls services forward by registering new task-definition
# revisions via the AWS CLI, outside Terraform. Each data source below looks up the
# latest ACTIVE revision of its family, and every service tracks
#   max(<Terraform-owned revision>, <latest ACTIVE revision>)
# (the provider-documented pattern for externally-updated task definitions), so an
# unrelated `terraform apply` no longer repoints services at the older Terraform
# revision — i.e. it does not roll back a CLI-deployed image. When Terraform itself
# changes a task-definition config (new revision registered at apply), its revision
# wins the max() and goes live with the env-file bootstrap image tag — re-run
# `make deploy-centralhub` afterwards to roll the sha-pinned image forward again.
# On first creation the reads are deferred to apply (they reference managed resources
# with pending changes), so a fresh environment bootstraps cleanly.
#
# Latest ACTIVE is not necessarily what a service RUNS — the two invariants that keep
# them converged: `make rollback-centralhub` DEREGISTERS the revision it rolls away
# from, and a failed deploy deregisters the revision it just registered. Without
# that, the next apply would re-adopt the abandoned (bad/unvalidated) revision.
# Also note `make apply` applies the saved plan.tfplan: a plan generated BEFORE a
# `make deploy-centralhub` snapshots the older revision, and applying it rolls the
# image back — re-run `make plan` after any CLI deploy.

data "aws_ecs_task_definition" "flip_api" {
  task_definition = aws_ecs_task_definition.flip_api.family
}

data "aws_ecs_task_definition" "fl_api_net_1" {
  count           = var.enable_efs ? 1 : 0
  task_definition = aws_ecs_task_definition.fl_api_net_1[0].family
}

data "aws_ecs_task_definition" "fl_server_net_1" {
  count           = var.enable_efs ? 1 : 0
  task_definition = aws_ecs_task_definition.fl_server_net_1[0].family
}

data "aws_ecs_task_definition" "fl_serverapp_net_1" {
  count           = var.enable_efs && var.fl_backend == "flower" ? 1 : 0
  task_definition = aws_ecs_task_definition.fl_serverapp_net_1[0].family
}

data "aws_ecs_task_definition" "fl_signer" {
  count           = local.fl_signer_enabled ? 1 : 0
  task_definition = aws_ecs_task_definition.fl_signer[0].family
}

############################
# flip-api
############################

resource "aws_ecs_service" "flip_api" {
  count = var.enable_service_discovery ? 1 : 0

  name    = "flip-api"
  cluster = aws_ecs_cluster.flip.id
  # Track whichever revision is newer: Terraform's or the live one deployed by
  # `make deploy-centralhub` (see the revision-tracking block above, FLIP#751).
  task_definition = "${aws_ecs_task_definition.flip_api.family}:${max(
    aws_ecs_task_definition.flip_api.revision,
    data.aws_ecs_task_definition.flip_api.revision,
  )}"
  desired_count          = 1
  launch_type            = "FARGATE"
  enable_execute_command = var.ecs_exec_enabled

  network_configuration {
    subnets          = local.app_subnet_ids
    security_groups  = [aws_security_group.ecs_flip_api.id]
    assign_public_ip = false
  }

  service_registries {
    registry_arn = aws_service_discovery_service.flip_api[0].arn
  }

  # Register each running task's ENI IP with the internal NLB's TCP target group
  # (fl_ingress_lza.tf, FLIP#749) so /api/* reaches the Fargate task. Without this
  # block the service stays invisible to the load balancer.
  load_balancer {
    target_group_arn = aws_lb_target_group.ecs_flip_api.arn
    container_name   = "flip-api"
    container_port   = local.api_container_port
  }

  health_check_grace_period_seconds  = 120
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200

  # module.fl_server_internal_nlb: the flip-api TG is only "associated with a load balancer"
  # once the NLB's web-listener exists; without this the service update can race it
  # (InvalidParameterException).
  depends_on = [
    aws_ecs_task_definition.flip_api,
    module.fl_server_internal_nlb,
  ]

  # FLIP#1596. Staging is stopped outside a deploy, its hold window and the end to
  # end check: scripts/staging-power.sh scales this service to 0 and the nightly
  # guard puts it back to 0 if something left it up. A hard-coded desired_count
  # would make that stopped estate read as drift every night and the next apply
  # would silently restart it, so the count is Terraform's on create and the
  # estate's thereafter. The start path sets it (scripts/staging-power.sh start),
  # which is why stopping staging does not need a Terraform change and starting it
  # does not need an apply.
  #
  # Unconditional, so it holds in production as well: a prod service scaled by
  # hand stays where it was put, and is neither restored by an apply nor reported
  # by drift. Nothing stops production, so no automation moves it, but the
  # desired count there is now operational state rather than code. README,
  # "Staging is stopped between deploys".
  lifecycle {
    ignore_changes = [desired_count]
  }
}

############################
# fl-api-net-1
############################

resource "aws_ecs_service" "fl_api_net_1" {
  count = var.enable_service_discovery ? 1 : 0

  name    = "fl-api-net-1"
  cluster = aws_ecs_cluster.flip.id
  # Track whichever revision is newer: Terraform's or the live one deployed by
  # `make deploy-centralhub` (see the revision-tracking block above, FLIP#751).
  task_definition = "${aws_ecs_task_definition.fl_api_net_1[0].family}:${max(
    aws_ecs_task_definition.fl_api_net_1[0].revision,
    data.aws_ecs_task_definition.fl_api_net_1[0].revision,
  )}"
  desired_count          = 1
  launch_type            = "FARGATE"
  enable_execute_command = var.ecs_exec_enabled

  network_configuration {
    subnets          = local.app_subnet_ids
    security_groups  = [aws_security_group.ecs_fl_api.id]
    assign_public_ip = false
  }

  service_registries {
    registry_arn = aws_service_discovery_service.fl_api[0].arn
  }

  # Flower: the old fl-api stops before the new one starts, so two never share the SuperLink: neither one's
  # lifetime lock nor its one-submission guard would hold across them (#2162). A deploy leaves the net without an
  # fl-api for the new task's start.
  deployment_minimum_healthy_percent = var.fl_backend == "flower" ? 0 : 100
  deployment_maximum_percent         = var.fl_backend == "flower" ? 100 : 200
  # ECS refuses a maximum of 100 % while it rebalances across zones, and one task has nothing to rebalance (#2207).
  availability_zone_rebalancing = "DISABLED"

  depends_on = [
    aws_ecs_task_definition.fl_api_net_1[0],
    null_resource.provision_efs_certs[0],
  ]

  # desired_count is operational state after create (FLIP#1596, see flip-api above).
  lifecycle {
    ignore_changes = [desired_count]
  }
}

############################
# fl-server-net-1
############################

resource "aws_ecs_service" "fl_server_net_1" {
  count = var.enable_service_discovery ? 1 : 0

  name    = "fl-server-net-1"
  cluster = aws_ecs_cluster.flip.id
  # Track whichever revision is newer: Terraform's or the live one deployed by
  # `make deploy-centralhub` (see the revision-tracking block above, FLIP#751).
  task_definition = "${aws_ecs_task_definition.fl_server_net_1[0].family}:${max(
    aws_ecs_task_definition.fl_server_net_1[0].revision,
    data.aws_ecs_task_definition.fl_server_net_1[0].revision,
  )}"
  desired_count          = 1
  launch_type            = "FARGATE"
  enable_execute_command = var.ecs_exec_enabled

  network_configuration {
    subnets          = local.app_subnet_ids
    security_groups  = [aws_security_group.ecs_fl_server.id]
    assign_public_ip = false
  }

  service_registries {
    registry_arn = aws_service_discovery_service.fl_server[0].arn
  }

  # Register the running task's ENI IP with the NLB target group so FL
  # clients reach the Fargate task. NLB on TCP forwards the TLS stream
  # untouched: the internal NLB's TG (fl_ingress_lza.tf), reached via
  # the networking account's edge NLB over the TGW (FLIP#749).
  load_balancer {
    target_group_arn = aws_lb_target_group.ecs_fl_server_tcp.arn
    container_name   = local.fl_server_lb_container
    # Backend-dependent container and port (Flower: the fleet proxy's 9092,
    # FLIP#1517); the NLB listener port trusts connect to stays var.FL_SERVER_PORT.
    container_port = local.fl_server_container_port
  }

  health_check_grace_period_seconds = 120
  # Flower: the old SuperLink stops before the new one starts, so one Cloud Map name never answers with two
  # SuperLinks, and a run fl-api starts lands on the one it reset (#2162).
  deployment_minimum_healthy_percent = var.fl_backend == "flower" ? 0 : 100
  deployment_maximum_percent         = var.fl_backend == "flower" ? 100 : 200
  # ECS refuses a maximum of 100 % while it rebalances across zones, and one task has nothing to rebalance (#2207).
  availability_zone_rebalancing = "DISABLED"

  depends_on = [
    aws_ecs_task_definition.fl_server_net_1[0],
    null_resource.provision_efs_certs[0],
  ]

  # desired_count is operational state after create (FLIP#1596, see flip-api above).
  lifecycle {
    ignore_changes = [desired_count]
  }
}

############################
# fl-serverapp-net-1 (Flower only)
############################

# Each task serves one Flower run and exits (ecs_tasks.tf); the service then starts a
# fresh one. fl-api does not rely on the exit: it stops the
# task before each run's upload, starts a run only once every task started after the
# latest stop, and stops it when the run ends (locals.tf SERVERAPP_ECS_*, iam_ecs.tf). No Cloud Map entry
# and no load balancer: nothing dials the ServerApp, which dials the SuperLink task's
# runtime proxy.
locals {
  # The one tag that marks a task as the Flower ServerApp's, for fl-api's StopTask grant.
  flower_serverapp_tag = { "flip:role" = "flower-serverapp" }
}

resource "aws_ecs_service" "fl_serverapp_net_1" {
  count = var.enable_service_discovery && var.fl_backend == "flower" ? 1 : 0

  name    = "fl-serverapp-net-1"
  cluster = aws_ecs_cluster.flip.id
  # Track whichever revision is newer: Terraform's or the live one deployed by
  # `make deploy-centralhub` (see the revision-tracking block above, FLIP#751).
  task_definition = "${aws_ecs_task_definition.fl_serverapp_net_1[0].family}:${max(
    aws_ecs_task_definition.fl_serverapp_net_1[0].revision,
    data.aws_ecs_task_definition.fl_serverapp_net_1[0].revision,
  )}"
  desired_count = 1
  launch_type   = "FARGATE"
  # No ECS Exec, and its root filesystem stays read-only (ecs_tasks.tf).
  enable_execute_command = false

  network_configuration {
    subnets          = local.app_subnet_ids
    security_groups  = [aws_security_group.ecs_fl_serverapp[0].id]
    assign_public_ip = false
  }

  # One ServerApp at a time: a deployment stops the old task before it starts the new
  # one, so two never wait for the same run.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100

  # fl-api may describe and stop only tasks carrying this tag (iam_ecs.tf
  # StopServerAppTasks), and ECS copies the service's tags onto every task it starts.
  # A task keeps the tags it started with, so a change of the tag redeploys the
  # service (triggers + force_new_deployment) and the running task carries it too.
  propagate_tags       = "SERVICE"
  tags                 = local.flower_serverapp_tag
  force_new_deployment = true
  triggers             = local.flower_serverapp_tag

  depends_on = [
    aws_ecs_task_definition.fl_serverapp_net_1[0],
    null_resource.provision_efs_certs[0],
  ]

  # desired_count is operational state after create (FLIP#1596, see flip-api above).
  lifecycle {
    ignore_changes = [desired_count]
  }
}

############################
# fl-signer (NVFLARE only)
############################

# One task, no load balancer: flip-api reaches it over Cloud Map (locals.tf FL_SIGNER_URL).
resource "aws_ecs_service" "fl_signer" {
  count = var.enable_service_discovery && local.fl_signer_enabled ? 1 : 0

  name    = "fl-signer"
  cluster = aws_ecs_cluster.flip.id
  # Track whichever revision is newer (see the revision-tracking block above, FLIP#751).
  task_definition = "${aws_ecs_task_definition.fl_signer[0].family}:${max(
    aws_ecs_task_definition.fl_signer[0].revision,
    data.aws_ecs_task_definition.fl_signer[0].revision,
  )}"
  desired_count = 1
  launch_type   = "FARGATE"
  # No ECS Exec: a shell in this task could sign with its role (iam_ecs.tf).
  enable_execute_command = false

  network_configuration {
    subnets          = local.app_subnet_ids
    security_groups  = [aws_security_group.ecs_fl_signer[0].id]
    assign_public_ip = false
  }

  service_registries {
    registry_arn = aws_service_discovery_service.fl_signer[0].arn
  }

  # The key policy and the role's grant exist before the first task asks KMS for the public key.
  depends_on = [
    aws_ecs_task_definition.fl_signer[0],
    aws_iam_role_policy.ecs_fl_signer_task,
  ]

  # desired_count is operational state after create (FLIP#1596, see flip-api above).
  lifecycle {
    ignore_changes = [desired_count]
  }
}
