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


import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import TrainingActionsMenu from "@/partials/models/TrainingActionsMenu.vue";
import { getDownloadUrlForResults, ModelStatusEnum, stopTraining } from "@/services/model-service";

vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof import("vue-router")>();

    return {
        ...actual,
        useRoute: () => ({
            params: { modelId: "model-1" },
            query: {}
        })
    };
});

vi.mock("@/services/model-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/model-service")>();

    return {
        ...actual,
        stopTraining: vi.fn(),
        getDownloadUrlForResults: vi.fn()
    };
});

const mockSnackbarError = vi.fn();
const mockSnackbarShow = vi.fn();

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        error: (...args: unknown[]) => mockSnackbarError(...args),
        success: vi.fn(),
        warning: vi.fn(),
        show: (...args: unknown[]) => mockSnackbarShow(...args)
    }
}));

function mountMenu(status: ModelStatusEnum = ModelStatusEnum.RUNNING) {
    return mount(TrainingActionsMenu, {
        global: {
            stubs: {
                AiButton: {
                    inheritAttrs: false,
                    props: ["disabled"],
                    template: "<button v-bind=\"$attrs\" :disabled='disabled'><slot /></button>"
                },
                AiConfirmModal: {
                    props: ["dialog", "confirmationText", "closeButtonText", "continueButtonText",
                        "continueAction", "submitting"],
                    template: "<div data-test='confirm-modal-stub' />"
                }
            }
        },
        props: { status }
    });
}

// Below lg the labels hide so the buttons shrink to icons and stop
// squashing the model title in the page header; title + aria-label keep
// the buttons named for tooltips and screen readers at every width.
const labelSelector = "span.hidden.lg\\:inline";

describe("TrainingActionsMenu responsive button labels", () => {
    it("hides the Stop Training label below lg and keeps title + aria-label", () => {
        const wrapper = mountMenu();

        const btn = wrapper.find("[data-test=stop-training-btn]");
        expect(btn.exists()).toBe(true);
        expect(btn.attributes("aria-label")).toBe("Stop Training");
        expect(btn.attributes("title")).toBe("Stop Training");
        const label = btn.find(labelSelector);
        expect(label.exists()).toBe(true);
        expect(label.text()).toBe("Stop Training");
    });

    it("hides the Download Results label below lg and keeps an aria-label", () => {
        const wrapper = mountMenu(ModelStatusEnum.RESULTS_UPLOADED);

        const btn = wrapper.find("[data-test=download-results-btn]");
        expect(btn.exists()).toBe(true);
        expect(btn.attributes("aria-label")).toBe("Download Results");
        const label = btn.find(labelSelector);
        expect(label.exists()).toBe(true);
        expect(label.text()).toBe("Download Results");
    });
});

describe("TrainingActionsMenu abort vs stop affordance", () => {
    it.each([
        ["STOPPED", ModelStatusEnum.STOPPED],
        ["ERROR", ModelStatusEnum.ERROR],
        ["RESULTS_UPLOADED", ModelStatusEnum.RESULTS_UPLOADED],
        ["RESULTS_UPLOAD_FAILED", ModelStatusEnum.RESULTS_UPLOAD_FAILED]
    ])("hides the stop button at terminal status %s", (_name, status) => {
        const wrapper = mountMenu(status);

        expect(wrapper.find("[data-test=stop-training-btn]").exists()).toBe(false);
    });

    it("hides the stop button once a polled status update reports training finished", async () => {
        const wrapper = mountMenu(ModelStatusEnum.RUNNING);
        expect(wrapper.find("[data-test=stop-training-btn]").exists()).toBe(true);

        await wrapper.setProps({ status: ModelStatusEnum.RESULTS_UPLOADED });

        expect(wrapper.find("[data-test=stop-training-btn]").exists()).toBe(false);
    });

    it("enables the button as Abort job while the model is queued (INITIATED)", () => {
        const wrapper = mountMenu(ModelStatusEnum.INITIATED);

        const btn = wrapper.find("[data-test=stop-training-btn]");
        expect(btn.attributes("disabled")).toBeUndefined();
        expect(btn.attributes("title")).toBe("Abort job");
        expect(btn.attributes("aria-label")).toBe("Abort job");
        expect(btn.find(labelSelector).text()).toBe("Abort job");
    });

    it("uses abort copy in the confirm modal at INITIATED", () => {
        const wrapper = mountMenu(ModelStatusEnum.INITIATED);

        const modal = wrapper.findComponent(AiConfirmModal);
        expect(modal.props("confirmationText")).toContain("abort");
        expect(modal.props("continueButtonText")).toBe("Abort job");
    });

    it.each([
        ["PREPARED", ModelStatusEnum.PREPARED],
        ["RUNNING", ModelStatusEnum.RUNNING]
    ])("keeps the enabled Stop Training affordance at %s", (_name, status) => {
        const wrapper = mountMenu(status);

        const btn = wrapper.find("[data-test=stop-training-btn]");
        expect(btn.attributes("disabled")).toBeUndefined();
        expect(btn.attributes("title")).toBe("Stop Training");
        expect(btn.find(labelSelector).text()).toBe("Stop Training");

        const modal = wrapper.findComponent(AiConfirmModal);
        expect(modal.props("confirmationText")).toBe("Are you sure you want to stop training this model?");
        expect(modal.props("continueButtonText")).toBe("Stop Training");
    });

    it.each([
        ["STOPPED", ModelStatusEnum.STOPPED],
        ["ERROR", ModelStatusEnum.ERROR],
        ["INITIATED", ModelStatusEnum.INITIATED]
    ])("keeps Download Results disabled at %s — only RESULTS_UPLOADED enables it", (_name, status) => {
        const wrapper = mountMenu(status);

        expect(wrapper.find("[data-test=download-results-btn]").attributes("disabled")).toBeDefined();
    });

    it("aborts via the confirm modal at INITIATED", async () => {
        vi.mocked(stopTraining).mockResolvedValueOnce(undefined);
        const wrapper = mountMenu(ModelStatusEnum.INITIATED);
        const modal = () => wrapper.findComponent(AiConfirmModal);

        expect(modal().props("dialog")).toBe(false);
        await wrapper.find("[data-test=stop-training-btn]").trigger("click");
        expect(modal().props("dialog")).toBe(true);

        await (modal().props("continueAction") as () => Promise<void>)();
        expect(vi.mocked(stopTraining)).toHaveBeenCalledWith("model-1");
        expect(modal().props("dialog")).toBe(false);
    });

    it.each([
        ["the pre-running abort (INITIATED)", ModelStatusEnum.INITIATED, "Failed to abort job"],
        ["stopping a running model (RUNNING)", ModelStatusEnum.RUNNING, "Failed to stop training"]
    ])("reports the failure of %s as its own message", async (_name, status, text) => {
        // Each row must see its own snackbar call, not the previous row's.
        mockSnackbarError.mockClear();
        vi.mocked(stopTraining).mockRejectedValueOnce(new Error("network error"));
        const wrapper = mountMenu(status);
        const modal = () => wrapper.findComponent(AiConfirmModal);

        await wrapper.find("[data-test=stop-training-btn]").trigger("click");
        await (modal().props("continueAction") as () => Promise<void>)();

        expect(mockSnackbarError).toHaveBeenCalledWith({
            title: "Something went wrong!",
            text
        });
        expect(modal().props("dialog")).toBe(false);
    });
});

