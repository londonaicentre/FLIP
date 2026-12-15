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
import { describe, expect, it, vi } from "vitest";

import { COHORT_TRUST_COLORS, OTHER_TRUSTS_COLOR } from "@/components/AiChart/chartTheme";
import { ICohortTrust } from "@/components/AiChart/cohortTrusts";
import CohortTrustList from "@/partials/cohort-query/CohortTrustList.vue";

const TRUSTS: ICohortTrust[] = [
    {
        id: "t1",
        code: "NGH",
        name: "Northgate Hospitals",
        total: 1412,
        slot: 0
    },
    {
        id: "t2",
        code: "RVH",
        name: "Riverside Health",
        total: 356,
        slot: 1
    },
    {
        id: "t3",
        code: "Westmoor",
        name: "Westmoor",
        total: 90,
        slot: null
    }
];

interface IListProps {
    included: string[];
    active: string | null;
    darkMode: boolean;
}

function mountList(props: Partial<IListProps> = {}) {
    const { darkMode = false, ...rest } = props;

    return mount(CohortTrustList, {
        props: {
            trusts: TRUSTS,
            included: TRUSTS.map(t => t.id),
            ...rest
        },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                initialState: { siteSettings: { darkMode } }
            })]
        }
    });
}

const chips = (wrapper: ReturnType<typeof mountList>) => wrapper.findAll("[data-test='cohort-trust-chip']");

