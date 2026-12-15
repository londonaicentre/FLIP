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

############################
# FLIP application S3 buckets
############################
#
# One bucket per tenant, because the three have materially different access
# patterns:
#
#   - model file uploads (researcher → browser POST → AV-scan → flip-api reads)
#   - FL results (fl-server writes; researcher downloads via browser GET)
#   - FL app bundles (server-only — flip-api copies base → destination)
#
# CORS is bucket-wide in S3, so a shared bucket would widen any CORS change
# across every consumer. Each bucket has the minimum CORS surface its tenant
# needs:
#
#   - flip-model-files-uploads: CORS POST + GET (presigned POST policy enforces
#     a content-length-range cap and optional Content-Type at the S3 edge —
#     see flip-api/src/flip_api/utils/s3_client.py::get_put_presigned_post;
#     GET is for the presigned-URL model-file download, FLIP#784)
#   - flip-fl-results: CORS GET (browser presigned download)
#   - flip-app-bundles: no CORS resource (server-only, never browser-direct)

module "flip_model_files_uploads_bucket" {
  source      = "./modules/flip_s3_bucket"
  bucket_name = var.FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME
  # Researcher uploads use a presigned POST policy minted by
  # `get_put_presigned_post` in
  # flip-api/src/flip_api/file_services/presigned_url_for_upload.py. The
  # policy bakes in `["content-length-range", 0, MAX_MODEL_FILE_BYTES]`
  # (and locks Content-Type when the caller supplies one), so S3 rejects
  # oversized or wrong-type uploads at the edge — the hub never sees them.
  # GET is for model-file downloads: `download_file.py` hands the browser a
  # presigned GET URL (FLIP#784) instead of proxying bytes through flip-api,
  # so the bucket needs to accept a direct browser GET.
  cors_methods = ["POST", "GET"]
  # local.ui_origin (cloudfront.tf) — the canonical subdomain, or the default
  # CloudFront domain on a zone-less bring-up (FLIP#749).
  cors_allowed_origins  = [local.ui_origin]
  kms_key_arn           = aws_kms_key.flip_app_key.arn
  logging_target_bucket = local.access_logs_bucket_name
  mfa_delete_protection = true
  # This bucket holds both model-file prefixes, and the scan pipeline (#52)
  # churns objects in both: rejected uploads are deleted from `uploaded/`,
  # promoted ones are copied to `scanned/` and then deleted from `uploaded/`.
  # Every one of those deletes leaves a noncurrent version behind on this
  # versioned bucket. 30 days keeps a forensic window on quarantined files
  # while bounding the storage those tombstones accumulate.
  noncurrent_version_expiration_days = 30
  # The module enables server access logging to flip_access_logs; force it
  # to wait for the LogDelivery ACL grant on that destination bucket so the
  # first-apply order is `ACL → bucket_logging`.
  depends_on = [aws_s3_bucket_acl.flip_access_logs]
}

module "flip_fl_results_bucket" {
  source                = "./modules/flip_s3_bucket"
  bucket_name           = var.FLIP_FL_RESULTS_BUCKET_NAME
  cors_methods          = ["GET"]
  cors_allowed_origins  = [local.ui_origin]
  kms_key_arn           = aws_kms_key.flip_app_key.arn
  logging_target_bucket = local.access_logs_bucket_name
  mfa_delete_protection = true
  # No noncurrent-version expiry: results cannot be regenerated without
  # re-running the job, and an expiry would let a plain DeleteObject remove
  # them for good once the window passed, with no MFA.
  depends_on = [aws_s3_bucket_acl.flip_access_logs]
}

module "flip_app_bundles_bucket" {
  source      = "./modules/flip_s3_bucket"
  bucket_name = var.FLIP_APP_BUNDLES_BUCKET_NAME
  # No CORS: flip-api is the only consumer and reaches the bucket via boto3.
  logging_target_bucket              = local.access_logs_bucket_name
  kms_key_arn                        = aws_kms_key.flip_app_key.arn
  noncurrent_version_expiration_days = 30
  depends_on                         = [aws_s3_bucket_acl.flip_access_logs]
}

