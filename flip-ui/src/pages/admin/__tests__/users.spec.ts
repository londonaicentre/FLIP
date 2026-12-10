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
import { nextTick, ref } from "vue";

import { makeMockAuthProvider, NO_CAPABILITIES, resetMockAuthProvider } from "@/auth/__tests__/mock-provider";
import { IUser } from "@/services/user-service";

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
const mutateUsers = vi.fn();

vi.mock("swrv", () => ({
    default: (keyFn: () => string) => {
        const key = typeof keyFn === "function" ? keyFn() : keyFn;
        // The page requests /users…, /roles and /trust. Route by key.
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

const mockUpdateUserProfile = vi.fn();
const mockUpdateUserRoles = vi.fn();
const mockUpdateUserDisabledState = vi.fn();
const mockResetUserMfa = vi.fn();
const mockResetUserPassword = vi.fn();
const mockDeleteUser = vi.fn();

vi.mock("@/services/user-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/user-service")>();

    return {
        ...actual,
        updateUserProfile: (...args: unknown[]) => mockUpdateUserProfile(...args),
        updateUserRoles: (...args: unknown[]) => mockUpdateUserRoles(...args),
        updateUserDisabledState: (...args: unknown[]) => mockUpdateUserDisabledState(...args),
        resetUserMfa: (...args: unknown[]) => mockResetUserMfa(...args),
        resetUserPassword: (...args: unknown[]) => mockResetUserPassword(...args),
        deleteUser: (...args: unknown[]) => mockDeleteUser(...args)
    };
});

const mockSnackbarSuccess = vi.fn();
const mockSnackbarError = vi.fn();

vi.mock("@/utils/snackbar", () => ({
    Snackbar: {
        success: (...args: unknown[]) => mockSnackbarSuccess(...args),
        error: (...args: unknown[]) => mockSnackbarError(...args),
        show: vi.fn(),
        warning: vi.fn()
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
    AiConfirmModal: {
        name: "AiConfirmModal",
        props: ["dialog", "continueAction", "confirmationText", "typingConfirmation"],
        emits: ["close-modal"],
        // Surface the confirmation text so tests can distinguish each instance.
        template: "<div data-test='confirm-modal' :data-dialog='dialog' :data-text='confirmationText'>"
            + "<slot name='confirmation' /></div>"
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

const findConfirmModal = (wrapper: ReturnType<typeof mountPage>, contains: string) =>
    wrapper.findAll("[data-test='confirm-modal']").find(m => m.attributes("data-text")?.includes(contains));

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
    mutateUsers.mockReset();
    mockUpdateUserProfile.mockReset();
    mockUpdateUserRoles.mockReset();
    mockUpdateUserDisabledState.mockReset();
    mockResetUserMfa.mockReset();
    mockResetUserPassword.mockReset();
    mockDeleteUser.mockReset();
    mockSnackbarSuccess.mockReset();
    mockSnackbarError.mockReset();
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

    it("selecting a user reveals the editor pane", async () => {
        const wrapper = mountPage();
        await nextTick();
        // Empty-state placeholder is gone after click.
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        expect(wrapper.find("[data-test='selected-user-name-field']").exists()).toBe(true);
        expect(wrapper.find("[data-test='selected-user-email']").text()).toBe("alice@example.com");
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

    it("editing the name flips the dirty flag and unlocks Save User", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const saveBtn = wrapper.find("[data-test='save-user-btn']");
        expect(saveBtn.attributes("disabled")).toBeDefined();

        await wrapper.find("[data-test='selected-user-name-field']").trigger("input");
        await nextTick();
        expect(saveBtn.attributes("disabled")).toBeUndefined();
    });

    it("saveUser calls updateUserProfile only when the profile is dirty", async () => {
        mockUpdateUserProfile.mockResolvedValue({});
        mockUpdateUserRoles.mockResolvedValue([]);
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='selected-user-name-field']").trigger("input");
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        // The AiButton stub forwards `@click` and the native button bubbles
        // the same event, so the handler may fire more than once — we just
        // care that it fires at all and the right service is called.
        expect(mockUpdateUserProfile).toHaveBeenCalled();
        expect(mockUpdateUserRoles).not.toHaveBeenCalled();
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "User updated" }));
    });

    it("saveUser revalidates the users list so the left rail reflects the edit", async () => {
        mockUpdateUserProfile.mockResolvedValue({});
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='selected-user-name-field']").trigger("input");
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        // Without a revalidation the SWRV cache keeps serving the stale
        // list until the operator manually reloads the page.
        expect(mutateUsers).toHaveBeenCalled();
    });

    it("does not revalidate the users list when saveUser rejects", async () => {
        mockUpdateUserProfile.mockRejectedValue(new Error("nope"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='selected-user-name-field']").trigger("input");
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        expect(mutateUsers).not.toHaveBeenCalled();
    });

    it("editing the organisation marks the profile dirty and saveUser persists the new value", async () => {
        mockUpdateUserProfile.mockResolvedValue({});
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        await wrapper.find("[data-test='selected-user-organisation-field']").setValue("New Org");
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        expect(mockUpdateUserProfile).toHaveBeenCalledWith(
            "u1",
            expect.objectContaining({ organisation: "New Org" })
        );
    });

    it("Reset Password button opens its confirmation dialog", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const resetModal = () => wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("reset this user's password"))!;
        expect(resetModal().props("dialog")).toBe(false);

        await wrapper.find("[data-test='reset-password-btn']").trigger("click");
        expect(resetModal().props("dialog")).toBe(true);
    });

    it("selectRole marks the user dirty and saveUser persists the new role", async () => {
        mockUpdateUserRoles.mockResolvedValue([]);
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        // Alice starts as Admin — pick the Data Scientist card.
        const dataRoleCard = wrapper.find("[data-test='select-data-scientist-role'] input[type='radio']");
        await dataRoleCard.setValue(true);
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        expect(mockUpdateUserRoles).toHaveBeenCalledWith("u1", ["r-data"], null);
        expect(mockUpdateUserProfile).not.toHaveBeenCalled();
        expect(mockSnackbarSuccess).toHaveBeenCalledWith({
            text: "The user has been updated.",
            title: "User updated"
        });
        // A saved record is clean again, so Save locks.
        expect(wrapper.find("[data-test='save-user-btn']").attributes("disabled")).toBeDefined();
    });

    it("surfaces an error snackbar and keeps the edit unsaved when saveUser rejects", async () => {
        mockUpdateUserProfile.mockRejectedValue(new Error("boom"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='selected-user-name-field']").trigger("input");
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        expect(mockSnackbarError).toHaveBeenCalledWith({
            text: "The user could not be updated, please try again.",
            title: "Update failed"
        });
        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
        // The record stays dirty, so the operator can retry.
        expect(wrapper.find("[data-test='save-user-btn']").attributes("disabled")).toBeUndefined();
    });

    it("surfaces an error snackbar and keeps the role change unsaved when updateUserRoles rejects", async () => {
        mockUpdateUserRoles.mockRejectedValue(new Error("API error"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='select-data-scientist-role'] input[type='radio']").setValue(true);
        await wrapper.find("[data-test='save-user-btn']").trigger("click");
        await flushPromises();

        expect(mockUpdateUserRoles).toHaveBeenCalledWith("u1", ["r-data"], null);
        expect(mockSnackbarError).toHaveBeenCalledWith({
            text: "The user could not be updated, please try again.",
            title: "Update failed"
        });
        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
        expect(mutateUsers).not.toHaveBeenCalled();
        expect(wrapper.find("[data-test='save-user-btn']").attributes("disabled")).toBeUndefined();
    });

    it("disable button opens the confirm modal; confirming calls updateUserDisabledState and shows success", async () => {
        mockUpdateUserDisabledState.mockResolvedValue({ disabled: true });
        const wrapper = mountPage();
        await nextTick();
        // Alice (u1) is active, so the Disable button is visible.
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        await wrapper.find("[data-test='disable-user-btn']").trigger("click");

        const modal = findConfirmModal(wrapper, "disable")!;
        expect(modal.attributes("data-dialog")).toBe("true");

        // The continueAction is bound as a prop on the modal — invoke it directly.
        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText") === "Are you sure you want to disable this user?")!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockUpdateUserDisabledState).toHaveBeenCalledWith("u1", { disabled: true });
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "User disabled" }));
    });

    it("enable flow targets the disabled user and shows the enabled snackbar", async () => {
        mockUpdateUserDisabledState.mockResolvedValue({ disabled: false });
        const wrapper = mountPage();
        await nextTick();
        // Bob (u2) is disabled.
        await wrapper.findAll("[data-test='user']")[1].trigger("click");
        await wrapper.find("[data-test='enable-user-btn']").trigger("click");

        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText") === "Are you sure you want to enable this user?")!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockUpdateUserDisabledState).toHaveBeenCalledWith("u2", { disabled: false });
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "User enabled" }));
    });

    it("surfaces an error snackbar when updateUserDisabledState rejects", async () => {
        mockUpdateUserDisabledState.mockRejectedValue(new Error("nope"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");
        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText") === "Are you sure you want to disable this user?")!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "User not updated" }));
    });

    it("darkens the selected row's organisation so it keeps AA contrast on the purple highlight", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[1].trigger("click");

        const orgs = wrapper.findAll("[data-test='user-organisation']");
        expect(orgs[1].classes()).toContain("text-gray-600");
        expect(orgs[0].classes()).toContain("text-gray-500");
    });

    describe("Delete User (FLIP#1996)", () => {
        const deleteModal = (wrapper: ReturnType<typeof mountPage>) =>
            wrapper.findAllComponents({ name: "AiConfirmModal" }).find(c => c.props("typingConfirmation") !== undefined)!;

        it("is always shown, but usable only once the user is disabled", async () => {
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            const active = wrapper.find("[data-test='delete-user-btn']");
            expect(active.attributes("disabled")).toBeDefined();
            expect(active.attributes("data-tooltip")).toBe("Disable the user first");

            await wrapper.findAll("[data-test='user']")[1].trigger("click");
            const disabled = wrapper.find("[data-test='delete-user-btn']");
            expect(disabled.attributes("disabled")).toBeUndefined();
            expect(disabled.attributes("data-tooltip")).toBeUndefined();
        });

        it("keeps the four Danger Zone actions on one row at lg", async () => {
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            expect(wrapper.find("[data-test='danger-zone-actions']").classes()).toContain("lg:grid-cols-4");
        });

        it("asks for the user's email typed back, then deletes by id and refreshes the list", async () => {
            mockDeleteUser.mockResolvedValue(undefined);
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[1].trigger("click");
            await wrapper.find("[data-test='delete-user-btn']").trigger("click");

            const modal = deleteModal(wrapper);
            expect(modal.props("dialog")).toBe(true);
            expect(modal.props("typingConfirmation")).toBe("bob@example.com");

            await modal.props("continueAction")();
            await flushPromises();

            expect(mockDeleteUser).toHaveBeenCalledWith("u2");
            expect(mutateUsers).toHaveBeenCalled();
            expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "User deleted" }));
            expect(wrapper.find("[data-test='delete-user-btn']").exists()).toBe(false);
        });

        it("shows the hub's reason when the delete is refused", async () => {
            const detail = "The user owns project(s) Spleen; hand these over before deleting them.";
            mockDeleteUser.mockRejectedValue({
                response: {
                    status: 409,
                    data: { detail }
                }
            });
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[1].trigger("click");

            await deleteModal(wrapper).props("continueAction")();
            await flushPromises();

            expect(mockSnackbarError).toHaveBeenCalledWith({
                title: "User not deleted",
                text: detail
            });
            expect(mockSnackbarSuccess).not.toHaveBeenCalled();
        });

        it("refreshes after a failure and closes the card when the account is gone anyway", async () => {
            // The hub revoked access, then the identity provider timed out after removing the account.
            mockDeleteUser.mockRejectedValue({
                response: {
                    status: 500,
                    data: { detail: "manual cleanup" }
                }
            });
            mutateUsers.mockImplementation(() => {
                userPage.value = {
                    ...userPage.value!,
                    data: USERS.filter(u => u.id !== "u2")
                };
            });
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[1].trigger("click");

            await deleteModal(wrapper).props("continueAction")();
            await flushPromises();

            expect(mutateUsers).toHaveBeenCalled();
            expect(wrapper.find("[data-test='delete-user-btn']").exists()).toBe(false);
        });

        it("names a user without a name as 'no name' in the dialog, and Cancel closes it", async () => {
            const wrapper = mountPage({
                users: [{
                    ...USERS[1],
                    name: ""
                }]
            });
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");
            await wrapper.find("[data-test='delete-user-btn']").trigger("click");

            const modal = deleteModal(wrapper);
            expect(modal.text()).toContain("Former user (no name)");
            expect(modal.text()).toContain("bob@example.com");

            await modal.vm.$emit("close-modal");
            expect(deleteModal(wrapper).props("dialog")).toBe(false);
        });

        it("does nothing when no user is selected", async () => {
            const wrapper = mountPage();
            await nextTick();

            await deleteModal(wrapper).props("continueAction")();
            await flushPromises();

            expect(mockDeleteUser).not.toHaveBeenCalled();
        });

        it("does not echo the detail of an unexpected failure", async () => {
            mockDeleteUser.mockRejectedValue({
                response: {
                    status: 500,
                    data: { detail: "internal" }
                }
            });
            const wrapper = mountPage();
            await nextTick();
            await wrapper.findAll("[data-test='user']")[1].trigger("click");

            await deleteModal(wrapper).props("continueAction")();
            await flushPromises();

            const text = "There was an error deleting the user, please try again.";
            expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ text }));
        });
    });

    it("resetPassword asks flip-api to reset by user id, then reports success", async () => {
        // Server-side, not the browser's Cognito ForgotPassword: that reports
        // success and sends nothing to a user who never finished signing in.
        mockResetUserPassword.mockResolvedValue(undefined);
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("reset this user's password"))!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockResetUserPassword).toHaveBeenCalledWith("u1");
        expect(cognitoLike.resetPassword).not.toHaveBeenCalled();
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "Password reset" }));
        expect(mockSnackbarError).not.toHaveBeenCalled();
    });

    it("resetPassword reports a failure as a failure instead of a success", async () => {
        // The success snackbar waits for the reset to resolve, so a rejected reset never reads as done.
        mockResetUserPassword.mockRejectedValue(new Error("LimitExceededException"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("reset this user's password"))!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "Password not reset" }));
    });

    it("Reset Password is enabled with a Cognito-like backend and disabled, with a tooltip, without admin resets", async () => {
        const enabled = mountPage();
        await nextTick();
        await enabled.findAll("[data-test='user']")[0].trigger("click");
        const enabledBtn = enabled.find("[data-test='reset-password-btn']");
        expect(enabledBtn.attributes("disabled")).toBeUndefined();
        expect(enabledBtn.attributes("data-tooltip")).toBeUndefined();
        enabled.unmount();

        authProvider.current = makeMockAuthProvider({
            backend: "keycloak",
            capabilities: NO_CAPABILITIES
        });
        const disabled = mountPage();
        await nextTick();
        await disabled.findAll("[data-test='user']")[0].trigger("click");
        const disabledBtn = disabled.find("[data-test='reset-password-btn']");
        expect(disabledBtn.attributes("disabled")).toBeDefined();
        expect(disabledBtn.attributes("data-tooltip")).toBe("Not available with this sign-in backend");
    });

    it("Reset MFA button opens its confirmation dialog and resets nothing until confirmed", async () => {
        const wrapper = mountPage();
        await nextTick();
        expect(wrapper.find("[data-test='reset-mfa-btn']").exists()).toBe(false);
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const mfaModal = () => wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("Reset this user's MFA"))!;
        expect(mfaModal().props("dialog")).toBe(false);

        await wrapper.find("[data-test='reset-mfa-btn']").trigger("click");
        expect(mfaModal().props("dialog")).toBe(true);
        expect(mockResetUserMfa).not.toHaveBeenCalled();
    });

    it("resetMfa success shows the success snackbar", async () => {
        mockResetUserMfa.mockResolvedValue(undefined);
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("Reset this user's MFA"))!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockResetUserMfa).toHaveBeenCalledWith("u1");
        expect(mockSnackbarSuccess).toHaveBeenCalledWith(expect.objectContaining({ title: "MFA reset" }));
    });

    it("resetMfa failure surfaces the error snackbar", async () => {
        mockResetUserMfa.mockRejectedValue(new Error("kaboom"));
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const cmp = wrapper.findAllComponents({ name: "AiConfirmModal" })
            .find(c => c.props("confirmationText")?.includes("Reset this user's MFA"))!;
        await cmp.props("continueAction")();
        await flushPromises();

        expect(mockSnackbarError).toHaveBeenCalledWith(expect.objectContaining({ title: "MFA reset failed" }));
        expect(mockSnackbarSuccess).not.toHaveBeenCalled();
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
    // On lg+ the rail sits beside the editor at 384px, shrinking down to a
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

    it("keeps the Save User button labelled with a save icon in the desktop header", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const btn = wrapper.find("[data-test='save-user-btn']");
        expect(btn.attributes("aria-label")).toBe("Save User");
        expect(btn.find("svg").exists()).toBe(true);
        expect(btn.text()).toContain("Save User");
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
        // Selection survives back so a resize to desktop still shows the editor.
        expect(wrapper.find("[data-test='selected-user-name-field']").exists()).toBe(true);
    });

    it("slides the sticky Save bar in only when the record is dirty and saves from it", async () => {
        mockUpdateUserProfile.mockResolvedValue(undefined);
        mutateUsers.mockResolvedValue(undefined);
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const bar = wrapper.find("[data-test='mobile-save-bar']");
        expect(bar.classes()).toContain("fixed");
        expect(bar.classes()).toContain("bottom-0");
        expect(bar.classes()).toContain("lg:hidden");
        expect(bar.classes()).toContain("translate-y-[130%]");

        await wrapper.find("[data-test='selected-user-name-field']").setValue("New Name");
        expect(bar.classes()).toContain("translate-y-0");

        await wrapper.find("[data-test='mobile-save-user-btn']").trigger("click");
        await flushPromises();
        expect(mockUpdateUserProfile).toHaveBeenCalledWith("u1", {
            name: "New Name",
            organisation: "Org A"
        });
        expect(bar.classes()).toContain("translate-y-[130%]");
    });

    it("keeps the header Save button desktop-only and stacks the status pill on mobile", async () => {
        const wrapper = mountPage();
        await nextTick();
        await wrapper.findAll("[data-test='user']")[0].trigger("click");

        const headerSave = wrapper.find("[data-test='save-user-btn']");
        expect(headerSave.classes()).toContain("hidden");
        expect(headerSave.classes()).toContain("lg:block");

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

        const openFirstUser = async (users: IUser[] = USERS) => {
            mockUpdateUserRoles.mockResolvedValue([]);
            const wrapper = mountPage({
                users,
                roles: ROLES_WITH_TRUST_ADMIN
            });
            await nextTick();
            await wrapper.findAll("[data-test='user']")[0].trigger("click");

            return wrapper;
        };

        it("reveals a trust dropdown only once Trust Admin is picked", async () => {
            const wrapper = await openFirstUser();
            expect(wrapper.find("[data-test='trust-admin-trust-select']").exists()).toBe(false);

            await wrapper.find("[data-test='select-trust-admin-role'] input[type='radio']").setValue(true);

            const options = wrapper.findAll("[data-test='trust-admin-trust-select'] option:not([disabled])");
            expect(options.map(o => o.text())).toEqual(["Decision Trust A (DTA)", "Decision Trust B (DTB)"]);
        });

        it("keeps Save disabled until a trust is chosen, then saves the role with that trust", async () => {
            const wrapper = await openFirstUser();
            await wrapper.find("[data-test='select-trust-admin-role'] input[type='radio']").setValue(true);
            expect(wrapper.find("[data-test='save-user-btn']").attributes("disabled")).toBeDefined();

            await wrapper.find("[data-test='trust-admin-trust-select']").setValue("trust-a");
            expect(wrapper.find("[data-test='save-user-btn']").attributes("disabled")).toBeUndefined();
            await wrapper.find("[data-test='save-user-btn']").trigger("click");
            await flushPromises();

            expect(mockUpdateUserRoles).toHaveBeenCalledWith("u1", ["r-trust-admin"], "trust-a");
        });

        it("opens an existing Trust Admin with their trust already chosen", async () => {
            const wrapper = await openFirstUser([TRUST_ADMIN_USER]);

            const select = wrapper.find("[data-test='trust-admin-trust-select']").element as HTMLSelectElement;
            expect(select.value).toBe("trust-b");
        });

        it("saves a Trust Admin moved to another role with no trust", async () => {
            const wrapper = await openFirstUser([TRUST_ADMIN_USER]);

            await wrapper.find("[data-test='select-data-scientist-role'] input[type='radio']").setValue(true);
            await wrapper.find("[data-test='save-user-btn']").trigger("click");
            await flushPromises();

            expect(mockUpdateUserRoles).toHaveBeenCalledWith("u3", ["r-data"], null);
        });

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
