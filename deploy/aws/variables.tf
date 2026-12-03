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

variable "AWS_REGION" {
  type = string
}

variable "environment" {
  description = "Deployment environment. 'prod' enables RDS hardening (deletion protection + final snapshot); any other value (e.g. 'stag') keeps the database disposable for fast tear-down."
  type        = string
  default     = "stag"
  validation {
    condition     = contains(["prod", "stag"], var.environment)
    error_message = "environment must be either 'prod' or 'stag'."
  }
}

variable "lza_vpc_name" {
  description = "Name tag of the platform-managed VPC to discover. The subnet lookups derive their Name-tag patterns from it (<name>-app-*, <name>-data-*)."
  type        = string
  default     = "AWSAccelerator-eu-west-2-prod"
}

variable "networking_ingress_cidrs" {
  description = "CIDRs of the networking account's ingress-VPC subnets (the edge NLB and CloudFront relay path over the TGW), admitted onto the LZA internal NLB's FL and web listeners (fl_ingress_lza.tf). Empty by default so the stack applies standalone; the value comes from the networking account."
  type        = list(string)
  default     = []
}

variable "lza_fl_nlb_host_num" {
  description = "Host number (cidrhost index) assigned to the internal FL NLB's static private IP in each app subnet via subnet_mapping (fl_ingress_lza.tf) — e.g. 251 in 10.12.0.0/24 gives 10.12.0.251. Assigned (not discovered) so the IPs are known at plan time and stable by construction; keep it high, clear of DHCP-assigned task/ALB ENIs, and DIFFERENT from the e2e harness's fl_nlb_host_num (250) while both stacks share the app subnets (FLIP#829)."
  type        = number
  default     = 251
}

variable "lza_web_edge_domain" {
  description = "Domain name of the networking account's edge CloudFront distribution -- the user-facing front door (FLIP#749 WP3). Used for local.ui_origin (CORS / UI origin URL)."
  type        = string
  default     = ""
}

variable "lza_web_edge_distribution_arn" {
  description = "ARN of the networking account's edge CloudFront distribution, granted s3:GetObject on the flip-ui bucket via cross-account OAC."
  type        = string
  default     = ""
}

variable "lza_web_demo_distribution_arn" {
  description = "ARN of the networking account's CloudFront distribution for the public demo's own host (FLIP#2012), granted s3:GetObject on the demo bucket via cross-account OAC. Empty until that distribution exists: the grant then matches no distribution."
  type        = string
  default     = ""
}

# POSTGRES_USER / POSTGRES_DB are configuration, not credentials, and are treated
# as such consistently (FLIP#962): NOT `sensitive` here, and stored as GitHub
# environment *variables* rather than environment secrets.
#
# The inconsistency this replaces was storing them as secrets while leaving them
# un-`sensitive`. That bought nothing: both land in the flip-api container
# definition (locals.tf), and the PR plan comment on this public repository is
# built by tf-via-pr from the plan output — GitHub's log masking does not reach an
# API payload, so a "secret" appeared there in the clear anyway.
#
# Marking them `sensitive` is the other way to make it consistent, and is worse:
# sensitivity propagates, so the whole `container_definitions` attribute renders
# as `(sensitive value)` and the image-tag diff that the FLIP#751 pin exists to
# make reviewable disappears with it.
#
# Neither is a credential. Production authenticates to Postgres through RDS Proxy
# with a per-connection IAM token (rds_proxy.tf, FLIP#556) — there is no password
# in the task environment, and the database sits in a private subnet with no
# public endpoint. A database name and a role name are configuration.
#
# Moving them means re-running scripts/setup-github-environments.sh for both
# environments: it derives the secret-vs-variable split from terraform_plan.yml,
# so it creates the variables, but the now-unread secrets of the same name linger
# until an admin deletes them.
variable "POSTGRES_USER" {
  type = string
}

variable "POSTGRES_DB" {
  type = string
}

