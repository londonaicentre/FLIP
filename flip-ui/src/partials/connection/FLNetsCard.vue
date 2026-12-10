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
    <div class="flex flex-col w-full">
        <Transition name="fade" mode="out-in">
            <AiLoader v-if="!flStatus" class="py-8" />
            <AiCard v-else class="w-full space-y-2">
                <div class="relative p-4 overflow-hidden transition">
                    <div class="relative">
                        <h3 class="flex items-center gap-4 mt-2 text-3xl font-semibold">
                            <icon-ph-plugs-connected-duotone
                                v-if="healthyPlatform"
                                class="w-10 h-10 transition text-green-600 shrink-0"
                            />
                            <icon-ph-plugs-duotone
                                v-else
                                class="w-10 h-10 transition text-red-900 dark:text-red-400 shrink-0"
                            />
                            <span>
                                The FL nets are <span
                                    class="font-black underline transition decoration-4 decoration-solid underline-offset-8"
                                    :class="[healthyPlatform ? 'decoration-green-600' : 'decoration-red-900 dark:decoration-red-400']"
                                >
                                    {{ healthyPlatform ? 'Healthy' : 'Unhealthy' }}
                                </span>
                            </span>
                        </h3>
                        <p class="max-w-8xl mt-6 mb-0 text-gray-500 dark:text-gray-300">
                            Each NET represents an environment where a model can train. No training requests can be
                            sent to a Trust if they are OFFLINE.<br>
                            We currently have <span class="font-bold">{{ flStatus?.length }} nets</span> connected.
                        </p>
                    </div>
                </div>
                <div class="relative px-4 pb-4 pt-0 space-y-2 xl:columns-2 gap-x-2">
                    <div
                        v-for="net in flStatus"
                        :key="net.name"
                        class="relative p-2"
                    >
                        <div
                            class="relative w-full overflow-hidden border border-gray-300 rounded-lg shadow bg-gray-50 dark:bg-dark-surface dark:border-dark-border"
                        >
                            <div class="px-4 py-2 bg-white border-b border-gray-200 dark:border-dark-border dark:bg-dark-canvas">
                                <div class="flex flex-wrap items-center justify-between -mt-2 -ml-4 sm:flex-nowrap">
                                    <div class="mt-2 ml-4">
                                        <h3 class="text-lg font-medium leading-6 text-gray-900 dark:text-gray-300">
                                            {{ net.name }}<span v-if="net.fl_backend"> ({{ formatBackend(net.fl_backend) }})</span>
                                        </h3>
                                    </div>
                                    <div class="flex-shrink-0 mt-2 ml-4">
                                        <AiButton small @click="setAndShowDetails(net.name)">
                                            View details
                                        </AiButton>
                                    </div>
                                </div>
                            </div>
                            <ul
                                role="list"
                                class="h-full border-t border-gray-200 divide-y divide-gray-200 dark:border-dark-border dark:divide-dark-border"
                            >
                                <li
                                    v-for="(client, idx) in sortedClients(net.clients)"
                                    :key="client.name"
                                    :data-test="`project-list-item-${idx}`"
                                >
                                    <span
                                        class="block px-4 py-3 hover:bg-gray-100 dark:hover:bg-dark-canvas sm:px-6 group"
                                        data-test="view-project-btn"
                                    >
                                        <span class="flex flex-row items-center gap-4 ">
                                            <icon-ph-minus-circle-duotone
                                                v-if="isNotInRun(client)"
                                                class="w-6 h-6 transition transform rounded-full shrink-0 text-gray-400 dark:text-gray-300 group-hover:scale-110"
                                            />
                                            <icon-ph-check-circle-duotone
                                                v-else-if="client.online"
                                                class="w-6 h-6 transition transform rounded-full shrink-0 text-green-600 dark:text-green-400 group-hover:scale-110"
                                            />
                                            <icon-ph-x-circle-duotone
                                                v-else
                                                class="w-6 h-6 transition transform rounded-full shrink-0 text-red-600 dark:text-red-400 group-hover:scale-110"
                                            />
                                            <span class="w-full">
                                                <span class="flex items-center gap-2">
                                                    <span class="flex flex-col w-full shrink">
                                                        <span
                                                            class="flex-wrap pr-4 line-clamp-3"
                                                        >
                                                            <p
                                                                class="text-sm font-bold text-primary-600 dark:text-gray-300 shrink line-clamp-1"
                                                                data-test="project-name"
                                                            >
                                                                {{ client.name }}<span
                                                                    v-if="client.code"
                                                                    class="font-normal text-gray-500 dark:text-gray-300"
                                                                > ({{ client.code }})</span><span
                                                                    v-if="jobModes.get(client.name)"
                                                                    class="font-normal text-gray-500 dark:text-gray-300"
                                                                > · {{ jobModes.get(client.name) }}</span>
                                                            </p>
                                                            <p
                                                                v-if="client.fl_kit_slot"
                                                                class="text-xs font-normal text-gray-500 dark:text-gray-300 shrink line-clamp-1"
                                                                data-test="client-fl-kit-slot"
                                                            >
                                                                FL kit slot: {{ client.fl_kit_slot }}
                                                            </p>
                                                            <p
                                                                v-if="isNotInRun(client)"
                                                                class="text-xs font-normal text-gray-500 dark:text-gray-300 shrink line-clamp-1"
                                                                data-test="client-not-in-run"
                                                            >
                                                                Not in this run
                                                            </p>
                                                        </span>
                                                    </span>
                                                </span>
                                            </span>
                                        </span>
                                    </span>
                                </li>
                                <li v-if="net.online === false" class="h-full" data-test="net-offline">
                                    <div
                                        class="flex flex-col items-center justify-center h-full px-4 py-4 text-center"
                                    >
                                        <icon-ph-plugs-duotone
                                            class="w-16 h-16 text-red-900 dark:text-red-400"
                                        />
                                        {{ net.name }} is offline: the hub got no status from its FL server, or no
                                        clients are connected.
                                    </div>
                                </li>
                                <li v-else-if="!net.clients?.length" class="h-full">
                                    <div
                                        class="flex flex-col items-center justify-center h-full px-4 py-4"
                                    >
                                        <icon-ph-archive-duotone
                                            class="w-16 h-16 text-primary-500"
                                        />
                                        There are no clients in {{ net.name }}
                                    </div>
                                </li>
                            </ul>
                        </div>
                    </div>
                </div>
            </AiCard>
        </Transition>

        <AiCommand :open="showDetails" @close="hideDetails">
            <Transition name="fade" mode="out-in">
                <div v-if="detailsError" class="p-10">
                    <AiAlert
                        variant="error"
                        text="We've been unable to load the detailed response for this net. Please check back later."
                    />
                </div>
                <div v-else-if="!!details">
                    <pre :key="details" v-highlightjs><code class="json">{{ details }}</code></pre>
                </div>
                <div v-else class="h-40">
                    <AiLoader inverted />
                </div>
            </Transition>
        </AiCommand>
    </div>
