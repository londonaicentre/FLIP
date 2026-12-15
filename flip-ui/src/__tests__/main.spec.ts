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

import { h } from "vue";

// Boots the real src/main.ts against a stub App and router, so what is checked
// is what a visitor sees in #app.
const configure = vi.hoisted(() => vi.fn());

vi.mock("@/auth", () => ({
    getAuthProvider: () => ({
        configure,
        onSessionExpired: vi.fn()
    })
}));

vi.mock("@/App.vue", () => ({ default: { render: () => h("main", { "data-test": "app" }, "app mounted") } }));

vi.mock("@/router", async () => {
    const { createMemoryHistory, createRouter } = await import("vue-router");

    return {
        default: createRouter({
            history: createMemoryHistory(),
            routes: [{
                path: "/",
                component: { render: () => null }
            }]
        })
    };
});

vi.mock("@/utils/auth", () => ({ handleSessionExpired: vi.fn() }));

/** Import main.ts afresh and wait for its bootstrap to settle. */
async function boot(): Promise<HTMLElement> {
    vi.resetModules();
    await import("@/main");
    await vi.waitFor(() => {
        expect(document.getElementById("app")?.childElementCount).toBeGreaterThan(0);
    });

    return document.getElementById("app") as HTMLElement;
}

describe("main.ts boot", () => {
    beforeEach(() => {
        document.body.innerHTML = "<div id=\"app\"></div>";
        configure.mockReset();
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("mounts the app when the identity provider configures", async () => {
        const app = await boot();

        expect(app.querySelector("[data-test='app']")?.textContent).toBe("app mounted");
        expect(app.querySelector("[role='alert']")).toBeNull();
    });

    it("shows a visible error in #app, and logs the cause, when the identity provider cannot configure", async () => {
        const cause = new Error("window.AWS_COGNITO_USER_POOL_ID is not set");
        configure.mockImplementation(() => {
            throw cause;
        });
        const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);

        const app = await boot();

        const alert = app.querySelector("[role='alert']");
        expect(alert?.textContent).toContain("FLIP could not start");
        expect(app.querySelector("[data-test='app']")).toBeNull();
        expect(consoleError).toHaveBeenCalledWith("FLIP failed to start:", cause);
        // The cause stays in the console: the page shows no internals.
        expect(app.textContent).not.toContain("AWS_COGNITO_USER_POOL_ID");
    });
});
