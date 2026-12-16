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
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { IProject, ITrustDecisions } from "@/services/project-service";
import { useErrorStore } from "@/store/error";

import ProjectPage from "../index.vue";

const mockRoute = {
    params: { projectId: "p-123" } as Record<string, string>,
    hash: ""
};
vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => mockRoute
    };
});

// All service helpers are mocked — we drive the state with the project store
// and only assert on what the page renders / which mock got called.
const stageProjectWithTrusts = vi.fn().mockResolvedValue(undefined);
const approveProject = vi.fn().mockResolvedValue({ projectStatus: "APPROVED" });
const unstageProject = vi.fn().mockResolvedValue(undefined);
const editProject = vi.fn().mockResolvedValue(undefined);
vi.mock("@/services/project-service", () => ({
    stageProject: (...args: unknown[]) => stageProjectWithTrusts(...args),
    approveProject: (...args: unknown[]) => approveProject(...args),
    unstageProject: (...args: unknown[]) => unstageProject(...args),
    editProject: (...args: unknown[]) => editProject(...args)
}));

const snackbarSuccess = vi.fn();
const snackbarError = vi.fn();
const snackbarWarning = vi.fn();
vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        success: (...args: unknown[]) => snackbarSuccess(...args),
        error: (...args: unknown[]) => snackbarError(...args),
        warning: (...args: unknown[]) => snackbarWarning(...args)
    }
}));

// What the stubbed ProjectApproval emits when its save button is clicked.
let decisionsToSave: ITrustDecisions = {
    approved: ["t1"],
    declined: ["t2"]
};

// Stub the heavy children — we want to test the page's own logic, not its
// composition with all the partials.
const stubs = {
    AiCard: { template: "<div><slot /></div>" },
    AiButton: {
        template: "<button v-bind=\"$attrs\" @click=\"$emit('click')\"><slot /></button>",
        inheritAttrs: false
    },
    AiCircledIcon: { template: "<i><slot /></i>" },
    AiConfirmModal: {
        // Expose the continue-action so tests can drive the modal flow without
        // needing to render its internals.
        template: "<div v-if=\"dialog\" data-test=\"stubbed-confirm-modal\"><button data-test=\"stubbed-confirm-continue\" @click=\"continueAction\">go</button></div>",
        props: ["dialog", "continueAction", "title", "description", "continueButtonText", "submitting"]
    },
    AiGuard: { template: "<div><slot /></div>" },
    QueryDetails: { template: "<div data-test=\"stub-query-details\" />" },
    LatestModels: { template: "<div data-test=\"stub-latest-models\" />" },
    EditProjectDrawer: {
        // Expose the creation-time flags so tests can assert the page's pass-through (FLIP#1071).
        template: "<div data-test=\"stub-edit-drawer\" :data-has-imaging=\"hasImaging\" :data-dicom-to-nifti=\"dicomToNifti\" />",
        props: ["hasImaging", "dicomToNifti"]
    },
    LifecycleTrack: {
        template: "<ol data-test=\"stub-lifecycle\"><li v-for=\"s in steps\" :key=\"s.id\" :data-test=\"`step-${s.id}`\" :data-completed=\"s.completed\" :data-date=\"s.date\">{{ s.name }}</li></ol>",
        props: ["steps"]
    },
    ProjectApproval: {
        template: "<div data-test=\"stub-project-approval\"><button data-test=\"stub-save-decisions\" @click=\"save\" /></div>",
        emits: ["approveProject"],
        setup(_: unknown, { emit }: { emit: (event: "approveProject", decisions: ITrustDecisions) => void }) {
            return { save: () => emit("approveProject", decisionsToSave) };
        }
    },
    ProjectStaging: {
        // Expose the computed stageable set so tests can assert the parent's
        // exclusion logic (errored / never-responded / empty trusts).
        template: "<div data-test=\"stub-project-staging\" :data-stageable=\"(stageableTrustIds || []).join(',')\" :data-highlighted=\"highlighted\" />",
        props: ["stageableTrustIds", "hasQuery", "projectStaged", "staging", "highlighted"]
    },
    ProjectStatus: { template: "<div data-test=\"stub-project-status\" />" },
    Transition: { template: "<div><slot /></div>" },
    // Render the slot so breadcrumb copy is exercised (the real RouterLink is
    // never registered in these tests).
    "router-link": { template: "<a><slot /></a>" }
};

