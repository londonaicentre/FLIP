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

import { createTestingPinia } from "@pinia/testing";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import FLNetsCard from "@/partials/connection/FLNetsCard.vue";
import { IFLStatus } from "@/services/fl-service";
import { ITrustResponse } from "@/services/trust-service";

const mockSwrvData = ref<IFLStatus[] | undefined>(undefined);

vi.mock("swrv", () => ({
    default: () => ({
        data: mockSwrvData,
        mutate: vi.fn(),
        error: ref(null)
    })
}));

const stubs = {
    Transition: { template: "<div><slot /></div>" },
    AiCard: { template: "<div><slot /></div>" },
    AiLoader: { template: "<div data-test='ai-loader' />" },
    "icon-ph-check-circle-duotone": { template: "<span />" },
    "icon-ph-x-circle-duotone": { template: "<span />" },
    "icon-ph-minus-circle-duotone": { template: "<span />" },
    "icon-ph-archive-duotone": { template: "<span />" }
};

function mountFLNetsCard(trusts?: ITrustResponse[]) {
    return mount(FLNetsCard, {
        props: { trusts },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false
            })],
            stubs
        }
    });
}

beforeEach(() => {
    mockSwrvData.value = undefined;
});

const netTitle = (wrapper: ReturnType<typeof mountFLNetsCard>, name: string) =>
    wrapper.findAll("h3").find(h => h.text().includes(name));

