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

# Four task roles, plus the ServerApp's on Flower and the signer's (run on NVFLARE only), + one execution role. Per-service task roles enforce least
# privilege at the IAM layer: even if fl-server is compromised via an untrusted
# FL client connection, its role cannot read AES_KEY_BASE64, trust API key
# hashes, or any other flip-api-only secret because those ARNs are absent
# from its policy.

data "aws_caller_identity" "current" {}

############################
# Trust policy (shared)
############################

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

############################
# Execution role (shared by all three services)
############################
#
# The execution role pulls images from ECR, writes container logs to
# CloudWatch, and resolves task definition `secrets` references. It does NOT
# read application secrets at runtime — that is the task role's job.

resource "aws_iam_role" "ecs_task_execution" {
  name               = "ecs-task-execution-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

resource "aws_iam_role_policy_attachment" "ecs_task_execution_managed" {
  role       = aws_iam_role.ecs_task_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Allow the execution role to resolve `secrets` references in task definitions
# to specific Secrets Manager + SSM ARNs. Scoped to FLIP resources only —
# never Resource = "*".
data "aws_iam_policy_document" "ecs_task_execution_secrets" {
  statement {
    sid       = "ReadFlipApiSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.flip_api_secret.secret_arn]
  }

  # Flower only (#2162): the SuperExec secret and the SuperLink supervisor key (main.tf).
  dynamic "statement" {
    for_each = var.fl_backend == "flower" ? [module.flower_hub_secret[0].secret_arn] : []
    content {
      sid       = "ReadFlowerHubSecret"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [statement.value]
    }
  }

  statement {
    sid     = "ReadFlipSsmParameters"
    actions = ["ssm:GetParameters", "ssm:GetParameter"]
    resources = [
      "arn:aws:ssm:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:parameter/flip/*",
    ]
  }

  statement {
    sid = "KmsDecryptFlipKey"
    actions = [
      "kms:Decrypt",
      "kms:GenerateDataKey",
      "kms:GenerateDataKeyWithoutPlaintext",
      "kms:DescribeKey",
    ]
    resources = [aws_kms_key.flip_app_key.arn]
  }
}

resource "aws_iam_role_policy" "ecs_task_execution_secrets" {
  name   = "flip-ecs-task-execution-secrets"
  role   = aws_iam_role.ecs_task_execution.id
  policy = data.aws_iam_policy_document.ecs_task_execution_secrets.json
}

# ECR pull-through cache import (FLIP#749). On the LZA account the
# task images come from in-account pull-through caches instead of the public
# registries — the account has no internet egress. Two cache rules exist
# (created out-of-band, not managed here): `ghcr/` mirroring
# ghcr.io/londonaicentre via a read-only PAT in the
# `ecr-pullthroughcache/ghcr` secret, and a credential-less `ecr-public/` rule
# for the EFS-provision utility image. The first pull of a new tag triggers a
# service-side upstream import, which the pulling principal must be allowed to
# perform (plus repository creation on a cache miss); already-cached pulls need
# only the managed execution-role policy above.
data "aws_iam_policy_document" "ecs_task_execution_ecr_pull_through" {
  statement {
    sid = "EcrPullThroughCacheImport"
    actions = [
      "ecr:BatchImportUpstreamImage",
      "ecr:CreateRepository",
    ]
    resources = [
      "arn:aws:ecr:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:repository/ghcr/*",
      "arn:aws:ecr:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:repository/ecr-public/*",
    ]
  }
}

resource "aws_iam_role_policy" "ecs_task_execution_ecr_pull_through" {
  name   = "flip-ecs-task-execution-ecr-pull-through"
  role   = aws_iam_role.ecs_task_execution.id
  policy = data.aws_iam_policy_document.ecs_task_execution_ecr_pull_through.json
}

# FLIP#1479: unconditional now that LZA is the only network; the address loses its index.
moved {
  from = aws_iam_role_policy.ecs_task_execution_ecr_pull_through[0]
  to   = aws_iam_role_policy.ecs_task_execution_ecr_pull_through
}

############################
# flip-api task role
############################
#
# flip-api needs full access to flip-api-only secrets, the user pool for
# Cognito admin operations, the verified SES identity for emails, and the
# FLIP S3 buckets for model file IO.

resource "aws_iam_role" "ecs_flip_api_task" {
  name               = "ecs-flip-api-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

data "aws_iam_policy_document" "ecs_flip_api_task" {
  statement {
    sid       = "ReadFlipApiSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.flip_api_secret.secret_arn]
  }

  # ECS Exec transport (`aws ecs execute-command`, gated service-side by
  # var.ecs_exec_enabled). Without these the ExecuteCommandAgent reports
  # RUNNING but its SSM control channel never opens and every exec fails
  # TargetNotConnected — needed e.g. for hub-side register_trust against the
  # ECS hub (README "Registering trusts against the ECS hub"; FLIP#938).
  # ssmmessages has no resource-level scoping.
  statement {
    sid = "EcsExecSsmMessages"
    actions = [
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
    ]
    resources = ["*"]
  }

  # Mint IAM auth tokens to connect through RDS Proxy (FLIP#556). Scoped to the
  # one proxy + the single DB user flip-api connects as — the proxy itself uses
  # the master secret to reach RDS, so no static DB password lives in the app.
  statement {
    sid     = "RdsProxyIamConnect"
    actions = ["rds-db:connect"]
    resources = [
      "arn:aws:rds-db:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:dbuser:${local.rds_proxy_resource_id}/${var.POSTGRES_USER}",
    ]
  }

  statement {
    sid = "CognitoUserPool"
    actions = [
      "cognito-idp:AdminCreateUser",
      "cognito-idp:AdminDeleteUser",
      "cognito-idp:AdminDisableUser",
      "cognito-idp:AdminEnableUser",
      "cognito-idp:AdminGetUser",
      "cognito-idp:AdminSetUserMFAPreference",
      "cognito-idp:AdminSetUserPassword",
      "cognito-idp:AdminUserGlobalSignOut",
      "cognito-idp:DescribeUserPoolClient",
      # A public, unauthenticated operation IAM does not gate; listed so the
      # FLIP#1367 guard's "every call is granted" rule holds without exceptions.
      "cognito-idp:ForgotPassword",
      "cognito-idp:ListUsers",
    ]
    resources = [module.cognito.user_pool_arn]
  }

  statement {
    sid     = "SesSend"
    actions = ["ses:SendEmail", "ses:SendRawEmail", "ses:SendTemplatedEmail"]
    # SES authorises a templated send against the template as well as the sender
    # identity (FLIP#1840). Pinned by tests/test_flip_api_ses_iam.py.
    # A domain identity authorises every address on the domain, so it is granted
    # only once the sender is on it, and the From address is pinned either way.
    resources = concat(
      [module.ses.sender_identity_arn],
      var.SES_SENDER_EMAIL != "" ? [module.ses.sender_domain_identity_arn] : [],
      module.ses.template_arns,
    )
    condition {
      test     = "StringEquals"
      variable = "ses:FromAddress"
      values   = [local.ses_sender_email]
    }
  }

  statement {
    sid = "S3FlipBuckets"
    # s3:CopyObject is not a real IAM action — AWS implements server-side copy
    # via s3:GetObject on the source + s3:PutObject on the destination, both
    # already granted below — so we don't list CopyObject explicitly.
    actions = [
      "s3:DeleteObject",
      "s3:GetBucketLocation",
      "s3:GetObject",
      "s3:HeadObject",
      "s3:ListBucket",
      "s3:PutObject",
    ]
    resources = [
      module.flip_model_files_uploads_bucket.bucket_arn,
      "${module.flip_model_files_uploads_bucket.bucket_arn}/*",
      module.flip_fl_results_bucket.bucket_arn,
      "${module.flip_fl_results_bucket.bucket_arn}/*",
      module.flip_app_bundles_bucket.bucket_arn,
      "${module.flip_app_bundles_bucket.bucket_arn}/*",
    ]
  }

  # An FL job uploads its results as a multipart upload flip-api starts and
  # presigns (s3:PutObject above covers create, part and complete). flip-api
  # aborts a model's unfinished upload before starting another, and one that
  # fails.
  statement {
    sid       = "S3AbortFlResultsUploads"
    actions   = ["s3:AbortMultipartUpload"]
    resources = ["${module.flip_fl_results_bucket.bucket_arn}/*"]
  }

  statement {
    sid       = "S3ListFlResultsUploads"
    actions   = ["s3:ListBucketMultipartUploads"]
    resources = [module.flip_fl_results_bucket.bucket_arn]
  }

  # The FL participant kits, read-only: operators write them, and flip-api only
  # lists kit slots and reads a trust's own kit files to hand them out (trust_kit.py).
  statement {
    sid     = "S3ReadFlKits"
    actions = ["s3:GetObject"]
    resources = [
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-participant-kits/*/net-*/services/Trust_*/startup/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-participant-kits/*/net-*/services/Trust_*/local/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flower-participant-kits/*/net-*/certificates/ca.crt",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flower-participant-kits/*/net-*/keys/supernode_credentials_*",
    ]
  }

  statement {
    sid       = "S3ListFlKits"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.aicentre_bucket.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values = [
        "fl-flare-participant-kits/*", "fl-flare-participant-kits",
        "fl-flower-participant-kits/*", "fl-flower-participant-kits",
      ]
    }
  }

  statement {
    sid = "KmsDecryptFlipKey"
    actions = [
      "kms:Decrypt",
      "kms:GenerateDataKey",
      "kms:GenerateDataKeyWithoutPlaintext",
      "kms:DescribeKey",
    ]
    resources = [aws_kms_key.flip_app_key.arn]
  }

  # The FLARE CA state is for operators only: no ECS task role reads it, under its
  # own prefix or where it sat among the kits before the move.
  statement {
    sid     = "DenyFlCaState"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-ca-state/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-participant-kits/*/state/*",
    ]
  }

  # Ephemeral SSM parameter handoff for register_trust (S-1 fix).
  # `register-trusts.sh` mints a one-off parameter under this prefix before
  # spawning the ECS task; the task writes the kit JSON here as a
  # SecureString (encrypted with the AWS-managed `alias/aws/ssm`, no extra
  # KMS grant needed); the deploy script reads + deletes it immediately
  # after. Scope is intentionally narrow — only the ephemeral prefix.
  statement {
    sid = "SsmTrustKitEphemeralWrite"
    actions = [
      "ssm:PutParameter",
      "ssm:DeleteParameter",
    ]
    resources = ["arn:aws:ssm:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:parameter/flip/trust-kits/ephemeral/*"]
  }
}

resource "aws_iam_role_policy" "ecs_flip_api_task" {
  name   = "flip-api-task-policy"
  role   = aws_iam_role.ecs_flip_api_task.id
  policy = data.aws_iam_policy_document.ecs_flip_api_task.json
}

############################
# fl-api task role
############################
#
# fl-api is internal-only and orchestrates FL training jobs against fl-server.
# It does not read application secrets and does not need S3, Cognito, or SES.
# CloudWatch Logs is granted via the execution role (LogConfiguration writes
# come from the agent, not the task role). Its task-role grants are the
# ECS Exec transport (see EcsExecSsmMessages on flip-api) — without it
# `aws ecs execute-command` into fl-api fails TargetNotConnected, so there
# is no way to inspect a stuck FL run (e.g. read `flwr ls`/`flwr log`
# against the SuperLink) on ECS — and, on Flower, replacing the ServerApp task.

data "aws_iam_policy_document" "ecs_fl_api_task" {
  statement {
    sid = "EcsExecSsmMessages"
    actions = [
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
    ]
    resources = ["*"]
  }

  # Flower only (#2162): fl-api stops the fl-serverapp-net-1 task before each run and
  # waits for the fresh one the service starts, so a ServerApp never outlives its run
  # (fl_api/utils/serverapp_recycle.py). Listing is scoped to this cluster: ListTasks is
  # authorised against container instances, of which Fargate has none, so no tag can
  # narrow it. Describing and stopping are scoped to the ServerApp's own tasks.
  dynamic "statement" {
    for_each = var.fl_backend == "flower" ? [1] : []
    content {
      sid     = "ListServerAppTasks"
      actions = ["ecs:ListTasks"]
      # ListTasks names no task; the cluster condition is its scope.
      resources = ["*"]
      condition {
        test     = "ArnEquals"
        variable = "ecs:cluster"
        values   = [aws_ecs_cluster.flip.arn]
      }
    }
  }

  dynamic "statement" {
    for_each = var.fl_backend == "flower" ? [1] : []
    content {
      sid       = "StopServerAppTasks"
      actions   = ["ecs:DescribeTasks", "ecs:StopTask"]
      resources = ["arn:aws:ecs:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:task/${aws_ecs_cluster.flip.name}/*"]
      condition {
        test     = "ArnEquals"
        variable = "ecs:cluster"
        values   = [aws_ecs_cluster.flip.arn]
      }
      # The ServerApp service's tasks alone, by the tag it propagates (ecs_services.tf),
      # never flip-api's or the SuperLink's.
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/flip:role"
        values   = [local.flower_serverapp_tag["flip:role"]]
      }
    }
  }
}

resource "aws_iam_role" "ecs_fl_api_task" {
  name               = "ecs-fl-api-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

resource "aws_iam_role_policy" "ecs_fl_api_task" {
  name   = "fl-api-task-policy"
  role   = aws_iam_role.ecs_fl_api_task.id
  policy = data.aws_iam_policy_document.ecs_fl_api_task.json
}

############################
# fl-server task role
############################
#
# fl-server takes FL clients' connections through the NLB and, on NVFLARE, runs
# FL job code. Its role grants ECS Exec and nothing else: no bucket, no KMS key,
# no secret. A job's hub credential reaches it on the volume it shares
# with the fl-api. The Flower SuperLink's supervisor key and SuperExec secret are
# task-definition secrets, which the execution role resolves, not this role.

resource "aws_iam_role" "ecs_fl_server_task" {
  name               = "ecs-fl-server-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

data "aws_iam_policy_document" "ecs_fl_server_task" {
  # ECS Exec transport (see EcsExecSsmMessages on flip-api) — without it
  # `aws ecs execute-command` into fl-server fails TargetNotConnected, so a
  # stuck SuperLink/ServerApp can't be inspected live on ECS.
  statement {
    sid = "EcsExecSsmMessages"
    actions = [
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
    ]
    resources = ["*"]
  }

  # No S3 or KMS grant: this role runs FL job code. A job uploads its results
  # through URLs flip-api presigns for that job's own object, and the server's
  # kit reaches it on EFS, synced by the efs-provision-certs task under its own
  # role below.
}

resource "aws_iam_role_policy" "ecs_fl_server_task" {
  name   = "fl-server-task-policy"
  role   = aws_iam_role.ecs_fl_server_task.id
  policy = data.aws_iam_policy_document.ecs_fl_server_task.json
}

############################
# fl-serverapp task role (Flower only)
############################
#
# The ServerApp's role carries no policy at all (#2162): it calls flip-api over
# Cloud Map with its job's credential, uploads results through URLs flip-api
# presigns, and is never exec'd into. The EFS file system policy (efs.tf) names
# it for the two access points it mounts.

resource "aws_iam_role" "ecs_fl_serverapp_task" {
  count              = var.fl_backend == "flower" ? 1 : 0
  name               = "ecs-fl-serverapp-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

############################
# fl-signer task role
############################
#
# The only role that may sign with the FL root keys (kms.tf, FLIP#1851), and it holds
# nothing else: no secret, no bucket, and no ECS Exec, which would hand its
# credentials to whoever may exec into the task. The keys' policy names this role;
# the statement here is the identity half of the same grant. Like the keys it exists
# on both backends (their policy names it); only NVFLARE runs a task under it.

resource "aws_iam_role" "ecs_fl_signer_task" {
  name               = "ecs-fl-signer-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

data "aws_iam_policy_document" "ecs_fl_signer_task" {
  statement {
    sid       = "SignWithFlRootKeys"
    actions   = ["kms:GetPublicKey", "kms:Sign"]
    resources = [for key in aws_kms_key.fl_root : key.arn]
  }
}

resource "aws_iam_role_policy" "ecs_fl_signer_task" {
  name   = "fl-signer-task-policy"
  role   = aws_iam_role.ecs_fl_signer_task.id
  policy = data.aws_iam_policy_document.ecs_fl_signer_task.json
}

############################
# FL kit provisioning task role
############################
#
# The one-shot efs-provision-certs task (ecs_efs_provision.tf) syncs the hub's
# side of the FL kit from the AICENTRE bucket onto EFS. It reads only the
# objects it syncs: the FLARE server and FL API kits, or the Flower SuperLink
# certificates and SuperNode public keys, never a trust's kit or private key.

resource "aws_iam_role" "ecs_fl_kit_provision_task" {
  name               = "ecs-fl-kit-provision-task-role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
  # FLIP#962: the CI apply role may only create or grant to a boundary-carrying
  # role. See locals.tf and ci/main.tf.
  permissions_boundary = local.iam_permissions_boundary_arn
}

data "aws_iam_policy_document" "ecs_fl_kit_provision_task" {
  statement {
    sid     = "S3ReadFlKit"
    actions = ["s3:GetObject", "s3:HeadObject"]
    resources = [
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-participant-kits/*/net-1/services/fl-server-net-1/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flare-participant-kits/*/net-1/services/flip-fl-api-net-1/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flower-participant-kits/*/net-1/certificates/*",
      "${aws_s3_bucket.aicentre_bucket.arn}/fl-flower-participant-kits/*/net-1/keys/*.pub",
    ]
  }

  # No s3:GetBucketLocation: a GetBucketLocation request carries no s3:prefix
  # context key, so under the prefix condition the grant could never authorize.
  statement {
    sid       = "S3ListAicentreBucketForKit"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.aicentre_bucket.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values = [
        "fl-flare-participant-kits/*", "fl-flare-participant-kits",
        "fl-flower-participant-kits/*", "fl-flower-participant-kits",
      ]
    }
  }

  # The bucket is SSE-KMS under the FLIP key; reading needs Decrypt only.
  statement {
    sid       = "KmsDecryptFlipKey"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.flip_app_key.arn]
  }
}

resource "aws_iam_role_policy" "ecs_fl_kit_provision_task" {
  name   = "fl-kit-provision-task-policy"
  role   = aws_iam_role.ecs_fl_kit_provision_task.id
  policy = data.aws_iam_policy_document.ecs_fl_kit_provision_task.json
}
