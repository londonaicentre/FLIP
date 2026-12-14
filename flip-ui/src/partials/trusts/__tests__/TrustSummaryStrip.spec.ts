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
import { describe, expect, it } from "vitest";

import type { IFLStatus } from "@/services/fl-service";
import type { AutoUpgradeState, IAutoUpgrade, IServiceHealth, ITrustResponse } from "@/services/trust-service";
import { deriveTrust } from "@/utils/connection-health";

import TrustSummaryStrip from "../TrustSummaryStrip.vue";

const healthy = (version: string | null = "v0.16.2"): IServiceHealth => ({
    status: "healthy",
    version,
    response_ms: 10
});

const trust = (overrides: Partial<ITrustResponse> = {}): ITrustResponse => ({
    id: "t1",
    name: "Guy's and St Thomas'",
    code: "GSTT",
    region: "London",
    last_heartbeat: new Date().toISOString(),
    project_count: 2,
    services: {
        "trust-api": healthy(),
        "data-access-api": healthy(),
        "imaging-api": healthy(),
        xnat: healthy("1.10.0"),
        omop: healthy(null),
        dicom: healthy(null),
        "fl-client": {
            status: "unknown",
            version: "v0.16.2",
            response_ms: null,
            job_mode: "process"
        }
    },
    services_updated_at: new Date().toISOString(),
    ...overrides
});

const upgrade = (state: AutoUpgradeState, overrides: Partial<IAutoUpgrade> = {}): IAutoUpgrade => ({
    enabled: true,
    agentSeen: true,
    targetRelease: "v0.17.0",
    currentRelease: "v0.16.2",
    windowStart: null,
    windowEnd: null,
    timezone: null,
    state,
    blockers: [],
    blockerDetail: null,
    pendingSince: null,
    lastAttempt: null,
    lastChange: null,
    ...overrides
});

const nets = (seen: boolean): IFLStatus[] => [{
    name: "net-1",
    fl_backend: "flower",
    online: true,
    clients: [{
        name: "Guy's and St Thomas'",
        code: "GSTT",
        online: seen,
        status: seen ? "CONNECTED" : "no_reply"
    }]
}];

const mountStrip = (props: Record<string, unknown> = {}) => mount(TrustSummaryStrip, {
    props: {
        trust: deriveTrust(trust(), Date.now(), nets(true)),
        pendingCount: 2,
        oldestStaged: "2026-11-25T10:00:00.000Z",
        pendingLabel: "Awaiting your decision",
        ...props
    }
});

describe("TrustSummaryStrip (FLIP#2182)", () => {
    it("shows the node's state, a dot per service and per fl-client net, and its heartbeat", () => {
        const wrapper = mountStrip();
        const node = wrapper.find("[data-test='summary-node']");

        expect(node.text()).toContain("Online");
        expect(node.findAll("[data-test='summary-service-dot']")).toHaveLength(6);
        expect(node.findAll("[data-test='summary-fl-client-dot']").map(d => d.attributes("title")))
            .toEqual(["fl-client (net-1) · healthy"]);
        expect(node.text()).toMatch(/Last heartbeat \d+s ago/);
        expect(node.attributes("aria-label")).toBe("FLIP node Online, all services healthy. Open the node's health");
    });

    it("counts the failing services, a down fl-client included, in the node's label", () => {
        const wrapper = mountStrip({ trust: deriveTrust(trust(), Date.now(), nets(false)) });

        expect(wrapper.find("[data-test='summary-node']").attributes("aria-label"))
            .toBe("FLIP node Degraded, 1 services affected. Open the node's health");
    });

    it("says it is loading before the trust list arrives", () => {
        const wrapper = mountStrip({ trust: null });
        const node = wrapper.find("[data-test='summary-node']");

        expect(node.text()).toContain("Loading…");
        expect(node.attributes("aria-label")).toBe("FLIP node. Open the node's health");
    });

    it("counts the requests awaiting a decision, singular and plural, with the oldest staged", () => {
        expect(mountStrip().find("[data-test='summary-pending']").text()).toContain("2 projects");
        const one = mountStrip({
            pendingCount: 1,
            oldestStaged: null,
            pendingLabel: "Awaiting a decision"
        }).find("[data-test='summary-pending']");
        expect(one.text()).toContain("Awaiting a decision");
        expect(one.text()).toContain("1 project");
        expect(one.text()).not.toContain("Oldest staged");
    });

    it("hides the pending cell from a viewer who may not read the decisions", () => {
        expect(mountStrip({ pendingCount: null }).find("[data-test='summary-pending']").exists()).toBe(false);
    });

    it("opens the node's health and the Trust settings", async () => {
        const wrapper = mountStrip();

        await wrapper.find("[data-test='summary-node']").trigger("click");
        await wrapper.find("[data-test='summary-release']").trigger("click");

        expect(wrapper.emitted("open-health")).toHaveLength(1);
        expect(wrapper.emitted("open-settings")).toHaveLength(1);
    });

    describe("release", () => {
        it.each([
            [upgrade("UP_TO_DATE"), "On the hub's release"],
            [upgrade("SUCCEEDED"), "On the hub's release"],
            [upgrade("PENDING", { blockers: ["JOBS_RUNNING"] }), "Upgrade waits for training to end"],
            [upgrade("PENDING", { blockers: ["OUTSIDE_WINDOW"] }), "Upgrade waiting"],
            [upgrade("PENDING", { enabled: false }), "Behind the hub · upgrade by hand"],
            [upgrade("IN_PROGRESS"), "Upgrading now"],
            [upgrade("FAILED"), "The last upgrade failed"],
            [upgrade("NO_TARGET"), "The hub runs a development build"],
            [upgrade("UNKNOWN"), "This Trust reports no release"]
        ])("reads %j as %s", (autoUpgrade, note) => {
            const wrapper = mountStrip({ autoUpgrade });

            expect(wrapper.find("[data-test='summary-current']").text()).toBe("v0.16.2");
            expect(wrapper.find("[data-test='summary-target']").text()).toBe("v0.17.0");
            expect(wrapper.find("[data-test='summary-release-note']").text()).toBe(note);
        });

        it("falls back to trust-api's version and the hub's own when there is no auto-upgrade view", () => {
            const same = mountStrip({ hubVersion: "v0.16.2" });
            expect(same.find("[data-test='summary-current']").text()).toBe("v0.16.2");
            expect(same.find("[data-test='summary-release-note']").text()).toBe("On the hub's release");

            const behind = mountStrip({ hubVersion: "v0.17.0" });
            expect(behind.find("[data-test='summary-release-note']").text()).toBe("Behind the hub");
        });

        it("says nothing it cannot compare", () => {
            const wrapper = mountStrip({ hubVersion: null });

            expect(wrapper.find("[data-test='summary-target']").exists()).toBe(false);
            expect(wrapper.find("[data-test='summary-release-note']").exists()).toBe(false);
        });

        it("shows a dash before any release is known", () => {
            const wrapper = mountStrip({ trust: null });

            expect(wrapper.find("[data-test='summary-current']").text()).toBe("—");
        });
    });
});
