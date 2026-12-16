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
import { computed, nextTick, ref } from "vue";

import { makeMockAuthProvider, resetMockAuthProvider } from "@/auth/__tests__/mock-provider";
import { IUser, IUserProject } from "@/services/user-service";

import UsersPage from "../users.vue";

// Store actions run for real here (stubActions: false), so the identity
// provider behind the store's `capabilities` is a bag of spies swapped per test.
const authProvider = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/auth", () => ({ getAuthProvider: () => authProvider.current }));
const cognitoLike = makeMockAuthProvider();

interface IUserPage {
    data: IUser[];
    totalPages: number;
    page: number;
    pageSize: number;
    totalRecords: number;
}

interface IRolesPage {
    roles: { id: string; rolename: string; roledescription: string }[];
}

const userPage = ref<IUserPage | undefined>(undefined);
const rolesPage = ref<IRolesPage | undefined>(undefined);
const trustsPage = ref<{ id: string; name: string; code: string | null }[] | undefined>(undefined);
const userProjects = ref<IUserProject[] | undefined>(undefined);
const mutateUsers = vi.fn();
const mutateProjects = vi.fn();

vi.mock("swrv", () => ({
    default: (keyFn: () => string | undefined) => {
        const key = typeof keyFn === "function" ? keyFn() : keyFn;
        // The page requests /users…, /roles, /trust and the selected user's projects. Route by
        // key; the projects key is empty at setup, when no user is selected yet.
        if (!key) {
            // The page keeps each list with the key it was fetched for; pair userProjects with the live key.
            return {
                data: computed(() => userProjects.value && {
                    url: keyFn(),
                    projects: userProjects.value
                }),
                mutate: mutateProjects,
                error: ref(null)
            };
        }
        if (key === "/trust") {
            return {
                data: trustsPage,
                mutate: vi.fn(),
                error: ref(null)
            };
        }
        if (key.startsWith("/users")) {
            return {
                data: userPage,
                mutate: mutateUsers,
                error: ref(null)
            };
        }

        return {
            data: rolesPage,
            mutate: vi.fn(),
            error: ref(null)
        };
    }
}));

const mockRouteChangeViewProjects = vi.fn();

vi.mock("@/router", () => ({
    routeChange: { viewProjects: (...args: unknown[]) => mockRouteChangeViewProjects(...args) },
    default: { push: vi.fn() }
}));

const stubs = {
    AiButton: {
        inheritAttrs: false,
        // `tooltip` is surfaced as a data attribute so a test can read it off the DOM.
        template: "<button v-bind=\"$attrs\" :disabled='disabled' :data-tooltip='tooltip || undefined' "
            + "@click=\"$emit('click', $event)\"><slot /></button>",
        props: ["disabled", "tooltip"]
    },
    AiSkeleton: { template: "<div data-test='skeleton' />" },
    AiPagination: { template: "<div />" },
    AiSearch: {
        props: ["modelValue"],
        emits: ["update:modelValue"],
        template: "<input data-test='user-search' :value='modelValue' @input='$emit(\"update:modelValue\", $event.target.value)' />"
    },
    EditUserDrawer: {
        name: "EditUserDrawer",
        props: ["show", "user", "roles", "trusts", "projects"],
        emits: ["close", "saved", "changed", "deleted"],
        template: "<div data-test='edit-user-drawer' />"
    },
    UserProjects: {
        name: "UserProjects",
        props: ["projects", "pageSize", "removable"],
        template: "<div data-test='user-projects' />"
    },
    RegisterUserModal: {
        name: "RegisterUserModal",
        props: ["dialog", "trusts"],
        emits: ["close-modal", "on-success"],
        template: "<div data-test='register-user-modal' :data-dialog='dialog' />"
    },
    RoleBadge: {
        props: ["roleName", "suffix", "dense"],
        template: "<span data-test='role-badge'>{{ roleName }}{{ suffix ? ' · ' + suffix : '' }}</span>"
    },
    UserAvatar: {
        props: ["roleName"],
        template: "<div data-test='user-avatar' :data-role='roleName' />"
    }
};

const USERS: IUser[] = [
    {
        id: "u1",
        email: "alice@example.com",
        name: "Alice",
        organisation: "Org A",
        roles: [{
            id: "r-admin",
            rolename: "Admin",
            roledescription: "Admin role"
        }],
        isDisabled: false
    },
    {
        id: "u2",
        email: "bob@example.com",
        name: "Bob",
        organisation: "Org B",
        roles: [{
            id: "r-data",
            rolename: "Data Scientist",
            roledescription: "Researcher"
        }],
        isDisabled: true
    }
];

