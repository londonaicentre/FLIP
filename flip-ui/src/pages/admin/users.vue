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

﻿<!-- eslint-disable vue/multi-word-component-names -->
<route lang="yaml">
    name: User Management
</route>

<template>
    <!-- Framed like the Projects/Models views: page gutters around a bordered rounded
         box. The box's overflow clipping and white canvas are load-bearing; it has no
         shadow or ring chrome. -->
    <div data-test="admin-page-gutter" class="w-full h-full p-4 pt-3 md:p-8 md:pt-5">
        <div data-test="users-shell" class="flex w-full h-full overflow-hidden bg-white border border-gray-200 rounded-xl dark:bg-dark-canvas dark:border-dark-border">
            <!-- LEFT RAIL — searchable user list. Below lg only one pane renders at a
                 time (drill-in): the full-width list, or the detail after a row tap.
                 On lg+ it sits beside the detail at 384px, shrinking down to a 240px floor. -->
            <div
                data-test="user-list-rail"
                class="flex-col shrink min-w-[15rem] h-full bg-white lg:border-r border-gray-200 w-full lg:w-96 dark:bg-dark-surface dark:border-dark-border"
                :class="mobileDetailOpen ? 'hidden lg:flex' : 'flex'"
            >
                <div class="flex items-center gap-3 px-4 py-3 border-b border-gray-200 dark:border-dark-border">
                    <h1 class="flex-grow text-lg font-semibold text-gray-900 font-heading dark:text-gray-100">
                        Users
                    </h1>
                    <AiButton
                        light
                        data-test="register-user-btn"
                        aria-label="Register User"
                        tooltip="Register User"
                        @click="showRegisterUserModal = true"
                    >
                        <icon-ph-user-plus class="w-4 h-4 lg:mr-1.5" />
                        <span class="hidden lg:inline">Register User</span>
                    </AiButton>
                </div>
                <div class="px-4 py-3 border-b border-gray-100 dark:border-dark-border">
                    <AiSearch
                        v-model="search"
                        data-test="user-search"
                        placeholder="Search by name, email, org or role"
                    />
                </div>
                <div class="flex-grow min-h-0 overflow-y-auto">
                    <div v-if="!userData?.data" class="p-4 space-y-3" data-test="user-list-loading">
                        <AiSkeleton v-for="n in 6" :key="n" class="w-full h-12" />
                    </div>
                    <ul v-else-if="filteredUsers.length" class="py-1">
                        <li
                            v-for="row in filteredUsers"
                            :key="row.id"
                            data-test="user"
                            class="flex items-center gap-3 px-4 py-2.5 min-h-[60px] cursor-pointer transition border-l-[3px]"
                            :class="row.id === selectedUser?.id
                                ? 'border-primary-500 bg-primary-100 dark:bg-primary-900/40'
                                : 'border-transparent hover:bg-gray-50 dark:hover:bg-dark-canvas'"
                            @click="openUser(row)"
                        >
                            <UserAvatar
                                :name="row.name"
                                :email="row.email"
                                :role-name="row.roles?.[0]?.rolename"
                                :size="36"
                            />
                            <div class="min-w-0 grow">
                                <div class="flex items-center gap-2">
                                    <span class="text-sm font-semibold text-gray-900 truncate dark:text-gray-100">
                                        {{ row.name || row.email }}
                                    </span>
                                    <span
                                        v-if="row.isDisabled"
                                        class="flex-shrink-0 rounded-full bg-red-100 px-1.5 py-px text-xs font-bold text-red-800 dark:bg-red-900/50 dark:text-red-200"
                                    >
                                        Disabled
                                    </span>
                                </div>
                                <!-- gray-500 is 4.41:1 on the selected primary-100 row; gray-600 keeps AA. -->
                                <div
                                    data-test="user-organisation"
                                    class="text-note truncate"
                                    :class="row.id === selectedUser?.id
                                        ? 'text-gray-600 dark:text-gray-300'
                                        : 'text-gray-500 dark:text-gray-300'"
                                >
                                    {{ row.organisation || "—" }}
                                </div>
                            </div>
                            <RoleBadge
                                v-if="row.roles?.[0]?.rolename"
                                :role-name="row.roles[0].rolename"
                                :suffix="row.trustAdminOf?.code ?? row.trustAdminOf?.name"
                                dense
                                class="flex-shrink-0"
                            />
                            <icon-ph-caret-right
                                class="w-4 h-4 text-gray-400 dark:text-gray-300 shrink-0 lg:hidden"
                                aria-hidden="true"
                            />
                        </li>
                    </ul>
                    <div v-else class="p-8 text-sm text-center text-gray-500 dark:text-gray-300">
                        {{ search ? "No users match your search." : "There are no users to show" }}
                    </div>
                </div>
                <div class="border-t border-gray-200 dark:border-dark-border">
                    <p
                        v-if="userData?.data"
                        class="px-4 pt-2 text-xs text-gray-500 dark:text-gray-300"
                        data-test="user-count"
                    >
                        {{ countSummary }}
                    </p>
                    <AiPagination
                        :total-pages="userData?.totalPages ?? 1"
                        :current-page="userData?.page ?? 1"
                        slim
                        @page-update="updateUserList"
                    />
                </div>
            </div>

            <!-- RIGHT PANE — the selected user, read-only; Edit User opens the drawer -->
            <div
                data-test="user-detail-pane"
                class="flex-col flex-grow min-w-0 overflow-hidden"
                :class="mobileDetailOpen ? 'flex' : 'hidden lg:flex'"
            >
                <template v-if="selectedUser">
                    <div
                        data-test="detail-back-header"
                        class="flex items-center px-2 border-b border-gray-200 dark:border-dark-border lg:hidden"
                    >
                        <button
                            type="button"
                            data-test="back-to-users-btn"
                            aria-label="Back to user list"
                            class="flex items-center min-h-[44px] px-2 text-base font-semibold text-primary-500 dark:text-primary-200 transition hover:text-primary-800 dark:hover:text-primary-100"
                            @click="mobileDetailOpen = false"
                        >
                            <icon-mdi-chevron-left class="w-6 h-6" />
                            Users
                        </button>
                    </div>
                    <div class="flex items-center gap-4 px-4 py-4 border-b border-gray-200 md:px-6 dark:border-dark-border">
                        <UserAvatar
                            :name="selectedUser.name"
                            :email="selectedUser.email"
                            :role-name="selectedUser.roles?.[0]?.rolename"
                            :size="48"
                        />
                        <div class="min-w-0 grow">
                            <h2
                                class="text-xl font-semibold text-gray-900 truncate dark:text-gray-100"
                                data-test="selected-user-name"
                            >
                                {{ selectedUser.name }}
                            </h2>
                            <p class="text-sm text-gray-500 truncate dark:text-gray-300">
                                {{ selectedUser.organisation }} ·
                                <span data-test="selected-user-email">{{ selectedUser.email }}</span>
                            </p>
                            <!-- Mobile: the pill drops under the name so nothing shares a
                                 non-wrapping row with the truncating title. -->
                            <span
                                class="mt-1 inline-flex lg:hidden items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold"
                                :class="statusPillClasses"
                                data-test="user-status-mobile"
                            >
                                <span
                                    class="w-1.5 h-1.5 rounded-full"
                                    :class="selectedUser.isDisabled ? 'bg-red-600' : 'bg-green-600'"
                                />
                                {{ selectedUser.isDisabled ? "Disabled" : "Active" }}
                            </span>
                        </div>
                        <span
                            class="hidden lg:inline-flex flex-shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold"
                            :class="statusPillClasses"
                            data-test="user-status"
                        >
                            <span
                                class="w-1.5 h-1.5 rounded-full"
                                :class="selectedUser.isDisabled ? 'bg-red-600' : 'bg-green-600'"
                            />
                            {{ selectedUser.isDisabled ? "Disabled" : "Active" }}
                        </span>
                        <AiButton
                            light
                            data-test="edit-user-btn"
                            aria-label="Edit User"
                            tooltip="Edit User"
                            @click="editOpen = true"
                        >
                            <icon-ph-pencil-simple class="lg:mr-2" />
                            <span class="hidden lg:inline">Edit User</span>
                        </AiButton>
                    </div>
                    <div class="flex flex-col overflow-y-auto grow">
                        <div class="p-6 space-y-2 border-b border-gray-100 dark:border-dark-border">
                            <h3 class="text-base font-bold text-gray-900 dark:text-gray-100">
                                Role
                            </h3>
                            <div v-if="selectedUser.roles?.[0]" class="flex flex-wrap items-center gap-2" data-test="selected-user-role">
                                <RoleBadge
                                    :role-name="selectedUser.roles[0].rolename"
                                    :suffix="selectedUser.trustAdminOf?.code ?? selectedUser.trustAdminOf?.name"
                                />
                                <span class="text-sm text-gray-600 dark:text-gray-300">
                                    {{ selectedUser.roles[0].roledescription }}
                                </span>
                            </div>
                            <p v-else class="text-sm text-gray-500 dark:text-gray-300">
                                This user has no role.
                            </p>
                        </div>
                        <div class="p-6 space-y-3">
                            <div class="flex items-baseline gap-2">
                                <h3 class="text-base font-bold text-gray-900 dark:text-gray-100">
                                    Projects
                                </h3>
                                <template v-if="userProjects">
                                    <span
                                        data-test="user-project-count"
                                        class="rounded-full bg-gray-100 px-2 py-px text-xs font-bold text-gray-700 dark:bg-dark-raised dark:text-gray-200"
                                    >
                                        {{ userProjects.length }}
                                    </span>
                                    <span
                                        v-if="userProjects.length"
                                        data-test="user-owned-project-count"
                                        class="text-sm text-gray-500 dark:text-gray-300"
                                    >
                                        Owner of {{ ownedProjectCount }}
                                    </span>
                                </template>
                            </div>
                            <!-- Keyed by user so a newly selected user's list starts on its first page. -->
                            <UserProjects :key="selectedUser.id" :projects="userProjects" :page-size="6" />
                        </div>
                    </div>
                </template>
                <div v-else class="flex items-center justify-center h-full p-8">
                    <p class="text-sm text-gray-500 dark:text-gray-300">
                        Select a user or register a new user to begin.
                    </p>
                </div>
            </div>
        </div>
    </div>
    <RegisterUserModal
        title="Register User"
        :dialog="showRegisterUserModal"
        :roles="allRoles?.roles ?? []"
        :trusts="trusts ?? []"
        @close-modal="showRegisterUserModal = false"
        @on-success="refreshUsers()"
    />
    <EditUserDrawer
        v-if="selectedUser"
        :show="editOpen"
        :user="selectedUser"
        :roles="allRoles?.roles ?? []"
        :trusts="trusts ?? []"
        :projects="userProjects"
        @close="editOpen = false"
        @saved="refreshUsers()"
        @changed="refreshUsers()"
        @deleted="onUserDeleted()"
    />
