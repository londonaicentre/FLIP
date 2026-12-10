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
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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

const mockGetNetDetailedStatus = vi.fn();

vi.mock("@/services/fl-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/fl-service")>();

    return {
        ...actual,
        getNetDetailedStatus: (...args: unknown[]) => mockGetNetDetailedStatus(...args)
    };
});

const stubs = {
    Transition: { template: "<div><slot /></div>" },
    AiCard: { template: "<div><slot /></div>" },
    // AiCommand only renders its body when `open` is true; we mirror that
    // so tests can observe the details flyout opening/closing.
    AiCommand: {
        name: "AiCommand",
        props: ["open"],
        emits: ["close"],
        template: "<div data-test='ai-command' :data-open='open'><slot /></div>"
    },
    AiAlert: {
        props: ["variant", "text"],
        template: "<div data-test='ai-alert' :data-variant='variant'>{{ text }}</div>"
    },
    AiLoader: { template: "<div data-test='ai-loader' />" },
    AiButton: { template: "<button @click='$emit(\"click\", $event)'><slot /></button>" },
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
            stubs,
            directives: { highlightjs: () => {} }
        }
    });
}

beforeEach(() => {
    mockSwrvData.value = undefined;
    mockGetNetDetailedStatus.mockReset();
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

    describe("net details flyout", () => {
        it("opens the AiCommand and renders the JSON payload on successful fetch", async () => {
            mockSwrvData.value = [{
                name: "net-1",
                fl_backend: "nvflare",
                clients: [{
                    name: "Trust A",
                    online: true,
                    status: "no_jobs"
                }]
            }];
            mockGetNetDetailedStatus.mockResolvedValue({
                status: "OK",
                clients: ["Trust A"]
            });

            const wrapper = mountFLNetsCard();
            const detailsBtn = wrapper.findAll("button").find(b => b.text().includes("View details"))!;
            await detailsBtn.trigger("click");
            await vi.waitFor(() =>
                expect(mockGetNetDetailedStatus).toHaveBeenCalledWith("/fl/net-1/status")
            );

            const command = wrapper.find("[data-test='ai-command']");
            expect(command.attributes("data-open")).toBe("true");
            expect(command.text()).toContain("\"status\": \"OK\"");
        });

        it("renders an error alert when the detailed fetch rejects", async () => {
            mockSwrvData.value = [{
                name: "net-1",
                clients: [{
                    name: "Trust A",
                    online: true,
                    status: "no_jobs"
                }]
            }];
            mockGetNetDetailedStatus.mockRejectedValue(new Error("nope"));

            const wrapper = mountFLNetsCard();
            const detailsBtn = wrapper.findAll("button").find(b => b.text().includes("View details"))!;
            await detailsBtn.trigger("click");
            await vi.waitFor(() => expect(mockGetNetDetailedStatus).toHaveBeenCalled());
            // Let the rejected promise settle.
            await Promise.resolve();
            await Promise.resolve();

            const alert = wrapper.find("[data-test='ai-alert']");
            expect(alert.exists()).toBe(true);
            expect(alert.attributes("data-variant")).toBe("error");
        });

        it("closes the flyout and clears the cached details + error after 500ms on close", async () => {
            vi.useFakeTimers();
            try {
                mockSwrvData.value = [{
                    name: "net-1",
                    clients: [{
                        name: "Trust A",
                        online: true,
                        status: "no_jobs"
                    }]
                }];
                mockGetNetDetailedStatus.mockResolvedValue({ status: "OK" });

                const wrapper = mountFLNetsCard();
                const detailsBtn = wrapper.findAll("button").find(b => b.text().includes("View details"))!;
                await detailsBtn.trigger("click");

                // Drain the resolved promise queue so the JSON renders before close.
                await vi.runAllTicks();
                await Promise.resolve();
                await Promise.resolve();

                const command = wrapper.findComponent({ name: "AiCommand" });
                await command.vm.$emit("close");
                // Synchronously the flyout closes; the cache wipe waits 500ms.
                expect(wrapper.find("[data-test='ai-command']").attributes("data-open")).toBe("false");

                vi.advanceTimersByTime(600);
                await vi.runAllTicks();

                // After the wipe the body section that renders the JSON is gone.
                expect(wrapper.text()).not.toContain("\"status\": \"OK\"");
            } finally {
                vi.useRealTimers();
            }
        });
    });

    describe("reopening the details flyout", () => {
        const twoNets = () => {
            mockSwrvData.value = ["net-1", "net-2"].map(name => ({
                name,
                fl_backend: "nvflare",
                clients: [{
                    name: "Trust A",
                    online: true,
                    status: "no_jobs"
                }]
            }));
        };
        const open = async (wrapper: ReturnType<typeof mountFLNetsCard>, index: number) => {
            await wrapper.findAll("button").filter(b => b.text().includes("View details"))[index].trigger("click");
            await flushPromises();
        };

        beforeEach(() => {
            vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        });

        afterEach(() => {
            vi.useRealTimers();
        });

        it("shows the second net when it is opened within 500 ms of closing the first", async () => {
            twoNets();
            mockGetNetDetailedStatus.mockImplementation((path: string) => Promise.resolve({ net: path }));
            const wrapper = mountFLNetsCard();

            await open(wrapper, 0);
            await wrapper.findComponent({ name: "AiCommand" }).vm.$emit("close");
            vi.advanceTimersByTime(200);
            await open(wrapper, 1);
            vi.advanceTimersByTime(600);
            await flushPromises();

            const command = wrapper.find("[data-test='ai-command']");
            expect(command.attributes("data-open")).toBe("true");
            expect(command.text()).toContain("\"net\": \"/fl/net-2/status\"");
            expect(command.text()).not.toContain("net-1");
        });

        it("drops the first net's answer when it arrives after the second net was opened", async () => {
            twoNets();
            const firstAnswers: ((value: unknown) => void)[] = [];
            mockGetNetDetailedStatus.mockImplementation((path: string) => (path === "/fl/net-1/status"
                ? new Promise(resolve => { firstAnswers.push(resolve); })
                : Promise.resolve({ net: "net-2" })));
            const wrapper = mountFLNetsCard();

            await open(wrapper, 0);
            await wrapper.findComponent({ name: "AiCommand" }).vm.$emit("close");
            await open(wrapper, 1);
            firstAnswers.forEach(answer => answer({ net: "net-1" }));
            await flushPromises();

            const command = wrapper.find("[data-test='ai-command']");
            expect(command.text()).toContain("\"net\": \"net-2\"");
            expect(command.text()).not.toContain("\"net\": \"net-1\"");
        });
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

    describe("platform health heading", () => {
        const heading = (wrapper: ReturnType<typeof mountFLNetsCard>) => wrapper.find("h3").text();

        it("reads Healthy when every net is online and every client is online", () => {
            mockSwrvData.value = [onlineNet()];
            const wrapper = mountFLNetsCard();
            expect(heading(wrapper)).toContain("Healthy");
            expect(heading(wrapper)).not.toContain("Unhealthy");
        });

        it("reads Unhealthy when the hub reports a net offline, even though it lists no clients", () => {
            // An offline net arrives as online=false with clients=[]; an every() over an empty
            // client list is vacuously true, which used to render a down net as Healthy.
            mockSwrvData.value = [onlineNet(), offlineNet()];
            const wrapper = mountFLNetsCard();
            expect(heading(wrapper)).toContain("Unhealthy");
        });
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

    it("a NOT_IN_RUN client does not mark the net unhealthy", () => {
        mockSwrvData.value = [netWithNotInRunClient()];
        const wrapper = mountFLNetsCard();
        expect(wrapper.find("h3").text()).toContain("Healthy");
        expect(wrapper.find("h3").text()).not.toContain("Unhealthy");
    });

    it("explains an offline net in its own box instead of rendering it empty", () => {
        mockSwrvData.value = [onlineNet(), offlineNet()];
        const wrapper = mountFLNetsCard();
        const offline = wrapper.findAll("[data-test='net-offline']");
        expect(offline.length).toBe(1);
        expect(offline[0].text()).toContain("net-2 is offline");
    });
});