const ROLES = [
    {
        id: "r-admin",
        rolename: "Admin",
        roledescription: "Admin role"
    },
    {
        id: "r-data",
        rolename: "Data Scientist",
        roledescription: "Researcher"
    }
];

interface IMountOptions {
    users?: IUser[];
    roles?: typeof ROLES;
    totalRecords?: number;
    permissions?: string[];
}

function mountPage(options: IMountOptions = {}) {
    const { users = USERS, roles = ROLES, totalRecords = users.length, permissions = ["CanManageUsers"] } = options;
    userPage.value = {
        data: users,
        totalPages: 1,
        page: 1,
        pageSize: 20,
        totalRecords
    };
    rolesPage.value = { roles };

    return mount(UsersPage, {
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: { auth: { user: { permissions } } }
            })],
            stubs
        }
    });
}

beforeEach(() => {
    resetMockAuthProvider(cognitoLike);
    authProvider.current = cognitoLike;
    userPage.value = undefined;
    rolesPage.value = undefined;
    trustsPage.value = [
        {
            id: "trust-a",
            name: "Decision Trust A",
            code: "DTA"
        },
        {
            id: "trust-b",
            name: "Decision Trust B",
            code: "DTB"
        }
    ];
    userProjects.value = undefined;
    mutateUsers.mockReset();
    mutateProjects.mockReset();
    mockRouteChangeViewProjects.mockReset();
});

afterEach(() => {
    vi.clearAllMocks();
});

