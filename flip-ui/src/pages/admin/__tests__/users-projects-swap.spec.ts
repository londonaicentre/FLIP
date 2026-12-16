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

// Runs the page against the real swrv (users.spec.ts mocks it): swrv keeps the previous key's
// data until the new key's request succeeds, and only the real one shows it.
import { createTestingPinia } from "@pinia/testing";
import { flushPromises, mount, VueWrapper } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import { IUser, IUserProject } from "@/services/user-service";

import UsersPage from "../users.vue";

const mockGetUserProjects = vi.hoisted(() => vi.fn());

vi.mock("@/services/user-service", () => ({
    getUsers: vi.fn(async () => ({
        data: USERS,
        totalPages: 1,
        page: 1,
        pageSize: 20,
        totalRecords: USERS.length
    })),
    getUserProjects: (url: string) => mockGetUserProjects(url)
}));
vi.mock("@/services/role-service", () => ({ getRoles: vi.fn(async () => ({ roles: [] })) }));
vi.mock("@/services/trust-service", () => ({ getTrustStatuses: vi.fn(async () => []) }));
vi.mock("@/utils/route-validator", () => ({ canAccessRoute: vi.fn(async () => true) }));
vi.mock("@/router", () => ({
    routeChange: { viewProjects: vi.fn() },
    default: { push: vi.fn() }
}));

// Each test selects its own pair of users, so swrv's module-wide cache never carries a list between tests.
const USERS: IUser[] = ["a1", "b1", "a2", "b2", "a3", "b3"].map((id) => ({
    id,
    email: `${id}@example.com`,
    name: id,
    organisation: "Org",
    roles: [],
    isDisabled: false
}));

const project = (id: string): IUserProject => ({
    id,
    name: id,
    status: "APPROVED" as IUserProject["status"],
    isOwner: true,
    hasTrustImaging: false
});

const stubs = {
    AiPagination: true,
    AiSearch: true,
    RegisterUserModal: true,
    EditUserDrawer: {
        name: "EditUserDrawer",
        props: ["user", "projects"],
        template: "<div />"
    },
    UserProjects: {
        name: "UserProjects",
        props: ["projects"],
        template: "<div />"
    }
};

function mountPage() {
    return mount(UsersPage, {
        global: {
            plugins: [createTestingPinia({ createSpy: vi.fn })],
            stubs
        }
    });
}

async function select(wrapper: VueWrapper, id: string) {
    const row = wrapper.findAll("[data-test='user']").find((r) => r.find("span.font-semibold").text() === id);
    await row!.trigger("click");
    await flushPromises();
}

// What the pane and the drawer are given, as project ids.
function shown(wrapper: VueWrapper) {
    const ids = (projects?: IUserProject[]) => projects?.map((p) => p.id);

    return {
        pane: ids(wrapper.findComponent({ name: "UserProjects" }).props("projects")),
        drawer: ids(wrapper.findComponent({ name: "EditUserDrawer" }).props("projects")),
        count: wrapper.find("[data-test='user-project-count']").exists()
            ? wrapper.find("[data-test='user-project-count']").text()
            : undefined
    };
}

function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });

    return {
        promise,
        resolve,
        reject
    };
}

describe("admin/users: the selected user's projects", () => {
    it("shows none of the previous user's projects while the next user's load", async () => {
        const second = deferred<IUserProject[]>();
        mockGetUserProjects.mockImplementation((url: string) =>
            url.includes("/a1/") ? Promise.resolve([project("pa")]) : second.promise);
        const wrapper = mountPage();
        await flushPromises();

        await select(wrapper, "a1");
        expect(shown(wrapper)).toEqual({
            pane: ["pa"],
            drawer: ["pa"],
            count: "1"
        });

        await select(wrapper, "b1");
        expect(shown(wrapper)).toEqual({
            pane: undefined,
            drawer: undefined,
            count: undefined
        });

        second.resolve([project("pb1"), project("pb2")]);
        await flushPromises();
        expect(shown(wrapper)).toEqual({
            pane: ["pb1", "pb2"],
            drawer: ["pb1", "pb2"],
            count: "2"
        });
    });

    it("shows none of the previous user's projects when the next user's request fails", async () => {
        mockGetUserProjects.mockImplementation((url: string) =>
            url.includes("/a2/") ? Promise.resolve([project("pa")]) : Promise.reject(new Error("503")));
        const wrapper = mountPage();
        await flushPromises();

        await select(wrapper, "a2");
        await select(wrapper, "b2");

        expect(shown(wrapper)).toEqual({
            pane: undefined,
            drawer: undefined,
            count: undefined
        });
    });

    it("shows a user's cached projects at once on returning to them", async () => {
        mockGetUserProjects.mockImplementation((url: string) =>
            Promise.resolve([project(url.includes("/a3/") ? "pa" : "pb")]));
        const wrapper = mountPage();
        await flushPromises();
        await select(wrapper, "a3");
        await select(wrapper, "b3");
        mockGetUserProjects.mockImplementation(() => new Promise(() => {}));

        await select(wrapper, "a3");

        expect(shown(wrapper)).toEqual({
            pane: ["pa"],
            drawer: ["pa"],
            count: "1"
        });
    });
});
