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
import { flushPromises, mount, VueWrapper } from "@vue/test-utils";
import { beforeEach, describe, expect, test, vi } from "vitest";

import { FileInfo, FileUploadStatus } from "@/interfaces/model/types";
import ModelUpload from "@/partials/models/ModelUpload.vue";
import { ModelUploadModal } from "@/partials/models/selectors";
import { useAuthStore } from "@/store/auth";

// Service stubs — we don't want the tests to reach the real axios client.
const mockCreatePreSignedUrl = vi.fn();
const mockUploadFileService = vi.fn();
// vi.mock factories are hoisted above any top-level code, so the mocked
// FileTooLargeError class has to be defined inside vi.hoisted to be
// available when the mock factory runs.
const { FileTooLargeError } = vi.hoisted(() => {
    class FileTooLargeError extends Error {
        public readonly limitBytes: number;
        public readonly actualBytes: number;
        constructor(limitBytes: number, actualBytes: number) {
            super(`File is ${actualBytes} bytes, which exceeds the ${limitBytes}-byte limit.`);
            this.name = "FileTooLargeError";
            this.limitBytes = limitBytes;
            this.actualBytes = actualBytes;
        }
    }

    return { FileTooLargeError };
});
vi.mock("@/utils/file", () => ({
    createPreSignedUrl: (...args: unknown[]) => mockCreatePreSignedUrl(...args),
    uploadFile: (...args: unknown[]) => mockUploadFileService(...args),
    FileTooLargeError
}));

const policyFor = (overrides: { maxBytes?: number } = {}) => ({
    url: "https://s3.example/upload",
    fields: {
        key: "uploads/model.py",
        "Content-Type": "text/plain"
    },
    maxBytes: overrides.maxBytes ?? 100 * 1024 * 1024
});

const mockProcessScannedFile = vi.fn();
const mockDeleteModelFile = vi.fn();
const mockDownloadModelFile = vi.fn();
const mockGetModelFileDownloadUrl = vi.fn();
vi.mock("@/services/file-service", () => ({
    processScannedFile: (...args: unknown[]) => mockProcessScannedFile(...args),
    deleteModelFile: (...args: unknown[]) => mockDeleteModelFile(...args),
    downloadModelFile: (...args: unknown[]) => mockDownloadModelFile(...args),
    getModelFileDownloadUrl: (...args: unknown[]) => mockGetModelFileDownloadUrl(...args)
}));

// JobType is imported by ModelUpload only as a type annotation; the
// value itself is never read at runtime but the module needs to resolve.
vi.mock("@/services/model-service", () => ({ JobType: {} }));

// Mock JSZip: the real package's generateAsync({ type: "blob" }) needs
// browser File API support that the test DOM doesn't fully provide. The mock
// constructor records the files added via file() and returns a fake blob
// from generateAsync so downloadAllAsZip's <a>-click plumbing runs.
const jszipAddedFiles: string[] = [];
vi.mock("jszip", () => {
    return {
        default: class FakeJSZip {
            // Real JSZip signature is `file(name, data)` / `generateAsync(options)` — the
            // mock drops the extra args silently (JS doesn't enforce arity on method
            // calls), so the call sites in ModelUpload.vue work unchanged against the
            // shim. Trimmed here so `@typescript-eslint/no-unused-vars` stays clean
            // without an inline ignore.
            file(name: string) {
                jszipAddedFiles.push(name);
            }
            async generateAsync() {
                return new Blob(["zip-bytes"], { type: "application/zip" });
            }
        }
    };
});

const mockSnackbarSuccess = vi.fn();
const mockSnackbarError = vi.fn();
vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        success: (...args: unknown[]) => mockSnackbarSuccess(...args),
        error: (...args: unknown[]) => mockSnackbarError(...args)
    }
}));

// Helper to build a mock File (the test DOM implements File natively).
function makeFile(name: string, size = 1024, type = "text/plain"): File {
    return new File(["x".repeat(size)], name, { type });
}

// FileList doesn't have a public constructor; build a mock that satisfies
// the iterable protocol + Array.from() usage the component relies on.
function makeFileList(files: File[]): FileList {
    const list = files as File[] & {
        item?: (i: number) => File | null;
        length?: number;
    };
    list.item = (i: number) => files[i] ?? null;
    Object.defineProperty(list, "length", { value: files.length });

    return list as unknown as FileList;
}

const baseProps = {
    files: [] as FileInfo[],
    loading: false,
    canUpload: true,
    modelId: "model-under-test",
    requiredFiles: [] as string[],
    jobType: "standard",
    flBackendLabel: undefined as string | undefined,
    jobTypesError: false
};

