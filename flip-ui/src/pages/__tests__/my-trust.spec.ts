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
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import TrustKitSection from "@/partials/connection/TrustKitSection.vue";
import type { ICreatedTrust } from "@/services/admin-trusts-service";
import type { IAutoUpgrade, ITrustDecision } from "@/services/trust-service";
import { useTrustStore } from "@/store/trusts";

import MyTrustPage from "../my-trust.vue";

const trustsRef = ref<unknown[] | undefined>(undefined);
const decisionsRef = ref<ITrustDecision[] | undefined>(undefined);
const decisionsErrorRef = ref<unknown>(null);
const mutateDecisions = vi.fn();
const autoUpgradeRef = ref<IAutoUpgrade | undefined>(undefined);
const autoUpgradeErrorRef = ref<unknown>(null);
const mutateAutoUpgrade = vi.fn();
const kitStatusRef = ref<Record<string, unknown> | undefined>(undefined);
const flStatusRef = ref<unknown[] | undefined>(undefined);
const requestedKeys: (string | null)[] = [];

// The page reads ?trust= and ?settings= once, at setup.
const routerState = vi.hoisted(() => ({ query: {} as Record<string, string> }));
vi.mock("vue-router", () => ({ useRoute: () => routerState }));

// Each key's fetcher, so a test can check what the page would ask the hub.
const fetchers = new Map<string, () => unknown>();

vi.mock("swrv", () => ({
    default: (keyFn: () => string | null, fetcher?: () => unknown) => {
        const key = typeof keyFn === "function" ? keyFn() : keyFn;
        requestedKeys.push(key);
        if (key !== null && fetcher) fetchers.set(key, fetcher);
        // A null key fetches nothing, as in swrv itself.
        if (key === null) {
            return {
                data: ref(undefined),
                mutate: vi.fn(),
                error: ref(null)
            };
        }
        if (typeof key === "string" && key.includes("/decisions")) {
            return {
                data: decisionsRef,
                mutate: mutateDecisions,
                error: decisionsErrorRef
            };
        }
        if (typeof key === "string" && key.includes("/auto-upgrade")) {
            return {
                data: autoUpgradeRef,
                mutate: mutateAutoUpgrade,
                error: autoUpgradeErrorRef
            };
        }
        if (typeof key === "string" && key.endsWith("/kit")) {
            return {
                data: kitStatusRef,
                mutate: vi.fn(),
                error: ref(null)
            };
        }
        if (key === "fl/status") {
            return {
                data: flStatusRef,
                mutate: vi.fn(),
                error: ref(null)
            };
        }
        if (key === "hub-health") {
            return {
                data: ref({ version: "v0.9.0" }),
                mutate: vi.fn(),
                error: ref(null)
            };
        }

        return {
            data: trustsRef,
            mutate: vi.fn(),
            error: ref(null)
        };
    }
}));

const mockApproveProject = vi.fn();
vi.mock("@/services/project-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/project-service")>();

    return {
        ...actual,
        approveProject: (...args: unknown[]) => mockApproveProject(...args)
    };
});

const mockUpdateAutoUpgrade = vi.fn();
const mockClearAutoUpgradeFailure = vi.fn();
const mockGetTrustKitStatus = vi.fn();
vi.mock("@/services/trust-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/trust-service")>();

    return {
        ...actual,
        updateAutoUpgrade: (...args: unknown[]) => mockUpdateAutoUpgrade(...args),
        clearAutoUpgradeFailure: (...args: unknown[]) => mockClearAutoUpgradeFailure(...args),
        getTrustKitStatus: (...args: unknown[]) => mockGetTrustKitStatus(...args)
    };
});

const mockSnackbarSuccess = vi.fn();
const mockSnackbarError = vi.fn();
const mockSnackbarWarning = vi.fn();
vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        success: (...args: unknown[]) => mockSnackbarSuccess(...args),
        error: (...args: unknown[]) => mockSnackbarError(...args),
        show: vi.fn(),
        warning: (...args: unknown[]) => mockSnackbarWarning(...args)
    }
}));

const mockViewProjects = vi.fn();
vi.mock("@/router", () => ({
    routeChange: { viewProjects: (...args: unknown[]) => mockViewProjects(...args) },
    default: { push: vi.fn() }
}));

const TRUST_ADMIN_OF = {
    id: "dta",
    code: "DTA",
    name: "Decision Trust A"
};

const pending = (overrides: Partial<ITrustDecision> = {}): ITrustDecision => ({
    projectId: "p1",
    projectName: "Spleen segmentation v2",
    description: "Federated spleen segmentation on portal-venous CT.",
    ownerName: "Demo Researcher",
    projectStatus: "STAGED",
    hasImaging: true,
    stagedAt: "2026-09-25T10:00:00.000Z",
    query: "SELECT person_id FROM omop.person LIMIT 10",
    cohort: {
        recordCount: 142,
        suppressed: false,
        error: null
    },
    status: "PENDING",
    decidedByName: null,
    decidedAt: null,
    decidedAs: null,
    canDecide: true,
    ...overrides
});