</template>

<script setup lang="ts">
import useSWRV from "swrv";
import { computed, onBeforeMount, ref } from "vue";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiPagination from "@/components/AiPagination/AiPagination.vue";
import AiSearch from "@/components/AiSearch/AiSearch.vue";
import AiSkeleton from "@/components/AiSkeleton/AiSkeleton.vue";
import EditUserDrawer from "@/partials/users/EditUserDrawer.vue";
import RegisterUserModal from "@/partials/users/RegisterUserModal.vue";
import RoleBadge from "@/partials/users/RoleBadge.vue";
import UserAvatar from "@/partials/users/UserAvatar.vue";
import UserProjects from "@/partials/users/UserProjects.vue";
import { routeChange } from "@/router";
import { apiPath } from "@/services/api-path";
import { getRoles } from "@/services/role-service";
import { getTrustStatuses } from "@/services/trust-service";
import { getUserProjects, getUsers, IUser } from "@/services/user-service";
import { useAuthStore } from "@/store/auth";
import { useErrorStore } from "@/store/error";
import { canAccessRoute } from "@/utils/route-validator";

const authStore = useAuthStore();
const errorStore = useErrorStore();
const pageSize = 20;
const pageNumber = ref(1);
const search = ref("");
const selectedUser = ref<IUser>();
// Which pane shows below lg (drill-in). Back keeps selectedUser so a resize
// to desktop still shows the editor; at lg+ both panes render regardless.
const mobileDetailOpen = ref(false);
const showRegisterUserModal = ref(false);
const editOpen = ref(false);