describe("admin/users", () => {
    describe("route guard", () => {
        it("sends a user without CanManageUsers to Projects", async () => {
            mountPage({ permissions: [] });
            await flushPromises();

            expect(mockRouteChangeViewProjects).toHaveBeenCalledTimes(1);
        });

        it("keeps a user with CanManageUsers on the page", async () => {
            mountPage();
            await flushPromises();

            expect(mockRouteChangeViewProjects).not.toHaveBeenCalled();
        });
    });

    it("renders a row per user once data lands", async () => {
        const wrapper = mountPage();
        await nextTick();
        expect(wrapper.findAll("[data-test='user']")).toHaveLength(2);
    });

    it("gives each row an avatar and a badge for the user's role", async () => {
        const wrapper = mountPage();
        await nextTick();

        const rows = wrapper.findAll("[data-test='user']");
        expect(rows.map(r => r.find("[data-test='user-avatar']").attributes("data-role"))).toEqual(["Admin", "Data Scientist"]);
        expect(rows.map(r => r.find("[data-test='role-badge']").text())).toEqual(["Admin", "Data Scientist"]);
    });

    it("selecting a user shows them, with an Edit User button", async () => {
        const wrapper = mountPage();
        await nextTick();
        // Empty-state placeholder is gone after click.
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        expect(wrapper.find("[data-test='selected-user-email']").text()).toBe("alice@example.com");
        expect(wrapper.find("[data-test='edit-user-btn']").exists()).toBe(true);
    });

    it("filters the user list by search query (case-insensitive substring)", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.find("[data-test='user-search']").setValue("bob");
        expect(wrapper.findAll("[data-test='user']")).toHaveLength(1);
        expect(wrapper.text()).toContain("Bob");
    });

    it.each([
        ["email", "bob@example"],
        ["organisation", "org b"],
        ["role", "data scientist"]
    ])("search also matches the %s", async (_field, query) => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.find("[data-test='user-search']").setValue(query);

        const rows = wrapper.findAll("[data-test='user']");
        expect(rows).toHaveLength(1);
        expect(rows[0].text()).toContain("Bob");
    });

    it("says so when no user matches the search", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.find("[data-test='user-search']").setValue("no-such-user");

        expect(wrapper.findAll("[data-test='user']")).toHaveLength(0);
        expect(wrapper.text()).toContain("No users match your search.");
    });

    it("countSummary changes shape between paginated, searched, and empty pages", async () => {
        const wrapper = mountPage({ totalRecords: 42 });
        await nextTick();
        expect(wrapper.find("[data-test='user-count']").text()).toBe("1–2 of 42");

        await wrapper.find("[data-test='user-search']").setValue("alice");
        await nextTick();
        expect(wrapper.find("[data-test='user-count']").text()).toBe("1 of 2 on this page match");

        // Empty page → "0 of <total>".
        await wrapper.find("[data-test='user-search']").setValue("");
        userPage.value = {
            data: [],
            totalPages: 1,
            page: 1,
            pageSize: 20,
            totalRecords: 42
        };
        await nextTick();
        expect(wrapper.find("[data-test='user-count']").text()).toBe("0 of 42");
    });

    it("counts from the rows on hand when the page carries no paging totals", async () => {
        const wrapper = mountPage();
        userPage.value = { data: USERS } as IUserPage;
        await nextTick();

        expect(wrapper.find("[data-test='user-count']").text()).toBe("1–2 of 2");
    });

    describe("read-only view", () => {
        const PROJECTS: IUserProject[] = [
            {
                id: "p1",
                name: "Spleen",
                status: "APPROVED",
                isOwner: true,
                hasTrustImaging: true
            },
            {
                id: "p2",
                name: "Liver",
                status: "UNSTAGED",
                isOwner: false,
                hasTrustImaging: false
            }
        ];
        const drawer = (wrapper: ReturnType<typeof mountPage>) => wrapper.findComponent({ name: "EditUserDrawer" });

        it("shows the role and its description, with no field to type in", async () => {
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            const role = wrapper.find("[data-test='selected-user-role']");
            expect(role.find("[data-test='role-badge']").text()).toBe("Admin");
            expect(role.text()).toContain("Admin role");
            expect(wrapper.find("[data-test='user-detail-pane']").findAll("input, select")).toHaveLength(0);
        });

        it("says so when the user has no role", async () => {
            const wrapper = mountPage({
                users: [{
                    ...USERS[0],
                    roles: []
                }]
            });
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            expect(wrapper.find("[data-test='selected-user-role']").exists()).toBe(false);
            expect(wrapper.find("[data-test='user-detail-pane']").text()).toContain("This user has no role.");
        });

        it("counts the user's projects and the ones they own, and pages the list six at a time", async () => {
            userProjects.value = PROJECTS;
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            expect(wrapper.find("[data-test='user-project-count']").text()).toBe("2");
            expect(wrapper.find("[data-test='user-owned-project-count']").text()).toBe("Owner of 1");
            const list = wrapper.findComponent({ name: "UserProjects" });
            expect(list.props("projects")).toEqual(PROJECTS);
            expect(list.props("pageSize")).toBe(6);
            expect(list.props("removable")).toBeFalsy();
        });

        it("shows no counts until the projects load, and no owner count for a user in none", async () => {
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            expect(wrapper.find("[data-test='user-project-count']").exists()).toBe(false);

            userProjects.value = [];
            await nextTick();
            expect(wrapper.find("[data-test='user-project-count']").text()).toBe("0");
            expect(wrapper.find("[data-test='user-owned-project-count']").exists()).toBe(false);
        });

        it("opens the drawer on Edit User with the user, roles, trusts and projects, and closes it again", async () => {
            userProjects.value = PROJECTS;
            const wrapper = mountPage();
            await nextTick();
            expect(drawer(wrapper).exists()).toBe(false);
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            expect(drawer(wrapper).props("show")).toBe(false);

            await wrapper.find("[data-test='edit-user-btn']").trigger("click");

            expect(drawer(wrapper).props()).toMatchObject({
                show: true,
                user: expect.objectContaining({ id: "u1" }),
                roles: ROLES,
                trusts: trustsPage.value,
                projects: PROJECTS
            });

            await drawer(wrapper).vm.$emit("close");
            expect(drawer(wrapper).props("show")).toBe(false);
        });

        it("hands the drawer empty lists until roles and trusts load", async () => {
            trustsPage.value = undefined;
            const wrapper = mountPage();
            rolesPage.value = undefined;
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            expect(drawer(wrapper).props("roles")).toEqual([]);
            expect(drawer(wrapper).props("trusts")).toEqual([]);
        });

        it.each(["saved", "changed"])("reloads the users and the projects when the drawer reports %s", async (event) => {
            mutateUsers.mockImplementation(() => {
                userPage.value = {
                    ...userPage.value!,
                    data: [
                        {
                            ...USERS[0],
                            name: "Alice Renamed"
                        },
                        USERS[1]
                    ]
                };
            });
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            await drawer(wrapper).vm.$emit(event);
            await flushPromises();

            expect(mutateUsers).toHaveBeenCalled();
            expect(mutateProjects).toHaveBeenCalled();
            expect(wrapper.find("[data-test='selected-user-name']").text()).toBe("Alice Renamed");
        });

        it("closes the drawer and the view when a reload shows the account is gone", async () => {
            mutateUsers.mockImplementation(() => {
                userPage.value = {
                    ...userPage.value!,
                    data: [USERS[1]]
                };
            });
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            await wrapper.find("[data-test='edit-user-btn']").trigger("click");

            await drawer(wrapper).vm.$emit("changed");
            await flushPromises();

            expect(drawer(wrapper).exists()).toBe(false);
            expect(wrapper.find("[data-test='edit-user-btn']").exists()).toBe(false);
        });

        it("clears the selection and reloads the list when the drawer reports the user deleted", async () => {
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[1].trigger("click");

            await drawer(wrapper).vm.$emit("deleted");
            await flushPromises();

            expect(mutateUsers).toHaveBeenCalled();
            expect(drawer(wrapper).exists()).toBe(false);
            expect(wrapper.find("[data-test='user-detail-pane']").text()).toContain("Select a user");
        });
    });

    it("darkens the selected row's organisation so it keeps AA contrast on the purple highlight", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[1].trigger("click");

        const orgs = wrapper.findAll("[data-test='user-organisation']");
        expect(orgs[1].classes()).toContain("text-gray-600");
        expect(orgs[0].classes()).toContain("text-gray-500");
    });

    it("register-user button opens RegisterUserModal", async () => {
        const wrapper = mountPage();
        await nextTick();
        const modal = wrapper.findComponent({ name: "RegisterUserModal" });
        expect(modal.props("dialog")).toBe(false);
        await wrapper.find("[data-test='register-user-btn']").trigger("click");
        expect(modal.props("dialog")).toBe(true);
    });

    it("hands RegisterUserModal an empty trust list until the trusts load", async () => {
        trustsPage.value = undefined;
        const wrapper = mountPage();
        await nextTick();

        expect(wrapper.findComponent({ name: "RegisterUserModal" }).props("trusts")).toEqual([]);
    });

    it("RegisterUserModal on-success mutates the user list", async () => {
        mutateUsers.mockResolvedValue(undefined);
        const wrapper = mountPage();
        await nextTick();
        const modal = wrapper.findComponent({ name: "RegisterUserModal" });
        await modal.vm.$emit("on-success");
        await flushPromises();
        expect(mutateUsers).toHaveBeenCalled();
    });
});