function mountModelUpload(
    overrides: Partial<typeof baseProps> = {},
    opts: { hasPermissions?: boolean } = {}
): VueWrapper<unknown> {
    const wrapper = mount(ModelUpload, {
        props: {
            ...baseProps,
            ...overrides
        },
        global: {
            plugins: [
                createTestingPinia({
                    createSpy: vi.fn,
                    stubActions: false
                })
            ],
            // Stub child components and icons so mount doesn't try to
            // resolve styling or render canvas elements.
            stubs: {
                FileUpload: {
                    // Explicit name so findComponent({name:"FileUpload"})
                    // resolves the stub — the default anonymous stub isn't
                    // nameable by reference otherwise.
                    name: "FileUpload",
                    template: "<div data-test=\"file-upload\"><slot /></div>",
                    emits: ["new-files", "newFiles"]
                },
                AiCard: { template: "<div data-test=\"ai-card\"><slot /></div>" },
                AiSkeleton: { template: "<div data-test=\"ai-skeleton\" />" },
                AiLoader: { template: "<div data-test=\"ai-loader\" />" },
                AiButton: {
                    // Mirrors the real AiButton shape (wrapper div + native
                    // button, aria-label as a declared prop) so accessibility
                    // assertions exercise the real wiring, not the stub's.
                    template: "<div @click=\"$emit('click')\"><button :aria-label=\"ariaLabel\" :disabled=\"loading\"><slot /></button></div>",
                    props: ["small", "loading", "ariaLabel"],
                    emits: ["click"]
                },
                AiConfirmModal: {
                    template:
                        "<div data-test=\"confirm-modal\" :data-open=\"dialog\">" +
                        "<button data-test=\"confirm-modal-continue\" @click=\"continueAction()\">Continue</button>" +
                        "<button data-test=\"confirm-modal-close\" @click=\"$emit('close-modal')\">Close</button>" +
                        "<slot />" +
                        "</div>",
                    props: ["dialog", "confirmationText", "continueButtonText", "continueAction", "submitting"],
                    emits: ["close-modal"]
                },
                Transition: { template: "<div><slot /></div>" }
            }
        }
    });
    // Drive `isViewer` via hasPermissions (the component calls
    // authStore.hasPermissions(["CanManageProjects"])). Mock that
    // here so we can toggle viewer vs researcher/admin between tests.
    const authStore = useAuthStore();
    (authStore.hasPermissions as unknown as ReturnType<typeof vi.fn>) = vi.fn(() =>
        opts.hasPermissions ?? true
    );

    return wrapper;
}

