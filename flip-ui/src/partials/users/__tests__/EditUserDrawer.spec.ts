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
import { beforeEach, describe, expect, it, vi } from "vitest";

import { makeMockAuthProvider, NO_CAPABILITIES, resetMockAuthProvider } from "@/auth/__tests__/mock-provider";
import { IUser, IUserProject } from "@/services/user-service";

import EditUserDrawer from "../EditUserDrawer.vue";

// Store actions run for real here (stubActions: false), so the identity
// provider behind the store's `capabilities` is a bag of spies swapped per test.
const authProvider = vi.hoisted(() => ({ current: null as unknown }));
vi.mock("@/auth", () => ({ getAuthProvider: () => authProvider.current }));
const cognitoLike = makeMockAuthProvider();

const service = vi.hoisted(() => ({
    updateUserProfile: vi.fn(),
    updateUserRoles: vi.fn(),
    updateUserDisabledState: vi.fn(),
    resetUserMfa: vi.fn(),
    resetUserPassword: vi.fn(),
    deleteUser: vi.fn(),
    removeUserFromProject: vi.fn()
}));
vi.mock("@/services/user-service", async (importOriginal) => ({
    ...await importOriginal<typeof import("@/services/user-service")>(),
    ...service
}));

const snackbar = vi.hoisted(() => ({
    success: vi.fn(),
    error: vi.fn()
}));
vi.mock("@/utils/snackbar", () => ({ Snackbar: snackbar }));

const passThrough = { template: "<div><slot /></div>" };
const stubs = {
    // Override the global `true` stubs in test/setup.ts so the drawer's content renders.
    TransitionRoot: passThrough,
    TransitionChild: passThrough,
    Dialog: passThrough,
    DialogTitle: passThrough,
    AiDialogOverlay: true,
    AiButton: {
        inheritAttrs: false,
        // `tooltip` is surfaced as a data attribute so a test can read it off the DOM.
        template: "<button v-bind=\"$attrs\" :disabled='disabled' :data-tooltip='tooltip || undefined' "
            + "@click=\"$emit('click', $event)\"><slot /></button>",
        props: ["disabled", "tooltip"]
    },
    AiConfirmModal: {
        name: "AiConfirmModal",
        props: ["dialog", "continueAction", "confirmationText", "typingConfirmation", "title"],
        emits: ["close-modal"],
        template: "<div data-test='confirm-modal'><slot name='confirmation' /></div>"
    },
    RoleSelect: {
        name: "RoleSelect",
        props: ["roles", "modelValue"],
        emits: ["update:modelValue"],
        template: "<div data-test='role-select' />"
    },
    UserProjects: {
        name: "UserProjects",
        props: {
            projects: Array,
            pageSize: Number,
            removable: Boolean
        },
        emits: ["remove"],
        template: "<div data-test='user-projects' />"
    }
};

const ADMIN_ROLE = {
    id: "r-admin",
    rolename: "Admin",
    roledescription: "Admin role"
};
const RESEARCHER_ROLE = {
    id: "r-researcher",
    rolename: "Researcher",
    roledescription: "Researcher role"
};
const TRUST_ADMIN_ROLE = {
    id: "r-trust-admin",
    rolename: "Trust Admin",
    roledescription: "Researcher access, plus approving or declining projects for one trust."
};
const ROLES = [ADMIN_ROLE, RESEARCHER_ROLE, TRUST_ADMIN_ROLE];

const TRUSTS = [
    {
        id: "trust-a",
        name: "Decision Trust A",
        code: "DTA"
    },
    {
        id: "trust-b",
        name: "Decision Trust B",
        code: null
    }
];

