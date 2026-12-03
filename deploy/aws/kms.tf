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

# FLIP application KMS CMK. Used for S3 SSE-KMS (all four buckets) and
# Secrets Manager encryption.
#
# Uses the default key policy (no explicit policy argument), which grants
# full control to the AWS account root user and lets IAM-based grants
# (kms:Decrypt, kms:GenerateDataKey*, etc.) on the caller roles suffice.

resource "aws_kms_key" "flip_app_key" {
  # checkov:skip=CKV2_AWS_64:default key policy + IAM grants is the documented design (see file header) — account-root control, no cross-account principals
  description             = "FLIP application encryption key"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  # No explicit policy — default policy grants the account root full control
  # and IAM-based access control is sufficient.
}

resource "aws_kms_alias" "flip_app_key" {
  name          = "alias/flip-app-key"
  target_key_id = aws_kms_key.flip_app_key.id
}

############################
# FL root keys (FLIP#1851)
############################
#
# One asymmetric key per FL net: the net's root of trust on NVFLARE. The fl-signer
# service signs trusts' certificates with it, and the net's root certificate is
# derived from its public key, so nothing else has to be stored. The private key
# never leaves KMS.
#
# The key policy is explicit and does NOT hand the key to IAM: the account is
# given the management actions only, so no IAM permission (an administrator's or
# the CI apply role's kms:*) can sign, and kms:CreateGrant, which could delegate
# signing, is given to nobody. Only the signer's task role may sign. Whoever can
# rewrite the policy (kms:PutKeyPolicy) could still let themselves in; that is a
# CloudTrail event on this key, not a silent use of it.

locals {
  # The signer runs on NVFLARE only: Flower's SuperNodes authenticate with their own key
  # pairs. The keys, their policy and the signer's role exist on both backends, so that
  # switching an estate's backend never plans to destroy a key (prevent_destroy below).
  fl_signer_enabled = var.fl_backend == "nvflare"
  fl_root_key_nets  = toset(["net-1"])
}

data "aws_iam_policy_document" "fl_root_key" {
  # checkov:skip=CKV_AWS_109:a key policy — "*" is the key it is attached to, and the principals are named
  # checkov:skip=CKV_AWS_111:a key policy — "*" is the key it is attached to, and the principals are named
  # checkov:skip=CKV_AWS_356:a key policy — "*" is the key it is attached to, and the principals are named

  statement {
    sid = "AccountManagesTheKeyButCannotSign"
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
    actions = [
      "kms:CancelKeyDeletion",
      "kms:CreateAlias",
      "kms:DeleteAlias",
      "kms:DescribeKey",
      "kms:DisableKey",
      "kms:EnableKey",
      "kms:GetKeyPolicy",
      "kms:GetKeyRotationStatus",
      "kms:GetPublicKey",
      "kms:ListGrants",
      "kms:ListKeyPolicies",
      "kms:ListResourceTags",
      "kms:PutKeyPolicy",
      "kms:ScheduleKeyDeletion",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:UpdateAlias",
      "kms:UpdateKeyDescription",
    ]
    resources = ["*"]
  }

  statement {
    sid = "SignerReadsThePublicKey"
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.ecs_fl_signer_task.arn]
    }
    actions   = ["kms:GetPublicKey"]
    resources = ["*"]
  }

  statement {
    sid = "SignerSigns"
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.ecs_fl_signer_task.arn]
    }
    actions   = ["kms:Sign"]
    resources = ["*"]
    # The one algorithm the signer uses (fl-services/signer).
    condition {
      test     = "StringEquals"
      variable = "kms:SigningAlgorithm"
      values   = ["RSASSA_PKCS1_V1_5_SHA_256"]
    }
  }
}

resource "aws_kms_key" "fl_root" {
  for_each = local.fl_root_key_nets

  description              = "FLIP FL root key of ${each.key}: signs the net's NVFLARE certificates"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "RSA_4096"
  deletion_window_in_days  = 30
  policy                   = data.aws_iam_policy_document.fl_root_key.json

  # Every certificate of the net chains to this key: losing it re-enrols every trust.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "fl_root" {
  for_each = aws_kms_key.fl_root

  name          = "alias/flip-fl-root-${each.key}"
  target_key_id = each.value.id
}
