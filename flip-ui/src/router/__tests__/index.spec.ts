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

// Vite plugins (`vite-plugin-pages`, `vite-plugin-vue-layouts-next`) expose
// route config via virtual modules at build time; vitest can't resolve them,
// so stub them before the router module is loaded with the routes the id guard
// cares about, named as vite-plugin-pages names them. Also short-circuit
// authCheck so the global beforeEach guard is a no-op during tests.
vi.mock("virtual:generated-pages", () => {
    const page = { render: () => null };

    return {
        default: [
            {
                name: "Projects",
                path: "/projects",
                component: page
            },
            {
                name: "auth-Login",
                path: "/auth/login",
                component: page
            },
            {
                name: "Page Not Found",
                path: "/:PageNotFound(.*)*",
                component: page
            },
            {
                name: "Project",
                path: "/project/:projectId",
                component: page
            },
            {
                name: "Model",
                path: "/project/:projectId/model/:modelId",
                component: page
            }
        ]
    };
});
vi.mock("virtual:generated-layouts", () => ({ setupLayouts: (r: unknown) => r }));
vi.mock("@/utils/auth", () => ({ authCheck: vi.fn((_to, _from, next) => next?.()) }));
vi.mock("@/router/progress", () => ({
    startRouteProgress: vi.fn(),
    doneRouteProgress: vi.fn()
}));

import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RouteLocationNormalized } from "vue-router";

import router, { afterEachGuard,
    beforeEachGuard,
    handleRouteError,
    routeChange } from "@/router";
import { doneRouteProgress, startRouteProgress } from "@/router/progress";
import { useErrorStore } from "@/store/error";
import { authCheck } from "@/utils/auth";

const PROJECT_ID = "6fcbdd40-3675-45c9-899e-1a005e5245ba";
const MODEL_ID = "6292d9ec-e821-4e4a-814e-3a315a4cb95e";

describe("routeChange", () => {
    let pushSpy: ReturnType<typeof vi.spyOn>;
    let backSpy: ReturnType<typeof vi.spyOn>;

    beforeEach(() => {
        pushSpy = vi.spyOn(router, "push").mockResolvedValue();
        backSpy = vi.spyOn(router, "back").mockImplementation(() => undefined);
    });

    afterEach(() => {
        pushSpy.mockRestore();
        backSpy.mockRestore();
    });

    it.each([
        ["gotoLogin", [], "/auth/login"],
        ["viewProjects", [], "/projects"],
        ["viewProject", ["proj-1"], "/project/proj-1"],
        ["viewModel", ["proj-3", "mdl-7"], "/project/proj-3/model/mdl-7"],
        ["addCohortQuery", ["proj-4"], "/project/proj-4/cohort-query/create"],
        ["editCohortQuery", ["proj-5"], "/project/proj-5/cohort-query/edit"],
        ["notAllowed", [], "/403"],
        ["newPassword", [], "/auth/new-password"],
        ["mfaSetup", [], "/auth/mfa-setup"],
        ["mfaVerify", [], "/auth/mfa-verify"],
        ["accessRequest", [], "/auth/access-request"]
    ] as const)("%s(%j) pushes %s", (fn, args, path) => {
        (routeChange[fn] as (...a: string[]) => void)(...args);
        expect(pushSpy).toHaveBeenCalledWith({ path });
    });

    it("changePassword carries the email in history state, not the URL", () => {
        routeChange.changePassword("a@b.com");
        expect(pushSpy).toHaveBeenCalledWith({
            name: "ChangePassword",
            state: { email: "a@b.com" }
        });
    });

    it("back calls router.back()", () => {
        routeChange.back();
        expect(backSpy).toHaveBeenCalled();
    });
});

