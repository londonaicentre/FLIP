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
                    {{ included.length }} of {{ trusts.length }} shown
                </span>
            </span>
            <span class="text-xs text-gray-500 dark:text-gray-300">
                Click a trust to take it away or bring it back; double-click (or Shift+click) to show only that trust.
                Point at a trust to pick it out.
                <template v-if="hasOtherTrusts">Trusts past the eighth share one grey segment.</template>
            </span>
            <button
                v-if="included.length < trusts.length"
                type="button"
                data-test="show-all-trusts"
                class="ml-auto text-xs font-semibold text-primary-500 hover:text-primary-600 dark:text-primary-300"
                @click="emit('showAll')"
            >
                Show all trusts
            </button>
        </div>
        <ul role="group" aria-label="Trusts to show" class="flex flex-wrap gap-2">
            <li v-for="trust in trusts" :key="trust.id">
                <!-- Pressed while the trust is in the charts. -->
                <button
                    type="button"
                    data-test="cohort-trust-chip"
                    class="inline-flex items-center gap-2 py-1 pl-2 pr-3 text-xs border rounded-full transition-colors
                    focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
                    :class="chipClass(trust.id)"
                    :aria-pressed="isShown(trust.id)"
                    :title="`${isShown(trust.id) ? 'Take away' : 'Bring back'} ${trust.name}; double-click to show only it`"
                    @click="onClick(trust.id, $event)"
                    @dblclick="onDoubleClick(trust.id)"
                    @mouseenter="emit('hover', trust.id)"
                    @mouseleave="emit('hover', null)"
                    @focus="emit('hover', trust.id)"
                    @blur="emit('hover', null)"
                >
                    <span
                        data-test="cohort-trust-swatch"
                        class="w-2.5 h-2.5 rounded-sm shrink-0 box-border"
                        :style="isShown(trust.id)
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
import { computed, onBeforeUnmount } from "vue";

import { ICohortTrust, trustColor } from "@/components/AiChart/cohortTrusts";
import { useSiteSettings } from "@/store/siteSettingsStore";

interface IProps {
    trusts: ICohortTrust[];
    /** The trusts in the charts. */
    included: string[];
    /** The trust picked out in the charts now, from the pointer here or over a chart. */
    active?: string | null;
}

const props = withDefaults(defineProps<IProps>(), { active: null });

const emit = defineEmits<{
    (e: "toggle", trustId: string): void;
    (e: "showOnly", trustId: string): void;
    (e: "hover", trustId: string | null): void;
    (e: "showAll"): void;
}>();

const siteSettings = useSiteSettings();

const darkMode = computed(() => siteSettings.getSettings.darkMode);

const isShown = (trustId: string): boolean => props.included.includes(trustId);

// How long a click waits to see whether it is the first of a double-click, so a double-click does not take the trust
// away and bring it back (redrawing every chart twice) before showing it alone.
const DOUBLE_CLICK_MS = 250;

// One waiting click per chip, so a quick click on another chip does not cancel this one's.
const pending = new Map<string, ReturnType<typeof setTimeout>>();

const cancelPending = (trustId?: string) => {
    for (const [id, timer] of pending) {
        if (trustId === undefined || id === trustId) {
            clearTimeout(timer);
            pending.delete(id);
        }
    }
};

// Showing one trust alone settles every other chip too, so the clicks still waiting are dropped rather than undoing it.
const showOnly = (trustId: string) => {
    cancelPending();
    emit("showOnly", trustId);
};

// A click takes the trust away or brings it back. Shift+click (Shift+Enter from the keyboard) shows it alone at once.
const onClick = (trustId: string, event: MouseEvent) => {
    if (event.shiftKey) {
        showOnly(trustId);

        return;
    }

    // The second click of a double-click lands here too: event.detail counts it, and the dblclick handler answers.
    if (event.detail > 1) return;

    cancelPending(trustId);
    pending.set(trustId, setTimeout(() => {
        pending.delete(trustId);
        emit("toggle", trustId);
    }, DOUBLE_CLICK_MS));
};

const onDoubleClick = (trustId: string) => showOnly(trustId);

onBeforeUnmount(() => cancelPending());

const hasOtherTrusts = computed(() => props.trusts.some(trust => trust.slot === null));

// Each state keeps its light and dark text ink on one line, so the dark-mode contrast guard reads them together.
const CHIP = {
    hidden: "border-gray-200 dark:border-dark-border text-gray-500 dark:text-gray-300",
    shown: "border-gray-200 dark:border-dark-border text-gray-800 dark:text-gray-100"
};

const chipClass = (trustId: string): string => {
    const state = isShown(trustId) ? CHIP.shown : CHIP.hidden;
    const background = props.active === trustId
        ? "bg-gray-100 dark:bg-dark-raised"
        : "bg-white dark:bg-dark-surface hover:border-gray-400";

    return `${state} ${background}`;
};
</script>
