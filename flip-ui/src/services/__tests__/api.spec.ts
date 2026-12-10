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

import { flushPromises } from "@vue/test-utils";
import axios from "axios";
import { createPinia, setActivePinia } from "pinia";

import { makeMockAuthProvider, resetMockAuthProvider } from "@/auth/__tests__/mock-provider";
import { _http } from "@/services/api";
import { useAuthStore } from "@/store/auth";
import { LOGIN_PATH, POST_SIGNOUT_NOTICE_KEY } from "@/utils/session-teardown";
import { Snackbar } from "@/utils/snackbar";

// The bearer token comes from the identity provider behind the `@/auth`
// seam; how each backend caches / refreshes it is that provider's own spec.
const authProvider = makeMockAuthProvider();
vi.mock("@/auth", () => ({ getAuthProvider: () => authProvider }));

vi.mock("@/router", () => ({
    default: {
        push: vi.fn(),
        currentRoute: { value: { fullPath: "/" } }
    },
    routeChange: { gotoLogin: vi.fn() }
}));

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        show: vi.fn(),
        error: vi.fn(),
        success: vi.fn(),
        warning: vi.fn()
    }
}));

// The 401 path ends the session through the real store signOut, which discards
// the page (utils/session-teardown.ts), so its "Not Authorised" notice is queued
// in sessionStorage for the reload rather than shown into a page that is about
// to be unloaded. The test DOM cannot load a page: location is stubbed, and each
// navigation is recorded with the notice stashed at that moment.
const NOT_AUTHORISED = {
    type: "info",
    title: "Not Authorised",
    text: "You have been signed out. Please log back in."
};
const navigations: { path: string; notice: unknown }[] = [];
const assign = vi.fn((path: string) => {
    navigations.push({
        path,
        notice: JSON.parse(sessionStorage.getItem(POST_SIGNOUT_NOTICE_KEY) ?? "null")
    });
});
const onPage = (pathname: string) => vi.stubGlobal("location", {
    pathname,
    assign
});

/**
 * Axios interceptor registry — populated by `axios.create` via a spy so
 * tests can invoke the real request/response handlers without issuing
 * HTTP calls.
 */
type RequestFn = (config: Record<string, unknown>) => Promise<Record<string, unknown>>;
type RequestErrFn = (err: unknown) => unknown;
type ResponseFn = (response: unknown) => unknown;
type ResponseErrFn = (err: unknown) => unknown;

const interceptors: {
    requestOnFulfilled?: RequestFn;
    requestOnRejected?: RequestErrFn;
    responseOnFulfilled?: ResponseFn;
    responseOnRejected?: ResponseErrFn;
} = {};

const fakeAxiosInstance = {
    interceptors: {
        request: {
            use: vi.fn((fulfilled: RequestFn, rejected: RequestErrFn) => {
                interceptors.requestOnFulfilled = fulfilled;
                interceptors.requestOnRejected = rejected;
            })
        },
        response: {
            use: vi.fn((fulfilled: ResponseFn, rejected: ResponseErrFn) => {
                interceptors.responseOnFulfilled = fulfilled;
                interceptors.responseOnRejected = rejected;
            })
        }
    },
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn()
};

vi.mock("axios", () => ({ default: { create: vi.fn(() => fakeAxiosInstance) } }));