describe("ModelUpload", () => {
    beforeEach(() => {
        vi.useRealTimers();
        mockCreatePreSignedUrl.mockReset();
        mockUploadFileService.mockReset();
        mockProcessScannedFile.mockReset();
        mockDeleteModelFile.mockReset();
        mockDownloadModelFile.mockReset();
        mockGetModelFileDownloadUrl.mockReset();
        mockSnackbarSuccess.mockReset();
        mockSnackbarError.mockReset();
        // Default: no blacklist. Individual tests re-arm as needed.
        (window as unknown as { BLACKLISTED_MODEL_FILES?: string }).BLACKLISTED_MODEL_FILES = "";
    });

    describe("rendering", () => {
        test("renders the Model Files card header", () => {
            const wrapper = mountModelUpload();
            expect(wrapper.text()).toContain("Model Files");
        });

        test("renders the FileUpload child when canUpload is true and not loading", () => {
            const wrapper = mountModelUpload({
                canUpload: true,
                loading: false
            });
            expect(wrapper.find("[data-test='file-upload']").exists()).toBe(true);
        });

        test("hides the FileUpload child when canUpload is false", () => {
            // Viewers (no CanManageProjects permission) see the listing
            // but not the upload affordance.
            const wrapper = mountModelUpload({ canUpload: false });
            expect(wrapper.find("[data-test='file-upload']").exists()).toBe(false);
        });

        test("shows skeleton placeholders while loading", () => {
            const wrapper = mountModelUpload({ loading: true });
            expect(wrapper.findAll("[data-test='ai-skeleton']").length).toBeGreaterThan(0);
        });
    });

    describe("required files", () => {
        const done = (name: string, size = 4300): FileInfo => ({
            id: `id-${name}`,
            name,
            size,
            status: FileUploadStatus.COMPLETED
        });
        const required = ["client_app.py", "config.json", "models.py"];

        test("lists required files first, as placeholders until uploaded, then the other files", async () => {
            const wrapper = mountModelUpload({
                requiredFiles: required,
                files: [done("model.pt", 18_410_000), done("config.json")]
            });
            await flushPromises();

            const rows = wrapper.findAll("li");
            expect(rows.map(r => r.find("[data-test='file-name']").text())).toEqual([...required, "model.pt"]);
            expect(rows.map(r => r.attributes("data-test"))).toEqual([
                "required-file-placeholder",
                "model-file-row",
                "required-file-placeholder",
                "model-file-row"
            ]);
            expect(rows[0].text()).toContain("Required · missing");
            expect(rows[1].text()).toContain("Required · 4.2 KB");
            expect(rows[3].text()).not.toContain("Required");
            // A placeholder has nothing to download or delete.
            expect(rows[0].find("button").exists()).toBe(false);
            expect(rows[1].find("[aria-label='Delete config.json']").exists()).toBe(true);
        });

        test("counts only required files that passed their check", async () => {
            const wrapper = mountModelUpload({
                requiredFiles: required,
                files: [done("config.json"), {
                    ...done("models.py"),
                    status: FileUploadStatus.SCANNING
                }]
            });
            await flushPromises();

            const counter = wrapper.find("[data-test='required-files-counter']");
            expect(counter.text()).toBe("1 / 3");
            expect(counter.classes()).toContain("text-amber-700");
            // The scanning file sits in its own slot with the checking icon, like any other file.
            expect(wrapper.findAll("li")[2].find("[data-test='file-upload-status-scanning']").exists()).toBe(true);
        });

        test("turns the counter green once every required file passed its check", async () => {
            const wrapper = mountModelUpload({
                requiredFiles: ["config.json"],
                files: [done("config.json")]
            });
            await flushPromises();

            const counter = wrapper.find("[data-test='required-files-counter']");
            expect(counter.text()).toBe("1 / 1");
            expect(counter.classes()).toContain("text-green-600");
        });

        test("keeps the good copy in the required slot when a re-upload fails", async () => {
            mockCreatePreSignedUrl.mockResolvedValue(null);
            const wrapper = mountModelUpload({
                requiredFiles: ["config.json"],
                files: [done("config.json")]
            });
            await flushPromises();

            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("config.json")])
            );
            await flushPromises();

            const rows = wrapper.findAll("li");
            expect(rows).toHaveLength(2);
            expect(rows[0].text()).toContain("Required ·");
            expect(rows[0].find("[data-test='file-upload-status-completed']").exists()).toBe(true);
            expect(rows[1].find("[data-test='file-upload-status-error']").exists()).toBe(true);
            expect(wrapper.find("[data-test='required-files-counter']").text()).toBe("1 / 1");
        });

        test("shows an upload in progress in the required slot", async () => {
            // Never resolves, so the file stays UPLOADING.
            mockCreatePreSignedUrl.mockReturnValue(new Promise(() => {}));
            const wrapper = mountModelUpload({ requiredFiles: ["config.json"] });
            await flushPromises();

            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("config.json")])
            );
            await flushPromises();

            const rows = wrapper.findAll("li");
            expect(rows).toHaveLength(1);
            expect(rows[0].attributes("data-test")).toBe("model-file-row");
            expect(rows[0].find("[data-test='file-upload-status-uploading']").exists()).toBe(true);
            expect(wrapper.find("[data-test='required-files-counter']").text()).toBe("0 / 1");
        });

        test("puts the placeholder back after the required file is deleted", async () => {
            mockDeleteModelFile.mockResolvedValue(undefined);
            const wrapper = mountModelUpload({
                requiredFiles: ["config.json"],
                files: [done("config.json")]
            });
            await flushPromises();

            await wrapper.find("[aria-label='Delete config.json']").trigger("click");
            await wrapper.find("[data-test='confirm-modal-continue']").trigger("click");
            await flushPromises();

            expect(wrapper.find("[data-test='required-file-placeholder']").text()).toContain("Required · missing");
            expect(wrapper.find("[data-test='required-files-counter']").text()).toBe("0 / 1");
        });

        test("shows the backend and job type as chips", async () => {
            const wrapper = mountModelUpload({
                requiredFiles: required,
                jobType: "evaluation",
                flBackendLabel: "Flower"
            });
            await flushPromises();

            expect(wrapper.find("[data-test='fl-backend-chip']").text()).toBe("Flower");
            expect(wrapper.find("[data-test='job-type-chip']").text()).toBe("job_type: evaluation");
        });

        test("gives a required file the same status icon as any other file", async () => {
            const wrapper = mountModelUpload({
                requiredFiles: ["config.json"],
                files: [done("config.json"), done("model.pt")]
            });
            await flushPromises();

            const [required, other] = wrapper.findAll("li");
            for (const row of [required, other]) {
                expect(row.find("[data-test='file-upload-status-completed']").exists()).toBe(true);
                expect(row.find(".ring-green-600\\/70").exists()).toBe(true);
            }
        });

        test("colours the backend chip in the backend's brand colour", async () => {
            const nvflare = mountModelUpload({
                requiredFiles: required,
                flBackendLabel: "FLARE"
            });
            const flower = mountModelUpload({
                requiredFiles: required,
                flBackendLabel: "Flower"
            });
            await flushPromises();

            expect(nvflare.find("[data-test='fl-backend-chip']").classes()).toContain("bg-[#76B900]");
            expect(flower.find("[data-test='fl-backend-chip']").classes()).toContain("bg-[#F2B705]");
        });

        test("leaves out the backend chip when the backend is unknown", async () => {
            const wrapper = mountModelUpload({ requiredFiles: required });
            await flushPromises();

            expect(wrapper.find("[data-test='fl-backend-chip']").exists()).toBe(false);
            expect(wrapper.find("[data-test='job-type-chip']").exists()).toBe(true);
        });

        test("offers the job_type hint only to someone who can upload", async () => {
            const uploader = mountModelUpload({ requiredFiles: required });
            const viewer = mountModelUpload({
                requiredFiles: required,
                canUpload: false
            });
            await flushPromises();

            expect(uploader.text()).toContain("How to change");
            expect(viewer.text()).not.toContain("How to change");
            expect(viewer.find("[data-test='required-files-counter']").exists()).toBe(true);
        });

        test("hides the required-files header while the job types are unknown", async () => {
            const wrapper = mountModelUpload({ jobTypesError: true });
            await flushPromises();

            expect(wrapper.find("[data-test='required-files-header']").exists()).toBe(false);
        });
    });

    describe("file status rendering", () => {
        // The four states must be visually distinguishable: a researcher
        // needs to tell "still uploading" from "uploaded, being scanned"
        // (#52), and INFECTED from a generic ERROR.
        const fileWith = (status: FileUploadStatus, name = "weights.pt"): FileInfo => ({
            id: `id-${status}`,
            name,
            size: 2048,
            status
        });

        test("renders a distinct icon for SCANNING vs UPLOADING", async () => {
            const uploading = mountModelUpload({ files: [fileWith(FileUploadStatus.UPLOADING)] });
            const scanning = mountModelUpload({ files: [fileWith(FileUploadStatus.SCANNING)] });
            await flushPromises();

            expect(uploading.find(ModelUploadModal.uploadingStatusLabel).exists()).toBe(true);
            expect(uploading.find(ModelUploadModal.scanningStatusLabel).exists()).toBe(false);

            expect(scanning.find(ModelUploadModal.scanningStatusLabel).exists()).toBe(true);
            expect(scanning.find(ModelUploadModal.uploadingStatusLabel).exists()).toBe(false);
        });

        test("labels the SCANNING state without overstating what was inspected", async () => {
            // The state covers every file type, but only pickle-bearing files
            // get a scan that can block release. Python source also gets a
            // Bandit pass (#877), but it is advisory only and never gates
            // release — the label must not imply the file was vetted for
            // malicious behaviour (#52).
            const wrapper = mountModelUpload({ files: [fileWith(FileUploadStatus.SCANNING)] });
            await flushPromises();
            const icon = wrapper.find(ModelUploadModal.scanningStatusLabel);

            expect(icon.exists()).toBe(true);
            expect(icon.attributes("aria-label")?.toLowerCase()).toContain("check");
            expect(icon.attributes("aria-label")?.toLowerCase()).not.toContain("unsafe");
        });

        test("renders a dedicated INFECTED icon, distinct from ERROR", async () => {
            const infected = mountModelUpload({ files: [fileWith(FileUploadStatus.INFECTED)] });
            await flushPromises();

            expect(infected.find(ModelUploadModal.infectedStatusLabel).exists()).toBe(true);
            expect(infected.find(ModelUploadModal.errorStatusLabel).exists()).toBe(false);
            expect(
                infected.find(ModelUploadModal.infectedStatusLabel).attributes("aria-label")?.toLowerCase()
            ).toContain("unsafe");
        });

        test("offers delete but not download for an INFECTED file", async () => {
            // The object is already gone from S3, so downloading is
            // meaningless; deleting clears the row so the user can re-upload.
            const wrapper = mountModelUpload({ files: [fileWith(FileUploadStatus.INFECTED)] });
            await flushPromises();

            expect(wrapper.find("[aria-label='Delete weights.pt']").exists()).toBe(true);
            expect(wrapper.find("[aria-label='Download weights.pt']").exists()).toBe(false);
        });

        test("shows an advisory indicator for a COMPLETED file with Bandit findings, but still allows download", async () => {
            // Bandit findings are advisory only (#877) — the file is still
            // COMPLETED and usable, unlike INFECTED which removes the object.
            const flagged: FileInfo = {
                ...fileWith(FileUploadStatus.COMPLETED, "trainer.py"),
                bandit_findings: [
                    {
                        test_id: "B602",
                        issue_text: "subprocess call with shell=True",
                        severity: "HIGH",
                        confidence: "HIGH",
                        line_number: 3
                    }
                ]
            };
            const wrapper = mountModelUpload({ files: [flagged] });
            await flushPromises();

            const indicator = wrapper.find(ModelUploadModal.banditFindingsIndicator);
            expect(indicator.exists()).toBe(true);
            expect(indicator.attributes("title")).toContain("B602");
            expect(wrapper.find("[aria-label='Download trainer.py']").exists()).toBe(true);
        });

        test("hides the advisory indicator for a file with no Bandit findings", async () => {
            const clean = mountModelUpload({ files: [fileWith(FileUploadStatus.COMPLETED, "trainer.py")] });
            await flushPromises();

            expect(clean.find(ModelUploadModal.banditFindingsIndicator).exists()).toBe(false);
        });

        test("hides 'Download all' from a Viewer, who may not download model files", async () => {
            const files = [fileWith(FileUploadStatus.COMPLETED, "a.py")];
            const viewer = mountModelUpload({ files }, { hasPermissions: false });
            const researcher = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            expect(viewer.find("[data-test='download-all-files-btn']").exists()).toBe(false);
            expect(researcher.find("[data-test='download-all-files-btn']").exists()).toBe(true);
        });

        test("hides 'Download all' when any file is INFECTED or SCANNING", async () => {
            const infected = mountModelUpload({ files: [fileWith(FileUploadStatus.COMPLETED, "a.py"), fileWith(FileUploadStatus.INFECTED, "b.pt")] });
            const scanning = mountModelUpload({ files: [fileWith(FileUploadStatus.COMPLETED, "a.py"), fileWith(FileUploadStatus.SCANNING, "b.pt")] });
            await flushPromises();

            expect(infected.find("[data-test='download-all-files-btn']").exists()).toBe(false);
            expect(scanning.find("[data-test='download-all-files-btn']").exists()).toBe(false);
        });
    });

    describe("props.files handling", () => {
        test("gives the icon-only file action buttons accessible names", async () => {
            const wrapper = mountModelUpload({
                files: [{
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }],
                loading: false
            });
            await flushPromises();

            // Screen readers announce icon-only buttons as just "button"
            // without an accessible name (Lighthouse button-name).
            expect(wrapper.find("button[aria-label='Download model.py']").exists()).toBe(true);
            expect(wrapper.find("button[aria-label='Delete model.py']").exists()).toBe(true);
        });

        test("hides the delete button on errored files when the user cannot upload", async () => {
            const wrapper = mountModelUpload({
                files: [{
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.ERROR
                }],
                canUpload: false,
                loading: false
            });
            await flushPromises();

            // Delete is destructive: a viewer, or anyone once training has
            // locked the model, never sees it, whatever the file's status.
            expect(wrapper.find("button[aria-label='Delete model.py']").exists()).toBe(false);
        });

        test("shows the delete button on errored files when the user can upload", async () => {
            const wrapper = mountModelUpload({
                files: [{
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.ERROR
                }],
                canUpload: true,
                loading: false
            });
            await flushPromises();

            expect(wrapper.find("button[aria-label='Delete model.py']").exists()).toBe(true);
        });

        test("mirrors props.files into the visible list on mount", async () => {
            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                },
                {
                    id: "2",
                    name: "config.yaml",
                    size: 512,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({
                files,
                loading: false
            });
            // handleFiles populates internalFiles from onMounted; wait for
            // the resulting render before asserting on the DOM text.
            await flushPromises();

            expect(wrapper.text()).toContain("model.py");
            expect(wrapper.text()).toContain("config.yaml");
        });

        test("updates the list when props.files change after mount", async () => {
            const wrapper = mountModelUpload({
                files: [],
                loading: false
            });
            expect(wrapper.text()).not.toContain("model.py");

            await wrapper.setProps({
                files: [
                    {
                        id: "1",
                        name: "model.py",
                        size: 1024,
                        status: FileUploadStatus.COMPLETED
                    }
                ],
                loading: false
            });

            expect(wrapper.text()).toContain("model.py");
        });

        test("clears uploadingFiles entries when matching files arrive from the server", async () => {
            // After a successful upload, filesAreUploading flips true and
            // the list shows the UPLOADING pill. When the parent refetches
            // and passes the same file back as a real FileInfo from /files,
            // handleFiles must remove it from uploadingFiles so we don't
            // show two rows for the same filename (one SCANNING, one COMPLETED).
            mockCreatePreSignedUrl.mockResolvedValue("https://s3.example/signed-url");
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );
            await flushPromises();

            // The parent passes the completed file back via props.files —
            // this is the real-world "server confirmed the file" update.
            await wrapper.setProps({
                files: [
                    {
                        id: "99",
                        name: "model.py",
                        size: 1024,
                        status: FileUploadStatus.COMPLETED
                    }
                ]
            });
            await flushPromises();

            // One row, not two: the uploadingFiles entry for model.py
            // must have been filtered out by handleFiles's sync branch.
            const rows = wrapper.findAll("li");
            expect(rows.length).toBe(1);
        });
    });

    describe("uploadFile — blacklist", () => {
        test("rejects files whose name is in window.BLACKLISTED_MODEL_FILES", async () => {
            // BLACKLISTED_MODEL_FILES is a comma-separated list populated by
            // scripts/generate-window-js.sh at deploy/dev-start time. Files
            // matching a reserved name must NOT hit the presigned-URL path.
            (window as unknown as { BLACKLISTED_MODEL_FILES: string }).BLACKLISTED_MODEL_FILES =
                "flip.py, server_app.py";
            const wrapper = mountModelUpload();
            const file = makeFile("flip.py");

            wrapper.findComponent({ name: "FileUpload" }).vm.$emit("new-files", makeFileList([file]));
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({
                    title: "Error",
                    text: expect.stringContaining("not supported")
                }),
                12_000
            );
            // Crucially: upload-path helpers must not have been called for
            // the blacklisted file.
            expect(mockCreatePreSignedUrl).not.toHaveBeenCalled();
            expect(mockUploadFileService).not.toHaveBeenCalled();
        });

        test("trims whitespace around blacklist entries", async () => {
            // The generator emits values verbatim, so a stray space after
            // a comma must not mask a blacklist hit. Assert the trim.
            (window as unknown as { BLACKLISTED_MODEL_FILES: string }).BLACKLISTED_MODEL_FILES =
                "first.py ,  second.py  ,third.py";
            const wrapper = mountModelUpload();

            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("second.py")])
            );
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalled();
            expect(mockCreatePreSignedUrl).not.toHaveBeenCalled();
        });

        test("empty BLACKLISTED_MODEL_FILES env var allows all names through", async () => {
            (window as unknown as { BLACKLISTED_MODEL_FILES: string }).BLACKLISTED_MODEL_FILES = "";
            mockCreatePreSignedUrl.mockResolvedValue(policyFor());
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("custom_model.py")])
            );
            await flushPromises();

            expect(mockCreatePreSignedUrl).toHaveBeenCalled();
            expect(mockSnackbarError).not.toHaveBeenCalled();
        });
    });

    describe("uploadFile — happy path", () => {
        test("obtains a presigned policy, uploads, marks SCANNING, then registers the file", async () => {
            const policy = policyFor();
            mockCreatePreSignedUrl.mockResolvedValue(policy);
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );
            await flushPromises();

            expect(mockCreatePreSignedUrl).toHaveBeenCalledWith(
                expect.objectContaining({ name: "model.py" }),
                "/files/preSignedUrl/model",
                "model-under-test"
            );
            expect(mockUploadFileService).toHaveBeenCalledWith(
                expect.objectContaining({ name: "model.py" }),
                policy
            );
            expect(mockSnackbarSuccess).toHaveBeenCalledWith(
                expect.objectContaining({ title: "File Uploaded!" })
            );

            // No client-side scan wait: registration happens as soon as the
            // bytes are in S3, and the server owns the scan from there (#52).
            expect(mockProcessScannedFile).toHaveBeenCalledWith(
                "/files/process-scanned-file/model-under-test/model.py"
            );
        });

        test("registers a file whose name holds URL syntax under its own path segment", async () => {
            mockCreatePreSignedUrl.mockResolvedValue(policyFor());
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("R&D #1?.py")])
            );
            await flushPromises();

            expect(mockProcessScannedFile).toHaveBeenCalledWith(
                "/files/process-scanned-file/model-under-test/R%26D%20%231%3F.py"
            );
        });

        test("shows the file as SCANNING once registered", async () => {
            mockCreatePreSignedUrl.mockResolvedValue(policyFor());
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );
            await flushPromises();

            expect(wrapper.find(ModelUploadModal.scanningStatusLabel).exists()).toBe(true);
        });

        test("emits 'uploaded' as soon as the batch is registered", async () => {
            // The server-side scan outcome arrives via the parent's polling,
            // so there is nothing to wait for before the first refresh.
            mockCreatePreSignedUrl.mockResolvedValue(policyFor());
            mockUploadFileService.mockResolvedValue(undefined);
            mockProcessScannedFile.mockResolvedValue(undefined);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );
            await flushPromises();

            expect(wrapper.emitted("uploaded")).toEqual([[true]]);
        });
    });

    describe("uploadFile — error paths", () => {
        test("marks the file ERROR and snackbars when createPreSignedUrl returns null", async () => {
            // The component treats a null/empty presigned policy as an error —
            // the upload cannot proceed without somewhere to POST the bytes.
            mockCreatePreSignedUrl.mockResolvedValue(null);

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );

            await flushPromises();

            expect(mockUploadFileService).not.toHaveBeenCalled();
            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({ title: "Error uploading file" })
            );
        });

        test("marks the file ERROR when the S3 POST throws", async () => {
            mockCreatePreSignedUrl.mockResolvedValue(policyFor());
            mockUploadFileService.mockRejectedValue(new Error("network blip"));

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py")])
            );

            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({ title: "Error uploading file" })
            );
            // processScannedFile must NOT run when the upload itself failed.
            expect(mockProcessScannedFile).not.toHaveBeenCalled();
        });

        test("rejects oversized files locally with a clear snackbar before any upload", async () => {
            // Client-side guard: if the file is larger than the policy's
            // maxBytes, we must not even start the POST. This exists so a
            // legitimate user gets a clear error rather than letting S3
            // reject the upload after bytes have already been streamed.
            mockCreatePreSignedUrl.mockResolvedValue(policyFor({ maxBytes: 8 }));

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("model.py", 1024)])
            );

            await flushPromises();

            expect(mockUploadFileService).not.toHaveBeenCalled();
            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({ title: "File too large" }),
                12_000
            );
            expect(mockProcessScannedFile).not.toHaveBeenCalled();
        });

        test("surfaces the server's rejection reason when the file type is not allowed", async () => {
            // flip-api refuses non-whitelisted extensions with a 400 whose
            // detail names the offending suffix and the allowed set (#52).
            // A generic "please try again" would leave the user guessing.
            const detail = "File type '.exe' is not allowed. Allowed extensions: .py, .json, .pt";
            mockCreatePreSignedUrl.mockRejectedValue({
                response: {
                    status: 400,
                    data: { detail }
                }
            });

            const wrapper = mountModelUpload();
            wrapper.findComponent({ name: "FileUpload" }).vm.$emit(
                "new-files",
                makeFileList([makeFile("payload.exe")])
            );
            await flushPromises();

            expect(mockUploadFileService).not.toHaveBeenCalled();
            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({ text: detail }),
                12_000
            );
        });
    });

    describe("delete flow", () => {
        test("deleteFile calls the backend with the chosen filename and emits deletedFile", async () => {
            mockDeleteModelFile.mockResolvedValue(undefined);
            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files });
            await flushPromises();

            // Two buttons render in the row when canUpload && status=COMPLETED:
            // [0] download (inside the Transition stub), [1] delete (inside
            // the Transition stub). Click the delete button — its handler
            // calls confirmDeleteFile(name), which sets fileToDelete and
            // opens the modal.
            const rowButtons = wrapper.findAll("li button");
            expect(rowButtons.length).toBe(2);
            await rowButtons[1].trigger("click");
            await flushPromises();

            // The modal stub's `continueAction` prop is the component's
            // deleteFile handler; the continue button stub calls it.
            await wrapper.find("[data-test='confirm-modal-continue']").trigger("click");
            await flushPromises();

            expect(mockDeleteModelFile).toHaveBeenCalledWith(
                "/files/model/model-under-test/model.py"
            );
            expect(wrapper.emitted("deletedFile")).toBeTruthy();
        });

        test("a failed delete keeps the file, says so and closes the confirmation", async () => {
            mockDeleteModelFile.mockRejectedValue(new Error("boom"));
            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model #2.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files });
            await flushPromises();

            await wrapper.findAll("li button")[1].trigger("click");
            await flushPromises();
            await wrapper.find("[data-test='confirm-modal-continue']").trigger("click");
            await flushPromises();

            expect(mockDeleteModelFile).toHaveBeenCalledWith("/files/model/model-under-test/model%20%232.py");
            expect(wrapper.emitted("deletedFile")).toBeFalsy();
            expect(wrapper.text()).toContain("model #2.py");
            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to delete file" }));
            expect(wrapper.find("[data-test='confirm-modal']").attributes("data-open")).toBe("false");
        });
    });

    describe("download flow", () => {
        test("downloadFile navigates an <a> straight to the presigned URL (no Blob)", async () => {
            // The per-file button must NOT buffer the file into memory: it
            // fetches only the presigned URL and lets the browser's download
            // manager stream from S3 (Content-Disposition: attachment is set
            // server-side). A Blob round-trip would cap downloads at what the
            // tab can hold — files can reach MAX_MODEL_FILE_BYTES (5 GiB).
            mockGetModelFileDownloadUrl.mockResolvedValue({
                url: "https://s3.example.com/signed-download",
                fileName: "model.py"
            });

            let clickedHref: string | undefined;
            const clickSpy = vi
                .spyOn(HTMLAnchorElement.prototype, "click")
                .mockImplementation(function (this: HTMLAnchorElement) {
                    clickedHref = this.href;
                });

            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            // hasPermissions=true → isViewer=false → download button
            // visible. Two row buttons: [0] download (first Transition),
            // [1] delete (second Transition).
            const rowButtons = wrapper.findAll("li button");
            expect(rowButtons.length).toBe(2);
            await rowButtons[0].trigger("click");
            await flushPromises();

            expect(mockGetModelFileDownloadUrl).toHaveBeenCalledWith(
                "/files/model/model-under-test/model.py"
            );
            expect(clickedHref).toBe("https://s3.example.com/signed-download");
            // The byte-fetching path must stay untouched by a plain download.
            expect(mockDownloadModelFile).not.toHaveBeenCalled();

            clickSpy.mockRestore();
        });

        test("downloadFile snackbars with the file name when the URL request rejects", async () => {
            // Previously downloadFile had no catch at all — a rejection failed
            // silently with no user-visible feedback.
            mockGetModelFileDownloadUrl.mockRejectedValueOnce(new Error("network"));

            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            const rowButtons = wrapper.findAll("li button");
            await rowButtons[0].trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "Download failed",
                text: "Could not download model.py. Please try again."
            });
        });

        test("viewer (no CanManageProjects) does not see the download button", async () => {
            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "model.py",
                    size: 1024,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            // Viewers can view the file list but can't download. canUpload
            // is false for viewers so delete is also hidden.
            const wrapper = mountModelUpload(
                {
                    files,
                    canUpload: false
                },
                { hasPermissions: false }
            );
            await flushPromises();

            // No row buttons should render at all for a viewer.
            expect(wrapper.findAll("li button").length).toBe(0);
        });

        test("download-all-files-btn fetches each file, zips them and triggers an <a> download", async () => {
            const blob1 = new Blob(["a"], { type: "text/plain" });
            const blob2 = new Blob(["b"], { type: "text/plain" });
            mockDownloadModelFile.mockImplementation((path: string) =>
                Promise.resolve(path.endsWith("a.py") ? blob1 : blob2)
            );
            const createObjectURLSpy = vi
                .spyOn(URL, "createObjectURL").mockReturnValue("blob:zip-fake");
            const revokeObjectURLSpy = vi
                .spyOn(URL, "revokeObjectURL").mockReturnValue(undefined);
            const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockReturnValue();

            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "a.py",
                    size: 10,
                    status: FileUploadStatus.COMPLETED
                },
                {
                    id: "2",
                    name: "b.py",
                    size: 12,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            await wrapper.find("[data-test=download-all-files-btn]").trigger("click");
            await flushPromises();

            // One downloadModelFile call per file, in parallel.
            expect(mockDownloadModelFile).toHaveBeenCalledWith("/files/model/model-under-test/a.py");
            expect(mockDownloadModelFile).toHaveBeenCalledWith("/files/model/model-under-test/b.py");
            // The zip blob got an object URL and the <a> click was triggered.
            expect(createObjectURLSpy).toHaveBeenCalled();
            expect(clickSpy).toHaveBeenCalled();
            // The download starts after the click, so the URL is not revoked in the same tick.
            expect(revokeObjectURLSpy).not.toHaveBeenCalled();

            createObjectURLSpy.mockRestore();
            revokeObjectURLSpy.mockRestore();
            clickSpy.mockRestore();
        });

        test("download-all collapses its label below lg and keeps an aria-label", async () => {
            // Same collapse treatment as the page-header actions: below lg the
            // label hides leaving the icon, with an aria-label on the native
            // button keeping it named for screen readers.
            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "a.py",
                    size: 10,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            const holder = wrapper.find("[data-test=download-all-files-btn]");
            expect(holder.exists()).toBe(true);
            // aria-label is a declared AiButton prop wired to the inner native button.
            expect(holder.find("button").attributes("aria-label")).toBe("Download all");
            const label = holder.find("span.hidden.lg\\:inline");
            expect(label.exists()).toBe(true);
            expect(label.text()).toBe("Download all");
        });

        test("download-all snackbars when a file fetch fails", async () => {
            mockDownloadModelFile.mockRejectedValue(new Error("network"));
            const createObjectURLSpy = vi
                .spyOn(URL, "createObjectURL").mockReturnValue("blob:nope");
            const revokeObjectURLSpy = vi
                .spyOn(URL, "revokeObjectURL").mockReturnValue(undefined);

            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "a.py",
                    size: 10,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            await wrapper.find("[data-test=download-all-files-btn]").trigger("click");
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith(
                expect.objectContaining({ title: "Download failed" })
            );

            createObjectURLSpy.mockRestore();
            revokeObjectURLSpy.mockRestore();
        });

        test("download-all is a no-op while a previous download is still in flight", async () => {
            // Hold the first downloadModelFile open so we can fire the button
            // again before the first batch finishes.
            let resolveFirst: ((b: Blob) => void) | null = null;
            mockDownloadModelFile.mockReturnValueOnce(
                new Promise<Blob>(resolve => { resolveFirst = resolve; })
            );

            const files: FileInfo[] = [
                {
                    id: "1",
                    name: "a.py",
                    size: 10,
                    status: FileUploadStatus.COMPLETED
                }
            ];
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            await wrapper.find("[data-test=download-all-files-btn]").trigger("click");
            // Second click should bail at the `if (downloadingAll.value) return` guard.
            await wrapper.find("[data-test=download-all-files-btn]").trigger("click");
            expect(mockDownloadModelFile).toHaveBeenCalledTimes(1);

            // Wrap up so we don't leak a pending promise.
            resolveFirst!(new Blob(["x"]));
        });

        test("download-all fetches in batches of 3, not all files at once", async () => {
            // 4 files -> batch 1 is the first 3, batch 2 is the remaining 1.
            // Hold every download open so we can prove batch 2 hasn't started
            // until batch 1 fully resolves.
            const resolvers: Array<(b: Blob) => void> = [];
            mockDownloadModelFile.mockImplementation(() =>
                new Promise<Blob>(resolve => { resolvers.push(resolve); })
            );

            const files: FileInfo[] = Array.from({ length: 4 }, (_, i) => ({
                id: String(i + 1),
                name: `file-${i + 1}.py`,
                size: 10,
                status: FileUploadStatus.COMPLETED
            }));
            const wrapper = mountModelUpload({ files }, { hasPermissions: true });
            await flushPromises();

            await wrapper.find("[data-test=download-all-files-btn]").trigger("click");
            await flushPromises();

            // Only the first batch (3 files) should have started.
            expect(mockDownloadModelFile).toHaveBeenCalledTimes(3);

            // Resolving batch 1 lets the loop move on to batch 2 (1 file).
            resolvers.splice(0).forEach(resolve => resolve(new Blob(["x"])));
            await flushPromises();
            expect(mockDownloadModelFile).toHaveBeenCalledTimes(4);

            // Resolve the last file so the zip generation completes cleanly.
            resolvers.splice(0).forEach(resolve => resolve(new Blob(["y"])));
            await flushPromises();
        });
    });
});
