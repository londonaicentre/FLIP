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

import { mount } from "@vue/test-utils";
import { nextTick } from "vue";

import AiSnackbar from "../AiSnackbar.vue";
import { notify } from "../notify";

describe("Ai Snackbar", () => {
    // The real TransitionGroup keeps a removed toast through its leave transition; the stub drops it at once.
    const mountWithoutTransitions = () => mount(AiSnackbar, { global: { stubs: { TransitionGroup: true } } });

    test("handles empty message list", () => {
        const wrapper = mount(AiSnackbar);

        expect(wrapper.findAll("[data-testid=\"snackbar-item\"]")).toHaveLength(0);
    });

    test("renders component structure", () => {
        const wrapper = mount(AiSnackbar);

        // Check basic structure exists
        expect(wrapper.find(".fixed.inset-0.z-10")).toBeTruthy();
        expect(wrapper.find(".w-full.max-w-md")).toBeTruthy();
    });

    test("renders an active notification with its action button", async () => {
        const wrapper = mount(AiSnackbar);

        // A long timeout keeps the toast on screen for the duration of the assertion.
        notify({
            title: "Heads up",
            text: "Something happened",
            actionText: "Undo",
            action: () => {}
        }, 100_000);
        await nextTick();

        const snackbar = wrapper.find("[data-test=\"snackbar\"]");
        expect(snackbar.exists()).toBe(true);
        expect(snackbar.text()).toContain("Something happened");
        expect(snackbar.text()).toContain("Undo");

        wrapper.unmount();
    });

    test.each(["success", "error", "warning", "info"] as const)(
        "renders the %s severity icon",
        async (type) => {
            const wrapper = mount(AiSnackbar);

            notify({
                title: "Heads up",
                text: "typed toast",
                type
            }, 100_000);
            await nextTick();

            expect(wrapper.find("[data-test='snackbar']").find("svg").exists()).toBe(true);
            wrapper.unmount();
        }
    );

    test("runs the action and closes the toast from the action button", async () => {
        const wrapper = mountWithoutTransitions();
        const action = vi.fn();

        notify({
            title: "Heads up",
            text: "Something happened",
            actionText: "Undo",
            action
        }, 100_000);
        await nextTick();

        await wrapper.find("[data-test='snackbar-action-button']").trigger("click");

        expect(action).toHaveBeenCalledTimes(1);
        expect(wrapper.find("[data-test='snackbar']").exists()).toBe(false);

        wrapper.unmount();
    });

    test("auto-dismisses after its timeout", async () => {
        vi.useFakeTimers();
        try {
            const wrapper = mountWithoutTransitions();

            notify({
                title: "Heads up",
                text: "brief"
            }, 1_000);
            await nextTick();
            expect(wrapper.text()).toContain("brief");

            vi.advanceTimersByTime(1_100);
            await nextTick();

            expect(wrapper.find("[data-test='snackbar']").exists()).toBe(false);
            wrapper.unmount();
        }
        finally {
            vi.useRealTimers();
        }
    });

    test("dismiss removes the toast", async () => {
        const wrapper = mountWithoutTransitions();

        notify({
            title: "Heads up",
            text: "soon gone"
        }, 100_000);
        await nextTick();

        await wrapper.find("[data-test='snackbar-dismiss-button']").trigger("click");

        expect(wrapper.find("[data-test='snackbar']").exists()).toBe(false);

        wrapper.unmount();
    });

});
