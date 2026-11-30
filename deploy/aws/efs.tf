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

# EFS for fl-api and fl-server provisioned-secret directories. On the EC2 host
# these live at /opt/flip/services/... and are populated by Ansible. On Fargate
# tasks lose local state on every restart, so the cert/admin/transfer
# directories must persist on EFS and be mounted via access points.
#
# Access points use posix_user uid/gid 1001 — never root. This is an
# override, not a match requirement: NFSv4 access points remap every
# reader/writer to 1001 regardless of the calling container's own uid, so the
# FL service Dockerfiles (built non-root at UID=1000/GID=1000/UNAME=flip,
# GHSA-8465 — 1000 to match the ubuntu uid EC2/on-prem trust hosts stage kits
# as) don't need to match 1001 themselves; flare-fl-api already runs as uid
# 1000 against these same access points in prod.

############################
# File system
############################

resource "aws_efs_file_system" "flip_fl" {
  count = var.enable_efs ? 1 : 0

  creation_token = "flip-fl-efs"
  encrypted      = true

  performance_mode = "generalPurpose"
  throughput_mode  = "bursting"

  tags = {
    Name = "flip-fl-efs"
  }
}

############################
# Mount target security group
############################
#
# Empty-by-design in PR 1. PR 2 adds standalone aws_security_group_rule
# resources allowing ingress 2049 from the ecs_fl_api and ecs_fl_server SGs
# (which PR 2 also creates).
#
# No egress rule by design: EFS mount targets terminate NFS traffic at the
# ENI and never initiate outbound connections, so denying egress costs
# nothing. AWS provider 4.x stopped auto-creating the 0.0.0.0/0 egress that
# older docs assume — calling out the omission here so the next reader
# doesn't assume it's an oversight (see feedback_sg_egress.md).

resource "aws_security_group" "efs_mount_target" {
  name        = "efs-mount-target"
  description = "NFS 2049 from ECS fl-api and fl-server tasks (rules added in PR 2); no egress by design"
  vpc_id      = local.vpc_id

  tags = {
    FlipSG = "true"
  }
}

############################
# Mount targets (one per private subnet)
############################

resource "aws_efs_mount_target" "flip_fl" {
  for_each        = var.enable_efs ? toset(local.app_subnet_ids) : toset([])
  file_system_id  = aws_efs_file_system.flip_fl[0].id
  subnet_id       = each.value
  security_groups = [aws_security_group.efs_mount_target.id]
}

############################
# Access points
############################

locals {
  efs_access_points = merge({
    fl_api_local = {
      path  = "/fl-api-net-1/local"
      perms = "0755"
    }
    fl_api_startup = {
      path  = "/fl-api-net-1/startup"
      perms = "0755"
    }
    fl_server_local = {
      path  = "/fl-server-net-1/local"
      perms = "0755"
    }
    fl_server_startup = {
      path  = "/fl-server-net-1/startup"
      perms = "0755"
    }
    fl_server_transfer = {
      path  = "/fl-server-net-1/transfer"
      perms = "0755"
    }
    # Shared checkpoint-staging volume. The fl-api de-bundles large evaluation
    # checkpoints (e.g. the ~759 MiB Ark+ weights) out of the client app and
    # writes them to SERVER_CHECKPOINT_ROOT/<model_id>/ (see FLIP#695); the
    # fl-server's EvaluationModelLocator reads them back from the same path.
    # This ONE access point is mounted at /app/server-checkpoints on BOTH the
    # fl-api-net-1 (writer) and fl-server-net-1 (reader) tasks — mirroring the
    # single `${FL_JOBS_DIR}/net-1:/app/server-checkpoints` bind shared between
    # the two services in compose.prod.nvflare.yml. Both containers run as
    # uid/gid 1001, which the access point pins, so writer and reader agree on
    # ownership. 0775 lets the group write the per-model subdirs fl-api mkdirs.
    fl_checkpoints = {
      path  = "/fl-server-net-1/server-checkpoints"
      perms = "0775"
    }
    fl_server_certs = {
      path  = "/fl-server-net-1/certificates"
      perms = "0750"
    }
    fl_server_keys = {
      path  = "/fl-server-net-1/keys"
      perms = "0750"
    }
    # Flower shared jobs volume — the ECS analogue of compose's
    # ${FL_JOBS_DIR}/net-1 bind: fl-api de-bundles uploaded apps (and eval
    # checkpoints) into /app/src/<model_id>/, the ServerApp reads them back
    # via the flip-job-dir run-config. Mounted RW on fl-api-net-1 and
    # read-only on fl-serverapp-net-1 when fl_backend=flower; 0775 for the
    # same group-write reason as fl_checkpoints. Unused by FLARE.
    fl_jobs = {
      path  = "/fl-net-1/jobs"
      perms = "0775"
    }
    },
    # Flower only (#2162): the CA certificate alone, for the ServerApp, which runs
    # researcher code and so must not see fl_server_certs (server.key) or
    # fl_server_keys. The EFS provisioning task copies ca.crt here from the
    # certificates it syncs (ecs_efs_provision.tf).
    var.fl_backend == "flower" ? {
      fl_server_ca = {
        path  = "/fl-server-net-1/ca"
        perms = "0750"
      }
    } : {},
  )
}

