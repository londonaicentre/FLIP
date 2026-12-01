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

<!-- My Trust at a glance (FLIP#2182): the node, with the per-service dots Connection Status shows, opening the same
     side panel; the requests awaiting a decision; and the release against the hub's, opening Trust settings. -->
<template>
    <section
        data-test="trust-summary"
        aria-label="This Trust at a glance"
        class="grid overflow-hidden bg-white rounded-lg shadow ring-1 ring-black/5 grid-cols-[repeat(auto-fit,minmax(240px,1fr))] dark:bg-dark-surface dark:ring-white/10"
    >
        <button
            type="button"
            data-test="summary-node"
            :class="CELL_BUTTON"
            :aria-label="nodeAriaLabel"
            @click="emit('open-health')"
        >
            <icon-ph-caret-right class="absolute w-4 h-4 text-gray-400 top-4 right-4 group-hover:text-primary-500 dark:text-gray-300 dark:group-hover:text-primary-300" aria-hidden="true" />
            <span class="text-note text-gray-500 dark:text-gray-300">FLIP node</span>
            <span v-if="trust" class="flex items-center gap-3">
                <span class="inline-block px-2 py-0.5 rounded text-xs font-medium" :class="PILL_CLASSES[trust._state]">
                    {{ STATE_LABELS[trust._state] }}
                </span>
                <span class="flex items-center gap-[5px]" aria-hidden="true">
                    <span
                        v-for="svc in trust._services"
                        :key="svc.key"
                        data-test="summary-service-dot"
                        :title="`${svc.label} · ${svc.status}`"
                        class="inline-block w-2 h-2 rounded-full"
                        :class="SERVICE_DOT_CLASSES[svc.status]"
                    />
                    <span
                        v-for="row in trust._flClients"
                        :key="flClientLabel(row)"
                        data-test="summary-fl-client-dot"
                        :title="`${flClientLabel(row)} · ${row.status}`"
                        class="inline-block w-2 h-2 rounded-full"
                        :class="SERVICE_DOT_CLASSES[row.status]"
                    />
                </span>
            </span>
            <span v-else class="text-sm text-gray-500 dark:text-gray-300">Loading…</span>
            <span v-if="trust" class="text-note text-gray-500 tabular-nums dark:text-gray-300">
                Last heartbeat {{ heartbeatText(trust.last_heartbeat) }}
            </span>
        </button>

        <div v-if="pendingCount !== null" data-test="summary-pending" :class="CELL">
            <span class="text-note text-gray-500 dark:text-gray-300">{{ pendingLabel }}</span>
            <span class="text-xl font-semibold text-gray-900 tabular-nums dark:text-gray-100">
                {{ pendingCount }} {{ pendingCount === 1 ? "project" : "projects" }}
            </span>
            <span v-if="oldestStaged" class="text-note text-gray-500 dark:text-gray-300">
                Oldest staged {{ shortDate(oldestStaged) }}
            </span>
        </div>

        <button
            type="button"
            data-test="summary-release"
            :class="CELL_BUTTON"
            aria-label="Release. Open the Trust settings"
            @click="emit('open-settings')"
        >
            <icon-ph-caret-right class="absolute w-4 h-4 text-gray-400 top-4 right-4 group-hover:text-primary-500 dark:text-gray-300 dark:group-hover:text-primary-300" aria-hidden="true" />
            <span class="text-note text-gray-500 dark:text-gray-300">Release</span>
            <span>
                <span data-test="summary-current" class="font-mono text-[15px] font-semibold text-gray-900 dark:text-gray-100">
                    {{ current ?? "—" }}
                </span>
                <span v-if="target" class="text-note text-gray-500 dark:text-gray-300">
                    · hub runs <span data-test="summary-target" class="font-mono text-gray-700 dark:text-gray-200">{{ target }}</span>
                </span>
            </span>
            <span v-if="releaseNote" data-test="summary-release-note" class="text-note text-gray-500 dark:text-gray-300">
                {{ releaseNote }}
            </span>
        </button>
    </section>
</template>

<script setup lang="ts">
import { computed } from "vue";

import type { IAutoUpgrade } from "@/services/trust-service";
import { flClientLabel,
    heartbeatText,
    IDerivedTrust,
    PILL_CLASSES,
    SERVICE_DOT_CLASSES,
    STATE_LABELS } from "@/utils/connection-health";
import { shortDate } from "@/utils/trust-decisions";

const props = defineProps<{
    trust: IDerivedTrust | null;
    // Null hides the cell: a hub admin who may not read this trust's decisions.
    pendingCount: number | null;
    oldestStaged?: string | null;
    // "Awaiting your decision" for the trust's own admin, "Awaiting a decision" in a support view.
    pendingLabel: string;
    autoUpgrade?: IAutoUpgrade | null;
    hubVersion?: string | null;
}>();

const emit = defineEmits<{
    "open-health": [];
    "open-settings": [];
}>();

const CELL = "flex flex-col gap-1.5 min-w-0 px-5 py-4 border-gray-200 [&:not(:first-child)]:border-l dark:border-dark-border";
const CELL_BUTTON = `${CELL} group relative text-left transition-colors hover:bg-gray-50 dark:hover:bg-dark-raised `
    + "focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary-500";

const nodeAriaLabel = computed(() => {
    if (!props.trust) return "FLIP node. Open the node's health";
    // Failing services, down fl-clients included (deriveTrust).
    const failing = props.trust._failing.length;

    return `FLIP node ${STATE_LABELS[props.trust._state]}, ${failing ? `${failing} services affected` : "all services "
        + "healthy"}. Open the node's health`;
});

// The release the trust runs: the auto-upgrade view's, else what trust-api reports in the heartbeat.
const current = computed(() => props.autoUpgrade?.currentRelease
    ?? props.trust?._services.find(s => s.key === "trust-api")?.version ?? null);
const target = computed(() => props.autoUpgrade?.targetRelease ?? props.hubVersion ?? null);

const releaseNote = computed(() => {
    const a = props.autoUpgrade;
    if (!a) {
        if (!current.value || !target.value) return "";

        return current.value === target.value ? "On the hub's release" : "Behind the hub";
    }
    switch (a.state) {
        case "UP_TO_DATE":
        case "SUCCEEDED":
            return "On the hub's release";
        case "PENDING":
            if (!a.enabled) return "Behind the hub · upgrade by hand";

            return a.blockers.includes("JOBS_RUNNING") ? "Upgrade waits for training to end" : "Upgrade waiting";
        case "IN_PROGRESS":
            return "Upgrading now";
        case "FAILED":
            return "The last upgrade failed";
        case "NO_TARGET":
            return "The hub runs a development build";
        default:
            return "This Trust reports no release";
    }
});
</script>