describe("api.ts Http client", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        resetMockAuthProvider(authProvider);
        vi.mocked(Snackbar.show).mockReset();
        navigations.length = 0;
        sessionStorage.clear();
        onPage("/projects");
        fakeAxiosInstance.get.mockReset();
        fakeAxiosInstance.post.mockReset();
        fakeAxiosInstance.put.mockReset();
        fakeAxiosInstance.patch.mockReset();
        fakeAxiosInstance.delete.mockReset();
        fakeAxiosInstance.interceptors.request.use.mockClear();
        fakeAxiosInstance.interceptors.response.use.mockClear();
        // Reset the singleton's cached axios instance so each test starts
        // fresh and re-registers interceptors.
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        (_http as any).instance = null;
        interceptors.requestOnFulfilled = undefined;
        interceptors.requestOnRejected = undefined;
        interceptors.responseOnFulfilled = undefined;
        interceptors.responseOnRejected = undefined;
    });

    afterEach(() => {
        vi.unstubAllGlobals();
    });

    function primeHttp(): void {
        // Trigger init by calling any method — we stub to resolve immediately.
        fakeAxiosInstance.get.mockResolvedValue({ data: {} });
        _http.get("/ping");
    }

    describe("request interceptor", () => {
        it("attaches the Bearer token the provider hands out", async () => {
            authProvider.getAccessToken.mockResolvedValue("token-abc");
            primeHttp();

            const cfg = { headers: {} } as Record<string, unknown>;
            const out = await interceptors.requestOnFulfilled!(cfg);

            expect(authProvider.getAccessToken).toHaveBeenCalledTimes(1);
            expect((out.headers as Record<string, string>).Authorization).toBe(
                "Bearer token-abc"
            );
        });

        it("skips injection when Authorization is already explicitly set", async () => {
            primeHttp();

            const cfg = { headers: { Authorization: "" } };
            const out = await interceptors.requestOnFulfilled!(cfg);

            expect(authProvider.getAccessToken).not.toHaveBeenCalled();
            expect((out.headers as Record<string, string>).Authorization).toBe("");
        });

        it("returns the config unchanged when the provider has no token", async () => {
            // The request goes out unauthenticated and the 401 handler
            // below owns what happens next; the provider has already
            // logged why (see its own spec).
            authProvider.getAccessToken.mockResolvedValue(null);
            primeHttp();

            const cfg = { headers: {} } as Record<string, unknown>;
            const out = await interceptors.requestOnFulfilled!(cfg);

            expect((out.headers as Record<string, string>).Authorization).toBeUndefined();
        });

        it("rejects when request preparation errors", async () => {
            primeHttp();
            const err = new Error("cfg failed");
            await expect(interceptors.requestOnRejected!(err)).rejects.toBe(err);
        });
    });

    describe("response interceptor", () => {
        it("passes successful responses through unchanged", () => {
            primeHttp();
            const response = {
                status: 200,
                data: { ok: true }
            };

            expect(interceptors.responseOnFulfilled!(response)).toBe(response);
        });

        it("rejects non-401 errors without touching auth store", async () => {
            primeHttp();
            const err = { response: { status: 500 } };

            await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
            await flushPromises();
            expect(authProvider.signOut).not.toHaveBeenCalled();
            expect(navigations).toEqual([]);
            expect(sessionStorage.getItem(POST_SIGNOUT_NOTICE_KEY)).toBeNull();
        });

        it("rejects 401s on NO_FORCED_SIGNOUT paths without signing out", async () => {
            primeHttp();
            onPage("/auth/mfa-verify");
            const err = { response: { status: 401 } };

            await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
            await flushPromises();
            expect(authProvider.signOut).not.toHaveBeenCalled();
            expect(navigations).toEqual([]);
            expect(sessionStorage.getItem(POST_SIGNOUT_NOTICE_KEY)).toBeNull();
        });

        it("signs out to the login page with a 'Not Authorised' notice queued on 401s from protected routes", async () => {
            primeHttp();
            const err = { response: { status: 401 } };

            await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
            await flushPromises();

            expect(authProvider.signOut).toHaveBeenCalledTimes(1);
            // The notice is already queued when the page is discarded, so the
            // login page can replay it.
            expect(navigations).toEqual([{
                path: LOGIN_PATH,
                notice: NOT_AUTHORISED
            }]);
            // Nothing is shown into the page: it is about to be discarded.
            expect(Snackbar.show).not.toHaveBeenCalled();
            expect(useAuthStore().user).toBeNull();
        });

        it("debounces 'Not Authorised' notices when 401s arrive in a burst", async () => {
            primeHttp();
            const err = { response: { status: 401 } };

            // The interceptor's cooldown is tracked in module-level state
            // that persists across tests. Jump far enough into the future
            // that the prior test's timestamp has fully expired, then keep
            // Date.now() fixed so all three 401s land inside one window.
            const spy = vi.spyOn(Date, "now").mockReturnValue(9_999_999_999_999);
            try {
                await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
                await flushPromises();
                // Taken off the queue, as the login page does on replay: the
                // next two 401s of the burst must not queue it again.
                sessionStorage.removeItem(POST_SIGNOUT_NOTICE_KEY);
                await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
                await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
                await flushPromises();

                expect(authProvider.signOut).toHaveBeenCalledTimes(3);
                expect(navigations.map(({ notice }) => notice)).toEqual([NOT_AUTHORISED, null, null]);
            } finally {
                spy.mockRestore();
            }
        });

        it("handles error objects with no response field", async () => {
            primeHttp();
            const err = { message: "network error" };

            await expect(interceptors.responseOnRejected!(err)).rejects.toBe(err);
            await flushPromises();
            expect(authProvider.signOut).not.toHaveBeenCalled();
            expect(navigations).toEqual([]);
        });
    });

    describe("proxy methods", () => {
        it("forwards get/post/put/patch/delete to the underlying axios instance", async () => {
            fakeAxiosInstance.get.mockResolvedValue({ data: "g" });
            fakeAxiosInstance.post.mockResolvedValue({ data: "p" });
            fakeAxiosInstance.put.mockResolvedValue({ data: "u" });
            fakeAxiosInstance.patch.mockResolvedValue({ data: "pa" });
            fakeAxiosInstance.delete.mockResolvedValue({ data: "d" });

            await _http.get("/a");
            await _http.post("/b", { x: 1 });
            await _http.put("/c", { y: 2 });
            await _http.patch("/e", { z: 3 });
            await _http.delete("/d");

            expect(fakeAxiosInstance.get).toHaveBeenCalledWith("/a", undefined);
            expect(fakeAxiosInstance.post).toHaveBeenCalledWith("/b", { x: 1 }, undefined);
            expect(fakeAxiosInstance.put).toHaveBeenCalledWith("/c", { y: 2 }, undefined);
            expect(fakeAxiosInstance.patch).toHaveBeenCalledWith("/e", { z: 3 }, undefined);
            expect(fakeAxiosInstance.delete).toHaveBeenCalledWith("/d", undefined);
        });

        it("reuses the same axios instance across calls", async () => {
            fakeAxiosInstance.get.mockResolvedValue({ data: "ok" });

            await _http.get("/a");
            await _http.get("/b");

            expect(vi.mocked(axios.create)).toHaveBeenCalledTimes(1);
        });
    });
});