describe("malformed route ids", () => {
    // A real navigation through the router and its guards: vue-router decodes the
    // params before any guard sees them, which is what makes the crafted URL dangerous.
    beforeEach(async () => {
        setActivePinia(createPinia());
        await router.push("/projects");
    });

    it.each([
        ["an encoded traversal in projectId", "/project/..%2F..%2Fusers%2Fabc%3Fx%3D1"],
        ["a non-UUID projectId", "/project/not-a-uuid"],
        ["a non-UUID modelId", `/project/${PROJECT_ID}/model/..%2F..%2Ffl%2Fstop`],
        ["a UUID with a trailing path", `/project/${PROJECT_ID}%2F..%2Fx`]
    ])("renders the 404 page for %s and keeps the URL", async (_case, url) => {
        await router.push(url);

        expect(router.currentRoute.value.name).toBe("Page Not Found");
        // The same address, up to how vue-router spells it ("=" needs no encoding in a path).
        expect(decodeURIComponent(router.currentRoute.value.fullPath)).toBe(decodeURIComponent(url));
    });

    it("hands no decoded traversal to a page", async () => {
        await router.push("/project/..%2F..%2Fusers%2Fabc%3Fx%3D1");

        expect(router.currentRoute.value.params.projectId).toBeUndefined();
    });

    it("sends a signed-out visitor to Login without ever resolving the project page", async () => {
        // The real authCheck redirects every guarded route to Login while signed out.
        vi.mocked(authCheck).mockImplementation(async (to, _from, next) => {
            if (to.path === "/auth/login") next();
            else next({ path: "/auth/login" });
        });
        vi.mocked(authCheck).mockClear();
        try {
            await router.push("/project/..%2F..%2Fusers?x=1#h");

            expect(router.currentRoute.value.name).toBe("auth-Login");
            const checked = vi.mocked(authCheck).mock.calls.map(([to]) => to.name);
            expect(checked).not.toContain("Project");
            expect(checked).toContain("Page Not Found");
        } finally {
            vi.mocked(authCheck).mockImplementation(async (_to, _from, next) => {
                next?.();
            });
        }
    });

    it.each([
        ["Project", `/project/${PROJECT_ID}`],
        ["Project", `/project/${PROJECT_ID.toUpperCase()}`],
        ["Model", `/project/${PROJECT_ID}/model/${MODEL_ID}`]
    ])("opens %s for a UUID id (%s)", async (name, url) => {
        await router.push(url);

        expect(router.currentRoute.value.name).toBe(name);
    });
});

describe("navigation guards", () => {
    // Minimal RouteLocationNormalized stand-in — the guards only read `fullPath`, `path` and `params`.
    const to = {
        fullPath: "/projects",
        path: "/projects",
        params: {}
    } as RouteLocationNormalized;
    const from = {
        fullPath: "/",
        path: "/",
        params: {}
    } as RouteLocationNormalized;
    const assignMock = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        setActivePinia(createPinia());
        sessionStorage.clear();
        // The test DOM cannot load a page through window.location.assign;
        // stub it so the reload path is observable (and silent).
        vi.stubGlobal("location", { assign: assignMock });
    });

    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it("beforeEachGuard starts the progress bar and runs the auth check", () => {
        const next = vi.fn();
        beforeEachGuard(to, from, next);

        expect(startRouteProgress).toHaveBeenCalledOnce();
        expect(authCheck).toHaveBeenCalledWith(to, from, next);
    });

    it("afterEachGuard stops the progress bar and re-arms the reload guard on a clean navigation", () => {
        sessionStorage.setItem("flip:chunk-reload", "1");
        afterEachGuard(to, from, undefined);

        expect(doneRouteProgress).toHaveBeenCalledOnce();
        expect(sessionStorage.getItem("flip:chunk-reload")).toBeNull();
    });

    it("afterEachGuard leaves the reload guard set when the navigation failed", () => {
        sessionStorage.setItem("flip:chunk-reload", "1");
        // A NavigationFailure is truthy; the guard must not clear the flag.
        afterEachGuard(to, from, { type: 4 } as never);

        expect(doneRouteProgress).toHaveBeenCalledOnce();
        expect(sessionStorage.getItem("flip:chunk-reload")).toBe("1");
    });

    it("handleRouteError reloads once on a stale-chunk load error", () => {
        handleRouteError(new Error("Failed to fetch dynamically imported module: /assets/x.js"), to);

        expect(doneRouteProgress).toHaveBeenCalledOnce();
        expect(sessionStorage.getItem("flip:chunk-reload")).toBe("1");
        expect(assignMock).toHaveBeenCalledWith("/projects");
    });

    it("handleRouteError shows the error banner instead of reloading a second time", () => {
        const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
        sessionStorage.setItem("flip:chunk-reload", "1");
        handleRouteError(new Error("error loading dynamically imported module"), to);

        expect(assignMock).not.toHaveBeenCalled();
        expect(useErrorStore().hasError).toBe(true);
        expect(consoleError).toHaveBeenCalledWith(expect.stringContaining("error loading dynamically imported module"));
    });

    it("handleRouteError logs any other navigation error and shows the error banner without reloading", () => {
        const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
        handleRouteError(new Error("some unrelated navigation error"), to);

        expect(assignMock).not.toHaveBeenCalled();
        expect(sessionStorage.getItem("flip:chunk-reload")).toBeNull();
        expect(useErrorStore().hasError).toBe(true);
        expect(consoleError).toHaveBeenCalledWith("[router] Navigation to /projects failed: some unrelated navigation error");
    });

    it("handleRouteError leaves the error banner alone when it reloads for a stale chunk", () => {
        handleRouteError(new Error("Failed to fetch dynamically imported module: /assets/x.js"), to);

        expect(useErrorStore().hasError).toBe(false);
    });

    it("handleRouteError coerces a non-Error rejection to a string before matching", () => {
        handleRouteError("importing a module script failed", to);

        expect(assignMock).toHaveBeenCalledWith("/projects");
    });
});
