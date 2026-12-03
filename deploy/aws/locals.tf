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

# Centralised locals consumed by ECS task definitions. Keeping the env-var maps
# here means "what env vars does the task get?" lives in one file next to the
# compose-file source of truth - making it harder to forget vars like
# LOCAL_DEV=false or UPLOADED_FEDERATED_DATA_BUCKET when the task defs change.
#
# These maps mirror compose.prod.yml + compose.prod.nvflare.yml so
# the running container sees the same env whether it runs on EC2+compose or
# ECS Fargate, plus what the read-only root filesystem there takes (FLIP#1795).

locals {
  flip_local_domain = "flip.local"

  # The one address flip-api sends from (FLIP#592): on the sender domain once
  # SES_SENDER_EMAIL is set, the verified address until then.
  ses_sender_email = var.SES_SENDER_EMAIL != "" ? var.SES_SENDER_EMAIL : var.SES_VERIFIED_EMAIL

  # Permissions boundary carried by every IAM role in this root (FLIP#962).
  #
  # Composed rather than looked up: the policy is declared by
  # modules/terraform_ci_bootstrap, which the platform repositories (or ci/, for
  # an account you bootstrap yourself) apply with their own state, and a
  # `data "aws_iam_policy"` here would make every plan fail in an account where
  # the bootstrap has not been applied yet — including the `terraform validate` a
  # contributor runs with no credentials at all. The module's
  # permissions_boundary_arn output is the ARN to compare.
  iam_permissions_boundary_arn = (
    var.iam_permissions_boundary_name == ""
    ? null
    : "arn:aws:iam::${data.aws_caller_identity.current.account_id}:policy/${var.iam_permissions_boundary_name}"
  )

  # Service Discovery names (FQDN under the private hosted zone).
  service_discovery_names = {
    flip_api  = "flip-api.${local.flip_local_domain}"
    fl_api    = "fl-api-net-1.${local.flip_local_domain}"
    fl_server = "fl-server-net-1.${local.flip_local_domain}"
    fl_signer = "fl-signer.${local.flip_local_domain}"
  }

  # Container port for flip-api. On EC2 + Docker Compose, the compose API_PORT is the
  # host-side port (8080) mapped to container port 8000. ECS Fargate has no
  # host mapping - the container port IS the reachable port. Service Discovery
  # resolves to the task IP, so fl-server calls flip-api on port 8000.
  api_container_port = 8000

  # Buckets and S3 paths used by the central hub services. Each reference goes
  # through the module output (not the variable) so a future bucket rename
  # only has to land in one place.
  #
  # After the split, FL results live in their own purpose-built bucket. The
  # ECS task env below pins flip-api to the `${bucket}/results` path, not the
  # bucket root: a workaround from when the fl-server built the key itself
  # (FLIP#465), kept because the results uploaded so far live under it. Only
  # flip-api names the bucket now; a job uploads through URLs it presigns.
  flip_model_files_uploads_bucket_uri = "s3://${module.flip_model_files_uploads_bucket.bucket_id}"
  flip_fl_results_bucket_uri          = "s3://${module.flip_fl_results_bucket.bucket_id}"
  flip_app_bundles_bucket_uri         = "s3://${module.flip_app_bundles_bucket.bucket_id}"

  # Sub-paths under the three-bucket layout. The legacy single-bucket
  # prefixes (`model_files/uploaded`, `uploaded_federated_data`,
  # `app_destination_bucket`) are re-pointed at the purpose-built buckets
  # (FLIP#24). Keeping the same local names
  # (`uploaded_federated_data_uri`, …) means the ecs_task_env map below can stay
  # byte-identical with the prior single-bucket layout — only the value behind
  # each local changes.
  # The base FL application templates are no longer published to S3: they are baked
  # into the flip-api image from the repo's fl-apps/ tree and read locally via
  # FL_APP_BASE_DIR (FLIP#724). Only the completed bundle still lands in S3
  # (fl_app_destination_uri).
  # The two model-file prefixes are the quarantine boundary (#52): researcher
  # uploads land in `uploaded/` and only reach `scanned/` once flip-api's scan
  # promotes them. Everything that consumes model files — the FL app bundler,
  # downloads, listings — reads `scanned/` exclusively, so an unscanned or
  # rejected file can never be shipped to a trust. They must stay distinct.
  uploaded_federated_data_uri = "${local.flip_fl_results_bucket_uri}/results"
  uploaded_model_files_uri    = "${local.flip_model_files_uploads_bucket_uri}/uploaded"
  scanned_model_files_uri     = "${local.flip_model_files_uploads_bucket_uri}/scanned"
  fl_app_destination_uri      = "${local.flip_app_bundles_bucket_uri}/app_destinations"

  # NET_ENDPOINTS tells flip-api how to reach each FL network's fl-api. On
  # ECS the hostname differs from compose (compose uses Docker DNS:
  # flip-fl-api-net-1; ECS uses Cloud Map: fl-api-net-1.flip.local), so we
  # build it here from service discovery rather than passing through .env.
  net_endpoints_json = jsonencode({
    "net-1" = "http://${local.service_discovery_names.fl_api}:${local.api_container_port}"
  })

  # ENFORCE_MFA is merged into flip_api env only when explicitly set by the
  # operator (see `var.ENFORCE_MFA` description). Unset → omitted entirely so
  # flip-api's Pydantic Settings default (`ENFORCE_MFA = True`, see
  # `flip-api/src/flip_api/config.py:91`) anchors the secure value. This
  # matches the design recorded in AGENTS.md: "the Settings default (`true`)
  # is the canonical secure anchor". Set ENFORCE_MFA=false in `.env.stag` to
  # disable MFA for stag-only testing (per TROUBLESHOOTING.md §4.3).
  enforce_mfa_env = var.ENFORCE_MFA == "" ? {} : { ENFORCE_MFA = var.ENFORCE_MFA }

  # AUTO_UPGRADE_TARGET_RELEASE (FLIP#1644): the release opted-in trusts are moved to. Omitted when
  # unset, so flip-api falls back to the release it runs itself. Staging sets it, because its hub
  # runs sha- builds and would otherwise name no release at all.
  auto_upgrade_target_env = var.AUTO_UPGRADE_TARGET_RELEASE == "" ? {} : {
    AUTO_UPGRADE_TARGET_RELEASE = var.AUTO_UPGRADE_TARGET_RELEASE
  }

  # FL_SIGNER_URL (FLIP#1851): where flip-api asks for NVFLARE certificates. Omitted on
  # Flower, which has no signer; flip-api then leaves NVFLARE enrolments pending.
  fl_signer_env = local.fl_signer_enabled ? {
    FL_SIGNER_URL = "http://${local.service_discovery_names.fl_signer}:${local.fl_signer_port}"
  } : {}

  # Env vars per service — the CANONICAL definition of production container
  # config (#936; the compose.prod*.yml files mirror a subset as the
  # local prod-image harness). fl_server/fl_api are the FLARE maps
  # (compose.prod.nvflare.yml); fl_server_flower/fl_serverapp_flower/fl_api_flower
  # are the Flower maps (compose.prod.flower.yml). ecs_tasks.tf selects by
  # var.fl_backend (#566).
  # The regional S3 endpoint host. One value, two consumers that must agree
  # (FLIP#905): flip-api presigns bundle URLs against it as AWS_ENDPOINT_URL_S3,
  # and pinning boto3 to a regional endpoint makes those URLs PATH-STYLE — the
  # bucket in the path, the host exactly this — so it is also the one host the
  # fl-api's bundle-fetch allow-list (BUNDLE_URL_ALLOWED_ORIGINS) admits. Derived
  # once so the two cannot drift: a change here moves both, and a change to
  # either alone would 400 every bundle download.
  s3_regional_endpoint_host = "s3.${var.AWS_REGION}.amazonaws.com"

  ecs_task_env = {
    flip_api = merge(local.enforce_mfa_env, local.auto_upgrade_target_env, local.fl_signer_env, {
      ENV        = "production"
      AWS_REGION = var.AWS_REGION
      # Pin boto3 to the regional S3 endpoint: the legacy global endpoint's
      # ~24h DNS lag on freshly created non-us-east-1 buckets caused the
      # FLIP#24 500s. Same rationale as the matching block in
      # deploy/compose/compose.prod.yml; was compose-only until #566.
      AWS_ENDPOINT_URL_S3       = "https://${local.s3_regional_endpoint_host}"
      AWS_COGNITO_USER_POOL_ID  = module.cognito.user_pool_id
      AWS_COGNITO_APP_CLIENT_ID = module.cognito.app_client_id
      POSTGRES_USER             = var.POSTGRES_USER
      POSTGRES_DB               = var.POSTGRES_DB
      # No DB password: flip-api authenticates to Postgres via RDS Proxy with
      # per-connection IAM tokens (DB_HOST = proxy endpoint, see ecs_tasks.tf),
      # which fixes the secret-rotation outage (FLIP#556).
      TRUST_API_KEY_HEADER           = var.TRUST_API_KEY_HEADER
      AWS_SECRET_NAME                = "FLIP_API" # pragma: allowlist secret
      AWS_SES_ADMIN_EMAIL_ADDRESS    = var.SES_VERIFIED_EMAIL
      AWS_SES_SENDER_EMAIL_ADDRESS   = local.ses_sender_email
      UPLOADED_MODEL_FILES_BUCKET    = local.uploaded_model_files_uri
      SCANNED_MODEL_FILES_BUCKET     = local.scanned_model_files_uri
      UPLOADED_FEDERATED_DATA_BUCKET = local.uploaded_federated_data_uri
      FL_APP_DESTINATION_BUCKET      = local.fl_app_destination_uri
      NET_ENDPOINTS                  = local.net_endpoints_json
      FL_BACKEND                     = var.fl_backend
      FL_ENROLMENT_REQUIRED          = tostring(var.fl_enrolment_required)
      # 5e9 (SI 5 GB), just under the 5 GiB Settings default: the browser upload
      # is a single presigned S3 POST (services.tf), capped by S3 at 5 GiB, and the
      # file plus _MULTIPART_OVERHEAD_BUFFER_BYTES and framing must fit. Larger files
      # would need multipart upload, which is not implemented. Uploads must finish
      # within the 1800 s presign TTL (MAX_PRESIGNED_URL_TTL_SECONDS).
      MAX_MODEL_FILE_BYTES = "5000000000"
      # uv's cache on the task's /tmp volume: its default, under HOME, is on the
      # read-only root filesystem (FLIP#1795).
      UV_CACHE_DIR = "/tmp/uv-cache"
      # What flip-api puts in a trust kit downloaded from the UI (FLIP#1852): where the
      # pre-provisioned FL kits of the running backend live, and the hub-shared values a
      # trust is configured with. AES_KEY_BASE64 is not here; flip-api reads the key it
      # decrypts with from Secrets Manager. The tags go without their digest: a release
      # pins `v<X.Y.Z>@sha256:…` of one repository, and a trust pulls others.
      FL_KITS_URI         = var.fl_backend == "flower" ? local.flower_kits_base_s3 : local.flare_kits_base_s3
      CENTRAL_HUB_API_URL = "https://${var.flip_alb_subdomain}/api"
      FLARE_KIT_DATE      = var.flare_kit_date
      FLOWER_KIT_DATE     = var.flower_kit_date
      DOCKER_TAG          = split("@", var.docker_image_tag)[0]
      DOCKER_FL_TAG       = split("@", var.flip_fl_image_tag)[0]
      NLB_SUBDOMAIN       = var.flip_nlb_subdomain
      FL_SERVER_PORT      = tostring(var.FL_SERVER_PORT)
      FL_EDGE_PORT        = var.fl_edge_port != "" ? var.fl_edge_port : tostring(var.FL_SERVER_PORT)
      # The kit-slot pool (resolve_fl_kit_slot_names): every slot whose kit (NVFLARE,
      # FLIP#1720) or SuperNode key pair (Flower, FLIP#1942) is complete on every net
      # under this prefix. FL_KIT_SLOT_NAMES is deliberately not in the task env.
      FLARE_KITS_S3_URI  = var.fl_backend == "nvflare" ? local.flare_kits_base_s3 : ""
      FLOWER_KITS_S3_URI = var.fl_backend == "flower" ? local.flower_kits_base_s3 : ""
    })
    fl_server = {
      LOCAL_DEV             = "false"
      NET_ID                = "net-1"
      IMAGES_DIR            = "/app/data/images"
      FLIP_API_INTERNAL_URL = "http://${local.service_discovery_names.flip_api}:${local.api_container_port}/api"
      # Root of the shared checkpoint-staging volume (mounted from the
      # fl_checkpoints EFS access point in ecs_tasks.tf). The fl-server's
      # EvaluationModelLocator reads a staged checkpoint from
      # <root>/<model_id>/ here (FLIP#695). Matches the default in
      # flip-utils FlipConstants + compose.prod.nvflare.yml.
      SERVER_CHECKPOINT_ROOT = "/app/server-checkpoints"
      # Per-job hub credentials: the fl-api writes each job's here, the fl-server's job presents it on
      # its callbacks to flip-api. On the volume the two tasks share, so never deployed to a trust.
      JOB_CREDENTIAL_DIR = "/app/server-checkpoints/.job-credentials"
      # Where ecs_tasks.tf mounts the kit (FLIP#1795).
      FL_WORKSPACE = "/workspace"
      # The kit this task runs on (ecs_efs_provision.tf syncs it to EFS). The image
      # ignores it; it is here so a kit-date change registers a new revision and
      # rolls the service, which reads the kit only at start (FLIP#1738).
      FL_KIT_SOURCE = local.fl_provision_base_s3
    }
    fl_api = {
      # ENV gates the entrypoint's uvicorn --reload off in prod/stag so a failed
      # startup is a dead container (replaced by ECS), not a zombie (FLIP#593 pt.1).
      ENV                = "production"
      FL_ADMIN_DIRECTORY = var.FL_ADMIN_DIRECTORY
      # Writer side of the shared checkpoint-staging volume: fl-api de-bundles a
      # large eval checkpoint out of the client app and writes it to
      # <root>/<model_id>/ for the fl-server to load (FLIP#695). Same path the
      # fl-server reads. Mounted from the fl_checkpoints EFS access point.
      SERVER_CHECKPOINT_ROOT = "/app/server-checkpoints"
      # Per-job hub credentials: the fl-api writes each job's here, the fl-server's job presents it on
      # its callbacks to flip-api. On the volume the two tasks share, so never deployed to a trust.
      JOB_CREDENTIAL_DIR = "/app/server-checkpoints/.job-credentials"
      # GPUs the fl-api writes into a FLARE job's meta when the job declares none.
      # Requests GPUs on the fl-CLIENTS (trust hosts) — the hub Fargate tasks are
      # CPU-only. Default 0; jobs declare their own in their meta.json (FLIP#70).
      JOB_RESOURCE_SPEC_NUM_GPUS = tostring(var.JOB_RESOURCE_SPEC_NUM_GPUS)
      # The entrypoint's `uv run` must not sync the baked .venv, which is on the
      # read-only root filesystem, and its cache goes to the /tmp volume (FLIP#1795).
      UV_NO_SYNC   = "1"
      UV_CACHE_DIR = "/tmp/uv-cache"
      # Rolls the service on a kit-date change; see fl_server's (FLIP#1738).
      FL_KIT_SOURCE = local.fl_provision_base_s3
      # The only origin the server-side bundle fetch may download from: the
      # presign origin above (FLIP#905). Empty would mean "any public host".
      BUNDLE_URL_ALLOWED_ORIGINS = "https://${local.s3_regional_endpoint_host}"
      # Inert: the fl-api no longer reads it (#1479). Kept so this release plans as moves only;
      # it goes with the moved/removed cleanup once that has applied on both estates.
      BUNDLE_URL_ALLOWED_HOSTS = local.s3_regional_endpoint_host
    }
    # fl-signer (NVFLARE only, FLIP#1851). It checks the approving admin's token itself,
    # against the user pool and app client flip-api signs users in with.
    fl_signer = {
      ENV                  = "production"
      AWS_REGION           = var.AWS_REGION
      SIGNER_KEY_BACKEND   = "kms"
      SIGNER_KMS_KEY_IDS   = jsonencode({ for net, key in aws_kms_key.fl_root : net => key.arn })
      SIGNER_OIDC_ISSUER   = "https://cognito-idp.${var.AWS_REGION}.amazonaws.com/${module.cognito.user_pool_id}"
      SIGNER_OIDC_AUDIENCE = module.cognito.app_client_id
      # Always rendered: an empty list is the signer's own refusal to issue, said in its log.
      SIGNER_APPROVER_SUBJECTS     = jsonencode(var.fl_signer_approver_subjects)
      SIGNER_HUB_APPROVER_SUBJECTS = jsonencode(var.fl_signer_hub_approver_subjects)
    }
    # Flower SuperLink (compose.prod.flower.yml fl-server-net-1), run by its supervisor
    # (#2162). TLS + SuperNode-auth flags travel as the container command (ecs_tasks.tf),
    # not env; the supervisor key and SuperExec secret as task-definition secrets.
    fl_server_flower = merge({
      # The SuperNode public keys the supervisor registers when fl-api resets the SuperLink,
      # and the CA its own flwr calls to the SuperLink check the server certificate against.
      KEYS_DIR                    = "/keys"
      SUPERLINK_ROOT_CERTIFICATES = "/certs/ca.crt"
      FLWR_TELEMETRY_ENABLED      = "0"
      # The image's HOME (/app) is on the read-only root filesystem (FLIP#1795).
      HOME = "/tmp"
      # Rolls the service on a kit-date change; see fl_server's (FLIP#1738).
      FL_KIT_SOURCE = local.flower_creds_base_s3
    })
    # Flower ServerApp (compose.prod.flower.yml fl-serverapp-net-1, #2162): what the
    # SuperLink's map carried while the ServerApp ran beside it.
    fl_serverapp_flower = {
      LOCAL_DEV             = "false"
      NET_ID                = "net-1"
      IMAGES_DIR            = "/app/data/images"
      FLIP_API_INTERNAL_URL = "http://${local.service_discovery_names.flip_api}:${local.api_container_port}/api"
      # Per-job hub credentials, written by the fl-api on the shared jobs volume (see the FLARE maps).
      JOB_CREDENTIAL_DIR = "/app/src/.job-credentials"
      # The ServerApp runs in the image's preinstalled environment on every estate:
      # Flower's documented restricted-network mode (exit-code 608 docs). Sealed egress
      # (FLIP#749) leaves the per-run `uv sync` no package index to reach, and elsewhere a
      # cold sync outlives Flower's task heartbeat, so the run never starts (FLIP#1418).
      # Researcher package additions ship via image rebuild, not pyproject.
      FLWR_DISABLE_RUNTIME_DEPENDENCY_INSTALLATION = "1"
      FLWR_TELEMETRY_ENABLED                       = "0"
      # Everything the ServerApp writes goes to the /tmp volume, as in the compose: the
      # image's HOME (/app) and the apps' default WORKING_DIR (/app/runs) are on the
      # read-only root filesystem (FLIP#1795).
      HOME        = "/tmp"
      WORKING_DIR = "/tmp/runs"
      # Rolls the service on a kit-date change, which brings a new CA; see fl_server's (FLIP#1738).
      FL_KIT_SOURCE = local.flower_creds_base_s3
    }
    # Flower fl-api (compose.prod.flower.yml fl-api-net-1). SuperLink
    # addresses use the Cloud Map name — the provisioned server cert must
    # carry it as a SAN (FLOWER_EXTRA_SERVER_SANS at provision time).
    fl_api_flower = {
      # Same reload-gating rationale as the FLARE map (FLIP#593 pt.1).
      ENV                         = "production"
      SUPERLINK_ADDRESS           = "${local.service_discovery_names.fl_server}:8000"
      SUPERLINK_ROOT_CERTIFICATES = "/certs/ca.crt"
      FLOWER_SRC_ROOT             = "/app/src"
      JOB_CREDENTIAL_DIR          = "/app/src/.job-credentials"
      # The SuperLink's supervisor, which restarts it with only a run's trusts' keys (#2162).
      SUPERVISOR_URL = "http://${local.service_discovery_names.fl_server}:${local.flower_supervisor_port}"
      # The ServerApp service whose task fl-api replaces around each run (ecs_services.tf, #2162),
      # through the ECS API in this region.
      SERVERAPP_ECS_CLUSTER = aws_ecs_cluster.flip.name
      SERVERAPP_ECS_SERVICE = "fl-serverapp-net-1"
      AWS_REGION            = var.AWS_REGION
      # Rolls the service on a kit-date change; see fl_server's (FLIP#1738).
      FL_KIT_SOURCE = local.flower_creds_base_s3
      # Same bundle-fetch allow-list as the FLARE map (FLIP#905), and the same inert old name.
      BUNDLE_URL_ALLOWED_ORIGINS = "https://${local.s3_regional_endpoint_host}"
      BUNDLE_URL_ALLOWED_HOSTS   = local.s3_regional_endpoint_host
    }
  }
}

