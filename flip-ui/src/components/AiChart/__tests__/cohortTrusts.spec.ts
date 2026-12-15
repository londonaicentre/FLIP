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

import { COHORT_TRUST_COLORS, OTHER_TRUSTS_COLOR } from "@/components/AiChart/chartTheme";
import { countOf,
    orderCategories,
    orderTrusts,
    OTHER_TRUSTS_ID,
    segmentsFor,
    trustColor } from "@/components/AiChart/cohortTrusts";
import { IOmopCohortResults, IResults } from "@/services/cohort-query-service";

const chart = (name: string, rows: [string, string, [string, number][]][]): IResults => ({
    name,
    results: rows.map(([trustId, trustName, data]) => ({
        trustId,
        trustName,
        data: data.map(([value, count]) => ({
            value,
            count
        }))
    }))
});

const results = (charts: IResults[], trustRecordCounts: Record<string, number> = {}): IOmopCohortResults => ({
    recordCount: 0,
    trustsResults: charts,
    trustRecordCounts,
    trustErrors: {},
    trustFailed: [],
    trustSuppressed: []
});

const SEX = chart("Sex Distribution", [
    ["a", "Alpha Trust", [["M", 5], ["F", 6]]],
    ["b", "Beta Trust", [["M", 20], ["F", 30]]],
    ["c", "Gamma Trust", [["F", 12]]]
]);

const none = () => undefined;

describe("orderTrusts", () => {
    it("lists every trust with results, largest record count first", () => {
        const trusts = orderTrusts(results([SEX], {
            a: 100,
            b: 40,
            c: 60
        }), none);

        expect(trusts.map(t => t.id)).toEqual(["a", "c", "b"]);
        expect(trusts.map(t => t.slot)).toEqual([0, 1, 2]);
        expect(trusts[0]).toMatchObject({
            name: "Alpha Trust",
            code: "Alpha Trust",
            total: 100
        });
    });

    it("falls back to a trust's largest chart total when it has no record count", () => {
        const trusts = orderTrusts(results([SEX]), none);

        expect(trusts.map(t => [t.id, t.total])).toEqual([["b", 50], ["c", 12], ["a", 11]]);
    });

    it("takes the short code and name from the trust store where it has the trust", () => {
        const trusts = orderTrusts(results([SEX]), id => (id === "b" ? {
            code: "BT",
            name: "Beta"
        } : undefined));

        expect(trusts[0]).toMatchObject({
            code: "BT",
            name: "Beta"
        });
    });

    it("gives the first eight trusts a colour slot and the rest none", () => {
        const many = chart("Sex Distribution", Array.from({ length: 10 }, (_, k) =>
            [`t${k}`, `Trust ${k}`, [["F", 100 - k]]] as [string, string, [string, number][]]));
        const trusts = orderTrusts(results([many]), none);

        expect(trusts.map(t => t.slot)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, null, null]);
    });
});

describe("trustColor", () => {
    it("gives a slot its palette colour per mode, and a trust past the eighth the neutral", () => {
        expect(trustColor({ slot: 3 }, false)).toBe(COHORT_TRUST_COLORS.light[3]);
        expect(trustColor({ slot: 3 }, true)).toBe(COHORT_TRUST_COLORS.dark[3]);
        expect(trustColor({ slot: null }, false)).toBe(OTHER_TRUSTS_COLOR.light);
    });
});