# Permissions boundary attached to every IAM role this root owns.
#
# The default policy is declared by modules/terraform_ci_bootstrap — instantiated
# by a platform repository, or by ci/ in an account you bootstrap yourself; never
# by this root — and the CI apply role may only create a role, or write an inline
# policy onto one, when that role carries this boundary (apply_iam in the
# module). The Makefile overrides it with the platform's
# AICentre-WorkloadRoleBoundary, which an LZA SCP requires on every workload
# role. Set the name to "" to detach it, which is only correct in an account
# where the bootstrap has never been applied: an automated
# apply into an account whose roles have no boundary is denied, loudly, on the
# first CreateRole.
variable "iam_permissions_boundary_name" {
  description = "Managed-policy name used as the permissions boundary on this root's IAM roles; \"\" disables it."
  type        = string
  default     = "AICentre-FLIPTerraformBoundary"
}

variable "postgres_version" {
  description = "PostgreSQL engine version for the RDS instance. Update this value to upgrade the database version. EOL schedule: 16 → Oct 2028, 17 → Nov 2029."
  type        = string
  default     = "17.9"
}

variable "flip_keypair" {
  type = string
}

variable "AES_KEY_BASE64" {
  type = string
}

variable "FL_API_KEY" {
  description = "Key flip-api presents to the FL API (fl-api-net-1), which requires it on every route but /health. Stored in Secrets Manager (FLIP_API secret, key fl_api_key) and consumed via the secrets block by the flip-api and fl-api task definitions. Dedicated to that hop."
  type        = string
  sensitive   = true
}

variable "docker_image_tag" {
  description = "Docker image tag for flip-api and flip-ui"
  type        = string
  default     = ""

  validation {
    condition     = lower(var.docker_image_tag) != "latest" && !endswith(lower(var.docker_image_tag), "-latest")
    error_message = "docker_image_tag must not be 'latest' (case-insensitive). Use an explicit immutable tag."
  }
}

variable "flip_fl_image_tag" {
  description = "Docker image tag for the FL server (fl-server-net-*), and the default for the FL API"
  type        = string
  default     = ""

  validation {
    condition     = lower(var.flip_fl_image_tag) != "latest" && !endswith(lower(var.flip_fl_image_tag), "-latest")
    error_message = "flip_fl_image_tag must not be 'latest' (case-insensitive). Use an explicit immutable tag."
  }
}

# Separate from flip_fl_image_tag because a release pin is `v<X.Y.Z>@sha256:…`
# and a digest belongs to ONE repository (FLIP#1283). Sharing one variable across
# both FL images pinned fl-api with fl-server's digest, which ECS pulls by digest
# — fl-api-net-1 then fails with CannotPullContainer after a green apply.
#
# Empty means "whatever flip_fl_image_tag says", which is correct for every
# caller that does not pin by digest (a laptop apply, an env file, a plain
# sha-tag CI apply). CI's resolve-image-tags.sh sets it explicitly.
variable "fl_api_image_tag" {
  description = "Docker image tag for the FL API (fl-api-net-*). Empty falls back to flip_fl_image_tag."
  type        = string
  default     = ""

  validation {
    condition     = lower(var.fl_api_image_tag) != "latest" && !endswith(lower(var.fl_api_image_tag), "-latest")
    error_message = "fl_api_image_tag must not be 'latest' (case-insensitive). Use an explicit immutable tag."
  }
}

# Flower's fleet proxy sidecar (FLIP#1517), a repository of its own: CI's
# resolve-image-tags.sh pins its own `v<X.Y.Z>@sha256:…` on a release apply. Empty
# means "the FL server's tag, minus any digest" (ecs_tasks.tf), right for every
# caller that does not pin by digest. Unused on NVFLARE.
variable "fl_fleet_proxy_image_tag" {
  description = "Docker image tag for Flower's fleet proxy sidecar. Empty falls back to flip_fl_image_tag without its digest."
  type        = string
  default     = ""

  validation {
    condition     = lower(var.fl_fleet_proxy_image_tag) != "latest" && !endswith(lower(var.fl_fleet_proxy_image_tag), "-latest")
    error_message = "fl_fleet_proxy_image_tag must not be 'latest' (case-insensitive). Use an explicit immutable tag."
  }
}

