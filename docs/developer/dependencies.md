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

# Dependencies

## Dependency cooldown (supply-chain protection)

Recent npm and PyPI supply-chain attacks follow a consistent pattern: a maintainer's credentials are compromised, a
malicious release is published, the community detects it, and the package is yanked — usually within a few hours. To
keep poisoned releases out of FLIP's CI, developer machines, and Trust-side containers, FLIP enforces a **72-hour
cooldown** on dependency installs:

> No FLIP build, CI or local, may install a Python or JavaScript package whose release timestamp on its upstream
> registry (PyPI / npm) is less than 72 hours old. This applies to direct **and** transitive dependencies.

The policy is enforced through native package-manager configuration:

- **uv (Python)** — every `pyproject.toml` sets `tool.uv.exclude-newer = "3 days"`, so `uv lock` and `uv add` never
  resolve a release younger than 72 hours (the `uv.lock` records this as a rolling `exclude-newer-span`). The
  **Dependency Cooldown Check** job in [`secret-scanning.yml`](../../.github/workflows/secret-scanning.yml) runs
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

### Emergency override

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

### Security floors

Upgrading the lockfile clears a Dependabot alert; a floor keeps it cleared. Without one, a later `uv lock` that has to
re-resolve the package (because a new dependency caps it, say) can quietly pick a vulnerable release again. With one,
that `uv lock` fails instead. When you fix an alert:

- **Raise any floor the package already has** to the fixed version: a dependency specifier, a `[tool.uv]
  constraint-dependencies` entry, or an `overrides` entry in `flip-ui/package.json`.
- **Add one in any project that ships**, meaning a service image, an FL image, `flip-utils`, `flip-ui` or
  `trust/xnat/export-mask`. A transitive Python fix goes in `constraint-dependencies` with the advisory IDs beside it;
  a transitive npm fix goes in `overrides`.
- **Leave dev and docs tooling lock-only** (`docs/`, `deploy/aws/`, dev-only groups) unless the first rule
  applies. None of it ships: the four API images (`flip-api`, `trust-api`, `imaging-api`, `data-access-api`) are
  built without their dev groups, which reach only the `-dev` images development pulls (FLIP#2276). The FLARE
  `fl-api` image is the one exception: it still installs its dev group.

`constraint-dependencies` is read only by uv. Every service and FL image installs from its uv lockfile (the Flower
`fl-base` through `uv export`), so a floor reaches those images through the lock. `trust/monailabel` is not a uv
project: it pins with `trust/monailabel/constraints.txt`, so a fix there goes into that file. A downstream `pip install flip-utils` sees only the
dependency specifiers, which is why a vulnerable direct dependency of `flip-utils` also needs its specifier raised.

## Third-party container images (one registry per trust node)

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