const ALICE: IUser = {
    id: "u1",
    email: "alice@example.com",
    name: "Alice",
    organisation: "Org A",
    roles: [ADMIN_ROLE],
    isDisabled: false
};
const BOB: IUser = {
    ...ALICE,
    id: "u2",
    email: "bob@example.com",
    name: "Bob",
    isDisabled: true
};
const CAROL: IUser = {
    ...ALICE,
    id: "u3",
    roles: [TRUST_ADMIN_ROLE],
    trustAdminOf: {
        id: "trust-b",
        code: null,
        name: "Decision Trust B"
    }
};

const JOINED: IUserProject = {
    id: "p1",
    name: "Spleen",
    status: "STAGED",
    isOwner: false,
    hasTrustImaging: false
};

function mountDrawer(user: IUser = ALICE, projects: IUserProject[] | undefined = [JOINED]) {
    return mount(EditUserDrawer, {
        props: {
            show: true,
            user,
            roles: ROLES,
            trusts: TRUSTS as never,
            projects
        },
        global: {
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false
            })],
            stubs
        }
    });
}

type Drawer = ReturnType<typeof mountDrawer>;
const saveBtn = (wrapper: Drawer) => wrapper.find("[data-test='save-user-btn']");
const save = async (wrapper: Drawer) => {
    await wrapper.find("[data-test='edit-user-drawer']").trigger("submit");
    await flushPromises();
};
const pickRole = (wrapper: Drawer, roleId: string) =>
    wrapper.findComponent({ name: "RoleSelect" }).vm.$emit("update:modelValue", roleId);
const modal = (wrapper: Drawer, find: (props: Record<string, unknown>) => unknown) =>
    wrapper.findAllComponents({ name: "AiConfirmModal" }).find(c => find(c.props()))!;
const textModal = (wrapper: Drawer, text: string) =>
    modal(wrapper, props => (props.confirmationText as string | undefined)?.includes(text));
const trustAdminModal = (wrapper: Drawer) =>
    modal(wrapper, props => (props.title as string | undefined)?.includes("a Trust Admin of"));
const confirmTrustAdmin = async (wrapper: Drawer) => {
    await trustAdminModal(wrapper).props("continueAction")();
    await flushPromises();
};
const deleteModal = (wrapper: Drawer) => modal(wrapper, props => props.typingConfirmation !== undefined);
const removeModal = (wrapper: Drawer) => modal(wrapper, props => (props.title as string | undefined)?.startsWith("Remove"));

beforeEach(() => {
    resetMockAuthProvider(cognitoLike);
    authProvider.current = cognitoLike;
    Object.values(service).forEach(mock => mock.mockReset());
    snackbar.success.mockReset();
    snackbar.error.mockReset();
});

