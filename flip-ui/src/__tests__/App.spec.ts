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
import { createPinia, setActivePinia } from "pinia";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { useAuthStore } from "@/store/auth";
import { useHealthcheckStore } from "@/store/healthcheck";
import { useTrustStore } from "@/store/trusts";

import App from "../App.vue";

const { getHealth, getTrustStatuses, getSiteDetails } = vi.hoisted(() => ({
    getHealth: vi.fn(),
    getTrustStatuses: vi.fn(),
    getSiteDetails: vi.fn()
}));

vi.mock("@/services/health-service", () => ({ getHealth }));
vi.mock("@/services/trust-service", () => ({ getTrustStatuses }));
vi.mock("@/services/site-service", () => ({ getSiteDetails }));
vi.mock("@/utils/session-teardown", () => ({ replayPostSignOutNotice: vi.fn() }));

const mountApp = () => mount(App, {
    global: {
        stubs: {
            RouterView: true,
            AiRouteProgress: true,
            AiSnackbar: true
        }
    }
});

const user = {
    username: "u",
    userId: "id",
    attributes: {
        sub: "id",
        email: "u@example.com"
    },
    permissions: []
};

describe("App hub polling (FLIP#702)", () => {
    // swrv dedupes by key in a module-level cache, so each test ages it past
    // dedupingInterval (5 s) or the next test's first fetch is skipped.
    beforeAll(() => vi.useFakeTimers());
    afterAll(() => vi.useRealTimers());

    beforeEach(() => {
        setActivePinia(createPinia());
        getHealth.mockReset().mockResolvedValue([]);
        getTrustStatuses.mockReset().mockResolvedValue([]);
        getSiteDetails.mockReset().mockResolvedValue({ banner: null });
    });

    afterEach(() => {
        vi.unstubAllEnvs();
        vi.advanceTimersByTime(60_000);
    });

    it("calls no authenticated endpoint while signed out", async () => {
        const wrapper = mountApp();
        await flushPromises();

        expect(getHealth).not.toHaveBeenCalled();
        expect(getTrustStatuses).not.toHaveBeenCalled();
        expect(getSiteDetails).not.toHaveBeenCalled();
        wrapper.unmount();
    });

    it("fetches once a user is signed in", async () => {
        const wrapper = mountApp();
        await flushPromises();
        expect(getTrustStatuses).not.toHaveBeenCalled();

        useAuthStore().user = user;
        await flushPromises();

        expect(getHealth).toHaveBeenCalledTimes(1);
        expect(getTrustStatuses).toHaveBeenCalledTimes(1);
        expect(getSiteDetails).toHaveBeenCalledTimes(1);
        wrapper.unmount();
    });

    it("stops polling once the user is gone", async () => {
        const wrapper = mountApp();
        useAuthStore().user = user;
        await flushPromises();
        expect(getHealth).toHaveBeenCalledTimes(1);

        useAuthStore().user = null;
        await flushPromises();
        await vi.advanceTimersByTimeAsync(60_000);

        expect(getHealth).toHaveBeenCalledTimes(1);
        expect(getTrustStatuses).toHaveBeenCalledTimes(1);
        expect(getSiteDetails).toHaveBeenCalledTimes(1);
        wrapper.unmount();
    });

    it("keeps the last trust list in the store when a poll fails", async () => {
        const trusts = [{
            id: "t1",
            name: "Trust_1"
        }];
        getTrustStatuses.mockResolvedValueOnce(trusts).mockRejectedValue(new Error("Request failed with status code 500"));
        const wrapper = mountApp();
        useAuthStore().user = user;
        await flushPromises();
        expect(useTrustStore().trusts).toEqual(trusts);

        await vi.advanceTimersByTimeAsync(5_000);

        expect(getTrustStatuses).toHaveBeenCalledTimes(2);
        expect(useTrustStore().trusts).toEqual(trusts);
        wrapper.unmount();
    });

    it("keeps polling the trust list through failures, and takes the next list that arrives", async () => {
        const later = [{
            id: "t1",
            name: "Trust_1"
        }, {
            id: "t2",
            name: "Trust_2"
        }];
        getTrustStatuses.mockResolvedValueOnce([{
            id: "t1",
            name: "Trust_1"
        }])
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockResolvedValue(later);
        const wrapper = mountApp();
        useAuthStore().user = user;
        await flushPromises();

        await vi.advanceTimersByTimeAsync(120_000);

        expect(useTrustStore().trusts).toEqual(later);
        wrapper.unmount();
    });

    it("keeps the last trust health in the store when a poll fails", async () => {
        const health = [{
            trustId: "t1",
            trustName: "Trust_1",
            online: true
        }];
        getHealth.mockResolvedValueOnce(health).mockRejectedValue(new Error("Request failed with status code 500"));
        const wrapper = mountApp();
        useAuthStore().user = user;
        await flushPromises();
        expect(useHealthcheckStore().trustHealth).toEqual(health);

        await vi.advanceTimersByTimeAsync(5_000);

        expect(getHealth).toHaveBeenCalledTimes(2);
        expect(useHealthcheckStore().trustHealth).toEqual(health);
        wrapper.unmount();
    });

    it("keeps polling trust health through failures, and takes the next status that arrives", async () => {
        const later = [{
            trustId: "t1",
            trustName: "Trust_1",
            online: false
        }, {
            trustId: "t2",
            trustName: "Trust_2",
            online: true
        }];
        getHealth.mockResolvedValueOnce([{
            trustId: "t1",
            trustName: "Trust_1",
            online: true
        }])
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockRejectedValueOnce(new Error("Request failed with status code 502"))
            .mockResolvedValue(later);
        const wrapper = mountApp();
        useAuthStore().user = user;
        await flushPromises();

        await vi.advanceTimersByTimeAsync(120_000);

        expect(useHealthcheckStore().trustHealth).toEqual(later);
        wrapper.unmount();
    });
});

describe("App root", () => {
    beforeEach(() => setActivePinia(createPinia()));
    afterEach(() => vi.unstubAllEnvs());

    it("sizes the page to the dynamic viewport (dvh) with a 100vh fallback for browsers without dvh", () => {
        const root = mountApp().find(".h-screen");

        expect(root.classes()).toEqual(expect.arrayContaining(["supports-[height:100dvh]:h-dvh", "flex", "flex-col"]));
    });

    it("shows the demo banner above the page only on a demo build", () => {
        expect(mountApp().find("[data-test='demo-banner']").exists()).toBe(false);

        vi.stubEnv("VITE_DEMO", "true");
        const banner = mountApp().find("[data-test='demo-banner']");

        expect(banner.exists()).toBe(true);
        expect(banner.classes()).toContain("shrink-0");
    });
});