# The fl-signer (FLIP#1851), a repository of its own like the fleet proxy: CI's
# resolve-image-tags.sh pins its own tag or `v<X.Y.Z>@sha256:…`. Empty means "the
# FL server's tag, minus any digest". Unused on Flower.
variable "fl_signer_image_tag" {
  description = "Docker image tag for the fl-signer. Empty falls back to flip_fl_image_tag without its digest."
  type        = string
  default     = ""

  validation {
    condition     = lower(var.fl_signer_image_tag) != "latest" && !endswith(lower(var.fl_signer_image_tag), "-latest")
    error_message = "fl_signer_image_tag must not be 'latest' (case-insensitive). Use an explicit immutable tag."
  }
}

variable "docker_registry" {
  description = "Docker image registry prefix (e.g. ghcr.io/londonaicentre/). On the LZA account point it at the ECR pull-through cache mirror (<account>.dkr.ecr.<region>.amazonaws.com/ghcr/londonaicentre/) — there is no internet egress to reach GHCR directly (FLIP#749)."
  type        = string
  default     = "ghcr.io/londonaicentre/"
}

variable "efs_provision_image" {
  description = "Image for the one-shot EFS provisioning task (ecs_efs_provision.tf). Default is the Docker-Hub-hosted amazon/aws-cli, unchanged for legacy envs; on the egress-less LZA account point it at the credential-less ECR Public pull-through cache mirror (<account>.dkr.ecr.<region>.amazonaws.com/ecr-public/aws-cli/aws-cli:<tag>) via EFS_PROVISION_IMAGE in the env file (FLIP#749)."
  type        = string
  default     = "amazon/aws-cli:2.22.35"
}

variable "fl_api_name" {
  description = "FL API Docker image name (backend-specific: flare-fl-api or flower-fl-api)"
  type        = string
  default     = "flare-fl-api"
}

variable "fl_server_name" {
  description = "FL server Docker image name (backend-specific: flare-fl-server or flower-superlink)"
  type        = string
  default     = "flare-fl-server"
}

variable "fl_backend" {
  description = "FL backend: nvflare or flower"
  type        = string
  default     = "nvflare"
}

variable "flare_kit_date" {
  description = "Date stamp for the FLARE provisioned kit (e.g. 20260429), used to construct the S3 path for cert syncing"
  type        = string
  default     = ""
}

variable "flower_kit_date" {
  description = "Date stamp for the Flower provisioned kit"
  type        = string
  default     = ""
}

# Who may approve at the fl-signer (FLIP#1851): the `sub` claim of each allowed Cognito
# user. Not secrets. The signer fails closed: with an empty list it issues nothing.
variable "fl_signer_approver_subjects" {
  description = "Cognito `sub` of each hub admin allowed to approve a trust's FL enrolment (the signer's /issue)"
  type        = list(string)
  default     = []
}

variable "fl_signer_hub_approver_subjects" {
  description = "Cognito `sub` of each operator allowed to issue the hub's own FL certificates (the signer's /issue-hub)"
  type        = list(string)
  default     = []
}

# Hub setting FL_ENROLMENT_REQUIRED (FLIP#1851): false keeps today's kits, with enrolment
# opt-in per trust; true makes flip-api issue keyless kits, once a network has been
# switched. No Makefile export: a network is switched by changing this default.
variable "fl_enrolment_required" {
  description = "Whether flip-api issues keyless FL kits, so every trust enrols its own FL key"
  type        = bool
  default     = false
}

# The port trusts dial for FL, where the edge remaps it (LZA staging listens on
# :8003 and forwards to FL_SERVER_PORT). It only reaches the trust kits flip-api
# issues (FLIP#1852); no resource here listens on it.
variable "fl_edge_port" {
  description = "Port trusts dial for FL when it differs from FL_SERVER_PORT; empty means FL_SERVER_PORT"
  type        = string
  default     = ""
}

# The GPUs the fl-api writes into a FLARE job's meta when the job declares
# none (mirrors JOB_RESOURCE_SPEC_NUM_GPUS in compose.prod.nvflare.yml).
# A job declares its own in its meta.json (the Ark+ tutorials do), and a
# researcher can override it per run (FLIP#70), so keep this 0: a non-zero
# default keeps every job off a CPU-only trust (FLIP#1390). The GPUs are the
# fl-clients' (trust hosts); the hub's Fargate tasks are CPU-only.
variable "JOB_RESOURCE_SPEC_NUM_GPUS" {
  description = "GPUs requested per FL client by a FLARE job whose meta.json declares none"
  type        = number
  default     = 0
}