describe("CohortTrustList", () => {
    it("shows every trust as a chip with its colour, code, name and record count, and no tick boxes", () => {
        const wrapper = mountList();

        expect(chips(wrapper)).toHaveLength(3);
        expect(chips(wrapper)[0].text()).toContain("NGH");
        expect(chips(wrapper)[0].text()).toContain("Northgate Hospitals");
        expect(chips(wrapper)[0].text()).toContain("1,412");
        expect(wrapper.find("input[type='checkbox']").exists()).toBe(false);
        const swatches = wrapper.findAll("[data-test='cohort-trust-swatch']");
        expect(swatches[0].attributes("style")).toContain(COHORT_TRUST_COLORS.light[0]);
        expect(swatches[2].attributes("style")).toContain(OTHER_TRUSTS_COLOR.light);
    });

    it("shows a trust's name once when it has no separate code", () => {
        const wrapper = mountList();

        expect(chips(wrapper)[2].text().match(/Westmoor/g)).toHaveLength(1);
    });

    it("says how many trusts are shown, and offers to show all only when some are not", async () => {
        const wrapper = mountList();
        expect(wrapper.find("[data-test='trusts-included']").text()).toBe("3 of 3 shown");
        expect(wrapper.find("[data-test='show-all-trusts']").exists()).toBe(false);

        await wrapper.setProps({ included: ["t1"] });
        expect(wrapper.find("[data-test='trusts-included']").text()).toBe("1 of 3 shown");
        await wrapper.find("[data-test='show-all-trusts']").trigger("click");
        expect(wrapper.emitted("showAll")).toHaveLength(1);
    });

    it("presses the chips of the trusts shown, and draws a taken-away trust's colour as an outline", () => {
        const wrapper = mountList({ included: ["t1", "t3"] });

        expect(chips(wrapper).map(c => c.attributes("aria-pressed"))).toEqual(["true", "false", "true"]);
        // Only the square changes: no strike-through or dashed border.
        expect(chips(wrapper)[1].classes()).not.toContain("line-through");
        expect(chips(wrapper)[1].classes()).not.toContain("border-dashed");
        expect(chips(wrapper)[1].classes()).toContain("text-gray-500");
        const swatch = wrapper.findAll("[data-test='cohort-trust-swatch']")[1].attributes("style");
        expect(swatch).toContain("border");
        expect(swatch).not.toContain("background");
    });

    it("asks to take a trust away, or bring it back, a moment after its chip is clicked", async () => {
        vi.useFakeTimers();
        const wrapper = mountList({ included: ["t1", "t3"] });

        await chips(wrapper)[0].trigger("click");
        // It waits in case the click is the first of a double-click.
        expect(wrapper.emitted("toggle")).toBeUndefined();
        vi.advanceTimersByTime(250);
        await chips(wrapper)[1].trigger("click");
        vi.advanceTimersByTime(250);

        expect(wrapper.emitted("toggle")).toEqual([["t1"], ["t2"]]);
        vi.useRealTimers();
    });

    it("keeps both of two quick clicks on different chips", async () => {
        vi.useFakeTimers();
        const wrapper = mountList();

        await chips(wrapper)[0].trigger("click", { detail: 1 });
        vi.advanceTimersByTime(150);
        await chips(wrapper)[1].trigger("click", { detail: 1 });
        vi.advanceTimersByTime(250);

        expect(wrapper.emitted("toggle")).toEqual([["t1"], ["t2"]]);
        vi.useRealTimers();
    });

    it("drops a click still waiting on another chip when one is shown alone", async () => {
        vi.useFakeTimers();
        const wrapper = mountList();

        await chips(wrapper)[0].trigger("click", { detail: 1 });
        await chips(wrapper)[1].trigger("click", { detail: 1 });
        await chips(wrapper)[1].trigger("click", { detail: 2 });
        await chips(wrapper)[1].trigger("dblclick");
        vi.advanceTimersByTime(1000);

        expect(wrapper.emitted("showOnly")).toEqual([["t2"]]);
        expect(wrapper.emitted("toggle")).toBeUndefined();
        vi.useRealTimers();
    });

    it("asks to show a trust alone on a double-click, without taking it away first", async () => {
        vi.useFakeTimers();
        const wrapper = mountList();

        // A double-click arrives as two clicks (the second with detail 2), then the dblclick.
        await chips(wrapper)[1].trigger("click", { detail: 1 });
        await chips(wrapper)[1].trigger("click", { detail: 2 });
        await chips(wrapper)[1].trigger("dblclick");
        vi.advanceTimersByTime(1000);

        expect(wrapper.emitted("showOnly")).toEqual([["t2"]]);
        expect(wrapper.emitted("toggle")).toBeUndefined();
        vi.useRealTimers();
    });

    it("asks to show a trust alone on Shift+click, at once", async () => {
        const wrapper = mountList();

        await chips(wrapper)[2].trigger("click", { shiftKey: true });

        expect(wrapper.emitted("showOnly")).toEqual([["t3"]]);
    });

    it("drops a click still waiting when the list goes", async () => {
        vi.useFakeTimers();
        const wrapper = mountList();

        await chips(wrapper)[0].trigger("click");
        wrapper.unmount();
        vi.advanceTimersByTime(1000);

        expect(wrapper.emitted("toggle")).toBeUndefined();
        vi.useRealTimers();
    });

    it("reports the trust under the pointer or keyboard focus, and marks the active chip", async () => {
        const wrapper = mountList({ active: "t1" });

        expect(chips(wrapper)[0].classes()).toContain("bg-gray-100");
        await chips(wrapper)[1].trigger("mouseenter");
        await chips(wrapper)[1].trigger("mouseleave");
        await chips(wrapper)[2].trigger("focus");
        await chips(wrapper)[2].trigger("blur");
        expect(wrapper.emitted("hover")).toEqual([["t2"], [null], ["t3"], [null]]);
    });

    it("says that trusts past the eighth share a grey segment, only when there are some", async () => {
        const wrapper = mountList();
        expect(wrapper.text()).toContain("past the eighth");

        await wrapper.setProps({
            trusts: TRUSTS.slice(0, 2),
            included: ["t1", "t2"]
        });
        expect(wrapper.text()).not.toContain("past the eighth");
    });

    it("uses the dark palette in dark mode", () => {
        const wrapper = mountList({ darkMode: true });

        expect(wrapper.find("[data-test='cohort-trust-swatch']").attributes("style"))
            .toContain(COHORT_TRUST_COLORS.dark[0]);
    });
});
