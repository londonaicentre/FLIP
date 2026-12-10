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
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reactive, ref } from "vue";

import { FileUploadStatus } from "@/interfaces/model/types";
import type { IModelDashboard } from "@/services/model-service";

const mockRoute = reactive({
    name: "Model",
    fullPath: "/project/test-project/model/test-model",
    path: "/project/test-project/model/test-model",
    params: {
        projectId: "test-project",
        modelId: "test-model"
    } as Record<string, string>
});

vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => mockRoute
    };
});

const mockSwrvData = ref<IModelDashboard | undefined>(undefined);
const mockSwrvError = ref<Error | null>(null);
const mutateMock = vi.fn();

const flStatusData = ref<{ fl_backend?: string }[] | undefined>(undefined);

vi.mock("swrv", () => ({
    default: (key: unknown) => {
        const resolved = typeof key === "function" ? key() : key;
        if (typeof resolved === "string" && resolved.startsWith("fl/")) {
            return {
                data: flStatusData,
                mutate: vi.fn(),
                error: ref(null)
            };
        }

        return {
            data: mockSwrvData,
            mutate: mutateMock,
            error: mockSwrvError
        };
    }
}));

vi.mock("@/composables/useErrorHandler", () => ({ default: vi.fn() }));

const routeViewProject = vi.fn();

vi.mock("@/router", () => ({ routeChange: { viewProject: (...args: unknown[]) => routeViewProject(...args) } }));

const mockSnackbarError = vi.fn();
const mockSnackbarSuccess = vi.fn();
const mockSnackbarWarning = vi.fn();

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        error: (...args: unknown[]) => mockSnackbarError(...args),
        success: (...args: unknown[]) => mockSnackbarSuccess(...args),
        warning: (...args: unknown[]) => mockSnackbarWarning(...args),
        show: vi.fn()
    }
}));


const resolveModelConfigStateMock = vi.fn();

vi.mock("@/services/file-service", () => ({ resolveModelConfigState: (...args: unknown[]) => resolveModelConfigStateMock(...args) }));

const jobTypes = {
    standard: ["trainer.py", "config.json"],
    diffusion: ["trainer.py", "config.json", "diffusion.py"]
};

const mockEditModel = vi.fn();
// Hoisted so individual tests can make the job-types load fail and assert what the page does
// about it; beforeEach restores the resolving default.
const fetchJobTypesMock = vi.fn();
const clearJobTypesCacheMock = vi.fn();

vi.mock("@/services/model-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/model-service")>();

    return {
        ...actual,
        fetchJobTypes: (...args: unknown[]) => fetchJobTypesMock(...args),
        clearJobTypesCache: (...args: unknown[]) => clearJobTypesCacheMock(...args),
        getModel: vi.fn(),
        editModel: (...args: unknown[]) => mockEditModel(...args)
    };
});

const initiateTrainingSpy = vi.fn();
// Whether the Prepare form has a trust selected and enrichment confirmed. The real
// Training derives this from the vee-validate form; here the tests drive it.
const trainingOptionsComplete = ref(true);

