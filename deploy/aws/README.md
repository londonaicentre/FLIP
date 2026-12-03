<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# FLIP AWS Terraform/OpenTofu and Ansible Infrastructure

> **Deploys: Central Hub only.** One Terraform root, one state file, and no trust (FLIP#1438): a trust on AWS is
> its own root under [`trust/deploy/terraform/aws/`](../../trust/deploy/terraform/aws/). See
> [`../README.md`](../README.md#where-things-live) for how a trust node's deployment shape relates to the infrastructure it runs on.

Terraform/OpenTofu and Ansible Infrastructure as Code to deploy the FLIP application stack to AWS.

This provider manages the **Central Hub** (always in AWS). Every trust deploys separately, linked to the hub only by
its kit and its registration:

| Deployment Model | Trust Location | Managed By |
| --- | --- | --- |
| **AWS** | EC2 or EKS in any AWS account and VPC | [`trust/deploy/terraform/aws/`](../../trust/deploy/terraform/aws/) (`ec2/`, `eks/`) |
| **Hybrid / On-Premises** | Any Ubuntu host (home lab, hospital server, etc.) | [`trust/deploy/ansible/`](../../trust/deploy/ansible/README.md) + selected targets in this Makefile |
| **Kubernetes** | Any Kubernetes cluster 1.28+ (EKS, AKS, on-prem) | [`trust/deploy/helm/`](../../trust/deploy/helm/README.md) Helm chart — deploy guide: [Deploy a trust on Kubernetes](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-flip-node-kubernetes.html) |

In every model, trusts poll the Central Hub for tasks over HTTPS. All communication is **outbound from the trust** to the hub; the hub never makes inbound requests to trusts.

> [!NOTE]
> **This README is the maintainer's notes**: how the stack is built, the Terraform CI internals, the test suites
> and the design rationale. **To deploy or operate a hub, use the operator manual on ReadTheDocs:**
>
> - [Deploy the Central Hub](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html)
>   — prerequisites, IAM permissions, registering trusts, deploys and rollback, email, MFA recovery
> - [Deploy the Central Hub on AWS (LZA)](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html)
>   — what the estate provides, account bring-up, the env file, break-glass
> - [Deploy a trust on-prem](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-flip-node-on-prem.html)
>
> Sections the manual now covers keep their heading here (other files link to them) and point to it. The
> full-stack deploy, SSH over SSM, status and destroy stay documented here.

## Prerequisites

Tools, environment files, AWS profiles, the SSH key and the GHCR login:
[Deploy the Central Hub → Prerequisites](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#prerequisites).

### Required AWS Permissions

The managed policies an operator needs, what each covers, and the scoped roles the deployed hosts and tasks get:
[Deploy the Central Hub → Required IAM permissions](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#required-iam-permissions).

## Deployment Workflow

### Full Stack Deployment

The complete deployment process is automated via the `full-deploy` target:

```bash
cd deploy/aws
make full-deploy HUB=stag  # For staging
# OR
make full-deploy HUB=prod  # For production
```

This command executes the following steps in order:

1. **`github-login`**: Authenticate with GitHub CLI
2. **`aws-login`**: Authenticate with AWS SSO
3. **`init`**: Initialize Terraform with environment-specific S3 backend
4. **`plan`**: Generate and review the initial Terraform execution plan
5. **`apply`**: Apply infrastructure changes
6. **`update-env`**: Refresh the root environment file with Terraform outputs
7. **`ssh-config`**: Update `~/.ssh/config` with SSM-managed EC2 instance IDs
8. **`ansible-init`**: Patch the Central Hub bastion and install `psql` on it
9. **`deploy-centralhub`**: Deploy the Central Hub ECS Fargate services (`flip-api`, `fl-api-net-1`, `fl-server-net-1`) at the tip of the env's branch via new task-definition revisions (see [Central Hub deploys and rollback](#central-hub-deploys-and-rollback-immutable-sha-tags)) and sync the UI to S3
10. **`register-trusts`**: Register every locally-present trust kit file (none yet is fine) (`trust/.env.<CODE>.<hub>`) on the running hub and write its credentials back, with the hub-shared block from the local `.env.<hub>` (see [Registering trusts against the ECS hub](#registering-trusts-against-the-ecs-hub))
11. **`status`**: Run comprehensive health checks

To provision only the minimal Central Hub bastion after a targeted Terraform
change, run `make provision-bastion HUB=stag|prod`.

### Joining trusts

The hub creates no trust (FLIP#1438). Each trust joins with its kit:

1. Scaffold the kit from the repo root (`make new-trust TRUST_CODE=<CODE> TRUST_NAME="..." TRUST_REGION=... HUB=<hub>`),
   then register it from **this** directory: `make register-trusts KIT=<CODE> HUB=<hub>`
   — **see "Registering trusts against the ECS hub" below**. Do not use the root
   `make register-trust`: it execs into a *local* flip-api container (an EC2-hub-era
   assumption, FLIP#936) and cannot reach the ECS task.
2. Deploy the node from its own shape: an AWS node from
   [`trust/deploy/terraform/aws/`](../../trust/deploy/terraform/aws/), Kubernetes from
   [`trust/deploy/helm/`](../../trust/deploy/helm/README.md), or an on-prem host: stage the FL kit
   (`make provision-local-trust KIT=<CODE> HUB=<hub>` on the host, or point `FL_KIT_DIR` in the kit at a
   locally-provisioned workspace) and start the stack: `sudo -E env HUB=<hub> make -C trust up-trust KIT=<CODE>` (sudo required —
   the provisioned login user is deliberately not in the docker group, see the
   [on-prem playbook README](../../trust/deploy/ansible/README.md)).

Multiple on-prem trusts can share one host — give each kit non-colliding ports and data
directories (see the shipped `trust/.env.*.development.example` kits for a working
two-trust port allocation).

### Registering trusts against the ECS hub

The procedure, the kit-file suffixes and what a failure looks like:
[Deploy the Central Hub → Registering trusts](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#deploy-central-hub-register-trusts).
This section is how it works.

`register_trust` must run **inside the hub's flip-api task** — it mints credentials against the hub DB and claims an
FL kit slot, using the task role's DB and SSM permissions. With the hub on ECS there is no local container to
`docker compose exec` into, so this directory's `make register-trusts` uses a different **transport** from the
root-level dev target of the same name: a one-off ECS Fargate task plus an ephemeral SSM SecureString handoff
(`scripts/register-trusts.sh`). The CLI it runs and the kit writer it feeds are identical to the dev path.

Once per invocation it reads the live `flip-api` service's subnets and security groups, and waits (advisorily) for
the service to be stable: its entrypoint seeds the DB, including the FL kit-slot pool `register_trust` claims from.
A waiter timeout warns and proceeds. Then, per kit, it:

1. Reads `TRUST_NAME` / `TRUST_CODE` / `TRUST_REGION` out of `trust/.env.<CODE>.<hub>` (`HUB=prod` selects `.prod`
   kits, `HUB=stag` `.stag`). The trust's identity comes from the kit, never from env vars.
2. Runs `flip_api.scripts.register_trust` as a one-off Fargate task on the `flip-api` task definition, passing
   `--out-ssm-parameter /flip/trust-kits/ephemeral/<uuid>` so the kit body is PUT as a SecureString and never
   reaches CloudWatch — only the parameter *name* transits stdout. The script then GETs the parameter with
   decryption, deletes it, and deletes the task's log stream.
3. Writes the kit through `trust/deploy/scripts/distribute_trust_kits.py` (repo root), the same in-place upsert writer the dev
   path and `sync-trust-kit` use: credentials on first registration only, operator host-local edits preserved, and
   the hub-shared block upserted with whatever the task's environment carried — on ECS every hub-shared key but
   `AES_KEY_BASE64`, which is a Secrets Manager value, never in the task env (the hub URL, kit dates, image tags,
   NLB subdomain and FL ports joined the task definition with FLIP#1852, for the kits flip-api issues from the UI;
   before it only `TRUST_API_KEY_HEADER` and `FL_BACKEND` were there). So it then runs
   `trust/deploy/scripts/sync_trust_kit.py` on the kit, as `make sync-trust-kit` does, filling the whole block from the
   operator env file the Makefile loaded; a key missing there fails the run, naming it (FLIP#1476).
   It then mints the trust's XNAT stack passwords into the kit (`generate-xnat-credentials`), runtime-only
   trust-side secrets the hub never holds. That step runs locally through flip-api, so it needs flip-api's `uv`
   environment on the admin's machine.

An already-registered trust returns a metadata-only kit (the hub keeps only the SHA-256 hash of the API key, so
there is nothing to re-emit); it never re-issues credentials. Delivery to a host is deliberately separate: an AWS
EC2 node's own `make deploy` drives its Docker daemon over an SSH context, so the kit values reach the host only as
container environment. For an on-prem operator, `make package-onprem-trust-kit
KIT=<CODE>` tarballs `trust/.env.<CODE>.<hub>` (or the kit named by `KIT_FILE=<path>`) with the FL-kit slice of its
`FL_KIT_SLOT`.

#### Troubleshooting

- **The task's exit code is not the signal.** Fargate misreports exit codes for one-off tasks (a container exiting
  7 has been observed as `exitCode` 0), so the script treats an absent or empty kit in SSM as the failure. It
  salvages the `ERROR`/`WARNING` lines from the task's log stream before deleting it, falling back to the log tail
  for an unhandled traceback.
- **Interactive debugging inside the running service** is still possible with ECS Exec, which is off by default
  (`var.ecs_exec_enabled`). It needs a writable root filesystem (the SSM agent it starts in the container writes
  there), so the variable also lifts the services' read-only one (FLIP#1795). Switching exec on with
  `aws ecs update-service --enable-execute-command` alone leaves the root read-only and the session fails with
  `TargetNotConnectedException`. Apply with `TF_VAR_ecs_exec_enabled=true` (the commented line in the Makefile), then:

  ```bash
  export AWS_PROFILE=<env> AWS_REGION=eu-west-2
  aws ecs wait services-stable --cluster flip-cluster --services flip-api
  TASK=$(aws ecs list-tasks --cluster flip-cluster --service-name flip-api \
    --query 'taskArns[0]' --output text)
  aws ecs execute-command --cluster flip-cluster --task "$TASK" \
    --container flip-api --interactive --command /bin/bash
  ```

  Security Hub's ECS.5 fails for these task definitions while the variable is on, so apply again without it when
  the session is over. Prefer `make register-trusts` for the real thing: an interactive session leaves the kit
  payload in the session output rather than in an encrypted SSM parameter.

### flip-ui on S3 + CloudFront

The UI is served from S3 by the networking account's edge CloudFront at the canonical user-facing subdomain (`stag.flip.aicentre.co.uk` / `app.flip.aicentre.co.uk`), which reads the bucket through cross-account OAC and relays `/api/*` to the internal NLB's web listener (see [Deploying onto an LZA estate](#deploying-onto-an-lza-estate)). There is no EC2 UI container to fall back to.

**The UI ships with the apply (FLIP#1186).** Once `terraform_apply.yml` has applied a push to `develop` or `main`, its `ui` job runs [`publish_ui.yml`](../../.github/workflows/publish_ui.yml), which publishes flip-ui from the same commit to that environment's bucket. A held or failed apply publishes nothing, so the UI never reaches users ahead of the API it calls; the approved apply publishes it. The workflow has two jobs:

- **`build`** runs `npm ci && npm run build:deploy` with no AWS credentials and no secrets, because `npm ci` runs third-party install scripts. `window.js` is generated from the environment's variables `AWS_COGNITO_USER_POOL_ID`, `AWS_COGNITO_APP_CLIENT_ID`, `CENTRAL_HUB_API_URL`, `AWS_REGION` and `BLACKLISTED_MODEL_FILES`. These values are public: every browser receives them. `RELEASE_VERSION` is the release tag, or `sha-<short7>`. When the two Cognito variables no longer match `terraform output` after an apply, the run's `ui-cognito-ids` job fails and the UI is not published: set them to Terraform's values (the apply job makes the comparison, and its log names the variable that differs), then on `develop` re-run all jobs of the newest apply run. Not an older run: a re-run applies its own commit, so it would roll the environment back, while every later run fails the same check until the variables are fixed. On `main` the apply job refuses a re-run, so dispatch `terraform_apply.yml` on `main` with `release_tag` set to the release `main` is at; without `release_tag` it pins the commit's `sha-` images over that release. Both unset, as on a new environment, is a warning.
- **`publish`** assumes `TF_UI_PUBLISH_ROLE_ARN` and runs `scripts/publish-ui.sh` against `FLIP_UI_BUCKET_NAME`. That role is the bootstrap module's `AICentre-FLIPUiPublishRole` (set `ui_bucket_name` on the module): it can list the bucket and write its objects, and nothing else. Afterwards the job reads `js/window.js` back through the site to confirm the new build is being served. While `TF_UI_PUBLISH_ROLE_ARN` is unset the job only warns.

If the `ui` job fails, re-run it from the apply run once the cause is fixed, or publish from a laptop with `make deploy-ui HUB=stag|prod`, which is also the rollback: run it from the previous release's checkout. There is no invalidation, since the distribution is in another account: `index.html` is served `no-cache` and the hashed assets as immutable. Both paths run `scripts/publish-ui.sh`, which syncs `dist/` to the bucket **root** with `--delete`, so nothing a build no longer carries stays behind, the demo that used to live under `demo/` included (below).

`make deploy-ui` builds from your working tree, so it is also how to try a branch's UI on staging: run `make deploy-ui HUB=stag` from the branch checkout. `window.js` takes its values from `.env.stag`, where `make update-env` writes the two Cognito IDs. Three things limit it:

- The next develop apply's `ui` job publishes develop's UI over it.
- Staging is stopped between deploys (see *Staging is stopped between deploys* below). The UI still loads from the bucket, but every API call fails until you dispatch `Staging Lifecycle` with `start-stag`. Staging then stays up until the 03:30 UTC nightly stop; to stop it sooner, dispatch `hold-then-stop` with a `hold_minutes` that covers the test.
- It runs against the API that develop deployed. A UI change that needs API changes not yet on develop needs the whole branch deployed.

### Public demo (its own host, FLIP#1746, FLIP#2012)

The public demo is a second flip-ui build (`npm run build:demo`, into `flip-ui/dist-demo/`) that runs
offline on captured, scrubbed fixtures. It is served at the root of **its own host** (for example
`demo.flip.aicentre.co.uk`) from its own bucket, `FLIP_DEMO_BUCKET_NAME` (`module.flip_demo_bucket`,
`services.tf`), so the browser's same-origin policy keeps it away from the signed-in app: script on the
demo host cannot read the app's Cognito tokens in `localStorage`, whatever any header says.

It is published with the UI: the apply's `demo` job runs
[`publish_demo.yml`](../../.github/workflows/publish_demo.yml) beside the `ui` job. Its publish job
assumes `TF_DEMO_PUBLISH_ROLE_ARN`, runs `scripts/publish-ui.sh` against `FLIP_DEMO_BUCKET_NAME`, and reads
`js/window.js` back from `DEMO_SITE_URL`. That role is the bootstrap module's
`AICentre-FLIPDemoPublishRole` (set `demo_bucket_name` on the module): it can list and write the demo
bucket and nothing else, and trusts only `publish_demo.yml`. A job's token names its workflow file, not
the job, so the two files are what keep the demo and UI roles apart. While
`TF_DEMO_PUBLISH_ROLE_ARN` is unset the job only warns; `make deploy-demo HUB=stag|prod` is the manual
fallback. The demo build's own check (`demo-fixtures.mjs check --dist dist-demo`) fails it if an
unscrubbed fixture reaches the output, and `test_flip_ui.yml` builds and walks it on every flip-ui
change.

**The edge is in another repository.** The demo's distribution, one per estate in the networking account
([aicentre-lza-iac](https://github.com/londonaicentre/aicentre-lza-iac)), reads the bucket through
cross-account OAC, serves `index.html` for the SPA's routes, and keeps the demo's enforcing
response-headers policy (`connect-src 'none'`) as defence in depth. The bucket grants it read access once
`LZA_WEB_DEMO_DISTRIBUTION_ARN` is set and applied, the same two-phase wiring as the UI bucket. The old
`/demo/` and `/ark_demo/` paths on the app's host redirect to the same path on the demo's host
(aicentre-lza-iac), and the UI publish's `--delete` removes whatever an earlier publish left under the
UI bucket's `demo/`.

By hand:

```bash
curl -sI https://demo.flip.aicentre.co.uk/ | grep -i content-security-policy   # connect-src 'none'
curl -sS https://demo.flip.aicentre.co.uk/js/window.js | grep RELEASE_VERSION  # demo/<date>+<sha>
```

What the policy still buys: it blocks every fetch, XHR and WebSocket path and every third-party load.
The demo's Mirage server replaces `XMLHttpRequest`/`fetch` outright, so this costs no functionality; the
`zero egress` cases in `flip-ui/mocks/__tests__/demo-server.spec.ts` pin it.

### FLIP application S3 buckets

The Central Hub uses four S3 buckets, each with a distinct purpose, access pattern, and CORS surface. The three **FLIP application buckets** were split out of a single legacy `flip{env}` bucket so each tenant can carry the minimum CORS surface its consumer needs (a CORS change for one tenant no longer drags every other tenant along, and a browser-direct bucket can no longer accidentally expose objects belonging to a server-only flow).

| Bucket (per env) | Env-var (`.env.{stag,prod}`) | Consumer | Browser CORS | Holds |
|---|---|---|---|---|
| `flip{env}-model-files-uploads` | `FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME` | researcher browser (presigned **POST** upload, presigned **GET** download), flip-api reads | `POST`, `GET` from `https://<flip_alb_subdomain>` | researcher-uploaded model artefacts in two prefixes: `uploaded/` (staging — where the browser POSTs) and `scanned/` (promoted by flip-api's malware scan, FLIP#52). Every consumer reads `scanned/` only, so an unscanned or rejected file can never be bundled to a trust. Noncurrent versions expire after 30 days (the scan deletes rejected uploads and moves promoted ones, so this bucket accumulates tombstones). |
| `flip{env}-fl-results` | `FLIP_FL_RESULTS_BUCKET_NAME` | flip-api (an FL job uploads its own results through presigned part URLs), researcher browser (presigned **GET**) | `GET` from `https://<flip_alb_subdomain>` | FL training output / aggregated weights — the whole bucket is dedicated to this tenant so no prefix is needed |
| `flip{env}-app-bundles` | `FLIP_APP_BUNDLES_BUCKET_NAME` | flip-api (boto3 only) | **none** (server-only — no `aws_s3_bucket_cors_configuration` resource is emitted at all) | `app_destinations/<model_id>/` (per-bundle FL apps: base templates + user model files, assembled by flip-api). The base FL application templates themselves are baked into the flip-api image (FLIP#724), not stored here. |
| `flip{env}-aicentre` | `AICENTRE_BUCKET_NAME` | AWS trust nodes (the EC2 root's kit staging), the EFS provisioning task, flip-api (read-only), AI Centre operators | **none** (no browser reads or writes it) | FL participant kits |

All four share standard configs: public access blocked, SSE-KMS server-side encryption with bucket keys enabled, versioning enabled. The three FLIP application buckets are rendered by the shared **`modules/flip_s3_bucket`** module, which `main.tf` consumes for every deployed environment, so a CORS or bucket-policy change plans identically across them. (Development uses no AWS buckets: the dev stack's object store is a local RustFS container, FLIP#1291.)

**Base FL application templates ship in the image, not S3.** As of FLIP#724 the base FL application templates (the repo's `fl-apps/` tree) are baked into the `flip-api` image and read from a local directory (`FL_APP_BASE_DIR`, default `/app/fl-apps`); flip-api bundles applications by uploading a selection from those local templates, plus the user's model files, into `flip{env}-app-bundles/app_destinations/<model_id>/`. The selection is an allowlist (FLIP#1008): the backend's app folder(s) plus its single root file ship, and everything else in the template directory is excluded and listed at debug level — worth knowing before pointing `FL_APP_BASE_DIR` at an operator-provided tree, since an unrecognised file is dropped rather than shipped. There is no longer any CI that syncs templates to S3, so the `flip{env}-app-bundles` bucket is written **only** by flip-api at bundle time. Template hotfixes therefore ship by rebuilding and redeploying the `flip-api` image.

### Manual Step-by-Step Deployment

For debugging or selective deployment, run individual steps:

```bash
# 0. Choose the environment for this shell (required: the AWS provider Makefile has no default).
export HUB=stag    # or: export HUB=prod

# 1. Login to GitHub and AWS
make github-login
make aws-login

# 2. Nothing to run: the Terraform state bucket, with the CI roles and the
#    permissions boundary, comes from modules/terraform_ci_bootstrap — applied by
#    the platform repositories in AI Centre's accounts, or by ci/ in your own
#    (see ci/README.md). It must exist before `make init`.

# 3. Initialize Terraform (uses the configured S3 backend)
make init

# 4. Plan changes
make plan

# 5. Apply infrastructure
make apply

# 6. Refresh the root env file with Terraform outputs (the two Cognito IDs)
make update-env

# 7. Configure SSH access
make ssh-config

# 8. Configure the SSM bastion with Ansible
make ansible-init

# 9. Deploy the Central Hub
make deploy-centralhub

# 10. Register every locally-present trust kit file on the hub and write its credentials back
make register-trusts

# 11. Check status
make status
```

Each trust then deploys from its own shape (see [Joining trusts](#joining-trusts)).

### Central Hub deploys and rollback (immutable SHA tags)

The operator procedure — the FL quiesce, `deploy-centralhub`, `TAG=` overrides, a missing image, rollback and the
partial-deploy caveat — is in
[Deploy the Central Hub → Deploying and rolling back the hub](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#deploy-central-hub-deploys).
This section is the mechanism (FLIP#751, FLIP#770).

`make deploy-centralhub` deploys the Central Hub ECS services (`flip-api`, `fl-api-net-1`, `fl-server-net-1`) by
**immutable image tag + task-definition revision**, then publishes the UI (same as `make deploy-ui`):

1. **FL quiesce reminder.** Printed on every deploy, not an enforced gate; with `HUB=prod` it is followed by an
   interactive confirmation, while staging stays non-interactive for scripted deploys.
2. **Tag resolution.** `TAG=sha-<short7>` from the tip of `DEPLOY_GIT_REF` — `origin/main` for `HUB=prod`,
   `origin/develop` for `HUB=stag` (`git fetch` runs inside the target; `cut -c1-7` pins the
   abbreviation to CI's truncation). A `TAG=` override must match `sha-<7 hex>` or a release `v<X.Y.Z>`; anything
   mutable is rejected before any AWS call.
3. **Two phases.** **Every** service's image is verified in GHCR at that tag **before mutating anything**, so a
   missing tag (builds are path-filtered, and flip-api's is test-gated via `workflow_run`) aborts with nothing
   deployed. A non-404 registry error is reported as such. Non-`ghcr.io` registries skip the manifest check (the
   LZA ECR pull-through cache, FLIP#749).
4. **Per service**, a new task-definition revision is registered with only the app container's image tag swapped —
   containers are selected **by name**, never by index (the same convention as the `describe-tasks` digest check in
   [`TROUBLESHOOTING.md` §1.8](TROUBLESHOOTING.md)), robust to sidecar/ordering changes — and the service is
   repointed at it. If the repoint fails, the just-registered revision is deregistered again so the `max()` tracking
   in `ecs_services.tf` cannot adopt a never-deployed revision, and any services already repointed in the same run
   are listed so a partial deploy is visible. A release apply's `repo:v<X.Y.Z>@sha256:…` reference has its digest
   stripped before the swap; a digest-only reference is refused.

`make rollback-centralhub` repoints each service at its previous ACTIVE revision, then **deregisters the revision
it rolled away from** (it stays describable for forensics). The deregistration is what makes the rollback durable:
`ecs_services.tf` tracks the *latest ACTIVE* revision, so leaving the bad revision ACTIVE would have the next
`terraform apply` silently re-adopt it. On a FLARE hub it first empties the fl-server's `local/` on EFS and
re-syncs the kit (`scripts/reset-fl-server-local.sh`, the `efs-provision-certs` task): since FLIP#1390 the fl-server
writes `local/flip__p_resources.json`, and an older fl-server image cannot load it and fails to start.
`SKIP_FL_LOCAL_RESET=1` is for when the file is already gone or the target revision is FLIP#1390 or later.

Terraform stays the owner of the task-definition *skeleton* (roles, env wiring, volumes). The services track
`max(Terraform revision, latest ACTIVE revision)` (see `ecs_services.tf`), so an unrelated `terraform apply` does not
roll a CLI-deployed image back; when an apply *does* re-register a task definition, the new Terraform revision goes
live with the bootstrap tags from the env file (`DOCKER_TAG`, `DOCKER_FL_TAG`). The CI apply avoids that by resolving
the tag instead of reading it — see [What an automated apply will not do](#what-an-automated-apply-will-not-do).

### Changing the browser CORS allowlist (Cognito `callback_urls`)

The Cognito app client's `callback_urls` **is** this environment's browser CORS allowlist. The UI
signs in with `USER_SRP_AUTH`, so Cognito never redirects to these URLs; flip-api reads them back
instead — the Cognito identity provider's `allowed_origins()` (`flip_api/auth/identity/cognito.py`) calls
`describe_user_pool_client`, `flip_api/utils/cors.py` normalizes each entry to `scheme://host[:port]`, and
`CORSMiddleware` serves that list with
`allow_credentials=true`. Every browser origin that must call the API has to be listed, and removing
one silently blocks that origin — in the browser only, with nothing red in CI or in the ECS console.
This applies to the Cognito-backed environments (stag/prod); the
default dev stack authenticates against Keycloak and derives the same allowlist from the realm's `flip-ui`
client redirect URIs (`deploy/keycloak/flip-realm.json`, `IdentityProvider.allowed_origins()`), so a local
UI port is registered there, not here.

The value is set on `module "cognito"` in `services.tf`. **Deleting the argument does
not empty the list** — `modules/cognito` defaults it to `["https://localhost:443"]`, so an omission
puts a localhost origin into the production allowlist. `tests/test_cognito_callback_urls.py` guards
against both that and an added localhost origin, and runs in CI as the `AWS deploy tests` job of `validate_terraform.yml`.

The stag/prod list holds one entry, and it is the expression `local.ui_origin` rather than a literal
URL: the canonical UI origin differs between a DNS-managed environment (`https://<flip_alb_subdomain>`)
and a zone-less one, where it is the edge distribution's domain. `cloudfront.tf` resolves it once, and the same local feeds the S3 bucket CORS rules, so the
two allowlists cannot drift apart. Adding a *second* origin means adding a literal entry alongside it;
the guard follows the reference into `cloudfront.tf`, so a localhost origin is caught either way.

To change it:

```bash
# 1. Edit the list for the environment's root:
#      services.tf, module "cognito" → callback_urls
# 2. Apply — TARGETED at the app client. Never run a full `make apply` on stag/prod for
#    this: it also applies whatever else is pending in the plan, FL task-definition
#    replacements included. The apply updates Cognito immediately …
make init HUB=stag
terraform plan -target=module.cognito.aws_cognito_user_pool_client.client -out=cognito.tfplan
terraform apply cognito.tfplan

# 3. … but flip-api does NOT pick it up until it restarts: main.py's lifespan reads the
#    list once at start-up and CORSMiddleware holds it by reference. Restart flip-api.
#    Quiesce FIRST if the deploy will also replace fl-server-net-1 — see "Central Hub
#    deploys and rollback" above (Admin → Deployments, then GET /fl/quiesce).
make deploy-centralhub HUB=stag
#    Or, to restart flip-api alone without moving any image tag:
aws ecs update-service --cluster flip-cluster --service flip-api --force-new-deployment

# 4. Confirm Cognito actually carries the new list …
aws cognito-idp describe-user-pool-client \
  --user-pool-id "$AWS_COGNITO_USER_POOL_ID" --client-id "$AWS_COGNITO_APP_CLIENT_ID" \
  --query 'UserPoolClient.CallbackURLs'

# 5. … and that the running API serves it, with a preflight from the canonical origin.
#    A correct response echoes access-control-allow-origin for that origin; a blocked
#    origin simply omits the header (it is not an error status).
curl -sSi -X OPTIONS "https://<api-host>/api/projects" \
  -H "Origin: https://<ui-host>" \
  -H "Access-Control-Request-Method: GET" | grep -i "^access-control-allow-origin"
```

Step 5 is the one that matters: steps 2–4 can all look right while the browser is still blocked,
because the allowlist the API is *serving* only changes at the restart in step 3.

### The FL root key and the signer (NVFLARE, FLIP#1851)

On an NVFLARE estate the root of each FL net is an asymmetric KMS key (`alias/flip-fl-root-net-1`, `kms.tf`), and the
`fl-signer` service is the only thing that can sign with it. The first apply creates the key, and the net's root
certificate is derived from its public key, so the key is never replaced: it carries `prevent_destroy`. The key, its
alias and policy and the signer's role exist on a Flower estate too, unused, so that switching an estate's backend
never plans to destroy the key; the service itself runs on NVFLARE only.

- **Key policy.** The account can manage the key (describe, tag, enable, disable, change the policy, schedule deletion)
  and cannot sign with it; `kms:Sign` and `kms:GetPublicKey` belong to `ecs-fl-signer-task-role` alone. An IAM policy
  cannot grant signing, because the key policy does not delegate to IAM.
- **Service.** One small Fargate task in the app subnets, no load balancer, no ECS Exec. flip-api reaches it at
  `fl-signer.<namespace>:8080` (`FL_SIGNER_URL`); its security group admits only flip-api's. It verifies the approving
  admin's token against the Cognito pool itself, so it needs HTTPS to KMS and to `cognito-idp.<region>.amazonaws.com`.
- **Before the first apply.** The platform's CI bootstrap must list `ecs-fl-signer-task-role` among its managed roles,
  the workload permissions boundary must allow `kms:Sign` and `kms:GetPublicKey`, and the app subnets must reach KMS.
- **Image.** `ghcr.io/londonaicentre/fl-signer`, pinned by `DOCKER_FL_SIGNER_TAG`; with none built at the deployed
  commit the running tag is kept, and on a first deploy the configured FL tag.
- **Who may approve (set this, or nothing is issued).** The signer refuses to issue until it is told whose token
  counts. Two optional keys, each a comma-separated list of Cognito `sub` values (user ids, not secrets):
  `FL_SIGNER_APPROVER_SUBJECTS`, the hub admins allowed to approve a trust's FL enrolment, and
  `FL_SIGNER_HUB_APPROVER_SUBJECTS`, the operators allowed to issue the hub's own FL certificates
  (`make -C fl-services/nvflare issue-hub-certs`). For CI, create both as GitHub environment **variables** on
  `aws-stag` and `aws-prod`; for a laptop run, put the same lines in the operator env file. A user's `sub` is
  `aws cognito-idp admin-get-user --user-pool-id <pool> --username <email>`. Unset means an empty list.
- **Enrolment for every trust.** `fl_enrolment_required` (default `false`) sets flip-api's `FL_ENROLMENT_REQUIRED`.

### Growing the FL kit-slot pool (`add-fl-kits`)

When to run `make add-fl-kits N=<n>`, what it asks and how to recover a failed run:
[Deploy the Central Hub → Running out of FL kit slots](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#deploy-central-hub-kit-slots).
This section is the mechanism.

**The kits are the pool (FLIP#1720).** On an NVFLARE hub flip-api's slot pool is every slot whose kit is complete on
**every** net under `fl-flare-participant-kits/<FLARE_KIT_DATE>/` (task env `FLARE_KITS_S3_URI`): its
`startup/{client.crt,client.key,rootCA.pem,fed_client.json,sub_start.sh}` all present. flip-api reads S3 at every
registration and claims only from the kits complete at that moment, so a new kit is claimable by the next
`register-trusts` with **no Terraform apply and no restart**, and a kit deleted from S3 is no longer handed out
(a trust that already holds the slot keeps it). Every complete kit under the kit date is claimable, so delete one
that should not be. A kit left out as incomplete is named in a flip-api warning, with the files it lacks.
If S3 cannot be listed, registration answers that the slot source could not be read (503), not that the pool is empty.

**The nets are the `net-N/` prefixes in S3**, the same list `add_fl_kits.sh` mints on, so a net counts from its
first object. To add a net to a hub that already has kits, provision it with every existing slot name and upload
it whole, in a window with no registration: until each slot's kit is complete on the new net, none is claimable
(flip-api warns once per kit), and `add-fl-kits` cannot fill the gap, since it only mints new names.

`make add-fl-kits N=<n>` runs `scripts/add_fl_kits.sh`: discovers the deployment's nets from S3, restores +
fingerprint-verifies each net's CA workspace (`fl-services/nvflare/provision/workspace-<env>/`), mints the next
`Trust_<n>` names on **every** net (numbered past every kit in S3 and every name in the CA's `cert.json`, so a name
whose kit was deleted is never signed twice) via `nvflare provision --add_client` (existing kits untouched — no CA rotation),
uploads **only** the new kits additively (never `aws s3 sync --delete`), the five required startup files last so a
half-uploaded kit never counts, and refreshes each net's mirrored CA state (`cert.json` under `fl-flare-ca-state/`,
a prefix no ECS task role can read; see the nvflare README for estates that still hold it among the kits).

**A keyless network (FLIP#1851)** has no CA here: each trust makes its own key and enrols it. The script
recognises one by a net with no CA state anywhere whose kits in S3 hold no `client.key`, and then mints with
`KEYLESS=1`, requires only `fed_client.json` and `sub_start.sh`, numbers from the kits in S3 alone, and restores,
verifies and uploads no CA state. A net with no CA state whose kits do hold a key is still refused, as is a mix
of keyed and keyless nets.

**On a Flower hub the SuperNode keys are the pool (FLIP#1942).** flip-api's slot pool is every slot `Trust_<N>`
whose key pair `keys/supernode_credentials_<N>` and `.pub` is complete on every net under
`fl-flower-participant-kits/<FLOWER_KIT_DATE>/` (task env `FLOWER_KITS_S3_URI`), with the same read at every
registration, the same warning for a pair left out and the same 503 when S3 cannot be listed. The SuperLink's
supervisor names each node from its key's file name too, so the keys are the only slot list:
`FL_KIT_SLOT_NAMES` is a dev-only setting.

There, `make add-fl-kits N=<n>` hands over to `scripts/add_fl_kits_flower.sh`: it numbers the new keys past every
key in S3 and every name in `fl-flower-kit-state/<FLOWER_KIT_DATE>/minted_slot_names` (a prefix no ECS task role
can read; Flower has no CA registry, so this record is what keeps a withdrawn name from being minted twice), mints
the pairs (`make -C fl-services/flower provision-add-supernode`; the CA and existing keys are untouched), uploads
the **public** keys, runs the `efs-provision-certs` task definition with the key sync alone as its command and
then starts a new deployment of `fl-api-net-1` (`aws ecs update-service --force-new-deployment`), whose
start-up resets the SuperLink to idle with every key on EFS registered by its supervisor. It uploads the
**private** keys last, once the new fl-api's log says that reset registered every new slot, or that a run in
progress defers it to the run's end. It refuses, before the plan and again just before the restart, while the
running fl-api's log shows a run lifetime or cannot be read, unless `FORCE=1`. Before the plan it also checks that
`FLOWER_KIT_DATE` is the date the hub runs (flip-api's `FLOWER_KITS_S3_URI`), since the copy to the hub syncs that
date's keys onto the live EFS. The operator needs `ecs:DescribeServices`, `ecs:DescribeTaskDefinition`,
`ecs:RunTask`, `ecs:DescribeTasks` and `iam:PassRole` for the `efs-provision-certs` task definition,
`ecs:UpdateService` and `ecs:ListTasks` on `fl-api-net-1`, `logs:FilterLogEvents` on `/ecs/fl-api-net-1`,
`logs:GetLogEvents` on `/ecs/fl-server-net-1`, and S3 read and write under `fl-flower-participant-kits/` and
`fl-flower-kit-state/`.

**After a backend switch, a minted slot can already be assigned.** The hub has one slot table for both backends
(a trust keeps its `Trust_<N>` across a switch), but each script numbers past its own backend's kits or keys only.
On a hub that grew its pool under the other backend, the first names minted can be ones a trust already holds:
the run says they are claimable and registration still finds no free slot. Mint enough to pass the highest slot
the hub has assigned. A hub that stays on one backend never meets this.

The SuperLink keeps registrations in memory and restarts for each run with only its trusts' keys (FLIP#2162; see
the [Flower README](../../fl-services/flower/README.md#per-run-superlinks-2162)): a SuperLink restarted any way comes
back idle with every key on EFS registered, and a new deployment of `fl-api-net-1` returns the net to idle.
On Flower, `fl-server-net-1` and `fl-api-net-1` deploy at 0/100 % instead of 100/200 %: the old task stops before
the new one starts, so two SuperLinks or two fl-apis never run at once, and each deploy leaves the net without that
service until the new task has started.

The scripts have a black-box test harness (`scripts/tests/test_add_fl_kits.sh`, `aws`/`make`/`openssl`
stubbed — no credentials or network) that CI runs in the `Deploy script tests` job of
`validate_terraform.yml` on any `deploy/aws/**` change; it also runs standalone with plain `bash`.

Kit-minting details and the manual fallback:
[`fl-services/nvflare/README.md`](../../fl-services/nvflare/README.md#onboarding-a-new-client-onto-an-existing-network).

### Deployment to Different Environments

Which env file and AWS profile each `HUB` value selects, and what it is treated as:
[Deploy the Central Hub → Prerequisites](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#prerequisites).
`deploy/env_mode.mk` derives all of it once; `tests/test_env_mode.py` pins the table.

`HUB` is required and selects the root env file: `HUB=stag` → `.env.stag`, `HUB=prod` → `.env.prod`. Without it the AWS provider Makefile refuses every target except the static lint ones (an unset `HUB` means development, which has no AWS estate). The commands are those in [Full Stack Deployment](#full-stack-deployment). The full per-estate table is under [Deploying onto an LZA estate](#deploying-onto-an-lza-estate).

The Makefile maps `HUB` onto `TF_VAR_environment` (`prod` or `stag`). Terraform branches on this variable to gate prod-only RDS hardening — see [RDS lifecycle](#rds-lifecycle-stag-vs-prod).

#### Renaming from `PROD` (FLIP#1479)

> [!NOTE]
> One-off migration for checkouts set up before `HUB` existed. Delete this subsection together with the
> old-name fallback in `deploy/env_mode.mk` (`kit_file`).

`HUB` replaced `PROD=true|stag|lza|lza-stag`, and any `PROD`
stops make — including one still exported in the shell by an old runbook (`export PROD=…`, which `sudo -E` keeps):
`unset PROD`, then pass `HUB=prod` (was `true`/`lza`) or `HUB=stag` (was `stag`/`lza-stag`). Rename the local
files once:

- First delete what the retired self-contained staging account left behind — a `.env.stag` and its
  `trust/.env.*.stag` kits — since LZA staging's files take those names. (`workspace-stag/` stays: it is the staging
  CA workspace either way.)
- `.env.lza-prod` / `.env.production` → `.env.prod`, `.env.lza-stag` → `.env.stag`. Make refuses an old name, and
  two files for one hub:
  keep the one holding the live values (`scripts/reconcile_ci_env.py --env prod --compare <file>` tells).
- AWS profiles `lza-prod` → `prod`, `lza-stag` → `stag` in `~/.aws/config` (or set `PROD_AWS_PROFILE` /
  `STAG_AWS_PROFILE` to the old names). Delete the retired accounts' `prod` / `stag` profiles first.
- Kits `trust/.env.<CODE>.lza-prod` / `.production` / a bare `trust/.env.<CODE>` → `.prod`, `.lza-stag` → `.stag`.
  Until renamed, `KIT=<CODE>` finds the old name (`env_mode.mk`'s `kit_file`) and prints the rename; a target run
  without `KIT=` (`register-trusts`, `sync-trust-kits`) skips it and lists it. Move the file (`mv`), never copy it:
  two names for one kit stop make. A site renames only once it will not roll back past this release, whose
  predecessors know only the old names.

On GitHub, add `TF_HUB` to `aws-stag` / `aws-prod` before the merge. Delete `TF_PROD`, `LOCAL_TRUST_PUBLIC_IPS`,
`K8S_TRUST_PUBLIC_IPS`, `LZA_ELB_ACCESS_LOGS_BUCKET` and any `RELEASE_WEB_ALIAS` from `aws-stag` once this is on `develop`, but from `aws-prod`
only once the release containing it reaches `main`: `main`'s apply and drift workflows read them until then.

#### AWS profile aliases

The Makefile guards refuse to apply unless `AWS_PROFILE` matches the expected profile for the chosen environment: `prod` for `HUB=prod`, `stag` for `HUB=stag` — add these aliases to `~/.aws/config` so commands like `AWS_PROFILE=stag make plan HUB=stag` work without thinking about account numbers:

```ini
[profile prod]
sso_session = FLIP
sso_account_id = <prod-sso-account-id>
sso_role_name = <sso-role-name>
region = <aws-region>
output = json

[profile stag]
sso_session = FLIP
sso_account_id = <stag-sso-account-id>
sso_role_name = <sso-role-name>
region = <aws-region>
output = json

```

Replace each `<…>` with the matching value from the FLIP AWS account directory (kept out of the public repo).

If your local profile names differ, override the defaults via `PROD_AWS_PROFILE` or `STAG_AWS_PROFILE` (in your env file or on the make command line).

FLIP uses no dev AWS account. Development runs entirely locally (Keycloak, the console email backend and a RustFS object store), so the dev-account Terraform root was removed and the account retired (FLIP#1371).

### Deploying onto an LZA estate

> [!IMPORTANT]
> **This estate is applied by CI, not from a laptop.** `terraform_plan.yml` plans LZA staging on every PR
> into `main` or `develop` touching `deploy/aws/**`, `terraform_apply.yml` applies `HUB=stag`
> on push to `develop` and `HUB=prod` on push to `main`, and `terraform_drift.yml` plans nightly — all
> through OIDC, with no long-lived keys. See
> [Repointing CI at the LZA accounts](#repointing-ci-at-the-lza-accounts) for how an environment is pointed
> at an account, and [Terraform CI](#terraform-ci-plan-on-pr-apply-on-merge) for the pipeline itself.
>
> **Both estates are on LZA.** `aws-stag` carries `TF_HUB=stag` and `aws-prod` carries `TF_HUB=prod`
> (repointed 2026-10-06, [FLIP#1199](https://github.com/londonaicentre/FLIP/issues/1199)), so a merge to
> `develop` applies to the LZA staging account and a merge to `main` applies to LZA production.
>
> A laptop `make init` / `make plan` / `make apply HUB=prod` is therefore **break-glass**, run only under the
> conditions in [Break-glass](#break-glass); it is reverted by the next CI run and shows up as drift in between.
> What the account must provide and how to bring one up is operator procedure, in
> [Deploy the Central Hub on AWS (LZA)](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html);
> this section is how the stack is built.

This Terraform root deploys onto an AWS estate running the
[Landing Zone Accelerator](https://aws.amazon.com/solutions/implementations/landing-zone-accelerator-on-aws/)
([FLIP#749](https://github.com/londonaicentre/FLIP/issues/749)), where the network, guardrails and edge are owned
by the accelerator pipeline rather than by FLIP. The self-contained single-account mode, in which FLIP built its
own VPC and in-account edge, is no longer supported and was removed in FLIP#1479. The AI Centre's own targets are
the **FLIPProduction** workload account in `eu-west-2` (the `prod` profile alias) and a staging workload
account reached as `stag`.

`HUB` selects the estate:

| | `HUB=prod` | `HUB=stag` |
| --- | --- | --- |
| Env file / kit suffix | `.env.prod` / `trust/.env.<CODE>.prod` | `.env.stag` / `trust/.env.<CODE>.stag` |
| Profile guard | `prod` (`PROD_AWS_PROFILE`) | `stag` (`STAG_AWS_PROFILE`) |
| `TF_VAR_environment` | `prod` — RDS final snapshot on | `stag` — no final snapshot |
| `deploy-centralhub` git ref | `origin/main` | `origin/develop` |
| `LZA_VPC_NAME` | optional (defaults to the prod template name) | **required** in the env file — there is no defaultable staging VPC name, so the Makefile refuses to run without it rather than letting the lookup fail opaquely |
| `MANAGE_DNS` | **required**, `true` or `false` (`false` while the account has no Route 53 zone) | the same |

Everything below reads naturally for either value; where it says `HUB=prod`, staging substitutes `HUB=stag` and
its own account-scoped values (state bucket, `flip-lza-stag-*` bucket namespace, pull-through registry URL); the raw
`TF_VAR_` exports in the env file (listed in the operator manual) are estate-wide values shared by both (one ingress
VPC, one LogArchive bucket), except the two edge ones, which stay empty until a staging edge exists. Each
LZA environment is its **own workload account** — never co-tenant two environments in one account: the stack's
resource names (`flip-cluster`, `flip-api`, `flip-database-proxy`, the `/flip/networking/*` handoff params) are
fixed per account by design.

**Profile and permissions boundary.** The `prod` / `stag` profile is a short local alias for the workload account's `FLIPAdminAccess` permission set. `TF_VAR_iam_permissions_boundary_name` defaults to **`AICentre-WorkloadRoleBoundary`**, the platform's boundary ([londonaicentre/lza#51](https://github.com/londonaicentre/lza/pull/51)), which the accelerator deploys to every workload account. An LZA SCP denies creating a role, or attaching or writing a policy onto one, unless the role carries it, so no other value works there. An env file that sets the variable itself wins: `?=` only supplies the default ([FLIP#1280](https://github.com/londonaicentre/FLIP/issues/1280)).

**Platform-managed vs FLIP-managed.** The account's network is owned by the accelerator pipeline
([londonaicentre/lza](https://github.com/londonaicentre/lza)) and VPC-layer creation is SCP-denied in-account, so
Terraform:

- **creates none of**: the VPC, subnets, NAT/IGW/EIPs, VPC endpoints (interface endpoints are centralised in the
  Network account; S3+DynamoDB gateway endpoints are platform-provided) or DHCP options;
- **discovers instead**: the `AWSAccelerator-eu-west-2-prod` VPC and its subnets by Name tag (`network_lza.tf`;
  override the name via `LZA_VPC_NAME`). Subnet lookups match ALL `-app-*` / `-data-*` hits, so subnets the platform
  team adds later — as the second AZ's were — appear on the next plan with no code change;
- **places by connectivity need**: RDS instances go to the isolated **data** subnets (local routes only — nothing
  there can reach TGW/endpoints, and RDS doesn't need to); ECS tasks, the internal NLB, the RDS Proxy, EFS mount
  targets and the EC2 hosts go to the TGW-routed **app** subnets (they need the central endpoints / image pulls);
- **has no in-account edge**: no IGW and VPC Block Public Access make an internet-facing load balancer impossible,
  and the `GRCLOUDFRONTVPCORIGIN` SCP denies CloudFront VPC origins by design (a VPC origin would dial a load
  balancer inside the VPC, bypassing the TGW + central firewall). Ingress rides the networking account's two-tier
  edge instead (proven end-to-end in FLIP#829/PR#830 and now serving the real stack): the edge CloudFront serves
  the UI bucket via cross-account OAC and relays `/api/*` to the internal NLB's `:443` web listener, and the edge
  NLB forwards FL traffic over TGW to the same internal NLB's `:8002` listener (`fl_ingress_lza.tf`; static
  per-subnet IPs the edge registers once as targets for BOTH legs — no target-sync Lambda). Against the ALB the
  self-contained mode used, there is no `/api`-only path filter or default 404 at the load balancer (CloudFront's
  behaviours and WAF are the only L7 gate), no load-balancer-injected `X-Forwarded-*` headers (flip-api reads
  none), and an NLB idle timeout of 350s rather than 60s. The organisation baseline (Control Tower org trail,
  GuardDuty, Security Hub and Config) stands in for the old security-group drift monitor.

Everything else (ECS Fargate, RDS + Proxy, Cognito, S3 + CMK, Secrets Manager, SES, EFS, Cloud Map) is
FLIP-managed. A few resources only the self-contained mode used still stand, unused: the ALB security group and its
`flip-api` ingress rule, and the in-account OAC, `spa_rewrite` function and CloudFront policies — left for a
separate cleanup.

![Central Hub on an LZA estate — request and FL paths](docs/central-hub-aws-lza-network.png "Central Hub on an LZA estate — request and FL paths")

![Central Hub on an LZA estate — data and platform services](docs/central-hub-aws-lza-data.png "Central Hub on an LZA estate — data and platform services")

The two pictures are rendered from [`architecture/central_hub.py`](architecture/central_hub.py) (see
[Architecture](#architecture)). The networking account's edge and the Transit Gateway are drawn from the handoff
contract, not from Terraform in this repository.

**Edge wiring is two-phase — by construction, not configuration.** The networking account's edge stack
([aicentre-lza-iac](https://github.com/londonaicentre/aicentre-lza-iac)) is built *from* this stack's outputs: the
first workload `apply` publishes the `/flip/networking/*` SSM handoff params (NLB private IPs, FL port, web port,
NLB DNS name) that the edge NLB and relay consume, so the workload account necessarily applies before the edge
distribution exists. On that first apply `TF_VAR_lza_web_edge_domain` and `TF_VAR_lza_web_edge_distribution_arn`
are still empty: the UI-bucket policy then grants no principal (fail-closed — the edge simply cannot read the
bucket yet) and `local.ui_origin` is a placeholder. Once the edge stack is up, set both values in `.env.prod`
(`ALB_SUBDOMAIN`, the only name the API answers on, and the distribution's ARN) and re-apply to grant the cross-account OAC read and point
bucket CORS + Cognito URLs at the edge domain. This ordering is why the two variables deliberately carry no
"required-when-LZA" validation — it would hard-fail the legitimate first apply. The operator side of
the handoff is in the manual's [Two-phase edge handoff](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html#two-phase-edge-handoff).

**Bringing up an account.** The per-account prerequisites (the GHCR pull-through credential and cache rules, the
operator profile), the `.env.prod` / `.env.stag` keys and the zone-less first bring-up (`MANAGE_DNS=false`)
are operator procedure:
[Deploy the Central Hub on AWS (LZA) → Preparing a workload account](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html#deploy-central-hub-aws-lza-account).
Maintainer notes the manual leaves out:

- The state bucket (`flip-terraform-state-lza`, or `-lza-stag`) is declared by `aicentre-lza-iac`'s instantiation of
  [`modules/terraform_ci_bootstrap`](modules/terraform_ci_bootstrap/README.md), together with the CI roles and the
  permissions boundary: versioned, public access blocked, a TLS-only bucket policy and a bounded version history;
  SSE-S3 by default, and on LZA production SSE-KMS under the AWS-managed `aws/s3` key (no CMK).
- The execution role's `ecr:BatchImportUpstreamImage`/`ecr:CreateRepository` grant for first-pull imports IS
  Terraform-managed (`iam_ecs.tf`, LZA-gated); only the cache rules and their secret are out-of-band.
- `FLIP_DEMO_BUCKET_NAME` (and, once the demo's distribution exists, `LZA_WEB_DEMO_DISTRIBUTION_ARN`) belong in
  an environment's env file where it serves the public demo (see
  [Public demo](#public-demo-its-own-host-flip1746-flip2012)); `DEMO_SITE_URL` is the demo host the CI publish
  reads back from. `setup-github-environments.sh` copies them to the GitHub environment.
- The log buckets default to subdomain-derived names (`flip-access-logs-`/`flip-cf-logs-<ALB_SUBDOMAIN>`), and
  `ALB_SUBDOMAIN` keeps its post-cutover value on LZA, so `ACCESS_LOGS_BUCKET_NAME` is overridden into the
  `flip-lza-*` namespace — bucket names are global.
- With `MANAGE_DNS=false` the zone lookup, every Route 53 record and both DNS-validated ACM certs are skipped. The
  workload CloudFront is gated off on LZA anyway, so `terraform output CloudfrontDistributionDomain` is null there by
  design. The zone stays in the networking account, so `MANAGE_DNS` stays `false`.
- The internal NLB's web listener is TLS, on the certificate `aicentre-lza-iac` issues into the account for
  `ALB_SUBDOMAIN` (`fl_ingress_lza.tf`, FLIP#1797); the plan fails until it is ISSUED. The relay passes TLS through,
  so the environment's edge origin must be https-only (`origin_tls`, aicentre-lza-iac#99). The edge checks the
  certificate against the host it forwards, so `/api/*` answers on `ALB_SUBDOMAIN` only, never on the
  distribution's `*.cloudfront.net` name.
- Secrets (`AES_KEY_BASE64`, `ADMIN_USER_PASSWORD`, …) were minted fresh for the account
  during the WP3 bring-up and later replaced by the carried-over legacy **values** in the WP4 data migration (so
  existing trust kits and encrypted data stayed valid) — never reuse the legacy Secrets Manager secret itself.

**The FL port separates the environments.** Both `fl.app.flip` and `fl.stag.flip` resolve to the *same* edge
NLB — one address, two listeners — so the port in the trust kit is the only thing separating them: `:8003` is
staging, `:8002` is **production**. A staging trust on a kit carrying `:8002` joins the production FL net, and it
does so silently, by succeeding.

Staging's FL server still listens on `:8002`, so `FL_SERVER_PORT` stays 8002 in `.env.stag` and the port trusts
dial is set separately (FLIP#1365):

- **FLARE:** `connect_to.port: 8003` in `fl-services/nvflare/provision/net-1_project_stag.yml`, minted into each
  kit's `fed_client.json`.
- **Everything else on the trust side:** `FL_EDGE_PORT=8003` in `.env.stag`, which `sync-trust-kit` copies
  into each kit (and refuses to default for a staging kit). It drives the Flower `--superlink`, the Kubernetes
  egress rule, the Helm Flower superlink and, since FLIP#2051, the FLARE client's port too (fl-client-init rewrites
  `fed_client.json`, Helm `flClient.nvflare.serverPort`). Unset, the Flower and Helm readers fall back to
  `FL_SERVER_PORT`, while the Compose FLARE client keeps the port minted into its kit's `fed_client.json`.
  The same value is the optional Terraform input `fl_edge_port` (`TF_VAR_fl_edge_port`, exported only when
  `FL_EDGE_PORT` is set), which reaches nothing but flip-api's task env, for the kits downloaded from the UI
  (FLIP#1852). CI reads it from the optional `FL_EDGE_PORT` variable on the GitHub environment, so set that to
  `8003` on the staging environment.

Production's edge listens on `:443` as well as `:8002` (FLIP#2051), for trusts whose firewall passes TLS only on 443.
Set `FL_EDGE_PORT=443` in `.env.prod` and on the production GitHub environment, and every kit dials 443: for
FLARE, the trust's fl-client-init writes the port into the kit's `fed_client.json`. A trust that must stay on
8002 (a site-to-site VPN, whose edge listens on 8002 alone, or a firewall such as a TRE's that lets the FL
connection out directly on 8002 only) sets `FL_EDGE_PORT_OVERRIDE=8002` in its own kit file,
which hub tooling never overwrites. The edge admits only listed addresses on each port, so add a trust's address to
the 443 listener before its kit dials it.

**Fresh-account trap: create a Secrets Manager secret before the first `plan`.** On a never-used account `make plan`
fails at the very end with `Error: reading KMS Alias (alias/aws/secretsmanager): empty result`
(`data.aws_kms_alias.secretsmanager`, `rds_proxy.tf`) even though the plan computed cleanly: AWS creates that
managed key lazily, the first time the account uses Secrets Manager. Creating the ECR pull-through credential first
fixes it; the procedure is in the manual's
[Preparing a workload account](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html#deploy-central-hub-aws-lza-account). (Verified on the FLIPStaging bring-up,
2026-09-01.)

**Attaching the real domain to the edge** is platform-side work in the networking account; the outline is in the
manual's [Attaching the real domain](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html#attaching-the-real-domain), and the concrete cutover runbook stays in
the private platform repos.

**State of the LZA path** (tracked on #749 and, for the CI legs, [#1199](https://github.com/londonaicentre/FLIP/issues/1199)):

- **LZA staging is CI-applied** (since 2026-10-05). `aws-stag` carries `TF_HUB=stag` and the LZA staging
  plan/apply/drift roles, so PR plans, `develop` applies and the nightly drift run all target the LZA staging
  account, with both apply guards intact (`resolve-image-tags.sh` sha pinning and the
  `check-fl-plan-impact.sh` FL-quiesce hold). `TF_STAG_DISABLED` was deleted at the repoint.
- **LZA production is CI-applied** (repointed 2026-10-06). `aws-prod` carries `TF_HUB=prod` and the LZA
  production plan/apply/drift roles, so a merge to `main` applies to the LZA production account and the
  nightly `main` drift leg plans LZA prod. The legacy production account was closed the same day (legacy
  staging on 2026-09-28). How an environment is pointed at an account is in
  [Repointing CI at the LZA accounts](#repointing-ci-at-the-lza-accounts).
- **No LZA-production plan on release PRs.** `terraform_plan.yml` is staging-only by construction, so a PR
  into `main` gets a staging diff, not a production one; the nightly `main` drift run is the only production
  plan anyone reads.
- **Multi-AZ has landed platform-side** (verified against the live account 2026-08-24): both AZs carry an
  `-app-*`, a `-data-*` and a `-tgw-*` subnet, which clears the earlier single-AZ constraints — the live
  `flip-db-subnet-group` spans both AZs, and the TGW attachment now rides `tgw-a` **and** `tgw-b`, so traffic
  originating in the `-b` subnets no longer blackholes (the condition reported on PR#830). No FLIP-side change
  was needed: the subnet lookups glob every matching Name tag, so the second AZ arrived on an ordinary plan.
- **FL ingress is wired.** `fl_ingress_lza.tf` creates the internal NLB (static per-subnet IPs, so the edge can
  register them once as targets), its target group fronting `fl-server-net-1`, and the `/flip/networking/*` SSM
  handoff the networking account consumes. The full chain — internet → edge NLB → TGW → central firewall →
  internal NLB → ECS — was proven with dummy services first (FLIP#829 / PR#830).
- **Not yet exercised on LZA:** `full-deploy`, `make status`/`check_status.py`, `update_env.py` and `make destroy`.
  The tested path is the `init`/`plan`/`apply` loop (+ `deploy-centralhub`/`deploy-ui`).

### Terraform module layout

```
deploy/aws/
├── main.tf                     # RDS, Secrets, target groups, the Central Hub bastion
├── network_lza.tf              # Discovers the accelerator-provisioned VPC and its app/data subnets
├── fl_ingress_lza.tf           # Internal NLB (web + FL listeners), its SG and the /flip/networking/* handoff
├── services.tf                 # Cognito (delegated to modules/cognito), S3 buckets, IAM bindings; SES wires to modules/ses from main.tf
├── ecs.tf                      # ECS cluster + Fargate capacity providers
├── ecs_services.tf             # ECS Fargate services: flip-api, fl-api-net-1, fl-server-net-1
├── ecs_tasks.tf                # ECS task definitions for the Central Hub services
├── ecs_efs_provision.tf        # Bootstrapping job that seeds the EFS volumes
├── ecs_sg.tf                   # ECS task security groups (per-service)
├── efs.tf                      # EFS file systems + access points for shared FL workspace volumes
├── iam_ecs.tf                  # IAM execution + task roles for ECS Fargate tasks
├── parameter_store.tf          # SSM Parameter Store entries consumed by ECS tasks (bucket URIs, internal URL, etc.)
├── service_discovery.tf        # Cloud Map private DNS namespace (flip.local) for ECS task-to-task resolution
├── locals.tf                   # Shared locals
├── cloudfront.tf               # flip-ui bucket and its cross-account OAC read for the edge distribution
├── certificate.tf              # ACM certificate for the web listener where this account keeps the zone (MANAGE_DNS=true)
├── rds_proxy.tf                # RDS Proxy + IAM DB auth
├── kms.tf                      # FLIP application KMS key (S3 SSE-KMS, Secrets Manager); the FL root signing key per net (used on NVFLARE)
├── ecr.tf                      # Lifecycle policy for the ECR pull-through cache repositories
├── s3_logging.tf               # S3 server-access-log bucket for every FLIP application bucket
├── data.tf                     # Shared data sources
├── backend.tf                  # S3 backend with S3 native locking
├── variables.tf                # Terraform variables
├── modules/
│   ├── cognito/                # shared: pool, domain, client, seed users
│   ├── ses/                    # prod/stag only: sender identity, transactional templates
│   ├── secgroup/               # shared: security-group wrapper
│   ├── flip_s3_bucket/         # shared: opinionated FLIP application S3 bucket
│   └── terraform_ci_bootstrap/ # CI plan/apply roles, permissions boundary, state bucket (not applied by this root)
```

The Central Hub application services (`flip-api`, `fl-api-net-1`, `fl-server-net-1`) run on **ECS
Fargate**. `aws_instance.ec2_instance` is an intentional minimum-viable SSM bastion for ad-hoc
PostgreSQL and network diagnostics: it runs no application containers, has no inbound security-group
rules, and carries only the SSM managed IAM policy. The internal NLB's web and FL-server listeners
forward to ECS Fargate `target_type=ip` target groups
(`aws_lb_target_group.ecs_flip_api`, `aws_lb_target_group.ecs_fl_server_tcp`).

The Cognito and SES resources used to live at the root of the prod/stag stack. `services.tf` and `main.tf` ship `moved` blocks that re-anchor the old root addresses onto the new `module.cognito.*` / `module.ses.*` paths, so any state still on the old layout self-heals on the next plan — no manual `terraform state mv` needed.

### Destroy Infrastructure

The destroy process preserves critical resources (Cognito, Secrets, S3) while safely removing infrastructure:

```bash
make destroy HUB=<stag|prod>
```

**What gets destroyed:**

- Central Hub SSM bastion instance
- ECS Fargate cluster, services, task definitions, and EFS file systems
- The internal Network Load Balancer (NLB)
- Cloud Map private DNS namespace
- RDS database (in `stag` only — `prod` is protected, see [RDS lifecycle](#rds-lifecycle-stag-vs-prod))
- Security groups (the VPC and subnets are the platform's)
- IAM roles and policies (EC2 + ECS execution/task roles)
- SSM Parameter Store entries

**What gets preserved:**

- Cognito User Pool and users (authentication data)
- Secrets Manager secret (FLIP_API configuration)
- S3 buckets — both the application buckets and the AI Centre bucket (see [FLIP application S3 buckets](#flip-application-s3-buckets))

#### RDS lifecycle (stag vs prod)

The RDS instance behaves differently per environment, driven by `TF_VAR_environment`:

| Setting                            | `stag` (`HUB=stag`) | `prod` (`HUB=prod`)            |
| ------------------------------------ | ------------------ | ----------------------------------- |
| `skip_final_snapshot`              | `true`           | `false`                           |
| `deletion_protection`              | `true`           | `true`                            |
| `final_snapshot_identifier_prefix` | `flip-database-final` | `flip-database-final`        |

In both environments, `terraform destroy` (or `make destroy`) refuses to delete the RDS instance until deletion protection is removed manually (Security Hub RDS.8, FLIP#1796). In production a final snapshot named `flip-database-final-<suffix>` is then taken before deletion; staging skips it, so a torn-down tree needs no snapshot cleanup.

### Status Checking

The deployment includes a comprehensive Python-based status checker:

```bash
make status HUB=<stag|prod>
```

This validates:

- ✅ Terraform state and outputs
- ✅ VPC, subnets, and security group configurations
- ✅ The SSM bastion's health
- ✅ RDS database connectivity
- ✅ Secrets Manager access
- ✅ S3 bucket accessibility
- ✅ Cognito User Pool configuration
- ✅ ECS services on Fargate
- ✅ HTTP endpoint availability
- ✅ SSH connectivity
- ✅ CloudWatch Logs configuration

The hub checks only itself; a trust is checked from its own node (`make -C trust selftest-node`, or
`make -C trust/deploy/helm status` on Kubernetes).

> **Upgrading a trust deployed before the XNAT port split (FLIP#993) — every existing trust must
> act:** `XNAT_PORT` used to mean both the DICOM receiver and the web UI. It now means the DICOM
> receiver only, and the web UI has its own `XNAT_WEB_PORT`. The two must differ on **every** kit,
> not only where a real PACS is configured (the receiver is host-published for a real PACS, FLIP#1142). A kit
> file that sets only `XNAT_PORT` resolves them to the same number — `XNAT_WEB_PORT` defaults to
> `XNAT_PORT` — so the next `make up-trust` / `up-trust-ec2` / `upgrade-trust` on that kit is
> **refused** by the collision guard, which names both values and the kit file to edit (the
> upgrade refuses before it changes anything). The refusal is the intended
> upgrade path: deriving the web port from `XNAT_PORT` routes a pre-split kit into a loud
> instruction instead of silently moving its web UI to a number nothing else expects. Add
> `XNAT_WEB_PORT` to that trust's kit file before the next deploy (the shipped dev allocation is
> 8104 DICOM / 8105 web for the first trust, 8106/8107 for the second).

## Checkov Security Lint

CI goes red on PRs that regress this tree's security posture (FLIP#1052 + the FLIP#1058 triage): the
`Checkov Security Lint` job in `validate_terraform.yml` runs a curated checkov check list statically over
`deploy/aws/**` — no credentials, no `terraform init`, no plan. Two families are promoted:

- **IAM policy content** — wildcard `Resource`/`Action` on restrictable data-access actions plus the
  data-exfiltration / privilege-escalation / permissions-management shapes, on both policy syntaxes
  (`data "aws_iam_policy_document"` blocks and `jsonencode()` policies). Checkov knows which AWS actions
  support no resource-level scoping (`ssmmessages:*`, `ec2:Describe*`, …), so those deliberate
  `resources = ["*"]` statements pass without suppression.
- **Infrastructure posture** (promoted per the FLIP#1058 triage) — IMDSv2-only EC2 instances, registry-module
  version pinning, HSTS on CloudFront response-header policies, the WAF Log4j managed rule, SSM parameter and
  KMS key-policy posture. Every existing instance is either fixed or carries an inline suppression with its
  rationale; classes deliberately *not* promoted are recorded in the script.

```bash
make checkov-lint                          # here or from the repo root; no env file needed
make lint                                  # here: terraform fmt, tflint and checkov together
bash scripts/checkov_lint.sh               # or directly, from this directory
```

Deliberate breadth or posture is acknowledged **in-code with a rationale**, never by weakening the check list
globally — add inside the flagged resource/data block:

```hcl
data "aws_iam_policy_document" "example" {
  # checkov:skip=CKV_AWS_356:<why this breadth is deliberate — e.g. dedicated single-purpose bucket>
  statement {
    ...
  }
}
```

The check list and invocation live in [`scripts/checkov_lint.sh`](scripts/checkov_lint.sh). The script
first asserts checkov still fails the deliberately broad canary fixture
(`scripts/tests/checkov_canary/`) before scanning the real tree, so a broken install or an ineffective
check list fails loudly instead of passing vacuously. The script's own guards — the version-pin
assertion, the unknown-check-ID validation, the mandatory skip rationale and the canary must-fail — are
regression-tested by a black-box harness (`scripts/tests/test_checkov_lint.sh`, `checkov` stubbed on
PATH, no install or network) that CI runs in the same `Deploy script tests` job as the `add_fl_kits.sh`
harness; it also runs standalone with plain `bash`. Known limitation: the IAM checks only catch a
**literal** `"*"` — an interpolated bucket-root grant (`"${aws_s3_bucket.x.arn}/*"` on `s3:GetObject`) still
needs human review.

## TFLint

`terraform validate` checks syntax and schema; tflint catches what it accepts — a variable nothing reads, a
module with no provider version constraint, an AWS argument value the API would reject at apply time. CI runs it
in the `TFLint` job of `validate_terraform.yml`; the configuration is [`.tflint.hcl`](.tflint.hcl) (the bundled
`terraform` ruleset with the recommended preset, plus the pinned AWS ruleset).

```bash
make tflint-lint                           # here or from the repo root; no env file needed
bash scripts/tflint_lint.sh                # or directly, from this directory
```

It needs tflint at the version pinned in [`scripts/tflint_lint.sh`](scripts/tflint_lint.sh) (GitHub release
binaries; Homebrew no longer packages it) and downloads the AWS ruleset plugin on first run (`GITHUB_TOKEN`
lifts the anonymous rate limit). Every directory holding `.tf` files — both roots, `ci/` and each module — is
linted on its own. A deliberate exception is acknowledged in-code with `# tflint-ignore: <rule_name> # <why>` on
the line above the flagged block, never by disabling the rule (any separator other than that second `#`, such as
`-- why`, makes tflint ignore the annotation). Like the checkov lint, the script
first asserts tflint still flags a canary fixture (`scripts/tests/tflint_canary/`), and its guards are
regression-tested by `scripts/tests/test_tflint_lint.sh` (tflint stubbed) in the `Deploy script tests` job.

## Hybrid Deployment: Adding an On-Premises Trust

To connect a local (on-premises) Trust host to the AWS Central Hub, the trust operator provisions their own host
and starts the stack:

```bash
# On the trust host (trust operator) — provision, then start the stack
# (sudo: the provisioned login user is deliberately not in the docker group)
cd deploy/aws
read -rsp 'Sudo password: ' ANSIBLE_BECOME_PASS; echo; export ANSIBLE_BECOME_PASS   # bash
# fish: set -x ANSIBLE_BECOME_PASS (read -s -P 'Sudo password: ')
make provision-local-trust KIT=<CODE> HUB=<stag|prod>
cd ../.. && sudo -E env HUB=<stag|prod> make -C trust up-trust KIT=<CODE>
```

Nothing opens in this account per trust: FL clients reach the FL server through the networking account's edge NLB
(see [Deploying onto an LZA estate](#deploying-onto-an-lza-estate)), and any source restriction there is the
platform team's. Verify the trust can poll the hub (check trust-api logs for successful task polling).

Full details are in the [on-prem playbook README](../../trust/deploy/ansible/README.md).

## Terraform CI: plan on PR, apply on merge

Terraform runs in GitHub Actions as well as from a laptop (FLIP#962). Three
workflows, all authenticating through OIDC — there are no long-lived AWS keys in
GitHub:

| Workflow | Trigger | Role | What it does |
| --- | --- | --- | --- |
| `terraform_plan.yml` | PR touching `deploy/aws/**` | plan (read-only) | Posts the staging plan as a PR comment, and runs the FL/LZA-ingress advisory (advisory-only — exits 0 on every readable plan, and `continue-on-error` keeps an unreadable one from failing the check) |
| `terraform_apply.yml` | Every push to `develop` / `main` | apply, then UI-publish | Applies to staging / production, then publishes flip-ui from the same commit ([flip-ui on S3 + CloudFront](#flip-ui-on-s3--cloudfront)) |
| `terraform_drift.yml` | Nightly 03:00 UTC | plan (read-only) | Raises one issue per environment when reality has drifted |

The drift workflow runs **twice**, and which environment a run checks is decided
by the ref it was loaded from. GitHub only fires a `schedule` from the default
branch, so the nightly run is a `develop` run and checks staging; it then
dispatches `terraform_drift.yml --ref main`, and that second run checks
production. Two things fall out of doing it that way rather than running both
legs in one matrix: `aws-prod` stays restricted to `main` (see below), and the
production plan compares **main's** HCL against production's state instead of
reporting every unreleased develop change as drift.

`validate_terraform.yml` still runs `fmt`/`validate` with `-backend=false` on every
change; it catches HCL errors without credentials and is the fast gate.

### Where the CI identity comes from

The plan and apply roles, the optional UI-publish role, the
`AICentre-FLIPTerraformBoundary` permissions boundary and the Terraform state
bucket are declared by
[`modules/terraform_ci_bootstrap`](modules/terraform_ci_bootstrap/README.md). This
root never manages them — the pipeline must not set its own ceiling, and an apply
that broke its own roles would lock CI out of the apply that fixes them.

The module lives in this public repository, rather than in a platform repository,
so that what FLIP's CI may do is public knowledge: anyone deploying FLIP can read
exactly which AWS services, roles and data its plan and apply roles reach, and
instantiate the same least-privilege set in their own account.

- **AI Centre's LZA accounts**: the platform repository, `aicentre-lza-iac`,
  instantiates the module per account, pinned to a FLIP commit SHA, through its
  own reviewed pipeline, with the platform's own permissions boundary
  (`create_permissions_boundary = false`, `AICentre-WorkloadRoleBoundary`). It
  also owns each account's GitHub OIDC provider. A FLIP change to the module
  therefore reaches AWS only when that repository bumps the pinned SHA; a change
  the FLIP root depends on (a new entry in `managed_role_names` or
  `apply_service_prefixes`, say) has to land there first.
- **Your own account**: [`ci/`](ci/README.md) wraps the same module for a laptop
  apply, with local state first and then `make migrate-state` into the bucket it
  created.

### Where the values come from

The Makefile is the only definition of how env values map onto Terraform inputs,
and CI does not duplicate it. Each workflow:

1. composes the hub's env file from GitHub environment secrets and variables
   (`scripts/compose-ci-env.sh`) — `.env.stag` or `.env.prod`, selected by the
   `TF_HUB` variable,
2. writes `~/.ssh/host-aws.pub` from SSM (see below),
3. runs `make print-tf-env >> "$GITHUB_ENV"` to hand the resolved `TF_VAR_*` to
   Terraform.

**The contract this creates: changing an environment value now means changing it
in two places** — the operator's `.env.<hub>` file *and* the matching GitHub
environment. There is no automatic link between them. What catches a slip:

- `compose-ci-env.sh` fails the build naming every missing key, rather than
  letting Terraform plan a destructive diff from an empty string;
- `scripts/tests/test_compose_ci_env.sh` cross-checks the key manifest against
  the Makefile's `export TF_VAR_…` lines *and* against all three workflows, so
  adding a Terraform input without wiring it through fails in the PR;
- `tests/test_ci_env_target.py` runs the compose script for each `HUB` and compares the env file it names, and the profile it exports, against what
  `deploy/env_mode.mk` and the Makefile's account guard derive for the same inputs —
  so the two cannot drift apart silently;
- a value that has merely drifted (not gone missing) shows up as an unexpected
  plan diff — compare against a laptop `make plan HUB=stag` on the same
  commit when a CI plan looks wrong, with the image tags resolved as CI does
  (see "Plan and drift resolve the tags too" below).

### GitHub environments

Two environments hold the inputs. Do **not** reuse the existing `flip`
environment — it carries *test* values for `AES_KEY_BASE64`, `POSTGRES_PASSWORD`
and `SES_VERIFIED_EMAIL` for the unit-test workflows, and feeding those into a
plan or apply would be a genuine incident.

| Environment | Deployment branch policy | Used by |
| --- | --- | --- |
| `aws-stag` | none (PRs must be able to plan) | plan, apply-to-stag, stag drift |
| `aws-prod` | `main` only | apply-to-prod, prod drift |

**`aws-prod` admits `main` and nothing else, and that is load-bearing.** A GitHub
environment's secrets are readable by *any* workflow that declares the environment
and runs on an admitted branch — before it makes a single AWS call, so the OIDC
trust policies do not constrain it. Admitting the default branch, as an earlier
revision of this did so the scheduled drift job could reach the prod plan role,
would have collapsed "merged to `main`" into "merged to `develop`" for the
production secrets. The drift job reaches them by being dispatched onto `main`
instead.

Each holds `TF_PLAN_ROLE_ARN` and `TF_APPLY_ROLE_ARN` (the roles described in
[Where the CI identity comes from](#where-the-ci-identity-comes-from) above, read from IAM by
`scripts/setup-github-environments.sh`),
the hub variable `TF_HUB`, and the Terraform inputs. Stored as environment
*secrets*: `ADMIN_USER_PASSWORD`, `AES_KEY_BASE64`, `FL_API_KEY`. Everything else is a variable, including
`POSTGRES_DB` / `POSTGRES_USER` — they are configuration rather than credentials
and are rendered in the clear into the public plan comment either way
(`variables.tf` explains the decision). The authoritative lists are
`REQUIRED_KEYS` / `OPTIONAL_KEYS` in `scripts/compose-ci-env.sh`, the LZA lists
included.

**`TF_HUB` is the variable that changes what a run *is***: the `HUB` value
(`stag` | `prod`) that selects the env file, the environment class and the
`AWS_PROFILE` the Makefile's guard expects. It is required: there is no fallback,
so an unset `TF_HUB` fails the run instead of composing some default estate.
Nothing else in a workflow names an account: the account identity is the
`TF_*_ROLE_ARN` values and this one, which is why moving an estate to another AWS
account is a value change rather than a workflow edit. Ordering: "Repointing CI at
the LZA accounts" below.

`AWS_PROFILE` is deliberately *not* stored: it is derived from `TF_HUB` (the
profile the Makefile's account guard demands), so a mis-set variable cannot point
a stag run at the prod account. `tests/test_ci_env_target.py` runs the derivation
against the Makefile's own guard for both hubs.

**Know what this exposes — this is a recorded decision, not an oversight.** The
plan job declares `environment: aws-stag`, because that is the only way a workflow
can read environment secrets, and the plan needs real values to be truthful. It
runs on the pull request's own code. So **anyone with write access to this
repository can read the staging secrets** (`AES_KEY_BASE64`,
`FL_API_KEY`, `ADMIN_USER_PASSWORD`) by adding a step that prints them.
GitHub masks registered secrets in logs, but base64 or splitting the string
defeats masking trivially — do not count on it.

It is wider than those secrets, and worth stating exactly. The same job holds a
one-hour `ReadOnlyAccess` session over the whole staging account: the state file,
the Cognito user list, every CloudWatch log group, every ECS task definition and
its environment. It is also narrower than "everything": the KMS-encrypted buckets
(model files, FL participant kits, FL results) stay closed, because
`ReadOnlyAccess` carries no `kms:Decrypt` and the one grant the plan role has is
pinned by a `kms:ViaService` condition to Secrets Manager.

The same reasoning applies to **any** workflow, not only PR plans: a workflow file
merged to a branch an environment admits can name that environment and read its
secrets. That is why `aws-prod` admits `main` alone.

Fork PRs cannot: GitHub withholds both the OIDC token and environment secrets from
them, and the job skips outright on the same-repo guard.

Note the apply routing gives no protection here, because nothing is being applied —
the exposure is in the plan, before any merge.

Weighed and accepted on 2026-09-01: write access to this repository already implies
trust with staging, and the alternative costs a round trip on every infrastructure
PR. Dummy values were considered and rejected — they feed the Secrets Manager
version, the Cognito admin user and the task definitions, so wrong ones add four to
six spurious "must be replaced" lines to every plan, which trains reviewers to skim
the diff and would mask a real change to exactly those resources.

To revisit, gate the plan job on a maintainer-applied label — one line in
`terraform_plan.yml`:

```yaml
    if: >-
      github.event.pull_request.head.repo.full_name == github.repository
      && contains(github.event.pull_request.labels.*.name, 'terraform-plan')
```

### Never publish a plan file as an artifact

`tf-via-pr` defaults `upload-plan` to **true**, and a Terraform plan file is a
zip containing the full `tfstate` — `AES_KEY_BASE64`, `FL_API_KEY` and
`ADMIN_USER_PASSWORD` in plaintext. **This repository is public**, so an uploaded
plan is a public download of live credentials.

This happened. The first green CI plan (2026-09-01) left a 357 KB staging plan
artifact on the run, because omitting the input takes the insecure default. It
was deleted about an hour later and the staging secrets it contained were
rotated. Every `tf-via-pr` step now sets `upload-plan: false`, and
`scripts/tests/test_compose_ci_env.sh` fails the build if any step omits it.

`preserve-plan` is a *different* input and stays `true` in both workflows. It
keeps the plan file on the runner's disk, where the FL gate and the apply step read it
in `terraform_apply.yml` and the advisory reads it in `terraform_plan.yml`. That file
never leaves the job.

### Reading a red Terraform CI run

Two of these are not faults, and both now say so in the run's summary rather than
only in the log.

**FL quiescence approval.** A plan that would recreate FL services or delete EFS
waits in the `Wait for FL quiescence` job. Enable deployment mode, wait for
`GET /fl/quiesce` to report deployment mode ON and no BUSY net, then review and
approve the corresponding environment. The approval attests to quiescence; the
runner cannot check the authenticated endpoint. Disable deployment mode after the
apply completes. A changed FL plan after approval fails closed and needs a new run.

**"Production drift is not being checked."** The nightly run fires from the
default branch and dispatches itself with `--ref main` for the production leg.
GitHub resolves `--ref` against the workflow file *on that ref*, so until `main`
carries `terraform_drift.yml` the dispatch returns HTTP 422. That is a known
precondition, not a broken pipeline, so the job warns and passes instead of
failing — a permanently red nightly is how a real dispatch failure comes to be
ignored.

The step recognises that precondition from an **HTTP 404 alone** when probing for
the file on `main`. Any other outcome — a 401/403, a rate limit, a 5xx, a network
failure — fails the job rather than being read as "absent", because assuming
absence there would skip the production drift run silently and still report
green. Same fail-closed rule as `resolve-image-tags.sh`: one precise signal means
absent, everything else stops the run.

### Recovering an environment's true values

The operator `.env` files drift, and seeding GitHub from a stale one bakes that
drift into every future CI plan. `scripts/reconcile_ci_env.py` rebuilds the
Terraform inputs from what is actually deployed — live state, plus the things
state cannot answer (the running image tags, the live secret material):

```bash
python3 scripts/reconcile_ci_env.py --env prod --compare ../../.env.prod
python3 scripts/reconcile_ci_env.py --env stag --out /tmp/stag-tf-inputs.env
```

`--env` is required; `--profile` and `--bucket` default to the estate's (`prod` /
`flip-terraform-state-lza`, `stag` / `flip-terraform-state-lza-stag`).

Secret values are written to `--out` but never printed; the summary shows a
truncated SHA-256 so two copies can be compared without either being disclosed.
`--compare` reports drift against an existing file without writing anything.

**`--out` emits only the Terraform inputs, not a complete operator env file** —
the trust, XNAT, Orthanc and OMOP settings are not recoverable from AWS. It
refuses to overwrite an existing file for that reason, and its refusal message
counts the keys it would have written rather than quoting a figure that goes
stale in this README.

Run against staging this found a batch of differences from the checked-out
`.env.stag`, including a renamed UI bucket (`flipstag` → `flip-ui-stag`) that
plans as `must be replaced` against a `prevent_destroy` lifecycle rule, a stale
`FLARE_KIT_DATE`, and rotated service keys. Several
were not stale but **absent**, which is worse: the Makefile exports
`JOB_RESOURCE_SPEC_*` either
unconditionally or behind a `?=` default, so an absent key arrives at Terraform as
`""` or as the Makefile's own default and **does not** fall back to the
`variables.tf` one.

Do not trust a recovered value you have not seen a plan agree with.

Planning **staging** from a laptop needs staging's EC2 public key. The two
accounts hold different keypairs, the Terraform keypair reads the one path
`~/.ssh/host-aws.pub`, and `public_key` is ForceNew — so whichever account your
local file does not match plans a keypair replacement that ripples into the
bastion. CI is unaffected (each workflow writes the file from its own account's
`/flip/ci/host_aws_public_key`). To reproduce that locally without touching your
`~/.ssh`:

```bash
aws ssm get-parameter --name /flip/ci/host_aws_public_key --profile stag \
  --query Parameter.Value --output text > /tmp/stagkey/host-aws.pub
AWS_PROFILE=stag LOCK=false make plan HUB=stag \
  TF_VAR_flip_keypair=/tmp/stagkey/host-aws
```

### One-time setup

```bash
# 1. Nothing to publish by hand: /flip/ci/host_aws_public_key, the EC2 keypair
#    public key CI writes to ~/.ssh before planning, is declared in
#    parameter_store.tf and created by the main root's own apply. Where the
#    parameter already exists (an account seeded out of band, or a re-apply),
#    `overwrite = true` adopts it on the first apply, rewriting the bytes CI has
#    just read from it — a no-op.

# 2. The CI roles, the boundary and the state bucket come from
#    modules/terraform_ci_bootstrap; the OIDC provider from the account's own
#    baseline IaC. In an account of your own, apply ci/
#    (see ci/README.md); in AI Centre's LZA accounts the platform repository,
#    aicentre-lza-iac, applies it and there is nothing to run here.

# 3. Create and populate the two GitHub environments. Run --dry-run first.
#    Reads the secret-vs-variable split out of terraform_plan.yml, so it cannot
#    disagree with what the workflows dereference. Before writing anything it
#    checks, under the estate's profile, that the env file's state bucket is in that
#    account, that both roles exist there and trust this repository's environment
#    (and, for apply, the hub's branch), and that the boundary exists; the role
#    ARNs it writes are read from IAM.
#    --hub becomes the TF_HUB variable the workflows read: it selects the env
#    file and the profile. Both FLIP environments run on LZA accounts; see
#    "Repointing CI at the LZA accounts" for the full per-account order these
#    commands sit at the end of.
bash scripts/setup-github-environments.sh --hub stag --env-file ../../.env.stag --dry-run
bash scripts/setup-github-environments.sh --hub stag --env-file ../../.env.stag
bash scripts/setup-github-environments.sh --hub prod --env-file ../../.env.prod
```

Requires repo admin. It prints key names only — values go from the local env file
straight to GitHub.

### Repointing CI at the LZA accounts

Two layers move when FLIP's CI is pointed at a different AWS account, and only the
second is a GitHub change:

1. **Per-account AWS bootstrap.** The GitHub OIDC provider, the plan and apply
   roles, the permissions boundary, the state bucket, the ECR pull-through cache
   and the `/flip/ci/host_aws_public_key` parameter are resources *in the target
   account*. The first four are the platform repository's (`aicentre-lza-iac`,
   through `modules/terraform_ci_bootstrap`), the parameter is the main root's.
   Until the roles exist the workflows have an ARN to assume and nothing to
   assume it with — `AssumeRole` fails before Terraform starts.
2. **The GitHub environment's values.** Repointing rewrites `TF_PLAN_ROLE_ARN`,
   `TF_APPLY_ROLE_ARN` and every account-scoped value (bucket
   names, the ECR registry host, the web-edge domain). The environment *names* do
   not change: the branch policy on `aws-prod` is a property of the pipeline, and
   re-creating an environment to rename it would drop every secret it holds.

| | `TF_HUB` | Env file | `ENV_CLASS` | Profile guard |
| --- | --- | --- | --- | --- |
| LZA staging | `stag` | `.env.stag` | `stag` | `stag` |
| LZA production | `prod` | `.env.prod` | `prod` | `prod` |

`ENV_CLASS` is `deploy/env_mode.mk`'s derivation, carried per row of
`compose-ci-env.sh`'s table as well: the workflows pass the class their ref implies
as `EXPECTED_ENV_CLASS` (`main` → `prod`, otherwise `stag`; `stag` in
`terraform_plan.yml`, which only ever plans staging) and the script refuses to
compose when the two disagree. That is what keeps a mis-set `TF_HUB` from quietly
planning the prod estate with staging's shape — the prod RDS then reads
`skip_final_snapshot = true` — in an unattended
apply on `main`.

Run these in order **per account**, from a laptop authenticated to that account:

```bash
# 0. The local profile the Makefile's guard expects for this estate: an alias for the
#    workload account's permission set, in ~/.aws/config. An alias carrying the old
#    account ID has to be re-created, not edited in place:
#        [profile stag]  sso_session = <session>  sso_account_id = <lza-stag-account-id>  sso_role_name = FLIPAdminAccess
#        [profile prod]  sso_session = <session>  sso_account_id = <lza-prod-account-id>  sso_role_name = FLIPAdminAccess

# 1. The platform repository applies the OIDC provider, the state bucket and the CI
#    roles: aicentre-lza-iac, one instantiation of modules/terraform_ci_bootstrap per
#    FLIP workload account, pinned to a FLIP commit SHA, with the platform's own
#    permissions boundary (AICentre-WorkloadRoleBoundary, londonaicentre/lza#51)
#    rather than FLIP's. Nothing to run here — but it comes first: the roles are what
#    CI assumes, and the bucket holds the main root's state.

# 2. /flip/ci/host_aws_public_key — the EC2 keypair public key CI reproduces byte
#    for byte — is declared in parameter_store.tf, so the first laptop apply of the
#    main root in this account creates it. CI cannot plan until it exists, so that
#    apply comes before the environment is repointed. The keypair itself must
#    come from THIS account's key: a laptop file that has drifted, or that belongs
#    to the old account, plans a keypair replacement that ripples into the
#    bastion, and the parameter would then publish the wrong key.

# 3. The GitHub environment: verifies the account first (the env file's state
#    bucket is in it; both roles exist and trust aws-stag / aws-prod and the hub's
#    branch; the boundary exists) and stops before any GitHub write if not. Then it
#    creates the environment if absent, sets TF_HUB and the two role ARNs read from
#    IAM, and writes every key the workflows dereference from the env file.
bash scripts/setup-github-environments.sh --hub stag --env-file ../../.env.stag --dry-run
bash scripts/setup-github-environments.sh --hub stag --env-file ../../.env.stag
```

Then push a change under `deploy/aws/**` and read the plan before letting an
apply run:

- `compose-ci-env.sh` composes `.env.stag` and fails naming any missing
  required key — the run stops there rather than planning a destructive
  diff from an empty string. `LZA_WEB_EDGE_DOMAIN` /
  `LZA_WEB_EDGE_DISTRIBUTION_ARN` are optional on purpose: the edge is built from
  this stack's outputs, so they stay empty until it exists.
- The first plan is against an **empty** account, so it creates everything and there
  is no drift to compare against yet. Read it for shape — the network discovered
  rather than created, no `must be replaced` on the buckets — not for a diff.
- `check-fl-plan-impact.sh` still holds any apply that would touch `fl-server-net-1`
  or delete an EFS resource. On an empty account there is nothing to replace, so it
  passes; from the second apply onward it behaves as on any other estate.
- Bucket names are globally unique, so each estate carries its own: LZA staging's are
  `flip-terraform-state-lza-stag` and `flip-lza-stag-*`, production's
  `flip-terraform-state-lza` and `flip-lza-*`. A new estate needs new names in the env
  file *and* on the environment, `FLIP_TFSTATE_BUCKET_NAME` included, or the first
  apply stops on `BucketAlreadyExists`/`AlreadyExists`.

**A repoint is forward-only.** Both legacy accounts are closed (staging 2026-09-28,
production 2026-10-06), so there is no estate to roll back to: recovery is the
break-glass laptop apply against the LZA account.

**Two things the Terraform pipeline does not cover.** `docker_build_xnat_web.yml`
assumes the older, over-broad role `GitHubAction-AssumeRoleWithAction-FLIP`
(trusting `repo:londonaicentre/FLIP:*`, created outside this repository) through
three **repository-level** variables — `AWS_ROLE_TO_ASSUME`,
`AWS_ROLE_SESSION_NAME`, `AWS_REGION` — rather than through an environment. If it
is to keep working in the new account, that role and those three variables have to
follow. It is recorded as a known finding in FLIP#962 and predates this pipeline;
the migration is the opportunity to retire it. The bootstrap's roles are additive
and do not depend on it.

### What an automated apply will not do

Two hazards would make an unattended apply unsafe. Both are handled in the
pipeline rather than left to a runbook.

**It will not un-pin the released image.** `ecs_services.tf` tracks
`max(terraform_revision, live_revision)`, so a *no-op* apply preserves whatever
`make deploy-centralhub` deployed. But an apply that changes a task definition
mints a revision from `var.docker_image_tag` — and the env files set that to the
mutable `:stag` / `:prod`, which would silently discard the immutable
`sha-<short7>` pin from FLIP#751. So `scripts/resolve-image-tags.sh` resolves the
tag instead of reading it: this commit's `sha-<short7>` once published, else the
tag the service is already running, and only on an empty account the configured
tag. The guarantee is about substitution: the configured tag can never replace a
deployed one. An environment genuinely running `:stag` (staging, today) gets
`:stag` back, which is a no-op; what cannot happen is a sha-pinned service being
moved onto a mutable tag.

**On staging it will not stay behind develop** (FLIP#1375). Before reusing a
running image, a develop apply looks for the newest build of an earlier develop
commit, newer than the one running, and pins that. So when the FL gate holds the
apply that built new FL images and more merges land on top, the newest run
can still deploy those images, and on a
stopped staging estate (where the gate does not hold) the next merge catches up
with nobody dispatching anything. The walk only moves forward: it stops at the
running commit, and leaves alone a running tag that names no develop commit, such
as `:stag` or a branch build deployed by hand. Production is unchanged: it moves
by `release_tag`.

Every lookup in that script **fails closed**. An expired session, a throttle, an
AccessDenied or a wrong `ECS_CLUSTER` all used to look exactly like "there is no
service here", which is the one answer that reaches the configured-tag fallback —
so an API error on an unattended production apply would have un-pinned the
release. Absence is now recognised only from ECS's own `failures[].reason ==
"MISSING"`, and every other outcome stops the run.

**Plan and drift resolve the tags too**, with `RESOLVE_SHA_TAG=false`: read what
the services are running, never probe the registry. Without that, once the first
CI apply has written a `sha-…` pin every PR plan and every nightly run would
report a permanent `sha-… → :prod` diff on the task definitions — including the FL
ones, which the FL gate would then hold every apply on.

A laptop plan compared against CI's has to resolve them the same way, or it shows that diff. After
`make init HUB=prod`, with `DOCKER_REGISTRY` and `FL_BACKEND` as in `.env.prod`:

```bash
export AWS_PROFILE=prod
GIT_SHA=$(git rev-parse HEAD) RESOLVE_SHA_TAG=false DOCKER_REGISTRY=<registry> FL_BACKEND=<backend> \
  FALLBACK_DOCKER_TAG=prod FALLBACK_DOCKER_FL_TAG=prod scripts/resolve-image-tags.sh > /tmp/flip-live-tags &&
  make plan HUB=prod LOCK=false $(cat /tmp/flip-live-tags)
```

The tags go on the command line because the env file's `DOCKER_TAG` would beat an exported one. Read the plan,
never `make apply` it: the estate is CI-applied ([Break-glass](#break-glass) is the exception).

**An apply does not wait for images that cannot exist.** Most applies build no
`sha-…` image at all. `scripts/image-wait-budgets.sh` asks GitHub, per image
group, whether the workflow that builds it has a push run on this branch for
this commit (a tag pushed on the same commit publishes no `sha-` image):
`test_flip_api.yml` (whose green run triggers `docker_build_flip_api.yml`) for
flip-api, and `fl-docker-build-<FL_BACKEND>.yml` for the FL images. A queued,
running or green run gets the full `GHCR_WAIT_SECONDS`; no run, or a red one,
probes once. A push and a manual dispatch get the same answer. An API
error waits the full budget. A release apply is unaffected: the resolver probes its
`v<X.Y.Z>` images once.

**It will not disturb a training run.** Replacing `fl-server-net-1` kills any
in-flight run (FLIP#770). A runner cannot ask the hub whether one is in flight —
`GET /fl/quiesce` needs a Cognito session (and prod runs `ENFORCE_MFA=true`),
and the scheduler state is in a private subnet. So `scripts/check-fl-plan-impact.sh` asks the plan
instead: if the plan changes `fl-server-net-1` / `fl-api-net-1` (task definition
or service), or deletes any EFS resource, the job **holds** and names what it
found. Everything else — IAM, S3, SSM, and a plain `flip-api` roll — applies
unattended.

**It will warn — but not hold — when the plan touches the LZA FL ingress**
(FLIP#1199). The internal FL NLB (`module.fl_server_internal_nlb`, its static
per-subnet private IPs and its listeners), its security group, the two
internal-NLB ingress rules, and the `/flip/networking/*` SSM handoff parameters
(`aws_ssm_parameter.lza_*`) are the workload half of a cross-repo contract: the
networking account (`aicentre-lza-iac`) reads those parameters and registers those
IPs as targets on the edge NLB's FL listener and the web relay target group.
Change one side alone and FL ingress breaks in a way no plan in this repo can see.
So the gate emits a GitHub **warning annotation plus a job summary** naming the
changed addresses and the required order:

- **Adding or widening** ingress (new IP, new subnet, new listener/port) — apply
  FLIP first, then point the networking account at the new values.
- **Removing or replacing** ingress (dropped IP/subnet, NLB replacement, port
  change) — update the networking account off the old values **first**, or the
  edge targets something that no longer exists.

The exit code is unchanged: ordering is a question for a human, not a correctness
failure, and holding would wedge every LZA ingress PR behind a quiesce that has
nothing to do with the change. Confirm the handoff
afterwards with `aws ssm get-parameters-by-path --path /flip/networking --recursive`.

**The advisory runs before the merge and on both apply plans.** The PR plan is
the last opportunity to sequence a removal with `aicentre-lza-iac`. The initial
apply plan and the fresh plan after approval also emit the advisory. Advisory mode
still fails on an unreadable plan; only the apply job can deploy.

**Configure the approval environments before merging this workflow.** In GitHub
Settings → Environments, create `fl-quiesce-stag` and `fl-quiesce-prod`, restrict
them to `develop` and `main` respectively, and configure required reviewers who
can verify the hub. These environments hold no AWS secrets. Disable administrator
bypass if approvals must be mandatory. The plan job refuses to proceed if the
corresponding environment is absent or has no required reviewers; an implicitly
created unprotected environment is not an approval. GitHub controls and records
the approval; it is an operator attestation, not a live test of `/fl/quiesce`.

When the workflow waits, enable deployment mode, wait until `/fl/quiesce` reports
mode ON and no BUSY net, then approve the waiting job. Disable deployment mode
after the deployment finishes. On `develop`, approval jobs cancel earlier entrants
to their concurrency group. A plan must pass a branch-tip check before it enters,
but GitHub does not order group entry by commit: a delayed older approval can
still cancel a newer one. If the latest commit is left without a pending run,
dispatch it again. Approvals belong to one attempt: re-running only the approval
job skips it, and re-running only a failed apply that needed approval fails
before applying, so re-run all jobs or dispatch the current tip. A stale commit
is skipped before applying. The classification plan takes no state lock, since
it is never applied; the apply replans under the lock and a non-cancelling job
lock, and compares the complete FL changes with the approved plan.
If impact differs, the run fails without applying: dispatch a fresh run and
approve its new plan. No sensitive Terraform plan is uploaded as an artifact.
The old `fl_quiesced` dispatch input is accepted for compatibility but no longer
bypasses approval. A plan that deletes EFS needs approval even if FL is stopped.

**The deploy can quiesce FL itself ([FLIP#2209](https://github.com/londonaicentre/FLIP/issues/2209)).**
Set the repository variable `FL_QUIESCE_AUTO_STAG=true` (staging) or
`FL_QUIESCE_AUTO_PROD=true` (production), and an FL-disruptive apply does what an
operator would. Last before the apply it runs
`flip_api.scripts.fl_quiesce enter` as a one-off task on the deployed `flip-api`
task definition (`scripts/fl-quiesce.sh`): deployment mode on, then wait for every
net to leave BUSY, up to `FL_QUIESCE_WAIT_SECONDS` (a repository variable, or one
on `aws-stag` / `aws-prod`; default and most 2400, so the wait and Fargate start-up
fit the apply role's one-hour session, which the job renews before the quiesce, the
apply and the release). If time runs out, or an admin turns deployment mode off
during the wait, nothing is applied and the run fails; dispatch it again later
(with `release_tag` for a release apply). After the apply, failed or not, it waits
for every ECS service to be stable and runs `leave`, which turns deployment mode
off only if a deploy turned it on: an operator's own maintenance window is left
alone. A person who changes the mode from the admin page takes it over, so a later
deploy does not end it either. If the release fails, the apply job still succeeds
(the UI is published and staging's cycle goes on) and the `fl-release` job turns the
run red: the mode may still be on, so turn it off from the admin page once the
services are stable. A run that dies in between also leaves the mode on, which
holds jobs rather than starting them on a half-replaced net; the next deploy that
quiesces releases it, or turn it off from the admin page. Staging then asks no
one: `approve-fl` is skipped. Production still waits for `fl-quiesce-prod`, now as
consent to the disruption only. Each estate's apply role needs `ecs:RunTask` on the
`flip-api` task definition, `iam:PassRole` on its task and execution roles,
`ecs:DescribeTasks`, `ecs:ListServices`, `ecs:DescribeServices`, `ecs:StopTask` and
`logs:GetLogEvents` on `/ecs/flip-api`; the `terraform_ci_bootstrap` module's apply
role has them. Set a variable only once that estate's hub runs a `flip-api` with
the command: the task runs the deployed image, and a release that brings the
command and its first disruptive apply together would fail. Leaving a variable
unset, or setting it to anything but `true`, restores the approval path above.

`flip-api` is deliberately outside the watch list: its deploy is a rolling
replacement (`desired_count` 1, `deployment_minimum_healthy_percent` 100) and the
run is held by fl-server, not the hub. Watching it would hold nearly every apply,
since any image-tag change updates the task definition.

### Replacing a security group ([FLIP#2093](https://github.com/londonaicentre/FLIP/issues/2093))

AWS cannot change a security group's name, description or VPC in place, so Terraform replaces the group. A
group with a network interface in it (an ECS task, an EFS mount target, the RDS Proxy, a load balancer) cannot be
deleted. Under a fixed `name`, Terraform deletes first: the group's rules go, then the delete fails with
`DependencyViolation` after 15 minutes, and whatever the group admitted stays cut off. v0.16.0's production apply
failed this way on `ecs_fl_api`, and flip-api could not reach the FL API until the apply was finished by hand.

The three ECS groups (`ecs_sg.tf`) take a `name_prefix` and `create_before_destroy`, and so does every rule that
names them. A replacement then creates the new group and its rules, moves the service onto it (a rolling
deployment), and deletes the old group once the old task has stopped. The old rules still go before the old task
stops, so a replacement costs a minute or two while the new task starts: do it in a quiet FL window. Moving
`fl-server-net-1` or `fl-api-net-1` to a new group starts a new task, which the FL gate above holds like any other
FL change. On NVFLARE the trusts' FL clients reconnect by themselves, and the server gives each its organisation
back (FLIP#2158). On Flower the key-registration one-shot re-runs by itself.

`scripts/check-sg-replacement.sh` refuses any plan that replaces a group delete-first, or create-first under a
fixed name (a group inherits `create_before_destroy` from a rule that names it, then collides with its own name).
It runs on the PR plan, where it fails the check, and before every apply. Neither FL approval nor a stopped
estate releases it, because the plan is broken, not FL-disruptive. When it fires, either give that group
`name_prefix` and `create_before_destroy` (and its rules the same lifecycle), or undo the edit that forces the
replacement.

**Moving a group to `name_prefix` replaces it once.** The first apply of FLIP#2093's change replaces all three
ECS groups on each estate. Start staging first (`scripts/staging-power.sh start`): with the services at 0 no task
holds a group, so the risky step would not run at all.

**Recovering an apply that already failed this way** (one run from a laptop, which skips the guard): the old
group is still there with its rules gone. For an ECS service:

1. Note the service's desired count, then scale it to 0:
   `aws ecs update-service --cluster <cluster> --service <service> --desired-count 0`.
2. Wait until no interface is left in the old group:
   `aws ec2 describe-network-interfaces --filters Name=group-id,Values=<sg-id> --query 'length(NetworkInterfaces)'`
   returns 0.
3. Re-run the apply from the laptop ([Break-glass](#break-glass)): CI's guard refuses the same plan.
4. Scale the service back to the count from step 1. The apply does not restore it: `desired_count` is in
   `ignore_changes` ([FLIP#1596](https://github.com/londonaicentre/FLIP/issues/1596)).

### Release applies: pinning `v<X.Y.Z>` instead of the sha (FLIP#1283)

A release merge to `main` is applied twice, and the second apply is the one that
makes production name its release.

The image a service reports as its version is baked at build time
(`FLIP_RELEASE`). The `main` build of a release commit is triggered by a branch
event, so it bakes `sha-<short7>`; the `:v<X.Y.Z>` images — same source, same
content, `FLIP_RELEASE=v<X.Y.Z>` — are a *separate* set of builds that
`release.yml` dispatches at the tag. They do not exist when the push-triggered
apply runs, so the resolver cannot discover the release by looking. It has to be
told:

1. The push to `main` runs `terraform_apply.yml` as usual and pins
   `sha-<short7>`.
2. `release.yml` creates the tag, dispatches the fourteen image builds at it, then
   **waits** for those runs to conclude (bounded by the repository variable
   `RELEASE_BUILD_WAIT_SECONDS`, default 5400s; polled every
   `RELEASE_BUILD_POLL_SECONDS`, default 30s). A red build or an expired budget
   fails the release job and names what to re-run — production is simply left on
   the sha pin, never moved to a release that did not build.
3. On success it dispatches `terraform_apply.yml` with
   `release_tag: v<X.Y.Z>`, which the workflow forwards to
   `resolve-image-tags.sh` as `RELEASE_TAG`. The resolver then pins
   `v<X.Y.Z>@sha256:…` and **fails closed** if the release image is absent,
   rather than falling back to the sha or the configured tag — a silent fallback
   would leave production on the *previous* release with a green run.

Three constraints are easy to break and worth keeping in mind:

- **The dispatch ref is `refs/heads/main`, never the tag.** The apply role's
  trust policy pins `job_workflow_ref` to this workflow at
  `refs/heads/{develop,main}`; a dispatch at `refs/tags/v<X.Y.Z>` cannot assume
  it. `.github/tests/workflows/test_release.py` holds the ref.
- **`release_tag` is a `main`/prod input.** The estate is chosen by the ref
  (`develop` → stag, `main` → prod), and a release is a prod event by
  definition, so the workflow rejects `release_tag` on any other ref.
- **Production runs queue in order.** The `tf-apply-main` concurrency group
  uses `queue: max` with `cancel-in-progress: false`, so a pending release is not
  displaced by a later push. GitHub permits up to 100 queued runs. A release whose
  commit is no longer the branch tip fails before applying rather than rolling
  production back. The existing release confirmation continues to report the
  dispatched run's status.

The push apply runs on every push, so this dispatch is not needed to reach the
apply; it is what pins the release digests over the push apply's `sha-` images.
The `ui` job follows it, so the release's UI ships from the tagged commit.

A release apply that changes the FL task-definition tag trips the FL gate above
and waits for the same operator approval as any other FL-affecting apply. That is deliberate — a platform release is an attended
event — and the gate is not weakened for it.

### Break-glass

The pipeline is additive — the laptop workflow is unchanged and remains the
recovery path. Use the profile and `HUB` of the estate you mean (see
[Repointing CI at the LZA accounts](#repointing-ci-at-the-lza-accounts) for the
full table):

| Estate | Break-glass command |
| --- | --- |
| LZA staging | `AWS_PROFILE=stag make init plan apply HUB=stag` |
| LZA production | `AWS_PROFILE=prod make init plan apply HUB=prod` |

Each row needs that estate's env file (`.env.stag` / `.env.prod`) present locally; the Makefile's guard refuses to run on
a mismatched `AWS_PROFILE`.

**A laptop apply is only ever a recovery action on a CI-applied account.** Both
LZA estates are applied by CI, so a hand-run there is
reverted by the next run and reported by the nightly drift job meanwhile. Run one
only when:

- **CI is wedged / the role is broken.** The CI roles are owned by the platform
  repositories, outside this root's state, so a bad main-state apply cannot lock CI
  out of the apply that would fix it; a broken role is fixed there.
- **The change must not go through CI at all** — the targeted one-offs the repoint
  runbook calls for, such as creating `/flip/ci/host_aws_public_key` in a new LZA
  account before CI can plan there.

Two more pipeline-level escapes:

- **A plan is stuck on the state lock.** PR plans run with `-lock=false` and never
  take it. An apply does; `make force-unlock LOCK_ID=<id>` releases it.
- **An apply must not run.** Disable `terraform_apply.yml` in the Actions tab, or
  revert the merge — the workflow only acts on `deploy/aws/**` changes.

### Staging is stopped between deploys ([FLIP#1596](https://github.com/londonaicentre/FLIP/issues/1596))

Staging is not a permanently running estate. It is up while it is being deployed to, while the end to end check runs,
and for a hold window afterwards. Outside that its ECS services are at desired count 0, the hub host is stopped and
RDS `flip-database` is stopped. Nothing is destroyed: the state, the data, the KMS key and the LZA network handoff all
survive, which is why this is a stop and not a `terraform destroy`.

**What runs, and when.**

| Step | Who does it |
| --- | --- |
| Start RDS and the hub host, wait for RDS | `terraform_apply.yml` job `start-staging`, before the plan |
| Plan and classify; wait for approval if necessary | `terraform_apply.yml` jobs `plan-impact` and `approve-fl` |
| Replan, verify approval and apply | `terraform_apply.yml` job `apply` |
| Restore the ECS desired counts | job `restore-staging-services`, after the gate |
| End to end check against the deployed hub | job `staging-end-to-end` |
| Hold, then stop | job `hold-then-stop-staging`, which dispatches `staging_lifecycle.yml` as its own run, so the next merge does not queue behind the window |
| Re-stop whatever is left up | `staging_lifecycle.yml` schedule, 03:30 UTC |

The ECS counts are restored *after* the FL gate on purpose. The gate holds any apply that would recreate
`fl-server-net-1` or `fl-api-net-1`, because that kills an in-flight training run. On a stopped estate there is no run
to kill, so the gate reads the live desired counts and passes itself. Restore the counts before the gate and every
develop apply is back to needing an approval, docs only merges included.

**The hold window.** 120 minutes by default. Set the repository variable `STAGING_HOLD_MINUTES` to change the default
for merges, or pass `hold_minutes` when dispatching `terraform_apply.yml` or `Staging Lifecycle`. To extend a window
that is already running, dispatch `Staging Lifecycle` again with `hold-then-stop`: the second hold replaces the first
rather than queueing a second stop behind it. A merge to `develop` during a window ends it (job `supersede-hold`),
and its own deploy opens a new one.

**Bringing staging back by hand.** Dispatch `Staging Lifecycle` with `start-stag`. It starts RDS, starts the hub host,
waits for RDS to answer and restores the desired counts. A merge to `develop` does the same thing with no dispatch at
all.

**The nightly guard.** A hold lives in a runner, and runners die: a cancelled run, the six hour job limit, a
re-dispatch over the top of itself. The 03:30 UTC guard stops anything still up, and stands down for the night if an
apply or another lifecycle run is in flight. It also matters on its own account: AWS restarts a stopped RDS instance
by itself after seven days, so without a recurring stop the database would come back every week forever.

**Drift.** `terraform_drift.yml` plans staging every night, stopped or not. A refresh only describes RDS, which works
on a stopped instance, and `ecs_services.tf` carries `lifecycle { ignore_changes = [desired_count] }`, so services at 0
are not reported as drift: the live count belongs to the estate rather than to Terraform.

That `ignore_changes` is **unconditional, so it applies to production too**. A production service scaled by hand (or
by an autoscaler) is no longer put back by an apply, and no longer shows up as drift. Production is never stopped by
anything here, so nothing scales it down on purpose, but the consequence is that a production desired count is now
operational state rather than code: change it with `aws ecs update-service`, and expect an apply to leave it alone.
Setting the count back under Terraform's control means removing the `ignore_changes` and giving the staging stop a
different mechanism.

**The production refusal.** `flip-cluster`, `flip-database` and `Ec2Instance` are named identically in both estates, so
a misrouted stop would take production down. `staging_lifecycle.yml` has no `main` trigger, its jobs refuse to run on
`main`, its environment is the literal `aws-stag`, and `scripts/staging-power.sh` independently checks
`FLIP_ENVIRONMENT`, `TF_HUB` and the ref before making a single call, with no override flag. Those checks are pinned
by `scripts/tests/test_staging_power.sh` and `tests/test_staging_lifecycle_workflow.py`.

**The OIDC trust.** The power job runs from `staging_lifecycle.yml`, and `job_workflow_ref` names the reusable
workflow rather than its caller, so the staging apply role's trust policy lists that file alongside
`terraform_apply.yml` (`modules/terraform_ci_bootstrap`, `local.apply_workflow_refs`). Staging only: there is no
production power workflow, and the production apply role still trusts exactly one file. Without that entry the power
job is refused, and because the apply waits on `start-staging`, every develop apply would be skipped rather than just
the stop. The platform repository that owns the CI bootstrap therefore has to bump its pinned SHA and apply before
this lands.

**Checking the state by hand** (read-only, no guard, safe against either estate):

```bash
AWS_PROFILE=stag AWS_REGION=eu-west-2 scripts/staging-power.sh status
```

## Troubleshooting

### Quick Diagnosis

First, run the automated status check script to identify issues:

```bash
make status HUB=<stag|prod>
```

It runs the checks listed under [Status Checking](#status-checking). Review the output for failed checks, then use the guide below.

### Detailed Troubleshooting Guide

For known failure modes encountered during staging/production deployment — including Terraform state
drift, ECS service errors, CloudFront cache invalidation, RDS connectivity, and SSM Session Manager
issues — see [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md). Each entry includes symptoms, root cause, and
fix.

## Architecture

### Services

The platform supports a cloud-only setup (Central Hub + Trust nodes on AWS) or a hybrid setup (Central Hub on AWS + Trust on-premises). Trusts poll the Central Hub for tasks — all communication is outbound from the trust.

1. **flip-ui (Frontend)**: Served as static assets from an S3 bucket by the networking account's edge CloudFront at the canonical subdomain. See the [flip-ui on S3 + CloudFront](#flip-ui-on-s3--cloudfront) section.

2. **Central Hub application services (ECS Fargate, private subnets)**: The hub's application containers run as ECS Fargate tasks, not on EC2.
   - `flip-api` (Backend API) — fronted by the internal NLB's web listener, which the edge relays `/api/*` to
   - `fl-api-net-1` (Federated Learning API for Network 1) — internal-only, reachable via Cloud Map `flip.local`
   - `fl-server-net-1` (Federated Learning Server for Network 1) — fronted by the internal NLB's FL listener

3. **Central Hub SSM bastion** (`aws_instance.ec2_instance`, t3.micro, 10 GB root volume, **private subnet**): Intentional minimal host for ad-hoc `psql` and network diagnostics. It runs no application containers, has no inbound security-group rules, and is reachable only through SSM Session Manager / SSH-over-SSM.

4. **Trust nodes** (not this root, FLIP#1438): trust-api, imaging-api, data-access-api, the FL client, XNAT, Orthanc
   and the OMOP database, deployed from [`trust/deploy/`](../../trust/deploy/README.md) — on AWS from
   [`trust/deploy/terraform/aws/`](../../trust/deploy/terraform/aws/), in any account.

5. **On-Premises Trust** (hybrid model, optional): Same trust services running on a local host
   - Provisioned via [`trust/deploy/ansible/`](../../trust/deploy/ansible/README.md)
   - Polls the Central Hub over the internet via HTTPS (outbound only)

| Application Component | Runtime |
| --------------------- | ------- |
| **Central Hub (S3, served by the edge CloudFront)** | |
| FLIP UI ✅ | S3, read by the networking account's CloudFront (WAF attached) |
| **Central Hub (ECS Fargate, private subnets)** | |
| FLIP API ✅ | Fargate task behind the internal NLB |
| FL API ✅ | Fargate task, Cloud Map internal |
| FL Server ✅ | Fargate task behind the internal NLB |

All trust → hub traffic is **outbound from the trust** (the hub never dials the trust).

The request and FL paths, and the data and platform services, are drawn under ["Deploying onto an LZA
estate"](#deploying-onto-an-lza-estate). Both pictures are rendered from
[`architecture/central_hub.py`](architecture/central_hub.py) (the `diagrams` library over graphviz), not drawn by
hand. `make aws-diagram` at the repo root regenerates the two committed copies; the ReadTheDocs page
[Deploy the Central Hub on AWS (LZA)](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub-aws-lza.html)
renders the same script at build time. `tests/test_architecture_diagram.py` pins the script's node map to the
`.tf` files in both directions — a drawn resource that disappears, or a new ECS service / bucket / load balancer
that is not drawn, fails the `AWS deploy tests` CI job — so a change to a drawn resource updates
`TERRAFORM_ADDRESSES` in the same PR. The committed copies are the container render (`python:3.13-slim`
+ Debian graphviz), which is byte-stable from run to run; a host `dot` of another graphviz version lays the
same graph out differently and legitimately produces a different file for an unchanged diagram, so do not
commit a re-render whose only change is the graphviz that made it.

### Central Hub Infrastructure

- **Network**: the accelerator-provisioned VPC, discovered by Name tag (`network_lza.tf`): compute in its TGW-routed **app** subnets, RDS in the isolated **data** subnets. No IGW and no NAT — AWS APIs go through the estate's central interface endpoints, images through the in-account ECR pull-through cache.
- **ECS Fargate cluster**: Runs the Central Hub application services (`flip-api`, `fl-api-net-1`, `fl-server-net-1`) as awsvpc tasks in the **app subnets**. Task definitions, services, and per-service security groups live in `ecs*.tf` and `iam_ecs.tf`.
- **Central Hub SSM bastion**: t3.micro instance with a 10 GB root volume in a **private subnet**. It carries only the SSM managed IAM policy and a PostgreSQL client for ad-hoc RDS operations; application workloads run on ECS Fargate.
- **Internal NLB** (`module.fl_server_internal_nlb`, `fl_ingress_lza.tf`): one static private IP per app subnet, which the networking account's edge registers once as targets. A `:443` web listener forwards to the `ecs-flip-api-lza` target group (TLS on the ACM certificate, ending at the NLB) and an `FL_SERVER_PORT` listener to the `fl-server-net-1` target group. Its security group admits the networking ingress CIDRs, plus, on NVFLARE, fl-api's security group on the FL port (its FLARE admin kit dials the bare `fl-server-net-1` name, which resolves here); nothing else in the VPC, the bastion included. **Why an NLB?** FLARE FL traffic is end-to-end mutual TLS (a WebSocket inside it), and a Layer 7 load balancer terminates TLS, which breaks FLARE's own certificate handshake. An NLB (Layer 4) does raw TCP pass-through, so the FL client and FL server complete their mTLS handshake untouched. The driver being called `http` does not change this: the WebSocket runs inside that mutual TLS, and the server checks each trust's client certificate against FLIP's root CA in the handshake. NVFLARE's `connection_security: tls` would let an ALB or CloudFront end TLS, but the server would then stop asking for a client certificate and a trust's identity would rest on NVFLARE's own registration tokens alone, so FLIP keeps `mtls`. A Flower SuperNode authenticates in the application layer and its fleet proxy ends TLS itself, so it would survive an L7 front; it shares the NLB to keep one FL path for both backends.
- **Edge (networking account)**: CloudFront with its WAF, serving the UI bucket over cross-account OAC and relaying `/api/*`, and an internet-facing edge NLB for FL traffic — declared in aicentre-lza-iac, not here.
- **ACM**: one `eu-west-2` certificate for the web listener, issued into the account by `aicentre-lza-iac`.
- **Route53**: a private hosted zone resolving the FL server's bare name to the internal NLB for fl-api's FLARE admin kit; the public records live in the networking account.
- **EFS**: Shared file systems and access points used by the FL services for workspace volumes (configs, certs, transfer dir). Mount targets live in the **app subnets**.
- **Cloud Map (Service Discovery)**: Private DNS namespace `flip.local` used for ECS task-to-task resolution (e.g. `fl-api-net-1.flip.local`).
- **RDS**: PostgreSQL 17 managed database (Terraform default, see `var.postgres_version`), in the **data subnets**. Subnet group + security group ingress restricted to the Central Hub bastion SG and the `flip-api` ECS task SG.
- **CloudWatch**: Logging and monitoring for ECS tasks. The minimal Central Hub bastion does not run the CloudWatch agent.
- **Secrets Manager**: Secure storage for API secrets and database credentials (`FLIP_API` secret).
- **SSM Parameter Store**: Configuration values read by ECS tasks at startup — bucket URIs, internal service URL.
- **S3 Backend**: Remote state storage with environment-specific buckets, using S3 native locking (`use_lockfile = true` in `backend.tf`; no DynamoDB lock table).

### Subnet placement at a glance

| Resource | Subnet | Notes |
| --- | --- | --- |
| Internal NLB | **App** | One static private IP per subnet (`.251`), registered once by the edge |
| Central Hub SSM bastion (`aws_instance.ec2_instance`) | **App** | t3.micro, 10 GB; no inbound rules or app workloads; `psql` + SSM only |
| ECS Fargate tasks (`flip-api`, `fl-api-net-1`, `fl-server-net-1`) | **App** | `assign_public_ip = false`, awsvpc ENIs |
| RDS Proxy | **App** | |
| RDS (PostgreSQL) | **Data** | Local routes only |
| EFS mount targets | **App** | One per AZ |

### Trust Infrastructure

Trusts are not deployed from this root and read nothing from it (FLIP#1438). Each is its own deployment, and all
of its traffic to the hub is outbound. The table at the top of this README lists where each node type (AWS EC2 or
EKS, on-prem, Kubernetes) is deployed from.

### Port configuration

Ingress at the internal NLB (not at any EC2 SG — the bastion has no inbound rules). Nothing in the workload account is reachable from the internet; the networking account's edge is:

| Port | Load balancer | Status | Source allow-list | Purpose |
| ---- | ------------- | ------ | ----------------- | ------- |
| **22** | — | 🔴 **CLOSED everywhere** | n/a | SSH never exposed — remote access is via SSM Session Manager tunnel |
| **443** | Internal NLB | 🟢 **OPEN to the edge path** | `networking_ingress_cidrs` | `/api/*` relayed from the edge CloudFront to `flip-api` (TLS, ending at the NLB) |
| **`FL_SERVER_PORT`** | Internal NLB | 🟢 **OPEN to the edge path** | `networking_ingress_cidrs` + the `ecs-fl-api` SG (NVFLARE admin) | TCP pass-through (TLS) from the edge NLB to the `fl-server-net-1` Fargate task |

Ports referenced internally only (no internet-facing ingress; reached only from inside the VPC or from the load balancers):

- **8000** — `flip-api` ECS task port (the web target group's target port). Not exposed externally; inside the VPC only the internal NLB and the `ecs-fl-server` SG (job callbacks) reach it.
- **8000** — `fl-api-net-1` ECS task port (`local.api_container_port`). Cloud Map internal only; no LB and no external ingress.
- **5432** — RDS PostgreSQL. Reachable only from the Central Hub bastion SG and the `flip-api` ECS task SG.
- **Trust API** — no inbound port needed; trusts poll the hub outbound.

### Security-group egress

This root holds no trust, so it has no trust egress allowlist (GHSA-8465; it moved to the trust roots, FLIP#1438). A trust
node's outbound destinations are listed under
[Network requirements](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-trust-node.html#deploy-trust-node-network)
(FLIP#1684).

**Egress is managed inline; ingress by standalone rules.** `modules/secgroup` renders the allowlist
into the `aws_security_group` resource's inline `egress` attribute and attaches no
`aws_security_group_rule` of type `egress`. The asymmetry with ingress is deliberate and must not
be "tidied away": inline `ingress`/`egress` are attributes-as-blocks, so an explicit value —
including `[]` — is authoritative rather than unmanaged, and mixing it with standalone rule
resources on the same group is the combination the AWS provider documents as causing "rule
conflicts, perpetual differences, and rules being overwritten". In practice the plan immediately
after such an apply revokes the entire allowlist, SSM access included, and never converges.
Ingress keeps the opposite mechanism (standalone rules, the inline attribute never set), which is
what lets externally attached rules — such as the internal-NLB rules in `fl_ingress_lza.tf` —
coexist safely.

### Remote Access via SSM Session Manager

Port 22 is **not** open in any security group: SSH is tunnelled through the SSM agent on each instance.

**Prerequisites**

- AWS CLI authenticated for the correct account and region:

  ```bash
  export AWS_PROFILE=<your-profile>   # e.g. stag or prod
  export AWS_REGION=eu-west-2         # must match the region where instances are deployed
  aws sso login --profile $AWS_PROFILE
  ```

- [AWS Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) installed (minimum version 1.2.319.0):

  **macOS:**

  ```bash
  brew install session-manager-plugin
  brew upgrade session-manager-plugin  # Update if already installed
  ```

  **Linux (Ubuntu/Debian):**

  ```bash
  curl "https://s3.amazonaws.com/session-manager-downloads/plugin/latest/ubuntu_64bit/session-manager-plugin.deb" -o "session-manager-plugin.deb"
  sudo dpkg -i session-manager-plugin.deb
  ```

  **Verify installation:**

  ```bash
  session-manager-plugin --version  # Should output version >= 1.2.319.0
  ```

- SSH key at `~/.ssh/host-aws` (see [Deploy the Central Hub → Prerequisites](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#prerequisites))

**Updating `~/.ssh/config`**

After `terraform apply`, run:

```bash
make ssh-config HUB=<stag|prod>
```

This calls `update_ssm_ssh_config.py`, which reads the bastion's instance ID from Terraform outputs and writes a `Host flip` block like the following into `~/.ssh/config`:

```text
# Managed by FLIP - SSH over SSM Session Manager
Host flip
    HostName i-0123456789abcdef0
    User ubuntu
    IdentitiesOnly yes
    IdentityFile ~/.ssh/host-aws
    StrictHostKeyChecking accept-new
    ProxyCommand aws ssm start-session --target %h --document-name AWS-StartSSHSession --parameters 'portNumber=%p' --region eu-west-2 --profile <your-profile>
    ControlMaster auto
    ControlPath ~/.ssh/cm-flip-%r@%h:%p
    ControlPersist 10m
```

**Connecting**

```bash
ssh flip        # Central Hub SSM bastion
```

The alias resolves through the SSM tunnel — no public IP or open port 22 is needed. If your AWS session has expired, re-run `aws sso login --profile $AWS_PROFILE` before connecting.

**Troubleshooting SSM Access**

| Problem | Diagnostics | Solution |
| --------- | ------------- | ---------- |
| `Unable to locate credentials` | `aws sts get-caller-identity` returns error | Run `aws sso login --profile $AWS_PROFILE` to refresh session |
| `SessionManagerPlugin not found` | `command -v session-manager-plugin` returns nothing | Install plugin: `brew install session-manager-plugin` (macOS) or see prerequisites above |
| `[ERROR] SessionManagerPlugin is not installed` | Session manager plugin is missing or outdated | Upgrade plugin: `brew upgrade session-manager-plugin` or download latest version |
| `InvalidInstanceID.NotFound` | SSH attempts to connect but fails | Verify instance exists: `terraform output Ec2InstanceId` |
| `AccessDeniedException` | `aws ssm start-session` returns access denied | Check EC2 instance IAM role has `ssm:StartSession` and `ec2messages:*` permissions (Terraform should have created this) |
| `Connection timeout` (hanging) | SSM tunnel hangs without error | Check `aws ssm describe-instance-information` reports the instance as `Online`, verify the instance is running, and confirm its subnet reaches the estate's central SSM endpoints. No inbound SSH rule is required. |
| `Unable to connect to SSM endpoint` | Connection fails immediately | Verify AWS_REGION matches deployment region: `echo $AWS_REGION` should match `eu-west-2` (or your region) |
| `Bad ProxyCommand` in ~/.ssh/config | SSH config syntax error | Re-generate config: `make ssh-config HUB=<stag\|prod>` and verify it looks like the example above |

**Testing Connectivity**

```bash
# Test SSM session directly (before trying SSH)
aws ssm start-session --target $(terraform output -raw Ec2InstanceId)

# Should open an interactive shell. Run `uname -a` to verify connectivity, then `exit`.

# Then test SSH
ssh flip  # Should connect via SSM tunnel
```

---

## Email Templates

All email templates are stored as standalone HTML files under `templates/`, organised by service. Both Terraform and the Python test utility load from the same files, ensuring a single source of truth.

### Template Structure

```sh
deploy/aws/
├── templates/
│   ├── cognito/
│   │   ├── invite.html                      # Temporary password invitation
│   │   ├── password_reset_code.html         # Password reset with verification code
│   │   └── password_reset_link.html         # Password reset with direct link
│   └── ses/
│       ├── flip-access-request.html         # Daily access-request summary
│       ├── flip-access-request.txt          # Plain-text fallback
│       ├── flip-xnat-added-to-project.html  # Added-to-XNAT-project notification
│       ├── flip-xnat-added-to-project.txt   # Plain-text fallback
│       ├── flip-xnat-invite.html            # XNAT set-your-own-password invite link (FLIP-PT-079)
│       └── flip-xnat-invite.txt             # Plain-text fallback
├── services.tf                              # Instantiates module "cognito" (which loads cognito/ templates via file())
├── main.tf                                  # Instantiates module "ses" (which loads ses/ templates via file())
├── modules/
│   ├── cognito/main.tf                      # Cognito config - loads cognito/ templates via file() (uses var.templates_dir)
│   └── ses/main.tf                          # SES config - loads ses/ templates via file() (uses var.templates_dir)
└── tests/
    └── test_email_templates.py              # Test utility for all templates
```

### How Templates Are Loaded

**Cognito templates** (`modules/cognito/main.tf`; `services.tf` only wires the module):

```hcl
email_message = file("${var.templates_dir}/invite.html")
```

**SES templates** (`modules/ses/main.tf`; `main.tf` only wires the module):

```hcl
html = file("${var.templates_dir}/flip-access-request.html")
text = file("${var.templates_dir}/flip-access-request.txt")
```

Changes to template files are automatically picked up on next `terraform apply` or test run.

### Template Placeholders

**Cognito templates** use single-brace placeholders substituted by AWS Cognito:

| Placeholder | Replaced By | Example |
| --- | --- | --- |
| `{username}` | Cognito username (email) | <john.smith@example.com> |
| `{####}` | 6-digit temporary password or verification code | 123456 |
| `{flip_alb_subdomain}` | ALB domain from Terraform var | flip-app.example.com |
| `{## Reset Password ##}` | Cognito-substituted reset link (link text between `{##` and `##}`) | \<a>Reset Password\</a> |

**SES templates** use double-brace (Mustache) placeholders substituted at send time:

| Placeholder | Replaced By | Used In |
| --- | --- | --- |
| `{{name}}` | Requestor's name | access-request |
| `{{email}}` | Requestor's email | access-request |
| `{{purpose}}` | Access request purpose | access-request |
| `{{trust_name}}` | Trust name | xnat-invite, xnat-added-to-project |
| `{{project_name}}` | XNAT project name | xnat-invite, xnat-added-to-project |
| `{{project_id}}` | XNAT project ID | xnat-invite, xnat-added-to-project |
| `{{username}}` | XNAT username | xnat-invite, xnat-added-to-project |
| `{{setup_path}}` | Path of the set-password link, appended to the trust's XNAT address | xnat-invite |

`xnat-added-to-project` is the "you already have an account, you have now been given
access to another project" variant of `xnat-invite` — the same placeholders minus
`{{setup_path}}`, since no new credential or set-password link is minted.

### Quick Local Testing

```bash
cd deploy/aws

# Test all templates and generate HTML previews
python3 tests/test_email_templates.py

# View in browser with local HTTP server
python3 tests/test_email_templates.py --serve
# Open http://localhost:8000/flip_email_invite.html

# Test with custom data
python3 tests/test_email_templates.py \
  --username "user@health.org" \
  --subdomain "flip-stag.example.com"
```

The validation script checks:

- HTML structure and syntax
- Placeholder substitution for both Cognito and SES templates
- FLIP branding colors (#61366e, #9452A8)
- Required text elements present
- Generates browser-viewable preview files

### Testing Emails End-to-End

After deploying, register a new user through FLIP: the Cognito invitation email exercises the templates in a real
client. Operator steps are in [Deploy the Central Hub → Email setup](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#email-setup).

### Email Client Compatibility

| Client | Support | Notes |
| -------- | --------- | ------- |
| Gmail Web | Full | CSS gradients supported |
| Outlook Web | Full | CSS gradients with fallback |
| Apple Mail | Full | Dark mode compatible |
| Outlook Desktop | Mostly | Table layout reliable |
| Thunderbird | Full | Standard HTML support |
| Yahoo Mail | Good | Limited CSS support |

For professional cross-client testing: [Litmus](https://www.litmus.com/) or [Email on Acid](https://www.emailonacid.com/)

### SES Prerequisites

Verifying the sender identity, re-verifying an expired one and leaving the SES sandbox:
[Deploy the Central Hub → Email setup](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-central-hub.html#email-setup). To check sending is enabled for
the account: `aws ses get-account-sending-enabled --region <aws-region>`.

The same page covers moving the sender onto the hub's own domain (`SES_SENDER_EMAIL`, then `COGNITO_EMAIL_VIA_SES`;
both optional, unset = today's senders). On the AI Centre estates the zone for `flip.aicentre.co.uk` is in the
networking account, so the DKIM, MAIL FROM and DMARC records are a change in `aicentre-lza-iac`, fed the
`SesDkimTokens` output of this stack. The two keys are GitHub environment variables like every other Terraform input
(`aws-stag`, `aws-prod`), set per environment only once its step's precondition holds.

### Troubleshooting Email Issues

| Issue | Solution |
| ------- | ---------- |
| Email gradients don't render | Most clients support gradients; solid color fallback in template |
| Button not clickable | Some clients disable links for security; check email client settings |
| Text wraps awkwardly | Tables use responsive max-width: 600px (standard) |
| Colors wrong in dark mode | Test in both light/dark modes; colors are contrast checked |
| Logo not loading | Verify the image URL is accessible (hosted on GitHub raw content) |
| Email not delivered | Check SES verification status and sandbox mode restrictions |

### Making Template Changes

1. **Edit template file** in `templates/cognito/` or `templates/ses/`
2. **Test locally**: `python3 tests/test_email_templates.py` (verify all 6 pass)
3. **Review**: Check generated `email_previews/*.html` files in browser
4. **Deploy**: Changes are picked up on next `terraform apply`