const stubs = {
    "router-link": {
        props: ["to"],
        template: "<a :data-to='to' v-bind='$attrs'><slot /></a>"
    },
    TrustDetailDrawer: {
        props: ["trust", "show", "hubVersion"],
        emits: ["close"],
        template: "<div v-if='show' data-test='health-drawer'><span data-test='health-name'>{{ trust?.name }}</span>"
            + "<button data-test='health-close' @click=\"$emit('close')\">Close</button></div>"
    },
    TrustSettingsDrawer: {
        props: ["show", "trustLabel"],
        emits: ["close"],
        template: "<div v-if='show' data-test='settings-drawer'><p data-test='settings-label'>{{ trustLabel }}</p><slot />"
            + "<button data-test='settings-close' @click=\"$emit('close')\">Close</button></div>"
    },
    TrustKitSection: {
        props: ["trust"],
        template: "<div data-test='kit-section'>{{ trust.code }}</div>"
    },
    AiConfirmModal: {
        props: ["dialog", "continueAction", "confirmationText", "title", "continueButtonText"],
        emits: ["close-modal"],
        template: `<div v-if="dialog" data-test="confirm-modal">
            <p data-test="confirm-text">{{ confirmationText }}</p>
            <button data-test="confirm-modal-btn" @click="continueAction">{{ continueButtonText }}</button>
            <button data-test="cancel-modal-btn" @click="$emit('close-modal')">Cancel</button>
        </div>`
    }
};

function mountPage(trustAdminOf: typeof TRUST_ADMIN_OF | null = TRUST_ADMIN_OF, permissions = ["CanCreateProjects"]) {
    return mount(MyTrustPage, {
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: {
                    auth: {
                        user: {
                            permissions,
                            trustAdminOf
                        }
                    }
                }
            })],
            stubs
        }
    });
}

beforeEach(() => {
    vi.clearAllMocks();
    requestedKeys.length = 0;
    routerState.query = {};
    kitStatusRef.value = undefined;
    flStatusRef.value = undefined;
    decisionsErrorRef.value = null;
    autoUpgradeRef.value = undefined;
    autoUpgradeErrorRef.value = null;
    trustsRef.value = [
        {
            id: "dta",
            name: "Decision Trust A",
            code: "DTA",
            region: "London",
            last_heartbeat: new Date().toISOString(),
            project_count: 2,
            services: {},
            services_updated_at: null
        }
    ];
    decisionsRef.value = [
        pending(),
        pending({
            projectId: "p2",
            projectName: "EHR risk prediction",
            status: "APPROVED",
            projectStatus: "APPROVED",
            decidedByName: "Ada Admin",
            decidedAt: "2026-09-01T12:00:00.000Z",
            decidedAs: "SITE"
        })
    ];
});

