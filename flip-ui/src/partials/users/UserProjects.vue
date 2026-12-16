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
    <div class="space-y-3" data-test="user-projects">
        <div v-if="!projects" class="space-y-2" data-test="user-projects-loading">
            <AiSkeleton v-for="n in 3" :key="n" class="w-full h-10" />
        </div>
        <p
            v-else-if="!projects.length"
            class="text-sm text-gray-500 dark:text-gray-300"
            data-test="user-projects-empty"
        >
            This user is not a member of any project.
        </p>
        <template v-else>
            <ul class="border border-gray-200 divide-y divide-gray-100 rounded-md dark:border-dark-border dark:divide-dark-border">
                <li
                    v-for="project in pageOfProjects"
                    :key="project.id"
                    class="flex items-center gap-3 px-4 min-h-[40px]"
                    data-test="user-project"
                >
                    <span
                        v-if="removable"
                        class="text-sm font-semibold text-gray-900 truncate grow dark:text-gray-100"
                    >
                        {{ project.name }}
                    </span>
                    <router-link
                        v-else
                        :to="`/project/${project.id}`"
                        class="text-sm font-semibold truncate text-primary-600 grow hover:underline dark:text-primary-200"
                    >
                        {{ project.name }}
                    </router-link>
                    <span
                        v-if="project.isOwner && !removable"
                        class="rounded-full bg-gray-100 px-2 py-px text-xs font-bold text-gray-700 dark:bg-dark-raised dark:text-gray-200"
                    >
                        Owner
                    </span>
                    <span class="w-20 text-sm text-right text-gray-500 dark:text-gray-300">
                        {{ STATUS_LABEL[project.status] }}
                    </span>
                    <template v-if="removable">
                        <span
                            v-if="project.isOwner"
                            class="w-24 text-sm text-right text-gray-500 dark:text-gray-300"
                        >
                            Owner
                        </span>
                        <button
                            v-else
                            type="button"
                            data-test="remove-from-project-btn"
                            :aria-label="`Remove from ${project.name}`"
                            class="inline-flex items-center justify-end w-24 text-sm font-semibold text-red-600 rounded dark:text-red-400 hover:underline focus:outline-none focus:ring-1 focus:ring-red-500"
                            @click="emit('remove', project)"
                        >
                            <icon-mdi-close class="mr-1" aria-hidden="true" />
                            Remove
                        </button>
                    </template>
                </li>
            </ul>
            <div v-if="totalPages > 1" class="flex items-center justify-between">
                <span class="text-xs text-gray-500 dark:text-gray-300" data-test="user-projects-range">
                    {{ firstShown }}–{{ lastShown }} of {{ projects.length }}
                </span>
                <AiPagination
                    class="w-56"
                    :total-pages="totalPages"
                    :current-page="currentPage"
                    slim
                    @page-update="(target: number) => page = target"
                />
            </div>
        </template>
    </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";

import AiPagination from "@/components/AiPagination/AiPagination.vue";
import AiSkeleton from "@/components/AiSkeleton/AiSkeleton.vue";
import { ProjectStatus } from "@/services/project-service";
import { IUserProject } from "@/services/user-service";

/**
 * The projects a user owns or is a member of, a page at a time. Read-only it
 * links each project; `removable` swaps the link for a Remove button on every
 * project the user does not own.
 */
const props = withDefaults(
    defineProps<{
        /** Undefined while loading. */
        projects?: IUserProject[];
        pageSize: number;
        removable?: boolean;
    }>(),
    {
        projects: undefined,
        removable: false
    }
);

const emit = defineEmits<{ remove: [project: IUserProject] }>();

// The Projects page calls an unstaged project a draft.
const STATUS_LABEL: Record<ProjectStatus, string> = {
    APPROVED: "Approved",
    STAGED: "Staged",
    UNSTAGED: "Draft"
};

const page = ref(1);
const totalPages = computed(() => Math.ceil((props.projects?.length ?? 0) / props.pageSize));
// Removing the last row of the last page leaves the page number past the end.
const currentPage = computed(() => Math.min(page.value, Math.max(totalPages.value, 1)));
const firstShown = computed(() => (currentPage.value - 1) * props.pageSize + 1);
const lastShown = computed(() => Math.min(currentPage.value * props.pageSize, props.projects?.length ?? 0));
const pageOfProjects = computed(() => (props.projects ?? []).slice(firstShown.value - 1, lastShown.value));
</script>
