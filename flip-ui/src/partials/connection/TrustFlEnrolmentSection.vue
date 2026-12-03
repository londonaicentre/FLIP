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

<!-- The trust's FL enrolment (FLIP#1851): the key its node made, which a hub admin accepts by typing the fingerprint
     the trust's operator reads out; the hub shows a pending fingerprint to the trust's own admin only. A section of
     My Trust's settings panel beside the trust kit, and gated the same way: only the trust's own admin and hub
     admins see it; for anyone else it renders nothing and asks the hub nothing. -->
<template>
    <section
        v-if="canSee"
        data-test="trust-fl-enrolment-section"
        aria-labelledby="trust-fl-enrolment-heading"
        class="space-y-3"
    >
        <div class="flex items-center justify-between gap-2">
            <h3 id="trust-fl-enrolment-heading" class="text-base font-semibold text-gray-900 dark:text-gray-100">
                FL enrolment
            </h3>
            <span
                v-if="enrolment?.pending"
                data-test="fl-enrolment-pending-chip"
                class="px-2 py-0.5 rounded-full text-xs font-semibold whitespace-nowrap bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
            >Request pending</span>
        </div>
        <p class="text-sm text-gray-700 dark:text-gray-200">
            The key this Trust's node made for federated learning. The private half never leaves the Trust.
        </p>

        <p v-if="loadError" data-test="fl-enrolment-error" class="text-note text-red-700 dark:text-red-300">
            The FL enrolment could not be loaded. Reload the page to try again.
        </p>
        <p v-else-if="!enrolment" data-test="fl-enrolment-loading" class="text-note text-gray-600 dark:text-gray-300">
            Loading…
        </p>
        <template v-else>
            <p
                v-if="!enrolment.current && !enrolment.pending"
                data-test="fl-enrolment-none"
                class="text-note text-gray-600 dark:text-gray-300"
            >
                Not enrolled. This Trust's node has not asked to enrol a key.
            </p>

            <div v-if="enrolment.current" data-test="fl-enrolment-current" class="space-y-1.5">
                <p data-test="fl-enrolment-current-status" class="text-note text-gray-600 dark:text-gray-300">
                    {{ identityOf(enrolment.current) }} · {{ STATUS_LABELS[enrolment.current.status] }}
                </p>
                <p
                    data-test="fl-enrolment-current-fingerprint"
                    class="font-mono text-xs break-all text-gray-900 dark:text-gray-100"
                >
                    {{ enrolment.current.fingerprint }}
                </p>
                <p data-test="fl-enrolment-current-decision" class="text-note text-gray-600 dark:text-gray-300">
                    {{ decisionText }}
                </p>
                <AiButton
                    v-if="isAdmin"
                    text
                    text-primary
                    data-test="fl-enrolment-revoke-btn"
                    @click="asking = 'revoke'"
                >
                    Revoke
                </AiButton>
            </div>

            <div
                v-if="enrolment.pending"
                data-test="fl-enrolment-pending"
                class="space-y-1.5 p-3 rounded-md border border-amber-200 bg-amber-50 dark:border-amber-500/40 dark:bg-amber-900/20"
            >
                <p data-test="fl-enrolment-pending-status" class="text-note text-gray-700 dark:text-gray-200">
                    {{ identityOf(enrolment.pending) }} · Requested {{ shortDate(enrolment.pending.requested_at) }}
                </p>
                <template v-if="enrolment.pending.fingerprint">
                    <p
                        data-test="fl-enrolment-pending-fingerprint"
                        class="font-mono text-xs break-all text-gray-900 dark:text-gray-100"
                    >
                        {{ enrolment.pending.fingerprint }}
                    </p>
                    <p data-test="fl-enrolment-read-out" class="text-note text-gray-700 dark:text-gray-200">
                        Read this fingerprint to the hub admin when they call
                    </p>
                </template>
                <p v-if="isAdmin" data-test="fl-enrolment-ask" class="text-note text-gray-700 dark:text-gray-200">
                    A request is waiting. Ask the trust's operator for its fingerprint
                </p>
                <div v-if="isAdmin" class="flex flex-wrap items-center gap-2 pt-1">
                    <AiButton primary data-test="fl-enrolment-approve-btn" @click="askApprove">
                        Approve
                    </AiButton>
                    <AiButton text text-primary data-test="fl-enrolment-reject-btn" @click="asking = 'reject'">
                        Reject
                    </AiButton>
                </div>
                <p v-else data-test="fl-enrolment-waiting" class="text-note text-gray-700 dark:text-gray-200">
                    Waiting for a hub admin to approve
                </p>
            </div>
        </template>
    </section>

    <template v-if="canSee && isAdmin">
        <AiModal
            small
            :dialog="asking === 'approve'"
            :title="`Approve FL enrolment for ${trustLabel}`"
            :continue-action="approve"
            continue-button-text="Approve"
            :disabled-continue-button="!looksLikeFingerprint"
            :loading-continue-button="submitting"
            @close-modal="asking = null"
        >
            <div class="px-8 pb-6 space-y-3 text-gray-700 dark:text-gray-300">
                <p>
                    Confirm the fingerprint with the trust's operator by phone or in person, not by a message that
                    came through FLIP.
                </p>
                <label for="fl-enrolment-fingerprint-input" class="block text-sm font-bold">
                    Fingerprint the operator read out
                </label>
                <input
                    id="fl-enrolment-fingerprint-input"
                    v-model="typedFingerprint"
                    type="text"
                    autocomplete="off"
                    spellcheck="false"
                    placeholder="SHA256:…"
                    data-test="fl-enrolment-fingerprint-input"
                    class="block w-full font-mono text-sm text-gray-700 dark:text-gray-300 dark:bg-dark-raised border-gray-500 rounded-md shadow-sm focus:ring-1 focus:border-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400 dark:focus:border-primary-400"
                >
            </div>
        </AiModal>

        <AiConfirmModal
            :dialog="asking === 'reject'"
            :title="`Reject FL enrolment for ${trustLabel}`"
            confirmation-text="The request is refused and this key is not enrolled."
            :continue-action="reject"
            :submitting="submitting"
            close-button-text="Cancel"
            continue-button-text="Reject"
            @close-modal="asking = null"
        />

        <AiConfirmModal
            :dialog="asking === 'revoke'"
            :title="`Revoke FL enrolment for ${trustLabel}`"
            :confirmation-text="revokeText"
            :continue-action="revoke"
            :submitting="submitting"
            close-button-text="Cancel"
            continue-button-text="Revoke"
            @close-modal="asking = null"
        />
    </template>