describe("shared-squash layout and icon collapse", () => {
    // On lg+ the rail sits beside the detail at 384px, shrinking down to a
    // 240px floor when squashed; below lg it goes full-width because only one
    // pane renders at a time (see the mobile drill-in describe).
    it("lets the user-list rail shrink with the viewport down to a fixed floor", async () => {
        const wrapper = mountPage();
        await nextTick();

        const rail = wrapper.find("[data-test='user-list-rail']");
        expect(rail.exists()).toBe(true);
        expect(rail.classes()).toContain("w-full");
        expect(rail.classes()).toContain("lg:w-96");
        expect(rail.classes()).toContain("shrink");
        expect(rail.classes()).toContain("min-w-[15rem]");
        expect(rail.classes()).toContain("lg:border-r");
        expect(rail.classes()).not.toContain("border-r");
        expect(rail.classes()).not.toContain("flex-shrink-0");
    });

    it("labels the Edit User button with a pencil icon, collapsing the label below lg", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const btn = wrapper.find("[data-test='edit-user-btn']");
        expect(btn.attributes("aria-label")).toBe("Edit User");
        expect(btn.find("svg").exists()).toBe(true);
        expect(btn.find("span.hidden.lg\\:inline").text()).toBe("Edit User");
    });

    it("collapses the Register User label below lg with an aria-label", async () => {
        const wrapper = mountPage();
        await nextTick();

        const btn = wrapper.find("[data-test='register-user-btn']");
        expect(btn.attributes("aria-label")).toBe("Register User");
        expect(btn.find("svg").exists()).toBe(true);
        const label = btn.find("span.hidden.lg\\:inline");
        expect(label.exists()).toBe(true);
        expect(label.text()).toBe("Register User");
    });
});

