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

# Contributing to FLIP

- [Introduction](#introduction)
- [The contribution process](#the-contribution-process)
  - [Preparing pull requests](#preparing-pull-requests)
    1. [Checking the coding style](#checking-the-coding-style)
    1. [Unit testing](#unit-testing)
    1. [Where does my test go?](#where-does-my-test-go)
    1. [Signing your work](#signing-your-work)
  - [Submitting pull requests](#submitting-pull-requests)
  - [Reviewing pull requests](#reviewing-pull-requests)

## Introduction

Welcome to the Federated Learning Interoperability Platform (FLIP)! We're excited you're here and want to contribute. This documentation is intended for individuals and institutions interested in contributing to FLIP. FLIP is an open-source project and, as such, its success relies on its community of contributors willing to keep improving it. Your contribution will be a valued addition to the code base; we simply ask that you read this page and understand our contribution process, whether you are a seasoned open-source contributor or whether you are a first-time contributor.

### Communicate with us

We are happy to talk with you about your needs for FLIP and your ideas for contributing to the project. One way to do this is to create an issue discussing your thoughts. It might be that a very similar feature is under development or already exists, so an issue is a great starting point.

When creating issues, please use the appropriate issue template:

- [**Bug Report**](https://github.com/londonaicentre/FLIP/issues/new?template=BUG-REPORT-FORM.yml) -- for reporting bugs and unexpected behaviour
- [**Feature Request**](https://github.com/londonaicentre/FLIP/issues/new?template=FEATURE-ISSUE-FORM.yml) -- for proposing new features or enhancements
- [**Task**](https://github.com/londonaicentre/FLIP/issues/new?template=TASK-ISSUE-FORM.yml) -- for work that is neither a bug nor a feature (chores, refactors, CI).
- [**Documentation**](https://github.com/londonaicentre/FLIP/issues/new?template=DOCUMENTATION-ISSUE-FORM.yml) -- for reporting documentation issues or proposing improvements to documentation.

### Project overview

FLIP is developed by the [London AI Centre](https://www.aicentre.co.uk/) in collaboration with Guy's and St Thomas' NHS Foundation Trust and King's College London. It is an open-source platform for federated training and evaluation of medical imaging AI models across healthcare institutions, while ensuring data privacy and security.

The FLIP repository is a mono-repo: it consolidates the Central Hub API, Trust APIs, UI, Docker deployment, **and**
the federated learning code (base library, FL services, and tutorials) for both FLARE and Flower. Both backends
are provisioned in-tree (gitignored) under `fl-services/<backend>/provision/`. See the single canonical
[repository layout](README.md#repository-layout) in the root README and the README within each area for details.

## Setting up the development environment

### Prerequisites

- A Linux development host; a CUDA-capable GPU is required for GPU-backed tutorials and training
- [Docker Engine](https://docs.docker.com/engine/install/) with Compose and Swarm mode. The trust
  slot-collision guard identifies a running stack's owning kit through Compose's
  `com.docker.compose.project.environment_file` container label (verified live on Compose v5.1.3);
  a Compose too old to record that label does not lose the protection — the guard fails closed,
  refusing the operation with an explicit "the kit that owns them cannot be identified" stop
- On a **shared host** (one Docker daemon, several developers) set `FLIP_INSTANCE=<name>` before your
  first `make up` and give the stack its own host ports (see `FLIP_INSTANCE` in
  [`deploy/AGENTS.md`](deploy/AGENTS.md#multi-instance-environment-variables)). Compose project names are
  daemon-global, so `make up`, `down` and the other hub targets refuse a project whose containers another
  checkout created (`ALLOW_FOREIGN_PROJECT=1` skips the check). `make down FLIP_INSTANCE=<name>` also removes
  the instance's networks: Docker's built-in address pools hold about 30 bridge networks per host and each
  instance takes six, so stacks removed any other way leave `make up` failing with *all predefined address
  pools have been fully subnetted* until `make remove-networks FLIP_INSTANCE=<name>` clears them
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
  on GPU hosts
- GNU Make, `jq`, and `curl`
- [Python 3.13](https://www.python.org/downloads/) and [uv](https://docs.astral.sh/uv/) **>= 0.10.0** —
  earlier uv cannot parse the `exclude-newer = "3 days"` cooldown (see
  [Dependency cooldown](#dependency-cooldown-supply-chain-protection)); it warns, ignores the setting and
  re-resolves `uv.lock` without any cooldown. `scripts/check-uv-version.sh` checks this at the two entry
  points that re-resolve a lockfile with your own uv — `make lock` and
  `fl-services/nvflare/provision/scripts/provision-network.sh`. It is not a global gate: a bare
  `uv sync`, `uv run --project` or `uv lock` run by hand is unguarded, so keep your uv current rather
  than relying on the check to catch you. (The `uv-lock` pre-commit hook is not a gap here — it pins its
  own uv and runs `uv lock --check`, which verifies and never rewrites.)
- [Node.js 24 LTS](https://nodejs.org/) (npm **>= 11.10**) for flip-ui work outside Docker (`npm ci`, lint, unit
  tests): earlier npm ignores `flip-ui/.npmrc`'s `min-release-age` without a word, so installs skip the cooldown
  (see [Dependency cooldown](#dependency-cooldown-supply-chain-protection)). The stack itself builds flip-ui in Docker.
- No AWS account for `make up`: sign-in is the local Keycloak, object storage the local RustFS container (see
  [Environment variables](#environment-variables)), and the two example Trusts' XNAT plugins are public upstream
  downloads that `make -C trust prepare-artifacts` fetches once, checksum-verified. The AWS CLI with SSO is only for
  the AWS-backed targets: the optional OMOP vocabulary load, FL kit uploads and `deploy/aws`
- [act](https://github.com/nektos/act) if you want to run GitHub Actions locally
- **GHCR login** — `make up` pulls the repo-built service images from GitHub Container Registry by default, so authenticate once with a PAT that has `read:packages`:
  ```bash
  echo "$GHCR_PAT" | docker login ghcr.io -u <your-github-username> --password-stdin
  ```
  Building everything locally instead (no GHCR access needed) is `make up BUILD=true` — see [Running the stack](#running-the-stack-pull-vs-build) below.

### Recommended IDE Setup

The file [`recommended_extensions.vsix`](recommended_extensions.vsix) contains a bundle of recommended VS Code
extensions for FLIP development. Install with:

```bash
code --install-extension recommended_extensions.vsix
```

Key extensions include:

- `ms-vscode-remote.vscode-remote-extensionpack` — connect to Docker containers and remote servers via SSH for in-container development, avoiding the need to rebuild images on every change
- Python linting/formatting (ruff, mypy)
- Docker tooling

Other useful tools:

- [Postman](https://www.postman.com/) — API testing
- [Homebrew](https://brew.sh/) — package manager for macOS/Linux

#### Open the multi-root workspace (not the folder)

FLIP is a monorepo of independent Python sub-projects, each with its own `.venv` and `pyproject.toml`. Open it via the
checked-in [`flip.code-workspace`](flip.code-workspace) — **File → Open Workspace from File…** — rather than opening the
repo root as a plain folder. The multi-root workspace lets Pylance use each folder's own interpreter and Ruff its own
config; for example, `nvflare` imports resolve only when `fl-services/nvflare/fl-api-base` is using its own `.venv`.
Opening the repo root as a single folder applies one interpreter (flip-api) to every file, so cross-project imports such
as `nvflare` show up as unresolved.

After opening, confirm the per-folder interpreter with **Python: Select Interpreter** (it prompts for the folder first,
then the `.venv`), and run **Developer: Reload Window** if an import is still flagged.

#### Coding-agent instructions (`AGENTS.md`)

This repo's instructions for coding agents live in [`AGENTS.md`](AGENTS.md), with one more in each tree that needs its
own (the table at the top of the root file lists them). `AGENTS.md` is the cross-tool standard and the only copy: there
is no `CLAUDE.md` beside any of them, and `.github/copilot-instructions.md` only points at it.

Claude Code reads `AGENTS.md` only from **version 2.1.277** onward, so check `claude --version` and upgrade if you are
behind. Three situations silently give a session **no project instructions at all** — no error, and nothing in the
output to say so:

- a Claude Code older than 2.1.277;
- the `instructionFiles` option set to `claude-md`, which turns the fallback off (`/config` → Project instructions). It
  is a user or organisation-managed setting and per-project settings are not read for it, so this repo cannot correct it
  for you;
- Claude Code older than **2.1.281** on Amazon Bedrock, or with telemetry disabled, which reads `CLAUDE.md` only.
  Upgrading fixes it.

One trap is worth knowing about, because it looks like nothing is wrong: *any* CLAUDE-named file takes the place of
`AGENTS.md`. Keep a personal `CLAUDE.md`, `.claude/CLAUDE.md` or `CLAUDE.local.md` at the root of your checkout (or
above it) and the root `AGENTS.md` is skipped — you lose the repo's main instructions in favour of your own notes. Keep personal instructions in `~/.claude/` instead of in the working copy.

### Python environment management

FLIP uses [UV](https://docs.astral.sh/uv) for all Python services. Each service has a `pyproject.toml` and a
`.python-version` file in its root directory.

To install dependencies for a service:

```bash
uv sync
```

To add a new dependency:

```bash
uv add <package-name>            # runtime dependency
uv add <package-name> --dev      # development-only dependency
uv add <package-name> --group <group>  # dependency in a named group
```

The `pyproject.toml` file is the source of truth for dependencies. The Python version in `.python-version` must match
the version used in the service's Dockerfile.

### Third-party container images (one registry per trust node)

Every image a trust node runs comes from `ghcr.io/londonaicentre/`: FLIP's own, and byte-identical copies of the
third-party ones (Grafana, Loki, Alloy, XNAT's Docker socket proxy, the chart's `uv` and `busybox` helpers) under
`ghcr.io/londonaicentre/mirror/`, listed with their digests in `trust/deploy/mirror-images.manifest` and pinned
`<name>:<tag>@<digest>` in the compose files, the Helm chart and the Ansible roles
(`scripts/tests/test_mirror_images.py` fails on drift). A site's proxy allowlist is by host name and cannot be
narrowed to FLIP's packages, so one registry is the smallest ask and the digest is the control. Never add a
`docker.io` image to anything a trust runs. To bump one: `docker buildx imagetools inspect <upstream>` for the new
digest, update the manifest line and every pin, then `gh workflow run mirror_images.yml --ref <branch>` (or
`make mirror-images` with a `write:packages` GHCR login) before the PR merges; CI checks the mirror on the PR and
copies on develop/main. Loki and Grafana are AGPL-3.0: each mirror package's description links to its upstream source.

### Dependency cooldown (supply-chain protection)

Recent npm and PyPI supply-chain attacks follow a consistent pattern: a maintainer's credentials are compromised, a
malicious release is published, the community detects it, and the package is yanked — usually within a few hours. To
keep poisoned releases out of FLIP's CI, developer machines, and Trust-side containers, FLIP enforces a **72-hour
cooldown** on dependency installs:

> No FLIP build, CI or local, may install a Python or JavaScript package whose release timestamp on its upstream
> registry (PyPI / npm) is less than 72 hours old. This applies to direct **and** transitive dependencies.

The policy is enforced through native package-manager configuration:

- **uv (Python)** — every `pyproject.toml` sets `tool.uv.exclude-newer = "3 days"`, so `uv lock` and `uv add` never
  resolve a release younger than 72 hours (the `uv.lock` records this as a rolling `exclude-newer-span`). The
  **Dependency Cooldown Check** job in [`secret-scanning.yml`](.github/workflows/secret-scanning.yml) runs
  `uv lock --check` on every project, failing CI if a lockfile drifts from its manifest or was generated under a
  wider `exclude-newer` window than the committed manifest allows.
- **npm (JavaScript)** — `flip-ui/.npmrc` sets `min-release-age=3`, so `npm install` refuses to resolve a release
  younger than 72 hours. This key was introduced in npm 11.10, so `flip-ui/Dockerfile` and the `test_flip_ui.yml`
  workflow use Node 24 LTS (which ships npm >= 11.10); Node 22 LTS bundles npm 10.x and silently ignores the key.
  `flip-ui/package.json`'s `engines` field asks for Node >= 24 and npm >= 11.10, so npm warns (`EBADENGINE`) on an
  older toolchain instead of dropping the cooldown unnoticed — develop against Node 24 locally to match CI. CI installs use `npm ci`, which fails on any `package-lock.json` / `package.json` mismatch. npm only
  enforces `min-release-age` at lockfile-write time (`npm install <pkg>`), not when installing from a pinned
  `package-lock.json`, so the npm cooldown rests on `.npmrc` rather than a CI gate.

There is no automated dependency-update bot wired into the repo today. Dependency bumps are hand-rolled PRs; the
two layers above (uv `exclude-newer` and npm `min-release-age` at install time, `uv lock --check` in CI) catch a
too-fresh package regardless of how it arrived in the lockfile.

The cooldown applies automatically when you run `uv add <package>` or `npm install <package>` — a release younger
than 72 hours is simply not selected. Run `make lock` to refresh every `uv.lock` after a dependency change.

#### Emergency override

For a genuine same-day patch of an active CVE, the cooldown can be bypassed for the single package that needs it:

- **uv** — add an `exclude-newer-package` entry under `[tool.uv]` for that package (for example
  `exclude-newer-package = { "<package>" = "<recent-timestamp>" }`) and re-run `uv lock --upgrade-package <package>`.
  The entry is committed, so the exception is visible in the pull request and `uv lock --check` still passes. To
  keep the exception narrow:
  - Set the timestamp just after the fixed release's upload time on PyPI, not to "now", so no later, uncooled release
    can get in.
  - Add a `constraint-dependencies` floor at the fixed version, so the fix stays in place once the override is gone.
  - Open an issue to remove the entry when the 72 hours are up. A fixed timestamp freezes the package at that date
    until someone removes it.

  The certifi and uv fixes in #1612 (removed in #1618) are a worked example.
- **npm** — run `npm install <package> --min-release-age=0`, which overrides the `.npmrc` setting for that one
  command.

Any override must be justified in the pull-request description. Use it only for security patches that genuinely
cannot wait 72 hours.

#### Security floors

Upgrading the lockfile clears a Dependabot alert; a floor keeps it cleared. Without one, a later `uv lock` that has to
re-resolve the package (because a new dependency caps it, say) can quietly pick a vulnerable release again. With one,
that `uv lock` fails instead. When you fix an alert:

- **Raise any floor the package already has** to the fixed version: a dependency specifier, a `[tool.uv]
  constraint-dependencies` entry, or an `overrides` entry in `flip-ui/package.json`.
- **Add one in any project that ships**, meaning a service image, an FL image, `flip-utils`, `flip-ui` or
  `trust/xnat/export-mask`. A transitive Python fix goes in `constraint-dependencies` with the advisory IDs beside it;
  a transitive npm fix goes in `overrides`.
- **Leave dev and docs tooling lock-only** (`docs/`, `deploy/aws/`, dev-only groups) unless the first rule
  applies. None of it ships.

`constraint-dependencies` is read only by uv. Every service and FL image installs from its uv lockfile (the Flower
`fl-base` through `uv export`), so a floor reaches those images through the lock. `trust/monailabel` is not a uv
project: it pins with `trust/monailabel/constraints.txt`, so a fix there goes into that file. A downstream `pip install flip-utils` sees only the
dependency specifiers, which is why a vulnerable direct dependency of `flip-utils` also needs its specifier raised.

### Environment variables

Environment variables for local development are defined in [`.env.development.example`](.env.development.example). This file uses
dummy/safe credentials for local use and **must not be used in production**. It centrally configures all services.

To get started, copy the example file:

```bash
cp .env.development.example .env.development
```

`make up` runs `make generate-fl-api-key`, which writes `FL_API_KEY` — the key flip-api presents to the FL
APIs — into the active env file (`MAIN_ENV_FILE`, default `.env.development`), and `make generate-keycloak-secrets`,
which writes the dev Keycloak's admin-console password (`KEYCLOAK_ADMIN_PASSWORD`) and its `flip-api-admin` client
secret (`KEYCLOAK_ADMIN_CLIENT_SECRET`) there too. It also runs `make generate-flower-hub-secrets`, which writes
`FLOWER_SUPEREXEC_SECRET` (shared by the Flower SuperLink and each run's ServerApp container) and
`FLOWER_SUPERVISOR_KEY` (what fl-api presents to the SuperLink's supervisor); they are only read when the stack runs
`FL_BACKEND=flower`.

#### Updating an existing checkout

These changes affect checkouts created before them. None is picked up automatically, because
`.env.development` and the trust kit files are gitignored and never rewritten for you.

| What changed | What to do |
| --- | --- |
| `NLB_SUBDOMAIN`, `AICENTRE_BUCKET_NAME` and `DEMO_*_PASSWORD` are commented out in `.env.development.example` | Nothing to do: the `scripts/check_env_vars.py` pre-commit hook no longer requires them, and a leftover line is harmless. A dev stack never reads the first two; set the demo passwords only to run `make demo-users`. |
| `FL_API_KEY` is new in `.env.development.example` | Nothing to do: the next `make up` mints it. Add an empty `FL_API_KEY=` line if `scripts/check_env_vars.py` asks for it. The FL APIs refuse every call without it, so a stack brought up by hand needs `make generate-fl-api-key` first. |
| `KEYCLOAK_ADMIN_PASSWORD` and `KEYCLOAK_ADMIN_CLIENT_SECRET` have no default any more | Nothing to do: the next `make up` mints both (it also replaces the old `admin` / `flip-dev-admin-secret` values if you had copied them in), and recreates Keycloak and flip-api with them. Like any Keycloak recreate, that drops users registered from the Admin Area. Until then, a compose command run by hand stops with `KEYCLOAK_ADMIN_PASSWORD must be set`; `make generate-keycloak-secrets` fixes it. The Keycloak admin console's password is now the value in your env file. |
| pgAdmin is on the hub network only | It reaches `flip-db` as before, but no longer a trust's OMOP database. Use the trust's loopback port from the host instead (`OMOP_DB_PORT` in the kit file, e.g. `psql -h 127.0.0.1 -p 5434`). |
| uv floor raised to **>= 0.10.0** | `uv self update` (or reinstall). Below the floor, `make lock` and the FLARE provisioning script refuse to run rather than silently re-resolving `uv.lock` without the cooldown. |
| Flower nets run each run on its own SuperLink lifetime (#2162) | Nothing to add to the env file: the next `make up` mints `FLOWER_SUPEREXEC_SECRET` and `FLOWER_SUPERVISOR_KEY`. **Re-provision the dev Flower kit** (`make -C fl-services/flower provision NET_NUMBER=<N>`, then re-register or restage the trusts' kits): the hub certificate now also names `fl-runtime-proxy-net-<N>`, which the ServerApp container verifies. Pull the new `flower-supernode` image on the trusts first, since the SuperNode now retries instead of exiting. `register-supernode-keys-net-<N>` no longer exists, and `FLOWER_SUPERLINK_NET_<N>_PORT` is no longer read. |
| `NUM_AVAILABLE_GPUS` defaults to `0` in the two shipped dev kit examples (`trust/.env.GSTT.development.example`, `trust/.env.KCH.development.example`) | Only those two pre-populated example kits were changed; the base template (`trust/.env.example`) that `make new-trust` scaffolds from still defaults to `1`, and an existing `trust/.env.<CODE>.<env>` keeps its own value regardless. On a GPU dev host, set `NUM_AVAILABLE_GPUS=1` in the kit to restore passthrough — `make up-trust` prints a warning naming the variable when it is zero, so this is not silent. |
| `MIN_CLIENTS` is removed everywhere (FLIP#1230) | Nothing to add. Delete the `MIN_CLIENTS=` line from your `.env.development` and from any `trust/.env.<CODE>.<env>` kit if you like — a leftover is ignored. The FL images no longer read it: the per-job quorum is the participating-trust count, which fl-api writes into every job (`min_clients = len(trusts)` on FLARE, `flip-min-clients` on Flower), so a hub-wide value could only ever veto a legitimate project (set to 3, a 2-trust project never starts) and never lowered anything. On stag/prod the `MIN_CLIENTS` GitHub environment variable is now unread and can be deleted. |

For the full local stack, replace every placeholder in these minimum groups before running `make up`:

| Group | Required development values |
| --- | --- |
| AWS region | `AWS_REGION` — what SigV4 signs with; the dev object store accepts any. `AWS_PROFILE` stays commented out unless you run an AWS-backed target (below) |
| Central Hub auth | `ADMIN_USER_PASSWORD` — the password of every seeded dev identity (the Keycloak realm imports it). Development signs in through Keycloak, the identity-provider container in `deploy/compose/compose.development.yml`, and nothing else: there is no `AUTH_BACKEND` to set (flip-api pins `keycloak` in development and `cognito` in staging/production) and no AWS account needed to sign in |
| Local secrets | `POSTGRES_PASSWORD`, a base64-encoded 32-byte `AES_KEY_BASE64` |
| Object store | Nothing: `FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME`, `FLIP_FL_RESULTS_BUCKET_NAME` and `FLIP_APP_BUNDLES_BUCKET_NAME` ship with working names, created in the local store at `make up` |
| FL kits (AWS, optional) | `AICENTRE_BUCKET_NAME` — only for staging/production kit uploads and kit staging onto an AWS node; leave it commented out for a local stack, since the two shipped dev kits are provisioned in-tree and never fetch it (see [What still needs AWS in development](#what-still-needs-aws-in-development)) |
| XNAT plugins | Nothing to set. Run `make -C trust prepare-artifacts` before the first `make up`, and again after a pull that changes `trust/xnat/artifacts.manifest`: it downloads the plugins from their public upstream URLs, checksum-verified, with no AWS access (see [`trust/xnat/README.md`](trust/xnat/README.md#plugins)) |

**Object storage needs no configuration in development** (FLIP#1291). `make up` starts `object-store`, an S3-compatible
[RustFS](https://github.com/rustfs/rustfs) container whose data directory is `./object-store/` (gitignored): a
top-level directory there is a bucket, so `make up` pre-creates one per bucket name before the store starts, the way
it pre-creates `jobs/`. flip-api and both fl-servers reach it through boto3's native `AWS_ENDPOINT_URL_S3` with
static dev keys, and the fl-apis through the presigned bundle URLs flip-api signs for it, so model uploads and
scanning, FL app bundles, training and results download run the same code as production, against a local store. `ls object-store/<bucket>/` shows the key tree
(each object in RustFS's own on-disk format); `http://localhost:9001` browses it (sign in with the two keys from
`deploy/compose/compose.development.yml`, `flip-dev` / `flip-dev-object-store` unless `OBJECT_STORE_ACCESS_KEY` /
`OBJECT_STORE_SECRET_KEY` are set); `make clean-object-store` empties it; a second stack moves `OBJECT_STORE_PORT` and
`OBJECT_STORE_CONSOLE_PORT` (and `OBJECT_STORE_DIR` if it must not share the directory). One detail is worth knowing: presigned URLs are signed for the host they will be
opened from — the browser's for `localhost:9000` (`S3_PUBLIC_ENDPOINT_URL`), the fl-api's for `object-store:9000`,
which is also the origin its bundle-fetch allow-list admits (`BUNDLE_URL_ALLOWED_ORIGINS`). The store's static keys
reach flip-api and the fl-servers as plain `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`, the only AWS credentials
the dev stack holds. Staging and production are unchanged: real S3 buckets, the task role, the regional endpoint;
the public endpoint is unset there, so every audience signs against the one endpoint.

**The dev hub mounts nothing from `~/.aws` and reaches no AWS service** — sign-in (Keycloak), email (console) and
object storage (RustFS) are all local, and so are the Trusts' XNAT plugins once `make -C trust prepare-artifacts` has
downloaded them from upstream. The AWS-backed *targets* — `deploy/aws`, FL kit uploads, the optional OMOP
vocabulary fetch — read `AWS_PROFILE` as before and are guarded by `make check-aws-access`, which `make up` no longer
runs. Authorised FLIP developers can use the shared development values for those; other deployers should create their own resources with the
[Central Hub deployment guide](docs/source/deploy-flip/deploy-central-hub.rst).

#### What still needs AWS in development

The step-by-step local-deployment walkthrough is
[`docs/source/deploy-flip/deploy-local-dev.rst`](docs/source/deploy-flip/deploy-local-dev.rst); this
table is the capability matrix behind it.

| Capability | Needs | Without AWS |
| --- | --- | --- |
| Hub: sign-in, email, model files, FL bundles, training, results | Nothing | Keycloak, the console email backend and RustFS are local |
| The example Trusts' XNAT plugins (first `make up`) | Nothing | `make -C trust prepare-artifacts` downloads them from upstream, checksum-verified |
| Building the XNAT images locally (`make -C trust/xnat build`) | Nothing | The build downloads the WAR and plugins from upstream the same way; most developers pull the published `xnat-*` images and never build |
| OMOP core vocabulary (`make -C trust/omop-db load-omop-vocab`, optional) | AI Centre developers: the `dev` AWS profile (`FLIPDeveloperAccess`, see [Setting up AWS access](#setting-up-aws-access)) | Request an export from [OHDSI Athena](https://athena.ohdsi.org/) under your own licences (UK editions via NHS TRUD) and load it as described in [`trust/omop-db/README.md`](trust/omop-db/README.md#the-core-vocabulary-bundle). `make up` never loads it: seeding loads the public DICOM vocabulary, so the shipped tutorials run, but cohort queries that join `omop.concept` for other vocabularies return nothing |
| Participant kits for remote or EC2 Trusts (`make -C trust/deploy/terraform/aws/ec2 stage-kit KIT=<CODE> KIT_BUCKET=<bucket>`, the `upload-kits-to-s3` / `upload-creds-to-s3` targets in `fl-services/<backend>/`) | `AICENTRE_BUCKET_NAME` | Not needed on one host: the two dev kits are provisioned in-tree |
| Testing SES or Cognito themselves | A staging environment | Not testable in development: flip-api pins `EMAIL_BACKEND=console` and `AUTH_BACKEND=keycloak` there |
| `deploy/aws` (Terraform, EC2 Trusts, hub deploys) | AWS credentials | — |

**Email needs no configuration in development** (FLIP#919). flip-api pins `EMAIL_BACKEND=console` in dev (`DevSettings` rejects `ses` at boot), which
logs the would-be message (recipient, template name, non-secret payload) instead of calling SES — so the access-request
and XNAT-credentials paths work with no SES identity, verified address or templates. Staging and production keep
`EMAIL_BACKEND=ses` and still require `AWS_SES_ADMIN_EMAIL_ADDRESS` / `AWS_SES_SENDER_EMAIL_ADDRESS`; the setting is
type-narrowed in `ProdSettings`, so the console backend cannot be selected there. Invitations are the identity
provider's own, not SES's: under the Keycloak backend (the only one dev accepts) dev has no mail server, so a user registered from the
Admin Area is given the shared dev password (`ADMIN_USER_PASSWORD`) as a temporary one (flip-api logs that it did,
never the password) — they sign in once with it, Keycloak's account console
(`http://localhost:8180/realms/flip/account`) asks for a new password (the UI links there when the sign-in answers
"Account is not fully set up"), then they sign in to FLIP. In staging and production the Cognito user pool sends
real invite and password-reset emails.

**Sign-in in development goes through Keycloak** (FLIP#919). `make up` starts a `keycloak` service that imports the
dev realm `deploy/keycloak/flip-realm.json` at every boot and keeps no volume. Sign in as any well-known dev identity
from `flip-api/src/flip_api/utils/constants.py` (e.g. `aicentreflip@gmail.com`) with `ADMIN_USER_PASSWORD`; roles are
granted by flip-api's boot seed as before. Keycloak's admin console is `http://localhost:8180/admin` (user `admin`,
password `KEYCLOAK_ADMIN_PASSWORD` from your env file; `KEYCLOAK_PORT` moves the host port). After
editing the realm run `make reset-keycloak` — the import skips a realm that already exists. Not available in-app under
Keycloak, because the browser uses the OIDC password grant, which has no equivalent: TOTP enrolment/challenge (keep
`ENFORCE_MFA=false`, which the dev compose sets — `true` only logs a warning and locks browser users out),
and forgot-password; use the Keycloak console for those. The admin "Reset password" button works (FLIP#1705): flip-api
re-sends the invitation, and with no mail server in dev sets the shared `ADMIN_USER_PASSWORD` as a temporary password. Everything else —
register, roles, enable/disable, MFA reset from the admin screen, projects, cohorts, uploads — works the same. Scripts
that sign in (`make e2e_smoke`, `make -C flip-api create_testing_projects`, `make seed-demo-projects`, `make demo-users`, `make capture-demo-project`,
the demo recorder) go through the configured provider, so they need no AWS session either. Details:
[`deploy/keycloak/README.md`](deploy/keycloak/README.md).

Trusts are registered on the **running hub** with `make register-trusts` (shipped dev roster) or
`make register-trust KIT=<CODE>` (one trust), which inserts each `trust` row (with its
`api_key_hash`), claims an FL kit slot, and fills that trust's kit file `trust/.env.<CODE>.<env>`
carrying `TRUST_API_KEY` and `TRUST_INTERNAL_SERVICE_KEY`. `make up` runs `register-trusts`
automatically once the hub is up.

`make rotate-trust-keys KIT=<CODE>` reissues an already-registered trust's two keys in place and
rewrites the same kit file. The trust keeps its id, its code and its FL kit slot. The new API key is
staged (FLIP#1714): the hub accepts the old and the new key until the trust first calls it with the
new one, which retires the old one, so the trust stays online until its containers are recreated
from the new kit. An unused new key stops working after `TRUST_KEY_ROTATION_GRACE_DAYS` (default
14). `REVOKE_OLD=1` is the cutover for a leaked key: the hub refuses the old key as soon as the
rotation commits, and the trust is offline until it runs on the new kit. On a Compose trust,
`make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>` rotates only the
trust-internal service key, which the hub never checks.

A trust added with **Add Trust** in the UI has no keys until its kit is first downloaded from its
card, by its Trust Admin or a hub admin (FLIP#1852). On a stag/prod Docker Compose trust host,
`make -C trust install-kit FILE=<downloaded file> [HUB=stag] [KIT=<CODE>] [DELETE=1]` decrypts the
download (it prompts for the passphrase), creates or updates `trust/.env.<CODE>.<env>` and stages
the FL files under its `FL_KIT_DIR`. flip-api finds the FL kits through `FL_KITS_URI`; the dev
compose sets it to the mounted `FL_PROVISIONED_DIR`.

For an on-prem trust, `make onboard-onprem-trust KIT=<CODE>` checks the same kit
that `up-onprem-trust` and `upgrade-onprem-trust` use: `trust/.env.<CODE>.<env>`, resolved by
`deploy/env_mode.mk`'s `kit_file`. These root wrappers default to
`HUB=prod`; pass `HUB=stag` for the staging hub.
The checklist delegates to `make -C trust onboard-onprem-trust`, which passes its
resolved `KIT_FILE` to the script. A direct script invocation can use `--kit-file PATH`.

After bring-up, `make check-onprem-trust KIT=<CODE>` checks the running stack and writes a report
under `build/checks/`; `up-onprem-trust` and `upgrade-onprem-trust` end with it (on an EC2 node, `make check-node` in
`trust/deploy/terraform/aws/ec2`, which that root's `deploy` and `upgrade` end with). It is
`make -C trust check-node`, the Compose form of the checks `make -C trust/deploy/helm selftest` runs
(`trust/deploy/scripts/node_checks.py`).

Docker services receive these variables via the `env_file` directive in the
compose file — avoid hardcoding values in Dockerfiles or compose files directly.

**Authentication environment variables:**

- `TRUST_API_KEY_HEADER` — HTTP header name for trust-to-hub authentication.
- `TRUST_KEY_ROTATION_GRACE_DAYS` — how long a staged rotated trust key may stay unused before the
  hub drops it (default 14). Read from the env file by the development compose only; a deployed hub
  has no Terraform passthrough for it and uses the default.
- `TRUST_API_KEY` — single per-trust plaintext API key. Lives only in that trust's kit file
  (`trust/.env.<CODE>.<env>`), written by `make register-trusts`; never on the hub.
- `FL_API_KEY` — the key flip-api sends to every FL API (`fl-api-net-N`) in the `FL_API_KEY_HEADER` header
  (default `X-FL-API-Key`, a code default on both sides that no compose file or ECS task passes);
  every FL API route but `/health` requires it. Minted by `make up`; on ECS a
  Secrets Manager field.
- `TRUST_INTERNAL_SERVICE_KEY_HEADER` — HTTP header name for trust-internal service auth (default
  `X-Trust-Internal-Service-Key`). Sent by every caller (trust-api, imaging-api, fl-client) on every
  call to imaging-api or data-access-api.
- `TRUST_INTERNAL_SERVICE_KEY` — single per-trust plaintext key, in that trust's kit file
  (`trust/.env.<CODE>.<env>`), minted by `register_trust`. Read by every trust-internal container. The hub
  mints it at registration and returns it once, and never stores it. Distinct from the per-job credential
  that protects fl-server → flip-api on the Central Hub. See the [public security model](docs/source/security.rst#trust-internal-service-authentication).

FL clients (trust side) intentionally do **not** receive Central Hub API credentials. Only the fl-server (on the Central
Hub) communicates with flip-api. FL clients relay metrics and exceptions to the fl-server, which forwards them.

**FL-specific environment variables:**

- `FL_PROVISIONED_DIR` — path to the FLARE or Flower provisioned workspace, derived per-backend by `deploy/fl_backend.mk` from `FL_BACKEND`. The Makefile automatically converts this to an absolute path (Docker requires absolute paths for volume mounts). This directory contains certificates, keys, `fed_client.json`, and other files generated during provisioning for each network. Both are now provisioned in-tree (gitignored): FLARE at `fl-services/nvflare/provision/workspace-dev`, Flower at `fl-services/flower/provision/creds`.
- `FL_API_PORT` — port for FL API services (default: `8000`).
- `HUB_BIND_ADDRESS` — address the hub composes publish host ports on (default `127.0.0.1`; set `0.0.0.0` to publish on every interface). Trust kits have `TRUST_BIND_ADDRESS` for the same purpose.

### Setting up AWS access

Some services (e.g. `flip-api`) interact with AWS via `boto3` in staging and production. In development none
of them does: sign-in is the local Keycloak, email the console backend and object storage the local RustFS
container, so the hub needs no AWS credentials (FLIP#919, FLIP#1291), and the example Trusts' XNAT plugins
are public upstream downloads (FLIP#1292). AWS SSO is needed only for the optional OMOP vocabulary fetch, FL kit
uploads and the `deploy/aws` targets, which `make check-aws-access` guards.

AI Centre developers: the vocabulary needs only the `dev` profile, whose `FLIPDeveloperAccess` role can read the
vocabulary bucket and nothing else. Add it to `~/.aws/config` as in Step 3 of
[`deploy-local-dev.rst`](docs/source/deploy-flip/deploy-local-dev.rst), then
`aws sso login --sso-session FLIP_LZA`.

Otherwise, configure AWS SSO:

```bash
aws configure sso
```

For headless/SSH environments, use the device authorization flow:

```bash
aws configure sso --use-device-code
```

Log in to AWS in a new terminal session:

```bash
aws sso login --profile <your-profile-name>
```

To avoid specifying the profile name on every command:

```bash
export AWS_PROFILE=<your-profile-name>
```

### GitHub Secrets for CI

Test workflows need no secrets beyond `CODECOV_TOKEN`: the credentials of their throwaway stacks are generated per
run, so they behave the same on a pull request from a fork. Deployments read GitHub environment secrets. See
[.github/SECRETS.md](.github/SECRETS.md) for the complete list and how to add one.

### Running the CI pipeline locally

To debug failing CI jobs without pushing, use `act` (requires Docker):

```bash
make ci
```

This runs all jobs defined in `.github/workflows/` locally.

### CI checks on forks

Contributors work from a [fork](#the-contribution-process), and a fork's CI runs with the fork's own `GITHUB_TOKEN`
and **without** the upstream repository secrets. Workflows that **publish or deploy** therefore cannot run on a fork —
they would only ever fail trying to reach `londonaicentre`-owned resources — so each is guarded with
`if: github.repository == 'londonaicentre/FLIP'` and shows up as **skipped** (neutral, not a red failure) on fork
pushes. These are:

- **Image publishing** — `Build and Push FLARE/Flower FL Docker Images`, and the `orthanc`, `xnat-*`, `flip-api`,
  and `trust-*` GHCR build-and-push workflows.
- **Releases** — `release.yml` and `release-pypi.yml` (git tags, GitHub releases, PyPI publishing).

Everything that **validates** your change still runs, and a red result is a real failure to fix: lint,
type-checking, unit and integration tests, docs, Terraform validation, Helm tests, and secret scanning.
Coverage upload to Codecov is non-blocking (`fail_ci_if_error: false`), so a missing `CODECOV_TOKEN` on your fork
never fails an otherwise-green job.

**No workflow uses `pull_request_target`.** That trigger runs in the upstream repository's context, with its
write token and secrets, for a run any fork PR can start, so a workflow on it that checks out or runs anything
from the PR hands both to the PR's author. From 2 December 2026 GitHub blocks the trigger in public repositories
unless an org Actions policy allows it
([changelog](https://blog.github.com/changelog/2026-12-02-github-actions-will-block-pull-request-target-by-default-in-affected-public-repo/)).
Our one use, a bot that titled each PR after its issue and copied the issue's acceptance criteria into a comment,
was removed instead of allowed (FLIP#2257): an allow policy would have to stay safe through every later edit of
that file, and the bot did not earn it. So a fork PR never gets a write token from our CI, and a workflow that
needs to write to fork PRs is a design question for an issue, not a workflow edit.
`.github/tests/workflows/test_no_pull_request_target.py` fails if the trigger comes back.

### Why a test suite shows as skipped

Skipped is also the normal result for a service test suite your change does not touch. On a PR into `develop` the
service workflows in `GATED_WORKFLOWS` (`scripts/tests/test_pr_paths_changed.py`: `test_flip_ui.yml`, `test_flip_api.yml`,
the trust service suites, `test_snowflake_specs.yml` and `local_auth_smoke.yml`) still start, but each gates its jobs on
[`pr_paths_changed.yml`](.github/workflows/pr_paths_changed.yml), which runs the suite only when a changed file
matches the paths that workflow covers — the same list as its push `paths:` filter, plus the gate itself. A PR into
`main` always runs everything. So a `flip-ui`-only change legitimately shows the six trust and flip-api suites as
skipped, and that is not a fork restriction, a missing check, or something to re-run: check the `changes / decide`
job, which prints the file that matched or the number of files that did not.

Two consequences worth knowing. A suite skips only if **none** of its paths matched, so if you believe your change
affects a suite that skipped, the fix is to add the path it consumes to that workflow's list — in **both** copies,
or `scripts/tests/test_pr_paths_changed.py` fails. And because the gate reads the PR's own file list, editing the
gate re-runs every suite.

### Checkov security lint (Terraform)

`validate_terraform.yml` carries a `Checkov Security Lint` job (FLIP#1052 + the FLIP#1058 triage) alongside
`fmt`/`validate`: a curated checkov check list runs statically over `deploy/aws/**` and **fails the
PR's CI** on a regression. It covers IAM policy content — overly-broad statements such as a wildcard `Resource`/`Action` on a
restrictable data-access action, data exfiltration or privilege-escalation shapes, on both policy syntaxes
(`data "aws_iam_policy_document"` blocks and `jsonencode()` policies) — plus a small promoted set of
infrastructure-posture checks (IMDSv2-only EC2, module version pinning, HSTS, WAF Log4j rule, SSM/KMS posture).
No cloud credentials are needed, and checkov already knows which AWS actions support no resource-level scoping
(e.g. `ssmmessages:*`, `ec2:Describe*`) — those wildcards pass without ceremony. Run it locally with
`make checkov-lint`, from the repo root or `-C deploy/aws`, or with `make -C deploy/aws lint`,
which also runs terraform fmt and tflint (both must be installed). None needs the gitignored deploy env files.

Deliberate breadth or posture is acknowledged **in-code, with a rationale**, never by weakening the check list:
put `# checkov:skip=<CHECK_ID>:<why this is deliberate>` inside the flagged resource/data block. The check
list — including the classes triaged in FLIP#1058 and deliberately *not* promoted — lives in
`deploy/aws/scripts/checkov_lint.sh`, which self-tests against a canary fixture before scanning so a
broken checkov install can never produce a vacuous green. The script's own guards (version pin, unknown check
IDs, skip rationale, canary) are regression-tested by `deploy/aws/scripts/tests/test_checkov_lint.sh` with `checkov` stubbed,
run by the same workflow's `Deploy script tests` job.

### Snowflake trust roots (Terraform)

The trust's Snowflake infrastructure is **three** roots with **separate state** (FLIP#1581, epic
FLIP#1589), neither holding hub credentials:

| Root | Tier | Applied by | When |
| --- | --- | --- | --- |
| `trust/deploy/terraform/snowflake-identity` | identity | the account's user administrator (`USERADMIN` or `ACCOUNTADMIN`) | once, before the other two |
| `trust/deploy/terraform/snowflake-platform` | break glass | a **person** user with **MFA**, `ACCOUNTADMIN`, or the role that owns objects with `account_admin = false` | rarely, by hand, never in CI |
| `trust/deploy/terraform/snowflake` | workload | `FLIP_<CODE>_DEPLOY_USER` (`TYPE = SERVICE`, key pair) | every deploy |

The identity root creates the six `FLIP_<CODE>_*` roles, the role hierarchy and the deploy
`SERVICE` user. The platform root creates the account's security objects: the egress integration, the account
network/password/session policies, the event table and `EVENT_TABLE` parameter, the resource
monitor and the trust warehouse it is attached to (assigning a monitor needs `ACCOUNTADMIN`), and
the single account-level grant in the whole design, exactly `CREATE DATABASE`,
`CREATE COMPUTE POOL`, `EXECUTE TASK`. The workload root creates the
trust database and schemas, the compute pools, the image repository, the SSE
stages, the nightly pool-suspend task and the grants on those objects. `FLIP_<CODE>_ADMIN` is
retired; the platform README carries the migration for an account bootstrapped with it.

Targets are the same in all three directories:

```bash
make -C trust/deploy/terraform/snowflake lint              # tofu fmt, tofu validate, tflint, checkov
make -C trust/deploy/terraform/snowflake test              # the credential-free pytest guards
make -C trust/deploy/terraform/snowflake plan              # needs terraform.<env>.tfvars and Snowflake credentials
make -C trust/deploy/terraform/snowflake apply             # shows the plan and asks before applying
make -C trust/deploy/terraform/snowflake-identity plan apply   # once, first: shows the plan and asks
make -C trust/deploy/terraform/snowflake-platform lint
make -C trust/deploy/terraform/snowflake-platform test
make -C trust/deploy/terraform/snowflake-platform apply    # prints a BREAK GLASS banner and asks twice
```

`lint` and `test` need nothing but `tofu` (or `terraform`), `tflint`, `uvx` and `uv`; they are what
`validate_terraform_snowflake.yml`'s `Snowflake <root> static checks` matrix runs. The guards pin the
invariants no plan can show without an account. In the workload root: no `snowflake_account_role`,
no user, no integration, no network/password/session policy, no account parameter and no
`on_account` grant (all of those belong to the platform root), plus no grant to `PUBLIC`,
server-side encryption on every stage, and auto-suspend on every compute pool. In the platform
root: the deploy role receives exactly those four account privileges and no others, the
break-glass identity authenticates with MFA, and no password, passcode or key is ever a Terraform
variable. Read both READMEs before changing either: secrets are written by `make sync-kit`
(FLIP#1582), never by Terraform.

### TFLint (Terraform)

`validate_terraform.yml` also runs **tflint** over `deploy/aws` — the bundled `terraform` ruleset
(recommended preset) plus the AWS ruleset, configured in `deploy/aws/.tflint.hcl`. It catches what
`terraform validate` accepts: a variable nothing reads, a module with no provider version constraint, an AWS
argument value the API would reject at apply time. Every directory holding `.tf` files is linted on its own, so
a module is checked even where no root calls it. Run it locally with `make tflint-lint` (repo root or
`-C deploy/aws`, or as part of `make -C deploy/aws lint`); it needs tflint at the version
pinned in `deploy/aws/scripts/tflint_lint.sh` (release binaries on GitHub — Homebrew no longer
packages it) and downloads the pinned AWS ruleset plugin on first run.

A deliberate exception is acknowledged in-code with `# tflint-ignore: <rule_name> # <why>` on the line above the
flagged block, never by disabling the rule in `.tflint.hcl` (the rationale needs that second `#`: any other
separator, such as `-- why`, makes tflint ignore the annotation). Removing an unused root variable means
removing its whole input chain too: the `TF_VAR_` export in `deploy/aws/Makefile`, the key in
`deploy/aws/scripts/compose-ci-env.sh`, the three Terraform workflows' `env:` lines and
`deploy/aws/scripts/reconcile_ci_env.py` — and
deleting the GitHub environment variables only after that PR merges. Like checkov's, the script self-tests
against a canary fixture, and its guards are regression-tested by `deploy/aws/scripts/tests/test_tflint_lint.sh`.

### Azure trust node checks (Terraform)

`trust/deploy/terraform/azure` (FLIP#1390) carries its own credential-free checks: `make -C trust/deploy/terraform/azure test`
runs `terraform test` with a mocked `azurerm` provider in every root and module plus the static pytest guards, and
`make -C trust/deploy/terraform/azure lint` runs `terraform fmt`, tflint with the azurerm ruleset, and checkov's full
Azure check set (`make -C trust/deploy/terraform/azure checkov` alone, through `uvx` at the AWS lint's pinned version).
CI runs both in the "Azure node checks" job of `validate_terraform_azure.yml`. The static guards enforce the cost and safety
rules a plan cannot show: no target skips Terraform's confirmation, every provider block and `az` call names the
subscription explicitly, no real subscription or tenant IDs in tracked files, no inbound NSG rules, and the VM's NIC
always behind its own NSG. Deliberate checkov or tflint exceptions are written in-code with a reason, as for AWS; a `checkov:skip` without
one fails the lint.

### Secret scanning (detect-secrets)

Two scanners run on every PR. TruffleHog (`--only-verified`) fails only on a credential it can confirm is live.
detect-secrets is the structural one — it flags anything *shaped* like a secret (keyword assignments, high-entropy
strings, JWTs, basic-auth URLs) — and since FLIP#1215 **CI enforces it**: the `Detect Secrets Scan` job runs
`detect-secrets-hook --baseline .secrets.baseline` over every tracked file (lockfiles excluded), the same entry
point and version (`1.5.0`) as the pre-commit hook, and fails on any finding the baseline does not already carry.
Before that the job ran a bare `detect-secrets scan`, which prints a report and cannot exit non-zero, and the
pre-commit CI job ran the hook with `|| true` — so nothing ever failed and ~110 unbaselined test literals had
accumulated. A stale baseline (an entry whose line moved or whose literal disappeared — hook exit 3) also fails
the job, with the rewritten baseline in the log: commit the rewrite deliberately rather than let coverage rot.
The hook re-serialises the whole file when it rewrites it, so `.secrets.baseline` is committed in the hook's own
key order (`version`, `plugins_used`, `filters_used`, `results`, `generated_at`, `indent=2`); a rewrite then
diffs only the moved `line_number`s and `generated_at`, and that is the expected shape when an unrelated edit to
a baselined file (a Cypress fixture, say) shifts its lines.

Locally the pre-commit hook scans only the files in the commit being made, so it will flag a dummy value the
first time you touch a file that already contains one. To allowlist a false positive:

1. **Inline pragma, preferred** — append `# pragma: allowlist secret` (YAML, Python, shell, Make) or
   `// pragma: allowlist secret` (TypeScript) to the line. Where that would push a Python line past 120 columns,
   put `# pragma: allowlist nextline secret` on its own line directly above instead (nothing else may precede
   it on that line). The comment documents the decision next to the value, survives edits, and needs no baseline
   entry.
2. **Baseline entry** — only for files that cannot carry a comment (JSON fixtures). Run
   `uvx --from detect-secrets==1.5.0 detect-secrets scan <file>` and copy that file's `results` entries into
   `.secrets.baseline` with `"is_secret": false`, keeping the hook's key order above. Never run a bare
   `detect-secrets scan --baseline .secrets.baseline` and commit the result — it re-derives every repo-wide finding
   and buries the real change — and never add entries for gitignored files.
3. **Filter** — for a whole class of false positives (Alembic revision ids, Excalidraw element ids) add a
   `should_exclude_line` / `should_exclude_file` pattern under `filters_used` in the baseline, as the existing ones do.

Whatever you allowlist must be a value that is safe in a public repository: a documented mock credential
(`minioadmin`, `test-*`, `plain-api`), a synthetic token, or a recorded response whose issuer and accounts are
confirmed gone (the 2022 Cognito fixtures under `flip-ui/test/cypress/fixtures/auth/` are baselined on that
basis — say so in the PR). Prefer a synthetic fixture for anything new; a recording of a live system is not a
false positive.

### Running the stack (pull vs. build)

In development (`HUB` unset), `make up` **pulls** the repo-built service images
(`flip-api`, `trust-api`, `imaging-api`, `data-access-api`, `orthanc`, `omop-db`) from GHCR
instead of building them — each carries `image:` + `pull_policy: always` in the dev
compose, and your local `src/` is bind-mounted on top, so editing a `.py` still
hot-reloads against the pulled image. Startup is fast and matches the published
`:stag` artifact's environment.

```bash
make up                # pull GHCR images (default; requires `docker login ghcr.io`)
make up BUILD=true     # rebuild the repo-built services from local source instead
```

Use `BUILD=true` when you've changed **dependencies** (`uv.lock`/`pyproject.toml`),
system packages, or a `Dockerfile` — those live in the image layer, so a plain
`make up` (which pulls) won't pick them up. `flip-ui` always builds locally (it has
no GHCR image). `BUILD=true` also builds `omop-db` and the XNAT images (the latter
deployed at the local-only `:dev` tag, so the swarm cannot swap them for the registry's;
a second stack on the same host passes its own with `XNAT_TAG=<tag>`).
Stag/prod (`HUB=stag|prod`) are unaffected: they run the prod
compose with baked images and no bind-mounts.

## The contribution process

*Fork the repository before making changes* [Learn how to fork](https://help.github.com/en/github/getting-started-with-github/fork-a-repo). All contributions to the `develop` branch must be made via pull requests. This allows us to review your changes and ensure they meet our quality standards before merging them into the main codebase.

*Pull request early*, *commit often*. Don't wait until your changes are perfect before creating a pull request.
Commit your changes in small, logical chunks with clear commit messages. This makes it easier for reviewers to understand your changes and provide feedback.

We encourage you to create pull requests early. It helps us track the contributions under development, whether they are ready to be merged or not. [Create a draft pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/changing-the-stage-of-a-pull-request) until it is ready for formal review.

### Preparing pull requests

To ensure code quality, FLIP relies on linting tools ([ruff](https://docs.astral.sh/ruff)), static type analysis ([mypy](https://github.com/python/mypy)), as well as a set of unit and integration tests.

This section highlights all the necessary preparation steps required before sending a pull request. To collaborate efficiently, please read through this section and follow them. Make sure you configure your coding environment to follow the configurations in the `pyproject.toml` files so these are automatically enforced.

- [Checking the coding style](#checking-the-coding-style)
- [Unit testing](#unit-testing)
- [Signing your work](#signing-your-work)

#### Checking the coding style

FLIP uses [ruff](https://docs.astral.sh/ruff) for both linting and formatting. The ruff configuration is defined in the `pyproject.toml` file at the root of the repository and in each service directory.

The project-wide ruff rules are:

```toml
[tool.ruff]
line-length = 120
target-version = "py313"

[tool.ruff.lint]
preview = true
select = ['I', 'F', 'E', 'W', 'PT', 'UP006', 'UP007', 'UP035', 'UP042', 'UP045']
```

We also use [mypy](https://github.com/python/mypy) for static type checking.

Before submitting a pull request, ensure all linting passes by running the following commands from the relevant service directory:

```bash
# Run linting with auto-fix
uv run ruff check . --fix

# Run type checking
uv run mypy .
```

CI also runs `ruff check` and `ruff format --check` over every tracked Python file ([`lint_python.yml`](.github/workflows/lint_python.yml)). It is the only lint for the files outside a service directory — `scripts/`, `deploy/aws/`, `trust/deploy/`, `.github/tests/`, `docs/`, `fl-apps/` and the rest — and the only format check covering the whole repo. It never auto-fixes, so a fixable error fails it even where a service's own `make test` would have fixed it silently. Reproduce it from the repository root, with ruff pinned to the version CI uses:

```bash
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 check --force-exclude
git ls-files -z -- '*.py' '*.pyi' | xargs -0 uvx ruff@0.14.7 format --check --force-exclude  # drop --check to apply
```

Format with that pinned version rather than whatever ruff your editor bundles: the formatter's style changes between releases, and a different version can rewrite lines CI considers clean. flip-api's autogenerated Alembic revisions are excluded from both checks (`flip-api/pyproject.toml`), so a fresh `make migration` needs no reformatting.

Most services have a `Makefile` with a `test` target that runs linting, type checking, and tests in sequence. For example, from a Python service directory:

```bash
make test
```

The `flip-ui` service uses `make unit_test` (Vitest) instead of `make test`.

Documentation follows the [Google style guide](https://google.github.io/styleguide/pyguide.html) for Python docstrings.

If your PR contains code inspired by other code bases, you MUST inform us in your PR so we can add proper references to the original code and evaluate whether it can be incorporated into our License framework.

#### Unit testing

*If it's not tested, it's broken*, so all new functionality should be accompanied by an appropriate set of tests. Existing tests throughout the services can serve as examples.

FLIP uses [pytest](https://docs.pytest.org/) for testing and [coverage.py](https://coverage.readthedocs.io/) for measuring code coverage.

Tests are located within each service's directory (e.g. `flip-api/tests/`, `trust/trust-api/tests/`). Test file names follow the `test_[module_name].py` or `[module_name]_test.py` convention.

To run tests for a specific service, navigate to the service directory and run:

```bash
uv run pytest --tb=short --disable-warnings --cov=src/ --cov-report=html --cov-report=term-missing
```

Or use the Makefile shorthand:

```bash
make test
```

This will run ruff, mypy, and pytest in sequence. The coverage report is generated in HTML format in the `htmlcov` directory.

To run unit tests across all services in the main repository from the root:

```bash
make unit_test
```

`make tests` is a narrower target that runs `flip-ui` unit and Cypress e2e tests followed by the full `flip-api`
test suite (ruff, mypy, and pytest).

For the FL base library in `flip-utils/`, unit tests can be run either directly with pytest or via the shipped
Makefile target, which runs the same ruff → mypy → pytest sequence as the other services (and as the
`flip-tests` job in `unit-tests.yml`):

```bash
cd flip-utils && uv run pytest tests/unit -s -vv
# or:
make -C flip-utils unit-test   # ruff --fix + ruff format --check + mypy + pytest with coverage
make -C flip-utils mypy        # type check only
make -C flip-utils format      # apply ruff format (format-check: check only)
```

See [`flip-utils/README.md`](flip-utils/README.md) for the FL package's tests, and
[`fl-services/nvflare/README.md`](fl-services/nvflare/README.md) for provisioning FL networks.

**Kubernetes chart testing**: The K8s Helm chart at `trust/deploy/helm/` can be tested with:

```bash
# Lint + render + schema validation
make -C trust/deploy/helm test

# Render all FL backend variants
make -C trust/deploy/helm template-all-backends

# Validate rendered templates against K8s schema (requires kubeconform)
make -C trust/deploy/helm validate

# Place this trust's FL participant kit onto the node, BEFORE deploying
make -C trust/deploy/helm stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<kit dir> KUBE_CONTEXT=<ctx>

# The OMOP core vocabulary (FLIP#923): download it on this host (AI Centre bucket access, your
# AWS CLI profile; otherwise an OHDSI Athena export), then place the folder onto the node (omop-vocab/
# under the kit's FLIP_DATA_ROOT, else /opt/flip/omop-vocab) and set OMOP_VOCAB_DIR in the kit to the
# path stage-vocab printed (sync-kit turns it into omopDb.vocabLoad.hostPath; without it no load runs)
make -C trust/deploy/helm download-vocab
make -C trust/deploy/helm stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<folder> KUBE_CONTEXT=<ctx>

# Regenerate k8s-trust-<KIT>.yaml from the kit (validates its governance document, FLIP#1259)
# without patching the cluster Secret; deploy-trust-k8s KIT= runs it first
make -C trust/deploy/helm sync-kit-override KIT=<CODE> HUB=<env>

# Against a live cluster: drive a real C-STORE through the PACS and read XNAT's
# receiver log (a C-ECHO cannot see an importer crash — FLIP#1228). Exits 0 pass, 1 fail,
# 2 inconclusive (arrival-time-only evidence while received.log exists and stayed silent);
# the Make target turns 2 into a loud warning rather than a failure.
make -C trust/deploy/helm smoke-cstore

# On a managed node pool (AKS, FLIP#1390): put the slot's FL kit in a Secret for
# flClient.kit.source=secret, and layer values-aks.yaml with PLATFORM_VALUES= (or the kit
# file's K8S_PLATFORM_VALUES, which every deploy and upgrade of that KIT then applies)
make -C trust/deploy/helm kit-secret KIT_SRC=<slot kit dir> KUBE_CONTEXT=<ctx>

# Automatic upgrades (FLIP#1644): ConfigMap release records, the trust Secret applied outside the
# release (apply-trust-secret, run by deploy-release), the agent on. Or K8S_AUTO_UPGRADE=true in the
# kit. Refused while the release is still recorded in Secrets (release_driver.py --deploy-driver).
make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> AUTO_UPGRADE=1

# The trust self-test against the deployed release (FLIP#1390): services ready, FL kit, API
# health, OMOP/Orthanc seeded, Orthanc auth, a real C-STORE, a dcm2niix conversion, FL client
# steady; writes a JSON + markdown report under build/selftest/ and needs no hub
make -C trust/deploy/helm selftest KUBE_CONTEXT=<ctx>

# NVFLARE job pods: not needed since v0.16, the launcher builds each project's study entry at launch
# (FLIP#1678); this writes only the operator's study file
make -C trust/deploy/helm sync-project-studies KUBE_CONTEXT=<ctx>

# Auto-upgrade trusts: run one agent tick now instead of waiting for the hourly one (DRY_RUN=1: decision only)
make -C trust/deploy/helm upgrade-agent-tick KUBE_CONTEXT=<ctx> DRY_RUN=1
```

`make -C trust/deploy/helm deploy` (and `deploy-trust-k8s`) take `HELM_TIMEOUT` (default
`30m`), the single budget for every wait on the `xnat-init` job — the Helm hook wait in
`deploy` and the `kubectl wait` in `xnat-init` alike. Raise it per site
(`HELM_TIMEOUT=45m`) rather than editing the Makefile; set below the job's real duration
it reports a Helm timeout *after* the new pod spec has been applied, which reads as a hook
failure rather than an un-deployed chart.

`stage-kit` is a prerequisite of deploying with `flClient.enabled`: the chart never fetches
the kit (a trust holds no FLIP AWS credentials), so `flClient.kitHostPath` must already exist
on the node. It reads the backend from the kit's own shape and chowns to that backend's uid.
The previous `make patch-aws-creds` target is gone along with the chart's in-cluster S3 fetch;
see ["Upgrading: the chart no longer fetches the FL kit"](trust/deploy/helm/README.md#upgrading-the-chart-no-longer-fetches-the-fl-kit) in the K8s README for the full list of
removed values.

The chart has a `check_status.py` smoke test script (which also checks that XNAT on each running
xnat-web pod lists every plugin and answers its DQR route), a `scripts/smoke-cstore.sh` DICOM ingest
smoke, and a `sync_k8s_kit.py` script that syncs a registered trust's kit file (hub registration
itself still goes through `register_trust` / `make register-trusts`) into the chart's Kubernetes
Secret and a Helm values override. See the [K8s README](trust/deploy/helm/README.md) for details.

**Snowflake (SPCS) node testing**: The Snowflake shape of the trust node at
`trust/deploy/snowflake/` is tested entirely offline - no Snowflake account, no
credentials, no network:

```bash
# Spec guards (no public endpoints, no secret literals, the per-service secret map,
# the fl-client's read-only kit and net-N-only images mount, block volumes only for
# xnat-db and orthanc, resource limits everywhere) plus the sync-kit guards, which
# drive a fake `snow` binary and assert no secret value reaches argv or any log
make -C trust/deploy/snowflake test

# Print the deploy SQL instead of running it. Every Snowflake target takes DRY_RUN
make -C trust/deploy/snowflake up KIT=<CODE> HUB=<env> SNOW_CONNECTION=<name> DRY_RUN=true

# The whole node, in the order a first deploy uses it, and the three roots it depends on
export SNOW_CONNECTION=<name>   # a `snow connection add` entry; required, no default
make -C trust/deploy/snowflake render KIT=<CODE> HUB=<env>
make -C trust/deploy/snowflake mirror-images KIT=<CODE> HUB=<env>
make -C trust/deploy/snowflake sync-kit KIT=<CODE> HUB=<env>
make -C trust/deploy/snowflake up KIT=<CODE> HUB=<env>
make -C trust/deploy/snowflake selftest KIT=<CODE> HUB=<env>   # passes only on SELFTEST ALL PASS
make -C trust/deploy/snowflake plan KIT=<CODE> HUB=<env>       # the workload root
make -C trust/deploy/snowflake plan KIT=<CODE> HUB=<env> TF_ROOT=platform
make -C trust/deploy/snowflake plan KIT=<CODE> HUB=<env> TF_ROOT=identity
```

The operator's runbook, including the break-glass tier, egress and the security notes, is
`docs/source/deploy-flip/deploy-flip-node-snowflake.rst`.

Secret values are fed to `snow sql` on **stdin** and never as arguments: an argument is
visible in `ps` to every user on the host and is recorded by shell history and most CI
runners' command logging. Keep it that way when extending `sync_snowflake_kit.py` - the
guard that catches a regression is `tests/test_sync_kit.py`. CI runs the suite from
`.github/workflows/test_snowflake_specs.yml`, path-gated like every other service suite.

**Testing fixtures**: For testing APIs and integration tests, we use [pytest fixtures](https://docs.pytest.org/en/latest/how-to/fixtures.html). Shared fixtures are defined in `conftest.py` files. In some cases, [`factory_boy`](https://factoryboy.readthedocs.io/) is used to create test data following production data structures.

All new functionality should be accompanied by an appropriate set of tests. Existing tests throughout the services can serve as examples.

Add these sections to the service's `pyproject.toml` to configure pytest and coverage:

```toml
[tool.coverage.report]
exclude_lines = ["if __name__ == .__main__.:"]
omit = ["*.venv/*", "*/tests/*", "*/__init__.py"]

[tool.pytest.ini_options]
python_files = ["test_*.py", "*_test.py"]
addopts = []
filterwarnings = ["ignore::DeprecationWarning", "ignore::FutureWarning"]
```

#### Where does my test go?

A test belongs in `tests/integration/` **if and only if it touches a real backing service**. Examples of "real backing service":

- A real Postgres (via the `session` fixture or Testcontainers)
- A real AWS service (S3, Cognito, SES) or a real identity provider (Keycloak under Testcontainers)
- A running sibling API (trust-api, data-access-api, etc.) reachable over HTTP
- A real Orthanc / XNAT / OMOP fixture

If your test mocks **all** external dependencies (database session, HTTP client, AWS clients, sibling APIs), it's a unit test — put it in `tests/unit/` (directly under `tests/` in the trust APIs), mirroring the source layout (e.g. tests for `src/flip_api/user_services/set_user_roles.py` go in `tests/unit/user_services/test_set_user_roles.py`).

FastAPI `TestClient` on its own does **not** make a test "integration" — what matters is whether the dependencies it transitively hits are real or mocked. A `TestClient`-based test that overrides every dependency (via `app.dependency_overrides`) and patches the DB session is a unit test; one that runs against an un-overridden real Postgres is an integration test.

This rule applies across all services: `flip-api/tests/`, `trust/trust-api/tests/`, `trust/imaging-api/tests/`, `trust/data-access-api/tests/`, etc.

The same mirroring holds everywhere, not just in the services: a test sits in the `tests/` directory of the tree it tests, at the same relative path, named `test_<file>.py` after the one file it exercises — `trust/deploy/helm/scripts/generate_values.py` → `trust/deploy/helm/tests/scripts/test_generate_values.py`. For a file that is not Python, name the test after the file: a Makefile's contract tests are `test_makefile.py` in the `tests/` beside it (`tests/`, `trust/tests/`, `trust/xnat/tests/`, `deploy/aws/tests/`), and workflows and actions are tested under `.github/tests/` (`workflows/test_release.py` for `release.yml`, `actions/test_release_tag_guard.py` for the `release-tag-guard` action). The repo-level `tests/` and `.github/tests/` trees run in `.github/workflows/test_trust_kit_scripts.yml`.

##### Tests for FL tutorials and app templates

Two trees sit outside any service and have their own home. `fl-tutorials/tests/` carries **two** suites, split at `tests/datasets/` because the two halves need different dependencies — `make -C fl-tutorials test` runs ruff plus both, and `.github/workflows/fl-tutorials-tests.yml` runs the same on every PR touching `fl-tutorials/**`:

- **`fl-tutorials/tests/`, minus `tests/datasets/`** — the CPU-only suite over the tutorial apps' transform chains (`make -C fl-tutorials pytest`). A test belongs here if it can assert on tutorial code with **no GPU, no dataset download, no FL image and no network** — transform composition, import-time correctness, and what the preprocessing chain actually feeds the model. Fixtures are synthesised in-process (see `fl-tutorials/tests/dicom_phantom.py`), never committed as data. Anything that needs real training to observe — convergence, metric values, multi-round behaviour — belongs instead with the GPU simulator harness (`make -C fl-tutorials run-tutorial`), which is not run in CI: it is a [pre-release gate](#pre-release-checklist) instead.
  The suite runs in **flip-utils' environment** (`flip-utils[nvflare,flower,full]`), a superset of either FL image's runtime environment — each image installs only its own backend, so this suite does not catch an app importing the other backend (`flip-utils/tests/unit/test_backend_extras.py` checks that for `flip` itself) — plus its `diffusion` group (matplotlib, for the image-generation tutorials' local plotting only); it deliberately has no `pyproject.toml` of its own, and the per-tutorial `uv` environments are the wrong target (`arkplus_fine_tuning/pyproject.toml` does not declare `monai`, so that environment cannot import its own `data_utils.py`).
- **`fl-tutorials/tests/datasets/`** — the CPU-only suite over `fl-tutorials/datasets/**`, the mock-OMOP generation tooling (`make -C fl-tutorials pytest-datasets`). Same no-GPU/no-download/**no-network** rule, with fixtures built in-process. It runs against **each dataset's own uv project**, one pytest invocation per entry in `DATASET_TEST_PROJECTS`, rather than in flip-utils' environment: this is workstation tooling that never runs on an FL image and has no business pulling `pandera`/`sqlglot` into the FL runtime environment. The per-project split is also the only thing in CI that checks a dataset's `pyproject.toml` declares what its code actually imports. `tests/datasets/` anchors its own pytest rootdir (`tests/datasets/pytest.ini`) so the tutorial-app `conftest.py`, which imports monai and pydicom at module scope, is not loaded into these runs. Anything needing the published export — the end-to-end verification gate — is a Make target (`make -C fl-tutorials reproduce-<project>-omop`), not a test: it reaches the network. See `fl-tutorials/tests/README.md` for the full rationale and `fl-tutorials/datasets/README.md` for the generation and verification targets.
- **`fl-apps/`** — has no pytest suite; its invariant is the required-files manifest, checked by `fl-apps/check_required_files.sh` (pre-commit + `.github/workflows/fl-apps-check-required-files.yml`). Files that must stay byte-identical to another file — the Flower tutorial copies of the `fl-apps/flower/` templates, and the shared Ark+ evaluation sources — are pinned in `scripts/check_tutorial_sync.sh`.

##### flip-api: real-Postgres integration tests via Testcontainers

`flip-api/tests/integration/` boots a throwaway `postgres:16-alpine` container per pytest session via [testcontainers-python](https://github.com/testcontainers/testcontainers-python) (`tests/integration/conftest.py`). The fixture builds the schema by running the **Alembic migrations** (`alembic upgrade head`) — the same DDL dev/prod apply at boot — then seeds permissions / roles / role-permissions once, and truncates per-test tables between tests. Both the existing `session` fixture and FastAPI's `Depends(get_session)` are rewired at the throwaway DB, so a new test only needs to request `session` (raw SQL access) and/or `client` (`TestClient` against the same DB) — no per-test setup required.

CI runs these via `make integration_test` from `flip-api/`. Docker is preinstalled on `ubuntu-latest`, so no `services:` block is needed in the workflow. AWS-backed integration tests (Cognito, S3, SES) run against moto's in-process fake through the session-scoped `aws_mock` fixture (`test_cognito_round_trips.py`, `test_s3_round_trips.py`, `test_ses_round_trips.py`), and `test_keycloak_round_trips.py` boots the pinned Keycloak image under Testcontainers with the committed dev realm (`deploy/keycloak/flip-realm.json`), so the Keycloak provider runs end-to-end — a real register and delete, and a token from Keycloak's password grant through `verify_token`. The AWS-free boot path itself is proven by `.github/workflows/local_auth_smoke.yml`, which starts flip-db, keycloak, the RustFS object store and flip-api from the dev compose on a runner with no AWS credentials, then runs `flip-api/tests/local_auth_smoke.py` (sign in as the seeded admin) and `flip-api/tests/local_storage_smoke.py` (a model file through the store: presigned upload, scan promotion, presigned download, delete — FLIP#1291 — then eight presigned POSTs of a 19 MB model-sized file, FLIP#1534).

##### flip-api: database migrations (Alembic)

flip-api's PostgreSQL schema is owned by Alembic, not `SQLModel.metadata.create_all`. **Any schema-affecting change to `db/models/*.py` must ship a migration revision** in the same PR — run `make migration MESSAGE="..."` from `flip-api/` (flip-db must be up), review the autogenerated file (native PG enums + the `ARRAY(UUID)` column), and apply it with `make migrate`. The integration suite builds its schema from these migrations, and `tests/integration/test_migrations.py` is a **drift guard**: a model change without a matching revision makes the suite fail. See [`flip-api/README.md`](flip-api/README.md#database-migrations) for the full workflow and the enum gotchas.

#### Signing your work

FLIP asks for the [Developer Certificate of Origin](https://developercertificate.org/) (DCO) on every commit; no automated check enforces it. All commit messages should contain the `Signed-off-by` line with an email address. When a coding agent writes the commit, the person directing it signs off, as the configured git user, with no co-author or tool trailer.

Git has a `-s` (or `--signoff`) command-line option to append this automatically to your commit message:

```bash
git commit -s -m 'a new commit'
```

The commit message will be:

```bash
    a new commit

    Signed-off-by: Your Name <yourname@example.org>
```

### Submitting pull requests

All code changes to the `develop` branch must be done via [pull requests](https://help.github.com/en/github/collaborating-with-issues-and-pull-requests/proposing-changes-to-your-work-with-pull-requests). All PRs should be associated with an issue.

1. Create a new ticket or take a known ticket from [the issue list](https://github.com/londonaicentre/FLIP/issues).
1. Check if there's already a branch dedicated to the task.
1. If the task has not been taken, [create a new branch](https://help.github.com/en/github/collaborating-with-issues-and-pull-requests/creating-a-pull-request-from-a-fork)
named `[ticket_id]-[task_name]`.
For example, branch name `19-ci-pipeline-setup` corresponds to issue #19.
The new branch should be based on the latest `develop` branch.
1. Make changes to the branch ([use detailed commit messages if possible](https://chris.beams.io/posts/git-commit/)).
1. Make sure that new tests cover the changes and the changed codebase passes all tests locally (see [Unit testing](#unit-testing)).
1. Run linting and type checking before pushing (see [Checking the coding style](#checking-the-coding-style)).
1. [Create a new pull request](https://help.github.com/en/desktop/contributing-to-projects/creating-a-pull-request) from the task branch to the `develop` branch, with a detailed description of the purpose of this pull request.
Complete the template's `Fixes #<issue>` line, so the issue is linked and closes on merge, and give the pull request
a title written for the release notes, which are built from PR titles: the issue's title usually fits, the branch
name never does. The reviewer checks the change against the issue's acceptance criteria.
1. Check [the CI/CD status of the pull request](https://github.com/londonaicentre/FLIP/actions), make sure all CI/CD tests pass.
1. Hand the pull request to a reviewer: request their review, assign them and unassign yourself (see [Reviewing pull requests](#reviewing-pull-requests)).
1. When it comes back with comments, make point-to-point responses and further code changes if needed, then hand it over again the same way.
1. If there are conflicts between the pull request branch and the `develop` branch, pull the changes from `develop` and resolve the conflicts locally.
1. Reviewer and contributor may have discussions back and forth until all comments are addressed.
1. Once it is approved and assigned back to you, merge it.

### Reviewing pull requests

**The assignee is whoever has to act next.** A pull request's assignee says whose turn it is, so the list of pull
requests assigned to you is your queue. Every hand-over moves it: assign the other person and unassign yourself.

1. The author requests the reviewer's review, assigns them and unassigns themselves. The review request is what
   notifies the reviewer and lists the pull request under their "Review requested"; the assignee marks whose turn it
   is. After addressing comments, re-request the review as well as moving the assignee.
1. The reviewer either approves, or leaves their comments as a **Request changes** review, so the pull request shows
   that it is waiting on the author and not on a review. Inline comments posted without a review state leave it
   reading as still unreviewed.
1. Either way, the reviewer then assigns the author and unassigns themselves: the author addresses the comments and
   hands it back, or merges an approved pull request.

**Suggestion pull requests.** When a change is easier to show than to describe, or the line it concerns is outside the
diff (GitHub accepts inline comments only on lines the pull request changes), open a pull request **into the author's
branch** rather than a comment:

- Branch from the author's branch, usually named `<author-branch>-suggestions`, and set that branch as the base, not
  `develop`.
- Title it `Suggestions for #<N>: <what it changes>`, and say in the description that it is stacked on the author's
  branch.
- Assign it to the author, who merges it if they agree (the original pull request then picks the commits up) and
  closes it if not.

Its commits are signed off like any other. A suggestion pull request goes alongside the review, not in place of it:
the review still says whether the original is approved or needs changes.

## Cutting a release

Releases are cut from `main`. The version is set in the root `pyproject.toml`, and merging to `main` triggers [`.github/workflows/release.yml`](.github/workflows/release.yml), which reads that version, creates a `v<MAJOR.MINOR.PATCH>` git tag, and publishes a GitHub Release with auto-generated notes. On the same merge, the per-service `.github/workflows/docker_build_*.yml` workflows rebuild every service and push the `:prod` image tag (alongside `:<sha>`) to GHCR. There is no separate release-publishing step beyond merging to `main`.

`release.yml` does not finish when the GitHub Release is published. Because the `v<X.Y.Z>` tag is pushed with the workflow's own `GITHUB_TOKEN` — and GitHub starts no workflow for an event created that way — it explicitly dispatches every image build *at the tag*, so the `:v<X.Y.Z>` images carry `FLIP_RELEASE=v<X.Y.Z>` rather than the `sha-<short7>` the branch build bakes. It then **waits** for those runs to go green and dispatches `terraform_apply.yml` on `refs/heads/main` with `release_tag: v<X.Y.Z>`, which re-pins production onto the release images (FLIP#1283). The GitHub Release is created **last**, after the apply has been dispatched: everything after the tag is keyed on the Release not existing, so creating it earlier would let a failed dispatch go green on a re-run with production still on the previous release. Three things follow for whoever cuts the release:

- **The release job runs as long as the slowest image build** (xnat-web, ~30 min). A red build, or an expired wait budget, fails the release job and names what to re-run; production stays on the sha pin it got from the push apply. Re-running `release.yml` is safe — everything after the tag is keyed on the GitHub Release not existing, so a re-run re-dispatches the builds and re-tries the apply.
- **Nothing may merge to `main` during the wait.** The release apply runs `main` as it is when the dispatch fires, so a hotfix merged in that window would have the *release's* images applied over its code — a silent production rollback. Both ends refuse it: `release.yml` checks `main`'s HEAD before dispatching, and `terraform_apply.yml` refuses unless `release_tag` resolves to the very commit it has checked out. Recovery is to cut a release from the newer commit, not to re-run the old one.
- **The release apply can hold on the FL gate.** Re-pinning changes the FL task-definition tag, which `deploy/aws/scripts/check-fl-plan-impact.sh` treats as FL-affecting, so the release apply waits at *Wait for FL quiescence*. Quiesce FL, then approve the `fl-quiesce-prod` environment on that run; with `FL_QUIESCE_AUTO_PROD=true` the approval is consent only and the apply quiesces FL itself — see [`deploy/aws/README.md`](deploy/aws/README.md#release-applies-pinning-vxyz-instead-of-the-sha-flip1283).

### Two release trains, two tag namespaces

A push to `main` cuts **two independent releases**, from two independently-versioned artefacts. They must never share a tag namespace: each workflow skips its own release when it finds its tag already present, so a version number claimed by one artefact would silently suppress the other's release — or, for flip-utils, its PyPI publish.

| Artefact | Version source | Workflow | Tag | Release title |
| --- | --- | --- | --- | --- |
| FLIP platform | root [`pyproject.toml`](pyproject.toml) | [`release.yml`](.github/workflows/release.yml) | `v<X.Y.Z>` | `Release v<X.Y.Z>` |
| flip-utils (PyPI `flip-utils`) | [`flip-utils/flip/__init__.py`](flip-utils/flip/__init__.py) | [`release-pypi.yml`](.github/workflows/release-pypi.yml) | `flip-utils-v<X.Y.Z>` | `flip-utils v<X.Y.Z>` |

The `flip-utils-` prefix is what keeps them apart: every `git tag --list 'v*.*.*'` lookup in the release and preview workflows matches platform tags only, so each train's changelog spans its own history. **Do not drop the prefix or widen those globs** — the two version sequences advance independently and will overlap.

> **Historical note:** flip-utils 0.4.1 was released just before this split and originally tagged `v0.4.1`, in the platform namespace. It was retro-tagged as `flip-utils-v0.4.1` (same commit, `c55f79e8`) and the old tag deleted, so the two namespaces are clean from `v0.4.0` / `flip-utils-v0.4.1` onwards. The published PyPI artefact was never affected.

See [flip-utils and the PyPI release path](#flip-utils-and-the-pypi-release-path) below and [`flip-utils/CONTRIBUTING.md`](flip-utils/CONTRIBUTING.md) for the flip-utils train in detail.

### Versioning

FLIP follows [Semantic Versioning](https://semver.org/). The version in the **root** [`pyproject.toml`](pyproject.toml) is the FLIP release version — it is what `release.yml` reads to create the git tag.

`develop` is always the **next minor** release, as `main` is in Kubernetes and Rust: a release from `develop` bumps the minor (`v0.16.2` → `v0.17.0`), and a patch release (`v0.16.3`) comes only from a hotfix branch off `main` ([Hotfixes](#hotfixes)). Staging candidates rely on it: `staging_candidate.yml` names develop's builds `v<minor + 1>.0-dev.N` after the newest release, so a candidate sorts below the next release from `develop`. A `develop` release numbered as a patch would sort *below* those candidates, and a staging trust on one would never move to it.

Separately, [`flip-utils/flip/__init__.py`](flip-utils/flip/__init__.py) carries `__version__`, the version of the published `flip-utils` package. It is what `release-pypi.yml` reads, and it is **not** required to track the root version.

Each service has its own version string:

- [`flip-api/pyproject.toml`](flip-api/pyproject.toml)
- [`flip-ui/package.json`](flip-ui/package.json)
- [`trust/trust-api/pyproject.toml`](trust/trust-api/pyproject.toml)
- [`trust/imaging-api/pyproject.toml`](trust/imaging-api/pyproject.toml)
- [`trust/data-access-api/pyproject.toml`](trust/data-access-api/pyproject.toml)
- [`fl-services/nvflare/fl-api-base/pyproject.toml`](fl-services/nvflare/fl-api-base/pyproject.toml)
- [`fl-services/flower/fl-api-flower/pyproject.toml`](fl-services/flower/fl-api-flower/pyproject.toml)

These **follow the root version**: every release sets each of them to the release version, whether or not that service changed, so all the services of a release carry one number. Per-service versions are informational (deployments select images by tag, not by version string). What a running container *reports* as its version is different: the service images (flip-api, trust-api, imaging-api, data-access-api and both FL APIs) bake `FLIP_RELEASE` — the `v<X.Y.Z>` release tag, or the `sha-<short7>` tag of a branch build — and their `/health` returns that, so a container names its build rather than a pyproject number two builds can share, and the Connection Status page names the build a site runs (FLIP#1204). A local build carries no `FLIP_RELEASE` and falls back to the pyproject version.

The tooling and scaffolding projects — `trust/omop-db` (`omop-db-tools`), the dataset tooling under `fl-tutorials/datasets/`, the tutorial and `fl-apps` projects, `docs/`, `deploy/aws/` and `trust/xnat/tests/` — carry a placeholder version (`0.1.0` or `1.0.0`) that a release does not bump and nothing reads. The omop-db image does not install `omop-db-tools`; like every image, it is versioned by its tag, and a release publishes it at `:v<X.Y.Z>`.

### Pre-release checklist

Before opening the release PR from `develop` to `main`:

The mechanical steps are make targets (FLIP#1608), each a script under [`scripts/release/`](scripts/release/):

| Target | Does |
|---|---|
| `make release-prepare TAG=v<X.Y.Z>` | Refuses while a merged PR is unlabelled; sets the root and every service to the release version, bumps flip-utils (if changed); `make lock`; empties *Release checks*. `DRY_RUN=1` previews. |
| `make release-instance TAG=… PR=<n>` | An isolated `FLIP_INSTANCE` (`rel<XYZ>`, ports moved by `PORT_OFFSET`, fresh secrets) with every image built from the checkout at `:rel<XYZ>`. `release-gates` runs it; on its own it is for debugging. |
| `make release-verify TAG=…` | Proves the instance runs this commit: image tags, compose working directory, `/api/health`, AES key match. |
| `make release-gates TAG=… PR=<n>` | On the GPU host, quickest first: `unit_test`, `integration_test` and both tutorial suites on a quiet host, then the instance, both smokes and teardown; one JSON result per gate under `release-gates/<TAG>/`, and every container's log when a stack gate fails. Run it from a dedicated release worktree: the instance writes `trust/.env.<KIT>.development`, the files a developer's own trusts use, so it refuses a checkout whose kits another stack wrote. |
| `make release-record TAG=… PR=<n> APPLY=1` | Writes *Release checks* from those results, refusing results from another commit. |
| `make release-main-check TAG=… [OWED=<file>]` | Read-only. Checks the `develop` → `main` PR is MERGEABLE, its branch-origin and (if flip-utils changed) version-bump checks passed and the notes preview is posted, then prints the after-merge checklist; with no PR yet, prints the `gh pr create` command for it. |

The list below is what they check and do, and what stays manual (the notes' prose, Dependabot fixes, the PRs).

- `develop` is green in [CI](https://github.com/londonaicentre/FLIP/actions).
- All PRs intended for this release are merged into `develop` and carry an appropriate label. The release-notes categories come from [`.github/release.yml`](.github/release.yml): `enhancement` / `feature`, `bug` / `fix`, `documentation` / `docs`, `ci` / `build`, `chore` / `dependencies`. PRs labelled `ignore-for-release` are excluded.
- Bump the `version` in the root `pyproject.toml` to the new release version. Set every service file listed under [Versioning](#versioning) to the same version.
- If `flip-utils/**` changed in this release, bump `__version__` in [`flip-utils/flip/__init__.py`](flip-utils/flip/__init__.py) — [`check-version-bump.yml`](.github/workflows/check-version-bump.yml) fails the `develop` → `main` PR unless it is valid semver and strictly higher than the latest `flip-utils-v*.*.*` tag. It need not match — or differ from — the root version; the two trains tag in separate namespaces (see [flip-utils and the PyPI release path](#flip-utils-and-the-pypi-release-path)).
- Curate the release-notes header in [`.github/RELEASE_NOTES_TEMPLATE.md`](.github/RELEASE_NOTES_TEMPLATE.md) — Highlights, Breaking Changes, **Site upgrade**, New Features, Bug Fixes. Editing the file is the only way to change those sections; the preview comment on the PR is regenerated from it on every push. The *Site upgrade* section is the prompt trust operators act on (FLIP#1204): say whether the upgrade is required, the ordering (hub first / sites first / one Deployment-Mode window — a flag-day such as FLIP#1179's cipher change or an FL-framework bump is the latter), and whether a **refreshed kit** is needed because the Hub-shared block changed.
- Run **`/audit-tutorial <name>` over the catalogue** (Claude Code; the `tutorial-contract` skill under `.claude/skills/` reads as Markdown for a manual pass): the guards, the GPU-free NVFLARE export, the registrations and the README checklist (figure, Expected performance, References, demo video) per tutorial. `make -C fl-tutorials test` already carries the catalogue guard (`tests/test_tutorial_catalogue.py`); the audit is for what a test cannot judge.
- Run the **full tutorial suite, for both backends, on a GPU host**: `make -C fl-tutorials run-all-tutorials`, then `make -C fl-tutorials run-all-tutorials FL_BACKEND=flower`. Each target stops on the first failure, so a green pair means every example in the catalogue ran end to end, except an access-controlled one: `biomarker_causal_discovery` needs a cohort built from the reader's own ADNI download, which no release host may hold, so when it is absent the loop prints `⏭️ tutorial … skipped` and carries on, and `make release-record` names it as skipped rather than passed. This is the only check that exercises the tutorials' training behaviour — CI is CPU-only by design ([`fl-tutorials-tests.yml`](.github/workflows/fl-tutorials-tests.yml)) and no GitHub-hosted runner has a GPU — so a release that skips it ships published examples nobody has run. Both run the simulator in the `flip-utils` environment, so no FL image is needed; the FL images are exercised by the smoke test below. Fetch every input first, since a missing one fails its tutorial at once: each dataset (`make -C fl-tutorials download-<dataset>-data`, and `prepare-prostate-local-data NUM_CASES=12` for prostate; see [`fl-tutorials/README.md`](fl-tutorials/README.md)) and the Ark+ checkpoint the three Ark+ tutorials load (`make download-raw-checkpoint` in each, or request access through the Ark+ form; it is not in any dataset download).
- Run the **full-platform smoke test, for both backends, against a running deployment**: `make e2e_smoke`, then `make e2e_smoke FL_BACKEND=flower`. It drives the whole path a user sees — create project, trust approval, training, download results — and is likewise out of CI, being heavy and long-running. [`flip-api/AGENTS.md`](flip-api/AGENTS.md#end-to-end-smoke-test) carries the flags, the spleen, prostate and EHR variants, and how to smoke a remote hub.
- Record both runs in the *Release checks* section of [`.github/RELEASE_NOTES_TEMPLATE.md`](.github/RELEASE_NOTES_TEMPLATE.md). That section is published with the release, so an unticked box is visible on the PR and on the release page.
- Run `make unit_test` and `make integration_test` locally.

### Cutting the release

1. From a branch off `develop`, commit the version bumps above and open a PR targeting `develop` with title `Release v<X.Y.Z>`.
1. Once that merges and CI is green, open a PR from `develop` to `main`. [`validate_branch_origin.yml`](.github/workflows/validate_branch_origin.yml) rejects any PR to `main` that does not come from `develop` or, for a hotfix, from a `hotfix/*` branch (see [Hotfixes](#hotfixes)).
   **Merge it with a merge commit — never squash or rebase.** A squash leaves `main` with `develop`'s content but none of its history, so the *next* release PR conflicts on every file touched since the previous real merge (v0.5.0 was squashed and v0.6.0 hit 168 spurious conflicts). If that has already happened, reconcile once with `git merge -s ours --no-ff origin/main` on `develop` — it records `main` as an ancestor without changing a file — through a PR into `develop`.
1. On that PR, check the automated gates before merging:
   - [`pr-release-notes-preview.yml`](.github/workflows/pr-release-notes-preview.yml) posts a **release-notes preview** comment — the rendered template header plus the generated changelog — and updates it in place on every push. Read it as the last check that the notes are right.
   - [`check-version-bump.yml`](.github/workflows/check-version-bump.yml) and [`check-package-metadata.yml`](.github/workflows/check-package-metadata.yml) run when `flip-utils/**` changed.
1. On merge to `main`:
   - [`release.yml`](.github/workflows/release.yml) reads the root `pyproject.toml`, creates the `v<X.Y.Z>` git tag (the tag it pushes is on `main` by construction, which is what the image workflows' release-tag guard checks), and publishes the GitHub Release named `Release v<X.Y.Z>` with auto-generated notes.
   - [`release-pypi.yml`](.github/workflows/release-pypi.yml) reads `flip-utils/flip/__init__.py` and, if that version is not yet tagged, lints + tests + builds the package, publishes it to PyPI via OIDC trusted publishing, tags it, and publishes a GitHub Release named `flip-utils v<X.Y.Z>` with the build artifacts attached. Its notes list only the PRs that changed `flip-utils/` since the previous `flip-utils-v*` tag ([`flip-utils-release-notes.sh`](.github/scripts/flip-utils-release-notes.sh)) and point to the platform release for everything else; it is never marked *Latest*.
   - Every `docker_build_*.yml` workflow under [`.github/workflows/`](.github/workflows/) rebuilds its service and pushes the `:prod` and `:<sha>` tags to GHCR.
   - `release.yml` then **dispatches** every image workflow — `docker_build_*.yml` and both `fl-docker-build-*.yml` — at the new tag (`gh workflow run <wf> --ref v<X.Y.Z>`), building every image at the release commit, unfiltered, and pushing `:v<X.Y.Z>` (FLIP#1204). This is the tag hub and sites deploy: a release is one identity across the whole stack, not a different `sha-` per service. The image workflows also carry a `push.tags: ['v*.*.*']` trigger, but it cannot serve the real release: the tag is pushed with the workflow's own `GITHUB_TOKEN`, and GitHub starts no workflow for an event created that way (only `workflow_dispatch` / `repository_dispatch` are exempt) — the push trigger is what a **hand-pushed** tag uses, i.e. a release candidate. `.github/tests/workflows/test_release.py` holds the dispatch roster to the exact set of publishing workflows, so one added without being listed fails CI.
1. Verify on the [Releases page](https://github.com/londonaicentre/FLIP/releases) that the new release exists and the notes look right — the curated header (including *Site upgrade*) now sits above the generated changelog. Verify on [GHCR](https://github.com/orgs/londonaicentre/packages) that every image carries `:v<X.Y.Z>` (`.github/tests/workflows/test_docker_build.py` and `test_fl_docker_build.py` guard the triggers) and that the `:prod` tags were updated. If the package was released, verify it on [PyPI](https://pypi.org/project/flip-utils/).

### Rolling the release out

The release is not deployed by merging. Two steps, in this order:

1. **Hub.** Enable Deployment Mode, wait for `GET /fl/quiesce` to report no busy net, then `make -C deploy/aws deploy-centralhub HUB=prod TAG=v<X.Y.Z>` (the guard accepts `sha-<short7>` or `v<X.Y.Z>`), then disable Deployment Mode. The UI ships with the release apply: the `ui` job of `terraform_apply.yml` publishes it from the tagged commit once that apply succeeds, so a held apply holds the UI too (FLIP#1186). The user menu then shows `v<X.Y.Z>`. If the `ui` job fails, re-run it from the apply run, or run `make -C deploy/aws deploy-ui HUB=prod` from a checkout at the tag. If the apply that accompanied the merge rotated any Hub-shared value — the AES key, the FL kit date — reconcile the operator env from deployed state and re-issue kits **before** telling sites to upgrade: `deploy/aws/scripts/reconcile_ci_env.py --env prod --compare .env.prod` → `make sync-trust-kits HUB=prod` → `make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=prod`.
1. **Sites, operator-triggered.** Each site's operator moves their FLIP checkout to the tag (`git fetch --tags origin && git checkout v<X.Y.Z>` — the compose files, Makefiles and the verb itself come from the checkout, and the verb refuses a release tag from any other checkout) and runs `make upgrade-onprem-trust KIT=<CODE>` (Kubernetes: `upgrade-trust-k8s`; an EC2 node: `make -C trust/deploy/terraform/aws/ec2 upgrade`, both from a checkout at the tag), which defaults to the release the hub now reports. Nothing pushes upgrades to sites; the release notes' *Site upgrade* section is the prompt, and the Connection Status drawer shows which containers are still on another build. The full operator runbook is `docs/source/sys-admin/admin-upgrading-sites.rst`. A release that moves `xnat-db` to a newer PostgreSQL major (12 to 16, FLIP#1812) dumps and restores XNAT's database inside that same upgrade and keeps the old cluster for a rollback; say so in the *Site upgrade* section, since `make -C trust/xnat xnat-db-remove-old-cluster KIT=<CODE> HUB=<env> YES=1` (Helm: `make -C trust/deploy/helm xnat-db-remove-old-cluster YES=1`) is the operator's last step once the site is confirmed.

### Release notes

There is no `CHANGELOG.md` — the GitHub Releases page is the changelog. Release notes come from two pieces:

- **The generated changelog** — GitHub's release-notes API lists every PR merged since the previous `v*.*.*` tag, plus a contributors section, categorised by PR label according to [`.github/release.yml`](.github/release.yml): `enhancement` / `feature`, `bug` / `fix`, `documentation` / `docs`, `ci` / `build`, `chore` / `dependencies`, then Other Changes. PRs labelled `ignore-for-release` are excluded. Curating this means labelling each PR correctly **before** it merges into `develop` — it cannot be fixed at release time.
- **The hand-written header** — [`.github/RELEASE_NOTES_TEMPLATE.md`](.github/RELEASE_NOTES_TEMPLATE.md), with `{{VERSION}}`, `{{TAG}}`, and `{{PREV_TAG}}` substituted. Edit this file on the release branch to fill in Highlights and the Breaking Changes / New Features / Bug Fixes summaries.

Both are rendered into the preview comment on the `develop` → `main` PR (and on a hotfix PR), and both go into the platform release published by `release.yml` — the template header above the generated changelog. The flip-utils release carries neither: it lists the PRs that changed the package. (Until FLIP#1204 the platform release carried the generated changelog only, so the curated sections never reached the page trust operators read.)

### flip-utils and the PyPI release path

`flip-utils` is the only component published as a package ([`flip-utils` on PyPI](https://pypi.org/project/flip-utils/)), so it has a release path of its own driven by `__version__` in [`flip-utils/flip/__init__.py`](flip-utils/flip/__init__.py) rather than the root `pyproject.toml`.

The two paths use **separate tag namespaces** — `v<X.Y.Z>` for the platform, `flip-utils-v<X.Y.Z>` for the package (see [Two release trains, two tag namespaces](#two-release-trains-two-tag-namespaces) above) — and each skips when its own tag already exists. Bump only the root version and you cut a platform release; bump only `__version__` and you cut a package release. Because the namespaces no longer collide, bumping both in the same release PR is safe: the two workflows tag independently and neither can suppress the other, even when the version numbers happen to match.

Full detail — the per-PR gates, the trusted-publishing setup, and the `release.sh` manual fallback — is in [`flip-utils/CONTRIBUTING.md`](flip-utils/CONTRIBUTING.md).

### Deploying the release

Hub infrastructure is applied by CI on the merge to `main` (`terraform_apply.yml`, FLIP#962); the hub's ECS services move to the release with `make -C deploy/aws deploy-centralhub HUB=prod TAG=v<X.Y.Z>` and the sites follow on their operators' command — see [Rolling the release out](#rolling-the-release-out) above and [`deploy/aws/README.md`](deploy/aws/README.md) for the hub-side detail (Deployment Mode, rollback). For staging, no release tag is required: merging to `develop` publishes `:stag` images and applies stag automatically; a stag site can be moved to a specific build with `TAG=sha-<short7>`.

### Hotfixes

For an urgent fix, a security fix say, that cannot wait for the next release of everything on `develop`. `main` takes PRs from `develop` and from `hotfix/*` branches only, so a hotfix ships the fix alone:

1. Branch `hotfix/v<X.Y.Z>` from the last release tag, where `<X.Y.Z>` is the next patch version: `git switch -c hotfix/v0.13.2 v0.13.1`.
1. Add the fix. When it was reviewed on its own PR to `develop`, cherry-pick that PR's commits (`git cherry-pick -x`); otherwise commit it here.
1. Bump the patch version in the root `pyproject.toml` (and the root `uv.lock`), in every service under [Versioning](#versioning) and, if `flip-utils/**` changed, in `flip-utils/flip/__init__.py`. Fill in `.github/RELEASE_NOTES_TEMPLATE.md` as for any release: *Site upgrade* says whether sites must upgrade, and *Release checks* records the pre-release checks you ran, which are at least the ones that exercise the fix.
1. Open a PR from `hotfix/v<X.Y.Z>` to `main`. `validate_branch_origin.yml` accepts it and the release-notes preview runs on it; `check-version-bump.yml` does not, so a flip-utils bump (step 3) is yours to check. Merge it with a merge commit: `release.yml` then releases `v<X.Y.Z>` as above, and *Nothing may merge to `main` during the wait* applies.
1. Merge `main` back into `develop` through a PR, again with a merge commit, so `develop` carries the fix, the new version and the release notes, and the next `develop` → `main` PR does not conflict with the hotfix.

### Testing a release candidate before merge to main

Two ways, depending on how much of the stack you need.

**One or two services** — branch builds **do not** auto-publish to GHCR, so trigger the relevant build workflows by hand:

```bash
gh workflow run docker_build_flip_api.yml --ref <branch-name>
gh workflow run docker_build_trust_trust_api.yml --ref <branch-name>
# ...one per service whose image you want to test
```

Wait for green completion, then point your `.env` file's `DOCKER_TAG` at the sanitized branch name (the per-service workflows publish a `:<branch>` tag on every push).

**The whole stack at one tag — a release candidate** (FLIP#1204). Push a *pre-release* tag at the release PR's head, `v<X.Y.Z>-rc.<N>`; every image workflow but MONAI Label's builds and pushes `:v<X.Y.Z>-rc.<N>`, exactly as the stable tag will (MONAI Label, ~10 GB and run by no staging site, builds only at a real release; for an rc of a site that runs it, `gh workflow run docker_build_monailabel.yml --ref v<X.Y.Z>-rc.<N>`, FLIP#2180), and a staging site can pin it with `make upgrade-onprem-trust … TAG=v<X.Y.Z>-rc.<N>`. Delete the git tag once the candidate is judged (`git push origin --delete v<X.Y.Z>-rc.<N>`): `release.yml` and the release-notes preview find the previous release with `git tag --list 'v*.*.*'`, and a leftover candidate would become the next release's `PREV_TAG`, shrinking its changelog to the span since the rc. The images can stay — they are plainly pre-release. Move every staging site off the candidate first: a Helm trust fetches its seed tools at the git tag its image tag names (FLIP#2118), so one still on a deleted candidate fails its next deploy at the seed hook.

A tag push is not gated by branch protection — anyone with write access can push a `v*` tag at any commit — so every image workflow checks **what a stable tag may point at** itself (`.github/actions/release-tag-guard`): a `v<X.Y.Z>` whose commit is not on `main` fails the build rather than publishing release-looking images from unreleased code. Pre-release tags pass — that is the candidate path above. `.github/tests/actions/test_release_tag_guard.py` holds every image workflow to it. *Who* may create a `v*` tag is deliberately left to write access (a repository tag ruleset could restrict it to admins, but GitHub does not let the built-in Actions app bypass one, so `release.yml` would need its own GitHub App token first — not worth it for the current roster).

A candidate proves the **push** path. The real release goes through the **dispatch** path in `release.yml`, whose image runs arrive as `workflow_dispatch` on the tag ref rather than as a tag push — so when proving a change to the image workflows, dispatch one at the candidate tag as well: `gh workflow run docker_build_flip_api.yml --ref v<X.Y.Z>-rc.<N>` must produce the same `:v<X.Y.Z>-rc.<N>` image.

## Adding a new service

To extend the platform with a new service, add a definition to the appropriate Docker Compose file:

```yml
# deploy/compose/compose.development.yml
services:
  new-service:
    build:
      context: ../path/to/service
      dockerfile: Dockerfile
    ports:
      - "8080:8080"
    volumes:
      - ../path/to/service:/app
    depends_on:
      - flip-db
    env_file:
      - ../.env.development
```

Create a directory following the standard service layout:

```
new-service/
├── src/
│   └── new_service/
├── tests/
├── Dockerfile
├── Makefile
├── pyproject.toml
└── .python-version
```

Optionally add Makefile shortcuts at the repository root:

```makefile
new-service:
    docker compose --project-directory deploy -f deploy/compose/compose.development.yml up -d new-service
```

## Creating test data for manual testing

To create projects in various pipeline stages (`unstaged`, `staged`, `approved`) for manual testing:

```bash
make -C flip-api create_testing_projects
```

The script signs in through the configured identity provider — in development the local Keycloak, so it needs
no AWS session.

To clean up the test data:

```bash
make -C flip-api delete_testing_projects
```

Projects approved before FLIP#857 have no frozen cohort membership, so every trust refuses their row-level data.
Freeze it for all of them from the running dev stack (`EXTRA_ARGS="--dry-run"` previews):

```bash
make -C flip-api backfill_cohort_snapshots
```

These are also available as VS Code tasks via **Terminal > Run Task** — look for `Create testing projects` and
`Delete testing projects`.

To record the MONAI Label demo video against a running trust with MONAI Label on (a spleen CT segmented in the XNAT
OHIF viewer, exported and converted to NIfTI; it doubles as an end-to-end check), run on the trust host:

```bash
make -C trust/monailabel-demo demo-video KIT=GSTT XNAT_EXPERIMENT=<CT session ID>
```

See [`trust/monailabel-demo/README.md`](trust/monailabel-demo/README.md) for the prerequisites.

## Building the documentation

The ReadTheDocs site is Sphinx over `docs/`; build it locally with `make -C docs docs` (see
[`docs/README.md`](docs/README.md)). Two things about that build are easy to trip over:

- It needs **graphviz** (`dot` on PATH). `docs/source/conf.py` renders the Central Hub AWS diagrams from
  `deploy/aws/architecture/central_hub.py` at build time — no PNG is committed for the site — and
  fails loudly without it. `FLIP_DOCS_SKIP_DIAGRAMS=1 make -C docs docs` gives a text-only build on a host
  without graphviz. ReadTheDocs and the docs CI job install graphviz themselves.
- Those diagrams are **drift-guarded against the Terraform**: `deploy/aws/tests/test_architecture_diagram.py`
  fails when a drawn resource disappears from the `.tf` files or a load-bearing one (an ECS service, bucket,
  load balancer, …) is added without being drawn. A Terraform change of that kind updates
  `TERRAFORM_ADDRESSES` in the script in the same PR, then `make aws-diagram` refreshes the two committed
  copies the AWS README embeds.
- It needs **network access to huggingface.co** (and `*.hf.co`). The user-guide GIFs are not tracked in git
  (FLIP#1236): `conf.py` fetches them from the public dataset `aicentreflip/docs-gifs` into the gitignored
  `docs/source/assets/generated/gifs/`, verifying every file against the published manifest, and fails loudly
  if it cannot. A repeat build downloads only what changed.
  `FLIP_DOCS_SKIP_GIF_FETCH=1 make -C docs docs` builds text-only offline (the user-guide pages then warn
  about their missing images). See "Documentation GIFs" below.


## Documentation GIFs

The animated walkthroughs in the user guides (`docs/source/user-guides/*.rst` and
`docs/source/sys-admin/admin-project-and-user-management.rst`) are Cypress recordings of the UI against a
fully mocked backend. **They are not tracked in git** (FLIP#1236 — 65 MB that re-recording rewrote on every
run was 95% of a clone). Instead:

- `.github/workflows/regenerate_docs_gifs.yml` runs on every push to `develop` that touches `flip-ui/src/**`,
  the Cypress docs harness (`flip-ui/test/cypress/docs/**`, `cypress.docs.config.ts`,
  `scripts/videos-to-gifs.sh`) or the workflow itself, or by hand via *Run workflow*: its `record` job mints
  the version `YYYYMMDDTHHMMSSZ-<sha7>`, records the demo specs under
  `flip-ui/test/cypress/docs/<category>/<name>.spec.ts` and converts each video to
  `docs/source/assets/generated/gifs/<category>/<name>.gif` with `ffmpeg`; its `publish` job — **`develop`
  only**; a dispatch from a branch records without publishing — publishes that directory to the public Hugging
  Face dataset [`aicentreflip/docs-gifs`](https://huggingface.co/datasets/aicentreflip/docs-gifs) as **one
  commit on its `main`** (`docs/scripts/publish_docs_gifs.py`) and checks it resolves anonymously. Nothing
  comes back to git and nothing needs approving (FLIP#1547).
- The docs build (`make -C docs docs`, the docs CI job, ReadTheDocs) fetches at build time
  (`docs/scripts/fetch_docs_gifs.py`, called from `docs/source/conf.py`, see "Building the documentation"):
  `latest`, PR previews and local builds get the newest recording; a release version gets the set it shipped.
- **Each release freezes its GIFs**: `release.yml`'s `docs-gifs` job tags the newest recording the release
  contains as `vX.Y.Z` on the dataset (`docs/scripts/freeze_docs_gifs.py`) before it pushes the git tag, so
  that release's docs, and git `main`'s, keep showing them. Release tags are never moved or deleted.
- **GIFs CI cannot record** (the MONAI Label walkthrough needs a live trust) are listed in
  `docs/scripts/live-recorded-gifs.txt`, with each one's sha256, instead of having a spec. Recorded by hand,
  they go to the dataset branch of the PR that pins them, which that PR's ReadTheDocs preview then shows (see
  "Publishing by hand"). The next CI publish after that PR merges fetches the pinned bytes from its `pr-<N>`;
  every later one carries them forward unchanged from `main`. Only CI writes the dataset's `main`; delete
  the dataset branch `pr-<N>` (not the git branch) once `main`'s manifest lists the pinned sha256.

### Adding a new GIF

Authoring is two-step, because a PR cannot ship the GIF itself:

1. Add the demo spec `flip-ui/test/cypress/docs/<category>/<name>.spec.ts` (the filename maps 1:1 to the GIF;
   reuse the functional suite's fixtures and `globalIntercepts`, and layer the cursor overlay from
   `flip-ui/test/cypress/docs/support/demoCursor.ts` so the recording reads as visible user actions) and the
   figure `.. figure:: ../assets/generated/gifs/<category>/<name>.gif` in the rst. `make -C docs test` checks
   the two agree. Until the GIF is published, the docs build warns "image file not readable" for that one
   figure — expected, and deliberately not fatal.
2. Once the PR merges to `develop`, the workflow records and publishes everything, and the next `latest`
   build renders the new figure.

### Previewing locally

```bash
cd flip-ui
npm run docs:record   # records videos under test/cypress/videos/
npm run docs:gifs     # ffmpeg → docs/source/assets/generated/gifs/<category>/*.gif (requires ffmpeg on PATH)
FLIP_DOCS_SKIP_GIF_FETCH=1 make -C ../docs docs   # build on YOUR recordings, not the published ones
```

Without the skip flag the build restores the published bytes over any file that differs.

### Publishing by hand

Only for GIFs CI cannot record, and only to the dataset branch of your PR (the script refuses `main`). From a
laptop with an account that can write to the dataset, with the full set under
`docs/source/assets/generated/gifs/` (fetch the rest with `uv run docs/scripts/fetch_docs_gifs.py`, then add
yours) and each of yours pinned by its sha256 in `docs/scripts/live-recorded-gifs.txt`:

```bash
uvx --from 'huggingface_hub>=1.6' hf auth login
uv run docs/scripts/publish_docs_gifs.py --branch pr-<N> --source-commit "$(git rev-parse HEAD)" --dry-run
uv run docs/scripts/publish_docs_gifs.py --branch pr-<N> --source-commit "$(git rev-parse HEAD)"
```

Then rebuild the PR's ReadTheDocs preview. `--gifs-dir` points at a different tree; `FLIP_DOCS_GIFS_REPO` /
`FLIP_DOCS_GIFS_REVISION` (e.g. `pr-945`, `v0.12.0`) let a build read another dataset or another ref, mirroring
`HF_TRUST_DATA_REVISION`.
