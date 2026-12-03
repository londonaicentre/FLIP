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

# One-shot provisioning task that syncs the FL kit (FLARE) or creds (Flower)
# from S3 onto the EFS access points before the fl-api and fl-server ECS
# services start. The access points start empty, so this run creates the
# directory layout and fills it.

locals {
  # Root of this deployment's FLARE kits: also flip-api's FLARE_KITS_S3_URI (locals.tf).
  flare_kits_base_s3 = "s3://${aws_s3_bucket.aicentre_bucket.id}/fl-flare-participant-kits/${var.flare_kit_date}"

  # FLARE participant kits are produced by `nvflare provision` and uploaded
  # to the AI Centre bucket - NOT the FLIP bucket.
  # Bucket: aicentre_bucket; layout:
  #   fl-flare-participant-kits/{date}/net-1/services/fl-server-net-1/{startup,local}/...
  #   fl-flare-participant-kits/{date}/net-1/services/flip-fl-api-net-1/{startup,local}/...
  # NB: the fl-api kit dir on S3 keeps the docker-prefix `flip-fl-api-net-1`.
  fl_provision_base_s3 = "${local.flare_kits_base_s3}/net-1/services"

  # Flower creds are produced by `make -C fl-services/flower provision` (with
  # FLOWER_EXTRA_SERVER_SANS covering the Cloud Map + public FL hostnames)
  # and uploaded by its `upload-creds-to-s3` target. The prefix matches the
  # convention the K8s trust operator stages their SuperNode kit from — the
  # chart itself no longer fetches from S3 (a trust holds no FLIP credentials),
  # but the on-disk layout is the same one tree. Layout:
  #   fl-flower-participant-kits/{date}/net-1/{certificates,keys}/...
  # Root of this deployment's Flower kits: also flip-api's FLOWER_KITS_S3_URI (locals.tf).
  flower_kits_base_s3  = "s3://${aws_s3_bucket.aicentre_bucket.id}/fl-flower-participant-kits/${var.flower_kit_date}"
  flower_creds_base_s3 = "${local.flower_kits_base_s3}/net-1"

  # EFS volumes per backend, name → access-point key (efs.tf).
  fl_kit_provision_task_volumes = {
    nvflare = {
      "efs-fl-api-local"       = "fl_api_local"
      "efs-fl-api-startup"     = "fl_api_startup"
      "efs-fl-server-local"    = "fl_server_local"
      "efs-fl-server-startup"  = "fl_server_startup"
      "efs-fl-server-transfer" = "fl_server_transfer"
    }
    flower = {
      "efs-flower-certs" = "fl_server_certs"
      "efs-flower-keys"  = "fl_server_keys"
      "efs-flower-jobs"  = "fl_jobs"
      "efs-flower-ca"    = "fl_server_ca"
    }
  }
}

resource "null_resource" "provision_efs_certs" {
  count = var.enable_efs ? 1 : 0

  triggers = {
    s3_source = var.fl_backend == "flower" ? local.flower_creds_base_s3 : local.fl_provision_base_s3
    task_def  = aws_ecs_task_definition.efs_provision[0].arn
  }

  lifecycle {
    precondition {
      condition     = var.fl_backend != "flower" || var.flower_kit_date != ""
      error_message = "fl_backend=flower needs FLOWER_KIT_DATE set (S3 path fl-flower-participant-kits/<date>/ — provision + upload the creds first)."
    }
  }

  provisioner "local-exec" {
    command     = <<-EOT
      # A task role created in this same apply is not assumable everywhere at once (FLIP#1878):
      # that refusal alone is retried, for up to a minute.
      RUN_TASK_ERR=$(mktemp)
      for attempt in 1 2 3 4 5 6; do
        TASK_ARN=$(aws ecs run-task \
          --cluster ${aws_ecs_cluster.flip.name} \
          --task-definition ${aws_ecs_task_definition.efs_provision[0].arn} \
          --launch-type FARGATE \
          --network-configuration "awsvpcConfiguration={subnets=[${join(",", local.app_subnet_ids)}],securityGroups=[${aws_security_group.ecs_fl_server.id}],assignPublicIp=DISABLED}" \
          --count 1 \
          --region ${var.AWS_REGION} \
          --no-cli-pager \
          --query 'tasks[0].taskArn' \
          --output text 2>"$RUN_TASK_ERR") && break
        cat "$RUN_TASK_ERR" >&2
        grep -q "unable to assume the role" "$RUN_TASK_ERR" || exit 1
        TASK_ARN=""
        sleep 10
      done
      [ -n "$TASK_ARN" ] || { echo "ECS could not assume the EFS provisioning task's role after a minute."; exit 1; }

      echo "Provisioning task ARN: $TASK_ARN"

      aws ecs wait tasks-stopped \
        --cluster ${aws_ecs_cluster.flip.name} \
        --tasks "$TASK_ARN" \
        --region ${var.AWS_REGION}

      # The task's own container, by the name its task definition gives it: describe-tasks also
      # lists the GuardDuty Runtime Monitoring sidecar, often first, so containers[0] can be the
      # agent's exit code rather than the task's (FLIP#1447).
      CONTAINER='${jsondecode(aws_ecs_task_definition.efs_provision[0].container_definitions)[0].name}'
      EXIT_CODE=$(aws ecs describe-tasks \
        --cluster ${aws_ecs_cluster.flip.name} \
        --tasks "$TASK_ARN" \
        --region ${var.AWS_REGION} \
        --query "tasks[0].containers[?name=='$CONTAINER'].exitCode | [0]" \
        --output text) || { echo "Could not read the EFS provisioning task's exit code."; exit 1; }

      if [ -z "$EXIT_CODE" ] || [ "$EXIT_CODE" = "None" ]; then
        echo "EFS provisioning task $TASK_ARN reported no exit code for its $CONTAINER container: it never ran, or the task definition names another container."
        exit 1
      fi
      if [ "$EXIT_CODE" != "0" ]; then
        echo "EFS provisioning task failed with exit code $EXIT_CODE"
        exit 1
      fi

      echo "EFS provisioning task completed successfully."
    EOT
    interpreter = ["bash", "-c"]
  }
}

