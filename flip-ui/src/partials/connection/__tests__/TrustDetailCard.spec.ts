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
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { h } from "vue";

import type { IFLStatus } from "@/services/fl-service";
import { IServiceHealth, ITrustResponse } from "@/services/trust-service";
import { deriveTrust } from "@/utils/connection-health";

import TrustDetailCard from "../TrustDetailCard.vue";

const now = Date.now();
const seconds = (n: number) => new Date(now - n * 1000).toISOString();

const services = (xnat: IServiceHealth["status"]): Record<string, IServiceHealth> => ({
    "trust-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: null
    },
    xnat: {
        status: xnat,
        version: "1.10.0",
        response_ms: null
    },
    "imaging-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: 12
    },
    omop: {
        status: "healthy",
        version: null,
        response_ms: 64
    },
    dicom: {
        status: "healthy",
        version: null,
        response_ms: 31
    },
    "data-access-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: 15
    }
});

const trust = (xnat: IServiceHealth["status"] = "healthy"): ITrustResponse => ({
    id: "t1",
    name: "Guy's and St Thomas'",
    code: "GSTT",
    region: "London",
    last_heartbeat: seconds(6),
    project_count: 3,
    services: services(xnat),
    services_updated_at: seconds(5)
});

// Pin the clock to the fixtures' `now`, so heartbeat ages are exact however long the run
// takes. Only Date is faked, so promise flushing and timers stay real.
beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(now);
});

afterEach(() => {
    vi.useRealTimers();
});

