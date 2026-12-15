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
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { ref } from "vue";

import { IProject, IProjectTrust, ProjectStatus, TrustApprovalStatus } from "@/services/project-service";
import { TRUST_CHIP_DOTTED_PADDING, TRUST_CHIP_PLAIN_PADDING } from "@/utils/trust-chip";

import Page from "../projects.vue";

interface ProjectsResponse {
    data: IProject[];
    totalPages: number;
    page: number;
}

const mockSwrvData = ref<ProjectsResponse | undefined>(undefined);

// The page's SWRV key (the projects URL with its query params), captured at mount so tests
// can assert what the filters put on the request.
let capturedKey: (() => string) | undefined;

vi.mock("swrv", () => ({
    default: (key: () => string) => {
        capturedKey = key;

        return {
            data: mockSwrvData,
            mutate: vi.fn(),
            error: ref(null)
        };
    }
}));

const stubs = {
    AiCard: { template: "<div><slot /></div>" },
    AiButton: {
        // Forward attrs (data-test) and emit click so tests can target the
        // primary "Create project" button.
        inheritAttrs: false,
        template: "<button v-bind=\"$attrs\" @click=\"$emit('click', $event)\"><slot /></button>"
    },
    AiLoader: { template: "<div />" },
    AiSearch: {
        props: ["modelValue"],
        emits: ["update:modelValue"],
        template: "<input data-test='project-search' :value='modelValue' @input='$emit(\"update:modelValue\", $event.target.value)' />"
    },
    AiPagination: {
        // A single stubbed control that moves to page 2, so tests can see a filter reset the page.
        template: "<button data-test='go-page-2' @click=\"$emit('page-update', 2)\" />",
        emits: ["page-update"]
    },
    CreateProjectModal: { template: "<div data-test='create-project-modal' />" },
    // The global test setup stubs router-link with an empty (no-slot) stub;
    // override it so project rows actually render their content.
    "router-link": {
        template: "<a><slot /></a>",
        props: ["to"]
    },
    "icon-ph-list-bullets-duotone": { template: "<span />" },
    "icon-ph-squares-four-duotone": { template: "<span />" },
    "icon-ph-archive-duotone": { template: "<span />" },
    "icon-ph-users-three-duotone": { template: "<span />" },
    "icon-healthicons-xray-outline": { template: "<span />" },
    "icon-healthicons-register-book-outline": { template: "<span />" }
};

const trust = (id: string, code: string, status: TrustApprovalStatus): IProjectTrust => ({
    id,
    name: `${code} NHS Foundation Trust`,
    code,
    status
});

const makeProject = (status: ProjectStatus, trusts: IProjectTrust[]): IProject => ({
    id: `p-${status}`,
    name: "Stroke triage from CT",
    description: "Multi-trust evaluation of an acute-stroke triage model.",
    ownerId: "u1",
    ownerEmail: "r.patel@example.com",
    creationtimestamp: new Date().toISOString(),
    status,
    users: [],
    approvedTrusts: trusts
});

const setProject = (project: IProject): void => {
    mockSwrvData.value = {
        data: [project],
        totalPages: 1,
        page: 1
    };
};

function mountPage(options: { permissions?: string[] } = {}) {
    const { permissions = ["CanCreateProjects"] } = options;

    return mount(Page, {
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: {
                    auth: {
                        user: {
                            userId: "u1",
                            permissions
                        }
                    }
                }
            })],
            stubs
        }
    });
}

beforeEach(() => {
    mockSwrvData.value = undefined;
});

afterEach(() => {
    vi.useRealTimers();
});