############################
# Public demo bucket (FLIP#2012)
############################
#
# Read by the demo's own distribution in the networking account (see README,
# "Public demo"). Two departures from the sibling buckets: AES256, because a
# cross-account CloudFront cannot decrypt with this account's CMK (as for
# aws_s3_bucket.flip_ui); and an extra statement in the module's one bucket
# policy. The grant has no s3:ListBucket, so a missing key 403s, and an empty
# AWS:SourceArn matches nothing until the distribution's ARN is set.
module "flip_demo_bucket" {
  count = var.FLIP_DEMO_BUCKET_NAME != "" ? 1 : 0

  source                = "./modules/flip_s3_bucket"
  bucket_name           = var.FLIP_DEMO_BUCKET_NAME
  logging_target_bucket = local.access_logs_bucket_name
  sse_algorithm         = "AES256"

  noncurrent_version_expiration_days = 30

  extra_bucket_policy_statements_json = jsonencode([{
    Sid       = "AllowCloudFrontOACDemo"
    Effect    = "Allow"
    Principal = { Service = "cloudfront.amazonaws.com" }
    Action    = "s3:GetObject"
    Resource  = "arn:aws:s3:::${var.FLIP_DEMO_BUCKET_NAME}/*"
    Condition = {
      StringEquals = {
        "AWS:SourceArn" = var.lza_web_demo_distribution_arn
      }
    }
  }])

  depends_on = [aws_s3_bucket_acl.flip_access_logs]
}

output "FlipDemoBucketName" {
  description = "S3 bucket holding the public demo (FLIP#2012), or null when FLIP_DEMO_BUCKET_NAME is empty"
  value       = try(module.flip_demo_bucket[0].bucket_id, null)
}

############################
# AI Centre S3 Bucket
############################

resource "aws_s3_bucket" "aicentre_bucket" {
  bucket = var.AICENTRE_BUCKET_NAME
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "aicentre_bucket" {
  bucket                  = aws_s3_bucket.aicentre_bucket.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "aicentre_bucket" {
  bucket = aws_s3_bucket.aicentre_bucket.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.flip_app_key.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "aicentre_bucket" {
  bucket = aws_s3_bucket.aicentre_bucket.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Security Hub S3.13 (FLIP#1796): abort incomplete multipart uploads after 7 days.
resource "aws_s3_bucket_lifecycle_configuration" "aicentre_bucket" {
  bucket = aws_s3_bucket.aicentre_bucket.id

  rule {
    id     = "abort-incomplete-multipart-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  # Versioning is on, so each replaced or deleted object would otherwise keep
  # its previous version for ever.
  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }

  depends_on = [aws_s3_bucket_versioning.aicentre_bucket]
}

# Enforce HTTPS-only access to the AI Centre bucket. Denies any S3
# action over plain HTTP — covers reads, writes, deletes, and bucket-
# level operations like ListBucket. Matches the defense-in-depth
# pattern used by the module-managed buckets in modules/flip_s3_bucket.
resource "aws_s3_bucket_policy" "aicentre_bucket_https_only" {
  bucket = aws_s3_bucket.aicentre_bucket.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyHTTP"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource = [
        aws_s3_bucket.aicentre_bucket.arn,
        "${aws_s3_bucket.aicentre_bucket.arn}/*",
      ]
      Condition = {
        Bool = {
          "aws:SecureTransport" = "false"
        }
      }
    }]
  })
}

# Server access logging for the AI Centre bucket. Depends on the
# LogDelivery ACL grant so AWS doesn't reject the logging-enable call
# on first apply.
resource "aws_s3_bucket_logging" "aicentre_bucket" {
  bucket = aws_s3_bucket.aicentre_bucket.id

  target_bucket = aws_s3_bucket.flip_access_logs.id
  target_prefix = "${aws_s3_bucket.aicentre_bucket.bucket}/"

  depends_on = [aws_s3_bucket_acl.flip_access_logs]
}

