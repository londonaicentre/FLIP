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
    1. [Checking the coding style and running the tests](#checking-the-coding-style-and-running-the-tests)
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
  [Dependency cooldown](docs/developer/dependencies.md#dependency-cooldown-supply-chain-protection)); it warns, ignores the setting and
  re-resolves `uv.lock` without any cooldown. `scripts/check-uv-version.sh` checks this at the two entry
  points that re-resolve a lockfile with your own uv — `make lock` and
  `fl-services/nvflare/provision/scripts/provision-network.sh`. It is not a global gate: a bare
  `uv sync`, `uv run --project` or `uv lock` run by hand is unguarded, so keep your uv current rather
  than relying on the check to catch you. (The `uv-lock` pre-commit hook is not a gap here — it pins its
  own uv and runs `uv lock --check`, which verifies and never rewrites.)
- [Node.js 24 LTS](https://nodejs.org/) (npm **>= 11.10**) for flip-ui work outside Docker (`npm ci`, lint, unit
  tests): earlier npm ignores `flip-ui/.npmrc`'s `min-release-age` without a word, so installs skip the cooldown
  (see [Dependency cooldown](docs/developer/dependencies.md#dependency-cooldown-supply-chain-protection)). The stack itself builds flip-ui in Docker.
- No AWS account or registry login for `make up`: its images are public on GHCR, sign-in is the local Keycloak, object storage the local RustFS container (see
  [the development environment in detail](docs/developer/dev-environment.md#object-storage-and-aws-in-development)), and the two example Trusts' XNAT plugins are public upstream
  downloads that `make up` fetches once, checksum-verified. The AWS CLI with SSO is only for
  the AWS-backed targets: the optional OMOP vocabulary load, FL kit uploads and `deploy/aws`.

### Recommended IDE Setup

VS Code offers to install the extensions recommended in [`.vscode/extensions.json`](.vscode/extensions.json) when
you open the repository. Key extensions include:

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
own (the table at the top of the root file lists them). The root file holds only what is true across the repo; a
fact about one tree goes in that tree's file. `AGENTS.md` is the cross-tool standard and the only copy: there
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

FLIP uses [UV](https://docs.astral.sh/uv) for all Python services. Each service has a `pyproject.toml` in its root
directory, and takes its Python version from the nearest `.python-version` file: its own, or the repository root's.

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

### Dependency cooldown (supply-chain protection)

Python and npm installs wait 72 hours after a package is published (uv `exclude-newer`, npm `min-release-age`), and a
`uv lock --check` gate in CI holds every lock file to its `pyproject.toml`. How it works, the emergency override and
the security floors are in [`docs/developer/dependencies.md`](docs/developer/dependencies.md), with the rule that a trust
node pulls every image from one registry, mirrored by digest.

### Environment variables

Environment variables for local development are defined in [`.env.development.example`](.env.development.example). This file uses
dummy/safe credentials for local use and **must not be used in production**. It centrally configures all services.

You do not have to create it: the first `make up` copies the example and runs `make generate-dev-secrets`, which
generates the three secrets the example leaves as `<placeholders>` (`POSTGRES_PASSWORD`, `AES_KEY_BASE64` and
`ADMIN_USER_PASSWORD`, your sign-in password). To change a setting before that, copy it yourself; whatever
placeholders you leave are filled, and a value you set is never replaced:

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

What the full local stack needs from it (`make up` refuses a file that still holds a `<placeholder>`, naming the key):

| Group | Required development values |
| --- | --- |
| AWS region | `AWS_REGION` — what SigV4 signs with; the dev object store accepts any. `AWS_PROFILE` stays commented out unless you run an AWS-backed target (below) |
| Central Hub auth | `ADMIN_USER_PASSWORD` — the password of every seeded dev identity (the Keycloak realm imports it), generated on the first `make up` unless you set your own. Development signs in through Keycloak, the identity-provider container in `deploy/compose/compose.development.yml`, and nothing else: there is no `AUTH_BACKEND` to set (flip-api pins `keycloak` in development and `cognito` in staging/production) and no AWS account needed to sign in |
| Local secrets | Nothing: `POSTGRES_PASSWORD` and the base64-encoded 32-byte `AES_KEY_BASE64` are generated on the first `make up` |
| Object store | Nothing: `FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME`, `FLIP_FL_RESULTS_BUCKET_NAME` and `FLIP_APP_BUNDLES_BUCKET_NAME` ship with working names, created in the local store at `make up` |
| FL kits (AWS, optional) | `AICENTRE_BUCKET_NAME` — only for staging/production kit uploads and kit staging onto an AWS node; leave it commented out for a local stack, since the two shipped dev kits are provisioned in-tree and never fetch it (see [What still needs AWS in development](docs/developer/dev-environment.md#what-still-needs-aws-in-development)) |
| XNAT plugins | Nothing to set. `make up` downloads them from their public upstream URLs, checksum-verified, with no AWS access, and again after a pull that changes `trust/xnat/artifacts.manifest`. A host with no internet route fills the cache from a directory: `make -C trust prepare-artifacts ARTIFACTS_DIR=<dir>` (see [`trust/xnat/README.md`](trust/xnat/README.md#plugins)) |

After a pull, [`docs/developer/dev-environment.md`](docs/developer/dev-environment.md#updating-an-existing-checkout)
lists the env-file changes an existing checkout has to make by hand.

### Running the stack (pull vs. build)

In development (`HUB` unset), `make up` **pulls** the repo-built service images
(`flip-api`, `trust-api`, `imaging-api`, `data-access-api`, `orthanc`, `omop-db`) from GHCR
instead of building them — each carries `image:` + `pull_policy: always` in the dev
compose, and your local `src/` is bind-mounted on top, so editing a `.py` still
hot-reloads against the pulled image. Startup is fast and matches the published
`:stag` artifact's environment. That image carries no dev dependencies, so ruff, mypy and pytest run
from each service's own venv on your host (`uv sync` in the service directory, then `make test`).

```bash
make up                # pull the published GHCR images (default; public, no login)
make up BUILD=true     # rebuild the repo-built services from local source instead
make help              # the hub and trust commands, grouped; `make -C trust help` for the trust verbs
make help-dev          # every other root command, for platform developers
```

Use `BUILD=true` when you've changed **dependencies** (`uv.lock`/`pyproject.toml`),
system packages, or a `Dockerfile` — those live in the image layer, so a plain
`make up` (which pulls) won't pick them up. `flip-ui` always builds locally (it has
no GHCR image). `BUILD=true` also builds `omop-db` and the XNAT images (the latter
deployed at the local-only `:dev` tag, so a local build is never mistaken for the registry's;
a second stack on the same host passes its own with `XNAT_TAG=<tag>`).
Stag/prod (`HUB=stag|prod`) are unaffected: they run the prod
compose with baked images and no bind-mounts.

### In more detail

| Topic | Where |
|-------|-------|
| Updating a checkout after a pull, object storage, what still needs AWS in development, registering trusts, the environment variable reference, AWS access, test data | [`docs/developer/dev-environment.md`](docs/developer/dev-environment.md) |
| The dependency cooldown, security floors, third-party images | [`docs/developer/dependencies.md`](docs/developer/dependencies.md) |
| CI on forks, skipped suites, secret scanning, Checkov, TFLint, the Snowflake and Azure checks | [`docs/developer/ci-checks.md`](docs/developer/ci-checks.md) |
| Style checks, unit and integration tests, test placement in detail | [`docs/developer/testing.md`](docs/developer/testing.md) |
| Cutting a release, hotfixes, release candidates | [`docs/developer/releasing.md`](docs/developer/releasing.md) |
| FLIP's Hugging Face organisation, roles, personal tokens, trusted publishing from CI | [`docs/developer/hugging-face.md`](docs/developer/hugging-face.md) |
| Building the documentation, figures (FLIP-themed SVGs, never Mermaid), documentation GIFs | [`docs/README.md`](docs/README.md) |

## The contribution process

*Fork the repository before making changes* [Learn how to fork](https://help.github.com/en/github/getting-started-with-github/fork-a-repo). All contributions to the `develop` branch must be made via pull requests. This allows us to review your changes and ensure they meet our quality standards before merging them into the main codebase.

*Pull request early*, *commit often*. Don't wait until your changes are perfect before creating a pull request.
Commit your changes in small, logical chunks with clear commit messages. This makes it easier for reviewers to understand your changes and provide feedback.

We encourage you to create pull requests early. It helps us track the contributions under development, whether they are ready to be merged or not. [Create a draft pull request](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/changing-the-stage-of-a-pull-request) until it is ready for formal review.

### Preparing pull requests

To ensure code quality, FLIP relies on linting tools ([ruff](https://docs.astral.sh/ruff)), static type analysis ([mypy](https://github.com/python/mypy)), as well as a set of unit and integration tests.

This section highlights all the necessary preparation steps required before sending a pull request. To collaborate efficiently, please read through this section and follow them. Make sure you configure your coding environment to follow the configurations in the `pyproject.toml` files so these are automatically enforced.

- [Checking the coding style and running the tests](#checking-the-coding-style-and-running-the-tests)
- [Where does my test go?](#where-does-my-test-go)
- [Signing your work](#signing-your-work)

#### Checking the coding style and running the tests

Run `make test` in the service you changed (ruff, mypy and pytest), and the repo-level guards your change touches. The
full list of style checks and test targets, and how the integration suites run: [`docs/developer/testing.md`](docs/developer/testing.md).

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

Tutorial and app-template tests, flip-api's Testcontainers integration tests and migrations: [`docs/developer/testing.md`](docs/developer/testing.md#more-on-where-a-test-goes).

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
1. Make sure that new tests cover the changes and the changed codebase passes all tests locally (see [Unit testing](docs/developer/testing.md#unit-testing)).
1. Run linting and type checking before pushing (see [Checking the coding style](docs/developer/testing.md#checking-the-coding-style)).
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

The release procedure is in [`docs/developer/releasing.md`](docs/developer/releasing.md): two release trains, versioning, the pre-release checklist, cutting
and rolling out, release notes, flip-utils on PyPI, hotfixes, and testing a release candidate.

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
      - "${HUB_BIND_ADDRESS:-127.0.0.1}:8080:8080"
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
new-service: _check-compose-project-owner
	$(DOCKER_COMMAND) up -d new-service
```
