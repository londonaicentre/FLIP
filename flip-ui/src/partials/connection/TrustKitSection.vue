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

<!-- The trust's kit (keys + FL credentials, one encrypted file, FLIP#1852), a section of My Trust's settings panel
     (FLIP#2182). Only the trust's own admin and hub admins see it; for anyone else it renders nothing and asks the
     hub nothing. -->
<template>
    <section
        v-if="canManageKit"
        data-test="trust-kit-section"
        aria-labelledby="trust-kit-heading"
        class="space-y-3"
    >
        <div class="flex items-center justify-between gap-2">
            <h3 id="trust-kit-heading" class="text-base font-semibold text-gray-900 dark:text-gray-100">
                Trust kit
            </h3>
            <span
                v-if="status?.update_available"
                data-test="kit-update-chip"
                class="px-2 py-0.5 rounded-full text-xs font-semibold whitespace-nowrap bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
            >Update available</span>
        </div>
        <p class="text-sm text-gray-700 dark:text-gray-200">
            The keys and FL credentials this Trust's node runs with.
        </p>

        <p v-if="statusError" data-test="kit-error" class="text-note text-red-700 dark:text-red-300">
            The kit status could not be loaded. Reload the page to try again.
        </p>
        <p v-else-if="!status" data-test="kit-loading" class="text-note text-gray-600 dark:text-gray-300">
            Loading…
        </p>
        <template v-else>
            <p data-test="kit-status" class="text-note text-gray-600 dark:text-gray-300">
                <span v-if="kitIdentity">{{ kitIdentity }} · </span>{{ statusText }}
            </p>
            <div class="flex flex-wrap items-center gap-2">
                <AiButton primary data-test="kit-download-btn" @click="askDownload">
                    <icon-ph-download-simple class="w-4 h-4 mr-1.5" aria-hidden="true" />
                    Download kit
                </AiButton>
                <AiButton
                    v-if="status.keys_issued"
                    text
                    text-primary
                    data-test="kit-rotate-btn"
                    :disabled="!trust.code"
                    :tooltip="trust.code ? '' : 'This trust has no code, so new keys cannot be issued from here.'"
                    @click="asking = 'rotate'"
                >
                    Issue new keys
                </AiButton>
            </div>
        </template>
    </section>

    <template v-if="canManageKit">
        <AiConfirmModal
            :dialog="asking === 'download'"
            :title="`Download the ${trustLabel} trust kit`"
            :confirmation-text="downloadText"
            :continue-action="() => issue(false)"
            :submitting="submitting || !status"
            close-button-text="Cancel"
            continue-button-text="Download"
            @close-modal="asking = null"
        />

        <AiConfirmModal
            :dialog="asking === 'rotate'"
            :title="`Issue new keys for ${trustLabel}`"
            :typing-confirmation="trust.code ?? ''"
            :placeholder="trust.code ?? ''"
            :continue-action="() => issue(true)"
            :submitting="submitting"
            close-button-text="Cancel"
            continue-button-text="Issue new keys"
            @close-modal="asking = null"
        >
            <template #confirmation>
                <strong>The kit installed today will stop working.</strong>
                The trust goes offline until the new kit is installed on the trust host.
                <span class="block mt-2">Type {{ trust.code }} to confirm.</span>
            </template>
        </AiConfirmModal>
    </template>
</template>

<script setup lang="ts">
import { isAxiosError } from "axios";
import useSWRV from "swrv";
import { computed, ref } from "vue";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiConfirmModal from "@/components/AiModal/AiConfirmModal.vue";
import { usePermissions } from "@/composables/usePermissions";
import { downloadTrustKit,
    getTrustKitStatus,
    ITrustKitStatus,
    ITrustResponse,
    rotateTrustKit } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";
import { extractErrorDetail } from "@/utils/api-errors";
import { FL_BACKEND_LABELS } from "@/utils/connection-health";
import { issuedKit, saveKitFile } from "@/utils/issued-trust-kit";
import { Snackbar } from "@/utils/snackbar";
import { shortDate } from "@/utils/trust-decisions";

const props = defineProps<{ trust: Pick<ITrustResponse, "id" | "name" | "code"> }>();

const authStore = useAuthStore();
const { isAdmin } = usePermissions();
const isThisTrustsAdmin = computed(() => authStore.trustAdminOf?.id === props.trust.id);
const canManageKit = computed(() => isAdmin.value || isThisTrustsAdmin.value);

const trustLabel = computed(() => props.trust.code ?? props.trust.name);

// A null key fetches nothing, so a viewer who may not manage the kit never calls the route.
const { data: status, error: statusError, mutate: refreshStatus } = useSWRV<ITrustKitStatus>(
    () => (canManageKit.value ? `/trust/${props.trust.id}/kit` : null),
    () => getTrustKitStatus(props.trust.id),
    {
        dedupingInterval: 5_000,
        shouldRetryOnError: false
    }
);

const statusText = computed(() => {
    if (!status.value?.keys_issued) return "Not yet downloaded";
    const last = status.value.last_download;
    // Keys without a download: the trust was registered from the command line.
    if (!last) return "Keys issued; not downloaded from here";

    return `Downloaded ${shortDate(last.at)}${last.by ? ` by ${last.by}` : ""}`;
});

const downloadText = computed(() => {
    if (!status.value) return statusError.value ? "The kit status could not be loaded." : "Checking this trust's kit…";
    if (status.value.keys_issued) {
        return "This kit carries the current hub settings and FL credentials. It does not change the trust's keys. "
            + "The download is recorded against your account.";
    }
    const text = "The kit holds this trust's keys. Download it on a machine you trust, copy it to the trust host, "
        + "then delete the download. The download is recorded against your account.";

    return isThisTrustsAdmin.value
        ? text
        : `${text} This is the only download that carries the keys. After it, the site's admin will only get updates.`;
});

const asking = ref<"download" | "rotate" | null>(null);
const askDownload = () => {
    asking.value = "download";
};

// "Flower kit, slot Trust_1": which FL identity the kit carries.
const kitIdentity = computed(() => {
    if (!status.value) return "";
    const backend = `${FL_BACKEND_LABELS[status.value.fl_backend]} kit`;

    return status.value.fl_kit_slot ? `${backend}, slot ${status.value.fl_kit_slot}` : backend;
});
const submitting = ref(false);
const issue = async (newKeys: boolean) => {
    submitting.value = true;
    try {
        const kit = newKeys
            ? await rotateTrustKit(props.trust.id, props.trust.code ?? "")
            : await downloadTrustKit(props.trust.id);
        saveKitFile(kit);
        issuedKit.value = {
            ...kit,
            trustLabel: trustLabel.value
        };
    } catch (e) {
        // No reply is not a refusal: the hub issues the keys before it answers, so they may exist now.
        const maybeIssued = (newKeys || !status.value?.keys_issued) && isAxiosError(e) && !e.response;
        Snackbar.error({
            title: maybeIssued ? "No answer from the hub" : newKeys ? "New keys not issued" : "Kit not downloaded",
            text: maybeIssued
                ? "The hub did not answer, and may have issued this trust's keys all the same. If the kit status now "
                    + "shows them issued, use Issue new keys to get a kit that carries them."
                : extractErrorDetail(e, "The kit could not be built, please try again.")
        });
    } finally {
        void refreshStatus();
        submitting.value = false;
        asking.value = null;
    }
};
</script>