describe("mobile drill-in (below lg)", () => {
    // Below lg only one pane shows at a time: the full-width list, or — after
    // tapping a row — the full-screen detail with a back header and a sticky
    // Save bar. Visibility is class-driven (hidden/lg:flex) so at lg+ both
    // panes always render side-by-side exactly as before.
    it("shows the list and hides the detail pane before drilling in", async () => {
        const wrapper = mountPage();
        await nextTick();

        const rail = wrapper.find("[data-test='user-list-rail']");
        const detail = wrapper.find("[data-test='user-detail-pane']");
        expect(rail.classes()).toContain("flex");
        expect(rail.classes()).not.toContain("hidden");
        expect(detail.classes()).toContain("hidden");
        expect(detail.classes()).toContain("lg:flex");
    });

    it("drills into the detail pane when a row is tapped", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const rail = wrapper.find("[data-test='user-list-rail']");
        const detail = wrapper.find("[data-test='user-detail-pane']");
        expect(rail.classes()).toContain("hidden");
        expect(rail.classes()).toContain("lg:flex");
        expect(detail.classes()).toContain("flex");
        expect(detail.classes()).not.toContain("hidden");
    });

    it("returns to the list on back while keeping the selection for desktop", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const backHeader = wrapper.find("[data-test='detail-back-header']");
        expect(backHeader.classes()).toContain("lg:hidden");
        const back = wrapper.find("[data-test='back-to-users-btn']");
        expect(back.attributes("aria-label")).toBe("Back to user list");
        await back.trigger("click");

        const rail = wrapper.find("[data-test='user-list-rail']");
        expect(rail.classes()).toContain("flex");
        expect(rail.classes()).not.toContain("hidden");
        // Selection survives back so a resize to desktop still shows the user.
        expect(wrapper.find("[data-test='selected-user-email']").exists()).toBe(true);
    });

    it("stacks the status pill on mobile and keeps the desktop one for lg", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const mobilePill = wrapper.find("[data-test='user-status-mobile']");
        expect(mobilePill.exists()).toBe(true);
        expect(mobilePill.classes()).toContain("lg:hidden");

        const desktopPill = wrapper.find("[data-test='user-status']");
        expect(desktopPill.classes()).toContain("hidden");
        expect(desktopPill.classes()).toContain("lg:inline-flex");
    });


    it("gives list rows a touch-friendly height and a mobile drill-in chevron", async () => {
        const wrapper = mountPage();
        await nextTick();

        const row = wrapper.findAll("[data-test='user']")[0];
        expect(row.classes()).toContain("min-h-[60px]");
        expect(row.find("svg.lg\\:hidden").exists()).toBe(true);
    });
});

describe("de-carded shell", () => {
    // The AiCard chrome (shadow/ring) is gone, but the master–detail keeps the
    // same page margins as the Projects/Models views: a gutter wrapper frames a
    // bordered rounded box that owns the overflow clipping and white canvas.
    it("frames the master–detail in page gutters as a bordered box", async () => {
        const wrapper = mountPage();
        await nextTick();

        const gutter = wrapper.find("[data-test='admin-page-gutter']");
        expect(gutter.exists()).toBe(true);
        for (const cls of ["w-full", "h-full", "p-4", "md:p-8", "pt-3", "md:pt-5"]) {
            expect(gutter.classes()).toContain(cls);
        }

        const shell = wrapper.find("[data-test='users-shell']");
        expect(shell.exists()).toBe(true);
        for (const cls of ["flex", "w-full", "h-full", "overflow-hidden", "bg-white", "dark:bg-dark-canvas",
            "border", "border-gray-200", "rounded-xl", "dark:border-dark-border"]) {
            expect(shell.classes()).toContain(cls);
        }
        for (const cls of ["shadow", "ring-1"]) {
            expect(shell.classes()).not.toContain(cls);
        }
    });

    describe("Trust Admin", () => {
        const TRUST_ADMIN_ROLE = {
            id: "r-trust-admin",
            rolename: "Trust Admin",
            roledescription: "Researcher access, plus approving or declining projects for one trust."
        };
        const ROLES_WITH_TRUST_ADMIN = [...ROLES, TRUST_ADMIN_ROLE];
        const TRUST_ADMIN_USER: IUser = {
            id: "u3",
            email: "carol@example.com",
            name: "Carol",
            organisation: "Trust B",
            roles: [TRUST_ADMIN_ROLE],
            trustAdminOf: {
                id: "trust-b",
                code: "DTB",
                name: "Decision Trust B"
            },
            isDisabled: false
        };

        it("badges a Trust Admin in the list with their trust's code", async () => {
            const wrapper = mountPage({
                users: [TRUST_ADMIN_USER],
                roles: ROLES_WITH_TRUST_ADMIN
            });
            await nextTick();

            expect(wrapper.find("[data-test='user'] [data-test='role-badge']").text()).toBe("Trust Admin · DTB");
        });
    });
});
