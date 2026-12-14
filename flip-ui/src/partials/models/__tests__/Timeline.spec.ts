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



import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, test, vi } from "vitest";

import type { ILog } from "@/services/model-service";
import { getShortDateFromString } from "@/utils/helpers";

import Timeline from "../Timeline.vue";

// Two logs (Hub + a trust) so the log list renders, including the connector
// line between non-final entries. logDate is naive UTC, as flip-api sends it,
// and in British Summer Time so a local-time parse would be an hour out.
const mockLogs = vi.hoisted(() => ({
    logs: [
        {
            id: "1",
            modelId: "m1",
            logDate: "2026-07-01T10:00:00",
            success: true,
            trustName: null,
            log: "Training started"
        },
        {
            id: "2",
            modelId: "m1",
            logDate: "2026-07-02T10:00:00",
            success: false,
            trustName: "Trust A",
            log: "Round failed"
        }
    ] as ILog[]
}));

vi.mock("swrv", async () => {
    const { ref } = await import("vue");

    return {
        default: () => ({
            data: ref(mockLogs.logs),
            isValidating: ref(false)
        })
    };
});

vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => ({ params: { modelId: "m1" } })
    };
});

describe("Timeline", () => {
    const mountTimeline = () => mount(Timeline, {
        props: { complete: true },
        global: { stubs: { AiLoader: true } }
    });

    // Runs even when an assertion fails, so the shared fixture never leaks a trustCode.
    afterEach(() => {
        delete mockLogs.logs[1].trustCode;
    });

    test("renders a list entry per log with the Hub/trust label", () => {
        const comp = mountTimeline();

        expect(comp.findAll("li")).toHaveLength(mockLogs.logs.length);
        expect(comp.text()).toContain("Training started");
        expect(comp.text()).toContain("Hub");
        expect(comp.text()).toContain("Trust A");
    });

    test("prefers the trust short code over the full name when the API sends one", () => {
        mockLogs.logs[1].trustCode = "KCH";

        const comp = mountTimeline();

        expect(comp.text()).toContain("KCH");
        expect(comp.text()).not.toContain("Trust A");
    });

    test("reads the API's offset-less log date as UTC, not browser-local time", () => {
        const comp = mountTimeline();

        // Newest first. Under TZ=Europe/London 10:00 UTC shows as 11:00:00; a local parse would show 10:00:00.
        expect(comp.findAll("[data-test='log-timestamp']").map(stamp => stamp.text())).toEqual([
            getShortDateFromString("2026-07-02T10:00:00Z"),
            getShortDateFromString("2026-07-01T10:00:00Z")
        ]);
    });

    test("fills the parent card width instead of forcing a fixed-width horizontal scroll", () => {
        const comp = mountTimeline();

        // Fixed inner widths (w-64 / 2xl:w-96) overflow the Live activity
        // card's content box and produce a horizontal scrollbar — the panel
        // must track the card width instead.
        expect(comp.html()).not.toContain("w-64");
        expect(comp.html()).not.toContain("2xl:w-96");
        expect(comp.find("div.w-full").exists()).toBe(true);
    });

    test("renders timestamps with AA-contrast text tokens in both modes", () => {
        const comp = mountTimeline();

        const stamps = comp.findAll("[data-test='log-timestamp']");
        expect(stamps).toHaveLength(mockLogs.logs.length);
        for (const stamp of stamps) {
            // gray-400 on white / gray-500 on dark-canvas sit under 3:1
            // (Lighthouse color-contrast); small text needs >= 4.5:1, and at
            // 10px mono the muted step must be visibly light on dark.
            expect(stamp.classes()).toContain("text-gray-500");
            expect(stamp.classes()).toContain("dark:text-gray-300");
        }
    });
});
