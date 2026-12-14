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
import { CHART_SERIES_COLORS, chartToolbox } from "@/components/AiChart/chartTheme";

// The test DOM has no canvas — stub the echarts.init pipeline so the onMounted block
// can run without exercising a real renderer. We capture the last setOption
// payload to assert chart wiring (series names, legend, xAxis values).
const setOption = vi.fn();
const resize = vi.fn();
const on = vi.fn();

vi.mock("echarts/core", () => ({
    init: vi.fn(() => ({
        setOption,
        resize,
        on
    })),
    use: vi.fn()
}));

vi.mock("echarts/charts", () => ({
    BarChart: {},
    LineChart: {}
}));

vi.mock("echarts/components", () => ({
    DataZoomComponent: {},
    GridComponent: {},
    LegendComponent: {},
    TitleComponent: {},
    ToolboxComponent: {},
    TooltipComponent: {}
}));

vi.mock("echarts/renderers", () => ({ CanvasRenderer: {} }));

// `useResizeObserver` would register a real ResizeObserver callback that we
// don't need; the debounced resize call is also irrelevant for coverage.
vi.mock("@vueuse/core", () => ({
    useResizeObserver: vi.fn(),
    useDebounceFn: (fn: unknown) => fn
}));

const DATA = {
    name: "age",
    results: [
        {
            trustId: "t1",
            trustName: "Trust One",
            data: [
                {
                    value: "<50",
                    count: 7
                },
                {
                    value: "50-70",
                    count: 12
                }
            ]
        },
        {
            trustId: "t2",
            trustName: "Trust Two",
            data: [{
                value: "<50",
                count: 3
            }]
        }
    ]
};

function mountChart(options: { withTrustStore?: boolean; data?: typeof DATA } = {}) {
    const { withTrustStore = true, data = DATA } = options;

    return mount(AiCohortChart, {
        props: { data },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: withTrustStore
                    ? {
                        trust: {
                            trusts: [{
                                id: "t1",
                                name: "Trust One",
                                code: "T1"
                            }]
                        }
                    }
                    : {}
            })]
        }
    });
}

// Mounts the chart and returns the first option object pushed to echarts.
async function firstOption(options?: Parameters<typeof mountChart>[0]) {
    mountChart(options);
    await nextTick();
    await flushPromises();

    return setOption.mock.calls[0][0];
}

