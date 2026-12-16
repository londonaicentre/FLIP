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
import { describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import AiCohortChart from "@/components/AiChart/AiCohortChart.vue";
import { chartToolbox, COHORT_TRUST_COLORS, OTHER_TRUSTS_COLOR } from "@/components/AiChart/chartTheme";
import { ICohortTrust } from "@/components/AiChart/cohortTrusts";
import { IResults } from "@/services/cohort-query-service";

// The test DOM has no canvas — stub the echarts.init pipeline so the onMounted block
// can run without exercising a real renderer. We capture every setOption payload and
// dispatched action to assert the chart wiring.
const setOption = vi.fn();
const resize = vi.fn();
const on = vi.fn();
const dispatchAction = vi.fn();
const dispose = vi.fn();

vi.mock("echarts/core", () => ({
    init: vi.fn(() => ({
        setOption,
        resize,
        on,
        dispatchAction,
        dispose,
        isDisposed: () => false
    })),
    use: vi.fn()
}));

vi.mock("echarts/charts", () => ({ BarChart: {} }));

vi.mock("echarts/components", () => ({
    AriaComponent: {},
    GridComponent: {},
    TitleComponent: {},
    ToolboxComponent: {},
    TooltipComponent: {}
}));

vi.mock("echarts/renderers", () => ({ CanvasRenderer: {} }));

// `useResizeObserver` would register a real ResizeObserver callback that we don't need.
vi.mock("@vueuse/core", () => ({
    useResizeObserver: vi.fn(),
    useDebounceFn: (fn: unknown) => fn
}));

const trust = (id: string, slot: number | null, total = 10): ICohortTrust => ({
    id,
    code: id.toUpperCase(),
    name: `Trust ${id}`,
    total,
    slot
});

const TRUSTS = [trust("t1", 0, 30), trust("t2", 1, 20), trust("t3", 2, 10)];

const DATA: IResults = {
    name: "Sex Distribution",
    results: [
        {
            trustId: "t1",
            trustName: "Trust t1",
            data: [{
                value: "M",
                count: 12
            }, {
                value: "F",
                count: 18
            }]
        },
        {
            trustId: "t2",
            trustName: "Trust t2",
            data: [{
                value: "M",
                count: 11
            }, {
                value: "F",
                count: 9
            }]
        },
        {
            trustId: "t3",
            trustName: "Trust t3",
            data: [{
                value: "F",
                count: 10
            }]
        }
    ]
};

interface IMountOptions {
    data?: IResults;
    trusts?: ICohortTrust[];
    included?: string[];
    active?: string | null;
    darkMode?: boolean;
}

function mountChart(options: IMountOptions = {}) {
    const {
        data = DATA,
        trusts = TRUSTS,
        included = trusts.map(t => t.id),
        active = null,
        darkMode = false
    } = options;

    return mount(AiCohortChart, {
        props: {
            data,
            trusts,
            included,
            active
        },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: { siteSettings: { darkMode } }
            })]
        }
    });
}

async function lastOption(options?: IMountOptions) {
    const wrapper = mountChart(options);
    await nextTick();
    await flushPromises();

    return {
        wrapper,
        opts: setOption.mock.calls.at(-1)![0]
    };
}

const handler = (event: string) => on.mock.calls.find(([name]) => name === event)?.[1];

