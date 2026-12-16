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
import { reactive, ref } from "vue";

import { ICohortSnapshot, IImagingProjectStatus } from "@/services/project-service";
import { useSiteDetailsStore } from "@/store/siteDetailsStore";

import ProjectStatus from "../ProjectStatus.vue";
import { ProjectStatusComponent } from "../selectors";

const mockRoute = reactive({
    name: "ProjectView",
    fullPath: "/project/test-project-id",
    path: "/project/test-project-id",
    params: { projectId: "test-project-id" } as Record<string, string>
});

vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => mockRoute
    };
});

const mockSwrvData = ref<IImagingProjectStatus[] | undefined>(undefined);
const mockSwrvError = ref<Error | null>(null);
// The card also reads the cohort snapshots (each trust's expected study count), by its own key.
const mockSnapshotData = ref<ICohortSnapshot[] | undefined>(undefined);

vi.mock("swrv", () => ({
    default: (key: string | (() => string)) => {
        const resolved = typeof key === "function" ? key() : key;
        if (resolved.includes("cohort-snapshots")) {
            return {
                data: mockSnapshotData,
                mutate: vi.fn(),
                error: ref(null)
            };
        }

        return {
            data: mockSwrvData,
            mutate: vi.fn(),
            error: mockSwrvError
        };
    }
}));

const snapshot = (
    trustId: string,
    rowCount: number | null,
    overrides: Partial<ICohortSnapshot> = {}
): ICohortSnapshot => ({
    trustId,
    trustName: trustId,
    status: "frozen",
    error: null,
    rowCount,
    approvedRecordCount: rowCount,
    hasAccessions: true,
    snapshotAt: "2026-12-14T10:00:00Z",
    queryId: null,
    ...overrides
});

const importedTrust = (
    trustId: string,
    successful: number,
    projectCreationCompleted = true
): IImagingProjectStatus => ({
    trustId,
    trustName: trustId,
    projectCreationCompleted,
    importStatus: {
        successful,
        failed: 0,
        processing: 0,
        queued: 0,
        queueFailed: 0
    },
    reimportCount: 0
});

vi.mock("@/composables/useErrorHandler", () => ({ default: vi.fn() }));

const stubs = {
    // Has its own useSWRV call; stubbed so this spec's single-ref swrv mock stays
    // scoped to the imaging-status fetch. Covered by cohort-snapshot-summary.spec.ts.
    CohortSnapshotSummary: { template: "<div data-test='cohort-snapshot-stub' />" },
    "icon-ph-check-bold": { template: "<span data-test-icon='check' />" },
    "icon-ph-clock": { template: "<span data-test-icon='clock' />" },
    "icon-ph-warning-circle-fill": { template: "<span data-test-icon='exclamation' />" },
    "icon-ph-arrows-clockwise": { template: "<span data-test-icon='refresh' />" },
    "icon-ph-x-circle-fill": { template: "<span data-test-icon='x-circle' />" },
    Transition: { template: "<div><slot /></div>" }
};

const mockTrustData: IImagingProjectStatus[] = [
    {
        trustId: "trust-1",
        trustName: "Alpha Trust",
        projectCreationCompleted: true,
        importStatus: {
            successful: 10,
            failed: 2,
            processing: 3,
            queued: 5,
            queueFailed: 1
        },
        reimportCount: 2
    },
    {
        trustId: "trust-2",
        trustName: "Beta Trust",
        projectCreationCompleted: false,
        importStatus: undefined,
        reimportCount: undefined
    },
    {
        trustId: "trust-3",
        trustName: "Gamma Trust",
        projectCreationCompleted: true,
        importStatus: undefined,
        reimportCount: 5
    }
];

