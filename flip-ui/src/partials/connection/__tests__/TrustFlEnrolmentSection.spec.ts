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

import { createTestingPinia } from "@pinia/testing";
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { IFlEnrolment, ITrustFlEnrolment } from "@/services/trust-service";

import TrustFlEnrolmentSection from "../TrustFlEnrolmentSection.vue";

const { swrvKeys, swrvFetchers } = vi.hoisted(() => ({
    swrvKeys: [] as (string | null)[],
    swrvFetchers: [] as (() => unknown)[]
}));
const enrolmentRef = ref<ITrustFlEnrolment | undefined>(undefined);
const loadError = ref<unknown>(null);
const mutate = vi.fn();

vi.mock("swrv", () => ({
    default: (keyFn: () => string | null, fetcher: () => unknown) => {
        swrvKeys.push(keyFn());
        swrvFetchers.push(fetcher);

        return {
            data: enrolmentRef,
            error: loadError,
            mutate
        };
    }
}));

const mockGet = vi.fn();
const mockApprove = vi.fn();
const mockReject = vi.fn();
const mockRevoke = vi.fn();
vi.mock("@/services/trust-service", async (importOriginal) => ({
    ...await importOriginal<typeof import("@/services/trust-service")>(),
    getTrustFlEnrolment: (...args: unknown[]) => mockGet(...args),
    approveTrustFlEnrolment: (...args: unknown[]) => mockApprove(...args),
    rejectTrustFlEnrolment: (...args: unknown[]) => mockReject(...args),
    revokeTrustFlEnrolment: (...args: unknown[]) => mockRevoke(...args)
}));

const mockSnackbarError = vi.fn();
vi.mock("@/utils/snackbar", () => ({ Snackbar: { error: (...args: unknown[]) => mockSnackbarError(...args) } }));

const TRUST = {
    id: "t1",
    name: "Guy's and St Thomas'",
    code: "GSTT" as string | null
};
const FINGERPRINT = "SHA256:nThbg6kXUpJWGl7E1IGOCspRomTxdCARLviKw6E5SY8";

const pending = (overrides: Partial<IFlEnrolment> = {}): IFlEnrolment => ({
    id: "e2",
    status: "PENDING",
    fl_backend: "nvflare",
    fl_name: "Trust_3",
    // What a hub admin gets: the hub keeps a pending fingerprint for the trust's own admin.
    fingerprint: null,
    requested_at: "2026-12-01T09:00:00.000Z",
    decided_at: null,
    decided_by: null,
    expires_at: null,
    ...overrides
});

const approved = (overrides: Partial<IFlEnrolment> = {}): IFlEnrolment => pending({
    id: "e1",
    status: "APPROVED",
    fingerprint: "SHA256:current",
    requested_at: "2026-11-09T09:00:00.000Z",
    decided_at: "2026-11-10T16:37:02.000Z",
    decided_by: "hub.admin@example.com",
    expires_at: "2027-02-08T16:37:02.000Z",
    ...overrides
});

const stubs = {
    AiButton: {
        inheritAttrs: false,
        template: "<button v-bind=\"$attrs\"><slot /></button>"
    },
    AiModal: {
        props: ["dialog", "continueAction", "title", "continueButtonText", "disabledContinueButton"],
        template: `<div v-if="dialog" data-test="approve-modal">
            <h3>{{ title }}</h3>
            <slot />
            <button data-test="submit-modal-btn" :disabled="disabledContinueButton" @click="continueAction">
                {{ continueButtonText }}
            </button>
        </div>`
    },
    AiConfirmModal: {
        props: ["dialog", "continueAction", "confirmationText", "title", "continueButtonText"],
        template: `<div v-if="dialog" data-test="confirm-modal">
            <h3>{{ title }}</h3>
            <p data-test="confirm-text">{{ confirmationText }}</p>
            <button data-test="confirm-modal-btn" @click="continueAction">{{ continueButtonText }}</button>
        </div>`
    }
};

interface IViewer {
    permissions?: string[];
    trustAdminOf?: { id: string; name: string; code: string } | null;
}

const SITE_ADMIN: IViewer = {
    trustAdminOf: {
        id: "t1",
        name: TRUST.name,
        code: "GSTT"
    }
};
const HUB_ADMIN: IViewer = { permissions: ["CanAccessAdminPanel"] };