describe("segmentsFor", () => {
    const trusts = Array.from({ length: 10 }, (_, k) => ({
        id: `t${k}`,
        code: `T${k}`,
        name: `Trust ${k}`,
        total: 100 - k,
        slot: k < 8 ? k : null
    }));

    it("gives every included trust with a colour its own segment, in trust order", () => {
        const segments = segmentsFor(trusts, new Set(["t2", "t0"]), false);

        expect(segments.map(s => s.id)).toEqual(["t0", "t2"]);
        expect(segments[1].color).toBe(COHORT_TRUST_COLORS.light[2]);
    });

    it("puts every included trust past the eighth in one Other trusts segment on top", () => {
        const segments = segmentsFor(trusts, new Set(trusts.map(t => t.id)), false);

        expect(segments).toHaveLength(9);
        expect(segments[8]).toMatchObject({
            id: OTHER_TRUSTS_ID,
            name: "Other trusts (2)",
            trustIds: ["t8", "t9"],
            color: OTHER_TRUSTS_COLOR.light
        });
    });

    it("draws a lone trust past the eighth as its own segment, named, in the neutral colour", () => {
        const alone = segmentsFor(trusts, new Set(["t9"]), false);
        const withOthers = segmentsFor(trusts, new Set(["t0", "t8"]), true);

        expect(alone).toEqual([{
            id: "t9",
            code: "T9",
            name: "Trust 9",
            color: OTHER_TRUSTS_COLOR.light,
            trustIds: ["t9"]
        }]);
        expect(withOthers.map(s => s.id)).toEqual(["t0", "t8"]);
        expect(withOthers[1].color).toBe(OTHER_TRUSTS_COLOR.dark);
    });

    it("draws no Other trusts segment when every trust past the eighth is unticked", () => {
        const segments = segmentsFor(trusts, new Set(["t0", "t1"]), false);

        expect(segments.map(s => s.id)).toEqual(["t0", "t1"]);
    });
});

describe("countOf", () => {
    it("adds up the counts of the given trusts for one category, 0 where they have none", () => {
        expect(countOf(SEX, ["a", "b"], "F")).toBe(36);
        expect(countOf(SEX, ["c"], "M")).toBe(0);
    });
});

describe("orderCategories", () => {
    it("runs named categories largest first over every trust", () => {
        expect(orderCategories(SEX, new Set(["a", "b", "c"]))).toEqual(["F", "M"]);
    });

    it("keeps the order of every trust when only some are shown, so the bars stay in place", () => {
        // Over both trusts Head (42) leads Neck (10), though A alone has more Neck.
        const sites = chart("Body Site Distribution", [
            ["a", "A", [["Head", 2], ["Neck", 9]]],
            ["b", "B", [["Head", 40], ["Neck", 1]]]
        ]);

        expect(orderCategories(sites, new Set(["a"]))).toEqual(["Head", "Neck"]);
    });

    it("keeps numbered order whichever trusts are shown", () => {
        const ages = chart("Age Distribution", [
            ["a", "A", [["30-39", 5], ["Other", 4]]],
            ["b", "B", [["20-29", 1], ["30-39", 2]]]
        ]);

        expect(orderCategories(ages, new Set(["a"]))).toEqual(["30-39", "Other"]);
        expect(orderCategories(ages, new Set(["a", "b"]))).toEqual(["20-29", "30-39", "Other"]);
    });

    it("leaves out a category only an unticked trust has", () => {
        const onlyC = chart("Body Site Distribution", [["a", "A", [["Head", 4]]], ["c", "C", [["Neck", 9]]]]);

        expect(orderCategories(onlyC, new Set(["a"]))).toEqual(["Head"]);
    });

    it("keeps numbered categories in number order", () => {
        const years = chart("Study Year Distribution", [["a", "A", [["2021", 9], ["2019", 1], ["2020", 4]]]]);
        const ages = chart("Age Distribution", [["a", "A", [["80+", 2], ["18-29", 9], ["<18", 1], ["100-109", 3]]]]);

        expect(orderCategories(years, new Set(["a"]))).toEqual(["2019", "2020", "2021"]);
        expect(orderCategories(ages, new Set(["a"]))).toEqual(["<18", "18-29", "80+", "100-109"]);
    });

    it("puts Other and Unknown last, whatever their size", () => {
        const eth = chart("Ethnicity Distribution", [["a", "A", [["Unknown", 90], ["White", 10], ["Other", 50]]]]);
        const ages = chart("Age Distribution", [["a", "A", [["Other", 90], ["30-39", 3], ["20-29", 1]]]]);

        expect(orderCategories(eth, new Set(["a"]))).toEqual(["White", "Other", "Unknown"]);
        expect(orderCategories(ages, new Set(["a"]))).toEqual(["20-29", "30-39", "Other"]);
    });

    it("puts the trust's grouped and not-recorded buckets last, so years keep number order", () => {
        const years = chart("Study Year Distribution", [
            ["a", "A", [["Not recorded", 90], ["2024", 3], ["Other (grouped)", 40], ["2023", 1]]]
        ]);

        expect(orderCategories(years, new Set(["a"]))).toEqual(["2023", "2024", "Other (grouped)", "Not recorded"]);
    });
});
