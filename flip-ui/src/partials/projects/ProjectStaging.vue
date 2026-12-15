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
    <AiCard
        :id="PROJECT_STAGING_ANCHOR"
        ref="card"
        data-test="project-staging-card"
        :data-highlighted="outlined || undefined"
        :class="[
            'flex flex-col h-full scroll-mt-4 transition-shadow duration-500',
            outlined && 'ring-2 ring-primary-500 dark:ring-primary-400 ring-offset-2 ring-offset-body dark:ring-offset-dark-surface'
        ]"
    >
        <div class="p-4 shrink-0">
            <h2 class="text-lg font-semibold grow leading-loose">
                Project Staging
            </h2>
        </div>
        <Form
            v-if="trustsToStage?.length"
            v-slot="{errors}"
            :validation-schema="schema"
            :initial-values="{ trusts: [] }"
            class="flex flex-col flex-1 min-h-0"
            @submit="stageProject"
        >
            <!-- Same fill-height contract as ProjectApproval, which swaps into this slot
                 once the project is staged: the roster scrolls, Stage Project stays pinned
                 to the card bottom. The scroller wraps the <ul> rather than being the <ul>,
                 so its border-y stays pinned at the top of the scroll area. -->
            <div v-if="hasQuery" class="flex flex-col flex-1 min-h-0 w-full text-sm">
                <div class="w-full flex-1 min-h-0 overflow-y-auto">
                    <ul role="list" class="border-gray-200 divide-y divide-gray-200 border-y dark:border-dark-border dark:divide-dark-border">
                        <li v-for="trust in trustsToStage" :key="trust.id">
                            <div class="flex items-center py-4 transition hover:bg-gray-50 dark:hover:bg-dark-surface group">
                                <div class="flex items-center flex-1 px-4 grow">
                                    <div class="flex-1 min-w-0">
                                        <div>
                                            <p
                                                class="text-sm font-semibold truncate text-primary-600 dark:text-primary-200"
                                                :title="trust.name"
                                            >
                                                {{ trust.code || trust.name }}
                                            </p>
                                        </div>
                                    </div>
                                </div>
                                <div class="px-4">
                                    <AiSwitch
                                        name="trusts"
                                        :data-test="`${trust.name}-selector`"
                                        :value="trust.id"
                                        :disabled="staging"
                                        hide-error
                                        :label="{ enabled: 'Trust Included', disabled: 'Trust Excluded' }"
                                    />
                                </div>
                            </div>
                        </li>
                        <div v-if="errors.trusts" class="px-4 py-2 text-sm text-right text-red-600 dark:text-red-400">
                            {{ errors.trusts }}
                        </div>
                    </ul>
                </div>
                <div class="p-4 shrink-0 mt-auto">
                    <div class="inline-flex justify-end w-full space-x-4">
                        <AiButton
                            v-if="!isViewer"
                            class="ml-2"
                            primary
                            small
                            data-test="stage-project-btn"
                            :disabled="staging"
                            :loading="staging"
                            type="submit"
                        >
                            Stage Project
                        </AiButton>
                    </div>
                </div>
            </div>
            <template v-if="!hasQuery">
                <!-- No m-auto: it would centre the alert in the fill-height flex column
                     (the same fix ProjectStatus and LatestModels carry for their copy). -->
                <AiAlert
                    data-test="query-required-alert"
                    text="A cohort query is required before staging a project"
                    variant="info"
                    class="text-base shrink-0"
                    :rounded="false"
                    :bordered="false"
                    :close="true"
                />
                <div
                    class="relative flex flex-col items-center justify-center"
                    data-test="models-unapproved-status"
                >
                    <div class="flex w-full p-4 grow">
                        <div class="w-full space-y-2">
                            <AiSkeleton v-for="i in 2" :key="i" class="h-8 animate-none" />
                        </div>
                    </div>
                    <div>
                        <div class="absolute inset-0 top-0 w-full h-full backdrop-blur-sm" />
                    </div>
                </div>
            </template>
        </Form>
        <div v-if="!trustsToStage?.length">
            <AiAlert
                v-if="trustsLoadedCount > 0"
                :rounded="false"
                variant="info"
                text="No trusts have returned cohort results yet, so there is nothing to stage."
                :bordered="false"
            />
            <AiAlert
                v-else
                :rounded="false"
                variant="error"
                text="Unable to load Trusts, please try again. If the issue persists please contact the service desk."
                :bordered="false"
            />
        </div>
    </AiCard>