// Separate signature so "pass undefined explicitly" actually reaches the
// store mutation — using a default-parameter value would swallow an
// explicit `undefined` and reinstate the 5.
function mountProjectStatus(canLoad = true, ...overrides: [(number | undefined)?, number?]) {
    const maxReimportCount = overrides.length ? overrides[0] : 5;
    const cohortSize = overrides[1];
    // Seed the siteDetailsStore with the cap the component reads from,
    // mirroring what /site/details populates at runtime. Tests default to
    // 5 so the existing "2 / 5" / "5 / 5" assertions keep holding.
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        stubActions: false
    });
    const store = useSiteDetailsStore(pinia);
    store.maxReimportCount = maxReimportCount;

    return mount(ProjectStatus, {
        props: {
            canLoad,
            cohortSize
        },
        global: {
            plugins: [pinia],
            stubs,
            directives: { tippy: () => {} }
        }
    });
}

beforeEach(() => {
    mockSwrvData.value = undefined;
    mockSwrvError.value = null;
    mockSnapshotData.value = undefined;
});

describe("ProjectStatus", () => {
    describe("rendering", () => {
        it("mounts without errors", () => {
            const wrapper = mountProjectStatus();
            expect(wrapper.exists()).toBe(true);
        });

        it("shows the project status container when canLoad is true", () => {
            const wrapper = mountProjectStatus(true);
            expect(wrapper.find(ProjectStatusComponent.container).exists()).toBe(true);
        });

        it("hides the project status container when canLoad is false", () => {
            const wrapper = mountProjectStatus(false);
            expect(wrapper.find(ProjectStatusComponent.container).exists()).toBe(false);
        });
    });

    describe("locked state when canLoad is false", () => {
        it("shows an info alert about project approval being required", () => {
            const wrapper = mountProjectStatus(false);
            const alerts = wrapper.findAllComponents({ name: "AiAlert" });
            const approvalAlert = alerts.find(a => a.props("text")?.includes("Project approval is required"));

            expect(approvalAlert).toBeDefined();
        });

        it("shows skeleton placeholders", () => {
            const wrapper = mountProjectStatus(false);
            const skeletons = wrapper.findAllComponents({ name: "AiSkeleton" });

            expect(skeletons.length).toBeGreaterThan(0);
        });

        it("keeps the approval-required alert under the title instead of vertically centring it", () => {
            const wrapper = mountProjectStatus(false);

            const alert = wrapper.find("[data-test=approval-required-alert]");
            expect(alert.exists()).toBe(true);
            // m-auto would centre the alert in the now fill-height flex-column card.
            expect(alert.classes()).not.toContain("m-auto");
            expect(alert.classes()).toContain("shrink-0");
        });
    });

    describe("loading state", () => {
        it("shows skeleton loading indicators when data is null", () => {
            const wrapper = mountProjectStatus(true);
            const skeletons = wrapper.findAllComponents({ name: "AiSkeleton" });

            expect(skeletons.length).toBeGreaterThan(0);
        });

        it("does not show the trust list when loading", () => {
            const wrapper = mountProjectStatus(true);
            const list = wrapper.find("ul[role='list']");

            expect(list.exists()).toBe(false);
        });
    });

    describe("loaded state with data", () => {
        beforeEach(() => {
            mockSwrvData.value = mockTrustData;
        });

        it("displays trust names sorted alphabetically", () => {
            const wrapper = mountProjectStatus(true);
            const trustNames = [
                wrapper.find("[data-test=trust-name-trust-1]"),
                wrapper.find("[data-test=trust-name-trust-2]"),
                wrapper.find("[data-test=trust-name-trust-3]")
            ];

            expect(trustNames[0].text()).toBe("Alpha Trust");
            expect(trustNames[1].text()).toBe("Beta Trust");
            expect(trustNames[2].text()).toBe("Gamma Trust");
        });

        it("shows a check icon for trusts with completed project creation", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=project-creation-complete-trust-1]").exists()).toBe(true);
        });

        it("shows a clock icon for trusts with incomplete project creation", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=project-creation-incomplete-trust-2]").exists()).toBe(true);
        });

        it("displays import statistics for trusts with importStatus", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=successful-imports-trust-1]").text()).toBe("10");
            expect(wrapper.find("[data-test=processing-imports-trust-1]").text()).toBe("3");
            expect(wrapper.find("[data-test=queued-imports-trust-1]").text()).toBe("5");
            expect(wrapper.find("[data-test=failed-imports-trust-1]").text()).toBe("3");
        });

        it("renders the empty-state import bar for every card so the footer pins to the bottom", () => {
            // Without the bar when importStatus is absent, "Awaiting creation"
            // would float mid-card next to a tall sibling in the grid. The bar
            // always renders, with the "— / no imports yet" branch covering both
            // incomplete-creation and completed-but-no-imports trusts.
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=import-bar-trust-1]").exists()).toBe(true);
            expect(wrapper.find("[data-test=import-bar-trust-2]").exists()).toBe(true);
            expect(wrapper.find("[data-test=import-bar-trust-3]").exists()).toBe(true);

            const trust2Bar = wrapper.find("[data-test=import-bar-trust-2]");
            expect(wrapper.find("[data-test=pct-retrieved-trust-2]").text()).toBe("—");
            expect(trust2Bar.text()).toContain("no imports yet");

            const trust3Bar = wrapper.find("[data-test=import-bar-trust-3]");
            expect(wrapper.find("[data-test=pct-retrieved-trust-3]").text()).toBe("—");
            expect(trust3Bar.text()).toContain("no imports yet");
        });

        it("no longer renders the separate awaiting-import-status alert", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=import-status-warning-trust-3]").exists()).toBe(false);
        });
    });

    describe("overview sidebar", () => {
        beforeEach(() => {
            mockSwrvData.value = mockTrustData;
        });

        it("shows correct project creation count", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find(ProjectStatusComponent.overviewProjectCreation).text()).toBe("2/3");
        });

        it("shows correct study retrieval total", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find(ProjectStatusComponent.overviewImageRetrieval).text()).toBe("10");
        });

        it("floors near-complete retrieval percentages instead of rounding them up", () => {
            mockSwrvData.value = [
                {
                    trustId: "trust-floor",
                    trustName: "Floor Trust",
                    projectCreationCompleted: true,
                    importStatus: {
                        successful: 999,
                        failed: 1,
                        processing: 0,
                        queued: 0,
                        queueFailed: 0
                    },
                    reimportCount: 0
                }
            ];

            const wrapper = mountProjectStatus(true, 5, 1000);

            // The component formats the cohort size with toLocaleString() and no explicit
            // locale, so derive the expected label the same way instead of hard-coding "1,000".
            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text())
                .toBe(`99% of ${(1000).toLocaleString()} studies`);
            expect(wrapper.find("[data-test=pct-retrieved-trust-floor]").text()).toBe("99%");
        });
    });

    // FLIP#2582: the target is the onboarded trusts' frozen cohorts, in studies, not the project's
    // whole cohort size, which counted series rows and every queried trust.
    describe("retrieval target", () => {
        it("reaches 100% when every trust has imported its studies, whatever the old row count said", () => {
            // The prostate demo: 145 studies over two trusts, recorded as a 435-row cohort size.
            mockSwrvData.value = [importedTrust("gstt", 76), importedTrust("kch", 69)];
            mockSnapshotData.value = [snapshot("gstt", 76), snapshot("kch", 69)];

            const wrapper = mountProjectStatus(true, 5, 435);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("100% of 145 studies");
        });

        it("counts only the trusts that onboarded", () => {
            // Alpha onboarded and imported half its studies. Beta has no XNAT project yet, and a third
            // trust was queried but never approved: only the project's cohort size still includes them.
            mockSwrvData.value = [importedTrust("alpha", 50), importedTrust("beta", 0, false)];
            mockSnapshotData.value = [snapshot("alpha", 100), snapshot("beta", 80)];

            const wrapper = mountProjectStatus(true, 5, 300);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("50% of 100 studies");
        });

        it("expects no studies from a trust whose cohort has no accessions", () => {
            mockSwrvData.value = [importedTrust("alpha", 40), importedTrust("tabular", 0)];
            mockSnapshotData.value = [snapshot("alpha", 40), snapshot("tabular", 25, { hasAccessions: false })];

            const wrapper = mountProjectStatus(true, 5, 65);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("100% of 40 studies");
        });

        it("falls back to the approved approval-time count while a freeze is pending", () => {
            mockSwrvData.value = [importedTrust("alpha", 30)];
            mockSnapshotData.value = [snapshot("alpha", null, {
                status: "pending",
                approvedRecordCount: 60
            })];

            const wrapper = mountProjectStatus(true, 5, 999);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("50% of 60 studies");
        });

        it("uses the project's cohort size until an onboarded trust has reported any count", () => {
            mockSwrvData.value = [importedTrust("alpha", 30)];

            const wrapper = mountProjectStatus(true, 5, 60);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("50% of 60 studies");
        });

        it("treats a snapshots body that is not a list as no snapshots", () => {
            mockSwrvData.value = [importedTrust("alpha", 30)];
            // An empty 200, as a catch-all or a misbehaving proxy answers.
            mockSnapshotData.value = "" as unknown as ICohortSnapshot[];

            const wrapper = mountProjectStatus(true, 5, 60);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("50% of 60 studies");
        });

        it("says the target is not known when nothing gives one", () => {
            mockSwrvData.value = [importedTrust("alpha", 30)];

            const wrapper = mountProjectStatus(true, 5);

            expect(wrapper.find(ProjectStatusComponent.overviewRetrievalPercent).text()).toBe("expected total not known yet");
        });
    });

    describe("trust list", () => {
        beforeEach(() => {
            mockSwrvData.value = mockTrustData;
        });

        it("does not render a trust filter search", () => {
            const wrapper = mountProjectStatus(true);

            expect(wrapper.findComponent({ name: "AiSearch" }).exists()).toBe(false);
            expect(wrapper.find("[data-test=trust-name-trust-1]").exists()).toBe(true);
            expect(wrapper.find("[data-test=trust-name-trust-2]").exists()).toBe(true);
            expect(wrapper.find("[data-test=trust-name-trust-3]").exists()).toBe(true);
        });

        it("scrolls the trust grid on its own while the header and overview row stay pinned", () => {
            const wrapper = mountProjectStatus(true);

            const grid = wrapper.find("ul[role=list]");
            expect(grid.classes()).toContain("overflow-y-auto");
            expect(grid.classes()).toContain("flex-1");
            expect(grid.classes()).toContain("min-h-0");
            // Without auto-rows-max / content-start the definite-height grid
            // stretches its auto rows into the free space, so a short roster gets
            // every trust card stretched to fill the scroller instead of sized to
            // its content (the <li> is not a scroll container, so it never collapses).
            expect(grid.classes()).toContain("auto-rows-max");
            expect(grid.classes()).toContain("content-start");

            // The five-stat overview is a sibling of the scroller, not inside it.
            const overview = wrapper.find("[data-test=overview-project-creation]")
                .element.closest("div.grid-cols-5");
            expect(overview?.className).toContain("shrink-0");
            expect(grid.element.contains(overview)).toBe(false);
        });
    });

    describe("conditional display logic", () => {
        beforeEach(() => {
            mockSwrvData.value = mockTrustData;
        });

        it("shows the reimport count against the max with a green icon when below max", () => {
            const wrapper = mountProjectStatus(true);
            const trust1ReimportStatus = wrapper.find("[data-test=project-reimport-status-trust-1]");

            expect(trust1ReimportStatus.exists()).toBe(true);
            expect(trust1ReimportStatus.text()).toBe("2 / 5");
            // The reimport icon (sibling SVG) should be green for below-max counts
            const icon = trust1ReimportStatus.element.parentElement!.querySelector("svg");
            expect(icon!.classList.contains("text-green-500")).toBe(true);
        });

        it("shows the reimport count against the max with a yellow icon when it reaches max", () => {
            const wrapper = mountProjectStatus(true);
            const trust3ReimportStatus = wrapper.find("[data-test=project-reimport-status-trust-3]");

            expect(trust3ReimportStatus.exists()).toBe(true);
            expect(trust3ReimportStatus.text()).toBe("5 / 5");
            const icon = trust3ReimportStatus.element.parentElement!.querySelector("svg");
            expect(icon!.classList.contains("text-yellow-500")).toBe(true);
        });

        it("shows 'Created' text for trusts with completed project creation", () => {
            const wrapper = mountProjectStatus(true);
            const trust1Li = wrapper.findAll("li").find(li => li.find("[data-test=trust-name-trust-1]").exists())!;

            expect(trust1Li.text()).toContain("Created");
        });

        it("shows 'Awaiting creation…' text for trusts with incomplete project creation", () => {
            const wrapper = mountProjectStatus(true);
            const trust2Li = wrapper.findAll("li").find(li => li.find("[data-test=trust-name-trust-2]").exists())!;

            expect(trust2Li.text()).toContain("Awaiting creation…");
        });

        it("does not show import-status-warning for trusts with incomplete creation", () => {
            const wrapper = mountProjectStatus(true);

            // trust-2 has projectCreationCompleted=false and importStatus=undefined
            // The alert requires BOTH !importStatus AND projectCreationCompleted
            expect(wrapper.find("[data-test=import-status-warning-trust-2]").exists()).toBe(false);
        });

        it("shows zeroed legend counts for trusts without importStatus", () => {
            // Empty-state bar still renders the legend so card heights stay
            // consistent across the grid; counts read 0 across the board.
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find("[data-test=successful-imports-trust-2]").text()).toBe("0");
            expect(wrapper.find("[data-test=processing-imports-trust-2]").text()).toBe("0");
            expect(wrapper.find("[data-test=queued-imports-trust-2]").text()).toBe("0");
            expect(wrapper.find("[data-test=failed-imports-trust-2]").text()).toBe("0");

            expect(wrapper.find("[data-test=successful-imports-trust-3]").text()).toBe("0");
        });

        it("does not show reimport section for trusts with incomplete creation", () => {
            const wrapper = mountProjectStatus(true);

            // trust-2 has projectCreationCompleted=false, reimportCount=undefined
            expect(wrapper.find("[data-test=project-reimport-status-trust-2]").exists()).toBe(false);
        });

        it("hides the reimport badge until /site/details populates maxReimportCount", () => {
            // Before the first site-details fetch lands, maxReimportCount is
            // undefined in the store. Rendering the badge would require a
            // display threshold we don't know yet, so the component must wait.
            mockSwrvData.value = mockTrustData;
            const wrapper = mountProjectStatus(true, undefined);

            expect(wrapper.find("[data-test=project-reimport-status-trust-1]").exists()).toBe(false);
            expect(wrapper.find("[data-test=project-reimport-status-trust-3]").exists()).toBe(false);
        });
    });

    describe("route change behavior", () => {
        it("clears data when route projectId changes", async () => {
            mockSwrvData.value = mockTrustData;
            const wrapper = mountProjectStatus(true);

            expect(wrapper.findAll("li").length).toBe(3);

            mockRoute.params = { projectId: "different-project-id" };
            await wrapper.vm.$nextTick();

            // Data should be cleared, showing loading skeletons
            expect(wrapper.find("ul[role='list']").exists()).toBe(false);
        });

        afterEach(() => {
            mockRoute.params = { projectId: "test-project-id" };
        });
    });

    describe("empty data", () => {
        it("shows awaiting message when data is an empty array", () => {
            mockSwrvData.value = [];
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find(ProjectStatusComponent.noProjectStatusMessage).exists()).toBe(true);
        });

        it("lets the awaiting message own the fill-height area instead of sharing it with an empty grid", () => {
            mockSwrvData.value = [];
            const wrapper = mountProjectStatus(true);

            // The grid and the message are both flex-1. Rendered as siblings they
            // split the card's height ~50/50 around an empty scroller, so the
            // grid must not render at all when there is nothing to list.
            expect(wrapper.find("ul[role=list]").exists()).toBe(false);
            const message = wrapper.find(ProjectStatusComponent.noProjectStatusMessage);
            expect(message.element.parentElement?.className).toContain("flex-1");
        });

        it("displays correct overview counts with empty data", () => {
            mockSwrvData.value = [];
            const wrapper = mountProjectStatus(true);

            expect(wrapper.find(ProjectStatusComponent.overviewProjectCreation).text()).toBe("0/0");
            expect(wrapper.find(ProjectStatusComponent.overviewImageRetrieval).text()).toBe("0");
        });

        it("does not show overview sidebar when data is undefined", () => {
            mockSwrvData.value = undefined;
            const wrapper = mountProjectStatus(true);

            // When data is undefined, the skeleton loading state is shown, not the data view
            expect(wrapper.find(ProjectStatusComponent.overviewProjectCreation).exists()).toBe(false);
        });
    });
});

