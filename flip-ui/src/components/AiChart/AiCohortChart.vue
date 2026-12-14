<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

<template>
    <div ref="containerRef" class="flex w-full h-full">
        <div ref="chart" class="flex flex-grow w-full" />
    </div>
</template>

<script lang="ts" setup>
import { useDebounceFn, useResizeObserver } from "@vueuse/core";
import { BarChart, BarSeriesOption, LineChart, LineSeriesOption } from "echarts/charts";
import { DataZoomComponent,
    DataZoomComponentOption,
    GridComponent,
    GridComponentOption,
    LegendComponent,
    TitleComponent,
    TitleComponentOption,
    ToolboxComponent,
    ToolboxComponentOption,
    TooltipComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { computed, ComputedRef, onMounted, ref, watch } from "vue";

import { CHART_SERIES_COLORS, chartChrome, chartToolbox } from "@/components/AiChart/chartTheme";
import { IResults } from "@/services/cohort-query-service";
import { useSiteSettings } from "@/store/siteSettingsStore";
import { useTrustStore } from "@/store/trusts";
import { capatilizeString } from "@/utils/helpers";

interface IAiCohortChartProps {
    data: IResults;
}

const props = defineProps<IAiCohortChartProps>();

const siteSettings = useSiteSettings();
const trustStore = useTrustStore();

// Prefer the trust's short code (e.g. "GSTT") in legend/series labels so the
// chart legend stays compact; fall back to the name from the cohort result if
// the trust store hasn't loaded yet or the trust has no code set.
const trustLabel = (trustId: string, trustName: string): string => {
    const trust = trustStore.trusts.find(t => t.id === trustId);

    return trust?.code || trustName;
};

// A category label longer than this turns the chart's bars horizontal (see ``horizontal`` below).
const LONG_CATEGORY_LABEL = 14;

// Natural sort: age bands run 10-19, 20-29, …, 100-109 rather than 10-19, 100-109, 20-29.
const naturalOrder = new Intl.Collator(undefined, { numeric: true });
const byCategory = (a: unknown, b: unknown): number => naturalOrder.compare(String(a), String(b));

const containerRef = ref<HTMLDivElement | HTMLCanvasElement>();

// The toolbox magicType toggle only flips echarts' internal state; option
// re-pushes (data updates, theme switch, resize) would revert it unless the
// user's choice is replayed into the rebuilt series.
const seriesType = ref<"bar" | "line">("bar");

type ECOption = echarts.ComposeOption<
BarSeriesOption
| LineSeriesOption
| TitleComponentOption
| GridComponentOption
| ToolboxComponentOption
| DataZoomComponentOption
>;

onMounted(() => {

    if (containerRef.value) {

        echarts.use([
            DataZoomComponent,
            TitleComponent,
            GridComponent,
            LegendComponent,
            BarChart,
            CanvasRenderer,
            ToolboxComponent,
            TooltipComponent,
            LineChart
        ]);

        const xAxisData = props.data.results.map(trust => {
            return trust.data.map(dataPoint => {
                return dataPoint.value;
            });
        }).flat();

        const xAxisValues = [...new Set(xAxisData)].sort(byCategory);

        // Concept names (conditions, ethnic groups, body sites, modalities) are too long to sit side by side under
        // vertical bars: echarts then hides every label that would overlap, leaving most bars unnamed. Such a chart
        // lays its bars out horizontally, one named row per category, read top to bottom in the same order.
        const horizontal = xAxisValues.some(value => String(value).length > LONG_CATEGORY_LABEL);

        const chart = echarts.init(containerRef.value);

        chart.on("magictypechanged", (event) => {
            seriesType.value = (event as { currentType: "bar" | "line" }).currentType;
        });

        const chartTitle = capatilizeString(props.data.name);

        const chartOptions: ComputedRef<ECOption> = computed(() => {
            const darkMode = siteSettings.getSettings.darkMode;
            const chrome = chartChrome(darkMode);

            const categoryAxis = {
                type: "category" as const,
                // Top to bottom when horizontal, so the order still reads first to last.
                inverse: horizontal,
                minorTick: {
                    show: true,
                    lineStyle: { color: chrome.axisLine }
                },
                // No axis name — it repeated the chart title under the plot.
                data: xAxisValues,
                axisLabel: {
                    fontWeight: 700,
                    fontFamily: "Inter",
                    color: chrome.axisLabel,
                    // Every row named; a name too long for the side column is cut short (the tooltip has it whole).
                    ...(horizontal ? {
                        interval: 0,
                        width: 180,
                        overflow: "truncate" as const
                    } : {})
                },
                axisTick: {
                    show: true,
                    inside: true,
                    lineStyle: { color: chrome.axisLine }
                },
                axisLine: { lineStyle: { color: chrome.axisLine } },
                minorSplitLine: {
                    show: false,
                    lineStyle: { color: chrome.gridLine }
                },
                splitLine: { lineStyle: { color: chrome.gridLine } }
            };

            const valueAxis = {
                type: "value" as const,
                minorTick: {
                    show: true,
                    lineStyle: { color: chrome.axisLine }
                },
                axisTick: {
                    show: true,
                    inside: true,
                    lineStyle: { color: chrome.axisLine }
                },
                axisLabel: {
                    show: true,
                    fontWeight: 900,
                    fontFamily: "Inter",
                    color: chrome.axisLabel
                },
                axisLine: {
                    show: false,
                    lineStyle: {
                        color: chrome.axisLine,
                        width: 1,
                        type: "solid" as const
                    }
                },
                show: true,
                splitLine: { lineStyle: { color: chrome.gridLine } },
                minorSplitLine: { show: false }
            };

            return {
                color: [...CHART_SERIES_COLORS[darkMode ? "dark" : "light"]],
                colorBy: "series",
                darkMode,
                backgroundColor: chrome.background,
                title: {
                    text: chartTitle,
                    textStyle: {
                        fontSize: 16,
                        fontWeight: 700,
                        fontFamily: "Inter",
                        color: chrome.ink
                    }
                },
                textStyle: {
                    fontFamily: "Inter",
                    fontWeight: 700
                },
                calculable: true,
                // No standing dataZoom slider — zoom is on-demand via the toolbox
                // magnifier below, matching the training metrics chart.
                toolbox: {
                    ...chartToolbox(darkMode),
                    // Floats inside the plot below the title band (metrics-chart idiom).
                    top: 36,
                    right: 12
                },
                grid: {
                    left: "5%",
                    // Full-width plot — the legend and toolbox overlay the grid
                    // instead of reserving header rows or a side column.
                    right: 24,
                    // Clears only the title band; a horizontal chart's first row would sit under the title.
                    top: horizontal ? 44 : 32,
                    // Room for the tick labels only: there is no zoom slider or x-axis
                    // name below the plot.
                    bottom: 24,
                    containLabel: true
                },
                tooltip: {
                    trigger: "axis",
                    axisPointer: {
                        type: "cross",
                        snap: true,
                        crossStyle: { color: "#888" }
                    }
                },
                legend: {
                    data: props.data.results.map(d => trustLabel(d.trustId, d.trustName)),
                    orient: "vertical",
                    // Floats inside the plot, vertically centred on the right edge; the
                    // translucent card backing keeps it legible where bars pass beneath.
                    right: 12,
                    top: "middle",
                    align: "left",
                    itemGap: 10,
                    padding: 8,
                    backgroundColor: darkMode ? "rgba(14, 11, 19, 0.78)" : "rgba(255, 255, 255, 0.82)",
                    borderColor: chrome.gridLine,
                    borderWidth: 1,
                    borderRadius: 6,
                    textStyle: { color: chrome.ink }
                },
                xAxis: horizontal ? valueAxis : categoryAxis,
                yAxis: horizontal ? categoryAxis : valueAxis,
                series:
                    props.data.results.map(element => {
                        return {
                            name: trustLabel(element.trustId, element.trustName),
                            type: seriesType.value,
                            data: [...element.data].sort((a, b) => byCategory(a.value, b.value))
                                .map(data => {

                                    return horizontal ? [data.count, data.value] : [data.value, data.count];
                                }),
                            showBackground: true,
                            // Rounded at the bar's free end.
                            itemStyle: { borderRadius: horizontal ? [0, 5, 5, 0] : [5, 5, 0, 0] }
                        };
                    })
            };
        });

        chart.setOption(chartOptions.value);

        useResizeObserver(containerRef,
            useDebounceFn(() => {
                chart.resize();
                chart.setOption(chartOptions.value, false);
            }, 1_000)
        );

        watch(siteSettings.getSettings, () => {
            chart.setOption(chartOptions.value);
        });

        watch(() => props.data, () => {
            chart.setOption(chartOptions.value);
        });
    }
});

</script>
