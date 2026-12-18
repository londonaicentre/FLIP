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
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import AddTrustModal from "@/partials/trusts/AddTrustModal.vue";
import { addTrustSchema } from "@/partials/trusts/addTrustSchema";
import { createAdminTrust, type ICreatedTrust } from "@/services/admin-trusts-service";
import { useTrustStore } from "@/store/trusts";
import { Snackbar } from "@/utils/snackbar";

vi.mock("@/services/admin-trusts-service", () => ({ createAdminTrust: vi.fn() }));
vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        success: vi.fn(),
        error: vi.fn()
    }
}));

// Pass-through stubs for the headless-ui dialog chrome so the form fields render inline.
const passthrough = (tag = "div") => ({ template: `<${tag}><slot /></${tag}>` });

function mountModal() {
    return mount(AddTrustModal, {
        props: { dialog: true },
        global: {
            plugins: [createTestingPinia({ createSpy: vi.fn })],
            stubs: {
                TransitionRoot: passthrough(),
                TransitionChild: passthrough(),
                Dialog: passthrough(),
                DialogTitle: passthrough("h3"),
                AiDialogOverlay: passthrough()
            }
        }
    });
}

describe("addTrustSchema", () => {
    it("rejects a missing or blank code (code is required)", async () => {
        await expect(addTrustSchema.validate({ name: "Guys Trust" })).rejects.toThrow();
        await expect(addTrustSchema.validate({
            name: "Guys Trust",
            code: ""
        })).rejects.toThrow();
        await expect(addTrustSchema.validate({
            name: "Guys Trust",
            code: "   "
        })).rejects.toThrow();
    });

    it("rejects a code with characters outside [A-Za-z0-9_-]", async () => {
        await expect(addTrustSchema.validate({
            name: "Guys Trust",
            code: "G S"
        })).rejects.toThrow();
    });

    it("rejects a code that starts with an underscore or hyphen, as the hub does", async () => {
        await expect(addTrustSchema.validate({
            name: "Guys Trust",
            code: "-GSTT"
        })).rejects.toThrow();
    });

    it.each([
        ["$", "$ isn't allowed"],
        ["(", "( isn't allowed"],
        ["_", "_ isn't allowed"],
        ["/", "/ isn't allowed"],
        ["\\", "\\ isn't allowed"],
        ["\n", "Only spaces are allowed between words"],
        ["\t", "Only spaces are allowed between words"]
    ])("rejects %j in the name or region: letters, digits, spaces, ', & and - only", async (ch, message) => {
        await expect(addTrustSchema.validate({
            name: `Guy${ch}s`,
            code: "GSTT"
        })).rejects.toThrow(message);
        await expect(addTrustSchema.validate({
            name: "Guys Trust",
            code: "GSTT",
            region: `Lon${ch}don`
        })).rejects.toThrow(message);
    });

    it("accepts letters, digits, spaces, apostrophes, & and -, accented letters included", async () => {
        const value = await addTrustSchema.validate({
            name: "Guy's & St Thomas’ NHS Foundation Trust 2",
            code: "GSTT",
            region: "North-East Île de France"
        });
        expect(value.code).toBe("GSTT");
    });

    it("still requires a non-empty name", async () => {
        await expect(addTrustSchema.validate({ code: "GSTT" })).rejects.toThrow();
    });
});