interface MountOptions {
    project?: IProject | null;
    permissions?: string[];
    userId?: string;
    trustAdminOf?: { id: string; code: string; name: string } | null;
}

const baseProject = (): IProject => ({
    id: "p-123",
    name: "Stroke triage",
    description: "Test",
    ownerId: "owner-1",
    ownerEmail: "owner@example.com",
    creationtimestamp: "2026-01-01T00:00:00Z",
    status: "UNSTAGED",
    users: [],
    approvedTrusts: []
});

const twoUsers = (): IProject["users"] => [
    {
        id: "u1",
        email: "a@x",
        isDisabled: false
    },
    {
        id: "u2",
        email: "b@x",
        isDisabled: false
    }
];

function mountProjectPage({
    project = baseProject(),
    permissions = ["CanCreateProjects", "CanUnstageProjects"],
    userId = "owner-1",
    trustAdminOf = null
}: MountOptions = {}) {
    return mount(ProjectPage, {
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: {
                    project: { project },
                    auth: {
                        user: {
                            userId,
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
    stageProjectWithTrusts.mockClear();
    approveProject.mockReset();
    approveProject.mockResolvedValue({ projectStatus: "APPROVED" });
    decisionsToSave = {
        approved: ["t1"],
        declined: ["t2"]
    };
    unstageProject.mockClear();
    editProject.mockClear();
    snackbarSuccess.mockClear();
    snackbarError.mockClear();
    snackbarWarning.mockClear();
});

describe("Project page (/project/[id]/index.vue)", () => {
    test("hides the page chrome when projectStore.project is null", () => {
        const wrapper = mountProjectPage({ project: null as unknown as IProject });
        expect(wrapper.find("[data-test=stub-lifecycle]").exists()).toBe(false);
    });

    test("renders the Projects breadcrumb link back to the project list", () => {
        const wrapper = mountProjectPage();
        expect(wrapper.find("a").exists()).toBe(true);
        expect(wrapper.text()).toContain("Projects");
    });

    test("stretches all three cards to a shared bottom baseline at lg, each scrolling internally", () => {
        const wrapper = mountProjectPage();

        // Every cell is min-h-0 so a long card can shrink below its content and
        // scroll inside itself rather than inflating the row.
        const statusCell = wrapper.find("[data-test=stub-project-status]").element.parentElement;
        const modelsCell = wrapper.find("[data-test=stub-latest-models]").element.parentElement;
        expect(statusCell?.className).toContain("lg:min-h-0");
        expect(modelsCell?.className).toContain("lg:min-h-0");

        // The grid is the single fill-height row of the page column.
        const grid = statusCell?.parentElement;
        expect(grid?.className).toContain("lg:flex-1");
        expect(grid?.className).toContain("lg:min-h-0");
        expect(grid?.className).toContain("lg:items-stretch");
        expect(grid?.className).not.toContain("items-start");

        // No absolute-position or sticky classes: nothing scrolls past the side
        // cards, so nothing needs pinning to the viewport.
        expect(wrapper.find("[data-test=stub-latest-models]").classes()).not.toContain("lg:absolute");
        expect(modelsCell?.className).not.toContain("lg:self-stretch");
        expect(wrapper.html()).not.toContain("lg:sticky");

        // The page column stops scrolling at lg; the cards own the scrollbars.
        const pageColumn = grid?.parentElement;
        expect(pageColumn?.className).toContain("min-h-0");
        expect(pageColumn?.className).toContain("lg:overflow-hidden");
    });

    test("gives the staged/approval card the remaining height of the left column", () => {
        const wrapper = mountProjectPage();

        // QueryDetails keeps its content height; the card below it takes the rest.
        expect(wrapper.find("[data-test=stub-query-details]").element.parentElement?.className)
            .toContain("shrink-0");
        expect(wrapper.find("[data-test=stub-project-staging]").element.parentElement?.className)
            .toContain("lg:flex-1");

        const approved = mountProjectPage({
            project: {
                ...baseProject(),
                status: "STAGED"
            }
        });
        expect(approved.find("[data-test=stub-project-approval]").element.parentElement?.className)
            .toContain("lg:flex-1");
    });

    test("renders 4 lifecycle steps and marks only step 01 complete on a fresh UNSTAGED project", () => {
        const wrapper = mountProjectPage();
        const steps = wrapper.findAll("[data-test^=step-]");
        expect(steps).toHaveLength(4);
        expect(steps[0].text()).toBe("Project Created");
        expect(steps[0].attributes("data-completed")).toBe("true");
        // Cohort Query / Staged / Approved are all unchecked until they happen.
        expect(steps[1].attributes("data-completed")).toBe("false");
        expect(steps[2].attributes("data-completed")).toBe("false");
        expect(steps[3].attributes("data-completed")).toBe("false");
    });

    test("marks Cohort Query step complete when project.query is present", () => {
        const project = baseProject();
        project.query = {
            id: "q1",
            name: "q",
            query: "SELECT 1",
            queriedTrustIds: [],
            respondedTrustIds: [],
            erroredTrustIds: []
        } as unknown as IProject["query"];
        const wrapper = mountProjectPage({ project });
        const step02 = wrapper.find("[data-test=step-02]");
        expect(step02.attributes("data-completed")).toBe("true");
    });

    test("excludes errored and empty (0-record/suppressed) trusts from the stageable set", async () => {
        const project = baseProject();
        project.query = {
            id: "q1",
            name: "q",
            query: "SELECT 1",
            queriedTrustIds: ["t1", "t2", "t3", "t4"],
            respondedTrustIds: ["t1", "t2", "t3"],
            erroredTrustIds: ["t2"],
            emptyTrustIds: ["t3"]
        } as unknown as IProject["query"];
        const wrapper = mountProjectPage({ project });
        await flushPromises();

        // t1 only: t2 errored, t3 returned 0/suppressed, t4 never responded (#519).
        const staging = wrapper.find("[data-test=stub-project-staging]");
        expect(staging.attributes("data-stageable")).toBe("t1");
    });

    test("highlights the staging card when opened from the cohort query page's next-step link", async () => {
        mockRoute.hash = "#project-staging";
        try {
            const wrapper = mountProjectPage();
            await flushPromises();

            expect(wrapper.find("[data-test=stub-project-staging]").attributes("data-highlighted")).toBe("true");
        }
        finally {
            mockRoute.hash = "";
        }
    });

    test("does not highlight the staging card on an ordinary visit", async () => {
        const wrapper = mountProjectPage();
        await flushPromises();

        expect(wrapper.find("[data-test=stub-project-staging]").attributes("data-highlighted")).toBe("false");
    });

    test("still stages after a staging attempt with no trusts (#1926)", async () => {
        const wrapper = mountProjectPage();
        const staging = wrapper.findComponent(stubs.ProjectStaging);

        await staging.vm.$emit("staged", []);
        await flushPromises();
        expect(stageProjectWithTrusts).not.toHaveBeenCalled();

        await staging.vm.$emit("staged", ["t1"]);
        await flushPromises();
        expect(stageProjectWithTrusts).toHaveBeenCalledWith("/projects/p-123/stage", ["t1"]);
    });

    test("marks Project Staged when status moves off UNSTAGED, and Project Approved when status is APPROVED", () => {
        const stagedProject = baseProject();
        stagedProject.status = "STAGED";
        const stagedWrapper = mountProjectPage({ project: stagedProject });
        expect(stagedWrapper.find("[data-test=step-03]").attributes("data-completed")).toBe("true");
        expect(stagedWrapper.find("[data-test=step-04]").attributes("data-completed")).toBe("false");

        const approvedProject = baseProject();
        approvedProject.status = "APPROVED";
        approvedProject.approvedTrusts = [
            {
                id: "t1",
                name: "KCH",
                status: "APPROVED",
                decidedAt: "2026-05-01T10:00:00Z"
            },
            {
                id: "t2",
                name: "UCLH",
                status: "APPROVED",
                decidedAt: "2026-05-15T10:00:00Z"
            },
            {
                // Decisions freeze once the project is approved, so the last one — here a decline — is
                // the save that approved it.
                id: "t3",
                name: "GSTT",
                status: "DECLINED",
                decidedAt: "2026-05-20T10:00:00Z"
            }
        ];
        const approvedWrapper = mountProjectPage({ project: approvedProject });
        const step04 = approvedWrapper.find("[data-test=step-04]");
        expect(step04.attributes("data-completed")).toBe("true");
        expect(step04.attributes("data-date")).toBe("2026-05-20T10:00:00Z");
    });

    test("leaves the Project Approved step undated while the project is still staged", () => {
        const staged = baseProject();
        staged.status = "STAGED";
        staged.approvedTrusts = [{
            id: "t1",
            name: "KCH",
            status: "APPROVED",
            decidedAt: "2026-05-01T10:00:00Z"
        }];
        const wrapper = mountProjectPage({ project: staged });

        expect(wrapper.find("[data-test=step-04]").attributes("data-date")).toBeFalsy();
    });

    describe("saving trust decisions", () => {
        const stagedProject = (): IProject => ({
            ...baseProject(),
            status: "STAGED",
            approvedTrusts: [
                {
                    id: "t1",
                    name: "KCH",
                    status: "PENDING"
                },
                {
                    id: "t2",
                    name: "UCLH",
                    status: "PENDING"
                }
            ]
        });

        // Mounts the page and clicks the decision panel's save.
        async function saveDecisions(project: IProject = stagedProject()) {
            const wrapper = mountProjectPage({ project });
            await wrapper.find("[data-test=stub-save-decisions]").trigger("click");
            await flushPromises();

            return wrapper;
        }

        test("posts the approved and declined trusts and announces the approval", async () => {
            const wrapper = await saveDecisions();

            expect(approveProject).toHaveBeenCalledWith(
                "/projects/p-123/approve",
                {
                    approved: ["t1"],
                    declined: ["t2"]
                }
            );
            expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Project Approved" }));
            expect(wrapper.emitted("UpdateProject")).toHaveLength(1);
        });

        test("says the project stays staged when every trust declined", async () => {
            decisionsToSave = {
                approved: [],
                declined: ["t1", "t2"]
            };
            approveProject.mockResolvedValue({ projectStatus: "STAGED" });
            const wrapper = await saveDecisions();

            expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "All trusts declined" }));
            expect(snackbarSuccess.mock.calls[0][0].text).toContain("stays staged");
            expect(wrapper.emitted("UpdateProject")).toHaveLength(1);
        });

        test("says the decisions are saved when a decline leaves another trust still to decide", async () => {
            // Trusts decide one at a time (FLIP#1258): a decline with a trust still pending is not "all declined".
            decisionsToSave = {
                approved: [],
                declined: ["t1"]
            };
            approveProject.mockResolvedValue({ projectStatus: "STAGED" });
            await saveDecisions();

            expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Trust decisions saved" }));
            expect(snackbarSuccess.mock.calls[0][0].text).toContain("until a trust approves it");
        });

        test("says a late decision on an approved project was saved, not that the project was approved", async () => {
            decisionsToSave = {
                approved: [],
                declined: ["t2"]
            };
            approveProject.mockResolvedValue({ projectStatus: "APPROVED" });
            await saveDecisions({
                ...stagedProject(),
                status: "APPROVED"
            });

            expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Trust decisions saved" }));
        });

        test("announces a trust that approved an already-approved project as joining it", async () => {
            decisionsToSave = {
                approved: ["t2"],
                declined: []
            };
            approveProject.mockResolvedValue({
                projectStatus: "APPROVED",
                successful: true,
                details: []
            });
            await saveDecisions({
                ...stagedProject(),
                status: "APPROVED"
            });

            expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Trust approved" }));
        });

        test("warns, naming the trust, when the approval could not start imaging there", async () => {
            approveProject.mockResolvedValue({
                projectStatus: "APPROVED",
                successful: false,
                details: [
                    {
                        trust: "Kings College Hospital",
                        success: false,
                        message: "boom"
                    },
                    {
                        trust: "UCLH",
                        success: true,
                        message: "Imaging started successfully"
                    }
                ]
            });
            const wrapper = await saveDecisions();

            expect(snackbarSuccess).not.toHaveBeenCalled();
            expect(snackbarWarning).toHaveBeenCalledTimes(1);
            const { text } = snackbarWarning.mock.calls[0][0];
            expect(text).toContain("Kings College Hospital");
            expect(text).not.toContain("UCLH");
            expect(wrapper.emitted("UpdateProject")).toHaveLength(1);
        });

        test("treats a response without a known project status as a failure", async () => {
            approveProject.mockResolvedValue({});
            await saveDecisions();

            expect(snackbarSuccess).not.toHaveBeenCalled();
            expect(snackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to save trust decisions" }));
        });

        test("shows the hub's reason when it refuses the decisions", async () => {
            approveProject.mockRejectedValue({
                response: {
                    status: 400,
                    data: { detail: "Unable to approve the project as it has not been staged" }
                }
            });
            await saveDecisions();

            expect(snackbarError.mock.calls[0][0].text).toBe("Unable to approve the project as it has not been staged");
        });

        test("reports a failed save without claiming anything was decided", async () => {
            approveProject.mockRejectedValue(new Error("boom"));
            await saveDecisions();

            expect(snackbarSuccess).not.toHaveBeenCalled();
            expect(snackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to save trust decisions" }));
        });
    });

    test("surfaces the staged date on the Staged step once the project is staged", () => {
        const staged = baseProject();
        staged.status = "STAGED";
        staged.stagedAt = "2026-03-01T10:00:00.000Z";
        const wrapper = mountProjectPage({ project: staged });
        expect(wrapper.find("[data-test=step-03]").attributes("data-date")).toBe("2026-03-01T10:00:00.000Z");
    });

    test("does not surface a stale staged date on the Staged step when the project is UNSTAGED", () => {
        // staged_at is the most-recent STAGE audit and persists after an unstage. Once a project
        // is back to UNSTAGED the Staged step is incomplete again, so it must not show the old date.
        const project = baseProject();
        project.status = "UNSTAGED";
        project.stagedAt = "2026-03-01T10:00:00.000Z";
        const wrapper = mountProjectPage({ project });
        const step03 = wrapper.find("[data-test=step-03]");
        expect(step03.attributes("data-completed")).toBe("false");
        expect(step03.attributes("data-date")).toBeFalsy();
    });

    test("shows ProjectStaging while UNSTAGED and switches to ProjectApproval once staged", () => {
        const wrapper = mountProjectPage();
        expect(wrapper.find("[data-test=stub-project-staging]").exists()).toBe(true);
        expect(wrapper.find("[data-test=stub-project-approval]").exists()).toBe(false);

        const staged = baseProject();
        staged.status = "STAGED";
        const stagedWrapper = mountProjectPage({ project: staged });
        expect(stagedWrapper.find("[data-test=stub-project-staging]").exists()).toBe(false);
        expect(stagedWrapper.find("[data-test=stub-project-approval]").exists()).toBe(true);
    });

    test("shows the Awaiting Approval badge while STAGED", () => {
        const staged = baseProject();
        staged.status = "STAGED";
        const wrapper = mountProjectPage({ project: staged });
        expect(wrapper.text()).toContain("Awaiting Approval");
    });

    test("user-count pill pluralises: 1 'User' when no extra users, 'Users' when one or more", () => {
        const wrapper = mountProjectPage();
        // the owner alone → "1 User"
        expect(wrapper.text()).toContain("1 User");
        expect(wrapper.text()).not.toContain("1 Users");

        const project = baseProject();
        project.users = twoUsers();
        const wrapper2 = mountProjectPage({ project });
        // owner + 2 = 3 Users
        expect(wrapper2.text()).toContain("3 Users");
    });

    test("user-count pill counts the owner once when the hub lists them in users", () => {
        // GET /projects/{id} includes the owner in `users` (FLIP#2066), so adding 1 on top
        // would make an owner-only project read "2 Users".
        const ownerOnly = baseProject();
        ownerOnly.users = [{
            id: "owner-1",
            email: "owner@example.com",
            isDisabled: false
        }];
        expect(mountProjectPage({ project: ownerOnly }).find("[data-test=user-count-pill]").attributes("title"))
            .toBe("1 User");

        const ownerAndTwo = baseProject();
        ownerAndTwo.users = [...ownerOnly.users, ...twoUsers()];
        expect(mountProjectPage({ project: ownerAndTwo }).find("[data-test=user-count-pill]").attributes("title"))
            .toBe("3 Users");
    });

    describe("header actions align with the title and collapse to icons on narrow screens", () => {
        // Mirrors the model page header: one vertically-centred row (title
        // left, actions right) whose labels hide below lg so they stop
        // squashing the truncating project name.
        const labelSelector = "span.hidden.lg\\:inline";

        test("title and actions sit in one items-center row with a shrink-0 actions cluster", () => {
            const wrapper = mountProjectPage();

            const h1 = wrapper.find("h1");
            expect(h1.exists()).toBe(true);
            const row = h1.element.parentElement;
            expect(row?.className).toContain("items-center");
            expect(row?.className).not.toContain("flex-wrap");

            const actions = h1.element.nextElementSibling;
            expect(actions?.className).toContain("items-center");
            expect(actions?.className).toContain("shrink-0");
            expect(actions?.className).not.toContain("flex-col");
        });

        test("offers no Edit Project to a Trust Admin reading a project they are not on (FLIP#1258)", () => {
            const staged = baseProject();
            staged.status = "STAGED";
            const wrapper = mountProjectPage({
                project: staged,
                permissions: ["CanCreateProjects"],
                userId: "trust-admin-1",
                trustAdminOf: {
                    id: "t1",
                    code: "KCH",
                    name: "KCH"
                }
            });

            expect(wrapper.find("[data-test=edit-project-btn]").exists()).toBe(false);
        });

        test("hides the Edit Project label below lg and keeps an aria-label", () => {
            const wrapper = mountProjectPage();

            const btn = wrapper.find("[data-test=edit-project-btn]");
            expect(btn.exists()).toBe(true);
            expect(btn.attributes("aria-label")).toBe("Edit Project");
            const label = btn.find(labelSelector);
            expect(label.exists()).toBe(true);
            expect(label.text()).toBe("Edit Project");
        });

        test("hides the Unstage Project label and the Awaiting Approval text below lg when STAGED", () => {
            const staged = baseProject();
            staged.status = "STAGED";
            const wrapper = mountProjectPage({ project: staged });

            const unstage = wrapper.find("[data-test=unstage-project-btn]");
            expect(unstage.exists()).toBe(true);
            expect(unstage.attributes("aria-label")).toBe("Unstage Project");
            expect(unstage.find(labelSelector).text()).toBe("Unstage Project");

            const badge = wrapper.find("[data-test=awaiting-approval-badge]");
            expect(badge.exists()).toBe(true);
            expect(badge.attributes("title")).toBe("Awaiting Approval");
            expect(badge.find(labelSelector).text()).toBe("Awaiting Approval");
        });

        test("hides the word 'Users' below lg but keeps the count visible with a full-title tooltip", () => {
            const project = baseProject();
            project.users = twoUsers();
            const wrapper = mountProjectPage({ project });

            const pill = wrapper.find("[data-test=user-count-pill]");
            expect(pill.exists()).toBe(true);
            expect(pill.attributes("title")).toBe("3 Users");
            const word = pill.find(labelSelector);
            expect(word.exists()).toBe(true);
            // Only the noun hides; the count stays visible at every width.
            expect(word.text()).toBe("Users");
            expect(pill.text()).toContain("3");
            // The count lives inside the icon chip itself: one rounded pill
            // carrying both the user icon and the number (no separate disc).
            expect(pill.classes()).toContain("rounded-full");
            expect(pill.classes()).toContain("bg-primary-100");
            expect(pill.find("svg").exists()).toBe(true);
            expect(pill.find("i").exists()).toBe(false);
        });
    });

    test("the Unstage button only renders when the project is STAGED", () => {
        const wrapper = mountProjectPage();
        expect(wrapper.find("[data-test=unstage-project-btn]").exists()).toBe(false);

        const staged = baseProject();
        staged.status = "STAGED";
        const stagedWrapper = mountProjectPage({ project: staged });
        expect(stagedWrapper.find("[data-test=unstage-project-btn]").exists()).toBe(true);
    });

    test("clicking Unstage and confirming calls the unstageProject service for this project", async () => {
        const staged = baseProject();
        staged.status = "STAGED";
        const wrapper = mountProjectPage({ project: staged });

        await wrapper.find("[data-test=unstage-project-btn]").trigger("click");
        await wrapper.find("[data-test=stubbed-confirm-continue]").trigger("click");
        await flushPromises();

        expect(unstageProject).toHaveBeenCalledTimes(1);
        expect(unstageProject).toHaveBeenCalledWith("/projects/p-123/unstage");
        expect(snackbarSuccess).toHaveBeenCalled();
    });

    test("Edit Project button label flips to 'View Project' for viewers", () => {
        // Viewer = no CanCreateProjects. canCreateProjects=false → isViewer=true.
        const wrapper = mountProjectPage({ permissions: [] });
        const editBtn = wrapper.find("[data-test=edit-project-btn]");
        expect(editBtn.text()).toContain("View Project");
        expect(editBtn.text()).not.toContain("Edit Project");
    });

    test("keeps the three-column layout with the imaging status card by default", () => {
        const wrapper = mountProjectPage();
        expect(wrapper.find("[data-test=stub-project-status]").exists()).toBe(true);
        expect(wrapper.find("[data-test=project-workspace]").classes()).toContain(
            "lg:grid-cols-[minmax(17rem,0.75fr)_minmax(22rem,1.5fr)_minmax(17rem,0.75fr)]"
        );
    });

    test("removes the imaging status card and widens Models into the workspace for a project without imaging", () => {
        const project = baseProject();
        project.has_imaging = false;
        const wrapper = mountProjectPage({ project });

        // Nothing replaces the card: two columns, Models takes the whole main workspace.
        expect(wrapper.find("[data-test=stub-project-status]").exists()).toBe(false);
        const workspace = wrapper.find("[data-test=project-workspace]");
        expect(workspace.classes()).toContain("lg:grid-cols-[minmax(17rem,0.75fr)_minmax(22rem,2.25fr)]");
        expect(workspace.classes()).not.toContain(
            "lg:grid-cols-[minmax(17rem,0.75fr)_minmax(22rem,1.5fr)_minmax(17rem,0.75fr)]"
        );
        // The lifecycle does not span the grid: it sits above it, outside the workspace entirely.
        expect(wrapper.find("[data-test=stub-lifecycle]").element.closest("[data-test=project-workspace]")).toBeNull();
        // The cell still stretches to the fill-height row: no sibling card defines the height here,
        // but the grid itself does, so the list scrolls internally rather than being pinned.
        const card = wrapper.find("[data-test=stub-latest-models]");
        expect(card.classes()).not.toContain("lg:absolute");
        expect(card.element.parentElement?.className).toContain("lg:min-h-0");
    });

    test("passes the imaging flag to the edit drawer, defaulting to imaging when the hub omits it", () => {
        const withoutImaging = baseProject();
        withoutImaging.has_imaging = false;
        expect(mountProjectPage({ project: withoutImaging }).find("[data-test=stub-edit-drawer]").attributes("data-has-imaging"))
            .toBe("false");
        // baseProject() carries no has_imaging at all — a hub predating the flag.
        expect(mountProjectPage().find("[data-test=stub-edit-drawer]").attributes("data-has-imaging")).toBe("true");
    });
});

describe("Project page actions", () => {
    const update = {
        name: "Renamed",
        description: "New",
        users: ["u1"]
    };
    type Page = ReturnType<typeof mountProjectPage>;
    const drawer = (wrapper: Page) => wrapper.findComponent(stubs.EditProjectDrawer);
    const staging = (wrapper: Page) => wrapper.findComponent(stubs.ProjectStaging);
    const stagedProject = (): IProject => ({
        ...baseProject(),
        status: "STAGED"
    });

    test("opens the edit drawer from the header button and closes it on the drawer's close", async () => {
        const wrapper = mountProjectPage();
        expect(drawer(wrapper).attributes("show")).toBe("false");

        await wrapper.find("[data-test=edit-project-btn]").trigger("click");
        expect(drawer(wrapper).attributes("show")).toBe("true");

        await drawer(wrapper).vm.$emit("close");
        expect(drawer(wrapper).attributes("show")).toBe("false");
    });

    test("saves an edit to this project, announces it and asks the parent to reload", async () => {
        const wrapper = mountProjectPage();
        await wrapper.find("[data-test=edit-project-btn]").trigger("click");

        drawer(wrapper).vm.$emit("save", update);
        await flushPromises();

        expect(editProject).toHaveBeenCalledWith("/projects/p-123", update);
        expect(snackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Project Updated" }));
        expect(wrapper.emitted("UpdateProject")).toHaveLength(1);
        expect(drawer(wrapper).attributes("show")).toBe("false");
    });

    test("reports a failed edit by project name and raises the error state", async () => {
        editProject.mockRejectedValueOnce(new Error("boom"));
        const wrapper = mountProjectPage();

        drawer(wrapper).vm.$emit("save", update);
        await flushPromises();

        expect(snackbarError).toHaveBeenCalledWith({
            title: "Unable to update project",
            text: "Stroke triage has not been updated."
        });
        expect(useErrorStore().hasError).toBe(true);
        expect(wrapper.emitted("UpdateProject")).toBeUndefined();
    });

    test("stages the project with the chosen trusts and asks the parent to reload", async () => {
        const wrapper = mountProjectPage();

        staging(wrapper).vm.$emit("staged", ["t1", "t2"]);
        await flushPromises();

        expect(stageProjectWithTrusts).toHaveBeenCalledWith("/projects/p-123/stage", ["t1", "t2"]);
        expect(wrapper.emitted("UpdateProject")).toHaveLength(1);
        expect(snackbarError).not.toHaveBeenCalled();
    });

    test("does not call the hub when no trust was chosen", async () => {
        const wrapper = mountProjectPage();

        staging(wrapper).vm.$emit("staged", []);
        await flushPromises();

        expect(stageProjectWithTrusts).not.toHaveBeenCalled();
    });

    test("reports a failed staging without asking for a reload", async () => {
        stageProjectWithTrusts.mockRejectedValueOnce(new Error("boom"));
        const wrapper = mountProjectPage();

        staging(wrapper).vm.$emit("staged", ["t1"]);
        await flushPromises();

        expect(snackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to stage project" }));
        expect(wrapper.emitted("UpdateProject")).toBeUndefined();
    });

    test("reports a failed unstage and closes the confirmation", async () => {
        unstageProject.mockRejectedValueOnce(new Error("boom"));
        const wrapper = mountProjectPage({ project: stagedProject() });

        await wrapper.find("[data-test=unstage-project-btn]").trigger("click");
        await wrapper.find("[data-test=stubbed-confirm-continue]").trigger("click");
        await flushPromises();

        expect(snackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to unstage project" }));
        expect(snackbarSuccess).not.toHaveBeenCalled();
        expect(wrapper.find("[data-test=stubbed-confirm-modal]").exists()).toBe(false);
    });

    test("sends one unstage request when the confirmation is clicked twice", async () => {
        unstageProject.mockReturnValueOnce(new Promise(() => {}));
        const wrapper = mountProjectPage({ project: stagedProject() });

        await wrapper.find("[data-test=unstage-project-btn]").trigger("click");
        await wrapper.find("[data-test=stubbed-confirm-continue]").trigger("click");
        await wrapper.find("[data-test=stubbed-confirm-continue]").trigger("click");

        expect(unstageProject).toHaveBeenCalledTimes(1);
    });

    test("closes the unstage confirmation when the modal asks to close", async () => {
        const wrapper = mountProjectPage({ project: stagedProject() });
        await wrapper.find("[data-test=unstage-project-btn]").trigger("click");

        await wrapper.findComponent(stubs.AiConfirmModal).vm.$emit("closeModal");

        expect(wrapper.find("[data-test=stubbed-confirm-modal]").exists()).toBe(false);
        expect(unstageProject).not.toHaveBeenCalled();
    });
});
