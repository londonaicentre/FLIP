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

# flip-api's own database roles (FLIP#2456).
#
# flip-api connects straight to the RDS instance as `flip_api`, with a per-connection
# IAM token (flip_api/db/database.py) and no password. Its sessions act as
# `flip_owner`, which owns FLIP's schema, because flip-api applies its Alembic
# migrations at boot, and nothing else: the RDS master user (var.POSTGRES_USER) is
# kept for break-glass and for the task below.
#
# The roles are made inside Postgres, which Terraform cannot reach: an apply runs on a
# GitHub-hosted runner with no route to the data subnets. So the apply runs a one-shot
# ECS task, the way ecs_efs_provision.tf does: psql as the master user, running
# flip-api's db/app_role.sql. The SQL is safe to run again and runs whenever it changes.

locals {
  db_app_user     = "flip_api"
  db_app_role_sql = file("${path.module}/../../flip-api/src/flip_api/db/app_role.sql")
}

# flip-api's tasks, and the role task below, straight into RDS.
resource "aws_security_group_rule" "rds_ingress_flip_api" {
  type                     = "ingress"
  from_port                = 5432
  to_port                  = 5432
  protocol                 = "tcp"
  description              = "PostgreSQL from ECS flip-api"
  source_security_group_id = aws_security_group.ecs_flip_api.id
  security_group_id        = module.rds_security_group.security_group.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

# This task's own execution role, so that no other task definition can be given the
# RDS master user's credentials: the shared execution role (iam_ecs.tf) cannot read them.
resource "aws_iam_role" "db_app_role_execution" {
  name                 = "ecs-db-app-role-execution-role"
  assume_role_policy   = data.aws_iam_policy_document.ecs_tasks_assume.json
  permissions_boundary = local.iam_permissions_boundary_arn
}

resource "aws_iam_role_policy_attachment" "db_app_role_execution_managed" {
  role       = aws_iam_role.db_app_role_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# An apply runs this task before it rolls flip-api, so it is often the first to pull a new image tag.
resource "aws_iam_role_policy" "db_app_role_execution_ecr_pull_through" {
  name   = "flip-db-app-role-execution-ecr-pull-through"
  role   = aws_iam_role.db_app_role_execution.id
  policy = data.aws_iam_policy_document.ecs_task_execution_ecr_pull_through.json
}

# The RDS-managed master secret is encrypted with the AWS-managed `aws/secretsmanager` key.
data "aws_kms_alias" "secretsmanager" {
  name = "alias/aws/secretsmanager"
}

data "aws_iam_policy_document" "db_app_role_execution_secret" {
  statement {
    sid       = "ReadDbMasterSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.flip_db.db_instance_master_user_secret_arn]
  }

  statement {
    sid       = "DecryptDbMasterSecret"
    actions   = ["kms:Decrypt"]
    resources = [data.aws_kms_alias.secretsmanager.target_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["secretsmanager.${var.AWS_REGION}.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "db_app_role_execution_secret" {
  name   = "flip-db-app-role-execution-secret"
  role   = aws_iam_role.db_app_role_execution.id
  policy = data.aws_iam_policy_document.db_app_role_execution_secret.json
}

resource "aws_ecs_task_definition" "db_app_role" {
  family                   = "flip-db-app-role"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  # No task role: psql calls no AWS API. The task's own execution role injects the
  # master user's credentials from the RDS-managed secret.
  execution_role_arn = aws_iam_role.db_app_role_execution.arn

  runtime_platform {
    cpu_architecture        = "ARM64"
    operating_system_family = "LINUX"
  }

  container_definitions = jsonencode([
    {
      name = "db-app-role"
      # The flip-api image, for its psql client.
      image      = "${var.docker_registry}flip-api:${var.docker_image_tag}"
      user       = "1000:1000"
      entryPoint = ["psql"]
      command    = ["--no-psqlrc", "--set", "ON_ERROR_STOP=1", "--command", local.db_app_role_sql]

      environment = [
        { name = "PGHOST", value = module.flip_db.db_instance_address },
        { name = "PGPORT", value = "5432" },
        { name = "PGDATABASE", value = var.POSTGRES_DB },
        # The master password goes only to a server that proves it is the instance:
        # the flip-api image carries the RDS certificate authorities.
        { name = "PGSSLMODE", value = "verify-full" },
        { name = "PGSSLROOTCERT", value = "/etc/ssl/certs/rds-global-bundle.pem" },
        { name = "HOME", value = "/tmp" },
      ]
      secrets = [
        { name = "PGUSER", valueFrom = "${module.flip_db.db_instance_master_user_secret_arn}:username::" },
        { name = "PGPASSWORD", valueFrom = "${module.flip_db.db_instance_master_user_secret_arn}:password::" },
      ]

      readonlyRootFilesystem = true
      mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp" }]

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.ecs_flip_api.name
          awslogs-region        = var.AWS_REGION
          awslogs-stream-prefix = "db-app-role"
        }
      }
    }
  ])

  volume {
    name = "tmp"
  }
}

resource "null_resource" "db_app_role" {
  triggers = {
    sql         = sha256(local.db_app_role_sql)
    db_instance = module.flip_db.db_instance_resource_id
  }

  provisioner "local-exec" {
    command = join(" ", [
      "${path.module}/scripts/run-ecs-task.sh",
      aws_ecs_cluster.flip.name,
      aws_ecs_task_definition.db_app_role.arn,
      "db-app-role",
      join(",", local.app_subnet_ids),
      aws_security_group.ecs_flip_api.id,
      var.AWS_REGION,
    ])
  }

  # The egress rule: the task pulls its image and reads the secret through it.
  depends_on = [
    aws_security_group_rule.rds_ingress_flip_api,
    aws_security_group_rule.ecs_flip_api_egress_all,
    aws_iam_role_policy_attachment.db_app_role_execution_managed,
    aws_iam_role_policy.db_app_role_execution_ecr_pull_through,
    aws_iam_role_policy.db_app_role_execution_secret,
  ]
}
