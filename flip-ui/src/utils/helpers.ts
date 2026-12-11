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




import { ILog } from "@/services/model-service";

/**
 * Everything in B is in A
 * @param a array of strings. Must contain everything in B.
 * @param b array of string. All must be contained in A.
 * @returns boolean
 */
export const stringArrayContainsAll = (a: string[], b: string[]): boolean => b.every((val) => a.includes(val));

export const formatBytes = (bytes: number, decimals = 2): string => {
    if (bytes === 0) return "0 Bytes";

    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ["Bytes", "KB", "MB", "GB", "TB"];

    const i = Math.floor(Math.log2(bytes) / Math.log2(k));

    return parseFloat((bytes / Math.pow(k, i)).toFixed(dm)) + " " + sizes[i];
};

const shortDateFormat = new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23"
});

/**
 * "dd/MM/yyyy, HH:mm:ss" in the browser's time zone, from an API timestamp (offset-less means UTC, as in
 * apiTimestampMs). Throws a RangeError on an unparseable date.
 */
export const getShortDateFromString = (dateString: string): string =>
    shortDateFormat.format(apiTimestampMs(dateString) ?? NaN);

/**
 * A copy of `items` ordered by `key`: stable, compared with `<` and `>` (so strings sort by code unit, not
 * locale: "Z" before "a"), with undefined keys last.
 */
export const sortByKey = <K extends PropertyKey, T extends { [P in K]?: string | number }>(
    items: readonly T[],
    key: K
): T[] =>
    [...items].sort((a, b) => {
        const left = a[key];
        const right = b[key];
        if (left === right) return 0;
        if (left === undefined) return 1;
        if (right === undefined) return -1;

        return left > right ? 1 : left < right ? -1 : 0;
    });

/**
 * Epoch milliseconds of an API timestamp, or null when missing/unparseable.
 *
 * The hub serialises naive-UTC datetimes with no offset suffix
 * ("2026-06-01T12:00:00"), which `new Date()` would otherwise read as
 * browser-local time — skewing displayed ages by the viewer's UTC offset.
 * Offset-less date-times are therefore pinned to UTC before parsing.
 */
export const apiTimestampMs = (timestamp?: string | null): number | null => {
    if (!timestamp) return null;
    const hasOffset = /(Z|[+-]\d{2}:?\d{2})$/.test(timestamp);
    const ms = new Date(timestamp.includes("T") && !hasOffset ? `${timestamp}Z` : timestamp).getTime();

    return Number.isFinite(ms) ? ms : null;
};

/**
 * Bare "2h ago"-style label from an age in seconds (clamped at 0 for
 * clock-skewed future timestamps).
 *
 * Shared ladder for relativeCreatedLabel and the Connection Status heartbeat
 * column (connection-health.ts) — one home for the s/m/h/d thresholds.
 */
export const relativeAgeLabel = (sec: number): string => {
    if (sec < 60) return `${Math.max(0, Math.floor(sec))}s ago`;
    if (sec < 3_600) return `${Math.floor(sec / 60)}m ago`;
    if (sec < 86_400) return `${Math.floor(sec / 3_600)}h ago`;

    return `${Math.floor(sec / 86_400)}d ago`;
};

/**
 * "created 2h ago"-style meta label for a list row, from an API timestamp.
 *
 * Shared by the Projects and Models lists (owner · created … ago). Returns `fallback` when the
 * timestamp is missing or unparseable.
 */
export const relativeCreatedLabel = (timestamp?: string | null, fallback = "—"): string => {
    const created = apiTimestampMs(timestamp);
    if (created === null) return fallback;

    return `created ${relativeAgeLabel((Date.now() - created) / 1000)}`;
};

export const getOrderedLogs = (logs: ILog[] | undefined, reverse = false): ILog[] => {
    if (!logs) {
        return [];
    }

    const orderedLogs = logs.map(t => t).sort((a, b) => {
        const dateA = new Date(a.logDate);
        const dateB = new Date(b.logDate);

        return +dateA - +dateB;
    });

    if (reverse) {
        return orderedLogs.reverse();
    }

    return orderedLogs;
};

export const capatilizeString = (value: string): string =>
    value.replace(/\w\S*/g, (w) => w[0].toUpperCase() + w.slice(1));

/**
 * Get a cryptographically random identifier (UUID v4)
 */
export const getRandomId = (): string => crypto.randomUUID();


/**
 * Return `url` only when it resolves to an http(s) URL, otherwise `undefined`.
 *
 * The site banner's link is admin-supplied and rendered into an `href` that every user sees, so a
 * `javascript:` URL would execute in the visitor's session. The scheme is allow-listed rather than
 * denied: a prefix check is defeated by leading whitespace (`\tjavascript:`) and by case
 * (`JaVaScRiPt:`), whereas neither parses to an allowed protocol.
 *
 * Parsing against `window.location.origin` means a relative path resolves and is accepted; the
 * banner is expected to hold absolute links, but a relative one is harmless.
 */
export const safeExternalUrl = (url?: string | null): string | undefined => {
    if (!url) return undefined;

    try {
        const parsed = new URL(url, window.location.origin);

        return ["http:", "https:"].includes(parsed.protocol) ? url : undefined;
    } catch {
        return undefined;
    }
};

export const getInitials = (name: string): string => {
    const rgx = /(\p{L}{1})\p{L}+/gu;

    const initials = [...name.matchAll(rgx)];

    const firstInitial = initials.shift()?.[1] ?? "";
    const lastInitial = initials.pop()?.[1] ?? "";
    const response = firstInitial + lastInitial;

    return response.toUpperCase();
};
