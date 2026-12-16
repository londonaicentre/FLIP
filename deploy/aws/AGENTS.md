# AGENTS.md — AWS Deployment

## Layout

- `deploy/aws/` — Terraform/OpenTofu IaC for the hub only (no trust since #1438).

## Terraform Files

| File | Resources |
|------|-----------|
| `main.tf` | Provider config, RDS instance, Secrets Manager, target groups, the bastion, SES |
| `data.tf` | Shared data sources referenced across multiple files (currently the account's canonical user ID, used for S3 log-bucket ACL grants) |
| `kms.tf` | FLIP application KMS CMK, used for S3 SSE-KMS and Secrets Manager encryption |
| `locals.tf` | Centralised locals consumed by ECS task definitions (the env-var maps mirroring the prod composes) |
| `service_discovery.tf` | AWS Cloud Map private DNS namespace + service registrations (`flip-api`, `fl-api-net-*`, `fl-server-net-*`) |
| `s3_logging.tf` | Single S3 server-access-log destination bucket shared by every FLIP application bucket |
| `network_lza.tf` | The platform-managed network (FLIP#749): VPC/subnet data lookups + the `local.vpc_id` / `local.app_subnet_ids` / `local.data_subnet_ids` locals every consumer reads |
| `fl_ingress_lza.tf` | Ingress (FLIP#749 WP3, ported from the #829 e2e harness): internal FL NLB with static per-subnet IPs + its SG, the `:443` web listener for the networking-account relay path, and the `/flip/networking/*` edge-handoff SSM params |
| `services.tf` | S3 buckets, Cognito |
| `db_app_role.tf` | flip-api's own database roles (`flip_api` to log in, `flip_owner` to own the schema): the one-shot ECS task that creates them and hands over the schema (`flip-api/src/flip_api/db/app_role.sql`, run through `scripts/run-ecs-task.sh`), and the flip-api → RDS ingress rule (FLIP#2456) |
| `rds_proxy.tf` | RDS Proxy (proxy, IAM role/policy, SG). Unused since FLIP#2456 (flip-api's task role can no longer connect through it); removed in a follow-up |
| `ecs.tf` | ECS cluster, capacity providers, ECS CloudWatch log groups (the target groups live in `main.tf`, the NLB in `fl_ingress_lza.tf`) |
| `ecs_services.tf` | ECS Fargate services (flip-api, FL services) |
| `ecs_tasks.tf` | ECS task definitions for Central Hub services (flip-api + FL) |
| `efs.tf` | EFS file system, mount targets, access points (FL workspace), and the file system policy (TLS only, each FL task role mounts only its own access points) |
| `ecs_efs_provision.tf` | ECS provisioning task that pre-populates the FL EFS workspace (FLARE kit or Flower creds, by `fl_backend`) |
| `ecs_sg.tf` | ECS security groups |
| `ecr.tf` | Repository creation template + lifecycle policy for the ECR pull-through cache repositories (FLIP#1796; the cache rules themselves are created out of band) |
| `certificate.tf` | ACM certificate for the web listener where this account keeps the zone (`MANAGE_DNS=true`); on LZA the TLS web listener uses the one `aicentre-lza-iac` issues into the account (FLIP#1797) |
| `cloudfront.tf` | flip-ui bucket and the edge distribution's cross-account OAC read (plus unused in-account CloudFront policies, kept for a separate cleanup) |
| `iam_ecs.tf` | ECS task and task-execution IAM roles and their policies (the bastion's role and instance profile are in `main.tf`) |
| `parameter_store.tf` | SSM Parameter Store entries |
| `backend.tf` | S3 backend with S3 native locking (`use_lockfile`) |
| `variables.tf` | All Terraform variables with defaults |
| `modules/` | Reusable child modules: `cognito` (user pool + client + domain + seed users), `flip_s3_bucket` (one bucket per tenant with per-caller CORS methods), `secgroup` (security group with egress managed entirely inline), `ses` (the verified address, the sender domain identity with DKIM and MAIL FROM, and the transactional email templates; FLIP#592), `terraform_ci_bootstrap` (the CI plan/apply roles, the permissions boundary and the state bucket — NOT used by this root; see below) |
| `ci/` | Adopters' wrapper root around `modules/terraform_ci_bootstrap`, for an account you own: tfvars-driven, local state then `make migrate-state`. Never run in AI Centre's accounts — see `ci/README.md` |

## AWS Profiles

| Alias | Environment | Account alias |
| ------- | ------------- | --------- |
| `stag` | LZA staging (`HUB=stag`; `FLIPAdminAccess` permission set) | staging workload account (live; CI-applied via `aws-stag`) |
| `prod` | LZA production (`HUB=prod`; `FLIPAdminAccess` permission set) | `FLIPProduction` |

The `aws-stag` / `aws-prod` GitHub environments the CI workflows read carry `TF_HUB=stag` /
`TF_HUB=prod` (`README`, "Repointing CI at the LZA accounts"). The Makefile's guard expects
the profile named after the hub, `stag` / `prod` (override via `PROD_AWS_PROFILE` / `STAG_AWS_PROFILE`). The self-contained `stag` /
`prod` accounts were closed (2026-09-28, 2026-10-06) and their mode removed (FLIP#1479). Profile
names are local aliases in `~/.aws/config` — one that encodes the old account ID has to be
re-created, not edited.

## Key Deploy Commands

```bash
# Every target but the static ones (lint, fmt-check, tflint-lint, checkov-lint, help, trigger-builds) needs
# HUB=stag|prod — there is no default — and its env file (.env.stag / .env.prod). `make help` groups the verbs and
# marks with `!` those that change the hub HUB names (FLIP#2322).
make full-deploy HUB=stag                    # Full staging deploy (the hub only — trusts deploy from trust/deploy/, FLIP#1438)
make full-deploy HUB=prod                    # Full prod deploy
make init/plan/apply HUB=prod                # BREAK-GLASS ONLY on the LZA estate — CI applies it (apply on push to `main`, nightly drift; see "Terraform CI" below and README "Repointing CI at the LZA accounts"), and the next CI run reverts a laptop apply. The full-deploy chains are untested there (README "Deploying onto an LZA estate"). HUB=stag requires LZA_VPC_NAME in .env.stag
make init/plan/apply                          # Terraform workflow
make deploy-centralhub                        # ECS deploy at env branch tip via sha-<short7> task-def revisions + the UI to S3 (FLIP#751; TAG= to pin). Prints an FL quiesce reminder (FLIP#770): enable Deployment Mode (pauses FL job pickup) + wait for the running job before deploying; GET /fl/quiesce reports deployment_mode + fl_quiesced. HUB=prod additionally asks "Are you sure you want to continue?" (stag stays non-interactive)
make rollback-centralhub                      # Repoint ECS services at the previous ACTIVE task-def revision + deregister the rolled-away one; on FLARE, resets the fl-server's EFS local/ first (FLIP#1390; SKIP_FL_LOCAL_RESET=1 skips)
make register-trusts KIT=<CODE> HUB=<stag|prod>  # Register CODE-named trust kit(s) on the hub + write trust/.env.<CODE>.<hub> — runs `scripts/register-trusts.sh` (a one-off ECS task + SSM SecureString handoff, mirroring the dev `make register-trusts` contract)
make deploy-ui                                # Manual fallback: build + publish UI via scripts/publish-ui.sh (no invalidation, the edge distribution is the networking account's). CI publishes after every apply (FLIP#1186)
make deploy-demo                              # Manual fallback: build + publish the public demo to its own bucket (FLIP_DEMO_BUCKET_NAME) via the same script, FLIP#2012. CI publishes it after every apply too
make status                                   # Health checks
make bastion-shell                            # Shell on the SSM bastion (Session Manager; it has no SSH key pair and configures itself at first boot)
make provision-local-trust                     # Provision an on-prem trust host (run ON the host)
make package-onprem-trust-kit KIT=<CODE> [KIT_FILE=<path>]  # Tarball a filled-in kit (trust/.env.<CODE>.<hub>, or the one at KIT_FILE) + the FL kit slice of its FL_KIT_SLOT for an on-prem operator
make delete-trust NAME=<name>                 # Hard-delete a trust on the hub (retires its FL kit slot)
make admit-trust-address CIDR=<address> SITE=<CODE> HUB=<stag|prod>  # Admit a trust's public egress address, or a range no wider than /24, at the FL endpoint: no PR, no apply (FLIP#2538; `scripts/fl_trust_addresses.py` says how)
make trust-addresses HUB=<stag|prod>         # List the admitted addresses and how full the list is
make remove-trust-address CIDR=<address> HUB=<stag|prod>  # Withdraw one
make add-fl-kits N=<n> HUB=<stag|prod>       # Mint N more claimable FL kit slots (both backends; the hub reads complete kits or SuperNode key pairs from S3, so no Terraform; Flower copies the new public keys to EFS with `aws ecs run-task`, then redeploys fl-api, whose start-up reset registers them with the SuperLink — see README)
make destroy                                  # Selective destroy (preserves Cognito, Secrets, S3)
make aws-login                                # AWS SSO login
make print-tf-env                             # Print resolved TF_VAR_* as KEY=value (consumed by the CI workflows)
make -C ci init/plan/apply/migrate-state      # Adopters only: CI bootstrap in your own account (see ci/README.md); AI Centre's accounts are the platform repos'
make -C ci check-oidc-provider               # Does the account have GitHub's OIDC provider? (plan runs it, and check-not-managed-elsewhere, first)
make lint                                     # fmt-check + tflint-lint + checkov-lint: three of validate_terraform.yml's checks (terraform fmt, TFLint, Checkov). No env file or credentials needed (FLIP#1440): the parse-time env guards stand aside when every goal is in STATIC_GOALS, and both lint scripts clear TF_VAR_* so the source is linted as CI lints it. It stops at the first failing check; `make -k lint` runs all three
make tflint-lint                              # Static tflint lint (terraform recommended preset + AWS ruleset, .tflint.hcl) — CI counterpart is the TFLint job in validate_terraform.yml; acknowledge a deliberate exception in-code with `# tflint-ignore: <rule> # <why>` (the rationale needs that second `#` — `-- why` silently voids the annotation), never by disabling the rule. Runs here or from the repo root, no env file needed
make checkov-lint                             # Static checkov security lint (IAM policy content + promoted posture checks) — CI counterpart is the Checkov Security Lint job in validate_terraform.yml (FLIP#1052, FLIP#1058); suppress deliberate breadth/posture in-code with `# checkov:skip=<ID>:<rationale>`. Runs here without the deploy env file: this Makefile's parse-time env guards stand aside when every goal is in STATIC_GOALS (FLIP#1440)
make test                                     # Credential-free static checks over the stack's artefacts (rendered templates, deploy scripts, and Terraform source itself — incl. the Cognito `callback_urls` = browser CORS allowlist invariants). CI counterpart: the AWS deploy tests job in validate_terraform.yml (which also installs graphviz first, so the render smoke test in test_architecture_diagram.py runs instead of skipping). `PYTEST_ARGS` passes pytest options (default `-q`). A plain `uv run pytest` fails at collection: the target names its deps explicitly rather than `uv sync`ing them: the dev group pulls ansible-core + pyqt5, the tests need five packages (`pyyaml` for the workflow tests; `diagrams` is imported at module level by architecture/central_hub.py, so it's required for collection even without graphviz installed)
```

## Terraform CI (FLIP#962)

Terraform runs in GitHub Actions as well as from a laptop. `terraform_plan.yml`
plans staging on every PR touching `deploy/aws/**`; `terraform_apply.yml`
applies on every push to `develop` (stag) and `main` (prod), then its `ui` job
publishes flip-ui through the reusable `publish_ui.yml`; `terraform_drift.yml` plans
nightly and raises one issue per environment; `staging_lifecycle.yml` powers staging
on and off (FLIP#1596). All four authenticate via OIDC —
no long-lived AWS keys in GitHub. **Merging to `main` changes production
infrastructure.**

Things worth knowing before touching any of it:

- **The Makefile stays the single source of truth for Terraform inputs.** CI
  composes the hub's env file (`.env.stag` / `.env.prod`) from GitHub environment
  secrets and variables
  (`scripts/compose-ci-env.sh`), then runs `make print-tf-env >> $GITHUB_ENV`.
  Adding an `export TF_VAR_…` line therefore also means adding the key to that
  script's manifest, to all three workflow `env:` blocks, and to both GitHub
  environments — `scripts/tests/test_compose_ci_env.sh` fails the build otherwise.
  `FL_EDGE_PORT` (`TF_VAR_fl_edge_port`, FLIP#1852) is an optional key there: unset,
  the kits flip-api issues carry `FL_SERVER_PORT`, so the staging environment must set it (8003), and production
  sets it to 443 once its trusts dial that listener (FLIP#2051; see the README beside it).
- **flip-api's task env carries the hub-shared kit values** (`locals.tf`, FLIP#1852):
  `FL_KITS_URI` (the kit bucket prefix of the active backend's kit date),
  `CENTRAL_HUB_API_URL`, both kit dates, `DOCKER_TAG`, `DOCKER_FL_TAG`, `NLB_SUBDOMAIN`,
  `FL_SERVER_PORT` and `FL_EDGE_PORT`. flip-api builds a trust's downloadable kit from
  them; `AES_KEY_BASE64` still comes from Secrets Manager.
- **`TF_HUB` is the one mode input, a GitHub variable.** Each workflow passes
  `vars.TF_HUB` (`stag` | `prod`) to `compose-ci-env.sh` as `HUB`, with no fallback —
  unset fails the run. From it the script derives the env file and the profile the
  Makefile's guard demands. No workflow names an account ID or a role ARN: account
  identity is `TF_HUB` plus `TF_PLAN_ROLE_ARN` / `TF_APPLY_ROLE_ARN`, which is why
  repointing an estate is a value change. `tests/test_ci_env_target.py` pins the script's table against a
  real `make` probe of `deploy/env_mode.mk` and the Makefile's guard.
- **Env values live in two places** (the operator `.env.<hub>` file and the
  GitHub environment) with no automatic link. Missing keys fail loudly; drifted
  ones show up as an unexpected plan diff.
- **Use `aws-stag` / `aws-prod`, never the existing `flip` environment** — `flip`
  holds *test* values for `AES_KEY_BASE64` / `POSTGRES_PASSWORD` / `SES_VERIFIED_EMAIL`.
- **Every workflow resolves the image tag rather than reading it**
  (`scripts/resolve-image-tags.sh`): an apply takes this commit's `sha-<short7>`
  once published, else the tag the service is already running; plan and drift run
  it with `RESOLVE_SHA_TAG=false`, which reads only the running tag and never
  touches the registry. The configured `:stag`/`:prod` can never *replace* a
  deployed tag — that would discard the FLIP#751 pin — and a plan that read the
  configured tag would report a permanent `sha-… → :prod` diff nobody can clear.
  (Reusing `:stag` when that is genuinely what stag runs is a no-op, and expected.)
  Every lookup **fails closed**: absence is recognised only from ECS's own
  `failures[].reason == "MISSING"`, so an expired session or a wrong `ECS_CLUSTER`
  stops the run instead of reading as "empty account" and emitting the mutable tag.
  An apply waits for this commit's image per group, `GHCR_WAIT_SECONDS_HUB` and
  `GHCR_WAIT_SECONDS_FL` (each defaulting to `GHCR_WAIT_SECONDS`), which
  `terraform_apply.yml` sets with `scripts/image-wait-budgets.sh`: the full budget only
  while the group's build workflow has a queued, running or green push run on the
  apply's branch for the commit (a tag pushed on it publishes no `sha-` image, FLIP#2184),
  else one probe; an API error waits in full (FLIP#1811). fl-server and fl-api
  share the FL budget: once one exhausts it the other probes once. A build started by
  hand after a red push run is not seen: re-dispatch the apply once it is green.
  On develop (`CATCH_UP=true`, FLIP#1375) an apply whose commit has no image first
  pins the newest build of an earlier develop commit, and only a tag whose commit
  has a green push run on develop of the workflow the wait follows (`test_flip_api.yml`
  for the hub, `fl-docker-build-<backend>.yml` for FL): a tag alone is not a build,
  since any branch workflow can push one.
- **`RELEASE_TAG` (`v<X.Y.Z>`, FLIP#1283) makes the resolver release-aware.** When
  set, every hub/FL image resolves to that release instead of `sha-<short7>` and is
  pinned by **digest** as `v<X.Y.Z>@sha256:…`: `:v<X.Y.Z>` is republished by design
  and ECS pulls at task start, so a bare tag pin would weaken the FLIP#751
  immutability guarantee. The release name stays visible in the task definition and
  in the image's baked `FLIP_RELEASE`, which `/api/health` and the heartbeat report.
  A missing release image is **fatal**, with deliberately no fallback to the sha or
  running tag (either would leave the previous release in place behind a green run).
  Each FL image is resolved and digested against its own repository and service:
  the resolver emits `DOCKER_TAG`, `DOCKER_FL_TAG` (fl-server) and
  `DOCKER_FL_API_TAG` (fl-api, Terraform `fl_api_image_tag`, empty = same as
  `flip_fl_image_tag`), so fl-api is never pinned with fl-server's digest. Digests
  come from `docker buildx imagetools inspect --format '{{.Manifest.Digest}}'`
  (the index digest for multi-platform images), and `reconcile_ci_env.py` writes
  only the tag part to an env file, since the Makefile reuses `DOCKER_TAG` for
  the trust images.
  It is ignored when `RESOLVE_SHA_TAG=false` (plan, drift). `active_tag()` reads a
  running `repo:tag@sha256:…` back whole, so an infrastructure-only apply keeps the
  pin; a bare `repo@sha256:…` still yields no tag, since Terraform interpolates
  `repo:<tag>`. `RELEASE_TAG` is set by exactly one caller: `release.yml`, which
  after creating the `v<X.Y.Z>` tag dispatches every image build at it, waits
  for them to conclude green (bounded by `RELEASE_BUILD_WAIT_SECONDS`, default
  5400s), and only then dispatches `terraform_apply.yml` on **`refs/heads/main`**
  with `release_tag: v<X.Y.Z>`. The ref is not negotiable: the apply role's trust
  policy pins `job_workflow_ref` to `terraform_apply.yml@refs/heads/{develop,main}`,
  so a dispatch at the tag cannot assume it. The wait is what makes the fail-closed
  probe safe, since asking for a release whose builds have not finished makes the
  resolver refuse and stops production's apply. `terraform_apply.yml` validates the
  input (`^v\d+\.\d+\.\d+$`, `main` only, because the ref chooses the estate) before
  forwarding it. The push apply of the same commit pins the sha and the release
  dispatch pins the release on top; they serialise on the `tf-apply-main`
  concurrency group (`cancel-in-progress: false`) rather than racing.
- **An apply holds if the plan touches FL** (`scripts/check-fl-plan-impact.sh`):
  `fl-server-net-1` / `fl-api-net-1` (and on Flower `fl-serverapp-net-1`) task
  definitions or services, or any EFS deletion. `flip-api` is deliberately not watched. The hub cannot be asked
  whether a run is in flight — `/fl/quiesce` is Cognito-gated and the DB is in a
  private subnet — so the plan is asked instead.
  FL-impacting plans wait on the protected `fl-quiesce-stag` / `fl-quiesce-prod`
  environment. After enabling deployment mode and verifying `/fl/quiesce`, an
  operator approves that job. The apply replans and fails closed if FL impact
  differs from the approved plan. The `fl_quiesced` input no longer bypasses approval.
  With the repository variable `FL_QUIESCE_AUTO_STAG` / `FL_QUIESCE_AUTO_PROD` set to
  `true` (FLIP#2209), the apply quiesces FL itself through a one-off `flip-api` task
  (`scripts/fl-quiesce.sh`, `flip_api.scripts.fl_quiesce`): staging then needs no
  approval, production's approval is consent only. A release that fails leaves the
  apply job green and turns the run red through the `fl-release` job. Set it only once
  that hub runs the command; README "The deploy can quiesce FL itself".
- **A plan that replaces a security group delete-first, or under a fixed name, fails**
  (`scripts/check-sg-replacement.sh`, FLIP#2093): on the PR plan and before every
  apply, regardless of FL approval or whether the estate is stopped.
- **A production apply is never re-run.** On `main` the workflow refuses a run
  whose `run_attempt` exceeds 1 or whose commit is no longer the tip before any
  AWS call. Dispatch a fresh run instead, with `release_tag` for a release.
- **A plan that touches the LZA FL ingress gets an advisory, never a hold**
  (`WATCHED_LZA_INGRESS_PREFIXES` in the same script: the internal FL NLB, its
  security group and ingress rules, and the `/flip/networking/*` edge-handoff
  parameters). The networking account's edge reads those addresses, so order matters:
  adding ingress applies FLIP first; removing or replacing it applies the networking
  account (`aicentre-lza-iac`) first. The exit code is unchanged (FLIP#1199).
- **The advisory also runs where the gate does not.** `ADVISORY_ONLY=true` /
  `--advisory-only` makes the same script exit 0 on every readable plan and report
  what the gate *would* do (a parse error is still exit 2). Two callers:
  `terraform_plan.yml` runs it on the PR plan (`preserve-plan: true` keeps the plan
  file for it), because "update `aicentre-lza-iac` first" is only actionable before
  the merge; `terraform_apply.yml` runs it on both its initial and fresh apply plans.
  The separate approval comparison enforces the hold (FLIP#1199).
- **`aws-prod` admits `main` alone.** An environment's secrets are readable by any
  workflow that names it and runs on an admitted branch, before any AWS call, so
  admitting the default branch would hand the production secrets to every workflow
  merged to develop. The nightly drift run reaches prod by dispatching itself onto
  `main` rather than by widening the policy.
- **`TF_STAG_DISABLED=true` (repository variable) pauses the staging leg** of plan,
  apply and drift, so a develop merge cannot rebuild a staging estate that has been
  torn down; production never reads it. **Leave it unset while a staging estate exists**:
  it was deleted when `aws-stag` was repointed at LZA staging (2026-10-05), so
  all three staging legs run against LZA staging. The guards remain for the next teardown;
  `.github/tests/workflows/test_terraform_stag_pause.py` pins them.
- **Terraform CI skips forks.** Outside `londonaicentre/FLIP`, plan, apply and drift
  skip unless the repository variable `TF_CI_ON_FORK=true` opts in (adopters,
  `ci/README.md`). A fork has no `aws-*` environments, so each run would otherwise fail
  and mail whoever pushed or, for the drift schedule, whoever last edited the workflow
  upstream (FLIP#1679, FLIP#1683).
- **Every IAM role this root owns carries a permissions boundary**
  (`var.iam_permissions_boundary_name`, the policy declared by
  `modules/terraform_ci_bootstrap`). The CI apply role may only create a role, or
  write an inline policy onto one, when the role carries it. **The estates use the
  platform's boundary instead**: the Makefile defaults the variable to
  `AICentre-WorkloadRoleBoundary` (londonaicentre/lza#51), which the accelerator
  deploys to every workload account and an LZA SCP requires on every role — a role
  change without it is denied, from a laptop or from CI. An env file can still set
  the variable; `tests/test_iam_permissions_boundary.py` pins both defaults
  (FLIP#1199, FLIP#1280).
- **The CI identity is not this root's.** The plan/apply roles, the boundary (outside
  LZA) and the state bucket come from `modules/terraform_ci_bootstrap`, which a
  platform repository (`aicentre-lza-iac` for AI Centre) instantiates per account,
  **pinned to a FLIP commit SHA**. The module is a published interface: renaming an
  input, changing a default, a resource address or the boundary's description
  (ForceNew, attached to every FLIP role) breaks those callers or their imports —
  `tests/test_terraform_ci_bootstrap.py` pins them. Adding a role to this root means
  adding its literal name to `managed_role_names` in the module; adding a resource
  from an AWS service this root does not use yet means adding the service to
  `apply_service_prefixes`. Either way, merge that, have the platform repository bump
  its pinned SHA and apply **before** the FLIP change that needs it, or the apply is
  denied.
- **The UI publishes after the apply, under its own role (FLIP#1186).** The `ui` job of
  `terraform_apply.yml` needs `apply`, so a held apply holds the UI. `publish_ui.yml`'s
  build job holds no token and no secret (`npm ci` runs third-party scripts) and reads
  only public `window.js` inputs from the environment; its publish job assumes
  `TF_UI_PUBLISH_ROLE_ARN`, the module's optional `AICentre-FLIPUiPublishRole` (created
  when the caller sets `ui_bucket_name`). That role trusts `publish_ui.yml@refs/heads/<branch>`
  — for a reusable workflow, `job_workflow_ref` names the called file — and can list the
  bucket and write its objects. The public demo has its own workflow, `publish_demo.yml`
  (the apply's `demo` job), and role, `TF_DEMO_PUBLISH_ROLE_ARN` (`AICentre-FLIPDemoPublishRole`,
  created when the caller sets `demo_bucket_name`, trusting only that file), which publishes
  `dist-demo/` to `FLIP_DEMO_BUCKET_NAME`, served from its own host (FLIP#2012).
  `scripts/publish-ui.sh` is the one sync recipe, shared with `make deploy-ui` and
  `make deploy-demo`; `.github/tests/workflows/test_publish_{ui,demo}.py` and
  `scripts/tests/test_publish_ui.sh` pin them.
- **The pytest suite under `tests/` runs in CI** as the `AWS deploy tests` job in
  `validate_terraform.yml`. The root `make unit_test` does not reach this directory
  and this directory's Makefile has no `test` target, so
  run it locally with the `uv run --no-project --with …` line above, from this
  directory — that is what CI runs, and `--frozen` would pull the dev group's
  ansible-core and pyqt5 for a suite that needs five packages.

- **Seed the GitHub environments with `scripts/setup-github-environments.sh`** (repo
  admin, `--dry-run` first). `--hub stag|prod` becomes the `TF_HUB` variable the
  workflows read, set along with the two role ARNs. It
  derives the secret-vs-variable split from `terraform_plan.yml` rather than
  hard-coding it — a key stored as a variable but read as `secrets.X` resolves to
  empty and fails the run pointing at the wrong cause. Before any GitHub write it
  verifies the account under the estate's profile (state bucket owner, both roles
  and their `sub` / apply `job_workflow_ref`, the boundary) and reads the role ARNs
  from IAM; any mismatch stops it. It, like `scripts/add_fl_kits.sh`, must stay
  **bash 3.2 compatible** (the stock macOS `/bin/bash` an admin runs it with): no
  `declare -A`, no `mapfile`, and an array that can be empty expanded as
  `${a[@]+"${a[@]}"}` — the `Deploy script tests on macOS bash 3.2` job in
  `validate_terraform.yml` runs both harnesses there.
- **Never seed a GitHub environment from a laptop `.env` file without checking it.**
  `scripts/reconcile_ci_env.py --env <e> --compare <file>` rebuilds the Terraform
  inputs from deployed state and reports drift (secrets shown as digests, never
  values). Staging's checked-out file was a batch of values stale, including a
  renamed UI bucket that plans as a `prevent_destroy` violation. Its `--out` writes
  only the Terraform inputs, so it refuses to overwrite a real operator env file.

Full flow, one-time setup and break-glass: [README.md](README.md#terraform-ci-plan-on-pr-apply-on-merge).

## Image tags, deploys and the FL quiesce

Every publish also pushes an immutable **`sha-<short7>`** tag (first 7 chars of the built commit) alongside the mutable `:stag`/`:prod` tags. Hub ECS deploys pin these sha tags via task-definition revisions — `make deploy-centralhub` resolves the env branch tip's tag, `make rollback-centralhub` repoints at the previous revision (FLIP#751; see `deploy/aws/README.md` "Central Hub deploys and rollback"). `deploy-centralhub` also prints an **FL quiesce reminder** (FLIP#770; on `HUB=prod` it adds an interactive are-you-sure confirmation, stag stays non-interactive): replacing `fl-server-net-1` kills any in-flight training run, so enable deployment mode first — it pauses FL job pickup (queued jobs hold; the running job finishes and frees its net) — and wait until the hub's `GET /fl/quiesce` reports deployment mode ON and no BUSY net, making "enable mode → wait → deploy → disable" the standard redeploy workflow.

## Infrastructure

- **Network**: the accelerator-provisioned VPC, looked up by Name tag (`network_lza.tf`) — app subnets for compute, data subnets for RDS; no IGW, no NAT
- **ECS Fargate**: Central Hub services (flip-api, fl-api-net-1, fl-server-net-1, and on Flower `fl-serverapp-net-1`). The FL task families serve **both FL backends** (FLIP#566): `FL_BACKEND` switches image/ports/command/env/mounts — FLARE (single port `FL_SERVER_PORT`, EFS kit from `fl-flare-participant-kits/<FLARE_KIT_DATE>`) vs Flower (SuperLink 8000 HTTP — Control, Fleet and Runtime on one listener since flwr 1.40, with `/health` beside them — with a `fleet-proxy` sidecar on the NLB's 9092 forwarding the Fleet routes alone (FLIP#1517; image `flower-fleet-proxy`, tag = the server's tag minus any digest), and the VPC-wide 8000 ingress rule FLARE-only, TLS + SuperNode auth, creds from `fl-flower-participant-kits/<FLOWER_KIT_DATE>`, shared `fl_jobs` EFS volume). On Flower the SuperLink runs under its supervisor (port 8100, reached by fl-api over Cloud Map through the `ecs_fl_server_ingress_fl_api_supervisor` rule), and each run's ServerApp is the `fl-serverapp-net-1` service (no ingress, `ecs-fl-serverapp-task-role`, the CA certificate alone from EFS, read-only), which reaches the SuperLink through a second `flower-fleet-proxy` sidecar with `FLEET_PROXY_ROUTES_MAP=/etc/nginx/runtime-routes.map`; how runs use them: [`fl-services/flower/README.md`](../../fl-services/flower/README.md#per-run-superlinks-2162). fl-api replaces the ServerApp's task around each run through Flower-only grants on `ecs-fl-api-task-role`: `ecs:ListTasks` conditioned on `flip-cluster`, and `ecs:DescribeTasks` / `ecs:StopTask` also on the `flip:role = flower-serverapp` tag, which the service propagates to its tasks (`propagate_tags = "SERVICE"`; a tag change redeploys it through `triggers`). The account's ECS resources must use the long ARN format (every account since 2021), or tasks carry no tags and every stop is refused; on an LZA estate it needs the estate's central `ecs` interface endpoint, which the platform repository provides. The internal NLB's FL listener stays on `FL_SERVER_PORT` for both; only the target-side port changes.
- **The role that runs FL job code holds no bucket or key access.** `ecs-fl-server-task-role` (the fl-server task, which runs researcher job code) grants ECS Exec only: no S3 statement, so nothing on the AICENTRE bucket or the results bucket, and no KMS grant. A job uploads its results through part URLs flip-api presigns for that job's own object (`flip_api/private_services/results_upload.py`), so the results bucket's writer is `ecs-flip-api-task-role`, which may also list and abort multipart uploads there and nowhere else (the 7-day abort rule of `modules/flip_s3_bucket` is the backstop). The one-shot `efs-provision-certs` task runs under `ecs-fl-kit-provision-task-role`, which reads only what it syncs to EFS: the FLARE server and FL API kits, or the Flower SuperLink certificates and SuperNode **public** keys. The FLARE CA state lives under `fl-flare-ca-state/<FLARE_KIT_DATE>/net-<N>/`, which no ECS role may read (flip-api only lists and reads the two kit prefixes, never writes them, and carries an explicit deny on the state); operators read it with their own credentials. `tests/test_fl_kit_iam.py` pins all of it.
- **ARM64 (Graviton) Fargate** (FLIP#2199): every hub task definition sets `runtime_platform` to `ARM64`, about 20% cheaper per vCPU-hour and GB-hour than x86 (`tests/test_ecs_runtime_platform.py` holds every one to it). The images these tasks run are published for both architectures ([`.github/AGENTS.md`](../../.github/AGENTS.md), "Docker image builds"); one built before FLIP#2199 is amd64 only, and ECS would register a task definition for it and then never start the task. So both deploy paths refuse an image with no arm64 build before anything moves: `scripts/resolve-image-tags.sh` on an apply, the reused running tag included (dispatch that image's build workflow on the apply's branch, then dispatch the apply again), and `make deploy-centralhub TAG=…` for a service whose running task definition is ARM64. `make rollback-centralhub` is unaffected: it returns to the previous revision, which carries its own architecture. The trusts stay on x86.
- **Read-only root filesystems** (Security Hub ECS.5, FLIP#1795): every container definition sets `readonlyRootFilesystem`, and a container writes only to its EFS mounts and to empty task volumes — `/tmp` on every one, the rest in `local.fl_api_scratch_volumes` / `local.fl_server_scratch_volumes` (`ecs_tasks.tf`). **A new writable path needs both halves**: the task volume with its mount point, and a `VOLUME` for that path in the image. Fargate mounts an empty volume root-owned 0755 unless the image declares it, and the service containers are not root, so a missing `VOLUME` shows only on Fargate, as `Permission denied`. The FLARE server's kit is mounted under `/workspace` (`FL_WORKSPACE`), not `/app` as in the composes. `tests/test_readonly_root_filesystem.py` pins both halves. **ECS Exec does not work on a read-only root filesystem** (the SSM agent it starts in the container has to write there), so `var.ecs_exec_enabled` also lifts it on flip-api, fl-api-net-1 and fl-server-net-1 (`local.service_readonly_root`); ECS.5 fails for them while a debugging apply has it on. The Flower ServerApp, which is never exec'd into, and the one-shot EFS-provision task are always read-only.
- **Non-root users** (Security Hub ECS.20, FLIP#1796): every container definition sets `user` to the uid:gid its image already runs as, the owner of the image's `VOLUME`s, so **an image's uid and its task definition's `user` change together**: 1000:1000 for flip-api, both backends' fl-api and FLARE's server; 49999:49999 (flwr/base's `app`) for the SuperLink, the fleet and runtime proxies and the ServerApp. The EFS provisioning task's amazon/aws-cli has no user of its own, so it runs as the access points' 1001:1001 and writes nothing outside EFS. `tests/test_non_root_user.py` checks each `user` against its image's Dockerfile.
- **EC2**: the bastion (t3.micro, private app subnet, SSM-only access)
- **RDS**: PostgreSQL in the data subnets. flip-api connects straight to the instance with **IAM auth** (a short-lived token per connection) as its own role `flip_api`, which holds `rds_iam` and acts as `flip_owner`, the no-login role that owns the schema; rotation of the RDS-managed master secret does not touch it. The master user (`POSTGRES_USER`) is for break-glass and for the one-shot task in `db_app_role.tf` that creates the two roles during an apply. That task's own execution role, `ecs-db-app-role-execution-role`, is the only ECS role that can read the master secret; the shared `ecs-task-execution-role` cannot, so no other task definition can be handed it. The unused proxy's role, `flip-rds-proxy-role`, reads it too until `rds_proxy.tf` is removed. Never grant `rds_iam` to `flip_owner` or to anything the master user is a member of: `rds_iam` applies through nested grants, and the master user could then no longer log in with its password. If the master user ever creates objects in FLIP's database by hand, re-run that task (`terraform apply -replace=null_resource.db_app_role`) to hand them over: flip-api cannot alter what the master user owns.
- **Internal NLB**: static per-subnet IPs; a `:443` web listener for `/api/*` relayed from the networking account's edge, and the FL listener (TCP pass-through)
- **S3**: flip-ui static assets, served by the networking account's edge CloudFront over cross-account OAC
- **Secrets Manager**: `FLIP_API` secret (AES key, DB password, key hashes). On a Flower estate also `flower-hub` (#2162): the SuperExec secret (SuperLink and ServerApp) and the SuperLink supervisor key (SuperLink and fl-api), each a `random_password` Terraform generates, so no operator supplies one and there is no `TF_VAR_` for either. The `ecs-fl-serverapp-task-role` must be among the CI bootstrap's managed roles (`deploy/aws/ci/variables.tf`) and the plan role must read `flower-hub`, both applied by the platform repos before a Flower estate applies. Rotate either with `terraform apply -replace='random_password.flower_superexec_secret[0]'` (or `flower_supervisor_key[0]`), then `aws ecs update-service --force-new-deployment` on `fl-server-net-1`, `fl-api-net-1` and `fl-serverapp-net-1`, which read them only at start; do it between runs. Not a Secrets Manager rotation Lambda, which could not redeploy the services (the `CKV2_AWS_57` skip in `main.tf`).
- **Cognito**: `flip-user-pool` with email auth
- **Architecture diagrams**: `architecture/central_hub.py` renders the Central Hub pictures (request/FL paths; data/platform services) with the `diagrams` library: `central-hub-aws-lza-{network,data}.png`. The ReadTheDocs "Deploy the Central Hub on AWS (LZA)" page renders them at docs build time; `make aws-diagram` (repo root) refreshes the two committed copies under `docs/` that the README embeds (runs in docker when `dot` is absent). `tests/test_architecture_diagram.py` pins the script's `TERRAFORM_ADDRESSES` map to the root-module `.tf` files both ways: a drawn address that no longer exists fails, and so does any resource of a type in `DRAWN_RESOURCE_TYPES` (ECS services, LBs' target groups, CloudFront, RDS Proxy, EFS, buckets, endpoints, …) or any root `module` that is neither drawn nor listed in `UNDRAWN_MODULES`. Every label must be drawn (the renderer's `assert_complete` enforces it, so the graphviz smoke tests catch one left out). `data` blocks are inventoried for the existence check only (the pictures draw the accelerator VPC/subnets this root looks up) and can never become "must be drawn". **A `.tf` change touching those updates the map in the same PR**; the package is deliberately not called `diagrams/` because `tests/conftest.py` puts this directory on `sys.path`.
- **Container registry**: **GHCR** (`ghcr.io/londonaicentre/`) for every FLIP image (flip-api, flare-fl-api, flare-fl-server, flower-fl-api, flower-superlink, flower-fleet-proxy, trust-api, imaging-api, data-access-api, orthanc, omop-db, XNAT). ECS Fargate task definitions pull directly from GHCR — `var.docker_registry` in `variables.tf` defaults to it; trust nodes do too. On the estates `DOCKER_REGISTRY` is the account's ECR pull-through cache of GHCR (FLIP#749), and `scripts/resolve-image-tags.sh` probes that registry's tags upstream on `ghcr.io/<org>/` (the runner has no ECR login; FLIP#1199). A surgical centralhub redeploy is one command: GH workflow `workflow_dispatch` to build the branch image to GHCR (publishes `sha-<short7>`) → `make deploy-centralhub TAG=sha-<short7>`, which registers new task-definition revisions and repoints the services. The flip-ui bundle ships separately via `make deploy-ui` (it's static assets in S3, not a container image).

## Verifying a Central-Hub FL redeploy

An FL redeploy is `make deploy-centralhub` (branch-tip resolution, or `TAG=sha-<short7>` for a pinned build) — it registers new task-definition revisions for `fl-server-net-1` / `fl-api-net-1` pinning the immutable sha tag and repoints the services at them (FLIP#751; the old flow re-pulled the mutable `:stag`/`:prod` tag via `update-service --force-new-deployment`). Note it also rolls `flip-api` to the same tag and finishes with `make deploy-ui`, which builds `flip-ui` **from your local working tree** — run it from a clean checkout of the deployed branch. To confirm the new image is actually running, compare the task's image digest to the GHCR tag — **but select the container by name, not by array index**:

- `aws ecs describe-tasks` returns `containers` as an array, and the **GuardDuty Runtime Monitoring sidecar** (`aws-guardduty-agent-*`) usually sorts first. Querying `containers[0].imageDigest` reads the *agent's* digest, not the FL container's.
- The GuardDuty agent image lives in an AWS-internal ECR, **never GHCR**, so its digest returns **HTTP 404** when looked up in `ghcr.io`. A 404 digest is the sidecar — not a stale FL image. (This burned a full investigation on 2026-06-24: `66446df3…` was the GuardDuty agent; the real `fl-server-net-1` digest `29b10362…` matched `:stag` exactly. Both `flare-fl-server:stag` and `flare-fl-api:stag` were rebuilt by the #624 FL-deps merge, configs created `15:54–15:55Z`.)
- Always query `tasks[0].containers[?name=='fl-server-net-1'].imageDigest`. Full verification recipe (GHCR token, manifest digest, config `created` timestamp) is in [`TROUBLESHOOTING.md` §1.8](TROUBLESHOOTING.md).
- The same applies to exit codes. The one-shot task `terraform apply` runs (`provision_efs_certs`) reads `containers[?name=='<container>'].exitCode`, where the name comes from the task definition. It treats a missing code as a failure (FLIP#1447). `tests/test_ecs_task_exit_code.py` fails on any `containers[0]` in a `.tf` file.
- A kit-date change (`FLARE_KIT_DATE` / `FLOWER_KIT_DATE`) is one apply: the EFS re-sync, then new `fl-server-net-1` / `fl-api-net-1` revisions (their environment carries the kit's S3 prefix as `FL_KIT_SOURCE`, so the services roll and read the new kit), and on Flower the fl-api's start-up reset registers the new kit's keys. The EFS task refuses a prefix with no kit in it (`tests/test_fl_kit_rollout.py`). The kit a hub's variable names must be the one its trusts were staged from: two Flower kits in the bucket mean two CAs, and a SuperNode holding the other one exits 305.

## State Management

- Remote state in S3 (`FLIP_TFSTATE_BUCKET_NAME`) with S3 native locking (`use_lockfile = true` in `backend.tf`; no DynamoDB lock table)
- Persistent resources (S3, Secrets, Cognito) preserved during destroy

## After changing the hub's AWS resources

Central Hub AWS resources (`deploy/aws/*.tf`): `deploy/aws/architecture/central_hub.py` — the drawn-node map; `tests/test_architecture_diagram.py` fails CI when a drawn resource disappears or a load-bearing one is added undrawn. Then `make aws-diagram` for the two README copies; `docs/source/deploy-flip/deploy-central-hub-aws-lza.rst` if the prose changes (the components page is deployment-agnostic)
