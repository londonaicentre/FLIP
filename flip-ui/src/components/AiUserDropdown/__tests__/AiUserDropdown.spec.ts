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
import { vi } from "vitest";
import { computed, ref } from "vue";

import { routeChange } from "@/router";

import AiUserDropdown from "../AiUserDropdown.vue";

vi.mock("@/router", () => ({
    routeChange: { changePassword: vi.fn() },
    default: { push: vi.fn() }
}));

const hubVersion = ref<string | null>(null);

vi.mock("@/composables/useTrustPolls", () => ({ useHubVersion: () => computed(() => hubVersion.value) }));

describe("Ai UserDropdown", () => {
    const mountDropdown = (props?: InstanceType<typeof AiUserDropdown>["$props"]) =>
        mount(AiUserDropdown, {
            props,
            global: {
                plugins: [createTestingPinia({
                    createSpy: vi.fn,
                    stubActions: false
                })]
            }
        });

    describe("versions", () => {
        const versionsShown = async (ui: string, api: string | null) => {
            window.RELEASE_VERSION = ui;
            hubVersion.value = api;
            const comp = mountDropdown({ isDark: false });
            await comp.find("[data-test='account-menu-btn']").trigger("click");

            return comp.findAll("[data-test='app-version']").map(line => line.text());
        };

        afterEach(() => {
            window.RELEASE_VERSION = "";
            hubVersion.value = null;
        });

        it("shows one version when the UI and the API run the same build", async () => {
            expect(await versionsShown("v0.16.2", "v0.16.2")).toEqual(["v0.16.2"]);
        });

        it("names both builds when they differ, as on staging (FLIP#2195)", async () => {
            expect(await versionsShown("sha-5075d82", "sha-6392d12")).toEqual(["UI sha-5075d82", "API sha-6392d12"]);
        });

        it("shows the UI's build alone while the hub does not answer", async () => {
            expect(await versionsShown("sha-5075d82", null)).toEqual(["sha-5075d82"]);
        });
    });

    it("Renders Component", () => {
        const comp = mountDropdown();

        expect(comp.exists()).toBe(true);
    });

    it("renders the account menu trigger as a native button for assistive tech", () => {
        const comp = mountDropdown();

        const trigger = comp.find("[data-test='account-menu-btn']");
        expect(trigger.exists()).toBe(true);
        // aria-haspopup/aria-expanded are only valid on an element with a
        // button role — a plain div invalidates them (Lighthouse aria-allowed-attr).
        expect(trigger.element.tagName).toBe("BUTTON");
    });

    it("keeps a visible keyboard focus ring on the trigger button", () => {
        const comp = mountDropdown();

        // Focus lands on the native button, so the ring utilities must live
        // there — focus:* classes on the inner div never fire.
        const trigger = comp.find("[data-test='account-menu-btn']");
        expect(trigger.classes().some(c => c.startsWith("focus-visible:ring"))).toBe(true);
    });

    it("shows the user's role-tinted initials avatar on the trigger", () => {
        const comp = mountDropdown({
            isDark: false,
            displayName: "Ada Lovelace",
            emailAddress: "ada@example.com",
            role: "Admin"
        });

        const avatar = comp.find("[data-test='account-menu-btn'] [data-test='user-avatar']");
        expect(avatar.text()).toBe("AL");
        expect(avatar.attributes("style")).toContain("background-color: #FCE7F1");
    });

    it("derives the avatar initials from the email when the display name is the email", () => {
        const comp = mountDropdown({
            isDark: false,
            displayName: "tomas.ribeiro@nhs.uk",
            emailAddress: "tomas.ribeiro@nhs.uk"
        });

        expect(comp.find("[data-test='user-avatar']").text()).toBe("TR");
    });

    it("offers Light Mode with the sun icon while dark mode is active", async () => {
        const comp = mountDropdown({ isDark: true });

        await comp.find("[data-test='account-menu-btn']").trigger("click");

        const themeButton = comp.find("[data-test='dark-mode-btn']");
        expect(themeButton.text()).toContain("Light Mode");
        expect(themeButton.find("svg").exists()).toBe(true);
    });

    it("drives the theme toggle, change-password and sign-out actions from the open menu", async () => {
        const comp = mountDropdown({
            isDark: false,
            emailAddress: "ada@example.com"
        });
        // headlessui closes the menu after each MenuItem click, so re-open per action.
        const openMenu = () => comp.find("[data-test='account-menu-btn']").trigger("click");

        // The theme toggle is the first of the two buttons sharing the sign-out data-test.
        await openMenu();
        await comp.find("[data-test='dark-mode-btn']").trigger("click");
        expect(comp.emitted("toggleDarkMode")).toHaveLength(1);

        await openMenu();
        await comp.find("[data-test='change-password-btn']").trigger("click");
        expect(routeChange.changePassword).toHaveBeenCalledWith("ada@example.com");

        await openMenu();
        await comp.find("[data-test='sign-out-btn']").trigger("click");
        expect(comp.emitted("signOut")).toHaveLength(1);
    });
});
