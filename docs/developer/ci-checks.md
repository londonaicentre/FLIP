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

# CI checks

What runs on a pull request, why a check is skipped, and how to run the static checks locally.

## CI checks on forks

Contributors work from a [fork](../../CONTRIBUTING.md#the-contribution-process), and a fork's CI runs with the fork's own `GITHUB_TOKEN`
and **without** the upstream repository secrets. Workflows that **publish or deploy** therefore cannot run on a fork —
they would only ever fail trying to reach `londonaicentre`-owned resources — so each is guarded with
`if: github.repository == 'londonaicentre/FLIP'` and shows up as **skipped** (neutral, not a red failure) on fork
pushes. These are:

- **Image publishing** — `Build and Push FLARE/Flower FL Docker Images`, the `orthanc`, `omop-db`, `monailabel`,
  `xnat-*`, `flip-api` and `trust-*` GHCR build-and-push workflows, and `mirror_images.yml`.
- **Releases** — `release.yml` and `release-pypi.yml` (git tags, GitHub releases, PyPI publishing), and
  `staging_candidate.yml`.
- **Deploys** — `terraform_plan.yml`, `terraform_apply.yml`, `terraform_drift.yml` and `staging_lifecycle.yml`,
  which a fork can turn on with the `TF_CI_ON_FORK` repository variable.
- **Docs GIFs** — `regenerate_docs_gifs.yml`.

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

## Why a test suite shows as skipped

Skipped is also the normal result for a service test suite your change does not touch. On a PR into `develop` the
service workflows in `GATED_WORKFLOWS` (`scripts/tests/test_pr_paths_changed.py`: `test_flip_ui.yml`, `test_flip_api.yml`,
the trust service suites, `test_snowflake_specs.yml` and `local_auth_smoke.yml`) still start, but each gates its jobs on
[`pr_paths_changed.yml`](../../.github/workflows/pr_paths_changed.yml), which runs the suite only when a changed file
matches the paths that workflow covers — the same list as its push `paths:` filter, plus the gate itself. A PR into
`main` always runs everything. So a `flip-ui`-only change legitimately shows every other gated suite as
skipped, and that is not a fork restriction, a missing check, or something to re-run: check the `changes / decide`
job, which prints the file that matched or the number of files that did not.

Two consequences worth knowing. A suite skips only if **none** of its paths matched, so if you believe your change
affects a suite that skipped, the fix is to add the path it consumes to that workflow's list — in **both** copies,
or `scripts/tests/test_pr_paths_changed.py` fails. And because the gate reads the PR's own file list, editing the
gate re-runs every suite.

## GitHub Secrets for CI

Test workflows need no secrets beyond `CODECOV_TOKEN`: the credentials of their throwaway stacks are generated per
run, so they behave the same on a pull request from a fork. Deployments read GitHub environment secrets. See
[.github/SECRETS.md](../../.github/SECRETS.md) for the complete list and how to add one.

## Secret scanning (detect-secrets)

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

## Checkov security lint (Terraform)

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

## TFLint (Terraform)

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

## Snowflake trust roots (Terraform)

The trust's Snowflake infrastructure is **three** roots with **separate state** (FLIP#1581, epic
FLIP#1589), neither holding hub credentials:

| Root | Tier | Applied by | When |
| --- | --- | --- | --- |
| `trust/deploy/terraform/snowflake-identity` | identity | the account's user administrator (`USERADMIN` or `ACCOUNTADMIN`) | once, before the other two |
| `trust/deploy/terraform/snowflake-platform` | break glass | a **person** user with **MFA**, `ACCOUNTADMIN`, or the role that owns objects with `account_admin = false` | rarely, by hand, never in CI |
| `trust/deploy/terraform/snowflake` | workload | `FLIP_<CODE>_DEPLOY_USER` (`TYPE = SERVICE`, key pair) | every deploy |

The identity root creates the seven `FLIP_<CODE>_*` roles, the role hierarchy and the deploy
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
root: the deploy role receives exactly those three account privileges and no others, the
break-glass identity authenticates with MFA, and no password, passcode or key is ever a Terraform
variable. Read both READMEs before changing either: secrets are written by `make sync-kit`
(FLIP#1582), never by Terraform.

## Azure trust node checks (Terraform)

`trust/deploy/terraform/azure` (FLIP#1390) carries its own credential-free checks: `make -C trust/deploy/terraform/azure test`
runs `terraform test` with a mocked `azurerm` provider in every root and module plus the static pytest guards, and
`make -C trust/deploy/terraform/azure lint` runs `terraform fmt`, tflint with the azurerm ruleset, and checkov's full
Azure check set (`make -C trust/deploy/terraform/azure checkov` alone, through `uvx` at the AWS lint's pinned version).
CI runs both in the "Azure node checks" job of `validate_terraform_azure.yml`. The static guards enforce the cost and safety
rules a plan cannot show: no target skips Terraform's confirmation, every provider block and `az` call names the
subscription explicitly, no real subscription or tenant IDs in tracked files, no inbound NSG rules, and the VM's NIC
always behind its own NSG. Deliberate checkov or tflint exceptions are written in-code with a reason, as for AWS; a `checkov:skip` without
one fails the lint.