</template>

<script setup lang="ts">
import { isAxiosError } from "axios";
import useSWRV from "swrv";
import { computed, ref } from "vue";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import AiModal from "@/components/AiModal/AiModal.vue";
import { usePermissions } from "@/composables/usePermissions";
import { approveTrustFlEnrolment,
    getTrustFlEnrolment,
    IFlEnrolment,
    ITrustFlEnrolment,
    ITrustResponse,
    rejectTrustFlEnrolment,
    revokeTrustFlEnrolment } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";
import { extractErrorDetail } from "@/utils/api-errors";
import { FL_BACKEND_LABELS } from "@/utils/connection-health";
import { Snackbar } from "@/utils/snackbar";
import { shortDate } from "@/utils/trust-decisions";

const props = defineProps<{ trust: Pick<ITrustResponse, "id" | "name" | "code"> }>();

const authStore = useAuthStore();
const { isAdmin } = usePermissions();
const canSee = computed(() => isAdmin.value || authStore.trustAdminOf?.id === props.trust.id);

const trustLabel = computed(() => props.trust.code ?? props.trust.name);

// A null key fetches nothing, so a viewer who may not see the enrolment never calls the route.
const { data: enrolment, error: loadError, mutate: refresh } = useSWRV<ITrustFlEnrolment>(
    () => (canSee.value ? `/trust/${props.trust.id}/fl-enrolment` : null),
    () => getTrustFlEnrolment(props.trust.id),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

const STATUS_LABELS: Record<IFlEnrolment["status"], string> = {
    PENDING: "Pending",
    APPROVED: "Enrolled",
    REJECTED: "Rejected"
};

// "Flower, Trust_3": the FL backend and the name the trust's client connects under.
const identityOf = (e: IFlEnrolment) => `${FL_BACKEND_LABELS[e.fl_backend]}, ${e.fl_name}`;

const decisionText = computed(() => {
    const current = enrolment.value?.current;
    if (!current) return "";
    const on = current.decided_at ? ` ${shortDate(current.decided_at)}` : "";
    // No approver: the hub renewed the certificate on the strength of the one before it.
    const decided = current.decided_by ? `Approved${on} by ${current.decided_by}` : `Renewed automatically${on}`;

    return current.expires_at ? `${decided} · Certificate expires ${shortDate(current.expires_at)}` : decided;
});

const revokeText = computed(() => {
    const current = enrolment.value?.current;
    if (current?.fl_backend === "flower") return "The trust's FL client is disconnected at once.";

    return "The certificate is not renewed again. It works until it expires"
        + `${current?.expires_at ? ` on ${shortDate(current.expires_at)}` : ""}.`;
});

const asking = ref<"approve" | "reject" | "revoke" | null>(null);
const typedFingerprint = ref("");
const askApprove = () => {
    typedFingerprint.value = "";
    asking.value = "approve";
};
// The hub does not show a hub admin the pending fingerprint, so only its shape can be checked here: SHA-256 as
// unpadded base64. The hub compares it with the request.
const looksLikeFingerprint = computed(() => /^SHA256:[A-Za-z0-9+/]{43}$/.test(typedFingerprint.value.trim()));

// What the hub refuses with, for a reply that carries no reason of its own.
const REFUSALS: Record<number, string> = {
    400: "The fingerprint does not match the request.",
    409: "This request is no longer pending.",
    503: "The hub cannot sign certificates yet. Ask the hub's operator."
};

const submitting = ref(false);
const act = async (failed: string, action: () => Promise<void>) => {
    submitting.value = true;
    try {
        await action();
    } catch (e) {
        const status = isAxiosError(e) ? e.response?.status : undefined;
        Snackbar.error({
            title: failed,
            text: extractErrorDetail(e, (status && REFUSALS[status]) || "Please try again.")
        });
    } finally {
        void refresh();
        submitting.value = false;
        asking.value = null;
    }
};

const approve = () => {
    const pending = enrolment.value?.pending;
    if (!pending || !looksLikeFingerprint.value) return;
    void act("FL enrolment not approved", () =>
        approveTrustFlEnrolment(props.trust.id, pending.id, typedFingerprint.value.trim()));
};
const reject = () => {
    const pending = enrolment.value?.pending;
    if (!pending) return;
    void act("FL enrolment not rejected", () => rejectTrustFlEnrolment(props.trust.id, pending.id));
};
const revoke = () => act("FL enrolment not revoked", () => revokeTrustFlEnrolment(props.trust.id));
</script>