# Gates the whole FL-on-ECS stack, not just the file system: both FL task
# definitions (fl-api-net-1, fl-server-net-1 in ecs_tasks.tf) carry
# `count = var.enable_efs ? 1 : 0`, so their EFS volumes (including the shared
# checkpoint volume) AND their environment (SERVER_CHECKPOINT_ROOT) exist
# together or not at all — there is no partial state where the env var is set
# but the mount is missing. Toggle together with enable_service_discovery:
# the FL services in ecs_services.tf are gated on that flag but hard-reference
# these task definitions at index [0], so enable_efs=false alone fails
# `terraform plan` with an invalid-index error (pre-existing coupling).
variable "enable_efs" {
  description = "Enable EFS file system for FL task persistent storage"
  type        = bool
  default     = true
}

variable "enable_service_discovery" {
  description = "Enable Cloud Map Service Discovery namespace"
  type        = bool
  default     = true
}

variable "ACCESS_LOGS_BUCKET_NAME" {
  description = "Override for the S3 server-access-logs bucket name; empty derives flip-access-logs-<flip_alb_subdomain>. Bucket names are global, so set this where the derived name is already owned by another account (FLIP#749)."
  type        = string
  default     = ""
}

variable "FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME" {
  description = "Globally-unique S3 bucket name for researcher-uploaded model files (browser presigned-PUT surface today; narrows to presigned POST once PR #438 lands). Required, no default — must be set per environment in the matching .env.*."
  type        = string
}

variable "FLIP_FL_RESULTS_BUCKET_NAME" {
  description = "Globally-unique S3 bucket name for FL training results (browser presigned-GET surface). Required, no default — must be set per environment in the matching .env.*."
  type        = string
}

variable "FLIP_APP_BUNDLES_BUCKET_NAME" {
  description = "Globally-unique S3 bucket name for FL app bundles (server-only; never browser-direct). Required, no default — must be set per environment in the matching .env.*."
  type        = string
}

variable "AICENTRE_BUCKET_NAME" {
  type = string
}

variable "FLIP_UI_BUCKET_NAME" {
  description = "S3 bucket name for flip-ui static assets served by CloudFront. Must be globally unique."
  type        = string
}

variable "FLIP_DEMO_BUCKET_NAME" {
  description = "S3 bucket for the public demo, served from its own host (FLIP#2012, module.flip_demo_bucket). Empty (the default) creates none; clearing it where the bucket exists fails the apply (prevent_destroy)."
  type        = string
  default     = ""
}

variable "flip_user_pool_name" {
  description = "Cognito User Pool name for FLIP"
  type        = string
}

variable "flip_cognito_researcher_email" {
  description = "Cognito Researcher email for FLIP"
  type        = string
}

variable "ADMIN_USER_PASSWORD" {
  description = "Default password for FLIP admin user on Cognito"
  type        = string
}

variable "flip_cognito_client" {
  description = "Cognito App Client name for FLIP"
  type        = string
}

variable "flip_cognito_admin_email" {
  description = "Cognito Admin email for FLIP"
  type        = string
}

variable "ALB_HTTPS_PORT" {
  description = "Port of the internal NLB's web listener"
  type        = number
  default     = 443
}

variable "FL_SERVER_PORT" {
  description = "Port for FLIP FL Server"
  type        = number
  default     = 8002
}

variable "manage_dns" {
  description = "Whether this account hosts the Route53 zone for flip_alb_subdomain. false (the LZA estates, whose zones stay in the networking account — FLIP#749) skips the zone lookup, every Route53 record and the DNS-validated ACM cert."
  type        = bool
  default     = true
}

variable "flip_alb_subdomain" {
  description = "Public canonical subdomain for FLIP, served by the networking account's edge distribution. Named for the ALB that once fronted it."
  type        = string
  default     = "dev.flip.aicentre.co.uk"
}

