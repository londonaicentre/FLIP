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

<route lang="yaml">
    name: My Trust
</route>

<!-- A Trust Admin's page (FLIP#1258, laid out again in FLIP#2182): titled with the Trust's name, a strip with the
     node, the requests awaiting a decision and the release, then the requests themselves. The node opens the same
     side panel as Connection Status; the gear and the release open Trust settings (the kit, then automatic
     upgrades). A hub admin opens it for any trust from a picker (FLIP#2177): support settings work as for the
     trust's admin, and project decisions stay with a trust that has its own admin. -->
<template>
    <div class="flex flex-col w-full h-full">
        <div class="w-full overflow-y-auto">
            <div class="max-w-[1280px] mx-auto px-4 sm:px-8 pt-8 pb-12 space-y-6">
                <header class="flex flex-wrap items-start justify-between gap-4">
                    <div class="min-w-0">
                        <h1 data-test="my-trust-name" class="text-3xl font-semibold font-heading text-gray-900 dark:text-gray-100">
                            {{ trustName }}
                        </h1>
                        <p data-test="my-trust-meta" class="flex flex-wrap items-center mt-2 text-sm text-gray-600 gap-x-3.5 gap-y-1 dark:text-gray-300">
                            <span v-if="selectedTrust?.code" class="font-mono text-[13px] font-semibold text-gray-700 dark:text-gray-200">
                                {{ selectedTrust.code }}
                            </span>
                            <span v-if="listed?.region">{{ listed.region }}</span>
                            <span>{{ asSupport ? "FLIP support view" : "You are this Trust's admin" }}</span>
                        </p>
                    </div>
                    <div class="flex items-end gap-3">
                        <label v-if="canSupport" class="flex flex-col gap-1 text-note text-gray-500 dark:text-gray-300">
                            Trust
                            <select
                                v-model="selectedId"
                                data-test="trust-picker"
                                class="min-w-[260px] rounded-md border-gray-300 dark:border-dark-border dark:bg-dark-canvas text-sm text-gray-900 dark:text-gray-100 py-2 pl-3 pr-8"
                            >
                                <option v-for="trust in trustOptions" :key="trust.id" :value="trust.id">
                                    {{ trust.code ? `${trust.code} — ${trust.name}` : trust.name }}
                                </option>
                            </select>
                        </label>
                        <button
                            type="button"
                            data-test="settings-btn"
                            class="relative inline-flex items-center justify-center w-11 h-11 text-gray-700 bg-white border border-gray-300 rounded-lg shadow-sm hover:bg-gray-100 dark:bg-dark-surface dark:border-dark-border dark:text-gray-200 dark:hover:bg-dark-raised focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500 focus-visible:ring-offset-2"
                            :aria-label="settingsAttention ? 'Trust settings: the kit and automatic upgrades need attention' : 'Trust settings: the kit and automatic upgrades'"
                            title="Trust settings"
                            @click="showSettings = true"
                        >
                            <icon-ph-gear-six class="w-6 h-6" aria-hidden="true" />
                            <span
                                v-if="settingsAttention"
                                data-test="settings-attention"
                                class="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-amber-500 ring-2 ring-white dark:ring-dark-surface"
                                aria-hidden="true"
                            />
                        </button>
                    </div>
                </header>

                <p
                    v-if="asSupport"
                    data-test="support-note"
                    class="flex items-start gap-2.5 px-4 py-3 text-sm border rounded-lg text-primary-700 bg-primary-100 border-primary-200 dark:text-primary-100 dark:bg-dark-surface dark:border-dark-border"
                >
                    <icon-heroicons-outline-shield-check class="w-5 h-5 shrink-0" aria-hidden="true" />
                    <span>
                        Support view of <strong class="font-semibold">{{ trustName }}</strong>. Its admin sees your name on
                        any change you make here.
                    </span>
                </p>

                <TrustSummaryStrip
                    :trust="derivedTrust"
                    :pending-count="canReadDecisions && decisions ? pending.length : null"
                    :oldest-staged="oldestStaged"
                    :pending-label="pendingHeading"
                    :auto-upgrade="canManageUpgrades && !autoUpgradeMissing ? autoUpgrade ?? null : null"
                    :hub-version="hubVersion"
                    @open-health="showHealth = true"
                    @open-settings="showSettings = true"
                />

                <section v-if="canReadDecisions" aria-labelledby="pending-heading" class="pt-2">
                    <h2
                        id="pending-heading"
                        data-test="pending-heading"
                        class="flex items-baseline gap-2.5 mb-3 text-lg font-semibold text-gray-900 dark:text-gray-100"
                    >
                        {{ pendingHeading }}
                        <span data-test="pending-count" class="font-medium text-gray-500 tabular-nums dark:text-gray-300">{{ pending.length }}</span>
                    </h2>
                    <div
                        v-if="decisionsError"
                        data-test="decisions-error"
                        class="px-6 py-5 text-sm text-red-700 bg-white border border-red-200 rounded-xl dark:bg-dark-canvas dark:border-red-800 dark:text-red-300"
                    >
                        This Trust's project requests could not be loaded. Reload the page to try again.
                    </div>
                    <div
                        v-else-if="!decisions"
                        data-test="decisions-loading"
                        class="py-10 bg-white border border-gray-200 rounded-xl dark:bg-dark-canvas dark:border-dark-border"
                    >
                        <AiLoader />
                    </div>
                    <div
                        v-else-if="!pending.length"
                        data-test="nothing-pending"
                        class="flex flex-col items-center justify-center gap-2.5 px-6 py-10 text-center bg-white border border-dashed border-gray-300 rounded-xl dark:bg-dark-canvas dark:border-dark-border"
                    >
                        <icon-ph-archive-duotone class="w-9 h-9 text-primary-400" aria-hidden="true" />
                        <p class="text-sm font-semibold text-gray-700 dark:text-gray-100">
                            There are no requests awaiting {{ asSupport ? "a" : "your" }} decision
                        </p>
                        <p class="text-note text-gray-500 dark:text-gray-300">
                            New project requests for this Trust will appear here.
                        </p>
                    </div>
                    <div v-else data-test="pending-list" class="space-y-3">
                        <TrustRequestCard
                            v-for="decision in pending"
                            :key="decision.projectId"
                            :decision="decision"
                            :busy="submitting"
                            @decide="askToDecide(decision, $event)"
                        />
                    </div>
                </section>

                <section v-if="canReadDecisions" aria-labelledby="past-heading" class="pt-4">
                    <div class="flex flex-wrap items-center gap-x-4 gap-y-2 mb-3">
                        <h2 id="past-heading" class="flex items-baseline gap-2.5 text-lg font-semibold text-gray-900 dark:text-gray-100">
                            Past decisions
                            <span data-test="decided-count" class="font-medium text-gray-500 tabular-nums dark:text-gray-300">{{ decided.length }}</span>
                        </h2>
                        <div
                            v-if="decided.length"
                            role="group"
                            aria-label="Show decisions"
                            data-test="decision-filters"
                            class="flex flex-wrap gap-2"
                        >
                            <button
                                v-for="option in filterOptions"
                                :key="option.key"
                                type="button"
                                :data-test="`decision-filter-${option.key}`"
                                :aria-pressed="decisionFilter === option.key"
                                class="inline-flex items-center gap-1.5 px-3 py-1 text-note font-semibold rounded-full border transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500 focus-visible:ring-offset-2"
                                :class="decisionFilter === option.key
                                    ? 'bg-primary-100 border-primary-200 text-primary-700 dark:bg-primary-900/40 dark:border-primary-700 dark:text-primary-100'
                                    : 'bg-white border-gray-300 text-gray-700 hover:bg-gray-50 dark:bg-dark-surface dark:border-dark-border dark:text-gray-200 dark:hover:bg-dark-raised'"
                                @click="decisionFilter = option.key"
                            >
                                {{ option.label }}
                                <span class="font-medium text-gray-500 tabular-nums dark:text-gray-300">{{ option.count }}</span>
                            </button>
                        </div>
                    </div>
                    <p
                        v-if="decisions && !decided.length"
                        class="px-6 py-5 text-sm text-gray-500 bg-white border border-gray-200 rounded-xl dark:bg-dark-canvas dark:border-dark-border dark:text-gray-300"
                    >
                        No decisions yet.
                    </p>
                    <TrustDecisionsTable v-else-if="decided.length" :key="decisionFilter" :decisions="shownDecided" />
                </section>
            </div>
        </div>

        <AiConfirmModal
            :dialog="!!choice"
            :submitting="submitting"
            :title="choice?.approve ? 'Approve project' : 'Decline project'"
            :confirmation-text="confirmationText"
            :continue-button-text="choice?.approve ? 'Approve' : 'Decline'"
            :continue-action="confirmDecision"
            @close-modal="choice = null"
        />

        <TrustDetailDrawer
            :trust="showHealth ? derivedTrust : null"
            :show="showHealth && !!derivedTrust"
            :hub-version="hubVersion"
            @close="showHealth = false"
        />

        <TrustSettingsDrawer :show="showSettings" :trust-label="settingsLabel" @close="showSettings = false">
            <TrustKitSection v-if="kitTrust" :trust="kitTrust" />
            <div
                v-if="autoUpgradeFailed"
                data-test="auto-upgrade-error"
                class="text-sm text-red-700 dark:text-red-300"
            >
                This Trust's automatic upgrade setting could not be loaded. Reload the page to try again.
            </div>
            <TrustAutoUpgradeCard
                v-else-if="canManageUpgrades && autoUpgrade && !autoUpgradeMissing"
                :auto-upgrade="autoUpgrade"
                :saving="savingAutoUpgrade"
                :clearing="clearingAutoUpgrade"
                @save="saveAutoUpgrade"
                @clear-failure="clearAutoUpgrade"
            />
        </TrustSettingsDrawer>
    </div>
</template>

<script setup lang="ts">
import { isAxiosError } from "axios";
import useSWRV from "swrv";
import { computed, onBeforeMount, ref } from "vue";
import { useRoute } from "vue-router";

import AiLoader from "@/components/AiLoader/AiLoader.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import { usePermissions } from "@/composables/usePermissions";
import { useFLStatus, useHubVersion, useTrustStatuses } from "@/composables/useTrustPolls";
import TrustDetailDrawer from "@/partials/connection/TrustDetailDrawer.vue";
import TrustKitSection from "@/partials/connection/TrustKitSection.vue";
import TrustAutoUpgradeCard from "@/partials/trusts/TrustAutoUpgradeCard.vue";
import TrustDecisionsTable from "@/partials/trusts/TrustDecisionsTable.vue";
import TrustRequestCard from "@/partials/trusts/TrustRequestCard.vue";
import TrustSettingsDrawer from "@/partials/trusts/TrustSettingsDrawer.vue";
import TrustSummaryStrip from "@/partials/trusts/TrustSummaryStrip.vue";
import { routeChange } from "@/router";
import { apiPath } from "@/services/api-path";
import { approveProject } from "@/services/project-service";
import {     clearAutoUpgradeFailure,
    getAutoUpgrade,
    getTrustDecisions,
    getTrustKitStatus,
    IAutoUpgrade,
    IAutoUpgradeSettings,
    ITrustDecision,
    ITrustKitStatus,
    updateAutoUpgrade } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";
import { useTrustStore } from "@/store/trusts";
import { extractErrorDetail } from "@/utils/api-errors";
import { deriveTrust } from "@/utils/connection-health";
import { Snackbar } from "@/utils/snackbar";
import { closedWithoutDecision } from "@/utils/trust-decisions";

const authStore = useAuthStore();
const trustStore = useTrustStore();
const route = useRoute();
const trustAdminOf = computed(() => authStore.trustAdminOf);
const { isAdmin, canReadAllDecisions, canManageAllUpgrades, canSupportTrusts: canSupport } = usePermissions();

onBeforeMount(() => {
    if (!trustAdminOf.value && !canSupport.value) routeChange.viewProjects();
});

// Same key and cadence as Connection Status, so the two pages share one poll.
const { data: trusts } = useTrustStatuses();
const hubVersion = useHubVersion();

// The trust on show: one a hub admin picked (or Add Trust sent them to, ?trust=), else the caller's own, else the
// first listed. Include trusts just created locally before the shared poll refreshes.
const trustOptions = computed(() => {
    const polled = trusts.value ?? [];
    const seen = new Set(polled.map(t => t.id));

    return [
        ...polled,
        ...trustStore.createdTrusts.filter(t => !seen.has(t.id))
    ];
});
const fromQuery = typeof route.query.trust === "string" && canSupport.value ? route.query.trust : null;
const picked = ref<string | null>(fromQuery);
const selectedId = computed<string | null>({
    get: () => picked.value ?? trustAdminOf.value?.id ?? trustOptions.value[0]?.id ?? null,
    set: id => {
        picked.value = id;
    }
});
const listed = computed(() => trustOptions.value.find(t => t.id === selectedId.value));
const selectedTrust = computed(() => listed.value
    ?? (trustAdminOf.value?.id === selectedId.value ? trustAdminOf.value : null));
const asSupport = computed(() => !!selectedId.value && trustAdminOf.value?.id !== selectedId.value);
const canReadDecisions = computed(() => !asSupport.value || canReadAllDecisions.value);
const canManageUpgrades = computed(() => !asSupport.value || canManageAllUpgrades.value);

// The FL status gives the fl-client a row and dot per net, and degrades the trust when one is down (FLIP#2182).
const { data: flNets } = useFLStatus();
const derivedTrust = computed(() => (listed.value ? deriveTrust(listed.value, undefined, flNets.value) : null));
const trustName = computed(() => selectedTrust.value?.name ?? "My Trust");
const kitTrust = computed(() => (selectedTrust.value
    ? {
        id: selectedTrust.value.id,
        name: selectedTrust.value.name,
        code: selectedTrust.value.code ?? null
    }
    : null));
const settingsLabel = computed(() => [selectedTrust.value?.name, selectedTrust.value?.code].filter(Boolean).join(" · "));

// The node's side panel and Trust settings; Add Trust lands here with ?settings=1 to download the first kit.
const showHealth = ref(false);
const showSettings = ref(route.query.settings === "1");

// The header's pending badge uses this key too, so a decision here updates it.
const { data: decisions, error: decisionsError, mutate: refreshDecisions } = useSWRV<ITrustDecision[]>(
    () => (selectedId.value && canReadDecisions.value ? `/trust/${selectedId.value}/decisions` : null),
    () => getTrustDecisions(selectedId.value!),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);
const pending = computed(() => (decisions.value ?? []).filter(d => d.status === "PENDING"));
const decided = computed(() => (decisions.value ?? []).filter(d => d.status !== "PENDING"));
const pendingHeading = computed(() => (asSupport.value ? "Awaiting a decision" : "Awaiting your decision"));
const oldestStaged = computed(() => pending.value
    .map(d => d.stagedAt)
    .filter((at): at is string => !!at)
    .sort()[0] ?? null);

// Past decisions filtered by outcome. "Not approved" (a trust closed at upgrade, which nobody declined) shows only
// when the trust has one.
type DecisionFilter = "all" | "approved" | "declined" | "closed";
const decisionFilter = ref<DecisionFilter>("all");
const outcomeOf = (d: ITrustDecision): Exclude<DecisionFilter, "all"> => {
    if (closedWithoutDecision(d)) return "closed";

    return d.status === "APPROVED" ? "approved" : "declined";
};
const filterOptions = computed(() => {
    const count = (key: Exclude<DecisionFilter, "all">) => decided.value.filter(d => outcomeOf(d) === key).length;
    const options: { key: DecisionFilter; label: string; count: number }[] = [
        {
            key: "all",
            label: "All",
            count: decided.value.length
        },
        {
            key: "approved",
            label: "Approved",
            count: count("approved")
        },
        {
            key: "declined",
            label: "Declined",
            count: count("declined")
        },
        {
            key: "closed",
            label: "Not approved",
            count: count("closed")
        }
    ];

    return options.filter(o => o.key !== "closed" || o.count > 0);
});
const shownDecided = computed(() => (decisionFilter.value === "all"
    ? decided.value
    : decided.value.filter(d => outcomeOf(d) === decisionFilter.value)));

// The kit's status, under the same key as the settings panel's kit section, so the gear can flag an update.
const canManageKit = computed(() => isAdmin.value || !asSupport.value);
const { data: kitStatus } = useSWRV<ITrustKitStatus>(
    () => (selectedId.value && canManageKit.value ? `/trust/${selectedId.value}/kit` : null),
    () => getTrustKitStatus(selectedId.value!),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

// A hub that predates auto-upgrade answers 404, and there is nothing to show. Any *other* failure —
// 403 for an admin without the permission, a 500, a network blip — is a real problem and gets a line
// like the decisions card, rather than making the whole card disappear without explanation.
const { data: autoUpgrade, error: autoUpgradeError, mutate: refreshAutoUpgrade } = useSWRV<IAutoUpgrade>(
    () => (selectedId.value && canManageUpgrades.value ? `/trust/${selectedId.value}/auto-upgrade` : null),
    () => getAutoUpgrade(selectedId.value!),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false,
        refreshInterval: 30_000
    }
);
const autoUpgradeMissing = computed(() => isAxiosError(autoUpgradeError.value)
    && autoUpgradeError.value.response?.status === 404);
const autoUpgradeFailed = computed(() => !!autoUpgradeError.value && !autoUpgradeMissing.value);
const savingAutoUpgrade = ref(false);
const clearingAutoUpgrade = ref(false);

// The gear's dot: something in Trust settings wants the admin — a kit update, a trust behind the hub with nothing
// to move it, or a failed upgrade.
const settingsAttention = computed(() => {
    const upgrade = autoUpgradeMissing.value ? null : autoUpgrade.value;

    return !!kitStatus.value?.update_available
        || upgrade?.state === "FAILED"
        || (upgrade?.state === "PENDING" && !upgrade.enabled);
});

const clearAutoUpgrade = async () => {
    if (!selectedId.value) return;
    clearingAutoUpgrade.value = true;
    try {
        await clearAutoUpgradeFailure(selectedId.value);
        Snackbar.success({
            title: "Ready to retry",
            text: `${trustName.value} will try that release again when it is idle.`
        });
        await refreshAutoUpgrade();
    } catch (e) {
        Snackbar.error({
            title: "Could not clear the failure",
            text: extractErrorDetail(e, "The failure could not be cleared, please try again.")
        });
        await refreshAutoUpgrade();
    } finally {
        clearingAutoUpgrade.value = false;
    }
};

const saveAutoUpgrade = async (settings: IAutoUpgradeSettings) => {
    if (!selectedId.value) return;
    savingAutoUpgrade.value = true;
    try {
        await updateAutoUpgrade(selectedId.value, settings);
        Snackbar.success({
            title: "Automatic upgrades saved",
            text: settings.enabled
                ? `${trustName.value} will upgrade itself to the hub's release when no training is running on it.`
                : `${trustName.value} will not upgrade itself. An operator upgrades it by hand.`
        });
        await refreshAutoUpgrade();
    } catch (e) {
        Snackbar.error({
            title: "Setting not saved",
            text: extractErrorDetail(e, "The setting could not be saved, please try again.")
        });
        await refreshAutoUpgrade();
    } finally {
        savingAutoUpgrade.value = false;
    }
};

const choice = ref<{ decision: ITrustDecision; approve: boolean } | null>(null);
const submitting = ref(false);

const askToDecide = (decision: ITrustDecision, what: "approve" | "decline") => {
    choice.value = {
        decision,
        approve: what === "approve"
    };
};

const confirmationText = computed(() => {
    if (!choice.value) return "";
    const { decision, approve } = choice.value;
    if (!approve) {
        return `Decline ${decision.projectName} for ${trustName.value}? The project will not use ${trustName.value}'s data.`;
    }
    const effect = decision.hasImaging
        ? `This starts the imaging pull at ${trustName.value}.`
        : `The project can then use ${trustName.value}'s data.`;

    return `Approve ${decision.projectName} for ${trustName.value}? ${effect}`;
});

const confirmDecision = async () => {
    if (!choice.value || !selectedId.value) return;
    const { decision, approve } = choice.value;
    const trustId = selectedId.value;
    submitting.value = true;
    try {
        const response = await approveProject(apiPath`/projects/${decision.projectId}/approve`, {
            approved: approve ? [trustId] : [],
            declined: approve ? [] : [trustId]
        });
        // The approval is committed even when imaging could not be started, so this is a warning, not an error.
        const failed = (response?.details ?? []).filter(d => !d.success).map(d => d.trust);
        if (approve && response?.successful === false && failed.length) {
            Snackbar.warning({
                title: "Project approved, imaging not started",
                text: `${decision.projectName} was approved for ${trustName.value}, but imaging could not be started. `
                    + "Ask a FLIP administrator to check the trust's connection."
            });
        }
        else {
            Snackbar.success({
                title: approve ? "Project approved" : "Project declined",
                text: `${decision.projectName} was ${approve ? "approved" : "declined"} for ${trustName.value}.`
            });
        }
        await refreshDecisions();
    } catch (e) {
        Snackbar.error({
            title: "Decision not saved",
            text: extractErrorDetail(e, "The decision could not be saved, please try again.")
        });
    } finally {
        submitting.value = false;
        choice.value = null;
    }
};
</script>