describe("My Trust", () => {
    it("is titled with the Trust's name, its code, region and the viewer's role beneath (FLIP#2182)", async () => {
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("h1").text()).toBe("Decision Trust A");
        expect(wrapper.findAll("[data-test='my-trust-meta'] span").map(s => s.text()))
            .toEqual(["DTA", "London", "You are this Trust's admin"]);
    });

    it("opens the node's side panel from the summary strip, and closes it", async () => {
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='health-drawer']").exists()).toBe(false);
        await wrapper.find("[data-test='summary-node']").trigger("click");

        expect(wrapper.find("[data-test='health-name']").text()).toBe("Decision Trust A");

        await wrapper.find("[data-test='health-close']").trigger("click");
        expect(wrapper.find("[data-test='health-drawer']").exists()).toBe(false);
    });

    it("asks for the kit status of the trust on show, for the gear's dot", async () => {
        mountPage();
        await nextTick();

        fetchers.get("/trust/dta/kit")?.();

        expect(mockGetTrustKitStatus).toHaveBeenCalledWith("dta");
    });

    it("closes Trust settings", async () => {
        routerState.query = { settings: "1" };
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='settings-close']").trigger("click");

        expect(wrapper.find("[data-test='settings-drawer']").exists()).toBe(false);
    });

    it("puts an fl-client dot per net beside the service dots in the strip", async () => {
        trustsRef.value = [{
            ...(trustsRef.value as Record<string, unknown>[])[0],
            services: {
                "fl-client": {
                    status: "unknown",
                    version: "v0.16.2",
                    response_ms: null,
                    job_mode: "process"
                }
            }
        }];
        flStatusRef.value = [{
            name: "net-1",
            fl_backend: "nvflare",
            online: true,
            clients: [{
                name: "Decision Trust A",
                code: "DTA",
                online: false,
                status: "no_reply"
            }]
        }];
        const wrapper = mountPage();
        await nextTick();

        const dots = wrapper.findAll("[data-test='summary-fl-client-dot']");
        expect(dots.map(d => d.attributes("title"))).toEqual(["fl-client (net-1) · down"]);
        expect(wrapper.find("[data-test='summary-node']").attributes("aria-label")).toContain("1 services affected");
    });

    it("opens Trust settings, the kit first, from the gear and from the release", async () => {
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='settings-drawer']").exists()).toBe(false);
        await wrapper.find("[data-test='settings-btn']").trigger("click");
        expect(wrapper.find("[data-test='settings-label']").text()).toBe("Decision Trust A · DTA");
        expect(wrapper.find("[data-test='kit-section']").text()).toBe("DTA");

        const other = mountPage();
        await nextTick();
        await other.find("[data-test='summary-release']").trigger("click");
        expect(other.find("[data-test='settings-drawer']").exists()).toBe(true);
    });

    it("opens Trust settings at once when sent with ?settings=1", async () => {
        routerState.query = { settings: "1" };
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='settings-drawer']").exists()).toBe(true);
    });

    it.each([
        [{ update_available: true }, null, true],
        [{ update_available: false }, null, false],
        [{ update_available: false }, {
            state: "FAILED",
            enabled: true
        }, true],
        [{ update_available: false }, {
            state: "PENDING",
            enabled: false
        }, true],
        [{ update_available: false }, {
            state: "PENDING",
            enabled: true
        }, false]
    ])("marks the gear when the kit is %j and the upgrade %j", async (kit, upgrade, marked) => {
        kitStatusRef.value = kit;
        autoUpgradeRef.value = upgrade
            ? {
                agentSeen: true,
                targetRelease: "v1.3.0",
                currentRelease: "v1.2.0",
                windowStart: null,
                windowEnd: null,
                timezone: null,
                blockers: [],
                blockerDetail: null,
                pendingSince: null,
                lastAttempt: null,
                lastChange: null,
                ...upgrade
            } as IAutoUpgrade
            : undefined;
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='settings-attention']").exists()).toBe(marked);
    });

    it("sends anyone who is not a Trust Admin back to Projects", async () => {
        mountPage(null);
        await flushPromises();

        expect(mockViewProjects).toHaveBeenCalled();
    });

    it("counts each section beside its heading", async () => {
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='pending-heading']").text()).toContain("Awaiting your decision");
        expect(wrapper.find("[data-test='pending-count']").text()).toBe("1");
        expect(wrapper.find("[data-test='decided-count']").text()).toBe("1");
    });

    it("shows a pending request as a card with its facts, a query link and the decision buttons", async () => {
        const wrapper = mountPage();
        await nextTick();

        const card = wrapper.find("[data-test='pending-list'] [data-test='request-card']");
        expect(card.text()).toContain("Spleen segmentation v2");
        expect(card.text()).toContain("Demo Researcher · staged");
        expect(card.text()).toContain("Awaiting decision");
        expect(card.find("[data-test='request-cohort']").text()).toBe("142");
        expect(card.find("[data-test='request-imaging']").text()).toBe("Yes");
        expect(card.find("[data-test='imaging-notice']").text()).toContain(
            "Approving starts the imaging pull from PACS to XNAT."
        );
        // The query is a link to the project's cohort-query page, not inline SQL.
        expect(card.find("pre").exists()).toBe(false);
        expect(card.find("[data-test='view-query-btn']").attributes("data-to")).toBe("/project/p1/cohort-query");
        expect(card.find("[data-test='approve-btn']").exists()).toBe(true);
        expect(card.find("[data-test='decline-btn']").exists()).toBe(true);
    });

    it("has no imaging notice for a tabular project", async () => {
        decisionsRef.value = [pending({ hasImaging: false })];
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='request-imaging']").text()).toBe("No");
        expect(wrapper.find("[data-test='imaging-notice']").exists()).toBe(false);
    });

    it.each([
        [null, "—", "not reported"],
        [{
            recordCount: 0,
            suppressed: true,
            error: null
        }, "—", "below the disclosure threshold"],
        [{
            recordCount: null,
            suppressed: false,
            error: "boom"
        }, "—", "query failed"]
    ])("reports a cohort of %j as %s %s", async (cohort, value, note) => {
        decisionsRef.value = [pending({ cohort })];
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='request-cohort']").text()).toBe(value);
        expect(wrapper.find("[data-test='request-cohort-note']").text()).toBe(note);
    });

    it("lists decided projects as table rows toned by their decision", async () => {
        const wrapper = mountPage();
        await nextTick();

        const row = wrapper.find("[data-test='decided-list'] [data-test='decision-row']");
        expect(row.text()).toContain("EHR risk prediction");
        expect(row.find("[data-test='decision-pill']").text()).toBe("Approved");
        expect(row.text()).toContain("Ada Admin");
    });

    it("filters past decisions by outcome, with a count on each chip", async () => {
        decisionsRef.value = [
            pending({
                projectId: "a1",
                projectName: "Approved one",
                status: "APPROVED",
                decidedByName: "Ada Admin",
                decidedAt: "2026-09-01T12:00:00.000Z"
            }),
            pending({
                projectId: "d1",
                projectName: "Declined one",
                status: "DECLINED",
                decidedByName: "Ada Admin",
                decidedAt: "2026-09-02T12:00:00.000Z"
            })
        ];
        const wrapper = mountPage();
        await nextTick();

        const chip = (key: string) => wrapper.find(`[data-test='decision-filter-${key}']`);
        expect(chip("all").text()).toBe("All 2");
        expect(chip("approved").text()).toBe("Approved 1");
        expect(chip("declined").text()).toBe("Declined 1");
        // Nothing was closed at upgrade, so there is no "Not approved" chip.
        expect(chip("closed").exists()).toBe(false);
        expect(chip("all").attributes("aria-pressed")).toBe("true");

        await chip("declined").trigger("click");

        expect(chip("declined").attributes("aria-pressed")).toBe("true");
        const rows = wrapper.findAll("[data-test='decision-row']");
        expect(rows).toHaveLength(1);
        expect(rows[0].text()).toContain("Declined one");
    });

    it("shows a trust closed at upgrade as not approved rather than declined", async () => {
        decisionsRef.value = [pending({
            projectId: "p9",
            projectName: "Legacy project",
            status: "DECLINED",
            projectStatus: "APPROVED"
        })];
        const wrapper = mountPage();
        await nextTick();

        const row = wrapper.find("[data-test='decision-row']");
        expect(row.find("[data-test='decision-pill']").text()).toBe("Not approved");
        expect(row.text()).toContain("No decision recorded");
    });

    it("expands a decided row to its description and a link to the query", async () => {
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='decision-row-toggle']").trigger("click");

        const details = wrapper.find("[data-test='decision-details']");
        expect(details.text()).toContain("Federated spleen segmentation");
        expect(details.find("[data-test='view-query-btn']").attributes("data-to")).toBe("/project/p2/cohort-query");
    });

    it("approves only for this trust after confirming, then refreshes the list", async () => {
        mockApproveProject.mockResolvedValue({ projectStatus: "APPROVED" });
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='approve-btn']").trigger("click");
        expect(wrapper.find("[data-test='confirm-text']").text()).toContain(
            "Approve Spleen segmentation v2 for Decision Trust A?"
        );
        await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
        await flushPromises();

        expect(mockApproveProject).toHaveBeenCalledWith("/projects/p1/approve", {
            approved: ["dta"],
            declined: []
        });
        expect(mutateDecisions).toHaveBeenCalled();
        expect(mockSnackbarSuccess).toHaveBeenCalled();
    });

    it("records nothing when the confirmation is cancelled", async () => {
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='approve-btn']").trigger("click");
        await wrapper.find("[data-test='cancel-modal-btn']").trigger("click");

        expect(wrapper.find("[data-test='confirm-modal']").exists()).toBe(false);
        expect(mockApproveProject).not.toHaveBeenCalled();
    });

    it("says the decision was not saved when the request fails, and closes the confirmation", async () => {
        mockApproveProject.mockRejectedValue(new Error("Network Error"));
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='decline-btn']").trigger("click");
        await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
        await flushPromises();

        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Decision not saved" }));
        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
        expect(mutateDecisions).not.toHaveBeenCalled();
        expect(wrapper.find("[data-test='confirm-modal']").exists()).toBe(false);
    });

    it("declines only for this trust after confirming", async () => {
        mockApproveProject.mockResolvedValue({ projectStatus: "STAGED" });
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='decline-btn']").trigger("click");
        await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
        await flushPromises();

        expect(mockApproveProject).toHaveBeenCalledWith("/projects/p1/approve", {
            approved: [],
            declined: ["dta"]
        });
    });

    it("shows the empty-state card when nothing awaits a decision", async () => {
        decisionsRef.value = [];
        const wrapper = mountPage();
        await nextTick();

        const empty = wrapper.find("[data-test='nothing-pending']");
        expect(empty.text()).toContain("There are no requests awaiting your decision");
        expect(empty.text()).toContain("New project requests for this Trust will appear here.");
        expect(wrapper.find("[data-test='pending-list']").exists()).toBe(false);
        expect(wrapper.find("[data-test='pending-count']").text()).toBe("0");
    });

    it("does not claim an empty queue while the decisions are still loading", async () => {
        decisionsRef.value = undefined;
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='nothing-pending']").exists()).toBe(false);
        expect(wrapper.find("[data-test='decisions-loading']").exists()).toBe(true);
    });

    it("says the decisions could not be loaded instead of showing an empty queue", async () => {
        decisionsRef.value = undefined;
        decisionsErrorRef.value = new Error("403");
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.find("[data-test='nothing-pending']").exists()).toBe(false);
        expect(wrapper.find("[data-test='decisions-error']").text()).toContain("could not be loaded");
    });

    it("warns when approval could not start imaging at this trust", async () => {
        mockApproveProject.mockResolvedValue({
            projectStatus: "APPROVED",
            successful: false,
            details: [{
                trust: "Decision Trust A",
                success: false,
                message: "boom"
            }]
        });
        const wrapper = mountPage();
        await nextTick();

        await wrapper.find("[data-test='approve-btn']").trigger("click");
        await wrapper.find("[data-test='confirm-modal-btn']").trigger("click");
        await flushPromises();

        expect(mockSnackbarWarning).toHaveBeenCalled();
        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
    });
    describe("automatic upgrades", () => {
        const autoUpgrade = (overrides: Partial<IAutoUpgrade> = {}): IAutoUpgrade => ({
            enabled: true,
            agentSeen: true,
            targetRelease: "v1.3.0",
            currentRelease: "v1.2.0",
            windowStart: null,
            windowEnd: null,
            timezone: null,
            state: "PENDING",
            blockers: ["JOBS_RUNNING"],
            blockerDetail: null,
            pendingSince: "2026-10-20T09:00:00.000Z",
            lastAttempt: null,
            lastChange: null,
            ...overrides
        });

        // The section lives in Trust settings; open it on arrival, as Add Trust's link does.
        beforeEach(() => {
            routerState.query = { settings: "1" };
        });

        it("renders no card when the hub does not answer for auto-upgrade", async () => {
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-card']").exists()).toBe(false);
        });

        it("shows both releases and why a pending upgrade is waiting", async () => {
            autoUpgradeRef.value = autoUpgrade();
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-current']").text()).toBe("v1.2.0");
            expect(wrapper.find("[data-test='auto-upgrade-target']").text()).toBe("v1.3.0");
            expect(wrapper.find("[data-test='auto-upgrade-status']").attributes("data-state")).toBe("pending");
            expect(wrapper.find("[data-test='auto-upgrade-blockers']").text()).toContain("training job");
        });

        it("names who last changed the setting, and says when it was FLIP support (FLIP#2177)", async () => {
            autoUpgradeRef.value = autoUpgrade({
                lastChange: {
                    by: "Ada Admin",
                    at: "2026-11-30T22:31:00.000Z",
                    actedAs: "HUB"
                }
            });
            const wrapper = mountPage();
            await nextTick();

            const line = wrapper.find("[data-test='auto-upgrade-last-change']").text();
            expect(line).toContain("Ada Admin");
            expect(line).toContain("(FLIP support)");
        });

        it("shows no change line for a setting nobody has changed", async () => {
            autoUpgradeRef.value = autoUpgrade();
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-last-change']").exists()).toBe(false);
        });

        it("names the failing check beside the blocker the agent sent it for", async () => {
            // "not healthy" alone sends the admin to the site operator to ask which check failed.
            autoUpgradeRef.value = autoUpgrade({
                blockers: ["SITE_UNHEALTHY"],
                blockerDetail: "trust-api reported dead_tasks=3"
            });
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-blockers']").text()).toContain("dead_tasks=3");
        });

        it("does not staple the detail onto an unrelated blocker", async () => {
            autoUpgradeRef.value = autoUpgrade({
                blockers: ["JOBS_RUNNING"],
                blockerDetail: "trust-api reported dead_tasks=3"
            });
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-blockers']").text()).not.toContain("dead_tasks=3");
        });

        it("tells a Trust with the switch off that it is behind", async () => {
            autoUpgradeRef.value = autoUpgrade({
                enabled: false,
                blockers: []
            });
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-status']").attributes("data-state")).toBe("behind");
            expect(wrapper.find("[data-test='auto-upgrade-blockers']").exists()).toBe(false);
        });

        it("says there is nothing to compare when the hub or the Trust names no release (FLIP#2173)", async () => {
            for (const [view, key] of [
                [{
                    state: "NO_TARGET",
                    targetRelease: null
                }, "no-target"],
                [{
                    state: "UNKNOWN",
                    currentRelease: null
                }, "unknown"]
            ] as const) {
                autoUpgradeRef.value = autoUpgrade({
                    ...view,
                    blockers: []
                });
                const wrapper = mountPage();
                await nextTick();

                const status = wrapper.find("[data-test='auto-upgrade-status']");
                expect(status.attributes("data-state")).toBe(key);
                expect(status.text()).not.toContain("runs the hub's release");
                wrapper.unmount();
            }
        });

        it("shows the captured log of a failed attempt and says nothing is retried", async () => {
            autoUpgradeRef.value = autoUpgrade({
                state: "FAILED",
                blockers: [],
                lastAttempt: {
                    state: "FAILED",
                    release: "v1.3.0",
                    at: "2026-10-21T02:10:00.000Z",
                    detail: "xnat-web did not become healthy"
                }
            });
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-status']").attributes("data-state")).toBe("failed");
            expect(wrapper.find("[data-test='auto-upgrade-failure-detail']").text()).toBe("xnat-web did not become healthy");
        });

        describe("a Trust no upgrade agent has checked in for (FLIP#2515)", () => {
            it("is not offered the switch or the window, and is told an operator upgrades it", async () => {
                autoUpgradeRef.value = autoUpgrade({
                    enabled: false,
                    agentSeen: false,
                    blockers: []
                });
                const wrapper = mountPage();
                await nextTick();

                expect(wrapper.find("[data-test='auto-upgrade-switch']").attributes("disabled")).toBeDefined();
                expect(wrapper.find("[data-test='auto-upgrade-window-start']").exists()).toBe(false);
                expect(wrapper.find("[data-test='auto-upgrade-summary']").text()).toContain("no upgrade agent");
                const status = wrapper.find("[data-test='auto-upgrade-status']").text();
                expect(status).toContain("An operator upgrades it by hand.");
                expect(status).not.toContain("Turn automatic upgrades on");

                await wrapper.find("[data-test='auto-upgrade-switch']").trigger("click");
                await flushPromises();
                expect(mockUpdateAutoUpgrade).not.toHaveBeenCalled();
            });

            it("can still be switched off when the switch is already on", async () => {
                autoUpgradeRef.value = autoUpgrade({
                    agentSeen: false,
                    blockers: ["AGENT_OFFLINE"]
                });
                mockUpdateAutoUpgrade.mockResolvedValue({});
                const wrapper = mountPage();
                await nextTick();

                expect(wrapper.find("[data-test='auto-upgrade-blockers']").text()).toContain("has ever checked in");

                await wrapper.find("[data-test='auto-upgrade-switch']").trigger("click");
                await flushPromises();
                expect(mockUpdateAutoUpgrade).toHaveBeenCalledWith("dta", expect.objectContaining({ enabled: false }));
            });
        });

        it("saves the switch at once, keeping the saved window", async () => {
            autoUpgradeRef.value = autoUpgrade({
                windowStart: "01:00",
                windowEnd: "05:00",
                timezone: "Europe/London"
            });
            mockUpdateAutoUpgrade.mockResolvedValue({});
            const wrapper = mountPage();
            await nextTick();

            await wrapper.find("[data-test='auto-upgrade-switch']").trigger("click");
            await flushPromises();

            expect(mockUpdateAutoUpgrade).toHaveBeenCalledWith("dta", {
                enabled: false,
                windowStart: "01:00",
                windowEnd: "05:00",
                timezone: "Europe/London"
            });
            expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Automatic upgrades saved" }));
        });

        it("refuses a half-set window and saves a complete one", async () => {
            autoUpgradeRef.value = autoUpgrade();
            mockUpdateAutoUpgrade.mockResolvedValue({});
            const wrapper = mountPage();
            await nextTick();

            await wrapper.find("[data-test='auto-upgrade-window-start']").setValue("01:00");
            expect(wrapper.find("[data-test='auto-upgrade-window-error']").exists()).toBe(true);
            expect(wrapper.find("[data-test='auto-upgrade-save']").attributes("disabled")).toBeDefined();

            await wrapper.find("[data-test='auto-upgrade-window-end']").setValue("05:00");
            await wrapper.find("[data-test='auto-upgrade-timezone']").setValue("Europe/London");
            await wrapper.find("[data-test='auto-upgrade-save']").trigger("click");
            await flushPromises();

            expect(mockUpdateAutoUpgrade).toHaveBeenCalledWith("dta", {
                enabled: true,
                windowStart: "01:00",
                windowEnd: "05:00",
                timezone: "Europe/London"
            });
        });


        it("stays hidden on a 404, which is a hub that predates the feature", async () => {
            autoUpgradeRef.value = undefined;
            autoUpgradeErrorRef.value = {
                isAxiosError: true,
                response: { status: 404 }
            };
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-card']").exists()).toBe(false);
            expect(wrapper.find("[data-test='auto-upgrade-error']").exists()).toBe(false);
        });

        it("says so when the setting could not be loaded for any other reason", async () => {
            // A 403 (an admin without the permission), a 500 or a network blip must not make the
            // card vanish silently, which would read as "this Trust has no such setting".
            autoUpgradeRef.value = undefined;
            autoUpgradeErrorRef.value = {
                isAxiosError: true,
                response: { status: 403 }
            };
            const wrapper = mountPage();
            await nextTick();

            expect(wrapper.find("[data-test='auto-upgrade-error']").exists()).toBe(true);
            expect(wrapper.find("[data-test='auto-upgrade-card']").exists()).toBe(false);
        });

        it("clears both times to null so a saved window can be removed", async () => {
            autoUpgradeRef.value = autoUpgrade({
                windowStart: "01:00",
                windowEnd: "05:00",
                timezone: "Europe/London"
            });
            mockUpdateAutoUpgrade.mockResolvedValue({});
            const wrapper = mountPage();
            await nextTick();

            await wrapper.find("[data-test='auto-upgrade-window-start']").setValue("");
            await wrapper.find("[data-test='auto-upgrade-window-end']").setValue("");
            await wrapper.find("[data-test='auto-upgrade-save']").trigger("click");
            await flushPromises();

            // "" is what the input gives back, but the hub stores no window as NULL and rejects
            // an empty string as a time, so an unnormalised save came back 422.
            expect(mockUpdateAutoUpgrade).toHaveBeenCalledWith("dta", {
                enabled: true,
                windowStart: null,
                windowEnd: null,
                timezone: "Europe/London"
            });
        });

        it("offers the operator a way to clear a failure", async () => {
            autoUpgradeRef.value = autoUpgrade({
                state: "FAILED",
                blockers: [],
                lastAttempt: {
                    state: "FAILED",
                    release: "v1.3.0",
                    at: "2026-10-21T02:10:00.000Z",
                    detail: "xnat-web did not become healthy"
                }
            });
            mockClearAutoUpgradeFailure.mockResolvedValue({});
            const wrapper = mountPage();
            await nextTick();

            const button = wrapper.find("[data-test='auto-upgrade-clear-failure']");
            expect(button.exists()).toBe(true);
            await button.trigger("click");
            await flushPromises();

            expect(mockClearAutoUpgradeFailure).toHaveBeenCalledWith("dta");
            expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Ready to retry" }));
        });

        it("shows the hub's reason when clearing is refused", async () => {
            autoUpgradeRef.value = autoUpgrade({
                state: "FAILED",
                blockers: [],
                lastAttempt: {
                    state: "FAILED",
                    release: "v1.3.0",
                    at: "2026-10-21T02:10:00.000Z",
                    detail: null
                }
            });
            mockClearAutoUpgradeFailure.mockRejectedValue(new Error("boom"));
            const wrapper = mountPage();
            await nextTick();

            await wrapper.find("[data-test='auto-upgrade-clear-failure']").trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Could not clear the failure" }));
        });

        it("reports a failed save as an error", async () => {
            autoUpgradeRef.value = autoUpgrade();
            mockUpdateAutoUpgrade.mockRejectedValue(new Error("boom"));
            const wrapper = mountPage();
            await nextTick();

            await wrapper.find("[data-test='auto-upgrade-switch']").trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Setting not saved" }));
        });
    });
});

