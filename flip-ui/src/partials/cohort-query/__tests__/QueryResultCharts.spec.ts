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
import { vi } from "vitest";
import { defineComponent, nextTick, PropType } from "vue";

import { ICohortTrust } from "@/components/AiChart/cohortTrusts";
import QueryResultCharts from "@/partials/cohort-query/QueryResultCharts.vue";
import { useProjectStore } from "@/store/project";

const swrvMock = vi.hoisted(() => ({
    value: null as unknown,
    key: undefined as string | undefined,
    // The data ref the component holds, so a test can land new results.
    data: undefined as { value: unknown } | undefined
}));

vi.mock("swrv", async () => {
    const { ref } = await import("vue");

    return {
        default: (key: () => string) => {
            swrvMock.key = key();
            swrvMock.data = ref(swrvMock.value);

            return { data: swrvMock.data };
        }
    };
});

const RESULTS_WITH_PLOTS = {
    recordCount: 42,
    trustRecordCounts: {
        t1: 12,
        t2: 30
    },
    trustsResults: [
        {
            name: "Age Distribution",
            results: [
                {
                    trustId: "t1",
                    trustName: "T1",
                    data: [{
                        value: "<50",
                        count: 7
                    }]
                },
                {
                    trustId: "t2",
                    trustName: "Trust Two",
                    data: [{
                        value: "<50",
                        count: 30
                    }]
                }
            ]
        }
    ]
};

// Stands in for the echarts chart, keeping its props and events.
const AiChartStub = defineComponent({
    name: "AiChart",
    props: {
        data: {
            type: Object,
            required: true
        },
        trusts: {
            type: Array as PropType<ICohortTrust[]>,
            required: true
        },
        included: {
            type: Array as PropType<string[]>,
            required: true
        },
        active: {
            type: String,
            default: null
        }
    },
    emits: ["hover"],
    template: "<div data-test='ai-chart' />"
});

const stubs = {
    AiCard: { template: "<div data-test='ai-card'><slot /></div>" },
    AiChart: AiChartStub,
    AiLoader: { template: "<div data-test='ai-loader' />" },
    Transition: { template: "<div><slot /></div>" }
};

function mountCharts(options: {
    submitting?: boolean;
    data?: unknown;
    project?: object;
    trusts?: object[];
} = {}) {
    const {
        submitting = false,
        data = null,
        trusts = [],
        project = {
            id: "p-1",
            status: "UNSTAGED",
            query: { id: "q-1" }
        }
    } = options;
    swrvMock.value = data;

    return mount(QueryResultCharts, {
        props: { submitting },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: {
                    project: { project },
                    trust: { trusts }
                }
            })],
            stubs
        }
    });
}