# CloudWatch log retention, applied to every log group this root owns.
#
# 365 days is not an arbitrary choice: it is the organisation's own Landing
# Zone Accelerator baseline (`cloudwatchLogRetentionInDays` in the LZA
# `global-config.yaml`), which LZA already applies to every log group it
# creates in the FLIPProduction and FLIPStaging accounts. FLIP's groups sat at
# 7 days — 52x below that baseline, and far short of any realistic
# incident-detection window. A group that has aged out cannot support the
# incident triage claimed under the CAF-aligned DSPT (C1.d).
#
# Staging deliberately deviates to 90 days. Its trust data is mock, but its
# IAM, Cognito and authentication events are real, and a staging compromise is
# a genuine incident with a plausible pivot toward production — so the window
# stays long enough to investigate one rather than returning to 7 days. LZA
# itself does not distinguish the environments (it applies 365 to both), so
# this is a documented deviation, recorded under "Retention and deletion" in
# docs/source/governance-and-compliance.rst. An undocumented deviation is
# indistinguishable from the drift this change is correcting.
#
# Cost is not a consideration at FLIP's volume. The hub emits roughly 11 MB of
# logs per day, so a 365-day window is about 4 GB retained — cents per month
# at CloudWatch's storage rate. Do not trade retention against storage here,
# and do not build an export-to-S3/Glacier pipeline for it: at this volume the
# pipeline costs more than the storage it saves.
locals {
  log_retention_days = var.environment == "prod" ? 365 : 90
}
