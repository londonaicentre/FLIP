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

import { describe, expect, it } from "vitest";

import { CHART_SERIES_COLORS,
    chartChrome,
    chartToolbox,
    COHORT_TRUST_COLORS,
    OTHER_TRUSTS_COLOR,
    seriesStyle } from "@/components/AiChart/chartTheme";

import tailwindConfig from "../../../../tailwind.config.js";

const darkTokens = tailwindConfig.theme.extend.colors.dark;

// WCAG relative luminance and contrast ratio.
const luminance = (hex: string): number => {
    const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(hex.slice(i, i + 2), 16) / 255;

        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });

    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a: string, b: string): number => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);

    return (hi + 0.05) / (lo + 0.05);
};

describe("chartTheme", () => {
    it("gives the cohort charts eight deep trust colours per mode, amethyst first", () => {
        expect(COHORT_TRUST_COLORS.light).toHaveLength(8);
        expect(COHORT_TRUST_COLORS.dark).toHaveLength(8);
        expect(new Set(COHORT_TRUST_COLORS.light).size).toBe(8);
        expect(new Set(COHORT_TRUST_COLORS.dark).size).toBe(8);
        expect(COHORT_TRUST_COLORS.light[0]).toBe("#7B3F99");
    });

    it("keeps every trust colour at 3:1 or more on its chart surface", () => {
        for (const color of COHORT_TRUST_COLORS.light) {
            expect(contrast(color, "#FFFFFF")).toBeGreaterThanOrEqual(3);
        }
        for (const color of COHORT_TRUST_COLORS.dark) {
            expect(contrast(color, darkTokens.surface)).toBeGreaterThanOrEqual(3);
        }
    });

    it("draws trusts past the eighth in a neutral grey, not a ninth hue", () => {
        for (const color of Object.values(OTHER_TRUSTS_COLOR)) {
            const [r, g, b] = [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16));
            expect(Math.max(r, g, b) - Math.min(r, g, b)).toBeLessThan(40);
        }
    });

    it("provides eight brand-anchored series slots per mode", () => {
        expect(CHART_SERIES_COLORS.light).toHaveLength(8);
        expect(CHART_SERIES_COLORS.dark).toHaveLength(8);
        // Slot 1 is the AI Centre plum, stepped per mode for legibility
        // (primary-400 on white; a lighter step on the dark surface).
        expect(CHART_SERIES_COLORS.light[0]).toBe("#9452A8");
        expect(CHART_SERIES_COLORS.dark[0]).toBe("#A873BB");
    });

    it("assigns series colours in fixed slot order per mode", () => {
        expect(seriesStyle(0, false)).toEqual({
            color: "#9452A8",
            lineType: "solid"
        });
        expect(seriesStyle(1, false)).toEqual({
            color: "#1baf7a",
            lineType: "solid"
        });
        expect(seriesStyle(4, true)).toEqual({
            color: "#3987e5",
            lineType: "solid"
        });
    });

    it("distinguishes overflow series with a dashed line instead of a bare colour repeat", () => {
        expect(seriesStyle(8, false)).toEqual({
            color: "#9452A8",
            lineType: "dashed"
        });
        expect(seriesStyle(9, true)).toEqual({
            color: "#199e70",
            lineType: "dashed"
        });
    });

    it("keeps the plot chrome transparent and on the FLIP surface/ink tokens", () => {
        const light = chartChrome(false);
        const dark = chartChrome(true);

        expect(light.background).toBe("transparent");
        expect(dark.background).toBe("transparent");
        expect(dark.gridLine).toBe(darkTokens.border);
        expect(dark.axisLine).toBe(darkTokens["border-strong"]);
        expect(light.axisLabel).toBe("#6B7280"); // gray-500 — 4.8:1 on white

        // Chart chrome comes from the design tokens: these off-token fills/inks must not appear.
        const offTokenHexes = ["#111827", "#282A36", "#4A5462", "#ccc"];
        for (const chrome of [light, dark]) {
            for (const value of Object.values(chrome)) {
                expect(offTokenHexes).not.toContain(value);
            }
        }
    });

    it("themes the toolbox Data View panel per mode instead of the white ECharts defaults", () => {
        const light = chartToolbox(false);
        const dark = chartToolbox(true);

        // Behaviour is identical in both modes.
        for (const toolbox of [light, dark]) {
            expect(toolbox.showTitle).toBe(false);
            expect(toolbox.feature.dataView.show).toBe(true);
            expect(toolbox.feature.dataView.readOnly).toBe(true);
            expect(toolbox.feature.magicType.type).toEqual(["line", "bar"]);
        }

        // ECharts' dataView defaults (white panel, black text) don't follow
        // the chart theme — the colours must be set explicitly per mode.
        expect(light.feature.dataView.backgroundColor).toBe("#FFFFFF");
        expect(dark.feature.dataView.backgroundColor).toBe(darkTokens.raised);
        expect(dark.feature.dataView.textareaColor).toBe(darkTokens.inset);
        expect(dark.feature.dataView.textColor).toBe("#D1D5DB"); // gray-300
        expect(dark.iconStyle.borderColor).toBe("#9CA3AF"); // gray-400 icon ink
    });
});
