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
    <div>
        <Transition
            name="fade"
            mode="out-in"
        >
            <AiLoader v-if="!results || submitting" class="py-8" />
            <!-- Some queried trusts failed and the rest have not answered yet. The count shows beside the loader:
            a trust that is offline never answers, and a bare loader would then never end. -->
            <div v-else-if="waitingForTrusts" data-test="waiting-for-trusts-message">
                <AiLoader class="py-8" />
                <p class="mt-2 text-lg text-gray-500 dark:text-gray-300">
                    {{ failedTrustIds.size }} of {{ queriedTrustIds.length }} trusts could not run the query. Waiting
                    for the others; if one stays offline, ask your FLIP administrator to check it.
                </p>
            </div>
            <div v-else-if="results.trustsResults.length">
                <div
                    data-test="chart-grid"
                    class="grid gap-4 grid-cols-[repeat(auto-fill,minmax(min(100%,420px),1fr))]"
                >
                    <div
                        v-for="chartResults in results.trustsResults"
                        :key="chartResults.name"
                        data-test="chart-card"
                        class="relative aspect-[4/3] overflow-hidden bg-white
                        border border-gray-200 rounded-xl dark:bg-dark-canvas dark:border-dark-border"
                    >
                        <div class="h-full p-4">
                            <AiChart :data="chartResults" class="" />
                        </div>
                    </div>
                </div>
            </div>
            <div v-else data-test="no-results-message">
                <div class="py-4">
                    <div>
                        <!-- Records but no series: results stored before the charts were
                        limited to the age, sex and modality distributions. -->
                        <p
                            v-if="results.recordCount > 0"
                            data-test="no-charts-message"
                            class="mt-2 text-lg text-gray-500 dark:text-gray-300"
                        >
                            No charts are available for these results.
                        </p>
                        <!-- No trust answered and every queried trust failed: the query was never counted,
                        so the record count is not the reason (#1699). Until then the loader shows. -->
                        <p
                            v-else-if="noTrustAnswered && results.trustFailed?.length"
                            data-test="trusts-failed-message"
                            class="mt-2 text-lg text-gray-500 dark:text-gray-300"
                        >
                            No results can be shown as no trust could run the query. Ask your FLIP
                            administrator to check the trusts, then run the query again.
                        </p>
                        <p v-else class="mt-2 text-lg text-gray-500 dark:text-gray-300">
                            No results can be shown as your query did not return enough records.
                            Please expand your search.
                        </p>
                    </div>
                </div>
            </div>
        </Transition>
    </div>
</template>

<script lang="ts" setup>
import { whenever } from "@vueuse/core";
import useSWRV from "swrv";
import { computed, ref, watch } from "vue";

import AiChart from "@/components/AiChart/AiCohortChart.vue";
import AiLoader from "@/components/AiLoader/AiLoader.vue";
import { apiPath } from "@/services/api-path";
import { getOMOPResults, IOmopCohortResults } from "@/services/cohort-query-service";
import { useProjectStore } from "@/store/project";

interface IProps {
    submitting?: boolean;
}

withDefaults(defineProps<IProps>(), { submitting: false });

const projectStore = useProjectStore();

const results = ref<IOmopCohortResults | null>();

// True when no trust posted a count or an error for the query.
const noTrustAnswered = computed(() =>
    !Object.keys(results.value?.trustRecordCounts ?? {}).length
    && !Object.keys(results.value?.trustErrors ?? {}).length);

const failedTrustIds = computed(() => new Set<string>(results.value?.trustFailed ?? []));
const queriedTrustIds = computed<string[]>(() => projectStore.project?.query?.queriedTrustIds ?? []);

// A trust failed and none has answered or has anything to plot, but other trusts the query went to are still
// running: the hub answers as soon as one trust fails, so the loader stays until every queried trust has answered
// or failed. Queries from before #519 carry no queried trusts, and then the failure is shown at once.
const waitingForTrusts = computed(() =>
    noTrustAnswered.value && !results.value?.trustsResults?.length && failedTrustIds.value.size > 0
        && queriedTrustIds.value.some(id => !failedTrustIds.value.has(id)));

const { data } = useSWRV(
    () =>
    {
        const queryId = projectStore.project?.query?.id;

        return queryId ? apiPath`/cohort/${queryId}` : "";
    },
    getOMOPResults,
    {
        // If errored (query not created yet), try again in a second.
        errorRetryInterval: 1_000,
        // Poll for new results every 10 seconds.
        refreshInterval: projectStore.project?.status !== "UNSTAGED" ? 0 : 10_000
    });

whenever(data, () => {
    results.value = data.value;
}, { immediate: true });

// Drop cached results when the query id changes so a re-run starts from the
// loader state instead of leaving stale plots on screen while SWRV waits for
// the first poll of the new query.
watch(() => projectStore.project?.query?.id, (newId, oldId) => {
    if (newId !== oldId) {
        results.value = undefined;
    }
});
</script>