describe("Projects Page", () => {
    test("Renders Component", () => {
        expect(mountPage().exists()).toBe(true);
    });

    test("a staged-but-unapproved trust still shows as a chip on the card", async () => {
        // Filtering trusts to approved=true would hide a freshly staged
        // trust, and the card would claim "No trusts staged".
        setProject(makeProject("STAGED", [trust("t1", "KCH", "PENDING")]));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        expect(wrapper.findAll("[data-test='trust-chip']")).toHaveLength(1);
        expect(wrapper.text()).not.toContain("No trusts staged");
    });

    // The dot rule is a small truth table; one row per case beats six near-identical
    // mounts. Amber is asserted literally here — the Cypress spec is what proves it is
    // the *same* amber as the row spine, by comparing computed colours.
    test.each([
        ["UNSTAGED", "PENDING", null, TRUST_CHIP_PLAIN_PADDING, "KCH NHS Foundation Trust", null],
        ["STAGED", "PENDING", "bg-amber-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — awaiting approval", "— awaiting approval"],
        // A trust that has signed off on a project still awaiting approval stays amber:
        // green is the project-wide "this trust is in" marker, not a per-trust one.
        ["STAGED", "APPROVED", "bg-amber-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — awaiting approval", "— awaiting approval"],
        // A decline is a recorded decision, not a wait, so it shows on a staged row too.
        ["STAGED", "DECLINED", "bg-red-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — declined", "— declined"],
        ["APPROVED", "PENDING", "bg-amber-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — awaiting approval", "— awaiting approval"],
        ["APPROVED", "DECLINED", "bg-red-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — declined", "— declined"],
        ["APPROVED", "APPROVED", "bg-emerald-500", TRUST_CHIP_DOTTED_PADDING,
            "KCH NHS Foundation Trust — approved", "— approved"]
    ] as const)(
        "%s project + trust %s → %s dot",
        async (status, trustStatus, dotClass, chipPadding, title, standing) => {
            setProject(makeProject(status, [trust("t1", "KCH", trustStatus)]));
            const wrapper = mountPage();
            await wrapper.vm.$nextTick();

            const chips = wrapper.findAll("[data-test='trust-chip']");
            expect(chips).toHaveLength(1);
            chipPadding.split(" ").forEach(cls => expect(chips[0].classes()).toContain(cls));
            expect(chips[0].attributes("title")).toBe(title);

            // The sr-only suffix — not the hover-only tooltip — is the accessible channel: the
            // dot is aria-hidden, and amber/emerald is the pairing colour-vision deficiency
            // collapses, so the standing has to reach keyboard and screen-reader users in words.
            const standingText = chips[0].find("[data-test='trust-chip-standing']");
            expect(standingText.exists()).toBe(standing !== null);
            if (standing) {
                expect(standingText.classes()).toContain("sr-only");
                expect(standingText.text()).toBe(standing);
            }

            const dots = wrapper.findAll("[data-test='trust-status-dot']");
            expect(dots).toHaveLength(dotClass ? 1 : 0);
            if (dotClass) expect(dots[0].classes()).toContain(dotClass);
        }
    );

    test("the grid view paints its chips by the same rule", async () => {
        setProject(makeProject("APPROVED", [trust("t1", "KCH", "APPROVED"), trust("t2", "GSTT", "PENDING")]));
        const wrapper = mountPage();
        await wrapper.find("[data-test='view-mode-grid']").trigger("click");

        // Chips sort by trust name: GSTT (pending) then KCH (approved).
        const dots = wrapper.find("[data-test='projects-grid-view']").findAll("[data-test='trust-status-dot']");
        expect(dots.map(dot => dot.classes().find(c => c.startsWith("bg-")))).toEqual([
            "bg-amber-500",
            "bg-emerald-500"
        ]);
    });

    test("an unrecognised status is not painted as staged", async () => {
        // `status` comes off the wire and can be absent (18 of 21 rows in the
        // getProjects Cypress fixture have no status) or a value this union does
        // not know yet. A deny-list (`!== "UNSTAGED"`) would give those an amber
        // dot claiming "staged"; the allow-list shows nothing instead.
        setProject({
            ...makeProject("STAGED", [trust("t1", "KCH", "APPROVED")]),
            status: undefined as unknown as ProjectStatus
        });
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        expect(wrapper.findAll("[data-test='trust-chip']")).toHaveLength(1);
        expect(wrapper.findAll("[data-test='trust-status-dot']")).toHaveLength(0);
    });

    test("grid cards carry the created stamp beside the owner, as the list rows do", async () => {
        setProject(makeProject("APPROVED", [trust("t1", "KCH", "APPROVED")]));
        const wrapper = mountPage();
        await wrapper.find("[data-test='view-mode-grid']").trigger("click");

        const footer = wrapper.find("[data-test='project-card-meta']");
        expect(footer.text()).toContain("r.patel");
        expect(footer.text()).toContain("created");
    });

    test("renders the empty-state copy when the API returns zero projects", async () => {
        mockSwrvData.value = {
            data: [],
            totalPages: 0,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        expect(wrapper.text()).toContain("There are no projects to show");
        expect(wrapper.findAll("[data-test='project-list-item-0']")).toHaveLength(0);
    });

    test("renders the 'No trusts staged' subtitle on projects without any approvedTrusts", async () => {
        setProject(makeProject("UNSTAGED", []));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(wrapper.text()).toContain("No trusts staged");
        expect(wrapper.findAll("[data-test='trust-chip']")).toHaveLength(0);
    });

    test("heads the list view's columns like the Models table", async () => {
        setProject(makeProject("STAGED", [trust("t1", "KCH", "APPROVED")]));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        const header = wrapper.find("[data-test='projects-list-header']");
        expect(header.findAll(".grid > div").map(c => c.text())).toEqual(["Project", "Type", "Description", "Trusts", "Status"]);
    });

    test("toggles between list and grid views via the view-mode buttons", async () => {
        setProject(makeProject("STAGED", [trust("t1", "KCH", "APPROVED")]));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        // Default is the list view — the list container is mounted, grid isn't.
        expect(wrapper.find("[data-test='projects-list-view']").exists()).toBe(true);
        expect(wrapper.find("[data-test='projects-grid-view']").exists()).toBe(false);

        await wrapper.find("[data-test='view-mode-grid']").trigger("click");
        expect(wrapper.find("[data-test='projects-list-view']").exists()).toBe(false);
        expect(wrapper.find("[data-test='projects-grid-view']").exists()).toBe(true);

        await wrapper.find("[data-test='view-mode-list']").trigger("click");
        expect(wrapper.find("[data-test='projects-list-view']").exists()).toBe(true);
        expect(wrapper.find("[data-test='projects-grid-view']").exists()).toBe(false);
    });

    test("trust chips fall back to a cleaned + truncated name when no code is supplied", async () => {
        setProject(makeProject("STAGED", [
            // No code → name is stripped of "NHS Foundation Trust" / "NHS Trust" / "Trust"
            {
                id: "t1",
                name: "Maple NHS Foundation Trust",
                code: undefined as unknown as string,
                status: "APPROVED"
            }
        ]));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        const chips = wrapper.findAll("[data-test='trust-chip']");
        expect(chips).toHaveLength(1);
        // After stripping bloat: "Maple" — well under the 16-char limit. Read off the label
        // element, not the chip: the chip also carries the sr-only standing text.
        expect(chips[0].find("[data-test='trust-chip-label']").text()).toBe("Maple");
    });

    test("caps visible trust chips at 4 and surfaces a +N marker for the overflow", async () => {
        // 6 trusts → first 4 chips + "+2" overflow.
        const trusts = ["A", "B", "C", "D", "E", "F"].map((c, i) => trust(`t${i}`, c, "APPROVED"));
        setProject(makeProject("APPROVED", trusts));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        const chips = wrapper.findAll("[data-test='trust-chip']");
        expect(chips).toHaveLength(4);
        // The "+N" indicator lives near the chip row — assert it's somewhere
        // in the rendered card.
        expect(wrapper.text()).toContain("+2");
    });

    test("renders a relative-time stamp ('Xs / Xm / Xh / Xd ago') for project creation", async () => {
        const project = makeProject("STAGED", [trust("t1", "KCH", "APPROVED")]);
        // 2 hours ago — should land in the "h ago" bucket. Offset-less naive-UTC
        // string: the wire format the API actually sends.
        project.creationtimestamp = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString().slice(0, 19);
        setProject(project);
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        expect(wrapper.text()).toContain("h ago");
        expect(wrapper.text()).toContain("created");
    });

    test("hides the Create project button when the user lacks CanCreateProjects", async () => {
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage({ permissions: [] });
        await wrapper.vm.$nextTick();
        expect(wrapper.find("[data-test='add-project-btn']").exists()).toBe(false);
    });

    test("puts Create project on the title row and collapses it to a plus below lg", async () => {
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        const btn = wrapper.find("[data-test='add-project-btn']");
        // Same row as the h1 — not a separate bottom-aligned block.
        expect(btn.element.parentElement?.querySelector("h1")).toBeTruthy();
        // Icon-collapse idiom: plus icon always, label only at lg+.
        expect(btn.find("svg").exists()).toBe(true);
        const label = btn.find("span.hidden");
        expect(label.text()).toBe("Create project");
        expect(label.classes()).toContain("lg:inline");
    });

    test("clicking Create project toggles the create-project modal store", async () => {
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        const modalsStore = (await import("@/store/modals")).useModalsStore();
        await wrapper.find("[data-test='add-project-btn']").trigger("click");
        // The AiButton stub forwards `@click` and the native button bubbles
        // the same event, so the handler may fire more than once — we just
        // care that it fires at all.
        expect(modalsStore.toggleCreateProject).toHaveBeenCalled();
    });

    test("the name sort option reorders projects alphabetically by name", async () => {
        const p1 = {
            ...makeProject("STAGED", []),
            id: "p1",
            name: "Zebra"
        };
        const p2 = {
            ...makeProject("STAGED", []),
            id: "p2",
            name: "Apple"
        };
        const p3 = {
            ...makeProject("STAGED", []),
            id: "p3",
            name: "Maple"
        };
        mockSwrvData.value = {
            data: [p1, p2, p3],
            totalPages: 1,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        expect(wrapper.find("[data-test='project-sort']").attributes("aria-label")).toBe("Sort projects");
        await wrapper.find("[data-test='project-sort']").setValue("name");

        const titles = wrapper.findAll("[data-test='project-name']").map(n => n.text());
        expect(titles).toEqual(["Apple", "Maple", "Zebra"]);
    });

    test("the cohort sort option puts the largest cohort first; missing cohorts sink to the bottom", async () => {
        const withCohort = (id: string, name: string, total?: number): IProject => ({
            ...makeProject("STAGED", []),
            id,
            name,
            query: total !== undefined
                ? {
                    id: `q-${id}`,
                    name: "q",
                    query: "",
                    queriedTrustIds: [],
                    pendingTrustIds: [],
                    cancelledTrustIds: [],
                    respondedTrustIds: [],
                    erroredTrustIds: [],
                    emptyTrustIds: [],
                    totalCohort: total
                }
                : undefined
        });
        mockSwrvData.value = {
            data: [
                withCohort("p1", "Small", 10),
                withCohort("p2", "Big", 9999),
                withCohort("p3", "None")
            ],
            totalPages: 1,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        await wrapper.find("[data-test='project-sort']").setValue("cohort");
        const titles = wrapper.findAll("[data-test='project-name']").map(n => n.text());
        expect(titles).toEqual(["Big", "Small", "None"]);
    });

    test("the status sort orders STAGED → APPROVED → UNSTAGED", async () => {
        mockSwrvData.value = {
            data: [
                makeProject("UNSTAGED", []),
                makeProject("APPROVED", []),
                makeProject("STAGED", [])
            ],
            totalPages: 1,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        await wrapper.find("[data-test='project-sort']").setValue("status");
        const labels = wrapper.findAll("[data-test='project-status-indicator']").map(s => s.text());
        expect(labels).toEqual(["Staged", "Approved", "Draft"]);
    });

    test("owner label falls back to the local part of ownerEmail when ownerName is unset", async () => {
        const project = {
            ...makeProject("STAGED", []),
            ownerEmail: "rashida.patel@example.com"
        };
        setProject(project);
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(wrapper.text()).toContain("rashida.patel");
    });

    test("relativeUpdated renders 'created Xd ago' for older projects", async () => {
        const project = makeProject("STAGED", []);
        project.creationtimestamp = new Date(Date.now() - 3 * 24 * 60 * 60 * 1000).toISOString().slice(0, 19);
        setProject(project);
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(wrapper.text()).toContain("created 3d ago");
    });

    test("relativeUpdated renders the em-dash when creationtimestamp is missing", async () => {
        const project = makeProject("STAGED", []);
        project.creationtimestamp = "";
        // Set an explicit owner name + non-em-dash description so the "·"
        // separator we look for unambiguously hugs the relativeUpdated cell.
        project.ownerName = "Owner";
        project.description = "Multi-trust evaluation.";
        setProject(project);
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(wrapper.text()).toContain("Owner · —");
    });

    test("clicking the 'My projects' tab flips the ownerFilter state", async () => {
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        const allTab = wrapper.find("[data-test='access-filter-all']");
        const mineTab = wrapper.find("[data-test='access-filter-mine']");
        expect(allTab.classes().join(" ")).toContain("text-gray-900");

        await mineTab.trigger("click");
        // The active class moves to the mine tab.
        expect(mineTab.classes().join(" ")).toContain("text-gray-900");
    });

    test("typing in the search input puts the term on the request after the debounce", async () => {
        // Fake timers: under the parallel coverage run the worker can stall past a wall-clock
        // waitFor deadline, which then rejects without re-checking the key.
        vi.useFakeTimers();
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage();

        await wrapper.find("[data-test='project-search']").setValue("cancer");
        expect(capturedKey?.()).not.toContain("search=");

        await vi.advanceTimersByTimeAsync(500);
        expect(capturedKey?.()).toContain("search=cancer");
    });

    test("a search term with URL syntax stays one search value", async () => {
        vi.useFakeTimers();
        setProject(makeProject("STAGED", []));
        const wrapper = mountPage();

        await wrapper.find("[data-test='project-search']").setValue("R&D #1");
        await vi.advanceTimersByTimeAsync(500);

        const query = new URL(`https://hub.example${capturedKey?.()}`).searchParams;
        expect(query.get("search")).toBe("R&D #1");
    });

    test("trust chips truncate stripped names longer than 16 chars to 14 + ellipsis", async () => {
        setProject(makeProject("STAGED", [
            // Stripping leaves "Very Long Hospital Name Here" — 28 chars → truncated.
            {
                id: "t-long",
                name: "Very Long Hospital Name Here NHS Foundation Trust",
                code: undefined as unknown as string,
                status: "APPROVED"
            }
        ]));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        const chips = wrapper.findAll("[data-test='trust-chip']");
        expect(chips).toHaveLength(1);
        const text = chips[0].find("[data-test='trust-chip-label']").text();
        expect(text.endsWith("…")).toBe(true);
        // Truncation is 14 chars + ellipsis.
        expect(text.slice(0, -1)).toHaveLength(14);
    });

    // The row and the card are both <a>, and main.css bolds every non-nav anchor, so
    // anything inside without its own weight class inherited semibold. The test DOM compiles no
    // Tailwind, so this asserts the guard is on the anchor and the description sits under
    // it; the rendered weight itself is asserted in the group-6 Cypress spec.
    test.each([
        ["list", "project-list-item-0", "project-row-description"],
        ["grid", "project-card-0", "project-card-description"]
    ])("the %s view sets body weight on the anchor the description lives in", async (view, anchor, description) => {
        setProject(makeProject("STAGED", [trust("t1", "KCH", "PENDING")]));
        const wrapper = mountPage();
        if (view === "grid") await wrapper.find("[data-test='view-mode-grid']").trigger("click");
        await wrapper.vm.$nextTick();

        const anchorEl = wrapper.find(`[data-test='${anchor}']`);
        expect(anchorEl.classes()).toContain("font-normal");
        expect(anchorEl.find(`[data-test='${description}']`).exists()).toBe(true);
    });

    test("every list row declares the same content-independent column template", async () => {
        // Each row is its own grid, so a content-sized (`auto`) track resolves to
        // a different width per row and the description column drifts down the
        // list. Fixed fr/rem tracks keep every row's columns on the same edges.
        mockSwrvData.value = {
            data: [
                makeProject("STAGED", [trust("t1", "KCH", "PENDING")]),
                makeProject("APPROVED", [])
            ],
            totalPages: 1,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        // Every declared track must be content-independent. Checking for the literal
        // word `auto` is not enough: a bare `1.6fr` means `minmax(auto,1.6fr)` and drifts
        // just the same, as do min-content/max-content/fit-content.
        const rows = wrapper.findAll("[data-test='project-row-grid']");
        expect(rows).toHaveLength(2);
        expect(new Set(rows.map(row => row.attributes("class")))).toHaveProperty("size", 1);

        const tracks = rows[0].classes().flatMap(c => c.match(/grid-cols-\[(.+)\]$/)?.[1].split("_") ?? []);
        expect(tracks.length).toBeGreaterThan(0);
        tracks.forEach(track => expect(track).toMatch(/^(minmax\(0,[\d.]+fr\)|[\d.]+rem)$/));
    });

    test("the Type column says 'Tabular' for has_imaging=false and 'Imaging' otherwise", async () => {
        mockSwrvData.value = {
            data: [
                {
                    ...makeProject("APPROVED", []),
                    id: "p-omop",
                    has_imaging: false
                },
                makeProject("STAGED", [])
            ],
            totalPages: 1,
            page: 1
        };
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();

        // makeProject leaves has_imaging unset, as a hub predating the flag does: that means imaging.
        const tabular = wrapper.find("[data-test='projects-list-view'] [data-test='project-type-omop-only']");
        const imaging = wrapper.find("[data-test='projects-list-view'] [data-test='project-type-imaging']");
        expect(tabular.text()).toBe("Tabular");
        expect(imaging.text()).toBe("Imaging");
        expect(tabular.classes()).toContain("text-gray-800");
        expect(imaging.classes()).toContain("text-gray-800");
    });

    test("a grid card counts a tabular cohort in patients, with its records beside (FLIP#2582)", async () => {
        setProject({
            ...makeProject("APPROVED", []),
            has_imaging: false,
            query: {
                id: "q-1",
                name: "q",
                query: "",
                queriedTrustIds: [],
                pendingTrustIds: [],
                cancelledTrustIds: [],
                respondedTrustIds: [],
                erroredTrustIds: [],
                emptyTrustIds: [],
                totalCohort: 36,
                totalSubjects: 12
            }
        });
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        await wrapper.find("[data-test='view-mode-grid']").trigger("click");

        expect(wrapper.find("[data-test='project-cohort-size']").text()).toBe("12 patients (36 records)");
    });

    test("grid cards carry the type icons beside the status pill", async () => {
        setProject({
            ...makeProject("APPROVED", []),
            has_imaging: false
        });
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        await wrapper.find("[data-test='view-mode-grid']").trigger("click");

        const chip = wrapper.find("[data-test='projects-grid-view'] [data-test='project-type-chip-omop-only']");
        expect(chip.text()).toBe("OMOP only");
    });

    test("the Type filter puts projectType on the projects request and resets to page 1", async () => {
        setProject(makeProject("APPROVED", []));
        const wrapper = mountPage();
        await wrapper.vm.$nextTick();
        expect(capturedKey?.()).not.toContain("projectType");

        // Move off page 1 first, so "resets to page 1" is observed rather than assumed.
        await wrapper.find("[data-test='go-page-2']").trigger("click");
        await vi.waitFor(() => expect(capturedKey?.()).toContain("pageNumber=2"));

        await wrapper.find("[data-test='type-filter-omop-only']").trigger("click");
        expect(wrapper.find("[data-test='type-filter-omop-only']").attributes("aria-selected")).toBe("true");
        expect(wrapper.find("[data-test='type-filter-all']").attributes("aria-selected")).toBe("false");
        await vi.waitFor(() => expect(capturedKey?.()).toContain("projectType=omop_only"));
        expect(capturedKey?.()).toContain("pageNumber=1");

        await wrapper.find("[data-test='type-filter-imaging']").trigger("click");
        await vi.waitFor(() => expect(capturedKey?.()).toContain("projectType=imaging"));

        await wrapper.find("[data-test='type-filter-all']").trigger("click");
        await vi.waitFor(() => expect(capturedKey?.()).not.toContain("projectType"));
    });
});