describe("TrainingActionsMenu download results", () => {
    const download = async () => {
        const wrapper = mountMenu(ModelStatusEnum.RESULTS_UPLOADED);
        await wrapper.find("[data-test=download-results-btn]").trigger("click");
        await flushPromises();
    };

    let started: { href: string; download: boolean; attached: boolean }[];

    beforeEach(() => {
        vi.clearAllMocks();
        // Only setTimeout: flushPromises needs the real setImmediate.
        vi.useFakeTimers({ toFake: ["setTimeout"] });
        started = [];
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
            started.push({
                href: this.href,
                download: this.hasAttribute("download"),
                attached: this.isConnected
            });
        });
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.restoreAllMocks();
    });

    it("downloads this model's one result file", async () => {
        vi.mocked(getDownloadUrlForResults).mockResolvedValueOnce(["https://s3.example/m-1/20261210_1200.zip?X-Amz-Signature=x"]);

        await download();
        vi.runAllTimers();

        expect(getDownloadUrlForResults).toHaveBeenCalledWith("model-1");
        expect(started).toEqual([{
            href: "https://s3.example/m-1/20261210_1200.zip?X-Amz-Signature=x",
            download: true,
            attached: true
        }]);
        expect(mockSnackbarShow).not.toHaveBeenCalled();
        expect(mockSnackbarError).not.toHaveBeenCalled();
    });

    it("starts several result files one after another and says so", async () => {
        vi.mocked(getDownloadUrlForResults).mockResolvedValueOnce(["https://s3/a.zip", "https://s3/b.zip"]);

        await download();
        vi.advanceTimersByTime(0);
        expect(started.map(d => d.href)).toEqual(["https://s3/a.zip"]);
        vi.advanceTimersByTime(1_000);
        expect(started.map(d => d.href)).toEqual(["https://s3/a.zip", "https://s3/b.zip"]);

        expect(mockSnackbarShow).toHaveBeenCalledWith(expect.objectContaining({ title: "Downloading results" }));
    });

    it("follows only http(s) result URLs", async () => {
        const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
        vi.mocked(getDownloadUrlForResults)
            .mockResolvedValueOnce(["javascript:alert(document.cookie)", "data:text/html,x", "https://s3/a.zip"]);

        await download();
        vi.runAllTimers();

        expect(started.map(d => d.href)).toEqual(["https://s3/a.zip"]);
        expect(consoleError).toHaveBeenCalledWith("[results] Ignored 2 result URL(s) that are not http(s)");
    });

    it("reports a failed download when no result URL is http(s)", async () => {
        vi.spyOn(console, "error").mockImplementation(() => undefined);
        vi.mocked(getDownloadUrlForResults).mockResolvedValueOnce(["javascript:alert(1)"]);

        await download();
        vi.runAllTimers();

        expect(started).toEqual([]);
        expect(mockSnackbarError)
            .toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to download results" }));
    });

    it("says no results are available when the hub returns no URLs", async () => {
        vi.mocked(getDownloadUrlForResults).mockResolvedValueOnce([]);

        await download();

        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "No results available" }));
    });

    it("reports a failed download", async () => {
        vi.mocked(getDownloadUrlForResults).mockRejectedValueOnce(new Error("boom"));

        await download();

        expect(mockSnackbarError)
            .toHaveBeenCalledWith(expect.objectContaining({ title: "Unable to download results" }));
    });

    it("closes the stop confirmation when the modal asks to close", async () => {
        const wrapper = mountMenu(ModelStatusEnum.RUNNING);
        const modal = () => wrapper.findComponent(AiConfirmModal);
        await wrapper.find("[data-test=stop-training-btn]").trigger("click");

        await modal().vm.$emit("closeModal");

        expect(modal().props("dialog")).toBe(false);
        expect(stopTraining).not.toHaveBeenCalled();
    });
});