// The card is the drawer's body without the Dialog, so it mounts plainly — no teleport, no stubs.
describe("TrustDetailCard", () => {
    // The card's Trust kit section reads the auth store; with nobody signed in it renders nothing.
    beforeEach(() => setActivePinia(createPinia()));

    it("titles the card with the trust's name in a heading by default", () => {
        const wrapper = mount(TrustDetailCard, { props: { trust: deriveTrust(trust()) } });

        expect(wrapper.find("h2").text()).toBe("Guy's and St Thomas'");
        expect(wrapper.text()).toContain("GSTT · London");
        expect(wrapper.find("[data-test='drawer-heartbeat']").text()).toMatch(/heartbeat \d+s ago/);
    });

    it("carries no Trust kit section: the kit is downloaded from My Trust's settings (FLIP#2182)", () => {
        const wrapper = mount(TrustDetailCard, { props: { trust: deriveTrust(trust()) } });

        expect(wrapper.find("[data-test='trust-kit-section']").exists()).toBe(false);
        expect(wrapper.text()).not.toContain("Download kit");
    });

    it("lists one row per container and no banner when every service is healthy", () => {
        const wrapper = mount(TrustDetailCard, { props: { trust: deriveTrust(trust()) } });

        expect(wrapper.findAll("[data-test='container-row']")).toHaveLength(6);
        expect(wrapper.find("[data-test='drawer-banner']").exists()).toBe(false);
    });

    describe("fl-client rows (FLIP#2182)", () => {
        // The host derives the row with the FL status, as Connection Status and My Trust do.
        const withClient = (nets?: IFLStatus[]) => {
            const reported = trust();
            reported.services!["fl-client"] = {
                status: "unknown",
                version: "v0.15.0",
                response_ms: null,
                job_mode: "pods"
            };

            return deriveTrust(reported, Date.now(), nets);
        };
        // A net as GET /fl/status reports it: `status` is the hub's word for this trust's client on that net, and
        // `null` a net whose FL server did not answer (listed offline, with no clients).
        const net = (
            name: string,
            status: "CONNECTED" | "no_jobs" | "DISCONNECTED" | "no_reply" | null,
            backend: "flower" | "nvflare" = "flower"
        ): IFLStatus => ({
            name,
            fl_backend: backend,
            online: status !== null,
            clients: status === null
                ? []
                : [{
                    name: "Guy's and St Thomas'",
                    code: "GSTT",
                    online: status !== "DISCONNECTED" && status !== "no_reply",
                    status
                }]
        });
        const flRows = (wrapper: ReturnType<typeof mount>) => wrapper.findAll("[data-service^='fl-client']");
        const summary = (wrapper: ReturnType<typeof mount>) => flRows(wrapper).map(r => [
            r.find("[data-test='fl-client-label']").text(),
            r.find("[data-test='container-chip']").text()
        ]);

        it("is one service row per net, with its tag, backend and job mode", () => {
            const wrapper = mount(TrustDetailCard, { props: { trust: withClient([net("net-1", "no_jobs", "nvflare"), net("net-2", "CONNECTED")]) } });

            expect(wrapper.findAll("[data-test='container-row']")).toHaveLength(8);
            expect(wrapper.text()).toContain("Services · 8");
            expect(summary(wrapper)).toEqual([["fl-client (net-1)", "Healthy"], ["fl-client (net-2)", "Healthy"]]);
            const [first, second] = flRows(wrapper);
            expect(first.find("[data-test='fl-client-role']").text()).toBe("NVIDIA FLARE · a pod per job");
            expect(second.find("[data-test='fl-client-role']").text()).toBe("Flower · a pod per job");
            expect(first.find("[data-test='fl-client-version']").text()).toBe("v0.15.0");
        });

        it.each([
            // Every trust is expected on every net (one kit slot, provisioned on each; the scheduler may pick any
            // net), so a net whose server does not know the client is a fault: that net's jobs cannot include it.
            [[net("net-1", "CONNECTED"), net("net-2", "no_reply")],
                [["fl-client (net-1)", "Healthy"], ["fl-client (net-2)", "Down"]]],
            // Known but gone (a Flower SuperNode that registered, then left).
            [[net("net-1", "CONNECTED"), net("net-2", "DISCONNECTED")],
                [["fl-client (net-1)", "Healthy"], ["fl-client (net-2)", "Down"]]],
            // A server that did not answer says nothing either way.
            [[net("net-1", null), net("net-2", "no_reply")],
                [["fl-client (net-1)", "No data"], ["fl-client (net-2)", "Down"]]],
            // Without the FL status, one row for the client.
            [[], [["fl-client", "No data"]]]
        ])("reads the nets %# as %j", (nets, rows) => {
            const wrapper = mount(TrustDetailCard, { props: { trust: withClient(nets) } });

            expect(summary(wrapper)).toEqual(rows);
        });

        it("degrades the trust and counts the down fl-client in the banner", () => {
            const wrapper = mount(TrustDetailCard, { props: { trust: withClient([net("net-1", "CONNECTED"), net("net-2", "no_reply")]) } });

            expect(wrapper.text()).toContain("Degraded");
            expect(wrapper.find("[data-test='drawer-banner']").text()).toContain("1 service affecting the Trust.");
        });

        it("names no backend without the FL status", () => {
            const bare = mount(TrustDetailCard, { props: { trust: withClient() } });

            expect(bare.find("[data-test='fl-client-role']").text()).toBe("Federated learning client · a pod per job");
        });

        it("is absent until the trust reports an FL client", () => {
            const wrapper = mount(TrustDetailCard, { props: { trust: deriveTrust(trust(), Date.now(), [net("net-1", "no_reply")]) } });

            expect(flRows(wrapper)).toHaveLength(0);
            // Nor can a client it never reported degrade it.
            expect(wrapper.text()).toContain("Online");
            expect(wrapper.findAll("[data-test='container-row']")).toHaveLength(6);
        });
    });

    it("shows the issue banner when a service is down", () => {
        const wrapper = mount(TrustDetailCard, { props: { trust: deriveTrust(trust("down")) } });

        expect(wrapper.find("[data-test='drawer-banner']").exists()).toBe(true);
    });

    it("lets the host replace the title and fill the header's action slot", () => {
        const wrapper = mount(TrustDetailCard, {
            props: { trust: deriveTrust(trust()) },
            slots: {
                title: () => h("h3", { "data-test": "custom-title" }, "Custom"),
                actions: () => h("button", { "data-test": "custom-action" }, "x")
            }
        });

        expect(wrapper.find("[data-test='custom-title']").exists()).toBe(true);
        expect(wrapper.find("h2").exists()).toBe(false);
        expect(wrapper.find("[data-test='custom-action']").exists()).toBe(true);
    });
});
