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

<!-- A Trust Admin's page (FLIP#1258, design_handoff_my_trust): the projects staged at their trust — awaiting their
     decision, then decided — beside the trust itself as Connection Status shows it. A hub admin opens it for any
     trust from a picker (FLIP#2177): support settings work as for the trust's admin, and project decisions stay
     with a trust that has its own admin. -->
<template>
    <div class="flex flex-col w-full h-full">
        <div class="w-full overflow-y-auto">
            <div class="max-w-[1440px] mx-auto px-8 pt-8 pb-12">
                <!-- Header — the Models page's spine: eyebrow, underlined title, description. -->
                <header class="flex flex-wrap items-end justify-between gap-4 mb-6">
                    <div>
                        <p
                            data-test="my-trust-eyebrow"
                            class="text-xs text-gray-500 dark:text-gray-300"
                        >
                            {{ asSupport ? "FLIP support" : "Trust admin" }} ·
                            {{ selectedTrust?.code ?? selectedTrust?.name }}
                        </p>
                        <h1 class="mt-1.5 text-[28px] font-semibold font-heading">
                            <span class="text-primary-500 underline decoration-4 decoration-primary-400/60 underline-offset-8 dark:text-white">My Trust</span>
                        </h1>
                        <p data-test="my-trust-description" class="mt-3.5 max-w-[620px] text-sm text-gray-500 dark:text-gray-300">
                            Review project requests to use data held at
                            <strong data-test="my-trust-name" class="font-semibold text-gray-900 dark:text-gray-100">{{ trustName }}</strong>,
                            and monitor the health of the local FLIP node.
                        </p>
                    </div>
                    <label v-if="canSupport" class="flex flex-col gap-1 text-note text-gray-500 dark:text-gray-300">
                        Trust
                        <select
                            v-model="pickedTrustId"
                            data-test="trust-picker"
                            class="min-w-[260px] rounded-md border-gray-300 dark:border-dark-border dark:bg-dark-canvas text-sm text-gray-900 dark:text-gray-100 py-2 pl-3 pr-8"
                        >
                            <option v-for="trust in trustOptions" :key="trust.id" :value="trust.id">
                                {{ trust.code ? `${trust.code} — ${trust.name}` : trust.name }}
                            </option>
                        </select>
                    </label>
                </header>

                <p
                    v-if="asSupport"
                    data-test="support-note"
                    class="flex items-start gap-2.5 px-4 py-3 mb-6 text-sm border rounded-lg text-primary-700 bg-primary-100 border-primary-200 dark:text-primary-100 dark:bg-dark-surface dark:border-dark-border"
                >
                    <icon-heroicons-outline-shield-check class="w-5 h-5 shrink-0" aria-hidden="true" />
                    <span>
                        Support view of <strong class="font-semibold">{{ trustName }}</strong>. You can change its support
                        settings, and its admin sees each change with your name. A Trust with its own admin decides its
                        projects itself.
                    </span>
                </p>

                <!-- Decisions first, the page's job; the trust's own card to their right, wrapping below them on
                     narrow screens. -->
                <div class="flex flex-wrap items-start gap-6">
                    <div class="flex-[1_1_560px] min-w-0 space-y-8">
                        <section v-if="canReadDecisions">
                            <h2
                                data-test="pending-heading"
                                class="flex items-baseline gap-2.5 mb-3 text-lg font-bold text-gray-900 dark:text-gray-100"
                            >
                                {{ asSupport ? "Awaiting a decision" : "Awaiting your decision" }}
                                <span data-test="pending-count" class="font-medium text-gray-500 dark:text-gray-300">{{ pending.length }}</span>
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

                        <section v-if="canReadDecisions">
                            <h2 class="flex items-baseline gap-2.5 mb-3 text-lg font-bold text-gray-900 dark:text-gray-100">
                                Decided
                                <span data-test="decided-count" class="font-medium text-gray-500 dark:text-gray-300">{{ decided.length }}</span>
                            </h2>
                            <p
                                v-if="decisions && !decided.length"
                                class="px-6 py-5 text-sm text-gray-500 bg-white border border-gray-200 rounded-xl dark:bg-dark-canvas dark:border-dark-border dark:text-gray-300"
                            >
                                No decisions yet.
                            </p>
                            <TrustDecisionsTable v-else-if="decided.length" :decisions="decided" />
                        </section>
                    </div>

                    <div class="flex-[1_1_340px] max-w-[420px] min-w-0">
                        <AiCard data-test="trust-card-column">
                            <TrustDetailCard v-if="derivedTrust" :trust="derivedTrust" :hub-version="hubVersion" />
                            <div v-else class="p-6">
                                <AiLoader />
                            </div>
                        </AiCard>
                        <div
                            v-if="autoUpgradeFailed"
                            data-test="auto-upgrade-error"
                            class="px-6 py-5 mt-6 text-sm text-red-700 bg-white border border-red-200 rounded-xl dark:bg-dark-canvas dark:border-red-800 dark:text-red-300"
                        >
                            This Trust's automatic upgrade setting could not be loaded. Reload the page to try again.
                        </div>
                        <AiCard v-else-if="canManageUpgrades && autoUpgrade && !autoUpgradeMissing" class="mt-6" data-test="auto-upgrade-column">
                            <TrustAutoUpgradeCard
                                :auto-upgrade="autoUpgrade"
                                :saving="savingAutoUpgrade"
                                :clearing="clearingAutoUpgrade"
                                @save="saveAutoUpgrade"
                                @clear-failure="clearAutoUpgrade"
                            />
                        </AiCard>
                    </div>
                </div>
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
    </div>
</template>

<script setup lang="ts">
import { isAxiosError } from "axios";
import useSWRV from "swrv";
import { computed, onBeforeMount, ref, watch } from "vue";

import AiCard from "@/components/AiCard/AiCard.vue";
import AiLoader from "@/components/AiLoader/AiLoader.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import { useHubVersion, useTrustStatuses } from "@/composables/useTrustPolls";
import TrustDetailCard from "@/partials/connection/TrustDetailCard.vue";
import TrustAutoUpgradeCard from "@/partials/trusts/TrustAutoUpgradeCard.vue";
import TrustDecisionsTable from "@/partials/trusts/TrustDecisionsTable.vue";
import TrustRequestCard from "@/partials/trusts/TrustRequestCard.vue";
import { routeChange } from "@/router";
import { approveProject } from "@/services/project-service";
import {     clearAutoUpgradeFailure,
    getAutoUpgrade,
    getTrustDecisions,
    IAutoUpgrade,
    IAutoUpgradeSettings,
    ITrustDecision,
    updateAutoUpgrade } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";
import { extractErrorDetail } from "@/utils/api-errors";
import { deriveTrust } from "@/utils/connection-health";
import { Snackbar } from "@/utils/snackbar";

const authStore = useAuthStore();
const trustAdminOf = computed(() => authStore.trustAdminOf);
// Hub support (FLIP#2177): the same grants the API checks for each card.
const canReadAllDecisions = computed(() => authStore.hasPermissions(["CanApproveProjects"]));
const canManageAllUpgrades = computed(() => authStore.hasPermissions(["CanManageDeployments"]));
const canSupport = computed(() => canReadAllDecisions.value || canManageAllUpgrades.value);

onBeforeMount(() => {
    if (!trustAdminOf.value && !canSupport.value) routeChange.viewProjects();
});

// Same key and cadence as Connection Status, so the two pages share one poll.
const { data: trusts } = useTrustStatuses();
const hubVersion = useHubVersion();

// The trust on show: one a hub admin picked, else the caller's own, else the first listed.
const trustOptions = computed(() => [...(trusts.value ?? [])].sort((a, b) =>
    (a.code ?? a.name).localeCompare(b.code ?? b.name)));
const pickedTrustId = ref<string | null>(null);
const selectedTrust = computed(() => {
    const id = pickedTrustId.value ?? trustAdminOf.value?.id ?? trustOptions.value[0]?.id;
    const listed = trustOptions.value.find(t => t.id === id);
    if (listed) return {
        id: listed.id,
        name: listed.name,
        code: listed.code
    };

    return trustAdminOf.value?.id === id ? trustAdminOf.value : null;
});
// The picker shows the trust on show until someone picks another.
watch(selectedTrust, trust => {
    if (canSupport.value && trust && pickedTrustId.value === null) pickedTrustId.value = trust.id;
}, { immediate: true });
const selectedId = computed(() => selectedTrust.value?.id ?? null);
const asSupport = computed(() => !!selectedId.value && trustAdminOf.value?.id !== selectedId.value);
const canReadDecisions = computed(() => !asSupport.value || canReadAllDecisions.value);
const canManageUpgrades = computed(() => !asSupport.value || canManageAllUpgrades.value);

const derivedTrust = computed(() => {
    const trust = (trusts.value ?? []).find(t => t.id === selectedId.value);

    return trust ? deriveTrust(trust) : null;
});
const trustName = computed(() => selectedTrust.value?.name ?? "your trust");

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
        const response = await approveProject(`/step/project/${decision.projectId}/approve`, {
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