describe("AiCohortChart", () => {
    beforeEach(() => {
        setOption.mockReset();
        resize.mockReset();
        on.mockReset();
        dispatchAction.mockReset();
        dispose.mockReset();
    });

    it("stacks one bar series per trust, largest first, each in its own colour and named by its code", async () => {
        const { opts } = await lastOption();

        expect(opts.series.map((s: { id: string }) => s.id)).toEqual(["t1", "t2", "t3"]);
        expect(opts.series.map((s: { name: string }) => s.name)).toEqual(["T1", "T2", "T3"]);
        expect(opts.series.every((s: { type: string; stack: string }) => s.type === "bar" && s.stack === "total"))
            .toBe(true);
        expect(opts.series.map((s: { itemStyle: { color: string } }) => s.itemStyle.color))
            .toEqual(COHORT_TRUST_COLORS.light.slice(0, 3));
    });

    it("separates the segments of a bar by a gap in the surface colour", async () => {
        const { opts } = await lastOption();

        expect(opts.series[0].itemStyle).toMatchObject({
            borderColor: "#FFFFFF",
            borderWidth: 1
        });
    });

    it("plots each trust's count for every category, 0 where the trust has none", async () => {
        const { opts } = await lastOption();

        // Named categories run largest first: F (37) before M (23).
        expect(opts.xAxis.data).toEqual(["F", "M"]);
        const values = (s: { data: { value: number }[] }) => s.data.map(point => point.value);
        expect(values(opts.series[0])).toEqual([18, 12]);
        expect(values(opts.series[2])).toEqual([10, 0]);
    });

    it("rounds only the top segment of each bar", async () => {
        const { opts } = await lastOption();
        const radius = (s: number, c: number) => opts.series[s].data[c].itemStyle.borderRadius;

        // F: t3 is on top. M: t3 has none, so t2 is.
        expect(radius(2, 0)).toEqual([4, 4, 0, 0]);
        expect(radius(1, 0)).toBeUndefined();
        expect(radius(1, 1)).toEqual([4, 4, 0, 0]);
        expect(radius(0, 1)).toBeUndefined();
    });

    it("leaves an unticked trust out and keeps every other trust's colour", async () => {
        const { opts } = await lastOption({ included: ["t1", "t3"] });

        expect(opts.series.map((s: { id: string }) => s.id)).toEqual(["t1", "t3"]);
        // t3 keeps slot 3's colour: colour follows the trust, never its rank among those included.
        expect(opts.series[1].itemStyle.color).toBe(COHORT_TRUST_COLORS.light[2]);
    });

    it("replaces the series on every push, so an unticked trust's series goes", async () => {
        const { wrapper } = await lastOption();
        await wrapper.setProps({ included: ["t1"] });
        await flushPromises();

        const [opts, settings] = setOption.mock.calls.at(-1)!;
        expect(opts.series).toHaveLength(1);
        expect(settings).toEqual({ replaceMerge: ["series"] });
    });

    it("draws every trust past the eighth in one grey Other trusts segment", async () => {
        const many = Array.from({ length: 10 }, (_, k) => trust(`t${k}`, k < 8 ? k : null, 100 - k));
        const { opts } = await lastOption({
            trusts: many,
            data: {
                name: "Sex Distribution",
                results: many.map(t => ({
                    trustId: t.id,
                    trustName: t.name,
                    data: [{
                        value: "F",
                        count: 5
                    }]
                }))
            }
        });

        expect(opts.series).toHaveLength(9);
        const other = opts.series.at(-1);
        expect(other.id).toBe("other-trusts");
        expect(other.itemStyle.color).toBe(OTHER_TRUSTS_COLOR.light);
        expect(other.data[0].value).toBe(10);
    });

    it("draws a lone trust past the eighth as its own segment, named, in the neutral colour", async () => {
        const many = Array.from({ length: 10 }, (_, k) => trust(`t${k}`, k < 8 ? k : null, 100 - k));
        const { wrapper, opts } = await lastOption({
            trusts: many,
            included: ["t9"],
            data: {
                name: "Sex Distribution",
                results: many.map(t => ({
                    trustId: t.id,
                    trustName: t.name,
                    data: [{
                        value: "F",
                        count: 5
                    }]
                }))
            }
        });

        expect(opts.series).toHaveLength(1);
        expect(opts.series[0].id).toBe("t9");
        expect(opts.series[0].name).toBe("T9");
        expect(opts.series[0].itemStyle.color).toBe(OTHER_TRUSTS_COLOR.light);
        expect(opts.tooltip.formatter({
            seriesId: "t9",
            dataIndex: 0
        })).toContain("Trust t9");

        handler("mouseover")({ seriesId: "t9" });
        expect(wrapper.emitted("hover")).toEqual([["t9"]]);
    });

    it("orders numbered categories by number, so 20-29 comes before 100-109", async () => {
        const buckets = ["110-119", "20-29", "100-109", "10-19"];
        const { opts } = await lastOption({
            data: {
                name: "Age Distribution",
                results: [{
                    trustId: "t1",
                    trustName: "Trust t1",
                    data: buckets.map((value, k) => ({
                        value,
                        count: k + 1
                    }))
                }]
            }
        });

        expect(opts.xAxis.data).toEqual(["10-19", "20-29", "100-109", "110-119"]);
    });

    it("keeps short category labels level", async () => {
        const { opts } = await lastOption();

        expect(opts.xAxis.axisLabel.rotate).toBeUndefined();
        expect(opts.xAxis.axisLabel.interval).toBeUndefined();
    });

    it("slants long category labels so every bar keeps one, and keeps the tooltip inside the chart", async () => {
        const { opts } = await lastOption({
            data: {
                name: "Condition Distribution",
                results: [{
                    trustId: "t1",
                    trustName: "Trust t1",
                    data: ["Disorder of respiratory system", "Neoplastic disease"].map(value => ({
                        value,
                        count: 10
                    }))
                }]
            }
        });

        expect(opts.xAxis.axisLabel).toMatchObject({
            interval: 0,
            rotate: 30,
            overflow: "truncate"
        });
        expect(opts.tooltip.trigger).toBe("item");
        expect(opts.tooltip.confine).toBe(true);
    });

    it("names the category, the trust and its count, and the trust's share of the bar in the tooltip", async () => {
        const { opts } = await lastOption();
        const html: string = opts.tooltip.formatter({
            seriesId: "t2",
            dataIndex: 0
        });

        expect(html).toContain(">F<");
        expect(html).toContain("Trust t2");
        expect(html).toContain(">9<");
        // 9 of t2's 20 in this chart; 9 of the bar's 37.
        expect(html).toContain("45%");
        expect(html).toContain("24%");
        expect(html).toContain(">37<");
    });

    it("leaves out the trust's share of an overlapping chart, whose counts add up to more than its patients", async () => {
        const { opts } = await lastOption({
            data: {
                ...DATA,
                name: "Condition Distribution"
            }
        });
        const html: string = opts.tooltip.formatter({
            seriesId: "t2",
            dataIndex: 0
        });

        expect(html).not.toContain("in this chart");
        expect(html).toContain("Share of this bar");
    });

    it("disposes of its echarts instance when it goes", async () => {
        const { wrapper } = await lastOption();

        wrapper.unmount();

        expect(dispose).toHaveBeenCalledOnce();
    });

    it("escapes a category or trust name before it goes into the tooltip", async () => {
        const { opts } = await lastOption({
            trusts: [{
                ...trust("t1", 0),
                name: "<img src=x>"
            }],
            data: {
                name: "Sex Distribution",
                results: [{
                    trustId: "t1",
                    trustName: "x",
                    data: [{
                        value: "<b>F</b>",
                        count: 4
                    }]
                }]
            }
        });
        const html: string = opts.tooltip.formatter({
            seriesId: "t1",
            dataIndex: 0
        });

        expect(html).not.toContain("<img");
        expect(html).not.toContain("<b>F");
        expect(html).toContain("&lt;img src=x&gt;");
    });

    it("tells the page which trust is under the pointer, and none for the Other trusts segment", async () => {
        const { wrapper } = await lastOption();

        handler("mouseover")({ seriesId: "t2" });
        handler("mouseover")({ seriesId: "other-trusts" });
        handler("mouseout")({});

        expect(wrapper.emitted("hover")).toEqual([["t2"], [null], [null]]);
        // A click in a chart changes nothing: leaving a trust out is the trust list's to do.
        expect(handler("click")).toBeUndefined();
    });

    it("picks out the active trust by fading the others, and lets go when there is none", async () => {
        const { wrapper } = await lastOption({ active: "t2" });

        expect(dispatchAction).toHaveBeenCalledWith({
            type: "highlight",
            seriesId: "t2"
        });

        dispatchAction.mockClear();
        await wrapper.setProps({ active: null });
        await flushPromises();

        expect(dispatchAction).toHaveBeenCalledWith({ type: "downplay" });
        expect(dispatchAction).not.toHaveBeenCalledWith(expect.objectContaining({ type: "highlight" }));
    });

    it("picks out nothing for an unticked trust", async () => {
        await lastOption({
            active: "t3",
            included: ["t1", "t2"]
        });

        expect(dispatchAction).not.toHaveBeenCalledWith(expect.objectContaining({ type: "highlight" }));
    });

    it("keeps the themed Data View as the chart's table, and no line toggle or zoom", async () => {
        const { opts } = await lastOption();

        expect(opts.toolbox.feature).toEqual({ dataView: chartToolbox(false).feature.dataView });
        expect(opts.aria).toEqual({ enabled: true });
    });

    it("titles the chart above the plot only, with what it plots beneath", async () => {
        const { opts } = await lastOption();

        expect(opts.title.text).toBe("Sex Distribution");
        expect(opts.title.subtext).toBe("Patients by trust");
        expect(opts.xAxis.name).toBeUndefined();
    });

    it("uses the dark palette and surface in dark mode", async () => {
        const { opts } = await lastOption({ darkMode: true });

        expect(opts.darkMode).toBe(true);
        expect(opts.series[0].itemStyle).toMatchObject({
            color: COHORT_TRUST_COLORS.dark[0],
            borderColor: "#141417"
        });
    });
});
