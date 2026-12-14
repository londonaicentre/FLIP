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

# FLIP Front-End

The **flip-ui** is the web-based user interface for the FLIP platform. It provides researchers and administrators with
a portal to manage projects, monitor federated learning jobs, inspect cohort query results, and retrieve trained models.

## Deployment

### Local development

The flip-ui runs as a Docker container (Vite dev server) in the full local stack:

```bash
make ui            # starts the UI only
```

or as part of the full platform:

```bash
make up
```

Open `http://localhost:<UI_PORT>` (plain HTTP), with `UI_PORT` set in
[`.env.development.example`](../.env.development.example).

Sign-in only works on a port the local Keycloak realm registers as a browser origin. The realm registers
`http://localhost:<UI_PORT>` for whatever `UI_PORT` the env file sets, plus 44350–44359, so the shipped `44350`
and any other free port work. See [deploy/keycloak/README.md](../deploy/keycloak/README.md).

### Staging and production (AWS)

The UI is served as **static assets from S3 behind CloudFront** at the canonical subdomain
(`stag.flip.aicentre.co.uk` / `app.flip.aicentre.co.uk`). CloudFront relays `/api/*` to the internal NLB's web listener, so users and
trusts keep hitting the same URLs. There is no flip-ui container on the stag/prod hub (ECS Fargate) — only flip-api
and the FL services. See [deploy/aws/README.md](../deploy/aws/README.md#flip-ui-on-s3--cloudfront)
for the full rollout.

Deploy from the working tree with:

```bash
cd deploy/aws
make deploy-ui HUB=stag     # or HUB=prod for prod
```

This runs `npm ci && npm run build:deploy` (whose `postbuild:deploy` writes `dist/js/window.js` from the target
environment's values) and publishes `dist/` to the UI bucket with `scripts/publish-ui.sh`. Nothing is invalidated:
`index.html` and `window.js` are served `no-cache`. CI runs the same script after every successful apply
(`publish_ui.yml`, FLIP#1186); `make deploy-ui` is the manual fallback and rollback.

## Public demo build

A read-only, fully-offline demo of FLIP on example data, safe to host unauthenticated: five
federated projects (Ark+ fine-tuning and evaluation, EHR risk prediction, spleen 3D segmentation
and its evaluation), one per workflow the platform supports. It is the real SPA built with
`--mode demo` (`VITE_DEMO` inlined to `true`): the auth guard is bypassed, no Amplify/Cognito call
is ever made, and every API request is answered by an in-browser MirageJS server
([`mocks/demo-server.ts`](mocks/demo-server.ts)) with **no passthrough** — a published demo bundle
cannot reach a real backend — and nothing it serves can be downloaded.

The projects are registered in [`mocks/demo/registry.ts`](mocks/demo/registry.ts), one directory
each under [`mocks/demo/projects/`](mocks/demo/projects/): a `register.ts` that wires up the
fixtures, the fixtures in `data/`, and a `capture.json` with the run they came from and a map from
each captured trust to a site of the demo roster ([`mocks/demo/roster.json`](mocks/demo/roster.json):
two sites named after the partner institutions, with demo-only identities). The fixtures on disk are
already on that demo world, because the bundle ships them as they are: nothing is scrubbed in the
browser. To add or re-capture a project:

```bash
make capture-demo-project EXTRA_ARGS="--project-id <uuid> --slug <name>"  # writes projects/<name>/data/, lists its trusts
# write projects/<name>/capture.json (trustMap: every listed trust -> a roster site id, or null to drop it)
npm run demo-fixtures -- scrub <name>   # rewrites data/ onto the demo world, refusing an unmapped trust
npm run demo-fixtures -- check          # every fixture file is clean (also run by the unit tests)
```

[`scripts/demo-fixtures.mjs`](scripts/demo-fixtures.mjs) maps trusts, recomputes counts, replaces
every identity with the demo user, re-keys captured ids, drops the SQL licence header, and refuses a
production name, a URL, an IP address or a foreign e-mail. `npm run build:demo` runs the same check
over the built bundle, then checks that it carries every sentinel
[`scripts/assert-no-demo-artefacts.mjs`](scripts/assert-no-demo-artefacts.mjs) looks for in a deploy build, so a
sentinel that no longer matches what the demo emits fails there.

```bash
npm run demo          # dev server at http://localhost:4174/ (base "/")
npm run build:demo    # production bundle under dist-demo/ (base "/"), never in the real build's dist/
npm run serve:demo    # preview the built bundle at http://127.0.0.1:4174/
```

With `serve:demo` running, `npm run test:public-demo` walks the built bundle as a visitor would
([`test/cypress/public-demo/walk.cy.ts`](test/cypress/public-demo/walk.cy.ts): every project opens,
a cold deep link renders, Connection Status names the two demo sites, no download control shows).
CI runs the build and the walk on every flip-ui change (the *Public demo* job of `test_flip_ui.yml`).

The build regenerates `dist-demo/js/window.js` from
[`scripts/generate-demo-window-js.sh`](scripts/generate-demo-window-js.sh), which reads no
environment and points at no real backend. The demo is served at the root of its own host (FLIP#2012),
never on the real app's origin: `.github/workflows/publish_demo.yml` publishes `dist-demo/` to its own
bucket after each apply, and `make -C deploy/aws deploy-demo HUB=stag|prod` is the manual
fallback.

The demo is a point-in-time capture, not a live system, and says so twice: `window.RELEASE_VERSION`
is stamped `demo/<latest-capture-date>+<git-short-sha>` (the date is grepped out of the registers
so it can't drift from them), and every page renders a small, non-dismissible banner
([`src/demo/DemoBanner.vue`](src/demo/DemoBanner.vue), mounted in `App.vue` outside
`<router-view>` so it survives every route) naming the capture window.

## Configuration

The flip-ui reads its runtime configuration from `window.*` globals set by
`public/js/window.js` (template: [`public/js/window.js.example`](public/js/window.js.example)). That file is **gitignored and generated** from environment
variables by [`scripts/generate-window-js.sh`](scripts/generate-window-js.sh):

- In local dev: generated automatically by the `predev` npm hook (before `npm run dev`), reading the env vars
  that docker-compose passes into the container. The dev container runs as root, so `make up` and `make ui`
  create the file (and the `node_modules` mount point) as you first; the hook's redirect keeps that owner.
- In stag/prod: generated by `make deploy-ui` before the S3 sync, reading the values sourced from `.env.stag` /
  `.env.prod`.

No environment-specific Cognito IDs or API URLs live in the repo. The script writes `public/js/window.js` in local dev
and `dist/js/window.js` for a deploy. The same env vars drive the rest of the stack, so there is no `VITE_`-prefixed
copy to keep in sync.

| Variable | Description |
| --- | --- |
| `AUTH_BACKEND` | Identity provider the hub runs: `cognito` (default when unset — stag/prod) or `keycloak` (the dev stack). Must match flip-api's `AUTH_BACKEND`. |
| `AWS_COGNITO_USER_POOL_ID` | Cognito User Pool ID (required when `AUTH_BACKEND=cognito`) |
| `AWS_COGNITO_APP_CLIENT_ID` | Cognito App Client ID (required when `AUTH_BACKEND=cognito`) |
| `KEYCLOAK_PUBLIC_URL` | Base URL of Keycloak as the **browser** reaches it, e.g. `http://localhost:8180`, the dev stack's `KEYCLOAK_PORT` (required when `AUTH_BACKEND=keycloak`; emitted as `window.KEYCLOAK_URL`) |
| `KEYCLOAK_REALM` | Keycloak realm (required when `AUTH_BACKEND=keycloak`) |
| `KEYCLOAK_CLIENT_ID` | Keycloak public client the UI signs in with (required when `AUTH_BACKEND=keycloak`) |
| `CENTRAL_HUB_API_URL` | Full base URL of the flip-api backend, including `/api` (required) |
| `BLACKLISTED_MODEL_FILES` | Comma-separated file names to reject in model uploads |
| `VITE_DEMO` | Selects the public demo bundle (bypasses Cognito, offline Mirage API). **Never set this in the environment — see warning below**; it is inlined automatically by `npm run build:demo` / `npm run demo` (`--mode demo`). |

Authentication sits behind a provider seam ([`src/auth/`](src/auth/), FLIP#919): the store, router guard, axios
interceptor and auth pages speak only the `AuthProvider` contract in `src/auth/provider.ts`, and `getAuthProvider()`
picks the implementation once at boot from `window.AUTH_BACKEND`.

- **Cognito** (`src/auth/cognito-provider.ts`, stag/prod) — [AWS Cognito](https://docs.aws.amazon.com/cognito/) through
  `@aws-amplify/auth` (and `@aws-amplify/core`), the only source file allowed to import it, besides its own specs
  (`src/auth/__tests__/cognito-provider*.spec.ts`). The `flip-ui/restricted-imports/*` ESLint blocks enforce this.
  A valid Cognito User Pool and Client ID are required for a production deployment. Every capability is on: temporary-
  password change, TOTP challenge and in-app enrolment, code-by-email password reset, admin-triggered reset, global
  sign-out.
- **Keycloak** (`src/auth/keycloak-provider.ts`, the dev stack) — the OIDC Resource Owner Password grant against the
  realm's token endpoint, no SDK and no redirect, so the same username/password form works. Tokens live in
  `localStorage["flip.auth.keycloak.<clientId>"]` and refresh 30 s ahead of expiry. Its capabilities are off by
  design, except the admin "Reset Password" (flip-api re-sends the user's invite): the password grant cannot run
  Keycloak's required actions (forced password update, TOTP enrolment are browser flows in Keycloak's own UI), and
  Keycloak answers a wrong password and a missing OTP with the same `invalid_grant`, so an in-app TOTP step cannot be
  offered honestly. The pages link out to the Keycloak console instead ("Forgot password?" on the login page), and an
  account with a pending required action gets a "Finish setting up your account in Keycloak" notice with a link.

> **`VITE_DEMO=true` must never reach a production build.** Vite inlines the flag at build time; it short-circuits
> the Cognito session check in [`src/utils/auth.ts`](src/utils/auth.ts) and boots the demo MirageJS server from
> [`src/main.ts`](src/main.ts), so a build carrying it ships an unauthenticated app. Every `npm run build*` therefore
> refuses to proceed if it is set to `true` in the environment (enforced by
> [`scripts/check-build-flags.mjs`](scripts/check-build-flags.mjs) and a second check in
> [`vite.config.mts`](vite.config.mts)). Never set `VITE_DEMO` at all — the demo build gets it from `--mode demo`.

### Dependency scoping

**Production source may not import a package that is only declared in `devDependencies`, nor one that is
declared nowhere and resolves through npm's hoisting of a parent's tree.** "Production source" is everything
the deployed bundles reach: `src/`, minus its test files, plus `mocks/` — which `build:demo` pulls into the
public demo bundle.

This is enforced, not just documented: the `flip-ui/dependency-scoping` block in
[`eslint.config.mjs`](eslint.config.mjs) runs `import-x/no-extraneous-dependencies` over exactly that file
set, so `npm run lint` fails in CI the moment an import lands in the wrong stanza.

The rule exists for **Dependabot**, not the build. `vite build` tree-shakes from the entry points and bundles
whatever they reach whichever stanza a package sits in, and every install path in the repo (`npm ci` in CI,
the Dockerfile, `make deploy-ui`) installs both stanzas — so a wrong stanza breaks nothing and is invisible
until it matters. What it changes is the **scope label on a security alert**: a package that ships to users
but sits in `devDependencies` produces an alert labelled "Development", which reads as *not in the production
bundle* and invites a wrongly-dismissed alert on code CloudFront is serving. Correct scoping is also the
precondition for ever adopting `npm ci --omit=dev` here.

Note the rule keys off the **import graph, not the bundle**: a package imported by production source is a
`dependency` even if tree-shaking currently drops it. What production code imports is stable, whereas what
survives tree-shaking silently flips the correct answer whenever an unrelated component starts or stops being
used. A lint rule cannot flag an import that is merely unreachable; when one turns up, remove the dead
importer and the package with it.

Two traps when auditing this by hand:

- **A `from "..."` grep under-reports.** A package loaded only through a dynamic `import("...")` has no static
  import and is still a `dependency`. Test files also live under `src/` (most under `__tests__/` directories,
  plus two flat `*.spec.ts` and the `src/unit-tests/` tree), and their imports — `vitest`, `@vue/test-utils`,
  `@pinia/testing` — are genuinely dev-only.
- **A static import of a side-effecting module is never dropped, even from a branch that folds.** The demo
  mock server may not be imported statically from [`src/main.ts`](src/main.ts); it is loaded through a dynamic
  `import()` inside its folded branch: miragejs patches `Error.prototype` at module scope, so a static
  import drags Mirage, Pretender and lodash (~230 modules) into every production entry chunk. See the comment
  above `bootstrap()`. This is enforced twice, because
  `miragejs` is a legitimate `dependency` (the demo bundle ships it) and so invisible to the scoping rule
  above: the `flip-ui/restricted-imports/*` blocks in [`eslint.config.mjs`](eslint.config.mjs) fail `npm run
  lint` on any static import of `miragejs`/`pretender`/the demo mock server from non-test `src/` code (dynamic `import()`
  stays legal), and [`scripts/assert-no-demo-artefacts.mjs`](scripts/assert-no-demo-artefacts.mjs) carries
  Mirage/Pretender sentinels so the built artefact is checked too — the only guard that also catches a
  folded branch that stops folding.

## Testing

### Unit tests (Vitest)

```bash
cd flip-ui
npm install
npm run test:unit          # one-off run with coverage
npm run test:unit:watch    # watch mode while iterating
```

Unit tests live alongside source under `src/**/*.spec.ts` and run in happy-dom with Pinia / Vue Router stubs.

### End-to-end tests (Cypress)

The Cypress suite under [`test/cypress/integration/`](test/cypress/integration) drives the UI in Chrome against a
**stubbed API** — every backend call is intercepted at the network layer in
[`test/cypress/support/globalIntercepts.ts`](test/cypress/support/globalIntercepts.ts) and Cognito auth is short-circuited
in [`test/cypress/support/cognito.ts`](test/cypress/support/cognito.ts) by writing a fixture token straight into
`localStorage`. The suite needs no real backend, no AWS account and no Cognito user pool.

Specs are split into six groups (`group-1` … `group-6`) so CI can run them in parallel. The split is by file,
not by feature: it only balances the CI matrix shards. To add a spec, put it in the group with the fewest specs
(or the shortest total runtime).

#### Run the full suite locally

Set `VITE_E2E` for this run only (on the command line, as below, or in `.env.e2e`), never in `.env.development`
or exported into your shell. It arms the Cypress auth
seam in `src/utils/auth.ts`, which takes the signed-in user from the `cypress.auth.user` localStorage key instead of
Cognito. Vite also loads `.env.development` for `npm run dev` and `make ui`, so the flag there would send every
page refresh to /auth/login while your real Cognito tokens sit unused. `vite.config.mts` refuses to start with
the flag set in any mode but `e2e`, so a misplaced flag fails loudly.

The other values are dummies (the suite mocks Cognito and the API) and must be in the process environment, as in CI:
the `pretest:start` hook writes `public/js/window.js` from the shell, not from an env file. `CENTRAL_HUB_API_URL`
has no `/api` because the spec intercepts are path-only (`/projects/*`).

```bash
cd flip-ui
npm install
# env scopes the variables to this one command: an exported VITE_E2E would make a later
# `npm run dev` or `npm run build` in the same shell refuse to start.
env VITE_E2E=true CENTRAL_HUB_API_URL=http://localhost:8080 AUTH_BACKEND=cognito \
    AWS_COGNITO_USER_POOL_ID=eu-west-2_DUMMY1234 AWS_COGNITO_APP_CLIENT_ID=dummyclientid1234567890ab \
    BLACKLISTED_MODEL_FILES=flip.py,server_app.py \
    npm run test:ci        # boots the dev server on :4173 and runs cypress
```

`make e2e_test` does the same from a `.env.e2e` holding those variables, one `NAME=value` per line, and runs
Cypress from its Docker image.

`test:ci` uses `start-server-and-test` to start the Vite dev server (`npm run test:start`, plain HTTP on
`http://localhost:4173`, `--mode e2e`) and then runs `cypress run --browser chrome`
against it. The non-privileged port `4173` avoids the need to run with `sudo` on Linux/macOS and matches the
port used in CI.

To open the Cypress GUI for interactive debugging:

```bash
npm run test:start &       # in one shell, with the variables above exported — leave running
npx cypress open           # in another — pick a spec
```

#### Typecheck the test tree

```bash
npm run test:types         # tsc --noEmit -p test/tsconfig.json
```

The Cypress tree has its own TS project ([`test/tsconfig.json`](test/tsconfig.json)) that `npm run lint`
(eslint over `src/` only) never sees, so CI runs this as a separate step to keep the custom-command
declarations honest.

#### Run a single group

```bash
# with the dev server running (npm run test:start &), then in another shell:
npx cypress run --browser chrome --spec 'test/cypress/integration/group-3/**/*.spec.ts'
```

#### Run via Docker (no host Chrome / Xvfb required)

On Linux without `xvfb` installed, or anywhere you'd rather not install
Chrome locally, run Cypress out of the official `cypress/included` image. The
dev server stays on the host (so hot-reload still picks up your edits); the
container reaches it via `--network host`.

```bash
cd flip-ui
make e2e_test               # full suite, end-to-end (boots Vite, runs cypress in docker)

# Or, if you already have npm run test:start running in another shell:
docker run --rm --network host \
    -v "$PWD":/e2e -w /e2e --entrypoint cypress \
    cypress/included:15.21.2 \
    run --browser electron \
    --spec 'test/cypress/integration/group-3/**/*.spec.ts'
```

The image (`cypress/included:15.21.2`) is ~3 GB on first pull and cached
afterwards. Pin the tag to whatever `cypress` version is in `package.json` so
the binary in the image matches the project config.

#### CI

The Cypress suite runs on every PR and on push to `develop` / `main` via the `cypress-e2e` job in
[`.github/workflows/test_flip_ui.yml`](../.github/workflows/test_flip_ui.yml). The job:

- Uses `cypress-io/github-action@v7`, which caches the Cypress binary and `node_modules` between runs.
- Fans out across the six spec groups via a `strategy.matrix.group` so wall-clock time stays short.
- Boots the Vite dev server with the same variables shown above, set in the job's `env:` block.
- On failure, uploads `test/cypress/screenshots` as an artefact (`cypress-screenshots-<group>`, retained 7 days).

Running the suite against the **real** backend stack is out of scope for the in-repo CI. Anything in this suite
must be runnable purely from fixtures.

### Demo-video recording (live stack)

The end-to-end demo video is not recorded with Cypress: `make demo-video` (repo root) drives the live dev stack
with Playwright from `flip-api/tests/demo_video.py`. Only its final concatenation lives here,
[`scripts/assemble-demo-video.sh`](scripts/assemble-demo-video.sh). See
[flip-api/AGENTS.md](../flip-api/AGENTS.md#demo-video-recorder).

## Further Reading

- [Full FLIP Documentation](https://londonaicentreflip.readthedocs.io/en/latest/)
- [Contributing & Development Guide](../CONTRIBUTING.md)
- [flip-api (backend)](../flip-api/README.md)

## License

FLIP is Apache 2.0 licensed. See the [LICENSE](../LICENSE.md) file for details.
