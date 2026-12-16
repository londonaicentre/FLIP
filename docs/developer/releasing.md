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

# Cutting a release

Releases are cut from `main`. The version is set in the root `pyproject.toml`, and merging to `main` triggers [`.github/workflows/release.yml`](../../.github/workflows/release.yml), which reads that version, creates a `v<MAJOR.MINOR.PATCH>` git tag, and publishes a GitHub Release with auto-generated notes. On the same merge, the per-service `.github/workflows/docker_build_*.yml` workflows rebuild every service and push the `:prod` image tag (alongside `:<sha>`) to GHCR. There is no separate release-publishing step beyond merging to `main`.

`release.yml` does not finish when the GitHub Release is published. Because the `v<X.Y.Z>` tag is pushed with the workflow's own `GITHUB_TOKEN` — and GitHub starts no workflow for an event created that way — it explicitly dispatches every image build *at the tag*, so the `:v<X.Y.Z>` images carry `FLIP_RELEASE=v<X.Y.Z>` rather than the `sha-<short7>` the branch build bakes. It then **waits** for those runs to go green and dispatches `terraform_apply.yml` on `refs/heads/main` with `release_tag: v<X.Y.Z>`, which re-pins production onto the release images (FLIP#1283). The GitHub Release is created **last**, after the apply has been dispatched: everything after the tag is keyed on the Release not existing, so creating it earlier would let a failed dispatch go green on a re-run with production still on the previous release. Three things follow for whoever cuts the release:

