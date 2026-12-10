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

import { flushPromises, mount, VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";

import { makeMockAuthProvider, resetMockAuthProvider } from "@/auth/__tests__/mock-provider";
import { SignInStep } from "@/auth/provider";
import AuthLayout from "@/layouts/AuthLayout.vue";
import { ABANDON_SIGN_IN_TIMEOUT_MS, useAuthStore } from "@/store/auth";
import { LOGIN_PATH } from "@/utils/session-teardown";

// The layout uses useRoute() to pick the current page — mock it per test so
// we can simulate navigation to Login, mfa-verify, mfa-setup etc.
const currentRoute = {
    name: "",
    path: ""
};

vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => currentRoute
    };
});

// The auth store pulls in @/router at import time (which would instantiate
// a real router with generated routes). Stub it — the layout itself does not
// use router.push, but the store's transitive import still does.
vi.mock("@/router", () => ({
    default: { push: vi.fn() },
    routeChange: { gotoLogin: vi.fn() }
}));

// The real store runs against a provider of spies, so the tests see which
// sign-out the button asks the provider for and when.
const provider = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/auth", () => ({ getAuthProvider: () => provider.current }));

const auth = makeMockAuthProvider();
const STORED_TOKEN = "CognitoIdentityServiceProvider.client-1.u1.accessToken";

function mountLayout(route: { name: string; path: string }): VueWrapper {
    currentRoute.name = route.name;
    currentRoute.path = route.path;

    return mount(AuthLayout, {
        global: {
            stubs: {
                AiErrorAlert: true,
                "router-view": true
            }
        }
    });
}

describe("AuthLayout — Back to log in button", () => {
    const assign = vi.fn();

    beforeEach(() => {
        setActivePinia(createPinia());
        resetMockAuthProvider(auth);
        provider.current = auth;
        currentRoute.name = "";
        currentRoute.path = "";
        localStorage.setItem(STORED_TOKEN, "token");
        // The test DOM cannot load a page through window.location.assign;
        // stub it so the hard navigation is observable.
        assign.mockReset();
        vi.stubGlobal("location", { assign });
    });

    afterEach(() => {
        localStorage.clear();
        vi.unstubAllGlobals();
        vi.useRealTimers();
    });

    test("is hidden on the Login page itself (already there)", () => {
        const wrapper = mountLayout({
            name: "auth-Login",
            path: "/auth/login"
        });

        expect(wrapper.find("[data-test='back-to-login']").exists()).toBe(false);
    });

    test("is rendered on the MFA-verify page", () => {
        const wrapper = mountLayout({
            name: "auth-mfa-verify",
            path: "/auth/mfa-verify"
        });

        expect(wrapper.find("[data-test='back-to-login']").exists()).toBe(true);
    });

    test("is rendered on the MFA-setup page", () => {
        const wrapper = mountLayout({
            name: "auth-mfa-setup",
            path: "/auth/mfa-setup"
        });

        expect(wrapper.find("[data-test='back-to-login']").exists()).toBe(true);
    });

    test("from post-sign-in mfa-setup, revokes the full session while the tokens are still stored, then leaves", async () => {
        auth.hasSession.mockResolvedValue(true);
        let tokenAtSignOut: string | null = null;
        auth.signOut.mockImplementation(async () => {
            tokenAtSignOut = localStorage.getItem(STORED_TOKEN);
        });
        const wrapper = mountLayout({
            name: "auth-mfa-setup",
            path: "/auth/mfa-setup"
        });
        const authStore = useAuthStore();
        authStore.signInStep = SignInStep.DONE;

        await wrapper.find("[data-test='back-to-login']").trigger("click");
        await flushPromises();

        expect(auth.signOut).toHaveBeenCalledWith({ global: true });
        expect(tokenAtSignOut).toBe("token");
        expect(localStorage.getItem(STORED_TOKEN)).toBeNull();
        expect(authStore.signInStep).toBeNull();
        expect(assign).toHaveBeenCalledWith(LOGIN_PATH);
    });

    test("from mid-challenge mfa-verify, clears the challenge-only session locally and hard-navigates to the login page", async () => {
        // A soft Vue Router navigation can be bounced straight back to the
        // challenge page by the provider SDK's leftovers and the router guard,
        // so the handler must discard the page.
        const wrapper = mountLayout({
            name: "auth-mfa-verify",
            path: "/auth/mfa-verify"
        });
        const authStore = useAuthStore();
        authStore.signInStep = SignInStep.TOTP_CODE;

        await wrapper.find("[data-test='back-to-login']").trigger("click");
        await flushPromises();

        expect(auth.signOut).toHaveBeenCalledWith({ global: false });
        expect(authStore.signInStep).toBeNull();
        expect(localStorage.getItem(STORED_TOKEN)).toBeNull();
        expect(assign).toHaveBeenCalledWith(LOGIN_PATH);
    });

    test("leaves anyway once a hanging provider sign-out times out", async () => {
        vi.useFakeTimers();
        auth.signOut.mockReturnValue(new Promise<void>(() => {}));
        const wrapper = mountLayout({
            name: "auth-mfa-verify",
            path: "/auth/mfa-verify"
        });

        await wrapper.find("[data-test='back-to-login']").trigger("click");
        expect(assign).not.toHaveBeenCalled();
        expect(wrapper.find("[data-test='back-to-login']").attributes("disabled")).toBeDefined();

        await vi.advanceTimersByTimeAsync(ABANDON_SIGN_IN_TIMEOUT_MS);

        expect(localStorage.getItem(STORED_TOKEN)).toBeNull();
        expect(assign).toHaveBeenCalledWith(LOGIN_PATH);
    });
});
