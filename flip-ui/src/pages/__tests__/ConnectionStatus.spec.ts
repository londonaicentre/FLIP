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

import { IServiceHealth, ITrustResponse } from "@/services/trust-service";

import ConnectionStatus from "../ConnectionStatus.vue";

// Capture the (key, fetcher, options) the page wires SWRV with, so a test can
// assert it polls the authenticated, consolidated /trust endpoint (under its own
// SWRV cache key) rather than the admin-only /admin/trusts (regression for #557).
const { swrvCalls } = vi.hoisted(() => ({ swrvCalls: [] as unknown[][] }));

// Add Trust sends the admin to My Trust (FLIP#2182).
const { mockRouterPush } = vi.hoisted(() => ({ mockRouterPush: vi.fn() }));
vi.mock("vue-router", async (importOriginal) => ({
    ...await importOriginal<typeof import("vue-router")>(),
    useRouter: () => ({ push: mockRouterPush })
}));

const mockSwrvData = ref<ITrustResponse[] | undefined>(undefined);
// The page's second SWRV subscription (FLIP#1204): the hub's own /health, for the
// "Hub <release>" figure in the header. Keyed separately so the two never share data.
const mockHubHealth = ref<{ status: string; version?: string } | undefined>(undefined);
// The page's third subscription: the admin-only fleet's upgrade state, one row per trust.
const mockUpgradeFleet = ref<unknown[] | undefined>(undefined);

// The FL nets card's poll, which the table's fl-client dots share (FLIP#2182).
const mockFlStatus = ref<unknown[] | undefined>(undefined);

const mockTrustsMutate = vi.hoisted(() => vi.fn());

vi.mock("swrv", () => ({
    default: (...args: unknown[]) => {
        swrvCalls.push(args);

        const key = typeof args[0] === "function" ? (args[0] as () => unknown)() : args[0];
        const data = key === "hub-health"
            ? mockHubHealth
            : key === "auto-upgrade-fleet"
                ? mockUpgradeFleet
                : key === "fl/status" ? mockFlStatus : mockSwrvData;

        return {
            data,
            mutate: key === "trust-connection-status" ? mockTrustsMutate : vi.fn(),
            error: ref(null)
        };
    }
}));

const stubs = {
    AiCard: { template: "<div><slot /></div>" },
    AiButton: {
        // Forward attrs (including data-test) so tests can target this stubbed button.
        template: "<button v-bind=\"$attrs\"><slot /></button>",
        inheritAttrs: false
    },
    AiLoader: { template: "<div data-test=\"ai-loader\" />" },
    AddTrustModal: {
        name: "AddTrustModal",
        props: ["dialog"],
        emits: ["close-modal", "on-success"],
        template: "<div data-test='add-trust-modal' :data-dialog='dialog' />"
    },
    // Stubbed: the shared swrv mock returns trust fixtures, which the partial
    // (which expects IFLStatus shape) would otherwise misinterpret.
    FLNetsCard: { template: "<div />" },
    // Stubbed: the drawer's own behavior is covered by TrustDetailDrawer.spec.ts;
    // here we only assert the page wires `trust`/`show` and reacts to `close`.
    TrustDetailDrawer: {
        name: "TrustDetailDrawer",
        props: ["trust", "show", "hubVersion"],
        emits: ["close"],
        template: "<div data-test='trust-detail-drawer' :data-show='show' :data-trust-id='trust?.id ?? \"\"'"
            + " :data-hub-version='hubVersion ?? \"\"' />"
    },
    "icon-ph-list-bullets-duotone": { template: "<span />" },
    "icon-ph-share-network-duotone": { template: "<span />" }
};

const now = Date.now();
const seconds = (n: number) => new Date(now - n * 1000).toISOString();