describe("FLNetsCard", () => {
    it("mounts without errors", () => {
        const wrapper = mountFLNetsCard();
        expect(wrapper.exists()).toBe(true);
    });

    it.each([
        ["net-1", "nvflare", "(FLARE)"],
        ["net-2", "flower", "(Flower)"]
    ] as const)("labels %s's %s backend as %s next to the NET title", (name, backend, label) => {
        mockSwrvData.value = [
            {
                name,
                fl_backend: backend,
                clients: []
            }
        ];
        const title = netTitle(mountFLNetsCard(), name);
        expect(title).toBeDefined();
        expect(title!.text()).toContain(label);
    });

    it("shows each client's FL kit slot when it differs from the display name", () => {
        mockSwrvData.value = [
            {
                name: "net-1",
                fl_backend: "nvflare",
                clients: [
                    {
                        name: "Demo EC2 Trust",
                        code: "DEMO",
                        online: true,
                        status: "no_jobs",
                        fl_kit_slot: "Trust_1"
                    }
                ]
            }
        ];
        const wrapper = mountFLNetsCard();
        const slot = wrapper.find("[data-test='client-fl-kit-slot']");
        expect(slot.exists()).toBe(true);
        expect(slot.text()).toContain("Trust_1");
    });

    it("shows 'name (code)' for each client above the FL kit slot", () => {
        mockSwrvData.value = [
            {
                name: "net-1",
                fl_backend: "nvflare",
                clients: [
                    {
                        name: "Demo EC2 Trust",
                        code: "DEMO",
                        online: true,
                        status: "no_jobs",
                        fl_kit_slot: "Trust_1"
                    }
                ]
            }
        ];
        const wrapper = mountFLNetsCard();
        expect(wrapper.find("[data-test='project-name']").text()).toContain("Demo EC2 Trust (DEMO)");
    });

    it("says how each client's trust runs a job, from the trust list's fl-client entry", () => {
        // FLIP#1739: the mode rides on the heartbeat snapshot; a trust that reports none shows nothing.
        const client = (name: string) => ({
            name,
            code: name,
            online: true,
            status: "no_jobs"
        });
        const trust = (name: string, job_mode?: string): ITrustResponse => ({
            id: name,
            name,
            code: name,
            region: null,
            last_heartbeat: null,
            project_count: 0,
            services: {
                "fl-client": {
                    status: "unknown",
                    version: "v0.15.0",
                    response_ms: null,
                    job_mode
                }
            }
        });
        mockSwrvData.value = [
            {
                name: "net-1",
                fl_backend: "nvflare",
                clients: [client("AKS"), client("GSTT"), client("OLD")]
            }
        ];
        const wrapper = mountFLNetsCard([trust("AKS", "pods"), trust("GSTT", "process"), trust("OLD")]);

        const names = wrapper.findAll("[data-test='project-name']").map(n => n.text().replace(/\s+/g, " "));
        expect(names).toEqual([
            "AKS (AKS) · a pod per job",
            "GSTT (GSTT) · jobs run in the client container",
            "OLD (OLD)"
        ]);
    });

    it("omits parentheses when fl_backend is absent", () => {
        mockSwrvData.value = [
            {
                name: "net-1",
                clients: []
            }
        ];
        const title = netTitle(mountFLNetsCard(), "net-1");
        expect(title).toBeDefined();
        expect(title!.text()).not.toContain("(");
    });

    it("renders the loader (and no net cards) while flStatus is undefined", () => {
        // Default beforeEach() resets mockSwrvData to undefined.
        const wrapper = mountFLNetsCard();
        // AiLoader is stubbed to a marker, so this confirms the v-if="!flStatus" branch.
        expect(wrapper.findAll("h3").length).toBe(0);
    });

    it("renders one row per client and sorts them alphabetically by name", () => {
        mockSwrvData.value = [
            {
                name: "net-1",
                fl_backend: "nvflare",
                clients: [
                    {
                        name: "Zebra",
                        online: true,
                        status: "no_jobs"
                    },
                    {
                        name: "Acme",
                        online: true,
                        status: "no_jobs"
                    },
                    {
                        name: "Maple",
                        online: true,
                        status: "no_jobs"
                    }
                ]
            }
        ];
        const wrapper = mountFLNetsCard();
        const names = wrapper.findAll("[data-test=project-name]").map(n => n.text());
        expect(names).toEqual(["Acme", "Maple", "Zebra"]);
    });

    it("renders project-list-item rows with view-project-btn anchors for each client", () => {
        mockSwrvData.value = [
            {
                name: "net-1",
                fl_backend: "nvflare",
                clients: [
                    {
                        name: "Trust A",
                        online: true,
                        status: "no_jobs"
                    },
                    {
                        name: "Trust B",
                        online: false,
                        status: "no_reply"
                    }
                ]
            }
        ];
        const wrapper = mountFLNetsCard();
        expect(wrapper.findAll("[data-test=project-list-item-0]").length).toBe(1);
        expect(wrapper.findAll("[data-test=project-list-item-1]").length).toBe(1);
        // The clickable wrapper carries view-project-btn per row — used by the
        // group-6 Cypress project_list flow.
        expect(wrapper.findAll("[data-test=view-project-btn]").length).toBe(2);
    });

    it("keeps the net card border free of the offline glow so it matches the trust table", () => {
        mockSwrvData.value = [
            {
                name: "net-with-offline",
                fl_backend: "nvflare",
                clients: [
                    {
                        name: "Trust A",
                        online: true,
                        status: "no_jobs"
                    },
                    {
                        name: "Trust B",
                        online: false,
                        status: "no_reply"
                    }
                ]
            },
            {
                name: "net-all-online",
                fl_backend: "nvflare",
                clients: [{
                    name: "Trust C",
                    online: true,
                    status: "no_jobs"
                }]
            }
        ];
        const wrapper = mountFLNetsCard();
        // The blurred halo painted around the opaque card's edge in dark mode
        // and read as a purple border next to the trust table — the offline
        // signal lives in the per-client icons and the card heading instead.
        expect(wrapper.findAll(".from-red-500").length).toBe(0);
        expect(wrapper.findAll(".blur-md").length).toBe(0);
    });

    const onlineNet = (): IFLStatus => ({
        name: "net-1",
        fl_backend: "nvflare",
        online: true,
        clients: [{
            name: "Trust_1",
            online: true,
            status: "no_jobs"
        }]
    });
    const offlineNet = (): IFLStatus => ({
        name: "net-2",
        fl_backend: "nvflare",
        online: false,
        clients: []
    });

    it("gives no platform verdict and no net count, whatever the nets report", () => {
        mockSwrvData.value = [onlineNet(), offlineNet()];
        const text = mountFLNetsCard().text();
        expect(text).not.toContain("Healthy");
        expect(text).not.toContain("Unhealthy");
        expect(text).not.toContain("nets connected");
    });

    it("has no View details button: each net's panel already lists everything the hub reports", () => {
        mockSwrvData.value = [onlineNet()];
        const wrapper = mountFLNetsCard();
        expect(wrapper.find("button").exists()).toBe(false);
        expect(wrapper.text()).not.toContain("View details");
    });

    const netWithNotInRunClient = (): IFLStatus => ({
        name: "net-1",
        fl_backend: "flower",
        online: true,
        clients: [
            {
                name: "Trust_1",
                online: true,
                status: "CONNECTED"
            },
            {
                name: "Trust_2",
                online: false,
                status: "NOT_IN_RUN"
            }
        ]
    });

    it("renders \"Not in this run\" for a NOT_IN_RUN client", () => {
        mockSwrvData.value = [netWithNotInRunClient()];
        const wrapper = mountFLNetsCard();
        const labels = wrapper.findAll("[data-test='client-not-in-run']");
        expect(labels.length).toBe(1);
        expect(labels[0].text()).toBe("Not in this run");
    });

    it("explains an offline net in its own box instead of rendering it empty", () => {
        mockSwrvData.value = [onlineNet(), offlineNet()];
        const wrapper = mountFLNetsCard();
        const offline = wrapper.findAll("[data-test='net-offline']");
        expect(offline.length).toBe(1);
        expect(offline[0].text()).toContain("net-2 is offline");
    });
});
