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
    <Listbox
        :model-value="modelValue"
        as="div"
        class="relative"
        @update:model-value="(id: string) => emit('update:modelValue', id)"
    >
        <ListboxButton
            data-test="role-select-btn"
            aria-label="Role"
            class="flex items-center justify-between w-full py-2 pl-3 pr-2 text-sm text-left bg-white border border-gray-300 rounded-md shadow-sm cursor-default dark:bg-dark-raised dark:border-dark-border focus:outline-none focus:ring-1 focus:border-primary-500 focus:ring-primary-500 dark:focus:ring-primary-400 dark:focus:border-primary-400"
        >
            <RoleBadge v-if="selected" :role-name="selected.rolename" />
            <span v-else class="text-gray-500 dark:text-gray-300">Choose a role</span>
            <icon-mdi-chevron-down class="w-5 h-5 text-gray-400 dark:text-gray-300" aria-hidden="true" />
        </ListboxButton>
        <ListboxOptions
            class="absolute left-0 z-20 py-1 mt-1 bg-white border border-gray-200 rounded-md shadow-xl w-[30rem] max-w-[calc(100vw-5rem)] dark:bg-dark-raised dark:border-dark-border focus:outline-none"
        >
            <ListboxOption
                v-for="role in roles"
                :key="role.id"
                v-slot="{ active, selected: isSelected }"
                :value="role.id"
                as="template"
            >
                <li
                    class="flex items-start gap-3 px-3 py-2.5 cursor-pointer select-none"
                    :class="(active || isSelected) ? 'bg-primary-100 dark:bg-primary-900/40' : ''"
                    :data-test="`role-option-${roleSlug(role.rolename)}`"
                >
                    <span class="flex flex-col items-start min-w-0 gap-1 grow">
                        <RoleBadge :role-name="role.rolename" />
                        <span class="text-sm text-gray-600 dark:text-gray-300">{{ role.roledescription }}</span>
                    </span>
                    <icon-mdi-check
                        v-if="isSelected"
                        class="w-5 h-5 mt-0.5 shrink-0 text-primary-600 dark:text-primary-200"
                        aria-hidden="true"
                    />
                </li>
            </ListboxOption>
        </ListboxOptions>
    </Listbox>
</template>

<script setup lang="ts">
import { Listbox, ListboxButton, ListboxOption, ListboxOptions } from "@headlessui/vue";
import { computed } from "vue";

import { IRole } from "@/services/role-service";

import RoleBadge from "./RoleBadge.vue";

/**
 * Picks a user's one role. Closed, it shows the role's badge; open, each option
 * is the badge with the role's description, so the roles can be compared.
 */
const props = defineProps<{
    roles: IRole[];
    /** The selected role's id. */
    modelValue?: string;
}>();

const emit = defineEmits<{ "update:modelValue": [roleId: string] }>();

const selected = computed(() => props.roles.find(role => role.id === props.modelValue));

// "Trust Admin" -> "trust-admin", for the option's data-test.
const roleSlug = (rolename: string) => rolename.toLowerCase().replace(/\s+/g, "-");
</script>