resource "aws_efs_access_point" "flip_fl" {
  for_each       = var.enable_efs ? local.efs_access_points : {}
  file_system_id = aws_efs_file_system.flip_fl[0].id

  posix_user {
    uid = 1001
    gid = 1001
  }

  root_directory {
    path = each.value.path
    creation_info {
      owner_uid   = 1001
      owner_gid   = 1001
      permissions = each.value.perms
    }
  }

  tags = {
    Name = "flip-fl-${each.key}"
  }
}

############################
# File system policy
############################
#
# TLS only, and each task role mounts only the access points its tasks declare,
# never as root (FLIP-SR-075). Roles are matched on aws:PrincipalArn, not named as
# principals, so the platform permissions boundary on them cannot deny the mount.
# The ServerApp's role may mount but not write (#2162): it runs researcher code,
# which holds the role's credentials, so its mounts are read-only at the IAM layer
# as well as by the task definition's mount flag.

locals {
  efs_read_write = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
  efs_access_points_by_role = merge({
    FlApi = {
      role          = aws_iam_role.ecs_fl_api_task.arn
      access_points = values(local.fl_api_task_volumes[var.fl_backend])
      actions       = local.efs_read_write
    }
    FlServer = {
      role          = aws_iam_role.ecs_fl_server_task.arn
      access_points = values(local.fl_server_task_volumes[var.fl_backend])
      actions       = local.efs_read_write
    }
    FlKitProvision = {
      role          = aws_iam_role.ecs_fl_kit_provision_task.arn
      access_points = values(local.fl_kit_provision_task_volumes[var.fl_backend])
      actions       = local.efs_read_write
    }
    },
    var.fl_backend == "flower" ? {
      FlServerApp = {
        role          = aws_iam_role.ecs_fl_serverapp_task[0].arn
        access_points = values(local.fl_serverapp_task_volumes)
        actions       = ["elasticfilesystem:ClientMount"]
      }
    } : {},
  )
}

resource "aws_efs_file_system_policy" "flip_fl" {
  count          = var.enable_efs ? 1 : 0
  file_system_id = aws_efs_file_system.flip_fl[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [{
        Sid       = "DenyUnencryptedTransport"
        Effect    = "Deny"
        Principal = { AWS = "*" }
        Action    = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite", "elasticfilesystem:ClientRootAccess"]
        Resource  = aws_efs_file_system.flip_fl[0].arn
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      }],
      [for name, r in local.efs_access_points_by_role : {
        Sid       = "Allow${name}"
        Effect    = "Allow"
        Principal = { AWS = "*" }
        Action    = r.actions
        Resource  = aws_efs_file_system.flip_fl[0].arn
        Condition = {
          StringEquals = {
            "aws:PrincipalArn"                 = r.role
            "elasticfilesystem:AccessPointArn" = [for ap in distinct(r.access_points) : aws_efs_access_point.flip_fl[ap].arn]
          }
        }
      }],
    )
  })
}

############################
# SG ingress: NFS from ECS tasks
############################

resource "aws_security_group_rule" "efs_ingress_ecs_fl_api" {
  count                    = var.enable_efs ? 1 : 0
  type                     = "ingress"
  description              = "NFS from ecs_fl_api tasks"
  from_port                = 2049
  to_port                  = 2049
  protocol                 = "tcp"
  security_group_id        = aws_security_group.efs_mount_target.id
  source_security_group_id = aws_security_group.ecs_fl_api.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "efs_ingress_ecs_fl_server" {
  count                    = var.enable_efs ? 1 : 0
  type                     = "ingress"
  description              = "NFS from ecs_fl_server tasks"
  from_port                = 2049
  to_port                  = 2049
  protocol                 = "tcp"
  security_group_id        = aws_security_group.efs_mount_target.id
  source_security_group_id = aws_security_group.ecs_fl_server.id

  # Replaced with the ECS group it names (ecs_sg.tf, FLIP#2093).
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_security_group_rule" "efs_ingress_ecs_fl_serverapp" {
  count                    = var.enable_efs && var.fl_backend == "flower" ? 1 : 0
  type                     = "ingress"
  description              = "NFS from ecs_fl_serverapp tasks"
  from_port                = 2049
  to_port                  = 2049
  protocol                 = "tcp"
  security_group_id        = aws_security_group.efs_mount_target.id
  source_security_group_id = aws_security_group.ecs_fl_serverapp[0].id

  lifecycle {
    create_before_destroy = true
  }
}