describe("ProjectStatus — XNAT import error states (FLIP#1022)", () => {
    const lastSeen = "2026-08-21T13:58:00Z";

    function trustInState(
        connectionState: IImagingProjectStatus["connectionState"],
        overrides: Partial<IImagingProjectStatus> = {}
    ): IImagingProjectStatus {
        return {
            trustId: "trust-1",
            trustName: "Alpha Trust",
            projectCreationCompleted: true,
            importStatus: {
                successful: 300,
                failed: 0,
                processing: 0,
                queued: 0,
                queueFailed: 0
            },
            reimportCount: 0,
            connectionState,
            lastSeenAt: lastSeen,
            ...overrides
        };
    }

    describe("healthy", () => {
        it("shows the Created footer and no error rim", () => {
            mockSwrvData.value = [trustInState("ok")];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=project-creation-complete-trust-1]").exists()).toBe(true);
            expect(wrapper.find("[data-test=import-error-trust-1]").exists()).toBe(false);
            expect(wrapper.find("[data-test=last-known-tag-trust-1]").exists()).toBe(false);
        });

        it("treats a missing connectionState as healthy", () => {
            // A hub that predates this field must not make every card look broken.
            mockSwrvData.value = [trustInState(undefined, { lastSeenAt: undefined })];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=import-error-trust-1]").exists()).toBe(false);
        });
    });

    describe("connection lost", () => {
        it("shows the unreachable footer message", () => {
            mockSwrvData.value = [trustInState("unreachable")];
            const wrapper = mountProjectStatus();

            const footer = wrapper.find("[data-test=import-error-trust-1]");
            expect(footer.exists()).toBe(true);
            expect(footer.text()).toContain("Trust XNAT not reachable");
            expect(footer.text()).toContain("did not respond");
            expect(footer.text()).toContain("Showing last known counts");
        });

        it("keeps the last known percentage instead of dropping to zero", () => {
            mockSwrvData.value = [trustInState("unreachable")];
            const wrapper = mountProjectStatus(true, 5, 300);

            expect(wrapper.find("[data-test=pct-retrieved-trust-1]").text()).toBe("100%");
            expect(wrapper.find("[data-test=successful-imports-trust-1]").text()).toBe("300");
        });

        it("marks the counts as last known, with the time they were last confirmed", () => {
            mockSwrvData.value = [trustInState("unreachable")];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=last-known-tag-trust-1]").text()).toBe("Last known");
            expect(wrapper.find("[data-test=import-count-trust-1]").text()).toMatch(/at \d{2}:\d{2}/);
        });

        it("reads the API's offset-less last-seen time as UTC, not browser-local time", () => {
            // flip-api stores it without a time zone. 13:58 UTC is 14:58 in London in August.
            mockSwrvData.value = [trustInState("unreachable", { lastSeenAt: "2026-08-21T13:58:00" })];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=import-count-trust-1]").text()).toContain("at 14:58");
        });

        it("omits the timestamp when the counts have never been confirmed", () => {
            mockSwrvData.value = [trustInState("unreachable", { lastSeenAt: undefined })];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=import-count-trust-1]").text()).not.toContain("at ");
        });

        it("omits the timestamp rather than printing 'Invalid Date' when it cannot be parsed", () => {
            mockSwrvData.value = [trustInState("unreachable", { lastSeenAt: "not-a-timestamp" })];
            const wrapper = mountProjectStatus();

            const count = wrapper.find("[data-test=import-count-trust-1]").text();
            expect(count).not.toContain("Invalid Date");
            expect(count).not.toContain("at ");
            expect(count).toContain("300");
        });

        it("counts a trust that reports no successful field as zero retrieved", () => {
            // A partial importStatus must still render a count, not "undefined / 5".
            mockSwrvData.value = [
                trustInState("unreachable", {
                    importStatus: {
                        failed: 0,
                        processing: 5,
                        queued: 0,
                        queueFailed: 0
                    } as IImagingProjectStatus["importStatus"]
                })
            ];
            const wrapper = mountProjectStatus();

            expect(wrapper.find("[data-test=import-count-trust-1]").text()).toContain("0 / 5");
        });
    });

    describe("project missing on XNAT", () => {
        it("shows the project-not-found footer message", () => {
            mockSwrvData.value = [trustInState("project-missing")];
            const wrapper = mountProjectStatus();

            const footer = wrapper.find("[data-test=import-error-trust-1]");
            expect(footer.exists()).toBe(true);
            expect(footer.text()).toContain("Trust XNAT reachable, but project not found");
            expect(footer.text()).toContain("no longer exists at the Trust");
            expect(footer.text()).toContain("Contact an XNAT administrator");
        });

        it("still keeps the last known counts on screen", () => {
            mockSwrvData.value = [trustInState("project-missing")];
            const wrapper = mountProjectStatus(true, 5, 300);

            expect(wrapper.find("[data-test=pct-retrieved-trust-1]").text()).toBe("100%");
            expect(wrapper.find("[data-test=last-known-tag-trust-1]").exists()).toBe(true);
        });

        // The two states send an admin to different places, so they must contrast on
        // reachability rather than both reading as some flavour of "can't find the project".
        it("distinguishes itself from the unreachable state", () => {
            mockSwrvData.value = [trustInState("project-missing")];
            const missing = mountProjectStatus().find("[data-test=import-error-trust-1]").text();

            mockSwrvData.value = [trustInState("unreachable")];
            const unreachable = mountProjectStatus().find("[data-test=import-error-trust-1]").text();

            expect(missing).not.toBe(unreachable);
            expect(missing).toContain("reachable, but project not found");
            expect(unreachable).toContain("not reachable");
            expect(unreachable).not.toContain("project not found");
        });
    });

    describe("recovery", () => {
        it("returns to the healthy footer once the trust reports ok again", async () => {
            mockSwrvData.value = [trustInState("unreachable")];
            const wrapper = mountProjectStatus();
            expect(wrapper.find("[data-test=import-error-trust-1]").exists()).toBe(true);

            mockSwrvData.value = [trustInState("ok")];
            await wrapper.vm.$nextTick();

            expect(wrapper.find("[data-test=import-error-trust-1]").exists()).toBe(false);
            expect(wrapper.find("[data-test=project-creation-complete-trust-1]").exists()).toBe(true);
        });
    });
});
