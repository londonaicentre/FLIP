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

# Flower-only (fl_backend=flower): one-shot task registering the SuperNode
# public keys with the SuperLink after the FL services come up — the ECS
# analogue of compose.prod.flower.yml's register-supernode-keys-net-1
# service. The script (/scripts/register-supernode-keys.sh, baked into the
# SuperLink image) reads the per-slot keys from EFS, registers each with the
# SuperLink over the Control API, and maps the resulting node_ids on the fl-api.
# No TRUST_NAMES: each key names its own slot (supernode_credentials_<N>.pub is
# Trust_<N>), the name flip-api derives from the same key in S3 (FLIP#1942), so the
# keys are the only slot list. The SuperLink keeps registrations in memory, so this
# task registers every key each time it runs; add_fl_kits_flower.sh runs it as it is,
# after copying new keys to EFS, against the running SuperLink.

locals {
  # EFS volumes, name → access-point key (efs.tf).
  flower_register_keys_task_volumes = {
    "efs-fl-net-1-certs" = "fl_server_certs"
    "efs-fl-net-1-keys"  = "fl_server_keys"
  }
}

resource "aws_ecs_task_definition" "flower_register_supernode_keys" {
  count                    = var.enable_efs && var.fl_backend == "flower" ? 1 : 0
  family                   = "flower-register-supernode-keys"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.ecs_task_execution.arn
  task_role_arn            = aws_iam_role.ecs_fl_server_task.arn

  container_definitions = jsonencode([
    {
      name       = "register-supernode-keys"
      image      = local.fl_server_image
      entryPoint = ["/bin/bash", "/scripts/register-supernode-keys.sh"]

      environment = [
        { name = "SUPERLINK_ADDRESS", value = "${local.service_discovery_names.fl_server}:${local.flower_superlink_control_port}" },
        { name = "FL_API_ADDRESS", value = "http://${local.service_discovery_names.fl_api}:${local.api_container_port}" },
        # The script writes the Flower CLI's ~/.flwr/config.toml; the image's HOME
        # (/app) is on the read-only root filesystem (ECS.5, FLIP#1795).
        { name = "HOME", value = "/tmp" },
      ]

      # /register_node on the fl-api requires the FL API key like every other route.
      secrets = [
        {
          name      = "FL_API_KEY"
          valueFrom = "${module.flip_api_secret.secret_arn}:fl_api_key::"
        },
      ]

      # The SuperLink image's own user, flwr/base's app.
      user                   = "49999:49999"
      readonlyRootFilesystem = true
      mountPoints = [
        { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
        {
          sourceVolume  = "efs-fl-net-1-certs"
          containerPath = "/certs"
          readOnly      = true
        },
        {
          sourceVolume  = "efs-fl-net-1-keys"
          containerPath = "/keys"
          readOnly      = true
        },
      ]

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.ecs_fl_server_net_1.name
          awslogs-region        = var.AWS_REGION
          awslogs-stream-prefix = "register-supernode-keys"
        }
      }
    }
  ])

  volume {
    name = "tmp"
  }

  dynamic "volume" {
    for_each = local.flower_register_keys_task_volumes
    content {
      name = volume.key
      efs_volume_configuration {
        file_system_id     = aws_efs_file_system.flip_fl[0].id
        root_directory     = "/"
        transit_encryption = "ENABLED"
        authorization_config {
          access_point_id = aws_efs_access_point.flip_fl[volume.value].id
          iam             = "ENABLED"
        }
      }
    }
  }

  tags = {
    Name = "flower-register-supernode-keys"
  }
}

# Runs the one-shot after both FL services exist, waiting for them to be
# stable first (compose expresses this as depends_on fl-server started +
# fl-api healthy). Runs with the fl-api SG so the Flower control-plane SG
# rules in ecs_sg.tf cover its SuperLink Control API (8000) call, and the fl-api SG's
# self rule covers FL_API_ADDRESS. A FLOWER_KIT_DATE bump re-runs it after
# the EFS re-sync and the FL services' rollout (their task definitions carry the
# kit as FL_KIT_SOURCE, locals.tf), so it registers against a SuperLink already
# serving the new kit's certificates (FLIP#1738); tainting re-runs it alone. A new
# SuperLink or fl-api task definition that Terraform registers re-runs it too: the
# replacement task starts with no registered SuperNode, or no node → trust name map.
# So does a new security group for either service (FLIP#2093), which moves it onto a
# fresh task. One restarted any other way (a revision made by deploy-centralhub,
# staging power-on, a crash) is not covered: FLIP#1947.
resource "null_resource" "flower_register_supernode_keys" {
  count = var.enable_service_discovery && var.enable_efs && var.fl_backend == "flower" ? 1 : 0

  triggers = {
    task_def  = aws_ecs_task_definition.flower_register_supernode_keys[0].arn
    superlink = aws_ecs_task_definition.fl_server_net_1[0].arn
    fl_api    = aws_ecs_task_definition.fl_api_net_1[0].arn
    creds     = local.flower_creds_base_s3
    server_sg = aws_security_group.ecs_fl_server.id
    fl_api_sg = aws_security_group.ecs_fl_api.id
  }

  provisioner "local-exec" {
    command     = <<-EOT
      aws ecs wait services-stable \
        --cluster ${aws_ecs_cluster.flip.name} \
        --services fl-server-net-1 fl-api-net-1 \
        --region ${var.AWS_REGION}

      TASK_ARN=$(aws ecs run-task \
        --cluster ${aws_ecs_cluster.flip.name} \
        --task-definition ${aws_ecs_task_definition.flower_register_supernode_keys[0].arn} \
        --launch-type FARGATE \
        --network-configuration "awsvpcConfiguration={subnets=[${join(",", local.app_subnet_ids)}],securityGroups=[${aws_security_group.ecs_fl_api.id}],assignPublicIp=DISABLED}" \
        --count 1 \
        --region ${var.AWS_REGION} \
        --no-cli-pager \
        --query 'tasks[0].taskArn' \
        --output text)

      echo "register-supernode-keys task ARN: $TASK_ARN"

      aws ecs wait tasks-stopped \
        --cluster ${aws_ecs_cluster.flip.name} \
        --tasks "$TASK_ARN" \
        --region ${var.AWS_REGION}

      # The task's own container, by the name its task definition gives it: describe-tasks also
      # lists the GuardDuty Runtime Monitoring sidecar, often first, so containers[0] can be the
      # agent's exit code rather than the task's (FLIP#1447).
      CONTAINER='${jsondecode(aws_ecs_task_definition.flower_register_supernode_keys[0].container_definitions)[0].name}'
      EXIT_CODE=$(aws ecs describe-tasks \
        --cluster ${aws_ecs_cluster.flip.name} \
        --tasks "$TASK_ARN" \
        --region ${var.AWS_REGION} \
        --query "tasks[0].containers[?name=='$CONTAINER'].exitCode | [0]" \
        --output text) || { echo "Could not read the register-supernode-keys task's exit code."; exit 1; }

      if [ -z "$EXIT_CODE" ] || [ "$EXIT_CODE" = "None" ]; then
        echo "register-supernode-keys task $TASK_ARN reported no exit code for its $CONTAINER container: it never ran, or the task definition names another container."
        exit 1
      fi
      if [ "$EXIT_CODE" != "0" ]; then
        echo "register-supernode-keys task failed with exit code $EXIT_CODE"
        exit 1
      fi

      echo "SuperNode keys registered."
    EOT
    interpreter = ["bash", "-c"]
  }

  depends_on = [
    aws_ecs_service.fl_server_net_1,
    aws_ecs_service.fl_api_net_1,
  ]
}