// A fully healthy collector snapshot (see connection-health SERVICE_REGISTRY).
const healthySnapshot = (): Record<string, IServiceHealth> => ({
    "trust-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: null
    },
    xnat: {
        status: "healthy",
        version: "1.10.0",
        response_ms: 220
    },
    "imaging-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: 12
    },
    omop: {
        status: "healthy",
        version: null,
        response_ms: 2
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

// Zebra reports a fresh healthy snapshot; Acme (offline) never reported one —
// exercising the pre-collector trust shape; Maple reports healthy services but
// its aging heartbeat (120s) makes the trust-api row — and the trust — degraded.
const fixture: ITrustResponse[] = [
    {
        id: "t1",
        name: "Zebra NHS Trust",
        code: "ZNT",
        region: "London",
        last_heartbeat: seconds(10),
        project_count: 1,
        services: healthySnapshot(),
        services_updated_at: seconds(5)
    },
    {
        id: "t2",
        name: "Acme NHS Trust",
        code: "ANT",
        region: "South West",
        last_heartbeat: null,
        project_count: 7
    },
    {
        id: "t3",
        name: "Maple NHS Trust",
        code: "MNT",
        region: "North East",
        last_heartbeat: seconds(120),
        project_count: 3,
        services: healthySnapshot(),
        services_updated_at: seconds(5)
    }
];

interface MountOptions {
    permissions?: string[];
    trustAdminOf?: { id: string; name: string; code: string } | null;
}

function mountPage({ permissions = ["CanAccessAdminPanel"], trustAdminOf = null }: MountOptions = {}) {
    return mount(ConnectionStatus, {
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

// Seeds the swrv data, mounts, and lets the first render settle.
async function mountLoaded(data: typeof fixture = fixture, opts?: MountOptions) {
    mockSwrvData.value = data;
    const wrapper = mountPage(opts);
    await wrapper.vm.$nextTick();

    return wrapper;
}

// The TRUST column shows the name prominently with the code in a small span
// below (data-test="trust-code"). These sort tests verify row ORDER by code,
// which mirrors name order in the fixture, so read the code span.
const codesInOrder = (wrapper: ReturnType<typeof mountPage>): string[] =>
    wrapper.findAll("[data-test='trust-row']").map(r => {
        const code = r.find("[data-test='trust-code']");

        return code.exists() ? code.text() : "";
    });

beforeEach(() => {
    // Pin the clock to the fixtures' `now`, so heartbeat ages are exact however long the
    // run takes (a slow full suite aged Zebra's 10 s heartbeat past "fresh"). Only Date
    // is faked, so promise flushing and timers stay real.
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(now);
    mockSwrvData.value = undefined;
    mockHubHealth.value = undefined;
    mockUpgradeFleet.value = undefined;
    swrvCalls.length = 0;
});

afterEach(() => {
    vi.useRealTimers();
});

describe("ConnectionStatus", () => {
    it("shows the hub's release beside the federation count, and an em dash until it is known", async () => {
        // FLIP#1204: a site upgrades to the release its hub runs, so the page names it where the
        // per-trust versions (drawer) can be compared against it.
        const wrapper = await mountLoaded();
        expect(wrapper.find("[data-test='hub-version']").text()).toContain("—");

        mockHubHealth.value = {
            status: "ok",
            version: "v0.6.0"
        };
        await wrapper.vm.$nextTick();
        expect(wrapper.find("[data-test='hub-version']").text()).toBe("Hub v0.6.0");
        expect(swrvCalls.some(call => call[0] === "hub-health")).toBe(true);
    });

    it("hands the hub's release to the drawer so it can flag drifting trust versions", async () => {
        mockSwrvData.value = fixture;
        mockHubHealth.value = {
            status: "ok",
            version: "v0.6.0"
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(wrapper.find("[data-test='trust-detail-drawer']").attributes("data-hub-version")).toBe("v0.6.0");
    });

    it("defaults to severity-first sort so failing trusts surface on load", async () => {
        // Alphabetical and severity order DIFFER here: Acme is online, Zebra is
        // offline — severity-first must put Zebra on top despite its name.
        const wrapper = await mountLoaded([
            {
                ...fixture[1],
                name: "Acme NHS Trust",
                code: "ANT",
                last_heartbeat: seconds(5)
            },
            {
                ...fixture[0],
                name: "Zebra NHS Trust",
                code: "ZNT",
                last_heartbeat: null,
                services: undefined,
                services_updated_at: undefined
            }
        ]);
        expect(codesInOrder(wrapper)).toEqual(["ZNT", "ANT"]);
        expect(wrapper.find("[data-test='mobile-sort-btn']").text()).toContain("Sort: Severity ↑");
    });

    it.each([
        ["name", ["ANT", "MNT", "ZNT"], ["ZNT", "MNT", "ANT"]],
        // Project counts: Zebra=1, Maple=3, Acme=7.
        ["projects", ["ZNT", "MNT", "ANT"], ["ANT", "MNT", "ZNT"]],
        // Regions: London (ZNT), North East (MNT), South West (ANT).
        ["region", ["ZNT", "MNT", "ANT"], ["ANT", "MNT", "ZNT"]]
    ])("sorts by %s ascending, then descending on a second click", async (column, ascending, descending) => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        const header = wrapper.find(`[data-test='sort-header-${column}']`);
        await header.trigger("click");
        expect(codesInOrder(wrapper)).toEqual(ascending);
        await header.trigger("click");
        expect(codesInOrder(wrapper)).toEqual(descending);
    });

    it("severity is the active default — clicking its header toggles to online-first", async () => {
        const wrapper = await mountLoaded();
        // Acme has no heartbeat → offline; Maple is degraded (2 min old); Zebra is online.
        expect(codesInOrder(wrapper)).toEqual(["ANT", "MNT", "ZNT"]);
        await wrapper.find("[data-test='sort-header-severity']").trigger("click");
        expect(codesInOrder(wrapper)).toEqual(["ZNT", "MNT", "ANT"]);
    });

    it("shows a hub admin each trust's in-progress and queued jobs in the Jobs column, and a dash for none", () => {
        // FLIP#1739: counts only, from the trust list the page already fetches.
        mockSwrvData.value = [
            {
                ...fixture[0],
                jobs_in_progress: 1,
                jobs_queued: 2
            },
            fixture[1]
        ];
        const wrapper = mountPage();

        expect(wrapper.findAll("thead th").map(th => th.text())).toContain("Jobs");
        const cells = wrapper.findAll("[data-test='trust-jobs']").map(c => c.text());
        expect(cells).toHaveLength(2);
        expect(cells).toContain("1 in progress2 queued");
        expect(cells).toContain("—");
        // The stacked mobile row has no room for both lines, so it carries the total.
        expect(wrapper.findAll("[data-test='trust-jobs-mobile']").map(c => c.text())).toEqual(["3 jobs"]);
    });

    it("shows no Jobs column to a user who is not a hub admin", () => {
        // The counts span every project, so the hub sends them to hub admins only (null for everyone else).
        mockSwrvData.value = [
            {
                ...fixture[0],
                jobs_in_progress: null,
                jobs_queued: null
            },
            fixture[1]
        ];
        const wrapper = mountPage({ permissions: [] });

        expect(wrapper.findAll("thead th").map(th => th.text())).not.toContain("Jobs");
        expect(wrapper.findAll("[data-test='trust-jobs']")).toHaveLength(0);
        expect(wrapper.findAll("[data-test='trust-jobs-mobile']")).toHaveLength(0);
    });

    it("shows an up arrow on the active ascending column and a down arrow on descending", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        // Severity is the default active column.
        expect(wrapper.find("[data-test='sort-header-severity']").text()).toContain("↑");
        const nameHeader = wrapper.find("[data-test='sort-header-name']");
        await nameHeader.trigger("click");
        expect(nameHeader.text()).toContain("↑");
        await nameHeader.trigger("click");
        expect(nameHeader.text()).toContain("↓");
    });

    it("counts trusts in the subtitle header (3 → 'trusts', 1 → 'trust')", async () => {
        const wrapper = await mountLoaded();
        // Header copy is "Federation · 3 trusts" — the loaded fixture has three rows.
        expect(wrapper.text()).toContain("3 trusts");

        mockSwrvData.value = [fixture[0]];
        await wrapper.vm.$nextTick();
        expect(wrapper.text()).toContain("1 trust");
        expect(wrapper.text()).not.toContain("1 trusts");
    });

    describe("phone count line", () => {
        it("replaces the tiles below md with one count per state", async () => {
            const wrapper = await mountLoaded();

            const line = wrapper.find("[data-test='state-counts']");
            expect(line.classes()).toContain("md:hidden");
            expect(line.findAll("[data-test^='state-count-']").map(c => c.text()))
                .toEqual(["1 online", "1 degraded", "1 offline"]);
            expect(wrapper.find("[data-test='filter-tile-online']").element.parentElement!.className)
                .toContain("hidden md:flex");
        });

        it("makes a non-zero problem count a bold link and leaves zero counts muted text", async () => {
            const wrapper = await mountLoaded([fixture[0], fixture[1]]);

            const offline = wrapper.find("[data-test='state-count-offline']");
            expect(offline.element.tagName).toBe("BUTTON");
            expect(offline.classes()).toEqual(expect.arrayContaining(["font-bold", "text-red-700"]));
            expect(wrapper.find("[data-test='state-count-degraded']").element.tagName).toBe("SPAN");
            expect(wrapper.find("[data-test='state-count-online']").element.tagName).toBe("SPAN");
        });

        it("takes the user to the first trust in that state", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mount(ConnectionStatus, {
                attachTo: document.body,
                global: {
                    plugins: [createTestingPinia({ createSpy: vi.fn })],
                    stubs
                }
            });
            await wrapper.vm.$nextTick();

            await wrapper.find("[data-test='state-count-degraded']").trigger("click");
            await flushPromises();

            const focused = document.activeElement as HTMLElement;
            expect(focused.dataset.trustState).toBe("degraded");
            expect(focused.textContent).toContain("Maple NHS Trust");
            wrapper.unmount();
        });
    });

    it("hides the Add Trust button for non-admins", async () => {
        const wrapper = await mountLoaded(fixture, { permissions: [] });
        expect(wrapper.find("[data-test='add-trust-btn']").exists()).toBe(false);
    });

    it("sources statuses from the authenticated /trust endpoint, not admin-only /admin/trusts", () => {
        // #557: a non-admin polling /admin/trusts gets a 403 → perpetual spinner.
        // The page must use the non-admin endpoint instead — post-#609 the
        // consolidated GET /trust, fetched here under a distinct SWRV cache key
        // so its 15s poll stays independent of the app-wide /trust bootstrap.
        mockSwrvData.value = fixture;
        mountPage({ permissions: [] });
        expect(swrvCalls[0][0]).toBe("trust-connection-status");
    });

    it("lets a non-admin (Researcher / Viewer) load trust statuses with no Add Trust control", async () => {
        // Acceptance criteria for #557: a non-admin sees the statuses populate
        // (no perpetual loader) while the admin-only Add Trust control stays hidden.
        const wrapper = await mountLoaded(fixture, { permissions: [] });
        expect(wrapper.find("[data-test='ai-loader']").exists()).toBe(false);
        expect(wrapper.findAll("[data-test='trust-row']").length).toBe(fixture.length);
        expect(wrapper.find("[data-test='add-trust-btn']").exists()).toBe(false);
    });


    // The fleet column (epic #1640): one row per trust, the same view My Trust renders. Admins only —
    // a Trust Admin's own trust is on My Trust, and the API refuses them the fleet.
    it("shows each trust's upgrade state in the fleet column", async () => {
        mockSwrvData.value = fixture;
        mockUpgradeFleet.value = [
            {
                trust_id: fixture[0].id,
                name: fixture[0].name,
                code: fixture[0].code,
                view: {
                    enabled: true,
                    state: "PENDING",
                    targetRelease: "v0.13.0",
                    currentRelease: "v0.12.0",
                    blockers: [],
                    pendingSince: null,
                    lastAttempt: null
                }
            },
            {
                trust_id: fixture[1].id,
                name: fixture[1].name,
                code: fixture[1].code,
                view: {
                    enabled: true,
                    state: "FAILED",
                    currentRelease: "v0.12.0",
                    blockers: [],
                    pendingSince: null,
                    lastAttempt: {
                        state: "FAILED",
                        release: "v0.13.0",
                        at: seconds(600),
                        detail: "boom"
                    }
                }
            }
        ];
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        // Rows are severity-sorted, so read the label per row rather than by index.
        const byTrust = new Map<string, { label: string; title: string }>();
        for (const row of wrapper.findAll("[data-test='trust-row']")) {
            const name = row.find("[data-test='trust-name']").text();
            const cell = row.find("[data-test='trust-upgrade']");
            const pill = cell.find("span");
            byTrust.set(name, {
                label: cell.text(),
                title: pill.exists() ? (pill.attributes("title") ?? "") : ""
            });
        }
        expect(byTrust.get(fixture[0].name)).toEqual({
            label: "Pending",
            title: expect.stringContaining("v0.13.0")
        });
        // The reason an admin has to act is one hover away, not a second click.
        expect(byTrust.get(fixture[1].name)).toEqual({
            label: "Failed",
            title: expect.stringContaining("boom")
        });
        // A trust with no fleet row says so rather than guessing.
        expect(byTrust.get(fixture[2].name)?.label).toBe("—");
    });

    it("tells a trust the agent will move from one a person has to, and says what holds the agent back", async () => {
        mockSwrvData.value = fixture;
        mockUpgradeFleet.value = [
            {
                trust_id: fixture[0].id,
                name: fixture[0].name,
                code: fixture[0].code,
                view: {
                    enabled: true,
                    state: "PENDING",
                    targetRelease: "v0.13.0",
                    currentRelease: "v0.12.0",
                    blockers: ["OUTSIDE_WINDOW", "JOBS_RUNNING"],
                    pendingSince: null,
                    lastAttempt: null
                }
            },
            {
                trust_id: fixture[1].id,
                name: fixture[1].name,
                code: fixture[1].code,
                view: {
                    enabled: false,
                    state: "PENDING",
                    targetRelease: "v0.13.0",
                    currentRelease: "v0.12.0",
                    blockers: [],
                    pendingSince: null,
                    lastAttempt: null
                }
            }
        ];
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        const byTrust = new Map<string, { label: string; title: string }>();
        for (const row of wrapper.findAll("[data-test='trust-row']")) {
            const pill = row.find("[data-test='trust-upgrade'] span");
            byTrust.set(row.find("[data-test='trust-name']").text(), {
                label: pill.exists() ? pill.text() : "",
                title: pill.exists() ? (pill.attributes("title") ?? "") : ""
            });
        }
        expect(byTrust.get(fixture[0].name)?.label).toBe("Pending");
        expect(byTrust.get(fixture[0].name)?.title).toContain("outside the maintenance window");
        expect(byTrust.get(fixture[0].name)?.title).toContain("a training job is running");
        expect(byTrust.get(fixture[1].name)?.label).toBe("Behind (manual)");
        expect(byTrust.get(fixture[1].name)?.title).toContain("upgraded by hand");
    });

    it("says there is nothing to compare rather than up to date (FLIP#2173)", async () => {
        mockSwrvData.value = fixture;
        const view = {
            enabled: true,
            blockers: [],
            pendingSince: null,
            lastAttempt: null
        };
        mockUpgradeFleet.value = [
            {
                trust_id: fixture[0].id,
                name: fixture[0].name,
                code: fixture[0].code,
                view: {
                    ...view,
                    state: "NO_TARGET",
                    targetRelease: null,
                    currentRelease: "v0.12.0"
                }
            },
            {
                trust_id: fixture[1].id,
                name: fixture[1].name,
                code: fixture[1].code,
                view: {
                    ...view,
                    state: "UNKNOWN",
                    targetRelease: "v0.13.0",
                    currentRelease: null
                }
            }
        ];
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        const pills = new Map<string, { label: string; title: string }>();
        for (const row of wrapper.findAll("[data-test='trust-row']")) {
            const pill = row.find("[data-test='trust-upgrade'] span");
            pills.set(row.find("[data-test='trust-name']").text(), {
                label: pill.text(),
                title: pill.attributes("title") ?? ""
            });
        }
        expect(pills.get(fixture[0].name)?.label).toBe("No release");
        expect(pills.get(fixture[0].name)?.title).toContain("development build");
        expect(pills.get(fixture[1].name)?.label).toBe("Unknown");
        expect(pills.get(fixture[1].name)?.title).toContain("cannot tell");
    });

    it("shows no Upgrade column to a viewer who is not an admin", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage({ permissions: [] });
        await wrapper.vm.$nextTick();
        expect(wrapper.findAll("th").map(th => th.text())).not.toContain("Upgrade");
        expect(wrapper.find("[data-test='trust-upgrade']").exists()).toBe(false);
        expect(wrapper.find("[data-test='trust-upgrade-mobile']").exists()).toBe(false);
    });

    it("shows an em dash when no fleet state is known", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        const cells = wrapper.findAll("[data-test='trust-upgrade']");
        expect(cells[0].text()).toBe("—");
    });

    it("does not ask for the fleet when the viewer is not an admin", async () => {
        mockSwrvData.value = fixture;
        mountPage({ permissions: [] });
        await new Promise(resolve => setTimeout(resolve, 0));
        const fleet = swrvCalls.find(call => call[0] === "auto-upgrade-fleet");
        expect(fleet).toBeTruthy();
        // The fetcher is a function, not a promise: calling it is what decides whether a request is made.
        await expect((fleet![1] as () => Promise<unknown>)()).resolves.toEqual([]);
    });

    it("shows the Add Trust button for admins", async () => {
        const wrapper = await mountLoaded();
        expect(wrapper.find("[data-test='add-trust-btn']").exists()).toBe(true);
    });

    it("puts Add Trust on the title row and collapses it to a plus below lg", async () => {
        const wrapper = await mountLoaded();

        const btn = wrapper.find("[data-test='add-trust-btn']");
        // Same row as the h1 — not a separate bottom-aligned block.
        expect(btn.element.parentElement?.querySelector("h1")).toBeTruthy();
        // Icon-collapse idiom: plus icon always, label only at lg+.
        expect(btn.find("svg").exists()).toBe(true);
        const label = btn.find("span.hidden");
        expect(label.text()).toBe("Add Trust");
        expect(label.classes()).toContain("lg:inline");
    });

    it("renders the trust name prominently with the code beneath it (code hidden when absent)", async () => {
        const wrapper = await mountLoaded([
            {
                ...fixture[0],
                code: undefined as unknown as string
            }, // codeless trust → name only, no code line
            fixture[1]
        ]);
        const rows = wrapper.findAll("[data-test='trust-row']");
        // Sorted alphabetically by name: "Acme NHS Trust" (ANT) before "Zebra NHS Trust" (no code).
        expect(rows[0].find("[data-test='trust-name']").text()).toBe("Acme NHS Trust");
        expect(rows[0].find("[data-test='trust-code']").text()).toBe("ANT");
        expect(rows[1].find("[data-test='trust-name']").text()).toBe("Zebra NHS Trust");
        expect(rows[1].find("[data-test='trust-code']").exists()).toBe(false);
    });

    it("flags an offline trust (null heartbeat) and surfaces it via the red row background", async () => {
        // Acme (second fixture entry) has last_heartbeat: null → state "offline".
        const wrapper = await mountLoaded([fixture[1]]);
        const row = wrapper.find("[data-test='trust-row']");
        // The offline-red bg pulls the row out of the default zebra striping.
        expect(row.classes().some(c => c.startsWith("bg-red"))).toBe(true);
        // And the heartbeat cell renders the offline marker ("Never" / "—" / blank
        // is implementation-defined; the contract is: it does NOT show a relative
        // time like "ago"). We assert the negative.
        expect(wrapper.find("[data-test='trust-heartbeat']").text()).not.toContain("ago");
    });

    it("leaves non-offline trust rows on the card surface, matching the mobile rows", async () => {
        // Zebra (first fixture entry) is online — no red tint applies, and no
        // dark-surface either: rows sit transparent on the card's dark canvas
        // exactly like the stacked mobile rows.
        const wrapper = await mountLoaded([fixture[0]]);
        const row = wrapper.find("[data-test='trust-row']");
        expect(row.classes().some(c => c.startsWith("bg-red"))).toBe(false);
        expect(row.classes()).not.toContain("dark:bg-dark-surface");

        // main.css paints every table's tbody dark:bg-gray-800 with its own
        // ring/shadow and gray-700 dividers — this table must override those
        // so dark mode shows the card canvas through, like the mobile list.
        const tbody = wrapper.find("tbody");
        expect(tbody.classes()).toContain("dark:bg-transparent");
        expect(tbody.classes()).toContain("dark:divide-dark-border");
        const table = wrapper.find("table");
        expect(table.classes()).toContain("ring-0");
        expect(table.classes()).toContain("shadow-none");
    });

    it("stacks the topology legend vertically", async () => {
        const wrapper = await mountLoaded();
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const legend = wrapper.find("[data-test='radial-legend']");
        expect(legend.classes()).toContain("flex-col");
        expect(legend.findAll("span.rounded-full")).toHaveLength(3);
    });

    it("pulses the spoke of an online trust drawn straight above the hub (FLIP#1980)", async () => {
        // A lone trust sits at 12 o'clock, so its spoke is vertical: a zero-width
        // bounding box, on which a bounding-box gradient paints nothing.
        const wrapper = await mountLoaded([fixture[0]]);
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const pulses = wrapper.findAll("[data-test='spoke-pulse']");
        expect(pulses).toHaveLength(1);
        const pulse = pulses[0];
        expect(pulse.attributes("x1")).toBe(pulse.attributes("x2"));

        // Its gradient lives in user space along the spoke, never in bounding-box units.
        const gradient = wrapper.find("[data-test='spoke-pulse-gradient']");
        expect(pulse.attributes("stroke")).toBe(`url(#${gradient.attributes("id")})`);
        expect(gradient.attributes("gradientUnits")).toBe("userSpaceOnUse");
        expect(gradient.attributes("x1")).toBe(pulse.attributes("x1"));
        expect(gradient.attributes("y1")).toBe(pulse.attributes("y1"));
        expect(gradient.attributes("x2")).toBe(pulse.attributes("x2"));
        expect(gradient.attributes("y2")).toBe(pulse.attributes("y2"));

        // The band sweeps along the spoke: x stays put on a vertical spoke, y travels.
        const sweep = Object.fromEntries(
            gradient.findAll("animate").map(a => [a.attributes("attributeName"), a.attributes("values")])
        );
        const [hx, hy, ny] = ["x1", "y1", "y2"].map(k => Number(pulse.attributes(k)));
        expect(sweep.x1).toBe(`${hx};${hx}`);
        expect(sweep.y1).toBe(`${2 * hy - ny};${ny}`);
        expect(sweep.y2).toBe(`${hy};${2 * ny - hy}`);
    });

    it("gives each online spoke its own pulse gradient", async () => {
        const wrapper = await mountLoaded([fixture[0], {
            ...fixture[0],
            id: "second-online"
        }]);
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const strokes = wrapper.findAll("[data-test='spoke-pulse']").map(l => l.attributes("stroke"));
        expect(strokes).toHaveLength(2);
        expect(new Set(strokes).size).toBe(2);
    });

    it("draws no pulse on spokes of trusts that are not online", async () => {
        const wrapper = await mountLoaded([fixture[1], fixture[2]]); // Acme offline, Maple degraded
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");
        expect(wrapper.findAll("[data-test='spoke-pulse']")).toHaveLength(0);
    });

    it("draws an offline spoke as a solid line broken in the middle", async () => {
        const wrapper = await mountLoaded([fixture[1]]); // Acme has a null heartbeat
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const spoke = wrapper.find("[data-test='spoke']");
        expect(spoke.attributes("pathLength")).toBe("100");
        expect(spoke.attributes("stroke-dasharray")).toBe("45 10 45");

        // A tiny dot caps each side of the break, 45% and 55% along hub->trust.
        const [hx, hy, nx, ny] = ["x1", "y1", "x2", "y2"].map(k => Number(spoke.attributes(k)));
        const caps = wrapper.findAll("[data-test='spoke-break-cap']");
        expect(caps.map(c => [Number(c.attributes("cx")), Number(c.attributes("cy"))])).toEqual([
            [hx + (nx - hx) * 0.45, hy + (ny - hy) * 0.45],
            [hx + (nx - hx) * 0.55, hy + (ny - hy) * 0.55]
        ]);
    });

    it("lightens the offline broken spoke in dark mode so it reads on the dark card", async () => {
        const wrapper = await mountLoaded();
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        // Offline spokes are the broken ones (Acme has a null heartbeat).
        const offlineSpokes = wrapper.findAll("[data-test='spoke']").filter(l => l.attributes("stroke-dasharray") !== "none");
        expect(offlineSpokes.length).toBeGreaterThan(0);
        for (const spoke of offlineSpokes) {
            // CSS wins over the SVG stroke attribute, so these utilities recolour
            // and brighten the line in dark mode only.
            expect(spoke.classes()).toContain("dark:stroke-red-400");
            expect(spoke.classes()).toContain("dark:[stroke-opacity:0.7]");
        }
    });

    it("lightens the online and degraded spokes and the ring guides in dark mode", async () => {
        const wrapper = await mountLoaded([fixture[0], fixture[2]]); // Zebra online, Maple degraded
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const [online, degraded] = wrapper.findAll("[data-test='spoke']").map(s => s.classes());
        expect(online).toEqual(expect.arrayContaining(["dark:stroke-emerald-400", "dark:[stroke-opacity:0.7]"]));
        expect(degraded).toEqual(expect.arrayContaining(["dark:stroke-amber-400", "dark:[stroke-opacity:0.5]"]));
        for (const ring of wrapper.findAll("[data-test='radial-ring']")) {
            expect(ring.classes()).toContain("dark:stroke-gray-600");
        }
    });

    it("keeps the project count of the trust above the hub clear of its dot", async () => {
        const wrapper = await mountLoaded([fixture[0]]);
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const svg = wrapper.find("[data-test='connection-radial-svg']");
        const dot = svg.findAll("circle").find(c => c.attributes("fill") === "#ffffff" && c.attributes("r") !== "40")!;
        const count = svg.findAll("text").find(t => t.text().includes("project"))!;
        // The count's baseline sits well above the dot's top edge, leaving room for descenders.
        expect(Number(count.attributes("y"))).toBeLessThanOrEqual(Number(dot.attributes("cy")) - Number(dot.attributes("r")) - 8);
    });

    it("renders the radial topology on the plain card surface with dark-visible labels", async () => {
        const wrapper = await mountLoaded();
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        // The bespoke gradient panel (off-token blue-grey in dark mode) is gone —
        // the topology sits directly on the card surface like every other card.
        expect(wrapper.find(".connection-topology-card").exists()).toBe(false);

        // SVG labels swap fills per mode instead of hard-coded light-mode hexes.
        const svg = wrapper.find("[data-test='connection-radial-svg']");
        const names = svg.findAll("text.fill-gray-700");
        expect(names.length).toBeGreaterThan(0);
        for (const name of names) {
            expect(name.classes()).toContain("dark:fill-gray-100");
        }
        const counts = svg.findAll("text.fill-gray-500");
        expect(counts.length).toBeGreaterThan(0);
        for (const count of counts) {
            expect(count.classes()).toContain("dark:fill-gray-300");
        }
    });

    it("toggles to the radial topology view when its tab is clicked", async () => {
        const wrapper = await mountLoaded();
        // Table view is the default — the list has rows, the radial SVG isn't mounted.
        expect(wrapper.findAll("[data-test='trust-row']").length).toBe(3);
        expect(wrapper.find("[data-test='connection-radial-svg']").exists()).toBe(false);

        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");
        // After toggling: the rows disappear, the SVG is mounted.
        expect(wrapper.find("[data-test='connection-radial-svg']").exists()).toBe(true);
        expect(wrapper.findAll("[data-test='trust-row']").length).toBe(0);
    });

    it("flips the aria-selected hints on the view tabs", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        const listTab = wrapper.find("[data-test='view-toggle-list']");
        const radialTab = wrapper.find("[data-test='view-toggle-radial']");
        expect(listTab.attributes("aria-selected")).toBe("true");
        expect(radialTab.attributes("aria-selected")).toBe("false");

        await radialTab.trigger("click");
        expect(listTab.attributes("aria-selected")).toBe("false");
        expect(radialTab.attributes("aria-selected")).toBe("true");
    });

    it("sorts by heartbeat freshness, pushing the never-heartbeat trust to the end", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        // Freshness: Zebra 10s, Maple 120s, Acme never (Infinity).
        await wrapper.find("[data-test='sort-header-heartbeat']").trigger("click");
        expect(codesInOrder(wrapper)).toEqual(["ZNT", "MNT", "ANT"]);
    });

    it("renders hour and day buckets in the heartbeat column", async () => {
        const HOUR = 60 * 60;
        const DAY = 24 * HOUR;
        mockSwrvData.value = [
            {
                ...fixture[0],
                last_heartbeat: seconds(2 * HOUR)
            },
            {
                ...fixture[2],
                last_heartbeat: seconds(3 * DAY)
            }
        ];
        const wrapper = mountPage();
        const heartbeats = wrapper.findAll("[data-test='trust-heartbeat']").map(h => h.text());
        expect(heartbeats.some(t => t.includes("h ago"))).toBe(true);
        expect(heartbeats.some(t => t.includes("d ago"))).toBe(true);
    });

    it("opens the Add Trust modal when an admin clicks the button", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        const modal = wrapper.findComponent({ name: "AddTrustModal" });
        // The stub forwards its `dialog` prop verbatim — start closed.
        expect(modal.props("dialog")).toBe(false);

        await wrapper.find("[data-test='add-trust-btn']").trigger("click");
        expect(modal.props("dialog")).toBe(true);
    });

    it("closes AddTrustModal and takes the admin to the new trust's settings on My Trust, to download its kit", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();

        await wrapper.find("[data-test='add-trust-btn']").trigger("click");
        const addModal = wrapper.findComponent({ name: "AddTrustModal" });
        expect(addModal.props("dialog")).toBe(true);

        addModal.vm.$emit("on-success", {
            id: fixture[0].id,
            name: fixture[0].name
        });
        await flushPromises();

        expect(addModal.props("dialog")).toBe(false);
        expect(mockRouterPush).toHaveBeenCalledWith({
            path: "/my-trust",
            query: {
                trust: fixture[0].id,
                settings: "1"
            }
        });
    });

    it("returns to the table view when the List tab is clicked after switching to radial", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");
        expect(wrapper.find("[data-test='connection-radial-svg']").exists()).toBe(true);

        await wrapper.find("[data-test='view-toggle-list']").trigger("click");
        // Back to the table: rows are mounted again and the radial SVG is gone.
        expect(wrapper.findAll("[data-test='trust-row']").length).toBe(3);
        expect(wrapper.find("[data-test='connection-radial-svg']").exists()).toBe(false);
    });

    it("closes the Add Trust modal when AddTrustModal emits close-modal (dismiss without creating)", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();

        await wrapper.find("[data-test='add-trust-btn']").trigger("click");
        const addModal = wrapper.findComponent({ name: "AddTrustModal" });
        expect(addModal.props("dialog")).toBe(true);

        await addModal.vm.$emit("close-modal");
        expect(addModal.props("dialog")).toBe(false);
    });

    it("refreshes the shared trust-status poll cache when a new trust is created (FLIP#2539)", async () => {
        mockTrustsMutate.mockReset();
        mockSwrvData.value = fixture;
        const wrapper = mountPage();

        const addModal = wrapper.findComponent({ name: "AddTrustModal" });
        await addModal.vm.$emit("on-success", {
            id: "nt4",
            name: "Fourth Trust",
            code: "FT4",
            region: "London",
            created_at: "2026-11-10T00:00:00.000Z",
            fl_kit_slot: "Trust_4",
            fl_kit_slot_number: 4
        });

        expect(mockTrustsMutate).toHaveBeenCalledTimes(1);
        expect(mockRouterPush).toHaveBeenCalledWith({
            path: "/my-trust",
            query: {
                trust: "nt4",
                settings: "1"
            }
        });
    });

    it("sets hoverTrustId on radial mouseenter and clears it on mouseleave", async () => {
        mockSwrvData.value = fixture;
        const wrapper = mountPage();
        await wrapper.find("[data-test='view-toggle-radial']").trigger("click");

        const detail = () => wrapper.find("[data-test='radial-hover-detail']");
        expect(detail().exists()).toBe(false);

        const nodes = wrapper.find("[data-test='connection-radial-svg']").findAll("g[style*='cursor: pointer']");
        expect(nodes.length).toBe(fixture.length);
        await nodes[0].trigger("mouseenter");
        expect(detail().exists()).toBe(true);

        await nodes[0].trigger("mouseleave");
        expect(detail().exists()).toBe(false);
    });

    it("caps Trust at a third, shrinks Status and the chevron, and lets the data columns share the rest", async () => {
        const wrapper = await mountLoaded();

        // Automatic layout: a column that cannot wrap cannot be squeezed, so a long region
        // widens its own column instead of running into the next one (FLIP#1852).
        expect(wrapper.find("table").classes()).not.toContain("table-fixed");
        const headers = wrapper.findAll("th");
        expect(headers.every(h => h.classes().includes("whitespace-nowrap") && h.classes().includes("text-left")))
            .toBe(true);
        expect(wrapper.find("[data-test='sort-header-name']").classes()).toContain("w-1/3");
        const contentSized = headers.filter(h => h.classes().includes("w-px")).map(h => h.attributes("data-test"));
        expect(contentSized).toEqual(["sort-header-severity", undefined]);
        expect(wrapper.find("[data-test='trust-row']").classes()).toContain("whitespace-nowrap");
        // max-w-0 gives the cell zero min-content, so the truncate spans clip.
        const nameCell = wrapper.find("[data-test='trust-name']").element.closest("td");
        expect(nameCell?.className).toContain("max-w-0");
    });

    it("renders seven columns for a non-admin — Services dots and the drawer chevron, no admin-only ones", async () => {
        const wrapper = await mountLoaded(fixture, { permissions: [] });

        expect(wrapper.findAll("th")).toHaveLength(7);
        const row = wrapper.find("[data-test='trust-row']");
        expect(row.findAll("td")).toHaveLength(7);
        // The placeholder 7d-uptime sparkline is gone (replaced by real service dots).
        expect(wrapper.find("[data-test='trust-uptime']").exists()).toBe(false);
        expect(row.find("polyline").exists()).toBe(false);
        // The trailing cell carries the drawer-affordance chevron.
        expect(row.find("svg[data-icon='ph:caret-right']").exists()).toBe(true);
    });

    describe("project counts", () => {
        // The hub sends project_count only to a caller who can manage projects, and null to anyone else.
        const withoutCounts = fixture.map(t => ({
            ...t,
            project_count: null
        }));

        it("hides the Projects column, its sort and every count label when the hub sends no counts", async () => {
            const wrapper = await mountLoaded(withoutCounts, { permissions: [] });

            expect(wrapper.find("[data-test='sort-header-projects']").exists()).toBe(false);
            expect(wrapper.findAll("th")).toHaveLength(6);
            expect(wrapper.find("[data-test='trust-row']").findAll("td")).toHaveLength(6);
            expect(wrapper.find("[data-test='trust-projects']").exists()).toBe(false);
            expect(wrapper.find("[data-test='trust-projects-mobile']").exists()).toBe(false);
            expect(wrapper.find("[data-test='trust-row-mobile']").text()).not.toContain("project");

            await wrapper.find("[data-test='mobile-sort-btn']").trigger("click");
            expect(wrapper.find("[data-test='mobile-sort-name']").exists()).toBe(true);
            expect(wrapper.find("[data-test='mobile-sort-projects']").exists()).toBe(false);

            await wrapper.find("[data-test='view-toggle-radial']").trigger("click");
            expect(wrapper.find("[data-test='connection-radial-svg']").text()).not.toContain("project");
        });

        it("shows the Projects column and the counts when the hub sends them", async () => {
            const wrapper = await mountLoaded(fixture, { permissions: [] });

            expect(wrapper.find("[data-test='sort-header-projects']").exists()).toBe(true);
            const counts = wrapper.findAll("[data-test='trust-projects']").map(td => td.text());
            expect(counts.sort()).toEqual(["1", "3", "7"]);

            await wrapper.find("[data-test='view-toggle-radial']").trigger("click");
            expect(wrapper.find("[data-test='connection-radial-svg']").text()).toContain("7 projects");
        });
    });

    // The kit is downloaded from My Trust's settings panel, so the table has no Download column (FLIP#2182).
    describe("no kit download here", () => {
        it.each([
            ["a hub admin", undefined, 9],
            ["a Trust Admin", {
                permissions: [],
                trustAdminOf: {
                    id: "t-1",
                    name: "Trust 1",
                    code: "T"
                }
            }, 7]
        ])("gives %s no Download column", async (_who, auth, columns) => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage(auth);
            await wrapper.vm.$nextTick();

            const headers = wrapper.findAll("th").map(th => th.text());
            expect(headers).not.toContain("Download");
            // Jobs (FLIP#1739) and Upgrade are the admin-only columns, on top of the seven everyone sees.
            expect(headers).toHaveLength(columns);
            expect(wrapper.find("[data-test='trust-row']").findAll("td")).toHaveLength(columns);
        });
    });

    describe("services column", () => {
        it("renders six status dots in registry order with name · status titles", async () => {
            mockSwrvData.value = [fixture[0]]; // Zebra: fresh healthy snapshot
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const dots = wrapper.find("[data-test='trust-services']").findAll("span[title]");
            expect(dots).toHaveLength(6);
            expect(dots.map(d => d.attributes("title"))).toEqual([
                "trust-api · healthy",
                "data-access-api · healthy",
                "imaging-api · healthy",
                "XNAT · healthy",
                "OMOP · healthy",
                "dicom-node · healthy"
            ]);
            for (const dot of dots) {
                expect(dot.classes()).toContain("bg-emerald-600");
            }
        });

        it("adds an fl-client dot per net, as each net's FL server sees the trust (FLIP#2182)", async () => {
            const zebra = {
                ...fixture[0],
                services: {
                    ...fixture[0].services,
                    "fl-client": {
                        status: "unknown" as const,
                        version: "v0.16.2",
                        response_ms: null,
                        job_mode: "process"
                    }
                }
            };
            mockSwrvData.value = [zebra];
            mockFlStatus.value = ["net-1", "net-2"].map((name, i) => ({
                name,
                fl_backend: "flower",
                online: true,
                clients: [{
                    name: zebra.name,
                    code: zebra.code,
                    online: i === 0,
                    status: i === 0 ? "CONNECTED" : "no_reply"
                }]
            }));
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const dots = wrapper.find("[data-test='trust-services']").findAll("[data-test='fl-client-dot']");
            expect(dots.map(d => d.attributes("title"))).toEqual(["fl-client (net-1) · healthy", "fl-client (net-2) · down"]);
            expect(dots[1].classes()).toContain("bg-red-500");
            mockFlStatus.value = undefined;
        });

        it("greys out services for a trust that never reported a snapshot", async () => {
            mockSwrvData.value = [fixture[1]]; // Acme: offline, no snapshot
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const dots = wrapper.find("[data-test='trust-services']").findAll("span[title]");
            // trust-api derives from the (absent) heartbeat → down/red …
            expect(dots[0].attributes("title")).toBe("trust-api · down");
            expect(dots[0].classes()).toContain("bg-red-500");
            // … while the unprobeable rest render as unknown/grey.
            for (const dot of dots.slice(1)) {
                expect(dot.attributes("title")).toContain("· unknown");
                expect(dot.classes()).toContain("bg-gray-400");
            }
        });

        it("treats a stale snapshot as no data", async () => {
            mockSwrvData.value = [
                {
                    ...fixture[0],
                    services_updated_at: seconds(200)
                }
            ];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const dots = wrapper.find("[data-test='trust-services']").findAll("span[title]");
            expect(dots[3].attributes("title")).toBe("XNAT · unknown");
            expect(dots[3].classes()).toContain("bg-gray-400");
        });

        it("marks the trust Degraded with caption and amber accent when a service is down", async () => {
            const services = healthySnapshot();
            services.xnat.status = "down";
            mockSwrvData.value = [
                {
                    ...fixture[0],
                    services
                }
            ];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const row = wrapper.find("[data-test='trust-row']");
            expect(row.text()).toContain("Degraded");
            expect(row.find("[data-test='trust-failing']").text()).toContain("XNAT down");
            expect(row.find("[data-test='trust-accent']").classes()).toContain("bg-amber-500");
            const dots = row.find("[data-test='trust-services']").findAll("span[title]");
            expect(dots[3].attributes("title")).toBe("XNAT · down");
            expect(dots[3].classes()).toContain("bg-red-500");
        });

        it("paints the accent red for offline and transparent for online rows", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const accents = wrapper
                .findAll("[data-test='trust-row']")
                .map(r => r.find("[data-test='trust-accent']").classes().join(" "));
            // Severity order: Acme (offline), Maple (degraded), Zebra (online).
            expect(accents[0]).toContain("bg-red-500");
            expect(accents[1]).toContain("bg-amber-500");
            expect(accents[2]).toContain("bg-transparent");
        });

        it("shows no failing caption on an online row", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            expect(wrapper.find("[data-test='trust-failing']").exists()).toBe(false);
        });
    });

    describe("trust detail drawer wiring", () => {
        const drawer = (wrapper: ReturnType<typeof mountPage>) => wrapper.find("[data-test='trust-detail-drawer']");

        it("opens the drawer for the clicked row", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            expect(drawer(wrapper).attributes("data-show")).toBe("false");
            await wrapper.findAll("[data-test='trust-row']")[2].trigger("click"); // Zebra (online, last in severity order)
            expect(drawer(wrapper).attributes("data-show")).toBe("true");
            expect(drawer(wrapper).attributes("data-trust-id")).toBe("t1");
        });

        it("swaps the drawer to another trust when a different row is clicked", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            await wrapper.findAll("[data-test='trust-row']")[2].trigger("click");
            await wrapper.findAll("[data-test='trust-row']")[0].trigger("click"); // Acme (offline, first)
            expect(drawer(wrapper).attributes("data-trust-id")).toBe("t2");
        });

        it("opens via keyboard — rows are focusable and react to Enter", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const row = wrapper.find("[data-test='trust-row']");
            expect(row.attributes("tabindex")).toBe("0");
            await row.trigger("keydown.enter");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");
        });

        it("closes when the drawer emits close", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            await wrapper.find("[data-test='trust-row']").trigger("click");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");

            await wrapper.findComponent({ name: "TrustDetailDrawer" }).vm.$emit("close");
            expect(drawer(wrapper).attributes("data-show")).toBe("false");
        });

        it("auto-closes when the selected trust disappears from the roster", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            await wrapper.findAll("[data-test='trust-row']")[2].trigger("click");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");

            mockSwrvData.value = [fixture[1]]; // Zebra no longer registered
            await wrapper.vm.$nextTick();
            expect(drawer(wrapper).attributes("data-show")).toBe("false");
        });

        it("opens from a mobile stacked row tap too", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            await wrapper.find("[data-test='trust-row-mobile']").trigger("click");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");
        });

        it("mobile rows are keyboard-reachable buttons", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const row = wrapper.find("[data-test='trust-row-mobile']");
            expect(row.attributes("role")).toBe("button");
            expect(row.attributes("tabindex")).toBe("0");
            await row.trigger("keydown.enter");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");
        });

        it("mobile rows activate on Space too, without scrolling the page", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            // Same role="button" contract as the desktop row. The handler is
            // .prevent because on a touch device Space would otherwise page-scroll
            // the list out from under the row the user just activated.
            const event = new KeyboardEvent("keydown", {
                key: " ",
                cancelable: true
            });
            wrapper.find("[data-test='trust-row-mobile']").element.dispatchEvent(event);
            await wrapper.vm.$nextTick();

            expect(drawer(wrapper).attributes("data-show")).toBe("true");
            expect(event.defaultPrevented).toBe(true);
        });

        it("rows activate on Space as their button role promises", async () => {
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            // role="button" commits to both Enter and Space; without the handler
            // Space just scrolls the page.
            await wrapper.find("[data-test='trust-row']").trigger("keydown.space");
            expect(drawer(wrapper).attributes("data-show")).toBe("true");
        });
    });

    describe("mobile stacked trust rows (design 3a)", () => {
        const mobileCodes = (wrapper: ReturnType<typeof mountPage>): string[] =>
            wrapper.findAll("[data-test='trust-row-mobile']").map(r => {
                const code = r.find("[data-test='trust-code-mobile']");

                return code.exists() ? code.text() : "";
            });

        it("renders a stacked row per trust below sm and hides the table there", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const list = wrapper.find("[data-test='trusts-stacked-list']");
            expect(list.classes()).toContain("sm:hidden");
            expect(wrapper.findAll("[data-test='trust-row-mobile']")).toHaveLength(fixture.length);

            const tableWrap = wrapper.find("table").element.parentElement;
            expect(tableWrap?.className).toContain("hidden");
            expect(tableWrap?.className).toContain("sm:block");
        });

        it("stacks name, code, pill, meta line and service dots into two lines", async () => {
            mockSwrvData.value = [fixture[0]]; // Zebra: online, London, 1 project
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const row = wrapper.find("[data-test='trust-row-mobile']");
            expect(row.text()).toContain("Zebra NHS Trust");
            expect(row.find("[data-test='trust-code-mobile']").text()).toBe("ZNT");
            expect(row.text()).toContain("Online");
            expect(row.text()).toContain("London");
            expect(row.text()).toContain("ago");
            expect(row.text()).toContain("1 project");
            // The placeholder sparkline is gone; real per-service dots take its place.
            expect(row.find("svg polyline").exists()).toBe(false);
            expect(row.find("[data-test='trust-services-mobile']").findAll("span[title]")).toHaveLength(6);
        });

        it("tints the offline stacked row and its heartbeat red", async () => {
            mockSwrvData.value = [fixture[1]]; // Acme: null heartbeat → offline
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const row = wrapper.find("[data-test='trust-row-mobile']");
            expect(row.classes().some(c => c.startsWith("bg-red"))).toBe(true);
            expect(row.find("[data-test='trust-heartbeat-mobile']").classes().join(" ")).toContain("text-red-600");
        });

        it("sorts from the mobile sort menu and toggles direction on repeat", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            expect(wrapper.find("[data-test='mobile-sort-btn']").text()).toContain("Sort: Severity ↑");

            // Fixture project counts: Zebra=1, Maple=3, Acme=7.
            await wrapper.find("[data-test='mobile-sort-btn']").trigger("click");
            await wrapper.find("[data-test='mobile-sort-projects']").trigger("click");
            expect(mobileCodes(wrapper)).toEqual(["ZNT", "MNT", "ANT"]);
            expect(wrapper.find("[data-test='mobile-sort-btn']").text()).toContain("Sort: Projects ↑");

            await wrapper.find("[data-test='mobile-sort-btn']").trigger("click");
            await wrapper.find("[data-test='mobile-sort-projects']").trigger("click");
            expect(mobileCodes(wrapper)).toEqual(["ANT", "MNT", "ZNT"]);
            expect(wrapper.find("[data-test='mobile-sort-btn']").text()).toContain("Sort: Projects ↓");
        });

        it("applies the active filter tile to the stacked rows too", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();

            await wrapper.find("[data-test='filter-tile-offline']").trigger("click");
            expect(mobileCodes(wrapper)).toEqual(["ANT"]);
        });
    });

    describe("summary filter tiles", () => {
        // Fixture states: Zebra (ZNT) online, Maple (MNT) degraded, Acme (ANT) offline.
        it("renders one tile per connection state with its count", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            expect(wrapper.find("[data-test='filter-tile-count-online']").text()).toBe("1");
            expect(wrapper.find("[data-test='filter-tile-count-degraded']").text()).toBe("1");
            expect(wrapper.find("[data-test='filter-tile-count-offline']").text()).toBe("1");
        });

        it("filters the table to a state on click and resets on a second click", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();
            const tile = wrapper.find("[data-test='filter-tile-offline']");

            await tile.trigger("click");
            expect(tile.attributes("aria-pressed")).toBe("true");
            expect(codesInOrder(wrapper)).toEqual(["ANT"]);

            await tile.trigger("click");
            expect(tile.attributes("aria-pressed")).toBe("false");
            expect(codesInOrder(wrapper)).toEqual(["ANT", "MNT", "ZNT"]);
        });

        it("switches the filter when a different tile is clicked", async () => {
            mockSwrvData.value = fixture;
            const wrapper = mountPage();

            await wrapper.find("[data-test='filter-tile-offline']").trigger("click");
            await wrapper.find("[data-test='filter-tile-degraded']").trigger("click");
            expect(codesInOrder(wrapper)).toEqual(["MNT"]);
        });

        it("explains an empty filtered table instead of claiming no trusts exist", async () => {
            // All fixture trusts online → the offline filter empties the table.
            mockSwrvData.value = [fixture[0]];
            const wrapper = mountPage();

            await wrapper.find("[data-test='filter-tile-offline']").trigger("click");
            expect(wrapper.findAll("[data-test='trust-row']")).toHaveLength(0);
            expect(wrapper.text()).toContain("No trusts match this filter.");
            expect(wrapper.text()).not.toContain("No trusts registered yet.");
        });
    });
});