describe("QueryResultCharts", () => {
    beforeEach(() => {
        swrvMock.value = null;
    });

    test("renders without errors", () => {
        const wrapper = mountCharts();
        expect(wrapper.exists()).toBe(true);
    });

    test("shows the loader while results are absent", () => {
        const wrapper = mountCharts();
        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(true);
    });

    test("shows the loader instead of stale plots while submitting", async () => {
        const wrapper = mountCharts({
            data: RESULTS_WITH_PLOTS,
            submitting: true
        });
        await nextTick();
        await flushPromises();

        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(true);
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(false);
    });

    test("shows the plots once results land and submitting is false", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await nextTick();
        await flushPromises();

        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(false);
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(true);
    });

    test("gives each chart a fixed height, with no card of its own", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await nextTick();
        await flushPromises();

        const card = wrapper.find("[data-test='chart-card']");
        expect(card.classes()).toContain("h-[340px]");
        expect(card.classes()).not.toContain("border");
        expect(card.classes()).not.toContain("aspect-[4/3]");
    });

    test("lays plots out in an auto-fill grid rather than a fixed column count", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await nextTick();
        await flushPromises();

        // columns-1 lg:columns-2 capped wide screens at two plots and filled
        // column-first; the grid adds columns as width allows, filling row-first.
        const grid = wrapper.find("[data-test='chart-grid']");
        expect(grid.classes()).toContain("grid");
        expect(grid.classes()).toContain("grid-cols-[repeat(auto-fill,minmax(min(100%,420px),1fr))]");
        expect(grid.classes()).not.toContain("lg:columns-2");
    });

    test("polls the results of the project's current query, and nothing while it has none", () => {
        mountCharts();
        expect(swrvMock.key).toBe("/cohort/q-1");

        mountCharts({
            project: {
                id: "p-1",
                status: "UNSTAGED"
            }
        });
        expect(swrvMock.key).toBe("");
    });

    test("says so when the query returned too few records to plot", async () => {
        const wrapper = mountCharts({
            data: {
                recordCount: 0,
                trustsResults: []
            }
        });
        await flushPromises();

        expect(wrapper.find("[data-test='no-results-message']").text()).toContain("did not return enough records");
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(false);
    });

    test("says no trust could run the query when every trust failed (#1699)", async () => {
        const wrapper = mountCharts({
            data: {
                recordCount: 0,
                trustsResults: [],
                trustFailed: ["t1", "t2"]
            }
        });
        await flushPromises();

        const message = wrapper.find("[data-test='no-results-message']");
        expect(message.find("[data-test='trusts-failed-message']").exists()).toBe(true);
        expect(message.text()).toContain("no trust could run the query");
        expect(message.text()).not.toContain("did not return enough records");
    });

    test("keeps the loader while other queried trusts are still running beside a failed one (#2365)", async () => {
        const wrapper = mountCharts({
            data: {
                recordCount: 0,
                trustsResults: [],
                trustRecordCounts: {},
                trustErrors: {},
                trustFailed: ["t1"]
            },
            project: {
                id: "p-1",
                status: "UNSTAGED",
                query: {
                    id: "q-1",
                    queriedTrustIds: ["t1", "t2", "t3"]
                }
            }
        });
        await flushPromises();

        // The loader stays, with the failures beside it: an offline trust would otherwise leave a bare loader.
        const waiting = wrapper.find("[data-test='waiting-for-trusts-message']");
        expect(waiting.find("[data-test='ai-loader']").exists()).toBe(true);
        expect(waiting.text()).toContain("1 of 3 trusts could not run the query");
        expect(wrapper.find("[data-test='trusts-failed-message']").exists()).toBe(false);
        expect(wrapper.find("[data-test='no-results-message']").exists()).toBe(false);
    });

    test("says no trust could run the query once every queried trust has failed (#2365)", async () => {
        const wrapper = mountCharts({
            data: {
                recordCount: 0,
                trustsResults: [],
                trustRecordCounts: {},
                trustErrors: {},
                trustFailed: ["t1", "t2", "t3"]
            },
            project: {
                id: "p-1",
                status: "UNSTAGED",
                query: {
                    id: "q-1",
                    queriedTrustIds: ["t1", "t2", "t3"]
                }
            }
        });
        await flushPromises();

        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(false);
        expect(wrapper.find("[data-test='trusts-failed-message']").exists()).toBe(true);
    });

    test("keeps the record-count message when a trust answered beside a failed one (#1699)", async () => {
        const wrapper = mountCharts({
            data: {
                recordCount: 0,
                trustsResults: [],
                trustRecordCounts: { t1: 0 },
                trustFailed: ["t2"]
            }
        });
        await flushPromises();

        expect(wrapper.find("[data-test='no-results-message']").text()).toContain("did not return enough records");
    });

    test("does not blame the record count when results with records carry no series", async () => {
        // Results stored before the charts were limited to the age, sex and modality
        // distributions can come back with records and nothing to plot.
        const wrapper = mountCharts({
            data: {
                recordCount: 946,
                trustsResults: [],
                trustRecordCounts: { t1: 946 }
            }
        });
        await flushPromises();

        const message = wrapper.find("[data-test='no-results-message']");
        expect(message.text()).toContain("No charts are available for these results");
        expect(message.text()).not.toContain("did not return enough records");
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(false);
    });

    test("drops the plots for the loader when the query is re-run under a new id", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(true);

        useProjectStore().project!.query!.id = "q-2";
        await flushPromises();

        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(true);
        expect(wrapper.find("[data-test='ai-chart']").exists()).toBe(false);
    });

    test("frames the trusts above every chart as one flat panel, not shadowed cards", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        const panel = wrapper.find("[data-test='cohort-results']");
        expect(panel.classes()).toContain("border");
        expect(panel.classes()).toContain("rounded-xl");
        expect(panel.classes()).not.toContain("shadow");
        // The trusts come first, above the charts, rather than in a column beside them.
        expect(panel.classes()).toContain("flex-col");
        const parts = panel.element.children;
        expect(parts[0].getAttribute("data-test")).toBe("cohort-trust-list");
        expect(parts[1].getAttribute("data-test")).toBe("chart-grid");
        expect(wrapper.find("[data-test='chart-mode']").exists()).toBe(false);
    });

    test("gives every chart the trusts largest first, all included", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        const chart = wrapper.findComponent(AiChartStub);
        expect(chart.props("trusts").map(t => t.id)).toEqual(["t2", "t1"]);
        expect(chart.props("included")).toEqual(["t2", "t1"]);
        expect(chart.props("active")).toBeNull();
        expect(wrapper.find("[data-test='trusts-included']").text()).toBe("2 of 2 shown");
    });

    test("draws the charts in reading order, the patients before their studies, whatever order they came in", async () => {
        const chart = (name: string) => ({
            name,
            results: [{
                trustId: "t1",
                trustName: "T1",
                data: [{
                    value: "x",
                    count: 10
                }]
            }]
        });
        const names = ["Body Site Distribution", "Age Distribution", "Some New Distribution", "Sex Distribution",
            "Condition Distribution", "Ethnicity Distribution", "Modality Distribution"];
        const wrapper = mountCharts({
            data: {
                ...RESULTS_WITH_PLOTS,
                trustsResults: names.map(chart)
            }
        });
        await flushPromises();

        expect(wrapper.findAllComponents(AiChartStub).map(c => c.props("data").name)).toEqual([
            "Age Distribution",
            "Sex Distribution",
            "Ethnicity Distribution",
            "Condition Distribution",
            "Modality Distribution",
            "Body Site Distribution",
            "Some New Distribution"
        ]);
    });

    test("names a chart no trust has a group for, instead of drawing it empty", async () => {
        const wrapper = mountCharts({
            data: {
                ...RESULTS_WITH_PLOTS,
                trustsResults: [
                    ...RESULTS_WITH_PLOTS.trustsResults,
                    {
                        name: "Condition Distribution",
                        results: [{
                            trustId: "t1",
                            trustName: "T1",
                            data: []
                        }]
                    }
                ]
            }
        });
        await flushPromises();

        expect(wrapper.findAllComponents(AiChartStub).map(c => c.props("data").name)).toEqual(["Age Distribution"]);
        expect(wrapper.find("[data-test='empty-charts-message']").text()).toContain("condition distribution");
    });

    test("adds no empty-chart note when every chart has something to draw", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        expect(wrapper.find("[data-test='empty-charts-message']").exists()).toBe(false);
    });

    test("takes a trust's short code from the trust store", async () => {
        const wrapper = mountCharts({
            data: RESULTS_WITH_PLOTS,
            trusts: [{
                id: "t2",
                name: "Trust Two",
                code: "TT"
            }]
        });
        await flushPromises();

        expect(wrapper.findComponent(AiChartStub).props("trusts")[0].code).toBe("TT");
    });

    test("takes a trust out of every chart when its chip is clicked, and brings it back on a second click", async () => {
        vi.useFakeTimers();
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();
        const click = async (n: number) => {
            await wrapper.findAll("[data-test='cohort-trust-chip']")[n].trigger("click");
            vi.advanceTimersByTime(250);
            await nextTick();
        };

        await click(0);
        expect(wrapper.findComponent(AiChartStub).props("included")).toEqual(["t1"]);
        expect(wrapper.find("[data-test='trusts-included']").text()).toBe("1 of 2 shown");

        // The last trust stays in.
        await click(1);
        expect(wrapper.findComponent(AiChartStub).props("included")).toEqual(["t1"]);

        await click(0);
        expect(wrapper.findComponent(AiChartStub).props("included")).toEqual(["t2", "t1"]);
        vi.useRealTimers();
    });

    test("shows a trust alone on a double-click, adds others back by clicking, and shows all on a second", async () => {
        vi.useFakeTimers();
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();
        const chips = () => wrapper.findAll("[data-test='cohort-trust-chip']");
        const included = () => wrapper.findComponent(AiChartStub).props("included");

        await chips()[1].trigger("dblclick");
        expect(included()).toEqual(["t1"]);

        await chips()[0].trigger("click");
        vi.advanceTimersByTime(250);
        await nextTick();
        expect(included()).toEqual(["t2", "t1"]);

        await chips()[1].trigger("dblclick");
        await chips()[1].trigger("dblclick");
        expect(included()).toEqual(["t2", "t1"]);
        vi.useRealTimers();
    });

    test("brings every trust back with Show all trusts", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        await wrapper.findAll("[data-test='cohort-trust-chip']")[1].trigger("click", { shiftKey: true });
        expect(wrapper.findComponent(AiChartStub).props("included")).toEqual(["t1"]);
        await wrapper.find("[data-test='show-all-trusts']").trigger("click");
        expect(wrapper.findComponent(AiChartStub).props("included")).toEqual(["t2", "t1"]);
    });

    test("picks out in every chart the trust under the pointer, over a chart or a chip", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        const chart = wrapper.findComponent(AiChartStub);
        chart.vm.$emit("hover", "t2");
        await nextTick();
        expect(chart.props("active")).toBe("t2");
        expect(wrapper.findAll("[data-test='cohort-trust-chip']")[0].classes()).toContain("bg-gray-100");

        chart.vm.$emit("hover", null);
        await nextTick();
        expect(chart.props("active")).toBeNull();

        await wrapper.findAll("[data-test='cohort-trust-chip']")[1].trigger("mouseenter");
        expect(chart.props("active")).toBe("t1");
    });

    test("starts again from every trust when the query is re-run", async () => {
        const wrapper = mountCharts({ data: RESULTS_WITH_PLOTS });
        await flushPromises();

        await wrapper.findAll("[data-test='cohort-trust-chip']")[0].trigger("click", { shiftKey: true });
        await wrapper.findAll("[data-test='cohort-trust-chip']")[1].trigger("mouseenter");

        useProjectStore().project!.query!.id = "q-2";
        await flushPromises();
        swrvMock.data!.value = { ...RESULTS_WITH_PLOTS };
        await flushPromises();

        const chart = wrapper.findComponent(AiChartStub);
        expect(chart.props("included")).toEqual(["t2", "t1"]);
        expect(chart.props("active")).toBeNull();
    });
});