describe("AddTrustModal rendering", () => {
    it("renders the code field bound to the `code` form field and marked required", () => {
        const codeInput = mountModal().find("[data-test=trust-code-field]");

        expect(codeInput.exists()).toBe(true);
        expect(codeInput.attributes("name")).toBe("code");
        // The `:required` flag drives the native required attribute on the input.
        expect(codeInput.attributes("required")).toBeDefined();
    });

    it("describes the code (not the name) as the identifier, with the charset hint", () => {
        const text = mountModal().text();

        // The code field hint calls out the stable identifier + allowed charset.
        expect(text).toContain("Letters, digits, underscore, hyphen.");
        // The name field does not describe itself as the auth identifier.
        expect(text).not.toContain("authenticate with the hub");
    });

    it("centres the dialog on mobile instead of pinning it to the bottom", () => {
        const wrapper = mountModal();

        const layout = wrapper.find(".h-screen");
        expect(layout.classes()).toContain("items-center");
        expect(layout.classes()).not.toContain("items-end");
    });

    it("closes from the header cross button like Cancel", async () => {
        const wrapper = mountModal();

        await wrapper.find("[data-test=add-trust-close-x-btn]").trigger("click");

        expect(wrapper.emitted("closeModal")).toHaveLength(1);
    });

    it("closes the dialog when creation fails, so the error snackbar isn't hidden behind it", async () => {
        // e.g. the kit-slot pool is exhausted: the API 409s with a user-facing detail.
        vi.mocked(createAdminTrust).mockRejectedValueOnce({ response: { data: { detail: "No FL kit slots available. Pre-provision more FL kits and try again." } } });
        const wrapper = mountModal();

        await wrapper.find("[data-test=trust-name-field]").setValue("Guys Trust");
        await wrapper.find("[data-test=trust-code-field]").setValue("GSTT");
        await wrapper.find("[data-test=confirm-create-trust-btn]").trigger("click");

        // Async validation + the rejected request resolve over macrotasks.
        await vi.waitFor(() => {
            expect(Snackbar.error).toHaveBeenCalled();
            expect(wrapper.emitted("closeModal")).toHaveLength(1);
        });
    });

    it("keeps the footer buttons on one row at every width", () => {
        const wrapper = mountModal();

        // AiButton puts its class attribute on a wrapper div around the native button.
        const confirm = wrapper.find("[data-test=confirm-create-trust-btn]").element.parentElement;
        const cancel = wrapper.find("[data-test=close-add-trust-modal-btn]").element.parentElement;

        // The two buttons fit side by side even on phones — no full-width
        // stacking, no vertical gap, just a right-aligned row everywhere.
        const footer = confirm?.parentElement;
        expect(footer?.className).toContain("flex-row-reverse");
        expect(confirm?.className).toMatch(/(?:^|\s)ml-2(?:\s|$)/);
        expect(confirm?.className).not.toContain("w-full");
        expect(cancel?.className).not.toContain("w-full");
        expect(cancel?.className).not.toContain("mt-2");
    });

    it("records the created trust in the trust store so My Trust sees it before the next poll (FLIP#2539)", async () => {
        const created: ICreatedTrust = {
            id: "nt4",
            name: "Fourth Trust",
            code: "FT4",
            region: "London",
            created_at: "2026-11-10T00:00:00.000Z",
            fl_kit_slot: "Trust_4",
            fl_kit_slot_number: 4
        };
        vi.mocked(createAdminTrust).mockResolvedValueOnce(created);
        const wrapper = mountModal();
        const trustStore = useTrustStore();

        await wrapper.find("[data-test=trust-name-field]").setValue("Fourth Trust");
        await wrapper.find("[data-test=trust-code-field]").setValue("FT4");
        await wrapper.find("[data-test=trust-region-field]").setValue("London");
        await wrapper.find("[data-test=confirm-create-trust-btn]").trigger("click");

        await vi.waitFor(() => {
            expect(trustStore.addCreatedTrust).toHaveBeenCalledWith(created);
            expect(wrapper.emitted("onSuccess")).toEqual([[created]]);
        });
    });

    it("keeps a created trust in the store until a polled trust list includes it", () => {
        setActivePinia(createPinia());
        const trustStore = useTrustStore();
        const created: ICreatedTrust = {
            id: "nt4",
            name: "Fourth Trust",
            code: "FT4",
            region: "London",
            created_at: "2026-11-10T00:00:00.000Z",
            fl_kit_slot: "Trust_4",
            fl_kit_slot_number: 4
        };

        trustStore.addCreatedTrust(created);
        expect(trustStore.createdTrusts.map(t => t.id)).toEqual(["nt4"]);
        expect(trustStore.trusts.map(t => t.id)).toContain("nt4");

        // A stale poll before backend catch-up keeps the newly created trust available.
        trustStore.setTrusts([
            {
                id: "t1",
                name: "Trust One",
                code: "T1",
                region: null,
                last_heartbeat: null,
                project_count: 0
            }
        ]);
        expect(trustStore.createdTrusts.map(t => t.id)).toEqual(["nt4"]);
        expect(trustStore.trusts.map(t => t.id)).toEqual(["t1", "nt4"]);

        // Once the polled list contains the trust, createdTrusts clears it without duplicating.
        trustStore.setTrusts([
            {
                id: "t1",
                name: "Trust One",
                code: "T1",
                region: null,
                last_heartbeat: null,
                project_count: 0
            },
            {
                id: "nt4",
                name: "Fourth Trust",
                code: "FT4",
                region: "London",
                last_heartbeat: null,
                project_count: 0
            }
        ]);
        expect(trustStore.createdTrusts).toEqual([]);
        expect(trustStore.trusts.map(t => t.id)).toEqual(["t1", "nt4"]);
    });
});
