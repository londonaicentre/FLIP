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

import { apiTimestampMs,
    getRandomId,
    getShortDateFromString,
    relativeCreatedLabel,
    safeExternalUrl,
    sortByKey } from "@/utils/helpers";

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

describe("getRandomId", () => {
    it("returns a valid UUID v4 string", () => {
        const id = getRandomId();
        expect(id).toMatch(UUID_REGEX);
    });

    it("returns a different value on each call", () => {
        const ids = new Set(Array.from({ length: 10 }, () => getRandomId()));
        expect(ids.size).toBe(10);
    });

    it("delegates to crypto.randomUUID", () => {
        const mockUUID = "00000000-0000-4000-8000-000000000000";
        const spy = vi.spyOn(crypto, "randomUUID").mockReturnValueOnce(mockUUID);
        expect(getRandomId()).toBe(mockUUID);
        spy.mockRestore();
    });
});

describe("apiTimestampMs", () => {
    it("parses an offset-less API timestamp as UTC, not browser-local time", () => {
        expect(apiTimestampMs("2026-06-01T12:00:00")).toBe(Date.UTC(2026, 5, 1, 12, 0, 0));
    });

    it("leaves an explicit offset alone", () => {
        expect(apiTimestampMs("2026-06-01T12:00:00Z")).toBe(Date.UTC(2026, 5, 1, 12, 0, 0));
        expect(apiTimestampMs("2026-06-01T13:00:00+01:00")).toBe(Date.UTC(2026, 5, 1, 12, 0, 0));
    });

    it("returns null for a missing or empty timestamp", () => {
        expect(apiTimestampMs(undefined)).toBeNull();
        expect(apiTimestampMs(null)).toBeNull();
        expect(apiTimestampMs("")).toBeNull();
    });

    it("returns null for an unparseable timestamp", () => {
        expect(apiTimestampMs("not-a-date")).toBeNull();
    });
});

describe("relativeCreatedLabel", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-06-01T12:00:00Z"));
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    // Offset-less inputs throughout: the API serialises naive UTC, so these
    // prove the UTC treatment at every bucket boundary.
    it.each([
        ["2026-06-01T11:59:01", "created 59s ago"],
        ["2026-06-01T11:59:00", "created 1m ago"],
        ["2026-06-01T11:00:01", "created 59m ago"],
        ["2026-06-01T11:00:00", "created 1h ago"],
        ["2026-05-31T12:00:01", "created 23h ago"],
        ["2026-05-31T12:00:00", "created 1d ago"],
        ["2026-05-29T12:00:00", "created 3d ago"]
    ])("renders %s as '%s'", (timestamp, label) => {
        expect(relativeCreatedLabel(timestamp)).toBe(label);
    });

    it("clamps a future (clock-skewed) timestamp to 0s", () => {
        expect(relativeCreatedLabel("2026-06-01T12:30:00")).toBe("created 0s ago");
    });

    it("falls back to an em-dash for missing or unparseable timestamps", () => {
        expect(relativeCreatedLabel(undefined)).toBe("—");
        expect(relativeCreatedLabel(null)).toBe("—");
        expect(relativeCreatedLabel("not-a-date")).toBe("—");
    });

    it("takes the fallback the Models list uses", () => {
        expect(relativeCreatedLabel(undefined, "")).toBe("");
    });
});

describe("safeExternalUrl", () => {
    it.each([
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "\tjavascript:alert(1)",
        " javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)"
    ])("rejects %s", (url) => {
        expect(safeExternalUrl(url)).toBeUndefined();
    });

    it.each([
        "https://example.nhs.uk/guidance",
        "http://example.nhs.uk/guidance",
        "HTTPS://example.nhs.uk/guidance"
    ])("allows %s", (url) => {
        expect(safeExternalUrl(url)).toBe(url);
    });

    it("returns undefined for empty and nullish input", () => {
        expect(safeExternalUrl("")).toBeUndefined();
        expect(safeExternalUrl(undefined)).toBeUndefined();
        expect(safeExternalUrl(null)).toBeUndefined();
    });

    it("accepts a relative path, which resolves against the app origin", () => {
        expect(safeExternalUrl("/projects")).toBe("/projects");
    });
});

describe("getShortDateFromString", () => {
    it("formats as dd/MM/yyyy, HH:mm:ss in the browser's time zone", () => {
        // Built from local components, so the expectation holds in any TZ.
        expect(getShortDateFromString(new Date(2026, 0, 5, 7, 8, 9).toISOString())).toBe("05/01/2026, 07:08:09");
    });

    it("shows midnight as 00, not 24", () => {
        expect(getShortDateFromString(new Date(2026, 11, 31, 0, 0, 0).toISOString())).toBe("31/12/2026, 00:00:00");
    });

    it("reads an offset-less API timestamp as UTC, not browser-local time", () => {
        expect(getShortDateFromString("2026-07-01T12:00:00")).toBe(getShortDateFromString("2026-07-01T12:00:00Z"));
    });

    it("throws a RangeError on an unparseable date instead of showing one", () => {
        expect(() => getShortDateFromString("not a date")).toThrow(RangeError);
    });
});

describe("sortByKey", () => {
    it("orders by code unit, not locale: upper case before lower case", () => {
        const sorted = sortByKey([{ name: "beta" }, { name: "Zeta" }, { name: "alpha" }], "name");

        expect(sorted.map(item => item.name)).toEqual(["Zeta", "alpha", "beta"]);
    });

    it("keeps the input order of equal keys", () => {
        const items = [{
            name: "b",
            id: 1
        }, {
            name: "a",
            id: 2
        }, {
            name: "b",
            id: 3
        }, {
            name: "a",
            id: 4
        }];

        expect(sortByKey(items, "name").map(item => item.id)).toEqual([2, 4, 1, 3]);
    });

    it("puts items with no key last, in input order", () => {
        const items = [{ id: 1 }, {
            name: "b",
            id: 2
        }, { id: 3 }, {
            name: "a",
            id: 4
        }];

        expect(sortByKey(items, "name").map(item => item.id)).toEqual([4, 2, 1, 3]);
    });

    it("returns a copy and leaves the input alone", () => {
        const items = [{ name: "b" }, { name: "a" }];

        expect(sortByKey(items, "name")).not.toBe(items);
        expect(items.map(item => item.name)).toEqual(["b", "a"]);
    });
});
