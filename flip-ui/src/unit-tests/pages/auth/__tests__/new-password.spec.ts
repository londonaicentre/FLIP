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
import NewPassword from "@/pages/auth/new-password.vue";
import { getMfaStatus, getUserPermissions } from "@/services/user-service";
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

const mockGotoLogin = vi.fn();
const mockViewProjects = vi.fn();
const mockMfaSetup = vi.fn();

vi.mock("@/router", () => ({
    default: { push: vi.fn() },
    routeChange: {
        gotoLogin: (...args: unknown[]) => mockGotoLogin(...args),
        viewProjects: (...args: unknown[]) => mockViewProjects(...args),
        mfaSetup: (...args: unknown[]) => mockMfaSetup(...args)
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

// The onBeforeMount guard delegates to isUserUnconfirmedCheck — stub it
// so we can force each branch (unconfirmed → stay, else → redirect).
const mockIsUserUnconfirmedCheck = vi.fn();
vi.mock("@/utils/auth", () => ({ isUserUnconfirmedCheck: (...args: unknown[]) => mockIsUserUnconfirmedCheck(...args) }));

function mountNewPassword(unconfirmed = true): VueWrapper {
    mockIsUserUnconfirmedCheck.mockResolvedValue(unconfirmed);
    useAuthStore().signInStep = SignInStep.NEW_PASSWORD_REQUIRED;

    return mount(NewPassword, {
        global: {
            stubs: {
                Form: {
                    template:
                        // pragma: allowlist nextline secret
                        "<form @submit.prevent=\"$emit('submit', { password: 'NewPassw0rd!', passwordConfirmation: 'NewPassw0rd!' })\"><slot /></form>",
                    inheritAttrs: false,
                    emits: ["submit"]
                },
                AiInput: {
                    template: "<input />",
                    props: ["name", "type", "label", "preIcon"]
                },
                AiButton: {
                    template: "<button :data-test=\"$attrs['data-test']\" @click=\"$emit('click')\"><slot /></button>",
                    props: ["primary", "loading"],
                    emits: ["click"]
                }
            }
        }
    });
}

describe("new-password page", () => {
    let auth: MockAuthProvider;

    beforeEach(() => {
        setActivePinia(createPinia());
        auth = makeMockAuthProvider();
        auth.getUser.mockResolvedValue({
            sub: "s",
            email: "u@e.com",
            username: "u"
        });
        vi.mocked(getMfaStatus).mockReset();
        vi.mocked(getUserPermissions).mockReset().mockResolvedValue({ permissions: [] });
        mockGotoLogin.mockReset();
        mockViewProjects.mockReset();
        mockMfaSetup.mockReset();
        mockSnackbarShow.mockReset();
        mockSnackbarError.mockReset();
        mockIsUserUnconfirmedCheck.mockReset();
        authProvider.current = auth;
    });

    describe("onBeforeMount guard", () => {
        test("bounces to login with a notice when the backend has no in-app new-password step", async () => {
            // Keycloak runs a forced password change as a required action in
            // its own UI, so this page cannot complete it.
            authProvider.current = makeMockAuthProvider({
                backend: "keycloak",
                capabilities: NO_CAPABILITIES
            });

            mountNewPassword(true);
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
            expect(mockSnackbarShow).toHaveBeenCalledWith(expect.objectContaining({ title: "Not available" }));
            expect(mockIsUserUnconfirmedCheck).not.toHaveBeenCalled();
        });

        test("renders the password form when the user is in the unconfirmed state", async () => {
            const wrapper = mountNewPassword(true);
            await flushPromises();

            expect(mockViewProjects).not.toHaveBeenCalled();
            expect(wrapper.find("[data-test='new-password']").exists()).toBe(true);
            expect(wrapper.find("[data-test='change-password-btn']").exists()).toBe(true);
        });

        test("bounces to /projects when the user is already confirmed", async () => {
            mountNewPassword(false);
            await flushPromises();

            expect(mockViewProjects).toHaveBeenCalledTimes(1);
        });
    });

    describe("submit flow", () => {
        test("success → TOTP_SETUP routes to /auth/mfa-setup", async () => {
            const wrapper = mountNewPassword(true);
            await flushPromises();
            auth.confirmNewPassword.mockResolvedValueOnce({
                step: SignInStep.TOTP_SETUP,
                totpSetup: {
                    sharedSecret: "SECRET", // pragma: allowlist secret
                    setupUri: "otpauth://totp/FLIP?secret=SECRET"
                }
            });

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(auth.confirmNewPassword).toHaveBeenCalledWith("NewPassw0rd!");  // pragma: allowlist secret
            expect(mockMfaSetup).toHaveBeenCalledTimes(1);
            // Success screen should NOT be shown when we chained into
            // MFA setup — the user still has to finish the chain.
            expect(wrapper.find("[data-test='password-changed-message']").exists()).toBe(false);
        });

        test("success → MFA required but not enrolled also routes to /auth/mfa-setup", async () => {
            // The stag/prod case where the password change cleared the
            // challenge chain but the user still has to enrol TOTP.
            const wrapper = mountNewPassword(true);
            await flushPromises();
            auth.confirmNewPassword.mockResolvedValueOnce({ step: SignInStep.DONE });
            vi.mocked(getMfaStatus).mockResolvedValueOnce({
                enabled: false,
                required: true
            });

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockMfaSetup).toHaveBeenCalledTimes(1);
            expect(wrapper.find("[data-test='password-changed-message']").exists()).toBe(false);
        });

        test("success → MFA already active: shows 'Your password has been changed' screen", async () => {
            const wrapper = mountNewPassword(true);
            await flushPromises();
            auth.confirmNewPassword.mockResolvedValueOnce({ step: SignInStep.DONE });
            vi.mocked(getMfaStatus).mockResolvedValueOnce({
                enabled: true,
                required: true
            });

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockMfaSetup).not.toHaveBeenCalled();
            expect(wrapper.find("[data-test='password-changed-message']").exists()).toBe(true);
        });

        test("a rejected password shows an error snackbar and hides the success screen", async () => {
            const wrapper = mountNewPassword(true);
            await flushPromises();
            auth.confirmNewPassword.mockRejectedValueOnce(
                new Error("InvalidPasswordException: Password does not conform to policy.")
            );

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarShow).toHaveBeenCalledTimes(1);
            expect(mockSnackbarShow.mock.calls[0][0]).toMatchObject({
                type: "error",
                title: "Error"
            });
            expect(wrapper.find("[data-test='password-changed-message']").exists()).toBe(false);
            expect(mockMfaSetup).not.toHaveBeenCalled();
        });
    });

    describe("success screen", () => {
        test("clicking 'Log in' goes back to the login page", async () => {
            const wrapper = mountNewPassword(true);
            await flushPromises();
            auth.confirmNewPassword.mockResolvedValueOnce({ step: SignInStep.DONE });
            vi.mocked(getMfaStatus).mockResolvedValueOnce({
                enabled: true,
                required: true
            });
            await wrapper.find("form").trigger("submit");
            await flushPromises();

            // The new-password page reuses `data-test='login-btn'` for
            // the "Log in" button on its success screen.
            await wrapper.find("[data-test='login-btn']").trigger("click");
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
        });
    });
});