variable "flip_nlb_subdomain" {
  description = "Subdomain for the FLIP FL server NLB endpoint"
  type        = string
  default     = "fl.dev.flip.aicentre.co.uk"
}

variable "SES_VERIFIED_EMAIL" {
  description = "Address the access-request notifications go to, verified as an SES email identity. Also the address FLIP sends from while SES_SENDER_EMAIL is empty."
  type        = string
}

variable "SES_SENDER_EMAIL" {
  description = "Address FLIP's emails come from, on the SES sender domain (flip_alb_subdomain), e.g. no-reply@<flip_alb_subdomain>. Empty (default) sends from SES_VERIFIED_EMAIL. Set it only once the domain identity is verified, i.e. its DKIM records are published (FLIP#592)."
  type        = string
  default     = ""

  validation {
    condition     = var.SES_SENDER_EMAIL == "" || endswith(var.SES_SENDER_EMAIL, "@${var.flip_alb_subdomain}")
    error_message = "SES_SENDER_EMAIL must be an address on the SES sender domain, <local-part>@<flip_alb_subdomain>."
  }
}

variable "cognito_email_via_ses" {
  description = "Send Cognito's own emails (invitations, password-reset codes) through SES as SES_SENDER_EMAIL instead of Cognito's built-in sender. Default false. Turn on only once the SES account has production access: in the SES sandbox Cognito delivers to verified addresses only, which would stop the resets that work on the built-in sender (FLIP#592)."
  type        = bool
  default     = false

  validation {
    condition     = !var.cognito_email_via_ses || var.SES_SENDER_EMAIL != ""
    error_message = "cognito_email_via_ses needs SES_SENDER_EMAIL: Cognito sends as that address."
  }
}

variable "TRUST_API_KEY_HEADER" {
  description = "HTTP header name carrying per-trust API keys on trust-to-hub calls. Compose default: Authorization."
  type        = string
  default     = "Authorization"
}

variable "FL_ADMIN_DIRECTORY" {
  description = "Container path that fl-api looks at for FLARE admin secrets (local + startup subdirs)."
  type        = string
  default     = "/app/admin"
}

variable "AUTO_UPGRADE_TARGET_RELEASE" {
  description = <<-EOT
    The release trusts with automatic upgrades switched on are moved to (FLIP#1644), as a
    stable `vX.Y.Z`. Leave unset to target the release the hub itself runs. Staging sets it,
    since its hub runs `sha-` builds; production sets it only to hold a release back. Empty
    is treated as unset and the variable is omitted from the flip-api task env. Staging may
    also name a staging candidate, `vX.Y.Z-dev.N` (FLIP#2173); production may not.
  EOT
  type        = string
  default     = ""

  validation {
    condition = (
      var.AUTO_UPGRADE_TARGET_RELEASE == ""
      || can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+$", var.AUTO_UPGRADE_TARGET_RELEASE))
      || (var.environment == "stag" && can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+-dev\\.[0-9]+$", var.AUTO_UPGRADE_TARGET_RELEASE)))
    )
    error_message = "AUTO_UPGRADE_TARGET_RELEASE must be empty, a stable release tag (vX.Y.Z), or on staging a staging candidate (vX.Y.Z-dev.N)."
  }
}

variable "ENFORCE_MFA" {
  description = <<-EOT
    Gate authenticated routes on TOTP enrolment. Leave unset for the secure
    default — flip-api's Pydantic Settings anchors `ENFORCE_MFA = True` when
    the env var is absent from the container. Set explicitly (typically
    `false` in `.env.stag`) only to override for testing. Empty string is
    treated as unset and the variable is omitted from the ECS task env so
    the Settings default applies.
  EOT
  type        = string
  default     = ""
}

variable "ecs_exec_enabled" {
  description = "Enable ECS Exec (execute-command) on the Fargate services, for debugging sessions via 'aws ecs execute-command'. Default false. ECS Exec needs a writable root filesystem, so this also lifts the services' read-only one and Security Hub ECS.5 fails while it is on (FLIP#1795)."
  type        = bool
  default     = false
}
