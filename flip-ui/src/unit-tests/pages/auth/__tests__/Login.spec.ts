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

import { makeMockAuthProvider, MockAuthProvider, NO_CAPABILITIES } from "@/auth/__tests__/mock-provider";
import { AccountActionRequiredError, AuthError, SignInResult, SignInStep } from "@/auth/provider";
import Login from "@/pages/auth/Login.vue";
import { getMfaStatus, getUserPermissions } from "@/services/user-service";
import { useAuthStore } from "@/store/auth";
import { SIGNED_OUT_KEY } from "@/utils/session-teardown";

// Router is imported at module-scope by the page, so it has to be mocked
// before any Login import resolves. The spies here let us assert which
// page the login flow routes to given the signInStep returned by the store.
const mockGotoLogin = vi.fn();
const mockViewProjects = vi.fn();
const mockNewPassword = vi.fn();
const mockMfaSetup = vi.fn();
const mockMfaVerify = vi.fn();
const mockAccessRequest = vi.fn();

vi.mock("@/router", () => ({
    default: { push: vi.fn() },
    routeChange: {
        gotoLogin: (...args: unknown[]) => mockGotoLogin(...args),
        viewProjects: (...args: unknown[]) => mockViewProjects(...args),
        newPassword: (...args: unknown[]) => mockNewPassword(...args),
        mfaSetup: (...args: unknown[]) => mockMfaSetup(...args),
        mfaVerify: (...args: unknown[]) => mockMfaVerify(...args),
        accessRequest: (...args: unknown[]) => mockAccessRequest(...args)
    }
}));

const mockSnackbarShow = vi.fn();
const mockSnackbarError = vi.fn();
const mockSnackbarWarning = vi.fn();

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        show: (...args: unknown[]) => mockSnackbarShow(...args),
        error: (...args: unknown[]) => mockSnackbarError(...args),
        warning: (...args: unknown[]) => mockSnackbarWarning(...args)
    }
}));

// The page runs the real auth store against a provider of spies, so each
// test arms what the provider (and flip-api, for the post-sign-in hydrate)
// answers and asserts the provider call and the route the page takes.
const authProvider = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/auth", () => ({ getAuthProvider: () => authProvider.current }));

vi.mock("@/services/user-service", () => ({
    getMfaStatus: vi.fn(),
    getUserPermissions: vi.fn()
}));

const win = window as unknown as Record<string, unknown>;

const IDENTITY = {
    sub: "s",
    email: "user@example.com",
    username: "u"
};

function mountLogin(): VueWrapper {
    return mount(Login, {
        global: {
            stubs: {
                // emit the submit event with realistic creds; the page
                // doesn't care about schema validation when the Form is
                // stubbed, so we provide the values directly.
                Form: {
                    template:
                        // pragma: allowlist nextline secret
                        "<form @submit.prevent=\"$emit('submit', { email: 'user@example.com', password: 'Password123!' })\"><slot /></form>",
                    inheritAttrs: false,
                    emits: ["submit"]
                },
                AiInput: {
                    template: "<div><slot name=\"labelRight\" /></div>",
                    props: ["name", "type", "label", "preIcon", "inputProps"]
                },
                AiButton: {
                    template: "<button :data-test=\"$attrs['data-test']\" @click=\"$emit('click')\"><slot /></button>",
                    props: ["primary", "clear", "block", "loading", "inputProps"],
                    emits: ["click"]
                },
                "router-link": {
                    template: "<a :data-test=\"$attrs['data-test']\" :href=\"to\"><slot /></a>",
                    props: ["to"]
                }
            }
        }
    });
}

