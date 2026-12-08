# AGENTS.md — GitHub: CI, releases, issues

What runs in GitHub Actions and why, how a release is cut, and what an issue carries. The Terraform
plan/apply/drift flow in full is in [`deploy/aws/AGENTS.md`](../deploy/aws/AGENTS.md#terraform-ci-flip962).

## Workflows

GitHub Actions: `test_flip_api.yml`, `test_flip_ui.yml`, `test_trust_*.yml` (per trust-service CI —
`test_trust_data_access_api.yml`, `test_trust_imaging_api.yml`, `test_trust_trust_api.yml`,
`test_trust_omop_db.yml`, `test_trust_xnat.yml`, plus `test_trust_data_tools.yml` for the
orthanc/omop-db data-publishing scripts and `test_trust_kit_scripts.yml` for `scripts/**` +
the compose files' container-identity contract, plus the repo-level `tests/` (root Makefile) and
`.github/tests/` (workflows and actions) trees), `fl-tutorials-tests.yml`, `test_map_apps.yml`,
`docker_build_*.yml` (per-service GHCR publish; the application images and
`docker_build_omop_db.yml` are gated on that service's test workflow, the six
`docker_build_xnat_{db,dcm2niix,export_mask,nifti_to_seg,nginx,web}.yml` on `test_trust_xnat.yml`, while
`docker_build_orthanc.yml`, `docker_build_monailabel.yml` and `docker_build_trust_upgrade_agent.yml` publish straight
from a push — see "Docker image builds" below), `validate_terraform.yml` for the hub tree and, each on its own paths so a change runs only its own tree's checks, `validate_terraform_azure.yml`, `validate_terraform_aws_node.yml` and `validate_terraform_snowflake.yml` for the trust roots (FLIP#2021) (fmt/validate for every root, including the Snowflake trust roots `trust/deploy/terraform/snowflake-identity`, `trust/deploy/terraform/snowflake-platform` and `trust/deploy/terraform/snowflake` with their own tflint/checkov/pytest job, FLIP#1581; a trust root is deliberately absent from the plan/apply/drift workflows, which drive the hub's state; plus a tflint lint (`make tflint-lint`) + a checkov security lint over `deploy/aws/**` — IAM policy content plus promoted posture checks; static, credential-free; local run `make checkov-lint` from the repo root, or all three static checks with `make -C deploy/aws lint` (the AWS Makefile's parse-time env guards stand aside when every goal is a static one, FLIP#1440), deliberate breadth/posture suppressed in-code with `# checkov:skip=<ID>:<rationale>` — FLIP#1052, FLIP#1058; plus an `AWS deploy tests` job running the credential-free pytest suite in `deploy/aws/tests/` over the stack's static artefacts — rendered templates, deploy scripts, and Terraform source itself, including the Cognito `callback_urls` = browser CORS allowlist invariants), `terraform_plan.yml`, `terraform_apply.yml`, `publish_ui.yml` (reusable; the flip-ui publish after an apply, FLIP#1186), `publish_demo.yml` (reusable; the public demo's publish beside it, FLIP#2012), `terraform_drift.yml`, `lint_python.yml` (`ruff check` + `ruff format --check` over every tracked Python file — the only lint that reaches the trees outside a service directory (`scripts/`, `deploy/aws/`, `trust/deploy/`, `.github/tests/`, `docs/`, `fl-apps/`) and the only format check covering the whole repo (flip-utils, `trust/orthanc` and the trust data tools also check their own); unfiltered, ruff pinned, files from `git ls-files` so a gitignored path cannot hide a tracked file, no auto-fix; flip-api's generated Alembic revisions are excluded from both, in `flip-api/pyproject.toml`; shape pinned by `.github/tests/workflows/test_lint_python.py` — FLIP#1326), `secret-scanning.yml`, `docs.yml`.

Further workflows, grouped: **unit tests** — `unit-tests.yml` (flip-utils + the FLARE
fl-api-base, on push) and `unit-tests-heavy.yml` (flip-utils, GPU-adjacent suite, push or
manual dispatch). **Per-backend FL API** — `fl-api-test-flower.yml` / `fl-api-test-nvflare.yml`
(unit tests for each backend's `fl_api/`, push+PR to main/develop). **FL Docker images** —
`fl-docker-build-flower.yml` / `fl-docker-build-nvflare.yml` (build+push each backend's
`fl-services/<backend>/**` images on push to main/develop, or manual dispatch; also triggered
by `flip-utils/**` since the fl-base image bakes it in). **FL app/tutorial consistency guards**
— `fl-apps-check-required-files.yml` (CI backstop for the `fl-apps-required-files` pre-commit
hook), `fl-apps-check-tutorial-sync.yml` (the byte-identical pairs in
`scripts/check_tutorial_sync.sh`: the two FLARE Ark+ evaluation apps, the EHR nvflare↔flower files and every twin
pair's `query.sql` / `query_novocab.sql`; Flower `fl-apps/`/`fl-tutorials/` parity is derived from the
tree by `fl-tutorials/tests/test_flower_platform_parity.py`, run by `fl-tutorials-tests.yml`),
`fl-api-validation-sync.yml` (the two backends'
`fl_api/utils/validation.py` guards and their byte-identical `fl_api/utils/refusals.py` researcher-refusal
contract stay in sync), `encryption-sync.yml` (the hub-trust payload envelope, `utils/encryption.py`, and its test
suite are the same file in flip-api and the three trust APIs apart from the package name:
`scripts/check_encryption_sync.sh`), `fl_round_metrics_tests.yml` (tests over
`scripts/fl_round_metrics/**`). **Deploy-target tests** — `test_helm_chart.yml`
(`trust/deploy/helm/**`), `test_local_trust_playbook.yml`
(`trust/deploy/ansible/**` Ansible), `mirror_images.yml` (copies a trust's third-party images into the GHCR mirror
on a push to develop/main and checks them on a PR, FLIP#1721). **UI/release/branch hygiene** —
`lighthouse_flip_ui.yml` (Lighthouse audit of the login page and, signed in through the AWS-free hub, the main pages; on `flip-ui/**` less what the build never reads — docs, the Cypress suites, unit specs, the dev image — push/PR/manual),
`check-version-bump.yml` (blocks a PR to `main` from `develop` that doesn't bump the
flip-utils version), `check-package-metadata.yml` (validates flip-utils package metadata on
PRs to develop/main), `validate_branch_origin.yml` (PRs targeting `main` must originate from
`develop`, or from a `hotfix/*` branch for a hotfix release), `release.yml` (creates a GitHub Release on push to `main`, and publishes the versioned trust Helm chart to `oci://ghcr.io/londonaicentre/charts/flip-trust` once the image builds are green, via `trust/deploy/helm/scripts/package_chart.py` — FLIP#1646), `release-pypi.yml`
(publishes flip-utils to PyPI on push to `main`), `pr-release-notes-preview.yml` (previews
release notes on a PR to `main`), `regenerate_docs_gifs.yml` (re-records the docs GIFs from
Cypress on push to `develop` touching `flip-ui/src/**` or the Cypress docs harness —
`flip-ui/test/cypress/docs/**`, `flip-ui/cypress.docs.config.ts`, `flip-ui/scripts/videos-to-gifs.sh` — or
manual dispatch; the GIFs are not in git (FLIP#1236): a secret-free `record` job hands them to
a `publish` job in the `flip` environment, gated to `develop` (the environment is the shared CI one
and adds no isolation — the ref gate is the control), that publishes the recording as one commit on
`main` of the HF dataset `aicentreflip/docs-gifs` and writes nothing back to git — docs builds fetch the
newest recording, and `release.yml`'s `docs-gifs` job tags the one each release ships as `vX.Y.Z`, FLIP#1547),
`test_docs_scripts.yml` (`make -C docs test`: the fetcher/publisher/release-tagger suites under
`docs/tests/`, the rst-figure ↔ demo-spec wiring guard, and static guards over the regenerate and
release workflows' token scope, the `develop` gate and version minting).

### PR concurrency: a new push cancels the PR's earlier runs

Every workflow with a `pull_request` trigger carries the same `concurrency` block (FLIP#2021): the group is the workflow plus the PR number, so a new push to a PR cancels that PR's in-flight run, and on any other event it is the run's own id, so a push to `develop` or `main`, a tag or a manual dispatch is never cancelled and never queued behind another. Do not key the group on `github.ref`: on a branch GitHub keeps one pending run per group, and a third merge would cancel the second one's run. `.github/tests/workflows/test_pr_concurrency.py` holds a new workflow to the block and lists the exempt ones.

### PR path gate: service suites run only for the paths they cover (PRs into develop)

The service test workflows in `GATED_WORKFLOWS` (`scripts/tests/test_pr_paths_changed.py`: `test_flip_ui.yml`, `test_flip_api.yml`, the four `test_trust_*_api.yml`/`test_trust_omop_db.yml`, `test_trust_data_tools.yml`, `test_snowflake_specs.yml`, and `local_auth_smoke.yml` — the AWS-free hub boot, Keycloak login and object-store round-trip smoke, FLIP#919/#1291) fire on every PR but run their jobs only when the PR touches the paths they cover; a PR into `main` always runs everything. A `paths:` filter on `pull_request` cannot express that (one list for every target branch), so each workflow's first job calls the reusable `.github/workflows/pr_paths_changed.yml`, which runs `scripts/pr_paths_changed.py` against the PR's file list (`gh api pulls/N/files`, hence `pull-requests: read` on that job; a renamed file counts under its old name too, and a listing at the API's 3000-file cap, or shorter than the PR's `changed_files`, runs every suite) and every test job `needs: changes` + `if: needs.changes.outputs.run == 'true'` — a skipped job reports *skipped*, never a missing check. The gate's list is the workflow's push `paths:` filter **verbatim** (GitHub's own pattern syntax, `*` stops at `/`, `**` does not); `scripts/tests/test_pr_paths_changed.py` fails when the two drift, when a job in a gated workflow lacks the `needs`/`if` pair, or when a `paths:` filter appears on `pull_request`. Touching the gate itself (script or reusable workflow) re-runs every suite. A workflow's list must name every input its suite consumes, including the ones outside its own tree — the root `.env.development.example` (copied to `.env.development`, which `flip_api`/`trust_api`/`data_access_api` `config.py` read as their `env_file`) and the `deploy/*.mk` fragments the Makefiles parse-time-include — or a PR confined to one of those reaches `develop` with no service suite having run. Adding a service test workflow with a push path filter means gating it the same way and listing it in the test's `GATED_WORKFLOWS`. `docs.yml` and the secret-scanning workflow stay unfiltered on purpose.

### Terraform runs in CI (FLIP#962)

`validate_terraform.yml` does the credential-free `fmt`/`validate` pass for the hub tree, and
`validate_terraform_azure.yml`, `validate_terraform_aws_node.yml` and `validate_terraform_snowflake.yml` do it
for the trust roots, each on its own paths (FLIP#2021). On top of that, these
OIDC-authenticated workflows drive real state — no long-lived AWS keys in GitHub: `terraform_plan.yml`
(plan staging on every PR touching `deploy/aws/**`), `terraform_apply.yml` (every push to
`develop` → stag, which starts staging first and stops it again after a hold; every push to `main` → **prod**),
`terraform_drift.yml` (nightly plan, one issue per environment; it stands down while staging is stopped), and
`staging_lifecycle.yml` (staging-only power on/off plus a 03:30 UTC nightly stop guard, FLIP#1596), and
`staging_candidate.yml` (dispatch only, from develop: tags develop's head `vX.Y.Z-dev.N`, builds the trust images at it and
publishes the trust chart, so staging trusts on the auto-upgrade `staging` channel follow develop, FLIP#2173). **Merging to `main` changes production infrastructure.** After a successful apply the
`ui` job calls the reusable `publish_ui.yml` (FLIP#1186): a credential-free build job, then a publish
job under the bootstrap module's bucket-only `AICentre-FLIPUiPublishRole` (`TF_UI_PUBLISH_ROLE_ARN`)
running `deploy/aws/scripts/publish-ui.sh`, the same script `make deploy-ui` runs. A held
apply holds the UI too.

Three guards make the unattended apply safe (`resolve-image-tags.sh` pins this commit's sha tag;
`check-fl-plan-impact.sh` classifies a plan that would kill an in-flight training run, which then waits for approval of the `fl-quiesce-<env>` environment; with `FL_QUIESCE_AUTO_<STAG|PROD>=true` the apply also quiesces FL itself first and staging skips the approval, FLIP#2209;
`check-sg-replacement.sh` refuses a security-group replacement that cannot work, FLIP#2093), and Terraform
inputs reach CI through `deploy/aws/scripts/compose-ci-env.sh` — so **adding an `export TF_VAR_…` line means
also updating that script's manifest, all three workflow `env:` blocks, and both GitHub
environments**. Which estate a run targets is the `TF_HUB` variable on the GitHub environment
(`stag` | `prod`, the `deploy/env_mode.mk` selector, which picks the env file and the AWS profile). It has no
fallback, so an unset one fails the run — and repointing an estate at another AWS account is a value change, never a workflow edit (FLIP#1199, "Repointing CI at the LZA
accounts"). Full detail: [`deploy/aws/AGENTS.md`](../deploy/aws/AGENTS.md#terraform-ci-flip962).

### Docker image builds: gated on tests, manual trigger for branches

**The application `docker_build_*.yml` workflows (`flip_api`, `trust_trust_api`, `trust_imaging_api`,
`trust_data_access_api`, `omop_db`, and the six `xnat_*` images on `Trust - XNAT CI`) auto-publish to GHCR
only after their service's test workflow passes on `develop` or `main`** — they trigger via `workflow_run` and a job-level `if` gates on
success, so a red test suite never publishes, and on the suite's **push** run alone, so the run for the develop→main PR
does not build the commit a second time and replace its `sha-<short7>` tag (FLIP#2020). Path filtering is inherited from the test workflow, so a
build still only fires when that service changed; `test_trust_xnat.yml`'s push paths therefore cover every XNAT
image input, and any green push run of it rebuilds all six (FLIP#880). (`orthanc`, `monailabel` and `trust_upgrade_agent` keep their direct push
trigger, having no separate test workflow; `orthanc` runs an in-job auth smoke test instead, and
`monailabel` an in-job import smoke after reclaiming runner disk — its image is ~10.4 GB against
ubuntu-latest's ~14 GB free. `flip-ui`
is a CI smoke test that never publishes an image — the UI is built by `publish_ui.yml` after each apply,
or by `make deploy-ui`, and never consumed from GHCR; the rest are.) Every publish also pushes an immutable **`sha-<short7>`** tag that
hub ECS deploys pin — see
[`deploy/aws/AGENTS.md`](../deploy/aws/AGENTS.md#image-tags-deploys-and-the-fl-quiesce)
for deploys, rollback and the FL quiesce reminder.

The four API workflows (`flip_api`, `trust_trust_api`, `trust_imaging_api`, `trust_data_access_api`) publish **two
images** from one Dockerfile (FLIP#2276): its `production` target as `<service>`, which every deployment runs and
which holds no dev-group package, and its `development` target as `<service>-dev`, the same image plus the dev
dependency group, which only the dev composes pull
([`deploy/AGENTS.md`](../deploy/AGENTS.md#dev-image-sourcing-pull-by-default)). Both get the same tags, release tags
included. The `-dev` image has a job of its own, `build-and-push-dev`, which needs the production job and takes its
tags and its inline layer cache, so it never delays the image an apply waits for, and recovering it never touches that
image:

- **A failed `-dev` job is recovered with "Re-run failed jobs"** on the build run, which reruns that job alone. Do not
  dispatch the workflow, since a dispatch never tags `:stag`, and do not re-run the test suite: its new run builds the
  production image again and pushes it under the same `sha-<short7>` tag.
- **On a release or candidate tag it may fail without failing the run.** `wait-for-release-builds.sh` and
  `staging_candidate.yml` wait for the run's conclusion, and nothing deploys the `-dev` image. On a branch the run
  goes red.
- **Its last step checks that the package is anonymously pullable.** GHCR creates a new package private and
  `GITHUB_TOKEN` cannot change that, so the first build of each `-dev` package stays red until an org admin makes it
  public (the steps are in `trust/xnat/README.md`); then re-run the failed job.

`.github/tests/workflows/test_docker_build.py` holds the stages, the targets, the two jobs and which files name which
image.

A run of an image workflow on a `v*.*.*` tag ref builds **every** image at that commit and pushes
`:v<X.Y.Z>` (FLIP#1204) — release identity for the sites — and **only** that tag: the `sha-` tags belong to
the branch build of the same commit and stay immutable (a second push would swap the image under a
sha-pinned hub, with a different `FLIP_RELEASE` baked in). For a real release `release.yml`
**dispatches** every image build at the tag it created (`gh workflow run … --ref v<X.Y.Z>`): the tag is
pushed with `GITHUB_TOKEN`, and GitHub starts no workflow for an event created that way, so the
workflows' own `push.tags` trigger only ever fires for a hand-pushed tag (a release candidate), and MONAI Label's has none: it builds only at a real release (FLIP#2180).
`.github/tests/workflows/test_release.py` pins the dispatch roster to the publishing workflows. Every
image workflow runs `.github/actions/release-tag-guard` first: a **stable** `v<X.Y.Z>` whose commit is
not on `main` fails the build, pre-release `v<X.Y.Z>-rc.N` tags pass (the release-candidate path,
`docs/developer/releasing.md`, "Testing a release candidate"). Who may create `v*` tags is left to write access by
decision (no tag ruleset — GitHub cannot exempt the built-in Actions app from one).

A branch ruleset restricting creation of `stag`, `prod`, `latest`, `dev`, `sha-*` and `v[0-9]*` is the control that stops a dispatched branch build publishing a tag a deploy resolves; `release-pypi.yml` publishes only when `github.ref` is `refs/heads/main`.

Branch pushes do NOT build images. If you pin a branch-named tag in a compose file for prod testing,
trigger the build manually (`workflow_dispatch` bypasses the test gate) and wait for green before
redeploying:

```bash
gh workflow run docker_build_flip_api.yml --ref <branch-name>
gh run list --workflow=docker_build_flip_api.yml --branch <branch>
```

> **Note:** a `workflow_run` trigger only takes effect once its workflow file is on the repo's
> **default branch**, so a newly added gated build workflow publishes nothing until it gets there.

## Pre-commit hooks

TruffleHog, detect-secrets (also enforced repo-wide by the `Detect Secrets Scan` CI job against `.secrets.baseline` — allowlist a dummy value inline with `# pragma: allowlist secret`, see `docs/developer/ci-checks.md`, "Secret scanning"), large file check (max 1000KB), merge conflict markers, YAML validation, end-of-file-fixer, private key detection, env var validation, fl-apps required-files generation (`fl-apps-required-files` — regenerates each `fl-apps/<backend>/required_files.json` from its per-template arrays via `fl-apps/check_required_files.sh`; rewrites-and-fails on drift like `prettier`, so re-stage and commit again — backstopped by the `fl-apps-check-required-files.yml` CI workflow. The aggregate is `linguist-generated` in `.gitattributes`; never hand-edit it — edit the per-template `required_files.json`), `xnat-dcm2niix-pin-sync` (checks the pinned `DCM2NIIX_VERSION` image tag stays in sync across the three hand-written sites that reference it; report-only, backstopped by the dcm2niix-pin-sync job in `test_trust_xnat.yml` — #980), `prettier` (scoped to `deploy/aws/**/*.{yml,yaml}`), uv lockfile sync (`uv-lock`, one entry per uv project). Install: `pre-commit install`.

## Release pipeline (FLIP#1608)

```bash
make release-prepare TAG=vX.Y.Z [DRY_RUN=1]          # version bumps + make lock + empty Release checks; refuses unlabelled merged PRs
make release-instance TAG=vX.Y.Z [PR=<n>] [PORT_OFFSET=10000] [FORCE=1]  # isolated rel<XYZ> instance, every image built here (release-gates runs it)
make release-preflight TAG=vX.Y.Z [GATES=a,b] [PORT_OFFSET=…] [DATA_ROOT=…]  # the GPU host is ready for those gates, in seconds
make release-verify TAG=vX.Y.Z                       # the instance runs this commit (tags, working dir, /health, AES key)
make release-gates TAG=vX.Y.Z [PR=<n>] [PORT_OFFSET=…] [GATES=a,b] [CONTINUE=1] [KEEP=1] [RESUME=1]  # GPU host: preflight, unit, integration, tutorials, instance, smokes, teardown -> release-gates/<TAG>/*.json
make release-record TAG=vX.Y.Z [PR=<n>] [APPLY=1]    # Release checks section of .github/RELEASE_NOTES_TEMPLATE.md from those results
make release-main-check TAG=vX.Y.Z [PR=<n>] [OWED=<file>]  # read-only: develop->main PR ready? + after-merge checklist (or the gh pr create command)
```

Scripts in `scripts/release/` (stdlib only, so the GPU host's plain `python3` runs them), tests in
`scripts/tests/test_release_scripts.py`. The agent procedure on top: `.agents/skills/release/SKILL.md` (`/release`).

## Issues

- Every issue carries its metadata from creation. The issue forms set some of it, but `gh issue create` uses none of
  them, so pass it yourself:
  - **Type** (`--type`, always): one of the org's types, `Bug`, `Feature`, `Task` or `Spike`. The type is what kind of
    work it is, so no `bug`/`enhancement` label on an issue. Those two labels are for PRs, which
    `.github/release.yml` sorts the release notes by.
  - **Area labels** (`--label`, at least one): `hub-api`, `ui`, `trust`, `imaging-xnat`, `omop-data`, `flip-utils`,
    `fl-nvflare`, `fl-flower`, `tutorials`, `map-apps`, `infra-aws`, `infra-k8s`, `infra-azure`, `infra-snowflake`,
    `onprem-compose`, `ci`, `testing`, `documentation`, `security`, plus `HDRS` for that award's work
    (`gh label list` has the descriptions).
  - **Project** (`--project FLIP`, always): board `londonaicentre/10`.
  - **Priority** (when known): the board's `Priority` field (`High` / `Medium` / `Low`), never a label. Set it on the
    project item after creating the issue, with `gh project item-edit`, looking up the field and option ids with
    `gh project field-list 10 --owner londonaicentre`.
  - **Milestone** (`--milestone`, only when scheduled): a milestone is a goal with a due date (`gh api
    repos/londonaicentre/FLIP/milestones`). Unscheduled work has none.
  - **Assignee** (`--assignee`) when someone is picking it up; **parent** (`--parent <epic>`) and `--blocked-by` /
    `--blocking` when it belongs to an epic or a dependency is known.
