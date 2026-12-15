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

# Contributing to flip-ui

For general contribution guidelines (coding standards, pull requests, signing your work), see the
[root CONTRIBUTING.md](../CONTRIBUTING.md).

## Local development setup

### Prerequisites

- [Node.js](https://nodejs.org/) v20+
- [npm](https://docs.npmjs.com/downloading-and-installing-node-js-and-npm)

Verify your installation:

```bash
node -v   # should be v20.x or later
npm -v
```

### Install dependencies

From the `flip-ui/` directory:

```bash
npm install
```

### Start the development server

```bash
npm run dev
```

This compiles the application and starts a local dev server with hot-reload. A `predev` npm hook runs
[`scripts/generate-window-js.sh`](scripts/generate-window-js.sh) first, which writes `public/js/window.js` from the
environment variables currently in scope (docker-compose populates these from `.env.development`).
`public/js/window.js` is gitignored; `public/js/window.js.example` documents the expected shape.

Run outside Docker against the dev stack, it needs in its environment the values the dev compose passes the UI container
(`deploy/compose/compose.development.yml`): the dev hub signs in with Keycloak, and flip-api is on `API_PORT`.

```dotenv
AUTH_BACKEND=keycloak
KEYCLOAK_PUBLIC_URL=http://localhost:8180
KEYCLOAK_REALM=flip
KEYCLOAK_CLIENT_ID=flip-ui
CENTRAL_HUB_API_URL=http://localhost:8080/api
```

These are the same names the backend services read — no `VITE_AWS_*` duplication. A Cognito hub takes
`AUTH_BACKEND=cognito` with `AWS_COGNITO_USER_POOL_ID` and `AWS_COGNITO_APP_CLIENT_ID` instead (see the README).

Stop the UI container first (`make ui-off`): the dev server must listen on `UI_PORT`, the one port besides
44350–44359 that the realm registers as a browser origin (`npm run dev -- --port $UI_PORT` if you changed it).

To work on the UI without a running backend, use the public demo (`npm run demo`, see the README): an offline,
read-only copy of the app on a mocked API.

### Build for production

```bash
npm run build        # full type-check + vite build (strict)
npm run build:deploy # vite build only — used by make deploy-ui and publish_ui.yml to build the bundle published to the UI bucket
```

The compiled output is written to `dist/`. `npm run build:deploy` skips `vue-tsc --noEmit` so it can ship while
existing type debt is worked through; `npm run build` remains the strict path for anyone cleaning that up.

## Running tests

```bash
# Unit tests
npm run test:unit

# Lint check
npm run lint
```

All tests must pass before submitting a pull request.

## Contributing changes

Please follow the process in the [root CONTRIBUTING.md](../CONTRIBUTING.md). All PRs should be linked to an issue,
pass CI checks, and include tests for new functionality.
