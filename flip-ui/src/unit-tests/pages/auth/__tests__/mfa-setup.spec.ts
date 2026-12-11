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
import MfaSetup from "@/pages/auth/mfa-setup.vue";
import { getUserPermissions } from "@/services/user-service";
import { AuthenticatedUser, useAuthStore } from "@/store/auth";

// The page runs the real auth store against a provider of spies (and a
// stubbed flip-api for the post-enrolment hydrate), so each test arms what
// the provider answers and asserts the provider call and the page's outcome.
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

// QR rendering is a canvas side-effect; stub it so we can verify the URI
// passed in without running anything in the test DOM.
const mockToDataURL = vi.fn().mockResolvedValue("data:image/png;base64,STUB");
vi.mock("qrcode", () => ({ default: { toDataURL: (...args: unknown[]) => mockToDataURL(...args) } }));

const TOTP_SETUP = {
    sharedSecret: "ABCD1234",  // pragma: allowlist secret
    setupUri: "otpauth://totp/FLIP"
};

const SIGNED_IN_USER: AuthenticatedUser = {
    username: "u",
    userId: "s",
    attributes: {
        sub: "s",
        email: "u@e.com"
    },
    permissions: []
};

// Mid-sign-in: Cognito chained into MFA_SETUP and handed over the secret.
const SIGN_IN_CHAIN = {
    signInStep: SignInStep.TOTP_SETUP,
    totpSetup: TOTP_SETUP
};

// Signed in, MFA required by the backend but not yet enrolled.
const POST_AUTH = {
    signInStep: SignInStep.DONE,
    user: SIGNED_IN_USER,
    mfaEnabled: false,
    mfaRequired: true
};

const codeError = (name: string, message: string) => Object.assign(new Error(message), { name });

function mountMfaSetup(authState: Partial<ReturnType<typeof useAuthStore>["$state"]>): VueWrapper {
    useAuthStore().$patch(authState);

    return mount(MfaSetup, {
        global: {
            stubs: {
                Form: {
                    // inheritAttrs:false so Vue doesn't ALSO bind the
                    // parent's @submit listener directly to the inner
                    // <form> element — otherwise the parent's submit
                    // handler fires twice (once natively via the form
                    // element's submit event, once via our $emit).
                    template: "<form @submit.prevent=\"$emit('submit', { code: '123456' })\"><slot /></form>",
                    inheritAttrs: false,
                    emits: ["submit"]
                },
                AiInput: {
                    template: "<input />",
                    props: ["name", "type", "label", "preIcon", "inputProps"]
                },
                AiButton: {
                    // Default inheritAttrs=true sends both `type` and the
                    // parent's @click listener to the <button> as native
                    // DOM bindings, so a real click fires the handler
                    // exactly once (no $emit needed, which would double-fire).
                    template: "<button><slot /></button>",
                    props: ["primary", "clear", "block", "loading", "disabled"]
                }
            }
        }
    });
}

