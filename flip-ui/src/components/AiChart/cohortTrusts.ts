/*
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
*/

/**
 * The trusts of a cohort query's results, in the order and colours every cohort chart draws them in.
 *
 * A trust keeps its colour for as long as the results stand: colour follows the trust, never its rank among the
 * trusts still included, so unticking one repaints nothing.
 */

import { COHORT_TRUST_COLORS, OTHER_TRUSTS_COLOR } from "@/components/AiChart/chartTheme";
import { IOmopCohortResults, IResults } from "@/services/cohort-query-service";

/** Trusts past this many share one neutral "Other trusts" segment. */
export const MAX_COLOURED_TRUSTS = COHORT_TRUST_COLORS.light.length;

export const OTHER_TRUSTS_ID = "other-trusts";

export interface ICohortTrust {
    id: string;
    /** Short code where the trust has one, else its name. */
    code: string;
    name: string;
    /** The trust's record count for the query, which orders the trusts. */
    total: number;
    /** Its colour slot, or null for a trust past the eighth (drawn in the "Other trusts" segment). */
    slot: number | null;
}

/** One segment of a stacked bar: a trust, or every included trust past the eighth together. */
export interface ICohortSegment {
    id: string;
    code: string;
    name: string;
    color: string;
    trustIds: string[];
}

type TrustLookup = (trustId: string) => { code?: string | null; name?: string | null } | undefined;

/**
 * Lists every trust with results, largest first, and gives the first eight a colour slot each.
 *
 * Args:
 *     results (IOmopCohortResults): the query's results.
 *     lookup (TrustLookup): the trust store's record for a trust id, for its short code.
 *
 * Returns:
 *     ICohortTrust[]: the trusts, by record count (then name); the largest is drawn at the bottom of every bar.
 */
export const orderTrusts = (results: IOmopCohortResults, lookup: TrustLookup): ICohortTrust[] => {
    const names = new Map<string, string>();
    const sums = new Map<string, number>();

    for (const chart of results.trustsResults) {
        for (const trust of chart.results) {
            names.set(trust.trustId, trust.trustName);
            const sum = trust.data.reduce((total, point) => total + point.count, 0);
            sums.set(trust.trustId, Math.max(sums.get(trust.trustId) ?? 0, sum));
        }
    }

    return [...names.entries()]
        .map(([id, trustName]) => {
            const known = lookup(id);

            return {
                id,
                code: known?.code || known?.name || trustName,
                name: known?.name || trustName,
                total: results.trustRecordCounts?.[id] ?? sums.get(id) ?? 0
            };
        })
        .sort((a, b) => b.total - a.total || a.name.localeCompare(b.name))
        .map((trust, index) => ({
            ...trust,
            slot: index < MAX_COLOURED_TRUSTS ? index : null
        }));
};

/**
 * The colour a trust wears in every chart and in the trust list.
 *
 * Args:
 *     trust (ICohortTrust): the trust.
 *     darkMode (boolean): whether the dark palette applies.
 *
 * Returns:
 *     string: its slot colour, or the neutral "Other trusts" colour.
 */
export const trustColor = (trust: Pick<ICohortTrust, "slot">, darkMode: boolean): string => {
    const mode = darkMode ? "dark" : "light";

    return trust.slot === null ? OTHER_TRUSTS_COLOR[mode] : COHORT_TRUST_COLORS[mode][trust.slot];
};

/**
 * The segments of every bar, bottom first: one per included trust with a colour, then one for the rest.
 *
 * A single trust past the eighth is drawn as its own segment, in the neutral colour but under its own name, so a
 * trust shown alone is never labelled "Other trusts (1)" and pointing at it picks out its chip.
 *
 * Args:
 *     trusts (ICohortTrust[]): every trust, as orderTrusts gives them.
 *     included (ReadonlySet<string>): the ids of the trusts still ticked.
 *     darkMode (boolean): whether the dark palette applies.
 *
 * Returns:
 *     ICohortSegment[]: the segments.
 */
export const segmentsFor = (
    trusts: ICohortTrust[],
    included: ReadonlySet<string>,
    darkMode: boolean
): ICohortSegment[] => {
    const shown = trusts.filter(trust => included.has(trust.id));
    const rest = shown.filter(trust => trust.slot === null);
    const own = rest.length === 1 ? shown : shown.filter(trust => trust.slot !== null);
    const segments: ICohortSegment[] = own.map(trust => ({
        id: trust.id,
        code: trust.code,
        name: trust.name,
        color: trustColor(trust, darkMode),
        trustIds: [trust.id]
    }));

    if (rest.length > 1) {
        segments.push({
            id: OTHER_TRUSTS_ID,
            code: "Other",
            name: `Other trusts (${rest.length})`,
            color: trustColor({ slot: null }, darkMode),
            trustIds: rest.map(trust => trust.id)
        });
    }

    return segments;
};

/** A trust's count for one category of a chart (0 where it has none). */
export const countOf = (chart: IResults, trustIds: string[], category: string): number => chart.results
    .filter(trust => trustIds.includes(trust.trustId))
    .flatMap(trust => trust.data)
    .filter(point => point.value === category)
    .reduce((total, point) => total + point.count, 0);

// The groups that close every chart, whatever their size: the trust's grouped small buckets and its missing values,
// under their labels now and those of a trust not yet upgraded.
const TAIL = ["Other (grouped)", "Other", "Not recorded", "Unknown"];

// Age bands, years and counts read in number order; a bucket such as "<18" or "80+" still starts with one.
const ORDINAL = /^[<>≤≥]?\s*\d/;

// Natural sort: age bands run 10-19, 20-29, …, 100-109 rather than 10-19, 100-109, 20-29.
const naturalOrder = new Intl.Collator(undefined, { numeric: true });

/**
 * The categories of one chart, as the x axis lists them.
 *
 * Numbered categories (age bands, years, studies per patient) keep their number order; named ones (sex, ethnicity,
 * condition, modality, body site) run largest first over every trust with results, not only those shown, so taking a
 * trust out changes the bars' heights and never their order. The grouped and not-recorded buckets come last.
 *
 * Args:
 *     chart (IResults): one chart's results.
 *     included (ReadonlySet<string>): the ids of the trusts shown.
 *
 * Returns:
 *     string[]: the categories any shown trust has, in that order.
 */
export const orderCategories = (chart: IResults, included: ReadonlySet<string>): string[] => {
    const totals = new Map<string, number>();
    const shown = new Set<string>();

    for (const trust of chart.results) {
        for (const point of trust.data) {
            totals.set(point.value, (totals.get(point.value) ?? 0) + point.count);
            if (included.has(trust.trustId)) shown.add(point.value);
        }
    }

    const head = [...totals.keys()].filter(value => !TAIL.includes(value));
    const ordinal = head.length > 0 && head.every(value => ORDINAL.test(value));

    head.sort(ordinal
        ? (a, b) => naturalOrder.compare(a, b)
        : (a, b) => (totals.get(b) ?? 0) - (totals.get(a) ?? 0) || naturalOrder.compare(a, b));

    return [...head, ...TAIL.filter(value => totals.has(value))].filter(value => shown.has(value));
};
