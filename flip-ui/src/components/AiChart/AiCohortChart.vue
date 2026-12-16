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
import { BarChart, BarSeriesOption } from "echarts/charts";
import { AriaComponent,
    GridComponent,
    GridComponentOption,
    TitleComponent,
    TitleComponentOption,
    ToolboxComponent,
    ToolboxComponentOption,
    TooltipComponent,
    TooltipComponentOption } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import { chartChrome, chartToolbox } from "@/components/AiChart/chartTheme";
import { countOf,
    ICohortSegment,
    ICohortTrust,
    orderCategories,
    OTHER_TRUSTS_ID,
    segmentsFor } from "@/components/AiChart/cohortTrusts";
import { IResults } from "@/services/cohort-query-service";
import { useSiteSettings } from "@/store/siteSettingsStore";
import { chartUnit } from "@/utils/cohort-units";
import { capatilizeString } from "@/utils/helpers";

interface IAiCohortChartProps {
    data: IResults;
    /** Every trust with results, in drawing order, with its colour slot. */
    trusts: ICohortTrust[];
    /** The ids of the trusts still ticked. */
    included: string[];
    /** The trust picked out in every chart, or null. */
    active?: string | null;
}

const props = withDefaults(defineProps<IAiCohortChartProps>(), { active: null });

const emit = defineEmits<{
    /** The trust under the pointer, or null once it leaves the plot. */
    (e: "hover", trustId: string | null): void;
}>();

const siteSettings = useSiteSettings();

// A category label longer than this slants the chart's x-axis labels (see ``slanted`` below).
const LONG_CATEGORY_LABEL = 10;

// Every label shown (interval 0), at an angle, cut short past ``width`` pixels.
const SLANTED_LABEL = {
    interval: 0,
    rotate: 30,
    width: 120,
    overflow: "truncate" as const
};

// The surface the charts sit on: the 1px border around each segment in this colour is the 2px gap between two.
const SURFACE = {
    light: "#FFFFFF",
    dark: "#141417" // dark-surface
};

// A segment under this fraction of the tallest bar (about 3px of a 260px plot) is drawn without a gap.
const THIN_SEGMENT = 0.012;

// The other trusts fade to this while one is picked out.
const FADED = 0.28;

// Charts whose categories overlap: one patient counts in several condition categories, so a trust's counts add up to
// more than its patients, and a category's share of that sum is a share of nothing in particular.
const OVERLAPPING_CHARTS = new Set(["Condition Distribution"]);


const containerRef = ref<HTMLDivElement>();
const width = ref(480);

let instance: echarts.ECharts | undefined;

type ECOption = echarts.ComposeOption<
BarSeriesOption
| TitleComponentOption
| GridComponentOption
| ToolboxComponentOption
| TooltipComponentOption
>;

const escapeHtml = (text: string): string => text.replace(/[&<>"']/g, c => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#39;"
}[c] as string));

const fmt = (n: number): string => n.toLocaleString("en-GB");

const pct = (n: number): string => `${n >= 10 || n === 0 ? Math.round(n) : n.toFixed(1)}%`;

const includedSet = computed(() => new Set(props.included));

const darkMode = computed(() => siteSettings.getSettings.darkMode);

const segments = computed<ICohortSegment[]>(() => segmentsFor(props.trusts, includedSet.value, darkMode.value));

const categories = computed(() => orderCategories(props.data, includedSet.value));

// counts[s][c]: segment s's count for category c.
const counts = computed(() => segments.value.map(segment =>
    categories.value.map(category => countOf(props.data, segment.trustIds, category))));

const barTotals = computed(() => categories.value.map((_, c) =>
    counts.value.reduce((total, row) => total + row[c], 0)));

// Each segment's total over this chart, which its shares are taken of.
const segmentTotals = computed(() => counts.value.map(row => row.reduce((total, n) => total + n, 0)));

// The segment a trust is drawn in: its own, or "Other trusts" for one past the eighth.
const segmentOf = (trustId: string | null): string | null => {
    if (!trustId) return null;
    if (segments.value.some(segment => segment.id === trustId)) return trustId;
    const inOther = segments.value.find(segment => segment.id === OTHER_TRUSTS_ID)?.trustIds.includes(trustId);

    return inOther ? OTHER_TRUSTS_ID : null;
};

const swatch = (color: string): string =>
    `<span style="display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;background:${color}"></span>`;

const row = (label: string, value: string): string =>
    `<div style="display:flex;gap:16px;justify-content:space-between"><span>${label}</span>`
    + `<strong style="font-variant-numeric:tabular-nums">${value}</strong></div>`;

interface ITooltipParams { seriesId?: string; dataIndex: number }

const tooltip = (params: ITooltipParams): string => {
    const c = params.dataIndex;
    const header = `<div style="font-weight:600;margin-bottom:4px">${escapeHtml(categories.value[c] ?? "")}</div>`;
    const all = barTotals.value[c];

    const s = segments.value.findIndex(segment => segment.id === params.seriesId);
    if (s < 0) return header;
    const segment = segments.value[s];
    const n = counts.value[s][c];
    const ofSegment = segmentTotals.value[s] ? n / segmentTotals.value[s] * 100 : 0;

    return header
        + `<div style="display:flex;align-items:center;margin-bottom:2px">${swatch(segment.color)}`
        + `${escapeHtml(segment.name)}<strong style="margin-left:auto;padding-left:16px">${fmt(n)}</strong></div>`
        + (OVERLAPPING_CHARTS.has(props.data.name)
            ? ""
            : row(`Share of ${escapeHtml(segment.code)} in this chart`, pct(ofSegment)))
        + row("Share of this bar", pct(all ? n / all * 100 : 0))
        + row("All included trusts", fmt(all));
};