describe("mfa-setup page", () => {
    let auth: MockAuthProvider;

    beforeEach(() => {
        setActivePinia(createPinia());
        auth = makeMockAuthProvider();
        auth.setUpTotp.mockResolvedValue({
            sharedSecret: "FRESH", // pragma: allowlist secret
            setupUri: "otpauth://totp/FLIP:u@e.com?secret=FRESH"
        });
        auth.confirmTotpSetup.mockResolvedValue({ step: SignInStep.DONE });
        auth.verifyTotpSetup.mockResolvedValue(undefined);
        auth.getUser.mockResolvedValue({
            sub: "s",
            email: "u@e.com",
            username: "u"
        });
        vi.mocked(getUserPermissions).mockReset().mockResolvedValue({ permissions: ["CanManageProjects"] });
        authProvider.current = auth;
        mockGotoLogin.mockReset();
        mockViewProjects.mockReset();
        mockSnackbarShow.mockReset();
        mockSnackbarError.mockReset();
        mockToDataURL.mockClear();
    });

    // "Back to log in" lives in AuthLayout (see AuthLayout.spec.ts); the
    // page renders no sign-out control of its own.
    test("does not render a page-level Back-to-log-in button", () => {
        const wrapper = mountMfaSetup(SIGN_IN_CHAIN);

        expect(wrapper.find("[data-test='mfa-setup-signout-btn']").exists()).toBe(false);
    });

    test("bounces to /projects with a notice when the backend cannot enrol TOTP in-app", async () => {
        // Keycloak keeps TOTP enrolment in its own account console.
        auth = makeMockAuthProvider({
            backend: "keycloak",
            capabilities: NO_CAPABILITIES
        });
        authProvider.current = auth;

        mountMfaSetup(POST_AUTH);
        await flushPromises();

        expect(mockViewProjects).toHaveBeenCalledTimes(1);
        expect(mockSnackbarShow).toHaveBeenCalledWith(expect.objectContaining({ title: "Not available" }));
        expect(auth.setUpTotp).not.toHaveBeenCalled();
    });

    describe("Sign-in-chain flow (signInStep = TOTP_SETUP)", () => {
        test("renders the secret already in the store without minting a new one", async () => {
            const wrapper = mountMfaSetup(SIGN_IN_CHAIN);
            await flushPromises();

            expect(auth.setUpTotp).not.toHaveBeenCalled();
            expect(wrapper.find("form").exists()).toBe(true);
            expect(wrapper.find("[data-test='mfa-shared-secret']").text()).toBe("ABCD1234");
        });

        test("missing setup details bounce the user to login", async () => {
            // Reaching the page mid-sign-in-chain with no setup details in
            // the store leaves nothing to render; sending the user back to
            // login is the only safe recovery.
            mountMfaSetup({
                signInStep: SignInStep.TOTP_SETUP,
                totpSetup: null
            });
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
            expect(auth.setUpTotp).not.toHaveBeenCalled();
        });

        test("a valid code answers the provider's MFA_SETUP challenge, signs the user in and routes to /projects", async () => {
            const wrapper = mountMfaSetup(SIGN_IN_CHAIN);
            await flushPromises();

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(auth.confirmTotpSetup).toHaveBeenCalledWith("123456");
            expect(auth.verifyTotpSetup).not.toHaveBeenCalled();
            const store = useAuthStore();
            expect(store.signInStep).toBe(SignInStep.DONE);
            expect(store.user).not.toBeNull();
            // The spent secret is not kept around to be re-rendered.
            expect(store.totpSetup).toBeNull();
            expect(mockViewProjects).toHaveBeenCalledTimes(1);
        });
    });

    describe("Post-auth flow (signed-in user with no active TOTP)", () => {
        test("MFA already active redirects straight to projects (no enrolment needed)", async () => {
            mountMfaSetup({
                ...POST_AUTH,
                mfaEnabled: true
            });
            await flushPromises();

            expect(mockViewProjects).toHaveBeenCalledTimes(1);
            expect(auth.setUpTotp).not.toHaveBeenCalled();
        });

        test("no user in the store bounces to login", async () => {
            mountMfaSetup({
                ...POST_AUTH,
                user: null
            });
            await flushPromises();

            expect(mockGotoLogin).toHaveBeenCalledTimes(1);
            expect(auth.setUpTotp).not.toHaveBeenCalled();
        });

        test("mints a fresh secret labelled with the user's email and renders it", async () => {
            const wrapper = mountMfaSetup(POST_AUTH);
            await flushPromises();

            expect(auth.setUpTotp).toHaveBeenCalledWith("u@e.com");
            expect(auth.confirmTotpSetup).not.toHaveBeenCalled();
            expect(wrapper.find("[data-test='mfa-shared-secret']").text()).toBe("FRESH");
            expect(mockToDataURL.mock.calls[0][0]).toBe("otpauth://totp/FLIP:u@e.com?secret=FRESH");
        });

        test("a valid code verifies the secret with the provider, enables MFA and routes to /projects", async () => {
            const wrapper = mountMfaSetup(POST_AUTH);
            await flushPromises();

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(auth.verifyTotpSetup).toHaveBeenCalledWith("123456");
            expect(auth.confirmTotpSetup).not.toHaveBeenCalled();
            expect(useAuthStore().mfaEnabled).toBe(true);
            expect(mockViewProjects).toHaveBeenCalledTimes(1);
        });

        test("a failure to mint the secret shows 'Couldn't start enrolment' with the provider's message", async () => {
            // The failure must surface the underlying error rather than
            // leave a blank page, and must not throw past the page.
            auth.setUpTotp.mockRejectedValueOnce(new Error("Cognito: throttled"));

            mountMfaSetup(POST_AUTH);
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({
                    title: "Couldn't start enrolment",
                    text: expect.stringContaining("Cognito: throttled")
                })
            );
            expect(mockGotoLogin).not.toHaveBeenCalled();
        });
    });

    describe("submit error handling", () => {
        test.each([
            // Cognito's canonical name for a wrong TOTP digit.
            ["CodeMismatchException", codeError("CodeMismatchException", "Invalid code passed")],
            // TOTP codes rotate every 30 s; a slow user gets this, which is
            // still "your code was wrong" from their side.
            ["ExpiredCodeException", codeError("ExpiredCodeException", "Your software token has expired.")],
            // Some Amplify wrappers stringify the exception and lose the
            // name; the page falls back to the message.
            ["a 'did not match' message", new Error("Provided code did not match an expected value")]
        ])("%s shows the retryable 'Invalid code' snackbar and stays on the page", async (_case, error) => {
            const wrapper = mountMfaSetup(SIGN_IN_CHAIN);
            await flushPromises();
            auth.confirmTotpSetup.mockRejectedValueOnce(error);

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Invalid code" }));
            expect(mockViewProjects).not.toHaveBeenCalled();
            // The secret stays for the retry.
            expect(useAuthStore().totpSetup).toEqual(TOTP_SETUP);
        });

        test("unrelated errors fall through to the generic 'Enrolment failed' snackbar", async () => {
            // Network blip, backend outage, Cognito quota — none of these
            // are fixable by re-entering the code. Show the underlying
            // message so the operator has something to act on.
            const wrapper = mountMfaSetup(SIGN_IN_CHAIN);
            await flushPromises();
            auth.confirmTotpSetup.mockRejectedValueOnce(new Error("Network Error"));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({
                    title: "Enrolment failed",
                    text: "Network Error"
                })
            );
        });

        test("a wrong code in the post-auth flow gets the same 'Invalid code' handling", async () => {
            const wrapper = mountMfaSetup(POST_AUTH);
            await flushPromises();
            auth.verifyTotpSetup.mockRejectedValueOnce(codeError("CodeMismatchException", "Invalid code passed"));

            await wrapper.find("form").trigger("submit");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Invalid code" }));
            expect(useAuthStore().mfaEnabled).toBe(false);
            expect(mockViewProjects).not.toHaveBeenCalled();
        });
    });

    describe("QR rendering error handling", () => {
        test("leaves qrDataUrl null and hides the <img> when QRCode.toDataURL throws", async () => {
            // QR rendering is best-effort — a bad URI must not break the
            // page; the user can still type the shared secret manually.
            mockToDataURL.mockRejectedValueOnce(new Error("invalid URI"));
            const wrapper = mountMfaSetup({
                signInStep: SignInStep.TOTP_SETUP,
                totpSetup: {
                    ...TOTP_SETUP,
                    setupUri: "not-a-valid-uri"
                }
            });
            await flushPromises();

            expect(wrapper.find("[data-test='mfa-qr-code']").exists()).toBe(false);
            // The shared-secret fallback stays rendered.
            expect(wrapper.find("[data-test='mfa-shared-secret']").text()).toBe("ABCD1234");
        });
    });

    describe("QR rendering", () => {
        test("passes the setupUri and a grey light-mode colour to toDataURL", async () => {
            const setupUri = "otpauth://totp/FLIP:user?secret=ABCD1234";  // pragma: allowlist secret
            mountMfaSetup({
                signInStep: SignInStep.TOTP_SETUP,
                totpSetup: {
                    ...TOTP_SETUP,
                    setupUri
                }
            });
            await flushPromises();

            expect(mockToDataURL).toHaveBeenCalled();
            const [uri, opts] = mockToDataURL.mock.calls[0] as [string, { color?: { light?: string } }];
            expect(uri).toBe(setupUri);
            // User-requested grey background (tailwind gray-200) rather
            // than the default hard white block.
            expect(opts.color?.light).toBe("#e5e7ebff");
        });
    });
});