describe("AiCohortChart", () => {
    beforeEach(() => {
        setOption.mockReset();
        resize.mockReset();
        on.mockReset();
    });

    it("mounts and feeds option to echarts.init", async () => {
        const wrapper = mountChart();
        await nextTick();
        await flushPromises();

        expect(wrapper.exists()).toBe(true);
        expect(setOption).toHaveBeenCalled();
    });

    it("overlays the legend and toolbox inside the plot like the metrics chart", async () => {
        const opts = await firstOption();
        // The grid takes the full width; only the title keeps a band above it.
        expect(opts.grid.right).toBeLessThanOrEqual(24);
        // Toolbox floats inside the plot below the title band; the legend floats
        // vertically centred on the right edge with a translucent backing.
        expect(opts.toolbox.right).toBe(12);
        expect(opts.toolbox.top).toBe(36);
        expect(opts.legend.right).toBe(12);
        expect(opts.legend.top).toBe("middle");
        expect(opts.legend.orient).toBe("vertical");
        expect(opts.legend.backgroundColor).toBeTruthy();
    });

    it("titles the chart above the plot only, not again under the x axis", async () => {
        const opts = await firstOption();
        expect(opts.title.text).toBeTruthy();
        // The title must not repeat as the x-axis name below the plot.
        expect(opts.xAxis.name).toBeUndefined();
    });

    it("ships no persistent zoom UI, only the on-demand toolbox box-zoom", async () => {
        const opts = await firstOption();
        // No dataZoom components: no slider bar under the plot. Zoom lives behind
        // the toolbox magnifier instead, matching the training metrics chart.
        expect(opts.dataZoom).toBeUndefined();
        expect(opts.toolbox.feature.dataZoom.show).toBe(true);
        expect(opts.toolbox.feature.dataZoom.filterMode).toBe("none");
    });

    it("emits a series per trust and uses the trust code as the legend label when available", async () => {
        const opts = await firstOption();
        expect(opts.series).toHaveLength(2);
        // Trust One has a code in the trust store → label should be the code.
        expect(opts.series[0].name).toBe("T1");
        // Trust Two has no entry in the trust store → fall back to trustName.
        expect(opts.series[1].name).toBe("Trust Two");
        expect(opts.legend.data).toEqual(["T1", "Trust Two"]);
    });

    it("falls back to trustName when the trust store is empty", async () => {
        const opts = await firstOption({ withTrustStore: false });
        expect(opts.series[0].name).toBe("Trust One");
    });

    it("builds the xAxis from the unique sorted union of result values", async () => {
        const opts = await firstOption();
        expect(opts.xAxis.data).toEqual(["<50", "50-70"]);
    });

    it("orders numeric categories by number, so 20-29 comes before 100-109", async () => {
        const buckets = ["110-119", "20-29", "100-109", "10-19"];
        const opts = await firstOption({
            data: {
                name: "Age Distribution",
                results: [{
                    trustId: "t1",
                    trustName: "Trust One",
                    data: buckets.map(value => ({
                        value,
                        count: 1
                    }))
                }]
            }
        });
        const ordered = ["10-19", "20-29", "100-109", "110-119"];
        expect(opts.xAxis.data).toEqual(ordered);
        expect(opts.series[0].data.map(([value]: [string, number]) => value)).toEqual(ordered);
    });

    it("keeps short categories on a vertical bar chart", async () => {
        const opts = await firstOption();
        expect(opts.xAxis.type).toBe("category");
        expect(opts.yAxis.type).toBe("value");
        expect(opts.series[0].data).toEqual([["<50", 7], ["50-70", 12]]);
    });

    it("lays long category names out as horizontal bars, every one named and in order", async () => {
        const categories = ["Disorder of respiratory system", "Asthma-free", "Disorder of cardiovascular system"];
        const opts = await firstOption({
            data: {
                name: "Condition Distribution",
                results: [{
                    trustId: "t1",
                    trustName: "Trust One",
                    data: categories.map((value, index) => ({
                        value,
                        count: 10 + index
                    }))
                }]
            }
        });
        const ordered = ["Asthma-free", "Disorder of cardiovascular system", "Disorder of respiratory system"];
        expect(opts.xAxis.type).toBe("value");
        expect(opts.yAxis.type).toBe("category");
        expect(opts.yAxis.data).toEqual(ordered);
        // First category at the top, and no label hidden for overlapping its neighbour.
        expect(opts.yAxis.inverse).toBe(true);
        expect(opts.yAxis.axisLabel.interval).toBe(0);
        // Each point is (count, category) on a horizontal bar.
        expect(opts.series[0].data).toEqual([[10 + 1, ordered[0]], [10 + 2, ordered[1]], [10, ordered[2]]]);
    });

    it("keeps the user's line-plot toggle across option re-pushes", async () => {
        const wrapper = mountChart();
        await nextTick();
        await flushPromises();

        const magicTypeHandler = on.mock.calls.find(([event]) => event === "magictypechanged")?.[1];
        expect(magicTypeHandler).toBeDefined();
        magicTypeHandler({ currentType: "line" });

        // A data update re-pushes the full options — the user's toggle must survive.
        await wrapper.setProps({
            data: {
                ...DATA,
                results: [...DATA.results]
            }
        });
        await flushPromises();

        const opts = setOption.mock.calls.at(-1)![0];
        expect(opts.series.every((s: { type: string }) => s.type === "line")).toBe(true);
    });

    it("themes series and chrome from the shared chart theme", async () => {
        const opts = await firstOption();
        expect(opts.color).toEqual([...CHART_SERIES_COLORS.light]);
        // The shared toolbox theme applies as-is; this chart adds its own
        // on-demand box-zoom feature on top (covered by the zoom test above).
        expect(opts.toolbox).toMatchObject(chartToolbox(false));

        // Chart chrome comes from the design tokens: these off-token fills/inks must not appear.
        const flattened = JSON.stringify(opts);
        for (const offTokenHex of ["#111827", "#282A36", "#4A5462"]) {
            expect(flattened).not.toContain(offTokenHex);
        }
    });
});
