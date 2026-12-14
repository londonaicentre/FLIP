<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

<template>
    <TransitionRoot as="template" :show="show">
        <Dialog as="div" class="fixed inset-0 z-10 overflow-hidden" :unmount="true" @close="closeDrawer">
            <div class="absolute inset-0 overflow-hidden">
                <TransitionChild
                    as="template"
                    enter="ease-in-out duration-500"
                    enter-from="opacity-0"
                    enter-to="opacity-100"
                    leave="ease-in-out duration-500"
                    leave-from="opacity-100"
                    leave-to="opacity-0"
                >
                    <AiDialogOverlay />
                </TransitionChild>

                <div class="fixed inset-y-0 right-0 flex max-w-full pl-10">
                    <TransitionChild
                        as="template"
                        enter="transform transition ease-in-out duration-500 sm:duration-700"
                        enter-from="translate-x-full"
                        enter-to="translate-x-0"
                        leave="transform transition ease-in-out duration-500 sm:duration-700"
                        leave-from="translate-x-0"
                        leave-to="translate-x-full"
                    >
                        <div class="w-screen max-w-3xl">
                            <form
                                data-test="edit-user-drawer"
                                class="flex flex-col h-full bg-white divide-y divide-gray-100 shadow-xl dark:bg-dark-surface dark:divide-dark-border dark:ring-1 dark:ring-white/20"
                                @submit.prevent="saveUser"
                            >
                                <div class="p-4 bg-primary-500 sm:px-6 dark:bg-dark-canvas">
                                    <div class="flex items-center justify-between">
                                        <DialogTitle class="text-xl font-bold text-primary-100 dark:text-gray-300">
                                            Edit user details
                                        </DialogTitle>
                                        <button
                                            type="button"
                                            class="transition rounded cursor-pointer text-primary-300 dark:text-gray-300 hover:text-primary-100 focus:outline-none focus:ring-1 focus:ring-primary-400"
                                            @click="closeDrawer"
                                        >
                                            <span class="sr-only">Close</span>
                                            <icon-mdi-close />
                                        </button>
                                    </div>
                                    <p class="mt-1 text-sm break-words text-primary-200 dark:text-gray-300" data-test="edit-user-email">
                                        {{ user.email }}
                                    </p>
                                </div>
                                <div class="flex flex-col flex-1 min-h-0 overflow-y-auto">
                                    <div class="grid gap-4 p-6 border-b border-gray-100 md:grid-cols-2 dark:border-dark-border">
                                        <div>
                                            <label
                                                for="edit-user-name"
                                                class="block text-xs font-bold text-gray-700 dark:text-gray-300"
                                            >
                                                Name
                                            </label>
                                            <input
                                                id="edit-user-name"
                                                v-model="draft.name"
                                                data-test="selected-user-name-field"
                                                class="block w-full mt-1 text-sm text-gray-700 transition duration-300 border-gray-300 rounded-md shadow-sm dark:text-gray-300 dark:bg-dark-raised dark:border-dark-border focus:ring-1 focus:border-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400 dark:focus:border-primary-400"
                                            >
                                        </div>
                                        <div>
                                            <label
                                                for="edit-user-organisation"
                                                class="block text-xs font-bold text-gray-700 dark:text-gray-300"
                                            >
                                                Organisation
                                            </label>
                                            <input
                                                id="edit-user-organisation"
                                                v-model="draft.organisation"
                                                data-test="selected-user-organisation-field"
                                                class="block w-full mt-1 text-sm text-gray-700 transition duration-300 border-gray-300 rounded-md shadow-sm dark:text-gray-300 dark:bg-dark-raised dark:border-dark-border focus:ring-1 focus:border-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400 dark:focus:border-primary-400"
                                            >
                                        </div>
                                    </div>
                                    <div class="p-6 space-y-3 border-b border-gray-100 dark:border-dark-border">
                                        <div>
                                            <h3 class="text-base font-bold text-gray-900 dark:text-gray-100">
                                                Role
                                            </h3>
                                            <p class="text-sm text-gray-500 dark:text-gray-300">
                                                One role per user. Determines what they can see and do.
                                            </p>
                                        </div>
                                        <div v-if="roles.length" class="flex flex-wrap items-center gap-3">
                                            <RoleSelect v-model="draft.roleId" :roles="roles" class="w-64" />
                                            <!-- A Trust Admin administers exactly one trust (FLIP#1258). -->
                                            <template v-if="trustAdminSelected">
                                                <span class="text-sm text-gray-600 dark:text-gray-300" aria-hidden="true">administers</span>
                                                <select
                                                    v-model="draft.trustId"
                                                    data-test="trust-admin-trust-select"
                                                    aria-label="Trust this Trust Admin administers"
                                                    class="block py-2 pl-3 pr-8 text-sm text-gray-900 bg-white border rounded-md shadow-sm grow dark:bg-dark-raised dark:text-gray-100 focus:border-primary-500 focus:ring-primary-500"
                                                    :class="draft.trustId
                                                        ? 'border-gray-300 dark:border-dark-border'
                                                        : 'border-amber-500 dark:border-amber-400'"
                                                >
                                                    <option :value="null" disabled>
                                                        Choose a trust
                                                    </option>
                                                    <option v-for="trust in trusts" :key="trust.id" :value="trust.id">
                                                        {{ trust.code ? `${trust.name} (${trust.code})` : trust.name }}
                                                    </option>
                                                </select>
                                            </template>
                                        </div>
                                        <p v-else class="text-sm text-gray-500 dark:text-gray-300">
                                            There are no roles available
                                        </p>
                                        <p
                                            v-if="trustAdminSelected && !draft.trustId"
                                            class="text-sm text-amber-700 dark:text-amber-300"
                                            data-test="trust-admin-trust-missing"
                                        >
                                            Choose the trust this Trust Admin approves or declines projects for.
                                        </p>
                                        <p v-else-if="selectedRole" class="text-sm text-gray-600 dark:text-gray-300" data-test="role-description">
                                            {{ selectedRole.roledescription }}
                                        </p>
                                    </div>
                                    <div class="p-6 space-y-3">
                                        <div>
                                            <h3 class="text-base font-bold text-gray-900 dark:text-gray-100">
                                                Projects
                                            </h3>
                                            <p class="text-sm text-gray-500 dark:text-gray-300">
                                                Removing a user takes away their access to the project.
                                                Its models and history stay.
                                            </p>
                                        </div>
                                        <UserProjects
                                            :projects="projects"
                                            :page-size="4"
                                            removable
                                            @remove="(project: IUserProject) => projectToLeave = project"
                                        />
                                    </div>
                                </div>
                                <div class="flex-shrink-0 px-6 py-3">
                                    <div class="p-3 border border-red-200 rounded-lg bg-red-50 dark:bg-red-950/30 dark:border-red-800">
                                        <div class="flex items-center gap-2.5 text-red-700 dark:text-red-300">
                                            <icon-mdi-alert-outline class="flex-shrink-0 w-5 h-5" />
                                            <h3 class="text-sm font-bold">
                                                Danger Zone
                                            </h3>
                                        </div>
                                        <div data-test="danger-zone-actions" class="grid gap-2 mt-2 sm:grid-cols-2 lg:grid-cols-4">
                                            <AiButton
                                                data-test="reset-password-btn"
                                                error
                                                block
                                                :disabled="!authStore.capabilities.adminResetPassword"
                                                :tooltip="resetPasswordTooltip"
                                                @click="dialogResetPassword = true;"
                                            >
                                                Reset Password
                                            </AiButton>
                                            <AiButton
                                                data-test="reset-mfa-btn"
                                                error
                                                block
                                                @click="dialogResetMfa = true;"
                                            >
                                                Reset MFA
                                            </AiButton>
                                            <AiButton
                                                v-if="!user.isDisabled"
                                                data-test="disable-user-btn"
                                                error
                                                block
                                                @click="dialogDisable = true;"
                                            >
                                                Disable User
                                            </AiButton>
                                            <AiButton
                                                v-if="user.isDisabled"
                                                data-test="enable-user-btn"
                                                error
                                                block
                                                @click="dialogEnable = true;"
                                            >
                                                Enable User
                                            </AiButton>
                                            <!-- Always shown, so admins can find it; usable once disabled. -->
                                            <AiButton
                                                data-test="delete-user-btn"
                                                danger
                                                block
                                                :disabled="!user.isDisabled"
                                                :tooltip="user.isDisabled ? '' : 'Disable the user first'"
                                                @click="dialogDelete = true;"
                                            >
                                                Delete User
                                            </AiButton>
                                        </div>
                                    </div>
                                    <div class="flex justify-end flex-shrink-0 p-4 space-x-4 bg-gray-50 dark:bg-dark-canvas">
                                        <AiButton data-test="close-edit-user-btn" @click="closeDrawer">
                                            Close
                                        </AiButton>
                                        <AiButton
                                            primary
                                            type="submit"
                                            data-test="save-user-btn"
                                            :loading="saving"
                                            :disabled="!canSave || saving"
                                        >
                                            Update User
                                        </AiButton>
                                    </div>
                                </div>
                            </form>
                        </div>
                    </TransitionChild>
                </div>
            </div>
            <AiConfirmModal
                :dialog="dialogDisable"
                confirmation-text="Are you sure you want to disable this user?"
                close-button-text="Cancel"
                continue-button-text="Disable User"
                :continue-action="disableUser"
                @close-modal="dialogDisable = false;"
            />
            <AiConfirmModal
                :dialog="dialogEnable"
                confirmation-text="Are you sure you want to enable this user?"
                close-button-text="Cancel"
                continue-button-text="Enable User"
                :continue-action="enableUser"
                @close-modal="dialogEnable = false;"
            />
            <AiConfirmModal
                :dialog="dialogDelete"
                :typing-confirmation="user.email ?? ''"
                :submitting="deletingUser"
                title="Delete this user?"
                placeholder="User email"
                close-button-text="Cancel"
                continue-button-text="Delete User"
                :continue-action="deleteSelectedUser"
                @close-modal="dialogDelete = false;"
            >
                <template #confirmation>
                    <div class="my-4 space-y-2">
                        <strong>This cannot be undone.</strong>
                        <p>
                            The account and its sign-in are removed. Projects, models and approvals keep their
                            history and show
                            the user as "Former user ({{ user.name || 'no name' }})".
                        </p>
                        <p>
                            To delete this user, enter
                            <code class="p-1 font-bold tracking-tight bg-gray-100 rounded dark:bg-dark-raised dark:text-primary-200">{{ user.email }}</code>
                            below.
                        </p>
                    </div>
                </template>
            </AiConfirmModal>
            <AiConfirmModal
                :dialog="dialogResetPassword"
                confirmation-text="Are you sure you want to reset this user's password?"
                close-button-text="Cancel"
                continue-button-text="Reset Password"
                :continue-action="resetPassword"
                @close-modal="dialogResetPassword = false;"
            />
            <AiConfirmModal
                :dialog="dialogResetMfa"
                confirmation-text="Reset this user's MFA device? They will need to enrol a new authenticator on their next sign-in."
                close-button-text="Cancel"
                continue-button-text="Reset MFA"
                :continue-action="resetMfa"
                @close-modal="dialogResetMfa = false;"
            />
            <AiConfirmModal
                :dialog="dialogTrustAdmin"
                :submitting="saving"
                :title="`Make ${draft.name || user.email} a Trust Admin of ${trustToConfirm}?`"
                close-button-text="Cancel"
                continue-button-text="Make Trust Admin"
                :continue-action="applySave"
                @close-modal="dialogTrustAdmin = false"
            >
                <template #confirmation>
                    <div class="my-4 space-y-2" data-test="trust-admin-confirmation">
                        <p>
                            <strong>{{ draft.name || "No name" }}</strong>
                            ({{ draft.organisation || "no organisation" }}, {{ user.email }})
                            will approve or decline projects for <strong>{{ trustToConfirm }}</strong>.
                        </p>
                        <p>
                            FLIP does not check that their organisation matches the trust. Check they act for
                            this trust before continuing.
                        </p>
                    </div>
                </template>
            </AiConfirmModal>
            <AiConfirmModal
                :dialog="!!projectToLeave"
                :submitting="removingFromProject"
                :title="`Remove ${user.name || user.email} from this project?`"
                close-button-text="Cancel"
                continue-button-text="Remove"
                :continue-action="removeFromProject"
                @close-modal="projectToLeave = undefined"
            >
                <template #confirmation>
                    <div class="my-4 space-y-2" data-test="remove-from-project-confirmation">
                        <p>
                            They lose access to <strong>{{ projectToLeave?.name }}</strong> on FLIP.
                            Its models and history stay.
                        </p>
                        <p v-if="projectToLeave?.hasTrustImaging" data-test="trust-imaging-warning">
                            <strong>This does not remove them from the project's XNAT at each trust.</strong>
                            Ask each trust to remove them there, or disable the user to block their XNAT sign-in.
                        </p>
                    </div>
                </template>
            </AiConfirmModal>
        </Dialog>
    </TransitionRoot>
</template>

<script setup lang="ts">
import { Dialog, DialogTitle, TransitionChild, TransitionRoot } from "@headlessui/vue";
import { computed, reactive, ref, watch } from "vue";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiDialogOverlay from "@/components/AiDialogOverlay/AiDialogOverlay.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import { IRole, TRUST_ADMIN_ROLE_NAME } from "@/services/role-service";
import { ITrustResponse } from "@/services/trust-service";
import { deleteUser,
    IUser,
    IUserProject,
    removeUserFromProject,
    resetUserMfa,
    resetUserPassword,
    updateUserDisabledState,
    updateUserProfile,
    updateUserRoles } from "@/services/user-service";
import { useAuthStore } from "@/store/auth";
import { useErrorStore } from "@/store/error";
import { Snackbar } from "@/utils/snackbar";

import RoleSelect from "./RoleSelect.vue";
import UserProjects from "./UserProjects.vue";

/**
 * Everything an admin can change about one user: profile, role, project
 * membership and the account-level Danger Zone. The Admin Users page shows the
 * user read-only and opens this to edit.
 *
 * Profile and role are edited on a draft and saved together by Update User.
 * Removing from a project and the Danger Zone actions each confirm and apply at
 * once; `changed` then asks the page to reload what it shows.
 */
const props = defineProps<{
    show: boolean;
    user: IUser;
    roles: IRole[];
    trusts: ITrustResponse[];
    /** Undefined while loading. */
    projects?: IUserProject[];
}>();

const emit = defineEmits<{
    close: [];
    /** Profile or role saved. */
    saved: [];
    /** Disabled state or project membership changed. */
    changed: [];
    deleted: [];
}>();

const authStore = useAuthStore();
const errorStore = useErrorStore();

const draft = reactive({
    name: "",
    organisation: "",
    roleId: undefined as string | undefined,
    trustId: null as string | null
});

const resetDraft = () => {
    draft.name = props.user.name;
    draft.organisation = props.user.organisation;
    draft.roleId = props.user.roles?.[0]?.id;
    draft.trustId = props.user.trustAdminOf?.id ?? null;
};

// A fresh draft each time the drawer opens. A reload of the same user (after a project
// removal, say) keeps what is being typed.
watch([() => props.show, () => props.user.id], ([show]) => {
    if (show) {
        resetDraft();
    }
}, { immediate: true });

const selectedRole = computed(() => props.roles.find(role => role.id === draft.roleId));
const trustAdminSelected = computed(() => selectedRole.value?.rolename === TRUST_ADMIN_ROLE_NAME);
// Only a Trust Admin carries a trust; any other role is saved with none.
const trustToSave = computed(() => (trustAdminSelected.value ? draft.trustId : null));

const trustToConfirm = computed(() => {
    const trust = props.trusts.find(candidate => candidate.id === trustToSave.value);

    return trust?.code ? `${trust.name} (${trust.code})` : trust?.name ?? "";
});

const profileDirty = computed(() =>
    draft.name !== props.user.name || draft.organisation !== props.user.organisation);
const rolesDirty = computed(() =>
    draft.roleId !== props.user.roles?.[0]?.id || trustToSave.value !== (props.user.trustAdminOf?.id ?? null));
const canSave = computed(() =>
    (profileDirty.value || rolesDirty.value) && !(trustAdminSelected.value && !draft.trustId));

const saving = ref(false);
const dialogTrustAdmin = ref(false);
const dialogDisable = ref(false);
const dialogEnable = ref(false);
const dialogDelete = ref(false);
const deletingUser = ref(false);
const dialogResetPassword = ref(false);
const dialogResetMfa = ref(false);
const projectToLeave = ref<IUserProject>();
const removingFromProject = ref(false);

const closeDrawer = () => {
    emit("close");
};

// Giving someone a trust's decisions is confirmed first, with their organisation and email
// beside the trust: organisation is free text, so nothing else ties the two together.
const saveUser = async () => {
    if (!canSave.value || saving.value) return;
    if (rolesDirty.value && trustToSave.value) {
        dialogTrustAdmin.value = true;

        return;
    }
    await applySave();
};

const applySave = async () => {
    if (!canSave.value || saving.value) return;
    saving.value = true;

    try {
        if (profileDirty.value) {
            await updateUserProfile(props.user.id, {
                name: draft.name,
                organisation: draft.organisation
            });
        }
        if (rolesDirty.value) {
            await updateUserRoles(props.user.id, draft.roleId ? [draft.roleId] : [], trustToSave.value);
        }
        Snackbar.success({
            text: "The user has been updated.",
            title: "User updated"
        });
        emit("saved");
        closeDrawer();
    } catch {
        Snackbar.error({
            text: "The user could not be updated, please try again.",
            title: "Update failed"
        });
    } finally {
        saving.value = false;
        dialogTrustAdmin.value = false;
    }
};

const disableUser = async () => {
    dialogDisable.value = false;
    await updateUserState(true, "disabled");
};

const enableUser = async () => {
    dialogEnable.value = false;
    await updateUserState(false, "enabled");
};

const updateUserState = async (disabled: boolean, outcome: "disabled" | "enabled") => {
    try {
        await updateUserDisabledState(props.user.id, { disabled });
        emit("changed");
        Snackbar.success({
            text: `The user has been ${outcome}.`,
            title: `User ${outcome}`
        });
    } catch {
        Snackbar.error({
            text: "There was an error, please try again.",
            title: "User not updated"
        });
        errorStore.setError();
    }
};

// The hub explains a refused delete (still enabled, owns a project, is a Trust Admin) with a 409; show it verbatim.
const refusal = (error: unknown): string | undefined => {
    const response = (error as { response?: { status?: number, data?: { detail?: unknown } } })?.response;

    return response?.status === 409 && typeof response.data?.detail === "string" ? response.data.detail : undefined;
};

const deleteSelectedUser = async () => {
    deletingUser.value = true;

    try {
        await deleteUser(props.user.id);
        Snackbar.success({
            text: "The user has been deleted.",
            title: "User deleted"
        });
        emit("deleted");
    } catch (error) {
        Snackbar.error({
            text: refusal(error) ?? "There was an error deleting the user, please try again.",
            title: "User not deleted"
        });
        // A failure after the hub's own cleanup can still have removed the account; show what is there now.
        emit("changed");
    } finally {
        deletingUser.value = false;
        dialogDelete.value = false;
    }
};

// flip-api picks the flow: a user who never finished signing in gets their
// invite re-sent, anyone else a reset email. A backend without admin resets
// disables the button and says so. The tooltip
// sits on AiButton's wrapper, so it still shows on the disabled button.
const resetPasswordTooltip = authStore.capabilities.adminResetPassword
    ? ""
    : "Not available with this sign-in backend";

const resetPassword = async () => {
    dialogResetPassword.value = false;

    try {
        await resetUserPassword(props.user.id);
        Snackbar.success({
            text: "The user has been emailed a way to set a new password.",
            title: "Password reset"
        });
    } catch {
        Snackbar.error({
            text: "There was an error resetting the password, please try again.",
            title: "Password not reset"
        });
        errorStore.setError();
    }
};

const resetMfa = async () => {
    dialogResetMfa.value = false;

    try {
        await resetUserMfa(props.user.id);
        Snackbar.success({
            text: "The user's authenticator has been cleared. They will enrol a new one on next sign-in.",
            title: "MFA reset"
        });
    } catch {
        Snackbar.error({
            text: "There was an error resetting MFA, please try again.",
            title: "MFA reset failed"
        });
        errorStore.setError();
    }
};

const removeFromProject = async () => {
    const project = projectToLeave.value;
    if (!project) return;
    removingFromProject.value = true;

    try {
        await removeUserFromProject(props.user.id, project.id);
        Snackbar.success({
            text: `The user no longer has access to "${project.name}".`,
            title: "Removed from project"
        });
        emit("changed");
    } catch (error) {
        Snackbar.error({
            text: refusal(error) ?? "The user could not be removed from the project, please try again.",
            title: "Not removed"
        });
    } finally {
        removingFromProject.value = false;
        projectToLeave.value = undefined;
    }
};
</script>
