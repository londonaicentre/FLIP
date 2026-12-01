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
import { afterEach, describe, expect, it } from "vitest";
import { h } from "vue";

import TrustSettingsDrawer from "../TrustSettingsDrawer.vue";

// HeadlessUI teleports the panel to the body, so read document.body.
const q = (sel: string): HTMLElement | null => document.body.querySelector(sel);

let wrapper: VueWrapper | null = null;

const mountDrawer = async (show = true) => {
    wrapper = mount(TrustSettingsDrawer, {
        attachTo: document.body,
        global: {
            // test/setup.ts shallow-stubs the HeadlessUI Dialog/Transition components, which would blank the panel.
            stubs: {
                Dialog: false,
                DialogTitle: false,
                TransitionRoot: false,
                TransitionChild: false,
                Teleport: false
            }
        },
        props: {
            show,
            trustLabel: "Guy's and St Thomas' · GSTT"
        },
        slots: {
            default: () => [
                h("section", { "data-test": "first-section" }, "Trust kit"),
                h("section", { "data-test": "second-section" }, "Automatic upgrades")
            ]
        }
    });
    await flushPromises();

    return wrapper;
};

afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.replaceChildren();
});

describe("TrustSettingsDrawer (FLIP#2182)", () => {
    it("renders nothing while closed", async () => {
        await mountDrawer(false);

        expect(q("[data-test='settings-panel']")).toBeNull();
    });

    it("titles the panel, names the trust and holds the page's sections in order", async () => {
        await mountDrawer();

        const panel = q("[data-test='settings-panel']");
        expect(panel?.textContent).toContain("Trust settings");
        expect(panel?.textContent).toContain("Guy's and St Thomas' · GSTT");
        const sections = Array.from(panel?.querySelectorAll("section") ?? []).map(s => s.textContent);
        expect(sections).toEqual(["Trust kit", "Automatic upgrades"]);
    });

    it("emits close from its close button", async () => {
        const w = await mountDrawer();

        q("[data-test='settings-close']")?.click();
        await flushPromises();

        expect(w.emitted("close")).toHaveLength(1);
    });

    it("emits close on Escape", async () => {
        const w = await mountDrawer();

        document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", {
            key: "Escape",
            bubbles: true
        }));
        await flushPromises();

        expect(w.emitted("close")).toBeTruthy();
    });
});