const mountSection = (viewer: IViewer = HUB_ADMIN) => mount(TrustFlEnrolmentSection, {
    props: { trust: TRUST },
    global: {
        plugins: [createTestingPinia({
            createSpy: vi.fn,
            stubActions: false,
            initialState: {
                auth: {
                    user: {
                        permissions: viewer.permissions ?? ["CanCreateProjects"],
                        trustAdminOf: viewer.trustAdminOf ?? null
                    }
                }
            }
        })],
        stubs
    }
});

const refusal = (status: number, detail?: string) => ({
    isAxiosError: true,
    response: {
        status,
        data: detail ? { detail } : {}
    }
});

const openApprove = async (wrapper: ReturnType<typeof mountSection>, typed: string) => {
    await wrapper.find("[data-test='fl-enrolment-approve-btn']").trigger("click");
    await wrapper.find("[data-test='fl-enrolment-fingerprint-input']").setValue(typed);
};

const confirm = async (wrapper: ReturnType<typeof mountSection>, button: string) => {
    await wrapper.find(`[data-test='${button}']`).trigger("click");
    await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
    await flushPromises();
};

describe("TrustFlEnrolmentSection", () => {
    beforeEach(() => {
        vi.clearAllMocks();
        swrvKeys.length = 0;
        swrvFetchers.length = 0;
        enrolmentRef.value = {
            current: null,
            pending: null
        };
        loadError.value = null;
    });

    describe("who sees it", () => {
        it("shows to a hub admin and asks the hub for that trust's enrolment", () => {
            const wrapper = mountSection(HUB_ADMIN);

            expect(wrapper.find("[data-test='trust-fl-enrolment-section']").exists()).toBe(true);
            expect(swrvKeys).toEqual(["/trust/t1/fl-enrolment"]);
            swrvFetchers[0]();
            expect(mockGet).toHaveBeenCalledWith("t1");
        });

        it("shows to the trust's own admin", () => {
            expect(mountSection(SITE_ADMIN).find("[data-test='trust-fl-enrolment-section']").exists()).toBe(true);
            expect(swrvKeys).toEqual(["/trust/t1/fl-enrolment"]);
        });

        // Also the public demo's viewer: no admin permission and no trust (mocks/demo-server.ts).
        it("renders nothing and asks the hub nothing for anyone else", () => {
            const wrapper = mountSection({});

            expect(wrapper.find("[data-test='trust-fl-enrolment-section']").exists()).toBe(false);
            expect(swrvKeys).toEqual([null]);
        });

        it("is hidden from another trust's admin", () => {
            const wrapper = mountSection({
                trustAdminOf: {
                    id: "t2",
                    name: "Other",
                    code: "OTH"
                }
            });

            expect(wrapper.find("[data-test='trust-fl-enrolment-section']").exists()).toBe(false);
            expect(swrvKeys).toEqual([null]);
        });
    });

    describe("states", () => {
        it("says a trust with no request is not enrolled", () => {
            const wrapper = mountSection();

            expect(wrapper.find("[data-test='fl-enrolment-none']").text()).toContain("Not enrolled");
            expect(wrapper.find("[data-test='fl-enrolment-current']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-pending']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-pending-chip']").exists()).toBe(false);
        });

        it("shows the current enrolment with who approved it and when the certificate expires", () => {
            enrolmentRef.value = {
                current: approved(),
                pending: null
            };
            const wrapper = mountSection();

            expect(wrapper.find("[data-test='fl-enrolment-current-status']").text()).toBe("NVIDIA FLARE, Trust_3 · Enrolled");
            expect(wrapper.find("[data-test='fl-enrolment-current-fingerprint']").text()).toBe("SHA256:current");
            expect(wrapper.find("[data-test='fl-enrolment-current-decision']").text())
                .toBe("Approved 10 Nov 2026 by hub.admin@example.com · Certificate expires 8 Feb 2027");
            expect(wrapper.find("[data-test='fl-enrolment-none']").exists()).toBe(false);
        });

        it("says so when the hub renewed the certificate without an approver", () => {
            enrolmentRef.value = {
                current: approved({ decided_by: null }),
                pending: null
            };

            expect(mountSection().find("[data-test='fl-enrolment-current-decision']").text())
                .toBe("Renewed automatically 10 Nov 2026 · Certificate expires 8 Feb 2027");
        });

        it("shows no expiry for a Flower key", () => {
            enrolmentRef.value = {
                current: approved({
                    fl_backend: "flower",
                    expires_at: null
                }),
                pending: null
            };
            const wrapper = mountSection();

            expect(wrapper.find("[data-test='fl-enrolment-current-status']").text()).toBe("Flower, Trust_3 · Enrolled");
            expect(wrapper.find("[data-test='fl-enrolment-current-decision']").text())
                .toBe("Approved 10 Nov 2026 by hub.admin@example.com");
        });

        it("shows a pending request beside the current enrolment", () => {
            enrolmentRef.value = {
                current: approved(),
                pending: pending()
            };
            const wrapper = mountSection();

            expect(wrapper.find("[data-test='fl-enrolment-pending-chip']").text()).toBe("Request pending");
            expect(wrapper.find("[data-test='fl-enrolment-pending-status']").text())
                .toBe("NVIDIA FLARE, Trust_3 · Requested 1 Dec 2026");
            expect(wrapper.find("[data-test='fl-enrolment-ask']").text())
                .toBe("A request is waiting. Ask the trust's operator for its fingerprint");
            expect(wrapper.find("[data-test='fl-enrolment-pending-fingerprint']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-read-out']").exists()).toBe(false);
            expect(wrapper.text()).not.toContain(FINGERPRINT);
            expect(wrapper.find("[data-test='fl-enrolment-current']").exists()).toBe(true);
        });

        it("waits for the enrolment before showing anything", () => {
            enrolmentRef.value = undefined;
            const wrapper = mountSection();

            expect(wrapper.find("[data-test='fl-enrolment-loading']").exists()).toBe(true);
            expect(wrapper.find("[data-test='fl-enrolment-none']").exists()).toBe(false);
        });

        it("says so when the enrolment could not be loaded", () => {
            enrolmentRef.value = undefined;
            loadError.value = new Error("boom");

            expect(mountSection().find("[data-test='fl-enrolment-error']").exists()).toBe(true);
        });
    });

    describe("a Trust Admin", () => {
        it("sees a pending request read-only, with the fingerprint to read out", () => {
            enrolmentRef.value = {
                current: approved(),
                pending: pending({ fingerprint: FINGERPRINT })
            };
            const wrapper = mountSection(SITE_ADMIN);

            expect(wrapper.find("[data-test='fl-enrolment-pending-fingerprint']").text()).toBe(FINGERPRINT);
            expect(wrapper.find("[data-test='fl-enrolment-read-out']").text())
                .toBe("Read this fingerprint to the hub admin when they call");
            expect(wrapper.find("[data-test='fl-enrolment-ask']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-waiting']").text()).toBe("Waiting for a hub admin to approve");
            expect(wrapper.find("[data-test='fl-enrolment-approve-btn']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-reject-btn']").exists()).toBe(false);
            expect(wrapper.find("[data-test='fl-enrolment-revoke-btn']").exists()).toBe(false);
        });
    });

    describe("approve", () => {
        beforeEach(() => {
            enrolmentRef.value = {
                current: null,
                pending: pending()
            };
        });

        it("says how to confirm the fingerprint and starts with the button disabled", async () => {
            const wrapper = mountSection();
            await wrapper.find("[data-test='fl-enrolment-approve-btn']").trigger("click");

            const modal = wrapper.find("[data-test='approve-modal']");
            expect(modal.text()).toContain("by phone or in person, not by a message that came through FLIP");
            expect(modal.find("[data-test='submit-modal-btn']").attributes("disabled")).toBeDefined();
        });

        it("keeps the button disabled until the input looks like a fingerprint", async () => {
            const wrapper = mountSection();
            const body = FINGERPRINT.slice("SHA256:".length);

            for (const typed of ["SHA256:tooshort", body, `sha256:${body}`, `${FINGERPRINT}=`, `SHA256:${body.slice(1)}-`]) {
                await openApprove(wrapper, typed);
                expect(wrapper.find("[data-test='submit-modal-btn']").attributes("disabled"), typed).toBeDefined();
            }
        });

        it("sends the typed fingerprint for the hub to compare, and re-reads the enrolment", async () => {
            mockApprove.mockResolvedValue(undefined);
            const wrapper = mountSection();
            await openApprove(wrapper, ` ${FINGERPRINT}\n`);

            const button = wrapper.find("[data-test='submit-modal-btn']");
            expect(button.attributes("disabled")).toBeUndefined();
            await button.trigger("click");
            await flushPromises();

            expect(mockApprove).toHaveBeenCalledWith("t1", "e2", FINGERPRINT);
            expect(mutate).toHaveBeenCalled();
            expect(mockSnackbarError).not.toHaveBeenCalled();
            expect(wrapper.find("[data-test='approve-modal']").exists()).toBe(false);
        });

        it("forgets what was typed when the modal is opened again", async () => {
            const wrapper = mountSection();
            await openApprove(wrapper, FINGERPRINT);
            await wrapper.find("[data-test='fl-enrolment-approve-btn']").trigger("click");

            expect(wrapper.find("[data-test='submit-modal-btn']").attributes("disabled")).toBeDefined();
        });

        it.each([
            [400, "The fingerprint does not match the request."],
            [409, "This request is no longer pending."],
            [503, "The hub cannot sign certificates yet. Ask the hub's operator."]
        ])("explains a %i with no reason from the hub", async (status, text) => {
            mockApprove.mockRejectedValue(refusal(status));
            const wrapper = mountSection();
            await openApprove(wrapper, FINGERPRINT);
            await wrapper.find("[data-test='submit-modal-btn']").trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "FL enrolment not approved",
                text
            });
            expect(mutate).toHaveBeenCalled();
            expect(wrapper.find("[data-test='approve-modal']").exists()).toBe(false);
        });

        it("shows the hub's own reason when it gives one", async () => {
            mockApprove.mockRejectedValue(refusal(503, "FL signer is not configured."));
            const wrapper = mountSection();
            await openApprove(wrapper, FINGERPRINT);
            await wrapper.find("[data-test='submit-modal-btn']").trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ text: "FL signer is not configured." }));
        });
    });

    describe("reject", () => {
        beforeEach(() => {
            enrolmentRef.value = {
                current: null,
                pending: pending()
            };
        });

        it("rejects the pending request after a confirmation", async () => {
            mockReject.mockResolvedValue(undefined);
            const wrapper = mountSection();
            await wrapper.find("[data-test='fl-enrolment-reject-btn']").trigger("click");

            expect(wrapper.find("[data-test='confirm-text']").text()).toContain("not enrolled");
            expect(mockReject).not.toHaveBeenCalled();

            await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
            await flushPromises();

            expect(mockReject).toHaveBeenCalledWith("t1", "e2");
            expect(mutate).toHaveBeenCalled();
            expect(wrapper.find("[data-test='confirm-modal']").exists()).toBe(false);
        });

        it("says so when the request is no longer pending", async () => {
            mockReject.mockRejectedValue(refusal(409));

            await confirm(mountSection(), "fl-enrolment-reject-btn");

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "FL enrolment not rejected",
                text: "This request is no longer pending."
            });
        });
    });

    describe("revoke", () => {
        it("says a Flower client is disconnected at once", async () => {
            enrolmentRef.value = {
                current: approved({
                    fl_backend: "flower",
                    expires_at: null
                }),
                pending: null
            };
            const wrapper = mountSection();
            await wrapper.find("[data-test='fl-enrolment-revoke-btn']").trigger("click");

            expect(wrapper.find("[data-test='confirm-text']").text()).toBe("The trust's FL client is disconnected at once.");
            expect(mockRevoke).not.toHaveBeenCalled();
        });

        it("says an NVFLARE certificate works until it expires", async () => {
            enrolmentRef.value = {
                current: approved(),
                pending: null
            };
            const wrapper = mountSection();
            await wrapper.find("[data-test='fl-enrolment-revoke-btn']").trigger("click");

            expect(wrapper.find("[data-test='confirm-text']").text())
                .toBe("The certificate is not renewed again. It works until it expires on 8 Feb 2027.");
        });

        it("revokes the enrolment and re-reads it", async () => {
            enrolmentRef.value = {
                current: approved(),
                pending: null
            };
            mockRevoke.mockResolvedValue(undefined);
            const wrapper = mountSection();

            await confirm(wrapper, "fl-enrolment-revoke-btn");

            expect(mockRevoke).toHaveBeenCalledWith("t1");
            expect(mutate).toHaveBeenCalled();
            expect(wrapper.find("[data-test='confirm-modal']").exists()).toBe(false);
        });

        it("shows a failure with a short fallback", async () => {
            enrolmentRef.value = {
                current: approved(),
                pending: null
            };
            mockRevoke.mockRejectedValue(new Error("network"));

            await confirm(mountSection(), "fl-enrolment-revoke-btn");

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "FL enrolment not revoked",
                text: "Please try again."
            });
        });
    });
});