describe("EditUserDrawer", () => {
    describe("profile and role", () => {
        it("opens on the user's details with Update User locked", () => {
            const wrapper = mountDrawer();

            expect(wrapper.find("[data-test='edit-user-email']").text()).toBe("alice@example.com");
            expect((wrapper.find("[data-test='selected-user-name-field']").element as HTMLInputElement).value).toBe("Alice");
            expect(wrapper.findComponent({ name: "RoleSelect" }).props()).toMatchObject({
                roles: ROLES,
                modelValue: "r-admin"
            });
            expect(wrapper.find("[data-test='role-description']").text()).toBe("Admin role");
            expect(saveBtn(wrapper).attributes("disabled")).toBeDefined();
        });

        it("saves only the profile when only the profile changed, then closes", async () => {
            service.updateUserProfile.mockResolvedValue({});
            const wrapper = mountDrawer();
            await wrapper.find("[data-test='selected-user-name-field']").setValue("Alice B");
            await wrapper.find("[data-test='selected-user-organisation-field']").setValue("New Org");
            expect(saveBtn(wrapper).attributes("disabled")).toBeUndefined();

            await save(wrapper);

            expect(service.updateUserProfile).toHaveBeenCalledWith("u1", {
                name: "Alice B",
                organisation: "New Org"
            });
            expect(service.updateUserRoles).not.toHaveBeenCalled();
            expect(snackbar.success).toHaveBeenCalledWith({
                text: "The user has been updated.",
                title: "User updated"
            });
            expect(wrapper.emitted("saved")).toHaveLength(1);
            expect(wrapper.emitted("close")).toHaveLength(1);
        });

        it("saves only the role when only the role changed", async () => {
            service.updateUserRoles.mockResolvedValue([]);
            const wrapper = mountDrawer();
            await pickRole(wrapper, "r-researcher");

            await save(wrapper);

            expect(service.updateUserRoles).toHaveBeenCalledWith("u1", ["r-researcher"], null);
            expect(service.updateUserProfile).not.toHaveBeenCalled();
        });

        it("does not save an unchanged user", async () => {
            const wrapper = mountDrawer();

            await save(wrapper);

            expect(service.updateUserProfile).not.toHaveBeenCalled();
            expect(wrapper.emitted("saved")).toBeUndefined();
        });

        it.each(["updateUserProfile", "updateUserRoles"] as const)("stays open with the edit when %s fails", async (call) => {
            service.updateUserProfile.mockResolvedValue({});
            service[call].mockRejectedValue(new Error("boom"));
            const wrapper = mountDrawer();
            await wrapper.find("[data-test='selected-user-name-field']").setValue("Alice B");
            await pickRole(wrapper, "r-researcher");

            await save(wrapper);

            expect(snackbar.error).toHaveBeenCalledWith({
                text: "The user could not be updated, please try again.",
                title: "Update failed"
            });
            expect(snackbar.success).not.toHaveBeenCalled();
            expect(wrapper.emitted("saved")).toBeUndefined();
            expect(wrapper.emitted("close")).toBeUndefined();
            expect(saveBtn(wrapper).attributes("disabled")).toBeUndefined();
        });

        it("starts from the user again each time it opens, dropping an abandoned edit", async () => {
            const wrapper = mountDrawer();
            await wrapper.find("[data-test='selected-user-name-field']").setValue("Typo");
            await wrapper.find("[data-test='close-edit-user-btn']").trigger("click");
            expect(wrapper.emitted("close")).toBeTruthy();

            await wrapper.setProps({ show: false });
            await wrapper.setProps({ show: true });

            expect((wrapper.find("[data-test='selected-user-name-field']").element as HTMLInputElement).value).toBe("Alice");
        });

        it("keeps what is typed when the same user is reloaded", async () => {
            const wrapper = mountDrawer();
            await wrapper.find("[data-test='selected-user-name-field']").setValue("Alice B");

            await wrapper.setProps({ user: { ...ALICE } });

            expect((wrapper.find("[data-test='selected-user-name-field']").element as HTMLInputElement).value).toBe("Alice B");
        });

        it("says so when there are no roles to choose from", async () => {
            const wrapper = mountDrawer();
            await wrapper.setProps({ roles: [] });

            expect(wrapper.findComponent({ name: "RoleSelect" }).exists()).toBe(false);
            expect(wrapper.text()).toContain("There are no roles available");
        });
    });

    describe("Trust Admin", () => {
        it("reveals a trust dropdown only once Trust Admin is picked", async () => {
            const wrapper = mountDrawer();
            expect(wrapper.find("[data-test='trust-admin-trust-select']").exists()).toBe(false);

            await pickRole(wrapper, "r-trust-admin");

            const options = wrapper.findAll("[data-test='trust-admin-trust-select'] option:not([disabled])");
            expect(options.map(o => o.text())).toEqual(["Decision Trust A (DTA)", "Decision Trust B"]);
        });

        it("asks for the trust and keeps Update User locked until one is chosen, then saves the role with it", async () => {
            service.updateUserRoles.mockResolvedValue([]);
            const wrapper = mountDrawer();
            await pickRole(wrapper, "r-trust-admin");
            expect(wrapper.find("[data-test='trust-admin-trust-missing']").exists()).toBe(true);
            expect(wrapper.find("[data-test='trust-admin-trust-select']").classes()).toContain("border-amber-500");
            expect(saveBtn(wrapper).attributes("disabled")).toBeDefined();

            await wrapper.find("[data-test='trust-admin-trust-select']").setValue("trust-a");
            expect(wrapper.find("[data-test='trust-admin-trust-missing']").exists()).toBe(false);
            expect(wrapper.find("[data-test='role-description']").text()).toBe(TRUST_ADMIN_ROLE.roledescription);
            await save(wrapper);
            await confirmTrustAdmin(wrapper);

            expect(service.updateUserRoles).toHaveBeenCalledWith("u1", ["r-trust-admin"], "trust-a");
        });

        it("asks first, showing the user's organisation and email beside the trust, and saves nothing on Cancel", async () => {
            const wrapper = mountDrawer();
            await pickRole(wrapper, "r-trust-admin");
            await wrapper.find("[data-test='trust-admin-trust-select']").setValue("trust-a");
            expect(trustAdminModal(wrapper).props("dialog")).toBe(false);

            await save(wrapper);

            expect(trustAdminModal(wrapper).props("dialog")).toBe(true);
            expect(trustAdminModal(wrapper).props("title")).toBe("Make Alice a Trust Admin of Decision Trust A (DTA)?");
            const text = wrapper.find("[data-test='trust-admin-confirmation']").text().replace(/\s+/g, " ");
            expect(text).toContain("Alice (Org A, alice@example.com) will approve or decline projects for Decision Trust A (DTA).");
            expect(text).toContain("FLIP does not check that their organisation matches the trust.");
            expect(service.updateUserRoles).not.toHaveBeenCalled();

            await trustAdminModal(wrapper).vm.$emit("close-modal");

            expect(trustAdminModal(wrapper).props("dialog")).toBe(false);
            expect(service.updateUserRoles).not.toHaveBeenCalled();
            expect(wrapper.emitted("close")).toBeUndefined();
        });

        it("shows the organisation as edited in the drawer, and says when there is none", async () => {
            const wrapper = mountDrawer();
            await wrapper.find("[data-test='selected-user-organisation-field']").setValue("");
            await pickRole(wrapper, "r-trust-admin");
            await wrapper.find("[data-test='trust-admin-trust-select']").setValue("trust-b");

            await save(wrapper);

            expect(wrapper.find("[data-test='trust-admin-confirmation']").text().replace(/\s+/g, " "))
                .toContain("Alice (no organisation, alice@example.com) will approve or decline projects for Decision Trust B.");
        });

        it("does not ask when a Trust Admin's name alone changes", async () => {
            service.updateUserProfile.mockResolvedValue({});
            const wrapper = mountDrawer(CAROL);
            await wrapper.find("[data-test='selected-user-name-field']").setValue("Carol B");

            await save(wrapper);

            expect(trustAdminModal(wrapper).props("dialog")).toBe(false);
            expect(service.updateUserProfile).toHaveBeenCalled();
        });

        it("opens an existing Trust Admin with their trust already chosen", () => {
            const wrapper = mountDrawer(CAROL);

            expect((wrapper.find("[data-test='trust-admin-trust-select']").element as HTMLSelectElement).value).toBe("trust-b");
            expect(saveBtn(wrapper).attributes("disabled")).toBeDefined();
        });

        it("saves a change of trust alone", async () => {
            service.updateUserRoles.mockResolvedValue([]);
            const wrapper = mountDrawer(CAROL);
            await wrapper.find("[data-test='trust-admin-trust-select']").setValue("trust-a");

            await save(wrapper);
            await confirmTrustAdmin(wrapper);

            expect(service.updateUserRoles).toHaveBeenCalledWith("u3", ["r-trust-admin"], "trust-a");
        });

        it("saves a Trust Admin moved to another role with no trust", async () => {
            service.updateUserRoles.mockResolvedValue([]);
            const wrapper = mountDrawer(CAROL);
            await pickRole(wrapper, "r-researcher");

            await save(wrapper);

            expect(service.updateUserRoles).toHaveBeenCalledWith("u3", ["r-researcher"], null);
        });
    });

    describe("projects", () => {
        it("lists the user's projects four at a time, with Remove", () => {
            const wrapper = mountDrawer();

            expect(wrapper.findComponent({ name: "UserProjects" }).props()).toMatchObject({
                projects: [JOINED],
                pageSize: 4,
                removable: true
            });
        });

        it("asks before removing, then removes at once and reports the change", async () => {
            service.removeUserFromProject.mockResolvedValue(undefined);
            const wrapper = mountDrawer();
            expect(removeModal(wrapper).props("dialog")).toBe(false);

            await wrapper.findComponent({ name: "UserProjects" }).vm.$emit("remove", JOINED);
            expect(removeModal(wrapper).props("dialog")).toBe(true);
            expect(removeModal(wrapper).props("title")).toBe("Remove Alice from this project?");
            expect(removeModal(wrapper).text()).toContain("Spleen");
            expect(wrapper.find("[data-test='trust-imaging-warning']").exists()).toBe(false);
            expect(service.removeUserFromProject).not.toHaveBeenCalled();

            await removeModal(wrapper).props("continueAction")();
            await flushPromises();

            expect(service.removeUserFromProject).toHaveBeenCalledWith("u1", "p1");
            expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "Removed from project" }));
            expect(wrapper.emitted("changed")).toHaveLength(1);
            expect(wrapper.emitted("close")).toBeUndefined();
            expect(removeModal(wrapper).props("dialog")).toBe(false);
        });

        it("warns that XNAT access at the trusts stays for an approved imaging project", async () => {
            const wrapper = mountDrawer();

            await wrapper.findComponent({ name: "UserProjects" }).vm.$emit("remove", {
                ...JOINED,
                hasTrustImaging: true
            });

            expect(wrapper.find("[data-test='trust-imaging-warning']").text())
                .toContain("This does not remove them from the project's XNAT at each trust.");
        });

        it("names a user without a name by their email, and Cancel removes nothing", async () => {
            const wrapper = mountDrawer({
                ...ALICE,
                name: ""
            });
            await wrapper.findComponent({ name: "UserProjects" }).vm.$emit("remove", JOINED);
            expect(removeModal(wrapper).props("title")).toBe("Remove alice@example.com from this project?");

            await removeModal(wrapper).vm.$emit("close-modal");

            expect(removeModal(wrapper).props("dialog")).toBe(false);
            await removeModal(wrapper).props("continueAction")();
            expect(service.removeUserFromProject).not.toHaveBeenCalled();
        });

        it.each([
            [409, "The user owns this project and cannot be removed from it.", "The user owns this project and cannot be removed from it."],
            [500, "internal", "The user could not be removed from the project, please try again."]
        ])("shows the hub's reason for a refusal, and nothing internal otherwise (%s)", async (status, detail, text) => {
            service.removeUserFromProject.mockRejectedValue({
                response: {
                    status,
                    data: { detail }
                }
            });
            const wrapper = mountDrawer();
            await wrapper.findComponent({ name: "UserProjects" }).vm.$emit("remove", JOINED);

            await removeModal(wrapper).props("continueAction")();
            await flushPromises();

            expect(snackbar.error).toHaveBeenCalledWith({
                title: "Not removed",
                text
            });
            expect(wrapper.emitted("changed")).toBeUndefined();
        });
    });

    describe("Danger Zone", () => {
        it("keeps the four actions on one row at lg", () => {
            expect(mountDrawer().find("[data-test='danger-zone-actions']").classes()).toContain("lg:grid-cols-4");
        });

        it("disables an active user after confirming, and reports the change", async () => {
            service.updateUserDisabledState.mockResolvedValue({ disabled: true });
            const wrapper = mountDrawer();
            expect(wrapper.find("[data-test='enable-user-btn']").exists()).toBe(false);
            await wrapper.find("[data-test='disable-user-btn']").trigger("click");
            const confirm = textModal(wrapper, "want to disable this user");
            expect(confirm.props("dialog")).toBe(true);

            await confirm.props("continueAction")();
            await flushPromises();

            expect(service.updateUserDisabledState).toHaveBeenCalledWith("u1", { disabled: true });
            expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "User disabled" }));
            expect(wrapper.emitted("changed")).toHaveLength(1);
        });

        it("enables a disabled user after confirming", async () => {
            service.updateUserDisabledState.mockResolvedValue({ disabled: false });
            const wrapper = mountDrawer(BOB);
            await wrapper.find("[data-test='enable-user-btn']").trigger("click");
            const confirm = textModal(wrapper, "want to enable this user");
            expect(confirm.props("dialog")).toBe(true);

            await confirm.props("continueAction")();
            await flushPromises();

            expect(service.updateUserDisabledState).toHaveBeenCalledWith("u2", { disabled: false });
            expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "User enabled" }));
        });

        it("reports a failed disable and no change", async () => {
            service.updateUserDisabledState.mockRejectedValue(new Error("nope"));
            const wrapper = mountDrawer();

            await textModal(wrapper, "want to disable this user").props("continueAction")();
            await flushPromises();

            expect(snackbar.error).toHaveBeenCalledWith(expect.objectContaining({ title: "User not updated" }));
            expect(wrapper.emitted("changed")).toBeUndefined();
        });

        it("resets the password through flip-api by user id, after confirming", async () => {
            // Server-side, not the browser's Cognito ForgotPassword: that reports
            // success and sends nothing to a user who never finished signing in.
            service.resetUserPassword.mockResolvedValue(undefined);
            const wrapper = mountDrawer();
            const confirm = () => textModal(wrapper, "reset this user's password");
            expect(confirm().props("dialog")).toBe(false);
            await wrapper.find("[data-test='reset-password-btn']").trigger("click");
            expect(confirm().props("dialog")).toBe(true);
            expect(service.resetUserPassword).not.toHaveBeenCalled();

            await confirm().props("continueAction")();
            await flushPromises();

            expect(service.resetUserPassword).toHaveBeenCalledWith("u1");
            expect(cognitoLike.resetPassword).not.toHaveBeenCalled();
            expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "Password reset" }));
        });

        it("reports a failed password reset as a failure", async () => {
            service.resetUserPassword.mockRejectedValue(new Error("LimitExceededException"));
            const wrapper = mountDrawer();

            await textModal(wrapper, "reset this user's password").props("continueAction")();
            await flushPromises();

            expect(snackbar.success).not.toHaveBeenCalled();
            expect(snackbar.error).toHaveBeenCalledWith(expect.objectContaining({ title: "Password not reset" }));
        });

        it("offers Reset Password with a Cognito-like backend and disables it, with a tooltip, without admin resets", () => {
            const enabled = mountDrawer().find("[data-test='reset-password-btn']");
            expect(enabled.attributes("disabled")).toBeUndefined();
            expect(enabled.attributes("data-tooltip")).toBeUndefined();

            authProvider.current = makeMockAuthProvider({
                backend: "keycloak",
                capabilities: NO_CAPABILITIES
            });
            const disabled = mountDrawer().find("[data-test='reset-password-btn']");
            expect(disabled.attributes("disabled")).toBeDefined();
            expect(disabled.attributes("data-tooltip")).toBe("Not available with this sign-in backend");
        });

        it("resets MFA only after confirming", async () => {
            service.resetUserMfa.mockResolvedValue(undefined);
            const wrapper = mountDrawer();
            const confirm = () => textModal(wrapper, "Reset this user's MFA");
            await wrapper.find("[data-test='reset-mfa-btn']").trigger("click");
            expect(confirm().props("dialog")).toBe(true);
            expect(service.resetUserMfa).not.toHaveBeenCalled();

            await confirm().props("continueAction")();
            await flushPromises();

            expect(service.resetUserMfa).toHaveBeenCalledWith("u1");
            expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "MFA reset" }));
        });

        it("reports a failed MFA reset", async () => {
            service.resetUserMfa.mockRejectedValue(new Error("kaboom"));
            const wrapper = mountDrawer();

            await textModal(wrapper, "Reset this user's MFA").props("continueAction")();
            await flushPromises();

            expect(snackbar.error).toHaveBeenCalledWith(expect.objectContaining({ title: "MFA reset failed" }));
            expect(snackbar.success).not.toHaveBeenCalled();
        });

        describe("Delete User (FLIP#1996)", () => {
            it("is always shown, but usable only once the user is disabled", () => {
                const active = mountDrawer().find("[data-test='delete-user-btn']");
                expect(active.attributes("disabled")).toBeDefined();
                expect(active.attributes("data-tooltip")).toBe("Disable the user first");

                const disabled = mountDrawer(BOB).find("[data-test='delete-user-btn']");
                expect(disabled.attributes("disabled")).toBeUndefined();
                expect(disabled.attributes("data-tooltip")).toBeUndefined();
            });

            it("asks for the user's email typed back, then deletes by id and reports it", async () => {
                service.deleteUser.mockResolvedValue(undefined);
                const wrapper = mountDrawer(BOB);
                await wrapper.find("[data-test='delete-user-btn']").trigger("click");
                expect(deleteModal(wrapper).props("dialog")).toBe(true);
                expect(deleteModal(wrapper).props("typingConfirmation")).toBe("bob@example.com");

                await deleteModal(wrapper).props("continueAction")();
                await flushPromises();

                expect(service.deleteUser).toHaveBeenCalledWith("u2");
                expect(snackbar.success).toHaveBeenCalledWith(expect.objectContaining({ title: "User deleted" }));
                expect(wrapper.emitted("deleted")).toHaveLength(1);
                expect(deleteModal(wrapper).props("dialog")).toBe(false);
            });

            it("shows the hub's reason when the delete is refused, and asks for a reload", async () => {
                const detail = "The user owns project(s) Spleen; hand these over before deleting them.";
                service.deleteUser.mockRejectedValue({
                    response: {
                        status: 409,
                        data: { detail }
                    }
                });
                const wrapper = mountDrawer(BOB);

                await deleteModal(wrapper).props("continueAction")();
                await flushPromises();

                expect(snackbar.error).toHaveBeenCalledWith({
                    title: "User not deleted",
                    text: detail
                });
                expect(wrapper.emitted("deleted")).toBeUndefined();
                // The hub may have removed the account before failing; the page reloads to see.
                expect(wrapper.emitted("changed")).toHaveLength(1);
            });

            it("does not echo the detail of an unexpected failure", async () => {
                service.deleteUser.mockRejectedValue({
                    response: {
                        status: 500,
                        data: { detail: "internal" }
                    }
                });
                const wrapper = mountDrawer(BOB);

                await deleteModal(wrapper).props("continueAction")();
                await flushPromises();

                const text = "There was an error deleting the user, please try again.";
                expect(snackbar.error).toHaveBeenCalledWith(expect.objectContaining({ text }));
            });

            it("names a user without a name as 'no name' in the dialog, and Cancel closes it", async () => {
                const wrapper = mountDrawer({
                    ...BOB,
                    name: ""
                });
                await wrapper.find("[data-test='delete-user-btn']").trigger("click");
                expect(deleteModal(wrapper).text()).toContain("Former user (no name)");
                expect(deleteModal(wrapper).text()).toContain("bob@example.com");

                await deleteModal(wrapper).vm.$emit("close-modal");

                expect(deleteModal(wrapper).props("dialog")).toBe(false);
            });
        });
    });
});
