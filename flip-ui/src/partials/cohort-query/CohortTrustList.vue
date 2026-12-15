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
    <div data-test="cohort-trust-list" class="flex flex-col gap-3">
        <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <span class="text-sm font-semibold text-gray-900 dark:text-gray-100">
                Trusts
                <span data-test="trusts-included" class="font-normal text-gray-500 dark:text-gray-300">
                    {{ included.length }} of {{ trusts.length }} included
                </span>
            </span>
            <span class="text-xs text-gray-500 dark:text-gray-300">
                Point at a trust to pick it out in every chart; click it to leave it out or bring it back.
                <template v-if="hasOtherTrusts">Trusts past the eighth share one grey segment.</template>
            </span>
            <button
                v-if="included.length < trusts.length"
                type="button"
                data-test="include-all-trusts"
                class="ml-auto text-xs font-semibold text-primary-500 hover:text-primary-600 dark:text-primary-300"
                @click="emit('includeAll')"
            >
                Include all
            </button>
        </div>
        <ul role="group" aria-label="Trusts in the charts" class="flex flex-wrap gap-2">
            <li v-for="trust in trusts" :key="trust.id">
                <!-- Pressed while the trust is in the charts. The last one in stays: the charts need one. -->
                <button
                    type="button"
                    data-test="cohort-trust-chip"
                    class="inline-flex items-center gap-2 py-1 pl-2 pr-3 text-xs border rounded-full transition-colors
                    focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
                    :class="chipClass(trust.id)"
                    :aria-pressed="isIncluded(trust.id)"
                    :aria-disabled="isLast(trust.id)"
                    :title="isIncluded(trust.id)
                        ? (isLast(trust.id) ? `${trust.name} is the only trust left in the charts` : `Leave ${trust.name} out`)
                        : `Bring ${trust.name} back`"
                    @click="isLast(trust.id) || emit('toggle', trust.id)"
                    @mouseenter="emit('hover', trust.id)"
                    @mouseleave="emit('hover', null)"
                    @focus="emit('hover', trust.id)"
                    @blur="emit('hover', null)"
                >
                    <span
                        data-test="cohort-trust-swatch"
                        class="w-2.5 h-2.5 rounded-sm shrink-0 box-border"
                        :style="isIncluded(trust.id)
                            ? { background: trustColor(trust, darkMode) }
                            : { border: `1.5px solid ${trustColor(trust, darkMode)}` }"
                        aria-hidden="true"
                    />
                    <span class="font-semibold">{{ trust.code }}</span>
                    <span v-if="trust.name !== trust.code" class="hidden max-w-[14rem] truncate xl:inline">
                        {{ trust.name }}
                    </span>
                    <span class="tabular-nums opacity-70">{{ trust.total.toLocaleString("en-GB") }}</span>
                </button>
            </li>
        </ul>
    </div>
</template>

<script lang="ts" setup>
import { computed } from "vue";

import { ICohortTrust, trustColor } from "@/components/AiChart/cohortTrusts";
import { useSiteSettings } from "@/store/siteSettingsStore";

interface IProps {
    trusts: ICohortTrust[];
    included: string[];
    /** The trust picked out in the charts now, from the pointer here or over a chart. */
    active?: string | null;
}

const props = withDefaults(defineProps<IProps>(), { active: null });

const emit = defineEmits<{
    (e: "toggle", trustId: string): void;
    (e: "hover", trustId: string | null): void;
    (e: "includeAll"): void;
}>();

const siteSettings = useSiteSettings();

const darkMode = computed(() => siteSettings.getSettings.darkMode);

const isIncluded = (trustId: string): boolean => props.included.includes(trustId);

const isLast = (trustId: string): boolean => isIncluded(trustId) && props.included.length === 1;

const hasOtherTrusts = computed(() => props.trusts.some(trust => trust.slot === null));

// Each state keeps its light and dark text ink on one line, so the dark-mode contrast guard reads them together.
const CHIP = {
    out: "border-dashed border-gray-300 dark:border-dark-border-strong text-gray-500 dark:text-gray-300 line-through",
    active: "border-gray-400 dark:border-gray-500 bg-gray-100 dark:bg-dark-raised text-gray-900 dark:text-gray-100",
    in: "border-gray-200 dark:border-dark-border bg-white dark:bg-dark-surface text-gray-700 dark:text-gray-200"
};

const chipClass = (trustId: string): string => {
    if (!isIncluded(trustId)) return CHIP.out;

    return props.active === trustId ? CHIP.active : `${CHIP.in} hover:border-gray-300`;
};
</script>
