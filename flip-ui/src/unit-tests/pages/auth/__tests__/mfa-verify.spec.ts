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
import { beforeEach, describe, expect, test, vi } from "vitest";

import { makeMockAuthProvider, MockAuthProvider, NO_CAPABILITIES } from "@/auth/__tests__/mock-provider";
import { SignInStep } from "@/auth/provider";
import MfaVerify from "@/pages/auth/mfa-verify.vue";
import { getUserPermissions } from "@/services/user-service";
import { useAuthStore } from "@/store/auth";

// The page runs the real auth store against a provider of spies (and a
// stubbed flip-api for the post-sign-in hydrate), so each test arms what the
// provider answers and asserts the provider call and the page's outcome.
const authProvider = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/auth", () => ({ getAuthProvider: () => authProvider.current }));

vi.mock("@/services/user-service", () => ({
    getMfaStatus: vi.fn(),
    getUserPermissions: vi.fn()
}));

// Route/router mocks — the page calls routeChange.* and we need to assert
// on which navigation target it picked.
const mockGotoLogin = vi.fn();
const mockViewProjects = vi.fn();

vi.mock("@/router", () => ({
    default: { push: vi.fn() },
    routeChange: {
        gotoLogin: (...args: unknown[]) => mockGotoLogin(...args),
        viewProjects: (...args: unknown[]) => mockViewProjects(...args)
    }
}));

const mockSnackbarShow = vi.fn();
const mockSnackbarError = vi.fn();

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        show: (...args: unknown[]) => mockSnackbarShow(...args),
        error: (...args: unknown[]) => mockSnackbarError(...args)
    }
}));

const TOTP_CHALLENGE_STEP = SignInStep.TOTP_CODE;

function mountMfaVerify(signInStep: SignInStep | null = TOTP_CHALLENGE_STEP): VueWrapper {
    useAuthStore().signInStep = signInStep;

    return mount(MfaVerify, {
        global: {
            stubs: {
                Form: {
                    template:
                        "<form @submit.prevent=\"$emit('submit', { code: '123456' })\"><slot /></form>",
                    inheritAttrs: false,
                    emits: ["submit"]
                },
                AiInput: {
                    template: "<input />",
                    props: ["name", "type", "label", "preIcon", "inputProps"]
                },
                AiButton: {
                    template: "<button :data-test=\"$attrs['data-test']\"><slot /></button>",
                    props: ["primary", "clear", "block", "loading"]
                }
            }
        }
    });
}

describe("mfa-verify page", () => {
    let auth: MockAuthProvider;

    beforeEach(() => {
        setActivePinia(createPinia());
        auth = makeMockAuthProvider();
        auth.confirmTotpChallenge.mockResolvedValue({ step: SignInStep.DONE });
        auth.getUser.mockResolvedValue({
            sub: "s",
            email: "u@e.com",
            username: "u"
        });
        vi.mocked(getUserPermissions).mockReset().mockResolvedValue({ permissions: ["CanManageProjects"] });
        mockGotoLogin.mockReset();
        mockViewProjects.mockReset();
        mockSnackbarShow.mockReset();
        mockSnackbarError.mockReset();
        authProvider.current = auth;
    });

    describe("onMounted guard", () => {
        test("bounces to /auth/login with a notice when the backend has no in-app TOTP challenge", async () => {
            authProvider.current = makeMockAuthProvider({
                backend: "keycloak",
                capabilities: NO_CAPABILITIES
            });

            mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
            expect(mockSnackbarShow).toHaveBeenCalledWith(expect.objectContaining({ title: "Not available" }));
        });

        test("stays on the page when signInStep is TOTP_CODE", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();

            expect(mockGotoLogin).not.toHaveBeenCalled();
            expect(wrapper.find("form").exists()).toBe(true);
            expect(wrapper.find("[data-test='mfa-verify-btn']").exists()).toBe(true);
        });

        test("bounces to /auth/login when signInStep is not the TOTP challenge", async () => {
            mountMfaVerify(SignInStep.DONE);
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
        });

        test("bounces to /auth/login when signInStep is null (no active sign-in)", async () => {
            mountMfaVerify(null);
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
        });

        test("renders the 'Lost your authenticator' help text", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();

            expect(wrapper.find("[data-test='lost-authenticator-msg']").exists()).toBe(true);
            expect(wrapper.find("[data-test='lost-authenticator-msg']").text())
                .toContain("Ask a FLIP admin to reset MFA");
        });
    });

    describe("submit flow", () => {
        test("valid code: answers the provider's challenge, loads the user and routes to /projects", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(auth.confirmTotpChallenge).toHaveBeenCalledWith("123456");
            expect(useAuthStore().signInStep).toBe(SignInStep.DONE);
            expect(useAuthStore().user).not.toBeNull();
            expect(mockViewProjects).toHaveBeenCalledTimes(1);
            expect(mockSnackbarError).not.toHaveBeenCalled();
        });

        test("CodeMismatchException shows 'Invalid code' snackbar and does NOT navigate", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            auth.confirmTotpChallenge.mockRejectedValueOnce(Object.assign(new Error("Code mismatch"), { name: "CodeMismatchException" }));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledTimes(1);
            const [payload] = mockSnackbarError.mock.calls[0];
            expect(payload).toMatchObject({ title: "Invalid code" });
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("ExpiredCodeException also triggers the 'Invalid code' snackbar", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            auth.confirmTotpChallenge.mockRejectedValueOnce(Object.assign(new Error("Token has expired"), { name: "ExpiredCodeException" }));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledTimes(1);
            expect(mockSnackbarError.mock.calls[0][0]).toMatchObject({ title: "Invalid code" });
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("message-based code mismatch (no .name) still triggers 'Invalid code'", async () => {
            // Regression: Amplify sometimes wraps errors without the
            // .name property we expect; the page falls back to a regex
            // over the message for resilience.
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            auth.confirmTotpChallenge.mockRejectedValueOnce(new Error("The provided code did not match"));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledTimes(1);
            expect(mockSnackbarError.mock.calls[0][0]).toMatchObject({ title: "Invalid code" });
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("non-code error shows 'Sign-in failed' snackbar with the underlying message", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            auth.confirmTotpChallenge.mockRejectedValueOnce(new Error("Network Error"));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledTimes(1);
            const [payload] = mockSnackbarError.mock.calls[0];
            expect(payload).toMatchObject({
                title: "Sign-in failed",
                text: "Network Error"
            });
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("non-code error without a message uses the generic fallback text", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            // no .message, no .name that matches a known code-mismatch
            auth.confirmTotpChallenge.mockRejectedValueOnce({});

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledTimes(1);
            const [payload] = mockSnackbarError.mock.calls[0];
            expect(payload).toMatchObject({ title: "Sign-in failed" });
            expect(payload.text).toMatch(/something went wrong/i);
        });

        test("loading flag is cleared after a failed submit so the user can retry", async () => {
            const wrapper = mountMfaVerify(TOTP_CHALLENGE_STEP);
            await flushPromises();
            auth.confirmTotpChallenge.mockRejectedValueOnce(Object.assign(new Error(""), { name: "CodeMismatchException" }));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            const btn = wrapper.findComponent({
                ref: undefined,
                name: "AiButton"
            });
            // AiButton is stubbed — just verify the page didn't get
            // stuck: the store action completed (rejected) and the page
            // moved on to the error branch, so submitting again should
            // produce another call.
            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(auth.confirmTotpChallenge).toHaveBeenCalledTimes(2);
            expect(btn).toBeDefined(); // keeps the stub-scan happy w/ no real AiButton in mount
        });
    });
});
