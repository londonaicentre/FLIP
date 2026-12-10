/*
 * Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *     http://www.apache.org/licenses/LICENSE-2.0
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import "tippy.js/dist/tippy.css";
import "tippy.js/themes/material.css";
import "./assets/styles/main.css";

import { createPinia } from "pinia";
import { createApp } from "vue";
import VueTippy from "vue-tippy";

import App from "./App.vue";
import { getAuthProvider } from "./auth";
import { seedDemoAuth } from "./demo/bootstrap";
import router from "./router";
import { handleSessionExpired } from "./utils/auth";

const app = createApp(App);
const pinia = createPinia();
app.use(pinia);

// Build-time flag (Vite inlines it), so non-E2E bundles never ship the
// branch that exposes the store to Cypress.
const isE2E = import.meta.env.VITE_E2E === "true";

// The literal `import.meta.env.VITE_DEMO`, NOT the cross-module `IS_DEMO`
// re-export from ./demo/bootstrap — this gate is load-bearing for tree-shaking,
// not just for behaviour. vite.config.mts `define`s the flag in every build so
// rolldown can fold this to `false` and delete the branch below; a const
// imported from another module does not propagate far enough for that fold.
const isDemoBuild = import.meta.env.VITE_DEMO === "true";

/**
 * Configure the identity provider, or in the demo install the mock API, then
 * mount the app.
 *
 * The demo must configure no identity provider. Configured, it would bind the
 * demo to the REAL Cognito pool/client, and the demo's own Sign Out would issue
 * a global sign-out. With none configured, that Sign Out cannot reach a real
 * session, even if the demo were ever served from the hub's origin. The
 * backend is chosen from window.AUTH_BACKEND (src/auth/index.ts); its
 * session-expiry signal is wired to the same teardown the router guard and the
 * 401 interceptor use.
 *
 * The demo server is loaded through a DYNAMIC import inside the folded branch,
 * and that is a security control rather than a load-time optimisation. A static
 * `import { makeDemoServer } from "../mocks/demo-server"` is NOT dropped from a
 * production build even once this branch folds: demo-server.ts builds its
 * lookup tables at module scope with computed keys, and miragejs patches
 * Error.prototype at module scope, so rolldown must treat both as side-effecting
 * and keeps them — and with them Mirage, Pretender and all the recorded
 * fixtures (production Cognito subs, the internal OMOP cohort SQL, the full
 * trust roster), readable by an anonymous `curl` of the public entry chunk.
 * Behind a dynamic import the reference disappears with the branch, so no
 * fixture chunk is emitted at all.
 *
 * Mounting waits for that install: Mirage patches XHR globally when it is
 * constructed, and the app issues its first requests during mount. Mounting
 * first would let those escape to the network before the mock exists. In a
 * non-demo build the whole branch folds away, leaving no `await` before the
 * mount, so production boot stays synchronous.
 *
 * Both halves are enforced: the `flip-ui/restricted-imports/*` ESLint blocks
 * reject a static import of the demo server (or miragejs/pretender) from
 * non-test src/ code, and
 * `assert-no-demo-artefacts` (npm postbuild:deploy) backstops it at the
 * artefact level — it inspects the built output, not the source, so it also
 * catches a branch that stops folding.
 */
async function bootstrap(): Promise<void> {
    if (isDemoBuild) {
        // Public demo: offline, read-only, mocked API with the registered
        // (scrubbed) example projects. Pin the axios baseURL to the prefix the
        // demo Mirage server answers on, so a stale window.js can't point the app
        // at a real backend, then seed the read-only viewer identity.
        console.info("Running in FLIP demo mode — offline, read-only, mocked API.");
        window.AWS_BASE_URL = "/api";
        const { makeDemoServer } = await import("../mocks/demo-server");
        makeDemoServer();
        await seedDemoAuth();
    }
    else {
        const authProvider = getAuthProvider();
        authProvider.configure();
        authProvider.onSessionExpired(handleSessionExpired);
    }

    if (isE2E) {
        window.pinia = pinia;
    }

    app.use(router)
        .use(VueTippy, {
            defaultProps: {
                placement: "right",
                theme: "material"
            }
        })
        .mount("#app");
}

/**
 * A failure before mount (a missing or malformed js/window.js, an identity
 * provider that rejects its config) would otherwise leave an empty page. Say
 * so on the page; the cause goes to the console only.
 */
function showBootFailure(error: unknown): void {
    console.error("FLIP failed to start:", error);

    const message = document.createElement("p");
    message.setAttribute("role", "alert");
    message.className = "p-8 text-center";
    message.textContent = "FLIP could not start. Reload the page, and if the problem persists, "
        + "contact your FLIP administrator.";
    document.getElementById("app")?.replaceChildren(message);
}

bootstrap().catch(showBootFailure);