############################
# Cognito
############################

module "cognito" {
  source = "./modules/cognito"

  user_pool_name = var.flip_user_pool_name
  client_name    = var.flip_cognito_client
  # Hostname stamped into invite emails; derived from local.ui_origin
  # (cloudfront.tf) so a zone-less bring-up (FLIP#749) sends the reachable
  # CloudFront default domain rather than a dead subdomain. Identical to
  # var.hub_domain whenever DNS is managed.
  sign_in_hostname = trimprefix(local.ui_origin, "https://")
  # Managed Login (v2) blocks PrivateLink access to cognito-idp, and the LZA
  # account's ONLY path to Cognito is the central interface endpoint -- flip-api
  # cannot boot against a v2 pool there (FLIP#749). Cosmetic either way: the
  # FLIP UI signs in via the SDK, not the hosted UI.
  managed_login_version   = 1
  user_pool_tier          = "LITE"
  create_hosted_ui_domain = false
  admin_email             = var.flip_cognito_admin_email
  researcher_email        = var.flip_cognito_researcher_email
  seed_user_password      = var.ADMIN_USER_PASSWORD
  templates_dir           = "${path.module}/templates/cognito"
  # Off by default: Cognito keeps its built-in sender (FLIP#592).
  ses_identity_arn = var.cognito_email_via_ses ? module.ses.sender_domain_identity_arn : ""
  ses_from_email   = var.SES_SENDER_EMAIL
  # callback_urls is NOT cosmetic — it is this environment's live browser CORS
  # allowlist. Do not trim it without reading the following.
  #
  # The UI signs in with USER_SRP_AUTH (Cognito's native flow, not an OAuth2
  # redirect), so Cognito itself never redirects to these URLs. flip-api reads
  # them back instead: the Cognito identity provider's allowed_origins()
  # (flip_api/auth/identity/cognito.py) calls
  # describe_user_pool_client, normalizes each CallbackURL to a
  # scheme://host[:port] origin, and CORSMiddleware serves that list with
  # allow_credentials=true. Every browser origin that must call the API in
  # stag/prod therefore has to be listed here, and removing one silently blocks
  # that origin. No runtime test can catch it — the API reads the list from live
  # Cognito at start-up, not from this file — so the guard is static, over this
  # source (see tests/test_cognito_callback_urls.py).
  #
  # Operationally: a change here takes effect at the NEXT flip-api start, not at
  # apply time. main.py's lifespan reads the list once and CORSMiddleware holds
  # it by reference, so restart the flip-api service after applying. The full
  # runbook — targeted apply (never a full stag/prod apply), restart, and the two
  # verification steps — is in README.md, "Changing the browser CORS allowlist
  # (Cognito callback_urls)".
  #
  # localhost is deliberately absent: this root stack is stag/prod only. Local
  # development has no Cognito — it signs in through Keycloak, whose realm
  # registers the localhost origins (deploy/keycloak/flip-realm.json).
  #
  # The one origin is local.ui_origin (cloudfront.tf) rather than a literal
  # "https://${var.hub_domain}": the two are the same string wherever DNS
  # is managed, and while it is not (FLIP#749) the local resolves to the edge
  # distribution's domain, which is the browser origin there. It is the same value fed to the S3 bucket CORS
  # rules above, so the two allowlists cannot drift apart.
  callback_urls = [local.ui_origin]

  # Not read by flip-api; only Cognito's hosted UI would honour these as
  # post-logout redirect targets, and the module sets
  # allowed_oauth_flows_user_pool_client = false, so the hosted UI is not enabled
  # for this client. Kept non-empty and localhost-free so the stag/prod client advertises
  # no redirect target that isn't a real FLIP origin. logout_urls is Optional in
  # the provider schema and need not mirror callback_urls.
  logout_urls = [local.ui_origin]
}
