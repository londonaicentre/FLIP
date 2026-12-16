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

<!-- eslint-disable vue/multi-word-component-names -->
<route lang="yaml">
    name: Cohort query
</route>

<template>
    <div class="flex flex-col w-full h-full">
        <div class="flex flex-col flex-1 min-w-0 overflow-y-auto">
            <header class="px-8 pt-4">
                <router-link
                    v-if="project"
                    :to="`/project/${project.id}`"
                    class="text-xs font-semibold text-gray-500 hover:text-primary-500 dark:text-gray-300 dark:hover:text-primary-300"
                >
                    {{ project.name }}
                </router-link>
                <div class="flex items-center justify-between gap-4 mt-2">
                    <h1 class="text-3xl font-semibold font-heading mt-1 text-gray-900 dark:text-gray-100">
                        <span class="text-primary-600 underline decoration-4 decoration-primary-500/60 underline-offset-8 dark:text-white">Cohort</span>
                        <span class="ml-2">query</span>
                    </h1>
                    <!-- Once a trust has a usable cohort the next step is staging, so the primary slot
                         becomes "Next: stage project" and Run steps down to "Re-run query". It does not
                         wait for every trust: one still running, or one that never answers, is simply
                         not offered on the staging card. -->
                    <div
                        v-if="!queryLocked && !isViewer"
                        class="flex flex-wrap items-center justify-end gap-3 shrink-0"
                    >
                        <span
                            v-if="canStage"
                            data-test="stage-ready-status"
                            class="inline-flex items-center gap-1.5 text-sm font-semibold text-emerald-700 dark:text-emerald-300"
                        >
                            <icon-ph-check-circle-fill class="w-4 h-4" aria-hidden="true" />
                            {{ readyLine }}
                        </span>
                        <button
                            type="submit"
                            form="cohort-query-form"
                            :disabled="formSubmitting"
                            data-test="view-cohort-query-results-btn"
                            :class="[
                                'inline-flex items-center gap-2 px-4 py-2 text-sm font-semibold rounded-lg shadow-sm transition-colors shrink-0',
                                'focus:outline-none focus:ring-2 focus:ring-offset-2 dark:focus:ring-offset-dark-canvas disabled:opacity-60 disabled:cursor-not-allowed',
                                canStage ? reRunClasses : runClasses
                            ]"
                        >
                            <svg
                                v-if="formSubmitting"
                                class="w-4 h-4 text-white animate-spin"
                                xmlns="http://www.w3.org/2000/svg"
                                fill="none"
                                viewBox="0 0 24 24"
                            >
                                <circle
                                    class="opacity-25"
                                    cx="12"
                                    cy="12"
                                    r="10"
                                    stroke="currentColor"
                                    stroke-width="4"
                                />
                                <path
                                    class="opacity-75"
                                    fill="currentColor"
                                    d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                                />
                            </svg>
                            <icon-ph-arrow-counter-clockwise v-else-if="canStage" class="w-4 h-4" aria-hidden="true" />
                            <icon-ph-play-fill v-else class="w-4 h-4" aria-hidden="true" />
                            {{ canStage ? "Re-run query" : "Run on all trusts" }}
                        </button>
                        <router-link
                            v-if="canStage && project"
                            :to="{ path: `/project/${project.id}`, hash: `#${PROJECT_STAGING_ANCHOR}` }"
                            data-test="next-stage-project-btn"
                            class="inline-flex items-center gap-2 px-4 py-2 text-sm font-semibold rounded-lg shadow-sm
                                   transition-colors shrink-0 text-white bg-primary-500 hover:bg-primary-400
                                   focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-primary-500
                                   dark:text-primary-100 dark:hover:bg-primary-600 dark:focus:ring-primary-400
                                   dark:focus:ring-offset-dark-canvas"
                        >
                            Next: stage project
                            <icon-ph-arrow-right class="w-4 h-4" aria-hidden="true" />
                        </router-link>
                    </div>
                </div>
                <p class="max-w-3xl mt-2 text-sm text-gray-600 dark:text-gray-300">
                    {{ description }}
                </p>
            </header>
            <div class="px-8 pt-4 pb-8">
                <CohortQuery
                    @update-project="updateProject"
                    @submitting-change="formSubmitting = $event"
                />
            </div>
        </div>
    </div>
</template>

<script lang="ts" setup>
import { storeToRefs } from "pinia";
import { computed, ref } from "vue";

import { usePermissions } from "@/composables/usePermissions";
import CohortQuery from "@/partials/cohort-query/CohortQuery.vue";
import { useProjectStore } from "@/store/project";
import { PROJECT_STAGING_ANCHOR, stageableTrustIds } from "@/utils/cohort/query";

const projectStore = useProjectStore();
const { project } = storeToRefs(projectStore);
const { isViewer } = usePermissions();

const formSubmitting = ref(false);
const queryLocked = computed(() => projectStore.project?.status !== "UNSTAGED");

// Trusts with a usable cohort from the last run: the ones the staging card will offer. The project
// store is refreshed every few seconds, so this grows as trusts answer.
const readyTrustIds = computed(() => stageableTrustIds(project?.value?.query) ?? []);

// Run is the primary action until there is something to stage; then it steps down to a secondary "Re-run query".
const runClasses = "text-white bg-[#e51170] hover:bg-[#c50f60] focus:ring-[#e51170]";
const reRunClasses = [
    "text-primary-600 bg-white hover:bg-primary-100 ring-1 ring-primary-200 focus:ring-primary-500",
    "dark:text-gray-100 dark:bg-dark-raised dark:hover:bg-dark-surface dark:ring-dark-border-strong"
].join(" ");

// Hidden while a run is in flight: until the project reloads, the store still holds the previous query.
const canStage = computed(() => !formSubmitting.value && readyTrustIds.value.length > 0);

const readyLine = computed(() => {
    const ready = readyTrustIds.value.length;
    const queried = project?.value?.query?.queriedTrustIds?.length ?? 0;

    return queried >= ready
        ? `${ready} of ${queried} ${queried === 1 ? "trust" : "trusts"} ready`
        : `${ready} ${ready === 1 ? "trust" : "trusts"} ready`;
});

const description = computed(() => queryLocked.value
    ? "This query is now locked and can not be edited as the project has been staged."
    : "Edit the OMOP query on the left. Each participating trust runs it locally and streams back its cohort count — only aggregated data leaves the trust."
);

const emit = defineEmits(["UpdateProject"]);

const updateProject = () => {
    emit("UpdateProject");
};
</script>
