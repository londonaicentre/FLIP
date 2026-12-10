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




import { setupLayouts } from "virtual:generated-layouts";
import generatedRoutes from "virtual:generated-pages";
import { createRouter,
    createWebHistory,
    NavigationFailure,
    NavigationGuardNext,
    RouteLocationNormalized,
    RouteLocationRaw } from "vue-router";

const routes = setupLayouts(generatedRoutes);

import { IS_DEMO } from "@/demo/bootstrap";
import { doneRouteProgress, startRouteProgress } from "@/router/progress";
import { useErrorStore } from "@/store/error";
import { authCheck } from "@/utils/auth";

// Guards a one-time reload when a lazy route chunk fails to load (see handleRouteError).
const CHUNK_RELOAD_KEY = "flip:chunk-reload";

const router = createRouter({
    history: createWebHistory(import.meta.env.BASE_URL),
    routes,
    scrollBehavior(to) {
        if (to.hash) {
            return document.querySelector(to.hash)?.scrollIntoView({ behavior: "smooth" });
        }
    }
});

// The three navigation hooks below are defined as named, exported functions
// (rather than inline lambdas) so they can be unit-tested directly — driving
// them through real navigations is flaky in the test DOM, where window.location and
// lazy-chunk imports aren't implemented.

// Every hub id a route carries (projectId, modelId) is a UUID. The pages put these params into API
// paths, and vue-router decodes them first, so `/project/..%2F..%2Fusers` would otherwise reach a page
// as projectId "../../users" and send its requests to another hub endpoint.
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * The 404 page in place of `to` when any `*Id` param is not a UUID, else null. The address bar keeps the
 * URL that was asked for.
 */
export const malformedIdRedirect = (to: RouteLocationNormalized): RouteLocationRaw | null => {
    const malformed = Object.entries(to.params)
        .some(([name, value]) => name.endsWith("Id") && !(typeof value === "string" && UUID_PATTERN.test(value)));
    if (!malformed) {
        return null;
    }

    // `to.path` is still percent-encoded and the catch-all param encodes again, so hand it decoded segments.
    const segments = to.path.slice(1).split("/").map(segment => {
        try {
            return decodeURIComponent(segment);
        } catch {
            return segment;
        }
    });

    return {
        name: "Page Not Found",
        params: { PageNotFound: segments },
        query: to.query,
        hash: to.hash,
        replace: true
    };
};

/** beforeEach: start the top-of-page progress bar, refuse malformed ids, then run the auth guard. */
export const beforeEachGuard = (
    to: RouteLocationNormalized,
    from: RouteLocationNormalized,
    next: NavigationGuardNext
): void => {
    startRouteProgress();

    const notFound = malformedIdRedirect(to);
    if (notFound) {
        next(notFound);

        return;
    }

    // The public demo has no Cognito and no backend, so every /auth/* page is a
    // dead end there. Access Request is the one that matters: it renders a form
    // that always fails, and a visitor who fills it in could reasonably believe
    // they have requested real platform access (FLIP#794 review). Send them to
    // the demo's own landing page instead of a broken form.
    if (IS_DEMO && to.path.startsWith("/auth")) {
        next({
            path: "/projects",
            replace: true
        });

        return;
    }

    /** Ensure the user is logged in */
    authCheck(to, from, next);
};

/** afterEach: stop the progress bar and, on a clean navigation, re-arm the guard. */
export const afterEachGuard = (
    _to: RouteLocationNormalized,
    _from: RouteLocationNormalized,
    failure?: NavigationFailure | void
): void => {
    doneRouteProgress();
    // A clean navigation means the current chunks resolve, so re-arm the
    // stale-chunk reload guard for any future deploy.
    if (!failure) {
        sessionStorage.removeItem(CHUNK_RELOAD_KEY);
    }
};

// When a lazy route chunk fails to load — almost always because a new deploy
// has replaced the hashed chunk files this still-open tab references — recover
// by doing a single full reload to fetch the fresh index.html (and its current
// chunk manifest). The sessionStorage flag stops this looping if the failure
// is something other than a stale deploy. Any other navigation error (a
// throwing guard, a second chunk failure) is logged and shown on the error
// banner, so a broken navigation is never a silent dead click.
export const handleRouteError = (error: unknown, to: RouteLocationNormalized): void => {
    doneRouteProgress();
    const message = error instanceof Error ? error.message : String(error);
    const isChunkLoadError = /failed to fetch dynamically imported module/i.test(message)
        || /error loading dynamically imported module/i.test(message)
        || /importing a module script failed/i.test(message);
    if (isChunkLoadError && !sessionStorage.getItem(CHUNK_RELOAD_KEY)) {
        sessionStorage.setItem(CHUNK_RELOAD_KEY, "1");
        window.location.assign(to.fullPath);

        return;
    }
    console.error(`[router] Navigation to ${to.path} failed: ${message}`);
    useErrorStore().setError();
};

router.beforeEach(beforeEachGuard);
router.afterEach(afterEachGuard);
router.onError(handleRouteError);


export const routeChange = {
    /**
     * Change route to login page
     */
    gotoLogin: (): void => {
        router.push({ path: "/auth/login" });
    },
    /**
     * Change route to view projects
     */
    viewProjects: (): void => {
        router.push({ path: "/projects" });
    },
    /**
     * Change route to view a project
     * @param projectId The project Id
     */
    viewProject: (projectId: string): void => {
        router.push({ path: `/project/${projectId}` });
    },
    /**
     * Change route to view a model
     * @param projectId The project Id
     * @param modelId The model Id
     */
    viewModel: (projectId: string, modelId: string): void => {
        router.push({ path: `/project/${projectId}/model/${modelId}` });
    },
    /**
     * Change route to add a cohort query
     */
    addCohortQuery: (projectId: string): void => {
        router.push({ path: `/project/${projectId}/cohort-query/create` });
    },
    /**
     * Change route to edit a cohort query
     */
    editCohortQuery: (projectId: string): void => {
        router.push({ path: `/project/${projectId}/cohort-query/edit` });
    },
    /**
     * Change route to not allowed
     */
    notAllowed: (): void => {
        router.push({ path: "/403" });
    },
    /**
     * Change route to the password reset page, prefilled with the signed-in user's email. The email
     * travels in history state rather than the URL, which would keep it in browser history and logs.
     */
    changePassword: (email: string): void => {
        router.push({
            name: "ChangePassword",
            state: { email }
        });
    },
    newPassword: (): void => {
        router.push({ path: "/auth/new-password" });
    },
    mfaSetup: (): void => {
        router.push({ path: "/auth/mfa-setup" });
    },
    mfaVerify: (): void => {
        router.push({ path: "/auth/mfa-verify" });
    },
    accessRequest: (): void => {
        router.push({ path: "/auth/access-request" });
    },
    back: (): void => {
        router.back();
    }
};

export default router;