describe("Login page", () => {
    let auth: MockAuthProvider;

    // Sign-in as far as the page sees it: what the provider answers, then
    // (once the challenge chain is cleared) what flip-api says about MFA.
    const submitWith = async (
        wrapper: VueWrapper,
        result: SignInResult,
        mfa = {
            enabled: true,
            required: true
        }
    ) => {
        auth.signIn.mockResolvedValueOnce(result);
        vi.mocked(getMfaStatus).mockResolvedValueOnce(mfa);
        await wrapper.find("form").trigger("submit");
        await flushPromises();
    };

    beforeEach(() => {
        setActivePinia(createPinia());
        auth = makeMockAuthProvider();
        auth.getUser.mockResolvedValue(IDENTITY);
        vi.mocked(getMfaStatus).mockReset();
        vi.mocked(getUserPermissions).mockReset().mockResolvedValue({ permissions: ["CanManageProjects"] });
        mockGotoLogin.mockReset();
        mockViewProjects.mockReset();
        mockNewPassword.mockReset();
        mockMfaSetup.mockReset();
        mockMfaVerify.mockReset();
        mockAccessRequest.mockReset();
        mockSnackbarShow.mockReset();
        mockSnackbarError.mockReset();
        mockSnackbarWarning.mockReset();
        authProvider.current = auth;
    });

    afterEach(() => {
        delete win.KEYCLOAK_URL;
        delete win.KEYCLOAK_REALM;
        delete win.KEYCLOAK_CLIENT_ID;
    });

    test("mounts successfully and renders the Log In button", async () => {
        const wrapper = mountLogin();
        await flushPromises();

        expect(wrapper.exists()).toBe(true);
        expect(wrapper.find("[data-test='login-btn']").exists()).toBe(true);
    });

    test("labels the credential fields with valid autocomplete tokens", async () => {
        const wrapper = mountLogin();
        await flushPromises();

        // "password" is not a valid autocomplete token and breaks the
        // accessibility tree; login credentials are username/current-password.
        // AiInput is stubbed here, so the attribute falls through to the stub
        // root — AiInput's own spec covers forwarding onto the real <input>.
        expect(wrapper.find("[data-test='username']").attributes("autocomplete")).toBe("username");
        expect(wrapper.find("[data-test='password']").attributes("autocomplete")).toBe("current-password");
    });

    describe("onBeforeMount short-circuit", () => {
        test("redirects to /projects when the provider reports a live session", async () => {
            auth.hasSession.mockResolvedValue(true);

            mountLogin();
            await flushPromises();

            expect(mockViewProjects).toHaveBeenCalledTimes(1);
        });

        test("clears tokens a timed-out sign-out left behind before asking for a session", async () => {
            sessionStorage.setItem(SIGNED_OUT_KEY, "1");
            localStorage.setItem("CognitoIdentityServiceProvider.c.u.accessToken", "late");
            auth.hasSession.mockImplementation(async () => localStorage.length > 0);

            mountLogin();
            await flushPromises();

            expect(localStorage.length).toBe(0);
            expect(mockViewProjects).not.toHaveBeenCalled();
            sessionStorage.clear();
        });

        test("stays on /auth/login when there is no session (mid-challenge or signed out)", async () => {
            // A stale challenge-only session must not count as "signed in",
            // or "Back to log in" from a mid-challenge page bounces straight
            // back to the challenge. `hasSession` is the provider's answer to
            // exactly that question.
            auth.hasSession.mockResolvedValue(false);

            mountLogin();
            await flushPromises();

            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("stays on the login page when the session check fails", async () => {
            auth.hasSession.mockRejectedValue(new Error("No current user"));

            mountLogin();
            await flushPromises();

            expect(mockViewProjects).not.toHaveBeenCalled();
        });
    });

    describe("submit routing based on next sign-in step", () => {
        test("NEW_PASSWORD_REQUIRED routes to /auth/new-password", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.NEW_PASSWORD_REQUIRED });

            expect(auth.signIn).toHaveBeenCalledWith("user@example.com", "Password123!");  // pragma: allowlist secret
            expect(mockNewPassword).toHaveBeenCalledTimes(1);
            expect(mockMfaSetup).not.toHaveBeenCalled();
            expect(mockMfaVerify).not.toHaveBeenCalled();
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("TOTP_SETUP routes to /auth/mfa-setup with the setup secret in the store", async () => {
            const wrapper = mountLogin();
            await flushPromises();
            const totpSetup = {
                sharedSecret: "SECRET", // pragma: allowlist secret
                setupUri: "otpauth://totp/FLIP:user@example.com?secret=SECRET"
            };

            await submitWith(wrapper, {
                step: SignInStep.TOTP_SETUP,
                totpSetup
            });

            expect(mockMfaSetup).toHaveBeenCalledTimes(1);
            expect(useAuthStore().totpSetup).toEqual(totpSetup);
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("TOTP_CODE routes to /auth/mfa-verify", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.TOTP_CODE });

            expect(mockMfaVerify).toHaveBeenCalledTimes(1);
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("DONE with MFA required but not enrolled routes to /auth/mfa-setup", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.DONE }, {
                enabled: false,
                required: true
            });

            expect(mockMfaSetup).toHaveBeenCalledTimes(1);
            expect(mockViewProjects).not.toHaveBeenCalled();
            // Permissions would 403 under the MFA gate, so they are not asked for.
            expect(getUserPermissions).not.toHaveBeenCalled();
        });

        test("DONE with MFA required but not enrolled still routes to /projects when the backend cannot enrol in-app", async () => {
            auth = makeMockAuthProvider({
                backend: "keycloak",
                capabilities: NO_CAPABILITIES
            });
            auth.getUser.mockResolvedValue(IDENTITY);
            authProvider.current = auth;
            win.KEYCLOAK_URL = "http://kc.test";
            win.KEYCLOAK_REALM = "flip";
            win.KEYCLOAK_CLIENT_ID = "flip-ui";
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.DONE }, {
                enabled: false,
                required: true
            });

            expect(mockMfaSetup).not.toHaveBeenCalled();
            expect(mockViewProjects).toHaveBeenCalledTimes(1);
        });

        test("DONE with MFA enabled loads the user's permissions and routes to /projects", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.DONE });

            expect(getUserPermissions).toHaveBeenCalledWith("s");
            expect(useAuthStore().user?.permissions).toEqual(["CanManageProjects"]);
            expect(mockViewProjects).toHaveBeenCalledTimes(1);
            expect(mockMfaSetup).not.toHaveBeenCalled();
        });

        test("dev bypass: MFA not required and not enrolled still routes to /projects", async () => {
            // Mirror of the router-guard case: when the backend says MFA
            // is not required for this environment (dev), an unenrolled
            // user logs straight into the app — no /auth/mfa-setup detour.
            const wrapper = mountLogin();
            await flushPromises();

            await submitWith(wrapper, { step: SignInStep.DONE }, {
                enabled: false,
                required: false
            });

            expect(mockViewProjects).toHaveBeenCalledTimes(1);
            expect(mockMfaSetup).not.toHaveBeenCalled();
        });

        test("rejected credentials show an error snackbar and do NOT navigate", async () => {
            const wrapper = mountLogin();
            await flushPromises();
            auth.signIn.mockRejectedValueOnce(new AuthError("INVALID_CREDENTIALS", "Incorrect username or password."));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarShow).toHaveBeenCalledTimes(1);
            expect(mockSnackbarShow.mock.calls[0][0]).toMatchObject({
                type: "error",
                title: "Error"
            });
            expect(mockViewProjects).not.toHaveBeenCalled();
            expect(mockMfaSetup).not.toHaveBeenCalled();
            expect(mockMfaVerify).not.toHaveBeenCalled();
            expect(mockNewPassword).not.toHaveBeenCalled();
        });

        test("a flip-api failure after the provider accepted the credentials shows an error and does NOT navigate", async () => {
            const wrapper = mountLogin();
            await flushPromises();
            auth.signIn.mockResolvedValueOnce({ step: SignInStep.DONE });
            vi.mocked(getMfaStatus).mockRejectedValueOnce(new Error("Network Error"));
            const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarShow).toHaveBeenCalledWith(expect.objectContaining({ type: "error" }));
            expect(mockViewProjects).not.toHaveBeenCalled();
            consoleError.mockRestore();
        });

        test("a misconfigured identity provider shows the provider's actionable message, not 'check your details'", async () => {
            const wrapper = mountLogin();
            await flushPromises();
            auth.signIn.mockRejectedValueOnce(new AuthError(
                "MISCONFIGURED",
                "Keycloak refused the client \"flip-ui\" (unauthorized_client)."
            ));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "Sign-in is misconfigured",
                text: "Keycloak refused the client \"flip-ui\" (unauthorized_client)."
            });
            expect(mockSnackbarShow).not.toHaveBeenCalled();
            expect(mockViewProjects).not.toHaveBeenCalled();
        });

        test("AccountActionRequiredError shows a long-lived warning with a link to the provider's console", async () => {
            // Keycloak: the account has a required action pending (forced
            // password update, ...). The generic "check your details"
            // message would send the user retrying a correct password.
            const wrapper = mountLogin();
            await flushPromises();
            auth.signIn.mockRejectedValueOnce(new AccountActionRequiredError("http://kc.test/realms/flip/account"));
            const windowOpen = vi.spyOn(window, "open").mockImplementation(() => null);

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarShow).not.toHaveBeenCalled();
            expect(mockSnackbarWarning).toHaveBeenCalledTimes(1);
            const [payload, timeout] = mockSnackbarWarning.mock.calls[0] as [
                { text: string; actionText?: string; action?: () => void },
                number
            ];
            expect(payload.text).toContain("Finish setting up your account in Keycloak, then sign in again");
            expect(payload.actionText).toBe("Open Keycloak");
            expect(timeout).toBeGreaterThanOrEqual(60_000);

            payload.action?.();
            expect(windowOpen).toHaveBeenCalledWith("http://kc.test/realms/flip/account", "_blank", expect.stringContaining("noopener"));
            expect(mockViewProjects).not.toHaveBeenCalled();
            windowOpen.mockRestore();
        });
    });

    describe("forgot-password link", () => {
        test("is the in-app reset page when the backend supports it", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            const link = wrapper.find("[data-test='forgot-password-link']");
            expect(link.attributes("href")).toBe("/auth/change-password");
            expect(link.attributes("target")).toBeUndefined();
        });

        test("opens the provider's own reset page in a new tab when the backend has no in-app flow", async () => {
            authProvider.current = makeMockAuthProvider({
                backend: "keycloak",
                capabilities: NO_CAPABILITIES
            });
            win.KEYCLOAK_URL = "http://kc.test";
            win.KEYCLOAK_REALM = "flip";
            win.KEYCLOAK_CLIENT_ID = "flip-ui";
            const wrapper = mountLogin();
            await flushPromises();

            const link = wrapper.find("[data-test='forgot-password-link']");
            expect(link.attributes("href")).toBe(
                "http://kc.test/realms/flip/login-actions/reset-credentials?client_id=flip-ui"
            );
            expect(link.attributes("target")).toBe("_blank");
            expect(link.attributes("rel")).toContain("noopener");
        });
    });

    describe("request-access button", () => {
        test("clicking 'Request access' calls routeChange.accessRequest", async () => {
            const wrapper = mountLogin();
            await flushPromises();

            await wrapper.find("[data-test='request-access-btn']").trigger("click");

            expect(mockAccessRequest).toHaveBeenCalledTimes(1);
        });
    });
});