onBeforeMount(async () => {
    if(!(await canAccessRoute(authStore, ["CanManageUsers"]))){
        errorStore.setError();

        routeChange.viewProjects();
    }
});

const { data: userData, mutate: userMutate } = useSWRV(
    () =>
        `/users?pageNumber=${pageNumber.value}&pageSize=${pageSize}`,
    getUsers,
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

const { data: allRoles } = useSWRV(
    () =>
        "/roles",
    getRoles,
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

// The trusts a Trust Admin can be given (FLIP#1258).
const { data: trusts } = useSWRV(
    () =>
        "/trust",
    getTrustStatuses,
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

// The selected user's projects, for the read-only view and the edit drawer. No key, no request.
const userProjectsKey = computed(() => selectedUser.value && apiPath`/users/${selectedUser.value.id}/projects`);
const { data: userProjectsData, mutate: userProjectsMutate } = useSWRV(
    () => userProjectsKey.value,
    async (url: string) => ({
        url,
        projects: await getUserProjects(url)
    }),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);
// swrv keeps the previous key's data until the new key's request succeeds, so a list is shown
// only for the user it was fetched for: the drawer's Remove acts on the selected user.
const userProjects = computed(() =>
    userProjectsData.value?.url === userProjectsKey.value ? userProjectsData.value?.projects : undefined);

// Search filters the loaded page client-side — the hub's /users endpoint has no
// search parameter. The handoff calls for server-side search only past ~200 users.
const filteredUsers = computed<IUser[]>(() => {
    const users = userData.value?.data ?? [];
    const query = search.value.trim().toLowerCase();
    if (!query) {
        return users;
    }

    return users.filter((user) =>
        [user.name, user.email, user.organisation, user.roles?.[0]?.rolename].some(
            (field) => (field ?? "").toLowerCase().includes(query)
        )
    );
});

const countSummary = computed(() => {
    const page = userData.value;
    if (!page?.data) {
        return "";
    }
    if (search.value.trim()) {
        return `${filteredUsers.value.length} of ${page.data.length} on this page match`;
    }
    const total = page.totalRecords ?? page.data.length;
    if (!page.data.length) {
        return `0 of ${total}`;
    }
    const start = ((page.page ?? 1) - 1) * (page.pageSize || pageSize) + 1;
    const end = start + page.data.length - 1;

    return `${start}–${end} of ${total}`;
});

const updateUserList = (newPageNumber: number) => {
    pageNumber.value = newPageNumber;
};

const setSelectedUser = (user: IUser) => {
    selectedUser.value = {
        ...user,
        roles: user.roles ?? [] // Ensure it's not undefined
    };
};

const openUser = (user: IUser) => {
    setSelectedUser(user);
    mobileDetailOpen.value = true;
};

const ownedProjectCount = computed(() => (userProjects.value ?? []).filter(project => project.isOwner).length);

// Tailwind classes shared by the mobile and desktop status pills.
const statusPillClasses = computed(() =>
    selectedUser.value?.isDisabled
        ? "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-200"
        : "bg-green-100 text-green-800 dark:bg-green-900/40 dark:text-green-200");

const onUserDeleted = async () => {
    editOpen.value = false;
    selectedUser.value = undefined;
    mobileDetailOpen.value = false;
    await userMutate();
};

const refreshUsers = async () => {
    const previous = selectedUser.value;

    await Promise.all([userMutate(), userProjectsMutate()]);

    if (!previous) return;

    const newSelectedUser =
        userData.value?.data.find((user) => user.id === previous.id);
    if (newSelectedUser) {
        setSelectedUser(newSelectedUser);
    } else {
        editOpen.value = false;
        selectedUser.value = undefined;
        mobileDetailOpen.value = false;
    }
};
</script>