describe("hub support (FLIP#2177)", () => {
    const HUB_ADMIN = ["CanApproveProjects", "CanManageDeployments"];
    const otherTrust = {
        id: "otb",
        name: "Other Trust B",
        code: "OTB",
        region: "London",
        last_heartbeat: new Date().toISOString(),
        project_count: 0,
        services: {},
        services_updated_at: null
    };

    it("opens for a hub admin with no trust of their own, on the first trust, as support", async () => {
        const wrapper = mountPage(null, HUB_ADMIN);
        await flushPromises();

        expect(mockViewProjects).not.toHaveBeenCalled();
        expect(wrapper.find("h1").text()).toBe("Decision Trust A");
        expect(wrapper.find("[data-test='my-trust-meta']").text()).toContain("FLIP support view");
        expect(wrapper.find("[data-test='support-note']").text()).toContain("Decision Trust A");
        expect(wrapper.find("[data-test='trust-picker']").exists()).toBe(true);
        expect(requestedKeys).toContain("/trust/dta/decisions");
        expect(requestedKeys).toContain("/trust/dta/auto-upgrade");
    });

    it("shows the trust a hub admin picks", async () => {
        trustsRef.value = [...(trustsRef.value ?? []), otherTrust];
        const wrapper = mountPage(null, HUB_ADMIN);
        await flushPromises();

        await wrapper.find("[data-test='trust-picker']").setValue("otb");

        expect(wrapper.find("h1").text()).toBe("Other Trust B");
        expect(wrapper.find("[data-test='my-trust-meta']").text()).toContain("OTB");
        await wrapper.find("[data-test='summary-node']").trigger("click");
        expect(wrapper.find("[data-test='health-name']").text()).toBe("Other Trust B");
    });

    it("opens on the trust Add Trust sent a hub admin to (?trust=), with its settings open", async () => {
        trustsRef.value = [...(trustsRef.value ?? []), otherTrust];
        routerState.query = {
            trust: "otb",
            settings: "1"
        };
        const wrapper = mountPage(null, HUB_ADMIN);
        await flushPromises();

        expect(wrapper.find("h1").text()).toBe("Other Trust B");
        expect(wrapper.find("[data-test='kit-section']").text()).toBe("OTB");
    });

    it("ignores ?trust= for a Trust Admin, who sees only their own trust", async () => {
        trustsRef.value = [...(trustsRef.value ?? []), otherTrust];
        routerState.query = { trust: "otb" };
        const wrapper = mountPage();
        await flushPromises();

        expect(wrapper.find("h1").text()).toBe("Decision Trust A");
    });

    it("is not support on the admin's own trust", async () => {
        const wrapper = mountPage(TRUST_ADMIN_OF, HUB_ADMIN);
        await flushPromises();

        expect(wrapper.find("[data-test='my-trust-meta']").text()).toContain("You are this Trust's admin");
        expect(wrapper.find("[data-test='support-note']").exists()).toBe(false);
    });

    it("gives a Trust Admin no picker", async () => {
        const wrapper = mountPage();
        await flushPromises();

        expect(wrapper.find("[data-test='trust-picker']").exists()).toBe(false);
        expect(wrapper.find("[data-test='support-note']").exists()).toBe(false);
    });

    it("asks for no upgrade setting a support role may not change", async () => {
        mountPage(null, ["CanApproveProjects"]);
        await flushPromises();

        expect(requestedKeys).toContain("/trust/dta/decisions");
        expect(requestedKeys.some(k => k?.includes("/auto-upgrade"))).toBe(false);
    });

    it("shows a newly created trust in the picker and TrustKitSection immediately without a reload (FLIP#2539)", async () => {
        const created: ICreatedTrust = {
            id: "nt4",
            name: "Fourth Trust",
            code: "FT4",
            region: "London",
            created_at: "2026-11-10T00:00:00.000Z",
            fl_kit_slot: "Trust_4",
            fl_kit_slot_number: 4
        };
        const pinia = createTestingPinia({
            createSpy: vi.fn,
            stubActions: false,
            initialState: {
                auth: {
                    user: {
                        email: "admin@example.com",
                        permissions: [...HUB_ADMIN, "CanAccessAdminPanel"],
                        trust_admin_of: null
                    }
                }
            }
        });
        setActivePinia(pinia);
        useTrustStore().addCreatedTrust(created);

        // Cached trust poll from Connection Status still only lists Decision Trust A.
        kitStatusRef.value = {
            keys_issued: false,
            fl_backend: "nvflare",
            fl_kit_slot: "Trust_4",
            download_count: 0,
            last_download: null,
            update_available: false
        };
        routerState.query = {
            trust: "nt4",
            settings: "1"
        };

        const otherStubs = Object.fromEntries(Object.entries(stubs).filter(([key]) => key !== "TrustKitSection"));
        const wrapper = mount(MyTrustPage, {
            global: {
                plugins: [pinia],
                directives: { tooltip: () => undefined },
                stubs: {
                    ...otherStubs,
                    AiButton: {
                        props: ["disabled", "tooltip"],
                        inheritAttrs: false,
                        template: "<button v-bind=\"$attrs\" :disabled=\"disabled\"><slot /></button>"
                    },
                    AiConfirmModal: true,
                    TrustKitModal: true,
                    "font-awesome-icon": true
                }
            }
        });
        await flushPromises();

        expect(wrapper.find("h1").text()).toBe("Fourth Trust");
        const picker = wrapper.find<HTMLSelectElement>("[data-test='trust-picker']");
        expect(picker.element.value).toBe("nt4");
        expect(picker.findAll("option").map(o => o.attributes("value"))).toContain("nt4");
        expect(wrapper.findComponent(TrustKitSection).exists()).toBe(true);
        expect(wrapper.find("[data-test='kit-status']").text()).toBe("NVIDIA FLARE kit, slot Trust_4 · Not yet downloaded");
        expect(wrapper.find("[data-test='kit-download-btn']").text()).toContain("Download kit");

        // Once the background poll includes the created trust, the picker does not duplicate it.
        trustsRef.value = [
            ...(trustsRef.value ?? []),
            {
                id: "nt4",
                name: "Fourth Trust",
                code: "FT4",
                region: "London",
                last_heartbeat: null,
                project_count: 0,
                services: {},
                services_updated_at: null
            }
        ];
        await nextTick();
        expect(picker.findAll("option").filter(o => o.attributes("value") === "nt4")).toHaveLength(1);
    });
});