resource "aws_ecs_task_definition" "efs_provision" {
  count                    = var.enable_efs ? 1 : 0
  family                   = "efs-provision-certs"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.ecs_task_execution.arn
  # Its own role: the fl-server role runs FL job code and must not read the kits.
  task_role_arn = aws_iam_role.ecs_fl_kit_provision_task.arn

  container_definitions = jsonencode([
    {
      name = "provision-efs-certs"
      # Default amazon/aws-cli:2.22.35 from Docker Hub; the egress-less LZA
      # account overrides this to its ECR Public pull-through cache mirror via
      # EFS_PROVISION_IMAGE in the env file (FLIP#749).
      image = var.efs_provision_image
      # The amazon/aws-cli image's ENTRYPOINT is `aws`, so a command like
      # ["/bin/sh", "-c", ...] would get appended as args to aws and fail
      # with "Found invalid choice '/bin/sh'". Override entryPoint so the
      # shell is the actual entrypoint and the heredoc is its argument.
      entryPoint = ["/bin/sh", "-c"]
      command = var.fl_backend == "flower" ? [
        <<-SCRIPT
        set -e
        S3_BASE=${local.flower_creds_base_s3}
        echo "Syncing Flower creds from $S3_BASE to EFS..."

        # `aws s3 sync` of a prefix that does not exist copies nothing and exits 0, and
        # the SuperLink then starts without certificates. Fail here instead (FLIP#1738).
        aws s3 ls "$S3_BASE/certificates/server.pem" > /dev/null \
          || { echo "ERROR: no Flower kit at $S3_BASE (certificates/server.pem missing): check FLOWER_KIT_DATE"; exit 1; }

        # Same wipe-first rationale as the NVFLARE branch below: `aws s3 sync`
        # skips size+mtime-equivalent files, which can leave rotated creds
        # stale. certificates/ carries ca.crt + server.pem/server.key for the
        # SuperLink; keys/ the per-slot SuperNode public keys its supervisor
        # registers (#2162). Only the *.pub files: a SuperNode's private key
        # belongs to its trust. keys/ is not wiped: it also holds the keys of
        # enrolled trusts, which the supervisor writes and S3 never has
        # (FLIP#1851). --exact-timestamps replaces the kit's own keys instead:
        # without it a same-sized key uploaded later is skipped.
        # add_fl_kits_flower.sh runs this task with the keys/ sync alone as its
        # command, to copy new keys beside the ones already there.
        mkdir -p /mnt/flower-certs /mnt/flower-keys /mnt/flower-jobs /mnt/flower-ca
        find /mnt/flower-certs -mindepth 1 -delete 2>/dev/null || true
        find /mnt/flower-ca -mindepth 1 -delete 2>/dev/null || true
        aws s3 sync "$S3_BASE/certificates/" /mnt/flower-certs/
        aws s3 sync "$S3_BASE/keys/" /mnt/flower-keys/ --exclude "*" --include "*.pub" --exact-timestamps
        # The ServerApp's access point gets the CA certificate and nothing else (efs.tf).
        cp /mnt/flower-certs/ca.crt /mnt/flower-ca/ca.crt

        echo "EFS provisioning complete."
        SCRIPT
        ] : [
        <<-SCRIPT
        set -e
        S3_BASE=${local.fl_provision_base_s3}
        echo "Syncing NVFLARE participant kit from $S3_BASE to EFS..."

        # Same guard as the Flower branch: a missing prefix must not sync silently (FLIP#1738).
        aws s3 ls "$S3_BASE/fl-server-net-1/startup/" | grep -q . \
          || { echo "ERROR: no FLARE kit at $S3_BASE (fl-server-net-1/startup/ missing): check FLARE_KIT_DATE"; exit 1; }

        # fl-api-net-1: kit dir on S3 keeps the docker-prefix `flip-fl-api-net-1`.
        # NVFLARE participant kits are signed at provision time (signature.json
        # over each file). Editing any file post-sync trips
        # LoadResult.INVALID_SIGNATURE on fl-api startup, so the kit must be
        # regenerated upstream (see fl-services/nvflare/provision/net-1_project_stag.yml)
        # whenever a hostname/SAN changes and re-uploaded to S3 under a new
        # FLARE_KIT_DATE prefix.
        #
        # We wipe the access-point contents first because `aws s3 sync` skips
        # files when source/dest size + mtime "look equivalent", and a fresh
        # kit can have files with sizes coincidentally similar to the
        # previous one - leaving fed_admin.json or signature.json stale and
        # producing INVALID_SIGNATURE at fl-api boot. `find ... -delete` is
        # cheaper than recreating the access point and avoids a DB-level
        # lifecycle on the EFS file system.
        mkdir -p /mnt/fl-api/local /mnt/fl-api/startup
        find /mnt/fl-api/local -mindepth 1 -delete 2>/dev/null || true
        find /mnt/fl-api/startup -mindepth 1 -delete 2>/dev/null || true
        aws s3 sync "$S3_BASE/flip-fl-api-net-1/local/" /mnt/fl-api/local/
        aws s3 sync "$S3_BASE/flip-fl-api-net-1/startup/" /mnt/fl-api/startup/

        # fl-server-net-1: SSL key + cert live inside `local/` (NVFLARE puts
        # them under site-1/ssl-*), so no separate certs/keys mounts are
        # synced here. transfer/ is created empty for runtime use by the
        # NVFLARE server (training jobs write checkpoints there).
        mkdir -p /mnt/fl-server/local /mnt/fl-server/startup /mnt/fl-server/transfer
        find /mnt/fl-server/local -mindepth 1 -delete 2>/dev/null || true
        find /mnt/fl-server/startup -mindepth 1 -delete 2>/dev/null || true
        aws s3 sync "$S3_BASE/fl-server-net-1/local/" /mnt/fl-server/local/
        aws s3 sync "$S3_BASE/fl-server-net-1/startup/" /mnt/fl-server/startup/

        echo "EFS provisioning complete."
        SCRIPT
      ]

      # Read-only root filesystem (ECS.5, FLIP#1795) and a non-root user (ECS.20, FLIP#1796).
      # The sync writes only to the EFS mounts, whose access points act as 1001:1001 (efs.tf)
      # whatever the caller, so the task runs as that uid. amazon/aws-cli declares no VOLUME, so
      # /tmp and HOME are root-owned and not writable here; the CLI needs no local write.
      user                   = "1001:1001"
      readonlyRootFilesystem = true
      environment            = [{ name = "HOME", value = "/tmp" }]

      mountPoints = concat(
        [{ sourceVolume = "tmp", containerPath = "/tmp" }],
        var.fl_backend == "flower" ? [
          {
            sourceVolume  = "efs-flower-certs"
            containerPath = "/mnt/flower-certs"
          },
          {
            sourceVolume  = "efs-flower-keys"
            containerPath = "/mnt/flower-keys"
          },
          {
            sourceVolume  = "efs-flower-jobs"
            containerPath = "/mnt/flower-jobs"
          },
          {
            sourceVolume  = "efs-flower-ca"
            containerPath = "/mnt/flower-ca"
          },
          ] : [
          {
            sourceVolume  = "efs-fl-api-local"
            containerPath = "/mnt/fl-api/local"
          },
          {
            sourceVolume  = "efs-fl-api-startup"
            containerPath = "/mnt/fl-api/startup"
          },
          {
            sourceVolume  = "efs-fl-server-local"
            containerPath = "/mnt/fl-server/local"
          },
          {
            sourceVolume  = "efs-fl-server-startup"
            containerPath = "/mnt/fl-server/startup"
          },
          {
            sourceVolume  = "efs-fl-server-transfer"
            containerPath = "/mnt/fl-server/transfer"
          },
        ],
      )

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.ecs_fl_server_net_1.name
          awslogs-region        = var.AWS_REGION
          awslogs-stream-prefix = "efs-provision"
        }
      }
    }
  ])

  volume {
    name = "tmp"
  }

  # Mount the same EFS access points as the runtime services. The FLARE
  # branch does not mount the certs/keys access points (its kit carries the
  # SSL files under local/site-1/ssl-*); the Flower branch syncs them.
  dynamic "volume" {
    for_each = local.fl_kit_provision_task_volumes[var.fl_backend]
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
}