</template>

<script setup lang="ts">
// Theme for the lazily-highlighted JSON in the details modal, scoped to this chunk.
import "@/assets/styles/highlightjs.css";

import { computed, ref } from "vue";

import AiAlert from "@/components/AiAlert/AiAlert.vue";
import AiButton from "@/components/AiButton/AiButton.vue";
import AiCard from "@/components/AiCard/AiCard.vue";
import AiCommand from "@/components/AiCommand/AiCommand.vue";
import AiLoader from "@/components/AiLoader/AiLoader.vue";
import { useFLStatus } from "@/composables/useTrustPolls";
import { apiPath } from "@/services/api-path";
import { getNetDetailedStatus, IFLStatusClients } from "@/services/fl-service";
import { ITrustResponse } from "@/services/trust-service";
import { jobModeLabel } from "@/utils/connection-health";
import { vHighlightjs } from "@/utils/highlightJson";

// The trust list the page already fetches: its fl-client heartbeat entry says how each trust runs a job (FLIP#1739).
const props = defineProps<{ trusts?: ITrustResponse[] }>();

// Keyed by trust name, which is what the FL status reports each client under.
const jobModes = computed(() =>
    new Map((props.trusts ?? []).map(t => [t.name, jobModeLabel(t.services?.["fl-client"]?.job_mode)])));

const showDetails = ref(false);
const details = ref<string | undefined>(undefined);
const detailsError = ref<boolean>(false);

const { data: flStatus } = useFLStatus();

// The net whose details the flyout is showing, so a late answer for another net is dropped.
let shownNet: string | null = null;
let clearDetailsTimer: ReturnType<typeof setTimeout> | undefined;

const hideDetails = () => {
    showDetails.value = false;
    shownNet = null;
    // Clear what the flyout shows once its leave transition has run.
    clearDetailsTimer = setTimeout(() => {
        details.value = undefined;
        detailsError.value = false;
    }, 500);
};
const sortedClients = (clients: IFLStatusClients[]): IFLStatusClients[] =>
    [...(clients ?? [])].sort((a, b) => a.name.localeCompare(b.name));

// A trust the current run does not include reads online=false, but that is not a fault.
const isNotInRun = (client: IFLStatusClients) => client.status === "NOT_IN_RUN";

const formatBackend = (backend: "nvflare" | "flower") =>
    backend === "nvflare" ? "FLARE" : "Flower";

const setAndShowDetails = async (netName: string) => {
    // A net opened within 500 ms of closing the last one cancels that close's pending clear.
    clearTimeout(clearDetailsTimer);
    details.value = undefined;
    detailsError.value = false;
    shownNet = netName;
    showDetails.value = true;

    try {
        const detailedResponse = await getNetDetailedStatus(apiPath`/fl/${netName}/status`);
        if (shownNet === netName) {
            details.value = JSON.stringify(detailedResponse, null, 2);
        }
    }
    catch {
        if (shownNet === netName) {
            detailsError.value = true;
        }
    }
};

// A net the hub reports offline arrives with clients=[], so checking clients alone is vacuously
// true for it; the net's own flag has to count too.
const healthyPlatform = computed(() =>
    flStatus?.value?.every(net =>
        net.online !== false && net.clients.every(client => client.online || isNotInRun(client))));

</script>
