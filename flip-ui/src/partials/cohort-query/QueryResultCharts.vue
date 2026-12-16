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
            <!-- One panel: the trusts along the top, every chart below at full width. Each trust is a segment of every
            bar, in its own colour. -->
            <div
                v-else-if="results.trustsResults.length"
                data-test="cohort-results"
                class="flex flex-col gap-6 p-6 bg-white border border-gray-200 rounded-xl
                dark:bg-dark-surface dark:border-dark-border"
            >
                <CohortTrustList
                    class="pb-5 border-b border-gray-200 dark:border-dark-border"
                    :trusts="trusts"
                    :included="included"
                    :active="activeTrust"
                    @toggle="toggleTrust"
                    @show-only="showOnly"
                    @hover="activeTrust = $event"
                    @show-all="hidden = new Set()"
                />
                <div
                    data-test="chart-grid"
                    class="grid gap-x-10 gap-y-10 grid-cols-[repeat(auto-fill,minmax(min(100%,420px),1fr))]"
                >
                    <div
                        v-for="chartResults in charts"
                        :key="chartResults.name"
                        data-test="chart-card"
                        class="h-[340px] min-w-0"
                    >
                        <AiChart
                            :data="chartResults"
                            :trusts="trusts"
                            :included="included"
                            :active="activeTrust"
                            @hover="activeTrust = $event"
                        />
                    </div>
                </div>
                <!-- A chart no trust has a group for: every group was below the trusts' disclosure threshold, or no
                trust records it (conditions on a trust without its vocabulary). Named here rather than drawn empty. -->
                <p
                    v-if="emptyCharts.length"
                    data-test="empty-charts-message"
                    class="text-sm text-gray-500 dark:text-gray-300"
                >
                    Nothing to show for {{ emptyCharts.join(", ") }}: no group is large enough to share, or no trust
                    records it.
                </p>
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
import { orderTrusts } from "@/components/AiChart/cohortTrusts";
import AiLoader from "@/components/AiLoader/AiLoader.vue";
import { apiPath } from "@/services/api-path";
import { getOMOPResults, IOmopCohortResults, IResults } from "@/services/cohort-query-service";
import { useProjectStore } from "@/store/project";
import { useTrustStore } from "@/store/trusts";

import CohortTrustList from "./CohortTrustList.vue";

interface IProps {
    submitting?: boolean;
}

withDefaults(defineProps<IProps>(), { submitting: false });

const projectStore = useProjectStore();

const results = ref<IOmopCohortResults | null>();

const trustStore = useTrustStore();

// Every trust with results, largest first, each with its colour. The short code comes from the trust store where
// it has loaded.
const trusts = computed(() => results.value
    ? orderTrusts(results.value, trustId => trustStore.trusts.find(trust => trust.id === trustId))
    : []);

// The order the charts read in: the patients, then their studies. A chart not listed follows, by name.
const CHART_ORDER = [
    "Age Distribution",
    "Sex Distribution",
    "Ethnicity Distribution",
    "Condition Distribution",
    "Modality Distribution",
    "Body Site Distribution",
    "Study Year Distribution",
    "Studies Per Patient Distribution"
];

const rank = (name: string): number => {
    const index = CHART_ORDER.indexOf(name);

    return index < 0 ? CHART_ORDER.length : index;
};

const hasData = (chart: IResults): boolean => chart.results.some(trust => trust.data.length > 0);

const sortedCharts = computed(() => [...(results.value?.trustsResults ?? [])]
    .sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name)));

// The charts with something to draw, in reading order.
const charts = computed(() => sortedCharts.value.filter(hasData));

// The charts every trust answered with nothing, by name, for the note under the charts.
const emptyCharts = computed(() => sortedCharts.value
    .filter(chart => !hasData(chart))
    .map(chart => chart.name.toLowerCase()));

// The trusts taken out of every chart. Every trust starts in.
const hidden = ref<Set<string>>(new Set());

const included = computed(() => trusts.value.filter(trust => !hidden.value.has(trust.id)).map(trust => trust.id));

// The trust picked out in every chart: the one under the pointer, over a chart or in the list.
const activeTrust = ref<string | null>(null);

// Takes a trust out of every chart, or brings it back. The last trust in stays: the charts need one.
const toggleTrust = (trustId: string) => {
    const next = new Set(hidden.value);

    if (next.has(trustId)) {
        next.delete(trustId);
    }
    else if (included.value.length > 1) {
        next.add(trustId);
    }

    hidden.value = next;
};

// Shows that trust alone; asked again of the trust already alone, shows every trust.
const showOnly = (trustId: string) => {
    const alone = included.value.length === 1 && included.value[0] === trustId;

    hidden.value = alone ? new Set() : new Set(trusts.value.map(trust => trust.id).filter(id => id !== trustId));
};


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
        // A new query can have other trusts: start again from all of them.
        hidden.value = new Set();
        activeTrust.value = null;
    }
});
</script>