- **The release job runs as long as the slowest image build** (xnat-web, ~30 min). A red build, or an expired wait budget, fails the release job and names what to re-run; production stays on the sha pin it got from the push apply. Re-running `release.yml` is safe — everything after the tag is keyed on the GitHub Release not existing, so a re-run re-dispatches the builds and re-tries the apply.
- **Nothing may merge to `main` during the wait.** The release apply runs `main` as it is when the dispatch fires, so a hotfix merged in that window would have the *release's* images applied over its code — a silent production rollback. Both ends refuse it: `release.yml` checks `main`'s HEAD before dispatching, and `terraform_apply.yml` refuses unless `release_tag` resolves to the very commit it has checked out. Recovery is to cut a release from the newer commit, not to re-run the old one.
- **The release apply can hold on the FL gate.** Re-pinning changes the FL task-definition tag, which `deploy/aws/scripts/check-fl-plan-impact.sh` treats as FL-affecting, so the release apply waits at *Wait for FL quiescence*. Quiesce FL, then approve the `fl-quiesce-prod` environment on that run; with `FL_QUIESCE_AUTO_PROD=true` the approval is consent only and the apply quiesces FL itself — see [`deploy/aws/README.md`](../../deploy/aws/README.md#release-applies-pinning-vxyz-instead-of-the-sha-flip1283).

## Two release trains, two tag namespaces

A push to `main` cuts **two independent releases**, from two independently-versioned artefacts. They must never share a tag namespace: each workflow skips its own release when it finds its tag already present, so a version number claimed by one artefact would silently suppress the other's release — or, for flip-utils, its PyPI publish.

| Artefact | Version source | Workflow | Tag | Release title |
| --- | --- | --- | --- | --- |
| FLIP platform | root [`pyproject.toml`](../../pyproject.toml) | [`release.yml`](../../.github/workflows/release.yml) | `v<X.Y.Z>` | `Release v<X.Y.Z>` |
| flip-utils (PyPI `flip-utils`) | [`flip-utils/flip/__init__.py`](../../flip-utils/flip/__init__.py) | [`release-pypi.yml`](../../.github/workflows/release-pypi.yml) | `flip-utils-v<X.Y.Z>` | `flip-utils v<X.Y.Z>` |

The `flip-utils-` prefix is what keeps them apart: every `git tag --list 'v*.*.*'` lookup in the release and preview workflows matches platform tags only, so each train's changelog spans its own history. **Do not drop the prefix or widen those globs** — the two version sequences advance independently and will overlap.

> **Historical note:** flip-utils 0.4.1 was released just before this split and originally tagged `v0.4.1`, in the platform namespace. It was retro-tagged as `flip-utils-v0.4.1` (same commit, `c55f79e8`) and the old tag deleted, so the two namespaces are clean from `v0.4.0` / `flip-utils-v0.4.1` onwards. The published PyPI artefact was never affected.

See [flip-utils and the PyPI release path](#flip-utils-and-the-pypi-release-path) below and [`flip-utils/CONTRIBUTING.md`](../../flip-utils/CONTRIBUTING.md) for the flip-utils train in detail.

## Versioning

FLIP follows [Semantic Versioning](https://semver.org/). The version in the **root** [`pyproject.toml`](../../pyproject.toml) is the FLIP release version — it is what `release.yml` reads to create the git tag.

`develop` is always the **next minor** release, as `main` is in Kubernetes and Rust: a release from `develop` bumps the minor (`v0.16.2` → `v0.17.0`), and a patch release (`v0.16.3`) comes only from a hotfix branch off `main` ([Hotfixes](#hotfixes)). Staging candidates rely on it: `staging_candidate.yml` names develop's builds `v<minor + 1>.0-dev.N` after the newest release, so a candidate sorts below the next release from `develop`. A `develop` release numbered as a patch would sort *below* those candidates, and a staging trust on one would never move to it.

Separately, [`flip-utils/flip/__init__.py`](../../flip-utils/flip/__init__.py) carries `__version__`, the version of the published `flip-utils` package. It is what `release-pypi.yml` reads, and it is **not** required to track the root version.

Each service has its own version string:

- [`flip-api/pyproject.toml`](../../flip-api/pyproject.toml)
- [`flip-ui/package.json`](../../flip-ui/package.json)
- [`trust/trust-api/pyproject.toml`](../../trust/trust-api/pyproject.toml)
- [`trust/imaging-api/pyproject.toml`](../../trust/imaging-api/pyproject.toml)
- [`trust/data-access-api/pyproject.toml`](../../trust/data-access-api/pyproject.toml)
- [`fl-services/nvflare/fl-api-base/pyproject.toml`](../../fl-services/nvflare/fl-api-base/pyproject.toml)
- [`fl-services/flower/fl-api-flower/pyproject.toml`](../../fl-services/flower/fl-api-flower/pyproject.toml)

These **follow the root version**: every release sets each of them to the release version, whether or not that service changed, so all the services of a release carry one number. Per-service versions are informational (deployments select images by tag, not by version string). What a running container *reports* as its version is different: the service images (flip-api, trust-api, imaging-api, data-access-api and both FL APIs) bake `FLIP_RELEASE` — the `v<X.Y.Z>` release tag, or the `sha-<short7>` tag of a branch build — and their `/health` returns that, so a container names its build rather than a pyproject number two builds can share, and the Connection Status page names the build a site runs (FLIP#1204). A local build carries no `FLIP_RELEASE` and falls back to the pyproject version.

The tooling and scaffolding projects — `trust/omop-db` (`omop-db-tools`), the dataset tooling under `fl-tutorials/datasets/`, the tutorial and `fl-apps` projects, `docs/`, `deploy/aws/` and `trust/xnat/tests/` — carry a placeholder version (`0.1.0` or `1.0.0`) that a release does not bump and nothing reads. The omop-db image does not install `omop-db-tools`; like every image, it is versioned by its tag, and a release publishes it at `:v<X.Y.Z>`.

## Pre-release checklist

Before opening the release PR from `develop` to `main`:

The mechanical steps are make targets (FLIP#1608), each a script under [`scripts/release/`](../../scripts/release):

| Target | Does |
|---|---|
| `make release-prepare TAG=v<X.Y.Z>` | Refuses while a merged PR is unlabelled; sets the root and every service to the release version, bumps flip-utils (if changed); `make lock`; pins the docs GIFs the release ships (`docs/docs-gifs-release.json`); empties *Release checks*. `DRY_RUN=1` previews. |
| `make release-instance TAG=… PR=<n>` | An isolated `FLIP_INSTANCE` (`rel<XYZ>`, ports moved by `PORT_OFFSET`, fresh secrets) with every image built from the checkout at `:rel<XYZ>`. Each trust keeps its data in its own folder under `<DATA_ROOT>/rel<XYZ>` (default `.release-data/`), and runs as the operator (`FLIP_UID`) when the operator has no passwordless sudo, so no step waits for a password. `release-gates` runs it; on its own it is for debugging. |
| `make release-preflight TAG=… [GATES=…]` | Checks the GPU host in seconds for what the selected gates need: Docker can still create a network, the instance's ports are free and nothing is left of an earlier run of it, every tutorial's data is present (an absent access-controlled dataset only warns: its tutorial is skipped), Docker's disk has room, and whether another process holds the GPU. `release-gates` runs it first and stops if it fails. |
| `make release-verify TAG=…` | Proves the instance runs this commit: image tags, compose working directory, `/api/health`, AES key match. |
| `make release-gates TAG=… PR=<n>` | On the GPU host, quickest first: `unit_test`, `integration_test` and both tutorial suites on a quiet host (the FLARE tutorials `TUTORIAL_JOBS` at a time, default 2, while the instance's FL images build beside them; two together peaked at 29.9 GB on a 32 GB card, so use `TUTORIAL_JOBS=1` when someone else is on the GPU), then the instance, both smokes and teardown, which also removes the instance's data; one JSON result per gate under `release-gates/<TAG>/`, recording the host's tool versions, whom the trusts ran as and a fingerprint of each tutorial dataset, and every container's log when a stack gate fails. `RESUME=1` skips the gates that already passed at this commit. Run it from a dedicated release worktree: the instance writes `trust/.env.<KIT>.development`, the files a developer's own trusts use, so it refuses a checkout whose kits another stack wrote. |
| `make release-record TAG=… PR=<n> APPLY=1` | Writes *Release checks* from those results, refusing results from another commit. |
| `make release-main-check TAG=… [OWED=<file>]` | Read-only. Checks the `develop` → `main` PR is MERGEABLE, its branch-origin and (if flip-utils changed) version-bump checks passed, the notes preview is posted and `docs/docs-gifs-release.json` pins this version, then prints the after-merge checklist; with no PR yet, prints the `gh pr create` command for it. |

The list below is what they check and do, and what stays manual (the notes' prose, Dependabot fixes, the PRs).

- `develop` is green in [CI](https://github.com/londonaicentre/FLIP/actions).
- All PRs intended for this release are merged into `develop` and carry an appropriate label. The release-notes categories come from [`.github/release.yml`](../../.github/release.yml): `enhancement`, `bug`, `documentation`, `ci`, `chore` and `dependencies`. PRs labelled `ignore-for-release` are excluded.
- Bump the `version` in the root `pyproject.toml` to the new release version. Set every service file listed under [Versioning](#versioning) to the same version.
- If `flip-utils/**` changed in this release, bump `__version__` in [`flip-utils/flip/__init__.py`](../../flip-utils/flip/__init__.py) — [`check-version-bump.yml`](../../.github/workflows/check-version-bump.yml) fails the `develop` → `main` PR unless it is valid semver and strictly higher than the latest `flip-utils-v*.*.*` tag. It need not match — or differ from — the root version; the two trains tag in separate namespaces (see [flip-utils and the PyPI release path](#flip-utils-and-the-pypi-release-path)).
- Curate the release-notes header in [`.github/RELEASE_NOTES_TEMPLATE.md`](../../.github/RELEASE_NOTES_TEMPLATE.md) — Highlights, Breaking Changes, **Site upgrade**, New Features, Bug Fixes. Editing the file is the only way to change those sections; the preview comment on the PR is regenerated from it on every push. The *Site upgrade* section is the prompt trust operators act on (FLIP#1204): say whether the upgrade is required, the ordering (hub first / sites first / one Deployment-Mode window — a flag-day such as FLIP#1179's cipher change or an FL-framework bump is the latter), and whether a **refreshed kit** is needed because the Hub-shared block changed.
- Run **`/audit-tutorial <name>` over the catalogue** (Claude Code; the `tutorial-contract` skill under `.claude/skills/` reads as Markdown for a manual pass): the guards, the GPU-free NVFLARE export, the registrations and the README checklist (figure, Expected performance, References, demo video) per tutorial. `make -C fl-tutorials test` already carries the catalogue guard (`tests/test_tutorial_catalogue.py`); the audit is for what a test cannot judge.
- Run the **full tutorial suite, for both backends, on a GPU host**: `make -C fl-tutorials run-all-tutorials`, then `make -C fl-tutorials run-all-tutorials FL_BACKEND=flower`. Each target stops on the first failure, so a green pair means every example in the catalogue ran end to end, except an access-controlled one: `biomarker_causal_discovery` needs a cohort built from the reader's own ADNI download, which no release host may hold, so when it is absent the loop prints `⏭️ tutorial … skipped` and carries on, and `make release-record` names it as skipped rather than passed. This is the only check that exercises the tutorials' training behaviour — CI is CPU-only by design ([`fl-tutorials-tests.yml`](../../.github/workflows/fl-tutorials-tests.yml)) and no GitHub-hosted runner has a GPU — so a release that skips it ships published examples nobody has run. Both run the simulator in the `flip-utils` environment, so no FL image is needed; the FL images are exercised by the smoke test below. Fetch every input first, since a missing one fails its tutorial at once: each dataset (`make -C fl-tutorials download-<dataset>-data`, and `prepare-prostate-local-data NUM_CASES=12` for prostate; see [`fl-tutorials/README.md`](../../fl-tutorials/README.md)) and the Ark+ checkpoint the three Ark+ tutorials load (`make download-raw-checkpoint` in each, or request access through the Ark+ form; it is not in any dataset download). The TotalSegmentator inference tutorial needs a GPU and TotalSegmentator's weights; its `make run` fetches them with `make download-weights`, so the host needs a route to GitHub's release assets on the first run.
- Run the **full-platform smoke test, for both backends, against a running deployment**: `make e2e_smoke`, then `make e2e_smoke FL_BACKEND=flower`. It drives the whole path a user sees — create project, trust approval, training, download results — and is likewise out of CI, being heavy and long-running. [`flip-api/AGENTS.md`](../../flip-api/AGENTS.md#end-to-end-smoke-test) carries the flags, the spleen, prostate and EHR variants, and how to smoke a remote hub.
- Record both runs in the *Release checks* section of [`.github/RELEASE_NOTES_TEMPLATE.md`](../../.github/RELEASE_NOTES_TEMPLATE.md). That section is published with the release, so an unticked box is visible on the PR and on the release page.
- Run `make unit_test` and `make integration_test` locally.

## Cutting the release

1. From a branch off `develop`, commit the version bumps above and open a PR targeting `develop` with title `Release v<X.Y.Z>`.
1. Once that merges and CI is green, open a PR from `develop` to `main`. [`validate_branch_origin.yml`](../../.github/workflows/validate_branch_origin.yml) rejects any PR to `main` that does not come from `develop` or, for a hotfix, from a `hotfix/*` branch (see [Hotfixes](#hotfixes)).
   **Merge it with a merge commit — never squash or rebase.** A squash leaves `main` with `develop`'s content but none of its history, so the *next* release PR conflicts on every file touched since the previous real merge (v0.5.0 was squashed and v0.6.0 hit 168 spurious conflicts). If that has already happened, reconcile once with `git merge -s ours --no-ff origin/main` on `develop` — it records `main` as an ancestor without changing a file — through a PR into `develop`.
1. On that PR, check the automated gates before merging:
   - [`pr-release-notes-preview.yml`](../../.github/workflows/pr-release-notes-preview.yml) posts a **release-notes preview** comment — the rendered template header plus the generated changelog — and updates it in place on every push. Read it as the last check that the notes are right.
   - [`check-version-bump.yml`](../../.github/workflows/check-version-bump.yml) and [`check-package-metadata.yml`](../../.github/workflows/check-package-metadata.yml) run when `flip-utils/**` changed.
1. On merge to `main`:
   - [`release.yml`](../../.github/workflows/release.yml) reads the root `pyproject.toml`, creates the `v<X.Y.Z>` git tag (the tag it pushes is on `main` by construction, which is what the image workflows' release-tag guard checks), and publishes the GitHub Release named `Release v<X.Y.Z>` with auto-generated notes.
   - [`release-pypi.yml`](../../.github/workflows/release-pypi.yml) reads `flip-utils/flip/__init__.py` and, if that version is not yet tagged, lints + tests + builds the package, publishes it to PyPI via OIDC trusted publishing, tags it, and publishes a GitHub Release named `flip-utils v<X.Y.Z>` with the build artifacts attached. Its notes list only the PRs that changed `flip-utils/` since the previous `flip-utils-v*` tag ([`flip-utils-release-notes.sh`](../../.github/scripts/flip-utils-release-notes.sh)) and point to the platform release for everything else; it is never marked *Latest*.
   - Every `docker_build_*.yml` workflow under [`.github/workflows/`](../../.github/workflows) rebuilds its service and pushes the `:prod` and `:<sha>` tags to GHCR.
   - `release.yml` then **dispatches** every image workflow — `docker_build_*.yml` and both `fl-docker-build-*.yml` — at the new tag (`gh workflow run <wf> --ref v<X.Y.Z>`), building every image at the release commit, unfiltered, and pushing `:v<X.Y.Z>` (FLIP#1204). This is the tag hub and sites deploy: a release is one identity across the whole stack, not a different `sha-` per service. The image workflows also carry a `push.tags: ['v*.*.*']` trigger, but it cannot serve the real release: the tag is pushed with the workflow's own `GITHUB_TOKEN`, and GitHub starts no workflow for an event created that way (only `workflow_dispatch` / `repository_dispatch` are exempt) — the push trigger is what a **hand-pushed** tag uses, i.e. a release candidate. `.github/tests/workflows/test_release.py` holds the dispatch roster to the exact set of publishing workflows, so one added without being listed fails CI.
1. Verify on the [Releases page](https://github.com/londonaicentre/FLIP/releases) that the new release exists and the notes look right — the curated header (including *Site upgrade*) now sits above the generated changelog. Verify on [GHCR](https://github.com/orgs/londonaicentre/packages) that every image carries `:v<X.Y.Z>` (`.github/tests/workflows/test_docker_build.py` and `test_fl_docker_build.py` guard the triggers) and that the `:prod` tags were updated. If the package was released, verify it on [PyPI](https://pypi.org/project/flip-utils/).

## Rolling the release out

The release is not deployed by merging. Two steps, in this order:

1. **Hub.** Enable Deployment Mode, wait for `GET /fl/quiesce` to report no busy net, then `make -C deploy/aws deploy-centralhub HUB=prod TAG=v<X.Y.Z>` (the guard accepts `sha-<short7>` or `v<X.Y.Z>`), then disable Deployment Mode. The UI ships with the release apply: the `ui` job of `terraform_apply.yml` publishes it from the tagged commit once that apply succeeds, so a held apply holds the UI too (FLIP#1186). The user menu then shows `v<X.Y.Z>`. If the `ui` job fails, re-run it from the apply run, or run `make -C deploy/aws deploy-ui HUB=prod` from a checkout at the tag. If the apply that accompanied the merge rotated any Hub-shared value — the AES key, the FL kit date — reconcile the operator env from deployed state and re-issue kits **before** telling sites to upgrade: `deploy/aws/scripts/reconcile_ci_env.py --env prod --compare .env.prod` → `make sync-trust-kits HUB=prod` → `make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=prod`.
1. **Sites, operator-triggered.** Each site's operator moves their FLIP checkout to the tag (`git fetch --tags origin && git checkout v<X.Y.Z>` — the compose files, Makefiles and the verb itself come from the checkout, and the verb refuses a release tag from any other checkout) and runs `make upgrade-onprem-trust KIT=<CODE>` (Kubernetes: `upgrade-trust-k8s`; an EC2 node: `make -C trust/deploy/terraform/aws/ec2 upgrade`, both from a checkout at the tag), which defaults to the release the hub now reports. Nothing pushes upgrades to sites; the release notes' *Site upgrade* section is the prompt, and the Connection Status drawer shows which containers are still on another build. The full operator runbook is `docs/source/sys-admin/admin-upgrading-sites.rst`. A release that moves `xnat-db` to a newer PostgreSQL major (12 to 16, FLIP#1812) dumps and restores XNAT's database inside that same upgrade and keeps the old cluster for a rollback; say so in the *Site upgrade* section, since `make -C trust/xnat xnat-db-remove-old-cluster KIT=<CODE> HUB=<env> YES=1` (Helm: `make -C trust/deploy/helm xnat-db-remove-old-cluster YES=1`) is the operator's last step once the site is confirmed.

## Release notes

There is no `CHANGELOG.md` — the GitHub Releases page is the changelog. Release notes come from two pieces:

- **The generated changelog** — GitHub's release-notes API lists every PR merged since the previous `v*.*.*` tag, plus a contributors section, categorised by PR label according to [`.github/release.yml`](../../.github/release.yml): `enhancement`, `bug`, `documentation`, `ci`, `chore` and `dependencies`, then Other Changes. PRs labelled `ignore-for-release` are excluded. Curating this means labelling each PR correctly **before** it merges into `develop` — it cannot be fixed at release time.
- **The hand-written header** — [`.github/RELEASE_NOTES_TEMPLATE.md`](../../.github/RELEASE_NOTES_TEMPLATE.md), with `{{VERSION}}`, `{{TAG}}`, and `{{PREV_TAG}}` substituted. Edit this file on the release branch to fill in Highlights and the Breaking Changes / New Features / Bug Fixes summaries.

Both are rendered into the preview comment on the `develop` → `main` PR (and on a hotfix PR), and both go into the platform release published by `release.yml` — the template header above the generated changelog. `release.yml` pipes the notes through `scripts/release/acknowledgements.py`, which fills the template's *Acknowledgements* section with the distinct authors of the PRs the changelog lists, bots left out (FLIP#2307). The flip-utils release carries neither: it lists the PRs that changed the package. (Until FLIP#1204 the platform release carried the generated changelog only, so the curated sections never reached the page trust operators read.)

## flip-utils and the PyPI release path

`flip-utils` is the only component published as a package ([`flip-utils` on PyPI](https://pypi.org/project/flip-utils/)), so it has a release path of its own driven by `__version__` in [`flip-utils/flip/__init__.py`](../../flip-utils/flip/__init__.py) rather than the root `pyproject.toml`.

The two paths use **separate tag namespaces** — `v<X.Y.Z>` for the platform, `flip-utils-v<X.Y.Z>` for the package (see [Two release trains, two tag namespaces](#two-release-trains-two-tag-namespaces) above) — and each skips when its own tag already exists. Bump only the root version and you cut a platform release; bump only `__version__` and you cut a package release. Because the namespaces no longer collide, bumping both in the same release PR is safe: the two workflows tag independently and neither can suppress the other, even when the version numbers happen to match.

Full detail — the per-PR gates, the trusted-publishing setup, and the `release.sh` manual fallback — is in [`flip-utils/CONTRIBUTING.md`](../../flip-utils/CONTRIBUTING.md).

## Deploying the release

Hub infrastructure is applied by CI on the merge to `main` (`terraform_apply.yml`, FLIP#962); the hub's ECS services move to the release with `make -C deploy/aws deploy-centralhub HUB=prod TAG=v<X.Y.Z>` and the sites follow on their operators' command — see [Rolling the release out](#rolling-the-release-out) above and [`deploy/aws/README.md`](../../deploy/aws/README.md) for the hub-side detail (Deployment Mode, rollback). For staging, no release tag is required: merging to `develop` publishes `:stag` images and applies stag automatically; a stag site can be moved to a specific build with `TAG=sha-<short7>`.

## Hotfixes

For an urgent fix, a security fix say, that cannot wait for the next release of everything on `develop`. `main` takes PRs from `develop` and from `hotfix/*` branches only, so a hotfix ships the fix alone:

1. Branch `hotfix/v<X.Y.Z>` from the last release tag, where `<X.Y.Z>` is the next patch version: `git switch -c hotfix/v0.13.2 v0.13.1`.
1. Add the fix. When it was reviewed on its own PR to `develop`, cherry-pick that PR's commits (`git cherry-pick -x`); otherwise commit it here.
1. Bump the patch version in the root `pyproject.toml` (and the root `uv.lock`), in every service under [Versioning](#versioning) and, if `flip-utils/**` changed, in `flip-utils/flip/__init__.py`. Fill in `.github/RELEASE_NOTES_TEMPLATE.md` as for any release: *Site upgrade* says whether sites must upgrade, and *Release checks* records the pre-release checks you ran, which are at least the ones that exercise the fix.
1. Open a PR from `hotfix/v<X.Y.Z>` to `main`. `validate_branch_origin.yml` accepts it and the release-notes preview runs on it; `check-version-bump.yml` does not, so a flip-utils bump (step 3) is yours to check. Merge it with a merge commit: `release.yml` then releases `v<X.Y.Z>` as above, and *Nothing may merge to `main` during the wait* applies.
1. Merge `main` back into `develop` through a PR, again with a merge commit, so `develop` carries the fix, the new version and the release notes, and the next `develop` → `main` PR does not conflict with the hotfix.

## Testing a release candidate before merge to main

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