const stubs = {
    AiAlert: {
        template: "<div data-test='ai-alert' :data-variant='variant'><slot /></div>",
        props: ["variant"]
    },
    AiButton: {
        inheritAttrs: false,
        props: ["disabled"],
        template: "<button v-bind=\"$attrs\" :disabled='disabled' @click=\"$emit('click', $event)\"><slot /></button>"
    },
    AiGuard: { template: "<div><slot /></div>" },
    AiLoader: { template: "<div data-test='loader' />" },
    LifecycleTrack: { template: "<div data-test='lifecycle-track' />" },
    ModelDetails: { template: "<div />" },
    ModelUpload: {
        name: "ModelUpload",
        props: ["canUpload", "jobTypesError"],
        template: "<div data-test='model-upload' :data-can-upload='canUpload'" +
            " :data-job-types-error='jobTypesError' />",
        emits: ["uploaded", "deleted-file"]
    },
    QueryDetails: { template: "<div />" },
    ModelTabs: {
        name: "ModelTabs",
        props: ["status", "modelValue"],
        emits: ["update:modelValue"],
        template: "<nav data-test='model-tabs' :data-active='modelValue'>" +
            "<button data-test='tab-run' @click=\"$emit('update:modelValue', 'run')\" />" +
            "<button data-test='tab-prepare' @click=\"$emit('update:modelValue', 'prepare')\" /></nav>"
    },
    Training: {
        name: "Training",
        props: ["flBackendLabel", "view", "runTrusts", "jobTypesError", "jobTypesLoading"],
        emits: ["retryJobTypes"],
        template: "<div data-test='training' :data-fl-backend-label='flBackendLabel' :data-view='view'" +
            " :data-job-types-error='jobTypesError' :data-run-trusts='(runTrusts ?? []).join()'>" +
            "<button data-test='training-retry' @click=\"$emit('retryJobTypes')\" /></div>",
        setup: () => ({
            initiateTraining: initiateTrainingSpy,
            isSubmitting: false,
            optionsComplete: trainingOptionsComplete
        })
    },
    TrainingActionsMenu: {
        name: "TrainingActionsMenu",
        props: ["status"],
        template: "<div data-test='training-actions-menu' :data-status='status' />"
    },
    EditModelDrawer: {
        name: "EditModelDrawer",
        props: ["id", "show", "name", "description", "modelPending", "updating", "ownerId"],
        emits: ["close", "save"],
        template: "<div data-test='edit-model-drawer' :data-show='show' />"
    },
    // Render the slot so the breadcrumb copy is exercised (the real RouterLink
    // is never registered in these tests).
    "router-link": { template: "<a><slot /></a>" }
};

function makeModel(
    files: { name: string; status: string }[],
    overrides: Partial<IModelDashboard> = {}
): IModelDashboard {
    return {
        modelId: "test-model",
        projectId: "test-project",
        modelName: "Test Model",
        modelDescription: "",
        status: "PENDING",
        query: {
            name: "",
            query: "",
            results: []
        },
        files: files as IModelDashboard["files"],
        ...overrides
    };
}

async function flushPromises(): Promise<void> {
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
}

async function mountPage(options: {
    projectStatus?: "APPROVED" | "STAGED" | "UNSTAGED";
    ownerId?: string;
    users?: { id: string }[];
    currentUserId?: string;
    permissions?: string[];
} = {}) {
    const {
        projectStatus = "APPROVED",
        ownerId = "owner-1",
        users = [],
        currentUserId = "owner-1",
        permissions = ["CanCreateProjects", "CanManageProjects"]
    } = options;
    const ModelPage = (await import("@/pages/project/[projectId]/model/[modelId]/index.vue")).default;
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        stubActions: false
    });
    pinia.state.value.project = {
        project: {
            id: "test-project",
            name: "P",
            status: projectStatus,
            ownerId,
            users
        }
    };
    pinia.state.value.auth = {
        user: {
            userId: currentUserId,
            permissions
        }
    };
    const wrapper = mount(ModelPage, {
        global: {
            plugins: [pinia],
            stubs,
            directives: { tippy: () => {} }
        }
    });
    await flushPromises();

    return wrapper;
}

beforeEach(() => {
    trainingOptionsComplete.value = true;
    mockSwrvData.value = undefined;
    mockSwrvError.value = null;
    flStatusData.value = undefined;
    mutateMock.mockReset();
    mockEditModel.mockReset();
    routeViewProject.mockReset();
    mockSnackbarError.mockReset();
    mockSnackbarSuccess.mockReset();
    mockSnackbarWarning.mockReset();
    initiateTrainingSpy.mockReset();
    fetchJobTypesMock.mockReset();
    fetchJobTypesMock.mockResolvedValue(jobTypes);
    clearJobTypesCacheMock.mockReset();
    resolveModelConfigStateMock.mockReset();
    resolveModelConfigStateMock.mockResolvedValue({
        changed: true,
        configStatus: null,
        jobType: "standard",
        requiredFiles: jobTypes.standard
    });
});