// Says what one count is: a patient for the patient charts, a study for the imaging ones (FLIP#2582).
const subtitle = computed(() => {
    const unit = chartUnit(props.data.name);

    return unit ? `${capatilizeString(unit)} by trust` : "Count by trust";
});

const chartOptions = computed<ECOption>(() => {
    const dark = darkMode.value;
    const chrome = chartChrome(dark);
    const surface = SURFACE[dark ? "dark" : "light"];
    const n = Math.max(categories.value.length, 1);

    // Concept names (conditions, ethnic groups, body sites) are too long to sit side by side under the bars, and
    // echarts hides every label that would overlap its neighbour. Slanted, every bar keeps its label; one too long
    // for the slant is cut short, and the tooltip names the bar in full.
    const slanted = categories.value.some(value => value.length > LONG_CATEGORY_LABEL);

    // Bars of one width, about half their slot, in every chart.
    const groupWidth = Math.max(width.value - 72, 120) / n;
    const barWidth = Math.round(Math.max(12, Math.min(44, groupWidth * 0.52)));
    const tallest = Math.max(...barTotals.value, 1);

    const series: BarSeriesOption[] = segments.value.map((segment, s) => ({
        id: segment.id,
        name: segment.code,
        type: "bar",
        stack: "total",
        barWidth,
        data: counts.value[s].map((value, c) => ({
            value,
            itemStyle: {
                // Only the top segment of a bar is rounded.
                ...(counts.value.slice(s + 1).every(above => above[c] === 0) ? { borderRadius: [4, 4, 0, 0] } : {}),
                // A segment a few pixels tall would be all gap: it goes without one.
                ...(value / tallest < THIN_SEGMENT ? { borderWidth: 0 } : {})
            }
        })),
        itemStyle: {
            color: segment.color,
            borderColor: surface,
            borderWidth: 1
        },
        // The picked trust keeps its own colour; the others fade.
        emphasis: {
            focus: "series",
            blurScope: "global",
            itemStyle: { color: segment.color }
        },
        blur: { itemStyle: { opacity: FADED } },
        cursor: "default"
    }));

    const toolbox = chartToolbox(dark);

    return {
        darkMode: dark,
        backgroundColor: chrome.background,
        aria: { enabled: true },
        title: {
            text: capatilizeString(props.data.name),
            subtext: subtitle.value,
            left: 0,
            itemGap: 4,
            textStyle: {
                fontSize: 15,
                fontWeight: 600,
                fontFamily: "Inter",
                color: chrome.ink
            },
            subtextStyle: {
                fontSize: 12,
                fontFamily: "Inter",
                color: chrome.axisLabel
            }
        },
        textStyle: { fontFamily: "Inter" },
        // The Data View is the chart's table: every category by every included trust.
        toolbox: {
            ...toolbox,
            top: 0,
            right: 0,
            feature: { dataView: toolbox.feature.dataView }
        },
        grid: {
            left: 0,
            right: 8,
            top: 68,
            bottom: 0,
            containLabel: true
        },
        tooltip: {
            trigger: "item",
            // Kept inside the chart, so a tooltip by the edge is not cut off.
            confine: true,
            formatter: (params: unknown) => tooltip(params as ITooltipParams),
            textStyle: {
                fontFamily: "Inter",
                fontSize: 12
            }
        },
        xAxis: {
            type: "category",
            data: categories.value,
            axisLabel: {
                fontFamily: "Inter",
                color: chrome.axisLabel,
                ...(slanted ? SLANTED_LABEL : {})
            },
            axisTick: { show: false },
            axisLine: { lineStyle: { color: chrome.axisLine } },
            splitLine: { show: false }
        },
        yAxis: {
            type: "value",
            axisLabel: {
                fontFamily: "Inter",
                color: chrome.axisLabel
            },
            axisLine: { show: false },
            splitLine: { lineStyle: { color: chrome.gridLine } }
        },
        series
    };
});

onMounted(() => {
    if (!containerRef.value) return;

    echarts.use([
        AriaComponent,
        TitleComponent,
        GridComponent,
        BarChart,
        CanvasRenderer,
        ToolboxComponent,
        TooltipComponent
    ]);

    width.value = containerRef.value.clientWidth || width.value;
    const chart = echarts.init(containerRef.value);
    instance = chart;

    // Picks out the active trust: every other segment fades, here as in every other chart.
    const highlight = () => {
        chart.dispatchAction({ type: "downplay" });
        const segment = segmentOf(props.active);
        if (segment) {
            chart.dispatchAction({
                type: "highlight",
                seriesId: segment
            });
        }
    };

    // The trust under the pointer, for the page to pick out everywhere; "Other trusts" names none (a lone trust
    // past the eighth is drawn as its own segment, and named).
    const trustOf = (seriesId?: string): string | null =>
        seriesId && seriesId !== OTHER_TRUSTS_ID ? seriesId : null;

    chart.on("mouseover", (event) => emit("hover", trustOf((event as { seriesId?: string }).seriesId)));
    chart.on("mouseout", () => emit("hover", null));

    // replaceMerge: a series for a trust that has just been left out goes, rather than lingering from the last push.
    const draw = () => {
        chart.setOption(chartOptions.value, { replaceMerge: ["series"] });
        highlight();
    };

    draw();

    useResizeObserver(containerRef,
        useDebounceFn(() => {
            if (chart.isDisposed()) return;
            width.value = containerRef.value?.clientWidth || width.value;
            chart.resize();
        }, 300)
    );

    watch(chartOptions, draw);
    watch(() => props.active, highlight);
});

// An echarts instance holds its canvas, listeners and animation loop until it is disposed, and every re-run of the
// query mounts a fresh set of charts.
onBeforeUnmount(() => {
    instance?.dispose();
    instance = undefined;
});
</script>