</template>

<script setup lang="ts">
import { Form } from "vee-validate";
import { ComponentPublicInstance, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { array, object, string } from "yup";

import AiAlert from "@/components/AiAlert/AiAlert.vue";
import AiButton from "@/components/AiButton/AiButton.vue";
import AiCard from "@/components/AiCard/AiCard.vue";
import { usePermissions } from "@/composables/usePermissions";
import { ITrustResponse } from "@/services/trust-service";
import { useTrustStore } from "@/store/trusts";
import { filterByQueriedTrustIds, PROJECT_STAGING_ANCHOR } from "@/utils/cohort/query";

interface IProjectStagingProps {
    staging: boolean;
    hasQuery: boolean;
    // Trust IDs that posted a successful, non-empty QueryResult. Stage
    // selector is intersected with this — late-joiners, never-responded,
    // errored, and empty (0-record/privacy-suppressed) trusts are all
    // excluded because we have no usable cohort count for them. Computed by
    // the parent as `respondedTrustIds − erroredTrustIds − emptyTrustIds`.
    stageableTrustIds?: string[];
    // Set when the researcher arrived from the cohort query page's "Next: stage project" link: the
    // card scrolls into view and is outlined for a few seconds.
    highlighted?: boolean;
}

interface IFormValue {
    trusts: string[];
}

const props = defineProps<IProjectStagingProps>();

const HIGHLIGHT_MS = 3_000;

const card = ref<ComponentPublicInstance | null>(null);
const outlined = ref(false);
let highlightTimer: ReturnType<typeof setTimeout> | undefined;

const highlight = () => {
    outlined.value = true;
    // jsdom has no scrollIntoView, hence the optional call.
    (card.value?.$el as HTMLElement | undefined)?.scrollIntoView?.({
        behavior: "smooth",
        block: "nearest"
    });
    clearTimeout(highlightTimer);
    highlightTimer = setTimeout(() => { outlined.value = false; }, HIGHLIGHT_MS);
};

// On mount rather than an immediate watch: the card has to be in the DOM to scroll to it.
onMounted(() => {
    if (props.highlighted) highlight();
});

watch(() => props.highlighted, (highlighted) => {
    if (highlighted) highlight();
});

onBeforeUnmount(() => clearTimeout(highlightTimer));

const emits = defineEmits(["staged"]);

const { isViewer } = usePermissions();

const trustsToStage = ref<ITrustResponse[]>();
// Total trusts the store returned, before the stageable-set filter. Lets the
// empty-state message tell "no trusts could be loaded" (a real error) apart
// from "trusts loaded, but none have returned cohort results yet".
const trustsLoadedCount = ref<number>(0);
const trustStore = useTrustStore();

watch([trustStore, () => props.stageableTrustIds], () => {
    const trusts = trustStore.trusts;
    trustsLoadedCount.value = trusts.length;

    trustsToStage.value = filterByQueriedTrustIds(trusts, props.stageableTrustIds);
}, { immediate: true });

const schema = object().shape({
    // vee-validate collects same-named checkboxes into an array, but until two
    // are checked it may hand a bare string through. Coerce to an array first
    // so the .of/.min checks always see the right shape.
    trusts: array()
        .transform((value) => (typeof value === "string" ? [value] : value))
        .of(string().required())
        .min(1, "You must select a minimum of one trust when staging.")
        .required("You must select a minimum of one trust when staging.")
});

const stageProject = (v: unknown) => {

    const formValue = v as IFormValue;

    if (formValue.trusts.length > 0) {
        emits("staged", formValue.trusts);
    }
};
</script>