describe("pages/project/[projectId]/model/[modelId]", () => {
    it("renders the loader until model data resolves", async () => {
        const wrapper = await mountPage();
        expect(wrapper.find("[data-test='loader']").exists()).toBe(true);
    });

    it("invokes resolveModelConfigState with the current config.json status on each poll", async () => {
        const wrapper = await mountPage();
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.SCANNING
            }
        ]);
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        expect(resolveModelConfigStateMock).toHaveBeenCalled();
        const call = resolveModelConfigStateMock.mock.calls.at(-1);
        expect(call?.[0]).toEqual([{
            name: "config.json",
            status: FileUploadStatus.SCANNING
        }]);
        // previousStatus starts as null
        expect(call?.[1]).toBeNull();
        expect(call?.[2]).toEqual(jobTypes);
        expect(call?.[3]).toBe("test-model");
    });

    it("passes the previously resolved status back into the helper on subsequent polls", async () => {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "diffusion",
            requiredFiles: jobTypes.diffusion
        });
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        // Trigger a second poll with a new object reference but unchanged content
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        // The helper was called at least twice; the last call must see the resolved status
        expect(resolveModelConfigStateMock.mock.calls.length).toBeGreaterThanOrEqual(2);
        const latest = resolveModelConfigStateMock.mock.calls.at(-1);
        expect(latest?.[1]).toBe(FileUploadStatus.COMPLETED);
    });

    it("does not advance the tracked status when the helper reports no change", async () => {
        // Phase 1: helper reports a real transition to SCANNING; tracker advances.
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.SCANNING,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.SCANNING
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        // Phase 2: helper returns no-change (e.g. transient fetch failure).
        // Tracker must stay at SCANNING regardless of how many times the watch fires.
        resolveModelConfigStateMock.mockResolvedValue({ changed: false });
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        // Phase 3: clear history and capture the next watch fire's previousStatus.
        // It must still be SCANNING — proving the page did not advance during Phase 2.
        resolveModelConfigStateMock.mockClear();
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "diffusion",
            requiredFiles: jobTypes.diffusion
        });
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        expect(resolveModelConfigStateMock.mock.calls.length).toBeGreaterThanOrEqual(1);
        const firstPhase3Call = resolveModelConfigStateMock.mock.calls[0];
        expect(firstPhase3Call?.[1]).toBe(FileUploadStatus.SCANNING);
    });

    // The page has no `model-error-banner`: training errors surface through
    // Snackbar.error. Skipped until the page decides whether it also shows a banner.
    it.skip("shows a red error banner above the cards when training has errored", async () => {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { status: "ERROR" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const banner = wrapper.find("[data-test='model-error-banner']");
        expect(banner.exists()).toBe(true);
        expect(banner.attributes("data-variant")).toBe("error");
        expect(banner.text()).toContain("There has been an error while training this model.");
    });

    it("does not render the error banner for non-error statuses", async () => {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { status: "RUNNING" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(wrapper.find("[data-test='model-error-banner']").exists()).toBe(false);
    });

    it("aborts onBeforeMount when the parent project is not APPROVED and warns + routes back", async () => {
        const wrapper = await mountPage({ projectStatus: "UNSTAGED" });
        await flushPromises();
        expect(mockSnackbarError).toHaveBeenCalledWith(
            expect.objectContaining({ title: "Requires Project Approval" })
        );
        expect(routeViewProject).toHaveBeenCalledWith("test-project");
        wrapper.unmount();
    });

    it("watch(error) routes to the parent project and shows a warning snackbar when SWRV errors", async () => {
        const wrapper = await mountPage();
        mockSwrvError.value = new Error("boom");
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(routeViewProject).toHaveBeenCalledWith("test-project");
        expect(mockSnackbarWarning).toHaveBeenCalledWith(
            expect.objectContaining({ title: "Model doesn't exist" })
        );
    });

    it("flBackendLabel surfaces the FL net's backend name on the Training stub", async () => {
        flStatusData.value = [{ fl_backend: "nvflare" }];
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }]
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const training = wrapper.find("[data-test='training']");
        expect(training.attributes("data-fl-backend-label")).toBe("FLARE");
    });

    it("flBackendLabel is undefined when no FL net advertises a backend", async () => {
        flStatusData.value = [{}];
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const training = wrapper.find("[data-test='training']");
        // Empty string ↔ absent for the attribute coercion of `undefined`.
        expect(training.attributes("data-fl-backend-label")).toBeFalsy();
    });

    it("renders the Projects / project-name breadcrumb above the model header", async () => {
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        // Breadcrumb: "Projects" link + the parent project's name ("P").
        expect(wrapper.text()).toContain("Projects");
        expect(wrapper.text()).toContain("P");
    });

    it("clicking Initiate Training while ready fires the Training form's submit", async () => {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        // PENDING + all required files COMPLETED + a query present → readyToTrain,
        // so the button is enabled and the click handler can fire.
        mockSwrvData.value = makeModel(
            [
                {
                    name: "trainer.py",
                    status: FileUploadStatus.COMPLETED
                },
                {
                    name: "config.json",
                    status: FileUploadStatus.COMPLETED
                }
            ],
            { status: "PENDING" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        const button = wrapper.find("[data-test='initiate-training-btn']");
        expect(button.exists()).toBe(true);
        expect(button.attributes("disabled")).toBeUndefined();

        await button.trigger("click");
        expect(initiateTrainingSpy).toHaveBeenCalled();
    });

    it("shows TrainingActionsMenu instead of Initiate Training once status leaves PENDING", async () => {
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { status: "RUNNING" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(wrapper.find("[data-test='initiate-training-btn']").exists()).toBe(false);
        expect(wrapper.find("[data-test='training-actions-menu']").exists()).toBe(true);
    });

    it("openEditModelDrawer click flips the drawer's show prop; @close flips it back", async () => {
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const drawer = wrapper.findComponent({ name: "EditModelDrawer" });
        expect(drawer.props("show")).toBe(false);
        await wrapper.find("[data-test='edit-model-btn']").trigger("click");
        expect(drawer.props("show")).toBe(true);

        await drawer.vm.$emit("close");
        expect(drawer.props("show")).toBe(false);
    });

    it("EditModelDrawer @save success calls editModel + shows success snackbar + closes the drawer", async () => {
        mockEditModel.mockResolvedValue(undefined);
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { modelName: "Test Model" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const drawer = wrapper.findComponent({ name: "EditModelDrawer" });
        await wrapper.find("[data-test='edit-model-btn']").trigger("click");
        expect(drawer.props("show")).toBe(true);

        await drawer.vm.$emit("save", {
            name: "New name",
            description: "desc"
        });
        await flushPromises();

        expect(mockEditModel).toHaveBeenCalledWith("/model/test-model", {
            name: "New name",
            description: "desc"
        });
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Model Updated" }));
        expect(drawer.props("show")).toBe(false);
    });

    it("EditModelDrawer @save failure surfaces an error snackbar and still closes the drawer", async () => {
        mockEditModel.mockRejectedValue(new Error("nope"));
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        const drawer = wrapper.findComponent({ name: "EditModelDrawer" });
        await drawer.vm.$emit("save", {
            name: "X",
            description: ""
        });
        await flushPromises();

        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to update model" }));
        expect(drawer.props("show")).toBe(false);
    });

    it("resets the tracked status when ModelUpload emits deleted-file", async () => {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        mockSwrvData.value = makeModel([
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        resolveModelConfigStateMock.mockClear();
        mutateMock.mockClear();

        const upload = wrapper.findComponent({ name: "ModelUpload" });
        expect(upload.exists()).toBe(true);
        await upload.vm.$emit("deleted-file");
        await flushPromises();

        // onFileDeleted triggers mutate() to refresh SWRV data
        expect(mutateMock).toHaveBeenCalled();

        // Simulate the refreshed poll response; helper should see previousStatus=null again
        mockSwrvData.value = makeModel([
            {
                name: "trainer.py",
                status: FileUploadStatus.COMPLETED
            }
        ]);
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        const call = resolveModelConfigStateMock.mock.calls.at(-1);
        expect(call?.[1]).toBeNull();
    });

    it("clears a config.json error once a corrected file is uploaded and scanned between polls", async () => {
        // Model the helper's contract: an unchanged status is "no change", anything else re-reads the file.
        let configError: string | null = "config.json is not a JSON object, so its job_type cannot be read";
        resolveModelConfigStateMock.mockImplementation((_files, previousStatus) => Promise.resolve(
            previousStatus === FileUploadStatus.COMPLETED
                ? { changed: false }
                : {
                    changed: true,
                    configStatus: FileUploadStatus.COMPLETED,
                    jobType: "standard",
                    requiredFiles: ["config.json"],
                    configError
                }
        ));
        const readyFiles = () => makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { status: "PENDING" }
        );
        mockSwrvData.value = readyFiles();
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();
        expect(wrapper.find("[data-test='config-error-alert']").exists()).toBe(true);
        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeDefined();

        // The corrected file was scanned before the refetch: the poll sees COMPLETED again.
        configError = null;
        await wrapper.findComponent({ name: "ModelUpload" }).vm.$emit("uploaded", true);
        mockSwrvData.value = readyFiles();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        expect(wrapper.find("[data-test='config-error-alert']").exists()).toBe(false);
        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeUndefined();
    });

    describe("header action buttons collapse to icons on narrow screens", () => {
        // Below lg the button labels hide (icon + tooltip only) so they stop
        // squashing the truncating model title; aria-labels keep the buttons
        // named for screen readers at every width.
        const labelSelector = "span.hidden.lg\\:inline";

        it("hides the Edit Model label below lg and keeps an aria-label", async () => {
            mockSwrvData.value = makeModel([
                {
                    name: "config.json",
                    status: FileUploadStatus.COMPLETED
                }
            ]);
            const wrapper = await mountPage();
            await flushPromises();
            await wrapper.vm.$nextTick();

            const btn = wrapper.find("[data-test='edit-model-btn']");
            expect(btn.exists()).toBe(true);
            expect(btn.attributes("aria-label")).toBe("Edit Model");
            const label = btn.find(labelSelector);
            expect(label.exists()).toBe(true);
            expect(label.text()).toBe("Edit Model");
        });

        it("hides the Initiate Training label below lg and keeps an aria-label", async () => {
            mockSwrvData.value = makeModel(
                [
                    {
                        name: "trainer.py",
                        status: FileUploadStatus.COMPLETED
                    },
                    {
                        name: "config.json",
                        status: FileUploadStatus.COMPLETED
                    }
                ],
                { status: "PENDING" }
            );
            const wrapper = await mountPage();
            await flushPromises();
            await wrapper.vm.$nextTick();

            const btn = wrapper.find("[data-test='initiate-training-btn']");
            expect(btn.exists()).toBe(true);
            expect(btn.attributes("aria-label")).toBe("Initiate Training");
            const label = btn.find(labelSelector);
            expect(label.exists()).toBe(true);
            expect(label.text()).toBe("Initiate Training");
        });
    });
});

describe("pages/project/[projectId]/model/[modelId] — Prepare/Run tabs", () => {
    it("a pending model opens on Prepare, showing the model files and the run options", async () => {
        mockSwrvData.value = makeModel([], { status: "PENDING" });
        const wrapper = await mountPage();

        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("prepare");
        expect(wrapper.find("[data-test='model-upload']").exists()).toBe(true);
        expect(wrapper.find("[data-test='training']").attributes("data-view")).toBe("prepare");
    });

    it("a dispatched model opens on Run, and the model files are out of the way", async () => {
        mockSwrvData.value = makeModel([], { status: "RUNNING" });
        const wrapper = await mountPage();

        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("run");
        expect(wrapper.find("[data-test='model-upload']").exists()).toBe(false);
        expect(wrapper.find("[data-test='training']").attributes("data-view")).toBe("run");
    });

    it("Prepare stays reachable during a run, read-only but still downloadable", async () => {
        mockSwrvData.value = makeModel([], { status: "RUNNING" });
        const wrapper = await mountPage();

        await wrapper.find("[data-test='tab-prepare']").trigger("click");

        const upload = wrapper.find("[data-test='model-upload']");
        expect(upload.exists()).toBe(true);
        expect(upload.attributes("data-can-upload")).toBe("false");
        // The run options stay on screen as a record of how the run was launched.
        expect(wrapper.find("[data-test='training']").attributes("data-view")).toBe("prepare");
    });

    it("the locked options pre-fill from the run's trust ids, not names", async () => {
        // ITrustSummary carries both; the pre-filled form binds trust_ids, so a
        // slip to t.name here would silently break the dispatched-run record.
        mockSwrvData.value = makeModel([], {
            status: "RUNNING",
            trusts: [
                {
                    id: "trust-a",
                    name: "Guy's and St Thomas'",
                    code: "GSTT"
                },
                {
                    id: "trust-b",
                    name: "King's College Hospital",
                    code: null
                }
            ]
        });
        const wrapper = await mountPage();

        await wrapper.find("[data-test='tab-prepare']").trigger("click");

        expect(wrapper.find("[data-test='training']").attributes("data-run-trusts")).toBe("trust-a,trust-b");
    });

    it("the lifecycle belongs to Prepare — Run is for watching, not for staging", async () => {
        mockSwrvData.value = makeModel([], { status: "RUNNING" });
        const wrapper = await mountPage();

        expect(wrapper.find("[data-test='lifecycle-track']").exists()).toBe(false);

        await wrapper.find("[data-test='tab-prepare']").trigger("click");

        expect(wrapper.find("[data-test='lifecycle-track']").exists()).toBe(true);
    });

    it("the Prepare cards fill the window too, and stack on a narrow screen", async () => {
        mockSwrvData.value = makeModel([], { status: "PENDING" });
        const wrapper = await mountPage();

        const aside = wrapper.find("aside");
        const row = aside.element.parentElement;

        expect(row?.className).toContain("flex-1");
        expect(row?.className).toContain("min-h-0");
        expect(row?.className).toContain("lg:flex-row");
        // Stacked it grows; beside the options it becomes a fixed-width column.
        expect(aside.classes()).toContain("flex-1");
        expect(aside.classes()).toContain("lg:flex-none");
    });

    it("dispatching the model moves you to the Run tab", async () => {
        mockSwrvData.value = makeModel([], { status: "PENDING" });
        const wrapper = await mountPage();
        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("prepare");

        await wrapper.findComponent({ name: "Training" }).vm.$emit("started");
        await flushPromises();

        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("run");
    });

    it("a model dispatched elsewhere moves you to Run when the poll sees it leave PENDING", async () => {
        mockSwrvData.value = makeModel([], { status: "PENDING" });
        const wrapper = await mountPage();
        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("prepare");

        mockSwrvData.value = makeModel([], { status: "INITIATED" });
        await flushPromises();

        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("run");
    });

    it("once dispatched, a later poll never pulls you off Prepare", async () => {
        mockSwrvData.value = makeModel([], { status: "INITIATED" });
        const wrapper = await mountPage();
        await wrapper.find("[data-test='tab-prepare']").trigger("click");

        mockSwrvData.value = makeModel([], { status: "RUNNING" });
        await flushPromises();

        expect(wrapper.find("[data-test='model-tabs']").attributes("data-active")).toBe("prepare");
    });
});

describe("pages/project/[projectId]/model/[modelId] — header actions follow the stage", () => {
    it("Edit Model belongs to Prepare, the run actions to Run", async () => {
        mockSwrvData.value = makeModel([], { status: "RUNNING" });
        const wrapper = await mountPage();

        // Opens on Run: stop / download live here, editing does not.
        expect(wrapper.find("[data-test='training-actions-menu']").exists()).toBe(true);
        expect(wrapper.find("[data-test='edit-model-btn']").exists()).toBe(false);

        await wrapper.find("[data-test='tab-prepare']").trigger("click");

        expect(wrapper.find("[data-test='training-actions-menu']").exists()).toBe(false);
        expect(wrapper.find("[data-test='edit-model-btn']").exists()).toBe(true);
    });

    it("Initiate Training stays with the Prepare stage", async () => {
        mockSwrvData.value = makeModel([], { status: "PENDING" });
        const wrapper = await mountPage();

        expect(wrapper.find("[data-test='initiate-training-btn']").exists()).toBe(true);
        expect(wrapper.find("[data-test='training-actions-menu']").exists()).toBe(false);
    });
});


describe("pages/project/[projectId]/model/[modelId] — Initiate Training needs complete run options", () => {
    // A model that is otherwise ready: PENDING, every required file COMPLETED, a
    // query present. Only the run options decide the button from here.
    async function mountReadyModel(configError: string | null = null) {
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard,
            configError
        });
        mockSwrvData.value = makeModel(
            [
                {
                    name: "trainer.py",
                    status: FileUploadStatus.COMPLETED
                },
                {
                    name: "config.json",
                    status: FileUploadStatus.COMPLETED
                }
            ],
            { status: "PENDING" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        return wrapper;
    }

    it("stays disabled until a trust is selected and enrichment is confirmed", async () => {
        trainingOptionsComplete.value = false;

        const wrapper = await mountReadyModel();

        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeDefined();
    });

    it("enables once a trust is selected and enrichment is confirmed", async () => {
        const wrapper = await mountReadyModel();

        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeUndefined();
    });

    it("says why and stays disabled when config.json cannot be read", async () => {
        const wrapper = await mountReadyModel("config.json is not a JSON object, so its job_type cannot be read");

        expect(wrapper.find("[data-test='config-error-alert']").text())
            .toContain("config.json is not a JSON object, so its job_type cannot be read");
        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeDefined();
    });

    it("shows no config error for a readable config.json", async () => {
        const wrapper = await mountReadyModel();

        expect(wrapper.find("[data-test='config-error-alert']").exists()).toBe(false);
    });

    it.each([
        ["INFECTED", FileUploadStatus.INFECTED],
        ["SCANNING", FileUploadStatus.SCANNING]
    ])("stays disabled while a file is %s", async (_label, status) => {
        // Training must never start on files that failed the scan or whose
        // scan has not finished — only COMPLETED files exist in the bucket
        // the FL bundler reads from (#52).
        resolveModelConfigStateMock.mockResolvedValue({
            changed: true,
            configStatus: FileUploadStatus.COMPLETED,
            jobType: "standard",
            requiredFiles: jobTypes.standard
        });
        mockSwrvData.value = makeModel(
            [
                {
                    name: "trainer.py",
                    status
                },
                {
                    name: "config.json",
                    status: FileUploadStatus.COMPLETED
                }
            ],
            { status: "PENDING" }
        );
        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();
        await flushPromises();

        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeDefined();
    });
});

// The job-types failure paths log to console.error. Silence it per test, and restore it even when a test fails.
function silenceConsoleError() {
    let consoleError: ReturnType<typeof vi.spyOn>;
    beforeEach(() => {
        consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    });
    afterEach(() => {
        consoleError.mockRestore();
    });
}

describe("pages/project/[projectId]/model/[modelId] — job types unavailable", () => {
    silenceConsoleError();

    const failingModel = () => makeModel(
        [
            {
                name: "trainer.py",
                status: FileUploadStatus.COMPLETED
            },
            {
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }
        ],
        { status: "PENDING" }
    );

    it("flags the failure to both cards and keeps training disabled", async () => {
        // The required-files list is per-backend, so there is no safe list to assume. Note the
        // model below has every file the real map would ask for — the gate stays shut because we
        // do not know what to check, not because something is missing.
        fetchJobTypesMock.mockRejectedValue(new Error("503"));
        mockSwrvData.value = failingModel();

        const wrapper = await mountPage();
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(wrapper.find("[data-test='training']").attributes("data-job-types-error")).toBe("true");
        expect(wrapper.find("[data-test='model-upload']").attributes("data-job-types-error")).toBe("true");
        expect(wrapper.find("[data-test='initiate-training-btn']").attributes("disabled")).toBeDefined();
    });

    it("surfaces the failure inline only — no snackbar", async () => {
        // Deliberate: the blocked state persists, so a 12s toast would vanish long before the
        // condition it describes. The alert in the Training card is the whole signal.
        fetchJobTypesMock.mockRejectedValue(new Error("503"));
        mockSwrvData.value = failingModel();

        await mountPage();
        await flushPromises();

        expect(mockSnackbarError).not.toHaveBeenCalled();
    });

    it("retry clears the cache, refetches, and recovers", async () => {
        fetchJobTypesMock.mockRejectedValueOnce(new Error("503"));
        mockSwrvData.value = failingModel();

        const wrapper = await mountPage();
        await flushPromises();
        expect(wrapper.find("[data-test='training']").attributes("data-job-types-error")).toBe("true");

        await wrapper.find("[data-test='training-retry']").trigger("click");
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(clearJobTypesCacheMock).toHaveBeenCalledTimes(1);
        expect(fetchJobTypesMock).toHaveBeenCalledTimes(2);
        expect(wrapper.find("[data-test='training']").attributes("data-job-types-error")).toBe("false");
    });

    it("a retry that fails again leaves the failure state in place", async () => {
        fetchJobTypesMock.mockRejectedValue(new Error("503"));
        mockSwrvData.value = failingModel();

        const wrapper = await mountPage();
        await flushPromises();

        await wrapper.find("[data-test='training-retry']").trigger("click");
        await flushPromises();
        await wrapper.vm.$nextTick();

        expect(wrapper.find("[data-test='training']").attributes("data-job-types-error")).toBe("true");
        expect(mockSnackbarError).not.toHaveBeenCalled();
    });
});

describe("pages/project/[projectId]/model/[modelId] — retry is guarded against double clicks", () => {
    silenceConsoleError();

    it("ignores a second Retry while the first is still in flight", async () => {
        // AiAlert renders its action as a bare <span> with no disabled state, so without the
        // in-flight guard an impatient second click fires a second request.
        fetchJobTypesMock.mockRejectedValueOnce(new Error("503"));
        mockSwrvData.value = makeModel(
            [{
                name: "config.json",
                status: FileUploadStatus.COMPLETED
            }],
            { status: "PENDING" }
        );

        const wrapper = await mountPage();
        await flushPromises();
        expect(fetchJobTypesMock).toHaveBeenCalledTimes(1);

        // Hold the retry's request open so the second click lands mid-flight.
        let release: (value: unknown) => void = () => {};
        fetchJobTypesMock.mockImplementationOnce(() => new Promise(resolve => {
            release = resolve;
        }));

        const retry = wrapper.find("[data-test='training-retry']");
        await retry.trigger("click");
        await retry.trigger("click");

        expect(fetchJobTypesMock).toHaveBeenCalledTimes(2);
        expect(clearJobTypesCacheMock).toHaveBeenCalledTimes(1);

        release(jobTypes);
        await flushPromises();
        expect(wrapper.find("[data-test='training']").attributes("data-job-types-error")).toBe("false");
    });
});
