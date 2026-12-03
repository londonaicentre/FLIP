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

<!-- My Trust's settings panel (FLIP#2182), opened from the gear: the trust kit, the FL enrolment, then automatic
     upgrades. The same side-panel shell as the trust detail drawer; the page supplies each section through the
     default slot, divided by hairlines, so it keeps the fetches and the saves. -->
<template>
    <TransitionRoot as="template" :show="show">
        <Dialog as="div" class="fixed inset-0 z-10 overflow-hidden" :unmount="true" @close="emit('close')">
            <div class="absolute inset-0 overflow-hidden">
                <TransitionChild
                    as="template"
                    enter="ease-out duration-[250ms]"
                    enter-from="opacity-0"
                    enter-to="opacity-100"
                    leave="ease-out duration-[250ms]"
                    leave-from="opacity-100"
                    leave-to="opacity-0"
                >
                    <AiDialogOverlay />
                </TransitionChild>

                <div class="fixed inset-y-0 right-0 flex max-w-full pl-10">
                    <TransitionChild
                        as="template"
                        enter="transform transition ease-out duration-[250ms]"
                        enter-from="translate-x-full"
                        enter-to="translate-x-0"
                        leave="transform transition ease-out duration-[250ms]"
                        leave-from="translate-x-0"
                        leave-to="translate-x-full"
                    >
                        <div
                            data-test="settings-panel"
                            class="w-screen max-w-[460px] flex flex-col h-full bg-white dark:bg-dark-surface
                            border-l border-gray-200 dark:border-dark-border shadow-2xl dark:ring-1 dark:ring-white/20"
                        >
                            <div class="flex items-start justify-between gap-3 px-6 pt-[22px] pb-[18px] border-b border-gray-200 dark:border-dark-border">
                                <div class="min-w-0">
                                    <DialogTitle class="font-semibold text-[19px] text-gray-900 dark:text-gray-100">
                                        Trust settings
                                    </DialogTitle>
                                    <p class="text-note text-gray-600 dark:text-gray-300 mt-0.5 truncate">
                                        {{ trustLabel }}
                                    </p>
                                </div>
                                <button
                                    type="button"
                                    data-test="settings-close"
                                    class="shrink-0 p-1 -m-1 rounded text-gray-600 opacity-70 hover:opacity-100 transition dark:text-gray-300 focus:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
                                    @click="emit('close')"
                                >
                                    <span class="sr-only">Close</span>
                                    <icon-ph-x class="w-5 h-5" aria-hidden="true" />
                                </button>
                            </div>
                            <div class="flex-1 overflow-y-auto divide-y divide-gray-200 dark:divide-dark-border [&>*]:px-6 [&>*]:py-5">
                                <slot />
                            </div>
                        </div>
                    </TransitionChild>
                </div>
            </div>
        </Dialog>
    </TransitionRoot>
</template>

<script setup lang="ts">
import { Dialog, DialogTitle, TransitionChild, TransitionRoot } from "@headlessui/vue";

import AiDialogOverlay from "@/components/AiDialogOverlay/AiDialogOverlay.vue";

defineProps<{
    show: boolean;
    // "Guy's and St Thomas' NHS Foundation Trust · GSTT", under the title.
    trustLabel: string;
}>();

const emit = defineEmits<{ close: [] }>();
</script>
