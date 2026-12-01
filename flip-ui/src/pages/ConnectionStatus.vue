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
    name: Connection Status
</route>

<template>
    <div class="flex flex-col w-full h-full">
        <div class="w-full px-8 pt-8 pb-8 overflow-y-auto">
            <!-- Header — design ref: ConnectionA (CSHeader) in design_handoff_full/05_connection/connection.jsx -->
            <div class="mb-4">
                <p class="text-xs text-gray-500 dark:text-gray-300">
                    Federation · {{ trusts?.length ?? 0 }} {{ (trusts?.length ?? 0) === 1 ? "trust" : "trusts" }}
                    <span class="mx-1 text-gray-300 dark:text-gray-600">·</span>
                    <!-- The release the hub runs (FLIP#1204) — what a site's `make upgrade-onprem-trust`
                         moves it to, and what the drawer compares each trust's build against. -->
                    <span data-test="hub-version">Hub {{ hubVersion ?? "—" }}</span>
                </p>
                <div class="flex items-center justify-between gap-4">
                    <h1 class="text-3xl font-semibold font-heading mt-1 text-gray-900 dark:text-gray-100">
                        <span class="text-primary-600 underline decoration-4 decoration-primary-500/60 underline-offset-8 dark:text-white">Connection</span>
                        <span class="ml-2">status</span>
                    </h1>
                    <AiButton
                        v-if="isAdmin"
                        primary
                        large
                        class="shrink-0"
                        data-test="add-trust-btn"
                        aria-label="Add Trust"
                        tooltip="Add Trust"
                        @click="showAddTrustModal = true"
                    >
                        <icon-mdi-plus class="lg:mr-2" />
                        <span class="hidden lg:inline">Add Trust</span>
                    </AiButton>
                </div>
                <p class="mt-2 text-sm text-gray-500 dark:text-gray-300" data-test="subtitle">
                    {{ subtitle }}
                </p>
                <!-- Phones get one count line instead of the tiles. A trust in trouble is a link to its row;
                     zero counts stay muted. -->
                <p
                    v-if="trusts"
                    data-test="state-counts"
                    class="flex flex-wrap items-center gap-x-2 mt-1 text-sm text-gray-500 dark:text-gray-300 md:hidden"
                >
                    <template v-for="(tile, i) in TILES" :key="tile.key">
                        <span v-if="i" aria-hidden="true">·</span>
                        <component
                            :is="isCountLink(tile) ? 'button' : 'span'"
                            :type="isCountLink(tile) ? 'button' : undefined"
                            :data-test="`state-count-${tile.key}`"
                            class="inline-flex items-center gap-1.5"
                            :class="isCountLink(tile)
                                ? ['font-bold hover:underline', tile.text]
                                : stateCounts[tile.key] ? 'text-gray-700 dark:text-gray-200' : ''"
                            @click="isCountLink(tile) && focusFirstTrust(tile.key)"
                        >
                            <span
                                class="inline-block w-2 h-2 rounded-full"
                                :class="stateCounts[tile.key] ? tile.dot : 'bg-gray-300 dark:bg-gray-600'"
                                aria-hidden="true"
                            />
                            {{ stateCounts[tile.key] }} {{ tile.label.toLowerCase() }}
                        </component>
                    </template>
                </p>
            </div>

            <!-- View toggle: list (ConnectionA) vs radial (ConnectionD) -->
            <div class="flex items-center justify-end mb-3 gap-2">
                <span class="text-xs text-gray-500 dark:text-gray-300">View</span>
                <div
                    role="tablist"
                    aria-label="Connection view"
                    class="inline-flex bg-gray-100 dark:bg-dark-surface rounded-lg p-1 ring-1 ring-black/5 dark:ring-white/10"
                >
                    <button
                        type="button"
                        role="tab"
                        :aria-selected="viewMode === 'list'"
                        data-test="view-toggle-list"
                        class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-all"
                        :class="viewMode === 'list'
                            ? 'bg-white dark:bg-dark-canvas text-gray-900 dark:text-gray-100 shadow-sm'
                            : 'text-gray-500 hover:text-gray-800 dark:text-gray-300 dark:hover:text-gray-200'"
                        @click="viewMode = 'list'"
                    >
                        <icon-ph-list-bullets class="w-4 h-4" />
                        List
                    </button>
                    <button
                        type="button"
                        role="tab"
                        :aria-selected="viewMode === 'radial'"
                        data-test="view-toggle-radial"
                        class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-all"
                        :class="viewMode === 'radial'
                            ? 'bg-white dark:bg-dark-canvas text-gray-900 dark:text-gray-100 shadow-sm'
                            : 'text-gray-500 hover:text-gray-800 dark:text-gray-300 dark:hover:text-gray-200'"
                        @click="viewMode = 'radial'"
                    >
                        <icon-ph-share-network class="w-4 h-4" />
                        Topology
                    </button>
                </div>
            </div>

            <!-- Filter tiles: one per connection state, each a toggle (models-page idiom).
                 Click the active tile to reset. -->
            <div v-if="viewMode === 'list'" class="hidden md:flex flex-wrap gap-3 mb-4">
                <button
                    v-for="tile in TILES"
                    :key="tile.key"
                    type="button"
                    :data-test="`filter-tile-${tile.key}`"
                    :aria-pressed="activeTile === tile.key"
                    class="flex-1 min-w-[150px] rounded-xl border bg-white px-4 py-3 text-left transition dark:bg-dark-surface"
                    :class="activeTile === tile.key
                        ? [tile.ring, 'ring-[3px]']
                        : 'border-gray-200 hover:border-gray-300 dark:border-dark-border dark:hover:border-dark-border-strong'"
                    @click="toggleTile(tile.key)"
                >
                    <div class="flex items-center gap-2">
                        <span class="inline-block w-2 h-2 rounded-full" :class="tile.dot" />
                        <span class="text-xs text-gray-500 dark:text-gray-300">
                            {{ tile.label }}
                        </span>
                    </div>
                    <div
                        :data-test="`filter-tile-count-${tile.key}`"
                        class="mt-1 text-2xl font-bold tabular-nums text-gray-900 dark:text-gray-100"
                    >
                        {{ stateCounts[tile.key] }}
                    </div>
                </button>
            </div>

            <!-- Status table (ConnectionA table) -->
            <AiCard v-if="viewMode === 'list'" ref="trustList">
                <div v-if="!trusts" class="p-8 text-center">
                    <AiLoader />
                </div>
                <template v-else>
                    <!-- Mobile: stacked two-line trust rows (design handoff 3a) — the
                         7-column table collapses badly below sm. Same data, same sort
                         state, no horizontal squashing. -->
                    <div data-test="trusts-stacked-list" class="sm:hidden">
                        <div
                            class="flex items-center gap-2 px-4 py-2 bg-gray-50 border-b border-gray-200
                            dark:bg-dark-surface dark:border-dark-border"
                        >
                            <span class="flex-1 text-xs text-gray-500 dark:text-gray-300">
                                Trusts
                            </span>
                            <Menu as="div" class="relative">
                                <MenuButton
                                    data-test="mobile-sort-btn"
                                    class="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-bold rounded
                                    border border-gray-300 bg-white text-gray-700 dark:text-gray-300
                                    dark:border-dark-border-strong dark:bg-dark-canvas transition
                                    hover:bg-gray-100 dark:hover:bg-dark-surface"
                                >
                                    Sort: {{ activeSortLabel }} {{ sortDir === "asc" ? "↑" : "↓" }}
                                </MenuButton>
                                <MenuItems
                                    class="absolute right-0 z-10 mt-1 w-40 py-1 origin-top-right bg-white rounded-md
                                    shadow-lg ring-1 ring-black/5 dark:bg-dark-canvas dark:ring-white/20
                                    focus:outline-none"
                                >
                                    <MenuItem
                                        v-for="opt in mobileSortOptions"
                                        :key="opt.key"
                                        v-slot="{ active }"
                                    >
                                        <button
                                            type="button"
                                            :data-test="`mobile-sort-${opt.key}`"
                                            class="flex items-center justify-between w-full px-3 py-2 text-sm text-left
                                            text-gray-700 dark:text-gray-300"
                                            :class="{ 'bg-gray-100 dark:bg-dark-surface': active }"
                                            @click="toggleSort(opt.key)"
                                        >
                                            {{ opt.label }}
                                            <span v-if="sortKey === opt.key" class="text-primary-600 dark:text-primary-300">
                                                {{ sortDir === "asc" ? "↑" : "↓" }}
                                            </span>
                                        </button>
                                    </MenuItem>
                                </MenuItems>
                            </Menu>
                        </div>
                        <div class="divide-y divide-gray-100 dark:divide-dark-border">
                            <div
                                v-for="t in displayedTrusts"
                                :key="t.id"
                                data-test="trust-row-mobile"
                                :data-trust-state="t._state"
                                role="button"
                                tabindex="0"
                                class="px-4 py-3 cursor-pointer focus-visible:outline focus-visible:outline-2
                                focus-visible:outline-primary-500 dark:focus-visible:outline-primary-300"
                                :class="t._state === 'offline' ? 'bg-red-50/40 dark:bg-red-900/10' : ''"
                                @click="openDrawer(t.id)"
                                @keydown.enter="openDrawer(t.id)"
                                @keydown.space.prevent="openDrawer(t.id)"
                            >
                                <div class="flex items-start gap-2.5">
                                    <span class="inline-block w-2 h-2 mt-[5px] rounded-full shrink-0" :class="dotClass(t._state)" />
                                    <div class="flex-1 min-w-0">
                                        <div class="font-semibold text-sm text-gray-900 dark:text-gray-100">
                                            {{ t.name }}
                                        </div>
                                        <div
                                            v-if="t.code && t.code !== t.name"
                                            data-test="trust-code-mobile"
                                            class="font-mono text-xs text-gray-500 dark:text-gray-300 mt-0.5"
                                        >
                                            {{ t.code }}
                                        </div>
                                    </div>
                                    <span
                                        class="inline-block px-2 py-0.5 rounded text-xs font-medium shrink-0"
                                        :class="pillClass(t._state)"
                                    >
                                        {{ stateLabel(t._state) }}
                                    </span>
                                </div>
                                <div class="flex items-center gap-1.5 mt-2 pl-[18px]">
                                    <span class="text-note text-gray-600 dark:text-gray-300">
                                        {{ t.region ?? "—" }}
                                    </span>
                                    <span class="text-gray-300 dark:text-gray-600">·</span>
                                    <span
                                        data-test="trust-heartbeat-mobile"
                                        class="text-note tabular-nums"
                                        :class="t._state === 'offline'
                                            ? 'text-red-600 dark:text-red-400'
                                            : 'text-gray-600 dark:text-gray-300'"
                                    >
                                        {{ heartbeatText(t.last_heartbeat) }}
                                    </span>
                                    <template v-if="showProjectCounts">
                                        <span class="text-gray-300 dark:text-gray-600">·</span>
                                        <span
                                            data-test="trust-projects-mobile"
                                            class="text-note tabular-nums text-gray-600 dark:text-gray-300"
                                        >
                                            {{ t.project_count }} {{ t.project_count === 1 ? "project" : "projects" }}
                                        </span>
                                    </template>
                                    <template v-if="jobCount(t)">
                                        <span class="text-gray-300 dark:text-gray-600">·</span>
                                        <span
                                            data-test="trust-jobs-mobile"
                                            class="text-note tabular-nums text-gray-600 dark:text-gray-300"
                                        >
                                            {{ jobCount(t) }} {{ jobCount(t) === 1 ? "job" : "jobs" }}
                                        </span>
                                    </template>
                                    <span class="flex-1" />
                                    <span
                                        v-if="isAdmin && upgradeFor(t.id)"
                                        data-test="trust-upgrade-mobile"
                                        class="inline-block px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0"
                                        :class="upgradeClass(upgradeFor(t.id)!)"
                                        :title="upgradeTitle(upgradeFor(t.id)!)"
                                    >
                                        {{ upgradeLabel(upgradeFor(t.id)!) }}
                                    </span>
                                    <span
                                        data-test="trust-services-mobile"
                                        class="inline-flex items-center gap-[5px] shrink-0"
                                    >
                                        <span
                                            v-for="svc in t._services"
                                            :key="svc.key"
                                            :title="`${svc.label} · ${svc.status}`"
                                            class="inline-block w-[7px] h-[7px] rounded-full"
                                            :class="SERVICE_DOT_CLASSES[svc.status]"
                                        />
                                        <span
                                            v-for="row in t._flClients"
                                            :key="flClientLabel(row)"
                                            data-test="fl-client-dot"
                                            :title="`${flClientLabel(row)} · ${row.status}`"
                                            class="inline-block w-[7px] h-[7px] rounded-full"
                                            :class="SERVICE_DOT_CLASSES[row.status]"
                                        />
                                    </span>
                                </div>
                            </div>
                            <div v-if="!displayedTrusts.length" class="text-center py-6 text-gray-500 dark:text-gray-300">
                                {{ activeTile ? "No trusts match this filter." : "No trusts registered yet." }}
                            </div>
                        </div>
                    </div>
                    <div class="hidden sm:block overflow-x-auto">
                        <!-- ring-0/shadow-none + transparent tbody override main.css's global
                             table chrome (ring, shadow, dark:bg-gray-800 tbody, gray-700
                             dividers) so dark mode shows the card canvas through the rows,
                             matching the stacked mobile list. -->
                        <!-- Automatic layout: every column but Trust shrinks to its content and never wraps
                             (whitespace-nowrap on the rows and headers), so none is squeezed; Trust (w-full,
                             max-w-0) takes what is left and truncates. The minimum width keeps Trust readable
                             on a narrow screen, where the wrapper scrolls instead. -->
                        <table
                            class="w-full ring-0 shadow-none min-w-[880px]"
                        >
                            <thead>
                                <tr class="bg-gray-50 dark:bg-dark-surface border-b border-gray-200 dark:border-dark-border">
                                    <th
                                        v-for="col in visibleColumns"
                                        :key="col.key ?? col.label"
                                        :data-test="col.key ? `sort-header-${col.key}` : undefined"
                                        class="px-4 py-3 text-xs text-gray-500 dark:text-gray-300 font-medium select-none whitespace-nowrap"
                                        :class="[
                                            col.align === 'right' ? 'text-right' : 'text-left',
                                            col.width ?? '',
                                            col.key ? 'cursor-pointer hover:text-gray-700 dark:hover:text-gray-200' : ''
                                        ]"
                                        @click="col.key ? toggleSort(col.key) : undefined"
                                    >
                                        {{ col.label }}
                                        <span
                                            v-if="col.key && sortKey === col.key"
                                            class="ml-1 text-primary-600 dark:text-primary-300"
                                        >{{ sortDir === "asc" ? "↑" : "↓" }}</span>
                                    </th>
                                </tr>
                            </thead>
                            <tbody class="dark:bg-transparent divide-gray-100 dark:divide-dark-border">
                                <tr
                                    v-for="(t, idx) in displayedTrusts"
                                    :key="t.id"
                                    data-test="trust-row"
                                    :data-trust-state="t._state"
                                    role="button"
                                    tabindex="0"
                                    class="cursor-pointer group whitespace-nowrap hover:bg-gray-50
                                    dark:hover:bg-dark-surface/60 focus-visible:outline focus-visible:outline-2
                                    focus-visible:outline-primary-500 dark:focus-visible:outline-primary-300"
                                    :class="[
                                        idx > 0 ? 'border-t border-gray-100 dark:border-dark-border' : '',
                                        t._state === 'offline' ? 'bg-red-50/40 dark:bg-red-900/10' : ''
                                    ]"
                                    @click="openDrawer(t.id)"
                                    @keydown.enter="openDrawer(t.id)"
                                    @keydown.space.prevent="openDrawer(t.id)"
                                >
                                    <td class="px-4 py-4 align-middle relative">
                                        <span
                                            data-test="trust-accent"
                                            aria-hidden="true"
                                            class="absolute inset-y-0 left-0 w-[3px]"
                                            :class="ACCENT_CLASSES[t._state]"
                                        />
                                        <div class="inline-flex items-center gap-2">
                                            <span class="inline-block w-2 h-2 rounded-full" :class="dotClass(t._state)" />
                                            <span
                                                class="inline-block px-2 py-0.5 rounded text-xs font-medium"
                                                :class="pillClass(t._state)"
                                            >
                                                {{ stateLabel(t._state) }}
                                            </span>
                                        </div>
                                    </td>
                                    <td class="px-4 py-4 align-middle max-w-0">
                                        <div class="flex flex-col min-w-0">
                                            <span
                                                class="font-semibold text-base text-gray-900 dark:text-gray-100 truncate"
                                                data-test="trust-name"
                                            >
                                                {{ t.name }}
                                            </span>
                                            <span
                                                v-if="t.code && t.code !== t.name"
                                                class="font-mono text-xs text-gray-500 dark:text-gray-300 mt-0.5 truncate"
                                                data-test="trust-code"
                                            >
                                                {{ t.code }}
                                            </span>
                                            <span
                                                v-if="t._failing.length"
                                                data-test="trust-failing"
                                                class="text-note mt-0.5 truncate"
                                                :class="t._state === 'offline'
                                                    ? 'text-red-600 dark:text-red-400'
                                                    : 'text-amber-600 dark:text-amber-400'"
                                            >
                                                {{ t._failing.map(f => f.text).join(" · ") }}
                                            </span>
                                        </div>
                                    </td>
                                    <td class="px-4 py-4 align-middle text-base text-gray-600 dark:text-gray-300">
                                        {{ t.region ?? "—" }}
                                    </td>
                                    <td
                                        v-if="showProjectCounts"
                                        data-test="trust-projects"
                                        class="px-4 py-4 align-middle text-right text-base tabular-nums text-gray-900 dark:text-gray-100"
                                    >
                                        {{ t.project_count }}
                                    </td>
                                    <td
                                        class="px-4 py-4 align-middle text-sm tabular-nums"
                                        :class="t._state === 'offline' ? 'text-red-600 dark:text-red-400' : 'text-gray-600 dark:text-gray-300'"
                                        data-test="trust-heartbeat"
                                    >
                                        {{ heartbeatText(t.last_heartbeat) }}
                                    </td>
                                    <td class="px-4 py-4 align-middle" data-test="trust-services">
                                        <div class="flex items-center gap-[5px]">
                                            <span
                                                v-for="svc in t._services"
                                                :key="svc.key"
                                                :title="`${svc.label} · ${svc.status}`"
                                                class="inline-block w-[7px] h-[7px] rounded-full"
                                                :class="SERVICE_DOT_CLASSES[svc.status]"
                                            />
                                            <span
                                                v-for="row in t._flClients"
                                                :key="flClientLabel(row)"
                                                data-test="fl-client-dot"
                                                :title="`${flClientLabel(row)} · ${row.status}`"
                                                class="inline-block w-[7px] h-[7px] rounded-full"
                                                :class="SERVICE_DOT_CLASSES[row.status]"
                                            />
                                        </div>
                                    </td>
                                    <td v-if="isAdmin" class="px-4 py-4 align-middle" data-test="trust-upgrade">
                                        <span
                                            v-if="upgradeFor(t.id)"
                                            class="inline-block px-2 py-0.5 rounded text-[11px] font-medium whitespace-nowrap"
                                            :class="upgradeClass(upgradeFor(t.id)!)"
                                            :title="upgradeTitle(upgradeFor(t.id)!)"
                                        >
                                            {{ upgradeLabel(upgradeFor(t.id)!) }}
                                        </span>
                                        <span v-else class="text-gray-400 dark:text-gray-300">—</span>
                                    </td>
                                    <td
                                        v-if="isAdmin"
                                        class="px-4 py-4 align-middle text-xs tabular-nums text-gray-600 dark:text-gray-300 whitespace-nowrap"
                                        data-test="trust-jobs"
                                    >
                                        <span v-for="line in jobLines(t)" :key="line" class="block">{{ line }}</span>
                                        <span v-if="!jobCount(t)">—</span>
                                    </td>
                                    <td class="px-4 py-4 align-middle">
                                        <icon-ph-caret-right
                                            class="w-4 h-4 opacity-50 text-gray-600 dark:text-gray-300
                                            transition-transform group-hover:translate-x-1"
                                        />
                                    </td>
                                </tr>
                                <tr v-if="!displayedTrusts.length">
                                    <td
                                        :colspan="visibleColumns.length"
                                        class="text-center py-6 text-gray-500 dark:text-gray-300"
                                    >
                                        {{ activeTile ? "No trusts match this filter." : "No trusts registered yet." }}
                                    </td>
                                </tr>
                            </tbody>
                        </table>
                    </div>
                </template>
            </AiCard>

            <!-- Radial view (ConnectionD) — design ref: design_handoff_full/05_connection/connection-2.jsx -->
            <div v-else class="grid grid-cols-1 lg:grid-cols-[1fr_360px] gap-4 items-stretch">
                <AiCard
                    class="relative overflow-hidden h-[560px]"
                >
                    <div class="absolute top-4 left-5 z-10">
                        <div class="text-xs text-gray-500 dark:text-gray-300">
                            Federation topology · Live
                        </div>
                        <div class="mt-1 text-note text-gray-500 dark:text-gray-300">
                            {{ trusts?.length ?? 0 }}
                            {{ (trusts?.length ?? 0) === 1 ? "trust" : "trusts" }} connected to FLIP
                        </div>
                    </div>

                    <div
                        data-test="radial-legend"
                        class="absolute top-4 right-5 z-10 flex flex-col items-start gap-1.5 bg-white
                        dark:bg-dark-canvas px-3 py-2 border border-gray-200 dark:border-dark-border rounded-lg"
                    >
                        <span
                            v-for="tile in TILES"
                            :key="tile.key"
                            class="inline-flex items-center gap-1.5 text-xs text-gray-700 dark:text-gray-300"
                        >
                            <span class="inline-block w-2 h-2 rounded-full" :class="tile.dot" />
                            {{ tile.label }}
                        </span>
                    </div>

                    <div v-if="!trusts" class="absolute inset-0 flex items-center justify-center">
                        <AiLoader />
                    </div>

                    <svg
                        v-else
                        viewBox="0 0 760 760"
                        preserveAspectRatio="xMidYMid meet"
                        class="w-full h-full block"
                        data-test="connection-radial-svg"
                    >
                        <defs>
                            <radialGradient id="hub-glow" cx="50%" cy="50%" r="50%">
                                <stop offset="0%" stop-color="#61366E" stop-opacity="0.5" />
                                <stop offset="60%" stop-color="#61366E" stop-opacity="0.08" />
                                <stop offset="100%" stop-color="#61366E" stop-opacity="0" />
                            </radialGradient>
                        </defs>

                        <!-- Concentric ring guides -->
                        <circle
                            v-for="(m, i) in [0.65, 0.85, 1.0]"
                            :key="`ring-${i}`"
                            :cx="radial.cx"
                            :cy="radial.cy"
                            :r="radial.R * m"
                            fill="none"
                            class="stroke-gray-200 dark:stroke-gray-600"
                            data-test="radial-ring"
                            :stroke-width="i === 2 ? 1.2 : 0.8"
                            :stroke-dasharray="i === 2 ? 'none' : '2 4'"
                        />

                        <!-- Hub glow -->
                        <circle :cx="radial.cx" :cy="radial.cy" r="120" fill="url(#hub-glow)" />

                        <!-- Spokes -->
                        <g>
                            <g v-for="node in radialNodes" :key="`spoke-${node.id}`">
                                <!-- An offline spoke is a solid line broken in the middle, a tiny dot
                                     capping each side of the break; pathLength makes the dash pattern
                                     a share of the spoke, whatever its length. -->
                                <line
                                    :x1="radial.cx"
                                    :y1="radial.cy"
                                    :x2="node.x"
                                    :y2="node.y"
                                    :stroke="node.state === 'offline' ? '#ef4444' : DOT_HEX[node.state]"
                                    :stroke-width="SPOKE_WIDTH[node.state]"
                                    :stroke-opacity="node.state === 'offline' ? 0.6 : node.state === 'online' ? 0.5 : 0.2"
                                    pathLength="100"
                                    :stroke-dasharray="node.state === 'offline' ? OFFLINE_DASH : 'none'"
                                    :class="SPOKE_DARK[node.state]"
                                    data-test="spoke"
                                />
                                <template v-if="node.state === 'offline'">
                                    <circle
                                        v-for="end in OFFLINE_BREAK"
                                        :key="end"
                                        :cx="radial.cx + (node.x - radial.cx) * end / 100"
                                        :cy="radial.cy + (node.y - radial.cy) * end / 100"
                                        r="2.2"
                                        fill="#ef4444"
                                        fill-opacity="0.8"
                                        class="dark:fill-red-400"
                                        data-test="spoke-break-cap"
                                    />
                                </template>
                                <!-- Each pulse gradient runs hub to trust in user space. A shared
                                     bounding-box gradient paints nothing on a vertical or horizontal
                                     spoke (zero-width box) and slides along x on the rest (FLIP#1980). -->
                                <template v-if="node.state === 'online'">
                                    <defs>
                                        <linearGradient
                                            :id="`link-pulse-${node.id}`"
                                            data-test="spoke-pulse-gradient"
                                            gradientUnits="userSpaceOnUse"
                                            :x1="radial.cx"
                                            :y1="radial.cy"
                                            :x2="node.x"
                                            :y2="node.y"
                                        >
                                            <stop offset="0%" stop-color="#a78bfa" stop-opacity="0.1" />
                                            <stop offset="50%" stop-color="#d946ef" stop-opacity="0.9" />
                                            <stop offset="100%" stop-color="#a78bfa" stop-opacity="0.1" />
                                            <animate
                                                v-for="a in pulseSweep(node)"
                                                :key="a.attr"
                                                :attributeName="a.attr"
                                                :values="a.values"
                                                dur="2.4s"
                                                repeatCount="indefinite"
                                            />
                                        </linearGradient>
                                    </defs>
                                    <line
                                        :x1="radial.cx"
                                        :y1="radial.cy"
                                        :x2="node.x"
                                        :y2="node.y"
                                        data-test="spoke-pulse"
                                        :stroke="`url(#link-pulse-${node.id})`"
                                        stroke-width="3.2"
                                        stroke-linecap="round"
                                    />
                                </template>
                            </g>
                        </g>

                        <!-- Hub at centre: FLIP logo on a white disc, animated halo -->
                        <g>
                            <circle
                                :cx="radial.cx"
                                :cy="radial.cy"
                                r="44"
                                fill="none"
                                stroke="#61366E"
                                stroke-opacity="0.25"
                                stroke-width="1"
                            >
                                <animate attributeName="r" values="44;64;44" dur="2.2s" repeatCount="indefinite" />
                                <animate attributeName="stroke-opacity" values="0.5;0;0.5" dur="2.2s" repeatCount="indefinite" />
                            </circle>
                            <circle
                                :cx="radial.cx"
                                :cy="radial.cy"
                                r="40"
                                fill="#ffffff"
                                stroke="#61366E"
                                stroke-width="3"
                            />
                            <image
                                href="/images/flip-logo-icon.webp"
                                :x="radial.cx - 28"
                                :y="radial.cy - 28"
                                width="56"
                                height="56"
                                preserveAspectRatio="xMidYMid meet"
                            />
                        </g>

                        <!-- Trust nodes + labels -->
                        <g>
                            <g
                                v-for="node in radialNodes"
                                :key="`node-${node.id}`"
                                style="cursor: pointer;"
                                @mouseenter="hoverTrustId = node.id"
                                @mouseleave="hoverTrustId = null"
                            >
                                <circle
                                    v-if="hoverTrustId === node.id"
                                    :cx="node.x"
                                    :cy="node.y"
                                    :r="node.r + 8"
                                    :fill="DOT_HEX[node.state]"
                                    opacity="0.18"
                                />
                                <circle
                                    :cx="node.x"
                                    :cy="node.y"
                                    :r="node.r"
                                    fill="#ffffff"
                                    :stroke="DOT_HEX[node.state]"
                                    stroke-width="3"
                                />
                                <circle :cx="node.x" :cy="node.y" :r="node.r - 4" :fill="DOT_HEX[node.state]" />
                                <g v-if="node.state === 'offline'">
                                    <line
                                        :x1="node.x - node.r * 0.4"
                                        :y1="node.y - node.r * 0.4"
                                        :x2="node.x + node.r * 0.4"
                                        :y2="node.y + node.r * 0.4"
                                        stroke="#fff"
                                        stroke-width="1.6"
                                    />
                                    <line
                                        :x1="node.x - node.r * 0.4"
                                        :y1="node.y + node.r * 0.4"
                                        :x2="node.x + node.r * 0.4"
                                        :y2="node.y - node.r * 0.4"
                                        stroke="#fff"
                                        stroke-width="1.6"
                                    />
                                </g>
                                <text
                                    :x="node.labelX"
                                    :y="node.labelY + 1"
                                    :text-anchor="node.anchor"
                                    font-family="ui-monospace, monospace"
                                    font-size="12"
                                    font-weight="600"
                                    class="fill-gray-700 dark:fill-gray-100"
                                    letter-spacing="0.04em"
                                >
                                    {{ node.shortLabel }}
                                </text>
                                <text
                                    v-if="showProjectCounts"
                                    :x="node.labelX"
                                    :y="node.labelY + 15"
                                    :text-anchor="node.anchor"
                                    font-size="12"
                                    class="fill-gray-500 dark:fill-gray-300"
                                >
                                    {{ node.project_count }} {{ node.project_count === 1 ? "project" : "projects" }}
                                </text>
                            </g>
                        </g>
                    </svg>

                    <!-- Live count: online trusts -->
                    <div class="absolute bottom-4 left-5 z-10 flex gap-4 items-center">
                        <span class="inline-flex items-center gap-2">
                            <span class="inline-block w-2 h-2 rounded-full bg-fuchsia-500 animate-pulse" />
                            <span class="text-xs tabular-nums text-gray-700 dark:text-gray-300">
                                {{ onlineCount }} online
                            </span>
                        </span>
                    </div>
                </AiCard>

                <!-- Side panel: incidents + hover detail -->
                <AiCard class="p-0 flex flex-col overflow-hidden">
                    <div class="px-5 py-4 border-b border-gray-200 dark:border-dark-border">
                        <div class="text-xs text-gray-500 dark:text-gray-300">
                            Incidents · open
                        </div>
                    </div>
                    <div v-if="incidents.length" data-test="radial-incidents">
                        <div
                            v-for="t in incidents"
                            :key="t.id"
                            class="px-5 py-3.5 border-b border-gray-100 dark:border-dark-border flex flex-col gap-1.5"
                        >
                            <div class="flex justify-between items-center">
                                <span class="font-semibold text-note text-gray-900 dark:text-gray-100">
                                    {{ t.code || t.name }}
                                </span>
                                <span class="inline-block px-2 py-0.5 rounded text-xs font-medium" :class="pillClass(t._state)">
                                    {{ stateLabel(t._state) }}
                                </span>
                            </div>
                            <span
                                class="text-note"
                                :class="t._state === 'offline' ? 'text-red-600 dark:text-red-400' : 'text-amber-600 dark:text-amber-400'"
                            >
                                {{ t._state === "offline" ? "Unreachable" : "Heartbeat" }} ·
                                {{ heartbeatText(t.last_heartbeat) }}
                            </span>
                        </div>
                    </div>
                    <div v-else class="px-5 py-4 text-sm text-gray-500 dark:text-gray-300">
                        No open incidents.
                    </div>

                    <div class="px-5 py-4 border-t border-gray-200 dark:border-dark-border mt-auto">
                        <div class="text-xs text-gray-500 dark:text-gray-300">
                            Trust detail
                        </div>
                    </div>
                    <div
                        v-if="hoveredTrust"
                        class="px-5 py-3 flex flex-col gap-1 border-t border-gray-100 dark:border-dark-border"
                        data-test="radial-hover-detail"
                    >
                        <span class="font-semibold text-note text-gray-900 dark:text-gray-100">
                            {{ hoveredTrust.code || hoveredTrust.name }}
                        </span>
                        <span class="text-note text-gray-500 dark:text-gray-300">
                            {{ hoveredTrust.region ?? "—" }} · {{ heartbeatText(hoveredTrust.last_heartbeat) }}
                        </span>
                    </div>
                    <div
                        v-else
                        class="px-5 py-3 text-sm text-gray-500 dark:text-gray-300 border-t border-gray-100 dark:border-dark-border"
                    >
                        Hover a trust on the topology to see details.
                    </div>
                </AiCard>
            </div>

            <!-- FL nets status — relocated from the standalone Connection Status (FL nets) page -->
            <div class="mt-6">
                <FLNetsCard :trusts="trusts" />
            </div>
        </div>
    </div>

    <AddTrustModal
        :dialog="showAddTrustModal"
        @close-modal="showAddTrustModal = false"
        @on-success="onTrustCreated"
    />

    <TrustDetailDrawer
        :trust="selectedTrust"
        :show="!!selectedTrust"
        :hub-version="hubVersion"
        @close="selectedTrustId = null"
    />
</template>

<script setup lang="ts">
import { Menu, MenuButton, MenuItem, MenuItems } from "@headlessui/vue";
import useSWRV from "swrv";
import { computed, nextTick, ref, watch } from "vue";
import { useRouter } from "vue-router";

import AiButton from "@/components/AiButton/AiButton.vue";
import AiCard from "@/components/AiCard/AiCard.vue";
import AiLoader from "@/components/AiLoader/AiLoader.vue";
import { useFLStatus, useHubVersion, useTrustStatuses } from "@/composables/useTrustPolls";
import FLNetsCard from "@/partials/connection/FLNetsCard.vue";
import TrustDetailDrawer from "@/partials/connection/TrustDetailDrawer.vue";
import AddTrustModal from "@/partials/trusts/AddTrustModal.vue";
import { ICreatedTrust } from "@/services/admin-trusts-service";
import { AutoUpgradeBlocker,
    AutoUpgradeState,
    getAutoUpgradeFleet,
    IAutoUpgrade,
    IAutoUpgradeFleetRow,
    ITrustResponse } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";
import { deriveTrust,
    deriveTrustState,
    flClientLabel,
    heartbeatText,
    IDerivedTrust,
    jobLines,
    PILL_CLASSES,
    SERVICE_DOT_CLASSES,
    STATE_LABELS,
    TrustState } from "@/utils/connection-health";

const authStore = useAuthStore();
const isAdmin = computed(() => authStore.hasPermissions(["CanAccessAdminPanel"]));
const router = useRouter();

const showAddTrustModal = ref(false);

type ViewMode = "list" | "radial";
const viewMode = ref<ViewMode>("list");
const hoverTrustId = ref<string | null>(null);

const { data: trusts } = useTrustStatuses();
// The FL nets card's poll (same key): each trust's fl-client per net, as that net's FL server sees it, which
// deriveTrust turns into its dots and, when one is down, a Degraded state (FLIP#2182).
const { data: flNets } = useFLStatus();
// What the header shows and what the drawer flags trust versions against.
const hubVersion = useHubVersion();

// The fleet's upgrade state (one admin-only call, not one per row). A Trust Admin has no fleet to see —
// the API refuses them — so ask only when the page is showing the fleet column to an admin, and treat
// an empty answer as "no column data" rather than an error worth a toast.
const { data: upgradeFleet } = useSWRV<IAutoUpgradeFleetRow[]>(
    "auto-upgrade-fleet",
    () => (isAdmin.value ? getAutoUpgradeFleet() : Promise.resolve([])),
    {
        dedupingInterval: 15_000,
        shouldRetryOnError: false,
        refreshInterval: 60_000
    }
);

const upgradeById = computed<Record<string, IAutoUpgrade>>(() => {
    const byId: Record<string, IAutoUpgrade> = {};
    for (const row of upgradeFleet.value ?? []) {
        byId[row.trust_id] = row.view;
    }

    return byId;
});

const upgradeFor = (trustId: string): IAutoUpgrade | null => upgradeById.value[trustId] ?? null;

const UPGRADE_LABELS: Record<AutoUpgradeState, string> = {
    UP_TO_DATE: "Up to date",
    NO_TARGET: "No release",
    UNKNOWN: "Unknown",
    PENDING: "Pending",
    IN_PROGRESS: "Upgrading",
    SUCCEEDED: "Upgraded",
    FAILED: "Failed"
};

// Whole literals so the JIT emits them: a failed upgrade is the one an admin has to act on.
const UPGRADE_CLASSES: Record<AutoUpgradeState, string> = {
    UP_TO_DATE: "bg-gray-100 text-gray-600 dark:bg-dark-surface dark:text-gray-300",
    NO_TARGET: "bg-gray-100 text-gray-600 dark:bg-dark-surface dark:text-gray-300",
    UNKNOWN: "bg-gray-100 text-gray-600 dark:bg-dark-surface dark:text-gray-300",
    PENDING: "bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300",
    IN_PROGRESS: "bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300",
    SUCCEEDED: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300",
    FAILED: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300"
};

// PENDING only says "behind the hub's release". With the switch off nothing will move the trust (every Compose
// trust after every release), so that case gets its own label: the agent will do it vs a person has to.
const isManual = (view: IAutoUpgrade): boolean => view.state === "PENDING" && !view.enabled;
const MANUAL_CLASSES = "bg-gray-100 text-amber-700 dark:bg-dark-surface dark:text-amber-300";
const upgradeLabel = (view: IAutoUpgrade): string => (isManual(view) ? "Behind (manual)" : UPGRADE_LABELS[view.state]);
const upgradeClass = (view: IAutoUpgrade): string => (isManual(view) ? MANUAL_CLASSES : UPGRADE_CLASSES[view.state]);

const BLOCKER_SHORT: Record<AutoUpgradeBlocker, string> = {
    JOBS_RUNNING: "a training job is running",
    OUTSIDE_WINDOW: "outside the maintenance window",
    SITE_UNHEALTHY: "the site is not healthy",
    AGENT_OFFLINE: "the agent has not checked in"
};

// What the pill cannot say in two words: which release, what holds it back, and for a failure, what went wrong.
const upgradeTitle = (view: IAutoUpgrade): string => {
    if (view.state === "PENDING") {
        if (!view.enabled) {
            const behind = view.targetRelease ? `Behind the hub's ${view.targetRelease}` : "Behind the hub's release";

            return `${behind}; automatic upgrades are off, so it is upgraded by hand`;
        }
        const waiting = view.targetRelease ? `Waiting to move to ${view.targetRelease}` : "Waiting to move";
        const blockers = (view.blockers ?? []).map(b => BLOCKER_SHORT[b] ?? b);

        return blockers.length ? `${waiting}: ${blockers.join("; ")}` : waiting;
    }
    if (view.state === "FAILED") {
        return view.lastAttempt?.detail
            ? `Failed to move to ${view.lastAttempt.release}: ${view.lastAttempt.detail}`
            : `Failed to move to ${view.lastAttempt?.release ?? view.targetRelease ?? "the next release"}`;
    }
    if (view.state === "NO_TARGET") {
        return "The hub runs a development build, not a release, so there is nothing to upgrade to";
    }
    if (view.state === "UNKNOWN") {
        return "This Trust reports no release (a development build), so the hub cannot tell whether it is behind";
    }
    if (view.state === "IN_PROGRESS") {
        return view.targetRelease ? `Upgrading to ${view.targetRelease}` : "Upgrading";
    }

    return view.currentRelease ? `On ${view.currentRelease}` : "";
};

// Labels + pill classes are shared with the drawer via connection-health.ts.
const stateLabel = (s: TrustState): string => STATE_LABELS[s];
const pillClass = (s: TrustState): string => PILL_CLASSES[s];

const DOT_CLASSES: Record<TrustState, string> = {
    online: "bg-emerald-600",
    degraded: "bg-amber-500",
    offline: "bg-red-500"
};
const dotClass = (s: TrustState): string => DOT_CLASSES[s];


// Left row-accent strip (design 1b): amber for degraded, red for offline,
// transparent when online so the row reads calm.
const ACCENT_CLASSES: Record<TrustState, string> = {
    online: "bg-transparent",
    degraded: "bg-amber-500",
    offline: "bg-red-500"
};

const STATE_RANK: Record<TrustState, number> = {
    offline: 0,
    degraded: 1,
    online: 2
};

// Derived rows come from connection-health so the drawer can consume the same
// objects; see IDerivedTrust there for why one derivation per refresh matters.
type IRenderedTrust = IDerivedTrust;

type SortKey = "severity" | "name" | "region" | "heartbeat" | "projects";
type SortDir = "asc" | "desc";

interface IColumn {
    key?: SortKey;
    label: string;
    align?: "left" | "right";
    // Tailwind width class applied to the <th>: w-px shrinks a column to its content,
    // and Trust's w-full takes the rest (its cell truncates via max-w-0).
    width?: string;
}

// Header config drives both the rendered <th>s and the per-column sort handler.
// Keys correspond to entries in `SORT_COMPARATORS`; columns without a key
// (Services dots, Upgrade, Jobs, drawer chevron) render as inert headers.
const BASE_COLUMNS: IColumn[] = [
    {
        key: "severity",
        label: "Status",
        width: "w-px"
    },
    {
        key: "name",
        label: "Trust",
        width: "w-full"
    },
    {
        key: "region",
        label: "Region",
        width: "w-px"
    },
    {
        key: "projects",
        label: "Projects",
        align: "right",
        width: "w-px"
    },
    {
        key: "heartbeat",
        label: "Heartbeat",
        width: "w-px"
    },
    {
        label: "Services",
        width: "w-px"
    },
    {
        // Only an admin's fleet call fills this in, so like Jobs it is shown to admins only; a Trust Admin
        // sees the same status for their own trust on My Trust.
        label: "Upgrade",
        width: "w-px"
    },
    {
        label: "Jobs",
        width: "w-px"
    },
    {
        label: "",
        width: "w-px"
    }
];

// The Jobs counts span every project, so the hub sends them to hub admins only (FLIP#1739).
// The fleet's upgrade state likewise comes from an admin-only call.
const ADMIN_ONLY_COLUMNS = ["Jobs", "Upgrade"];
// The project counts span every project too: the hub sends them only to a caller who can manage
// projects, and null to anyone else, so the Projects column, sort and labels show only when they came.
const showProjectCounts = computed(() => (trusts.value ?? []).some(t => t.project_count != null));
// The trust kit is downloaded from My Trust's settings panel, not from here (FLIP#2182).
const visibleColumns = computed(() => BASE_COLUMNS.filter(
    col => (isAdmin.value || !ADMIN_ONLY_COLUMNS.includes(col.label))
        && (showProjectCounts.value || col.key !== "projects")
));

// Severity-first is the default (design 1b): failing trusts surface on load;
// admins can re-sort via the column headers when triaging.
const sortKey = ref<SortKey>("severity");
const sortDir = ref<SortDir>("asc");

const jobCount = (t: ITrustResponse): number => (t.jobs_in_progress ?? 0) + (t.jobs_queued ?? 0);

// Heartbeat age in seconds; null heartbeat = oldest (Infinity).
const heartbeatAge = (t: ITrustResponse): number =>
    t.last_heartbeat ? (Date.now() - new Date(t.last_heartbeat).getTime()) / 1000 : Infinity;

const SORT_COMPARATORS: Record<SortKey, (a: IRenderedTrust, b: IRenderedTrust) => number> = {
    severity: (a, b) => STATE_RANK[a._state] - STATE_RANK[b._state] || a.name.localeCompare(b.name),
    name: (a, b) => a.name.localeCompare(b.name),
    region: (a, b) => (a.region ?? "").localeCompare(b.region ?? "") || a.name.localeCompare(b.name),
    heartbeat: (a, b) => heartbeatAge(a) - heartbeatAge(b) || a.name.localeCompare(b.name),
    projects: (a, b) => (a.project_count ?? 0) - (b.project_count ?? 0) || a.name.localeCompare(b.name)
};

// Mobile sort menu (design 3a): the stacked rows have no column headers, so the
// five sortable keys move into a Sort button. Same state and comparators.
const MOBILE_SORT_OPTIONS: { key: SortKey; label: string }[] = [
    {
        key: "severity",
        label: "Severity"
    },
    {
        key: "name",
        label: "Name"
    },
    {
        key: "region",
        label: "Region"
    },
    {
        key: "heartbeat",
        label: "Heartbeat"
    },
    {
        key: "projects",
        label: "Projects"
    }
];

const mobileSortOptions = computed(() => MOBILE_SORT_OPTIONS.filter(
    o => showProjectCounts.value || o.key !== "projects"
));

const activeSortLabel = computed(
    () => MOBILE_SORT_OPTIONS.find(o => o.key === sortKey.value)?.label ?? "Severity"
);

// First click on a new column sorts ascending; subsequent clicks toggle direction.
const toggleSort = (key: SortKey) => {
    if (sortKey.value === key) {
        sortDir.value = sortDir.value === "asc" ? "desc" : "asc";
    }
    else {
        sortKey.value = key;
        sortDir.value = "asc";
    }
};

// Pre-compute per-row state + derived services once per data refresh so the
// template doesn't re-derive them on every paint (deriveTrustState itself walks
// the service registry, so memoising here saves it running per cell).
const sortedTrusts = computed<IRenderedTrust[]>(() => {
    if (!trusts.value) return [];
    const arr: IRenderedTrust[] = trusts.value.map(t => deriveTrust(t, undefined, flNets.value));
    const cmp = SORT_COMPARATORS[sortKey.value];
    arr.sort(sortDir.value === "asc" ? cmp : (a, b) => cmp(b, a));

    return arr;
});

// Which trust's detail drawer is open (null = closed). The computed resolves
// against the live SWRV list, so drawer content re-renders on every poll and
// the drawer closes itself if the trust disappears from the roster.
const selectedTrustId = ref<string | null>(null);
const selectedTrust = computed<IRenderedTrust | null>(
    () => sortedTrusts.value.find(t => t.id === selectedTrustId.value) ?? null
);
// The drawer closes when its trust leaves the polled list (`show` is `!!selectedTrust`);
// clear the id too, so a row that returns to the list can't silently re-open it.
watch(selectedTrust, t => {
    if (t === null) selectedTrustId.value = null;
});

const openDrawer = (id: string): void => {
    selectedTrustId.value = id;
};

// Summary filter tiles — one per connection state (models-page idiom). `dot`/`ring`
// are whole literal Tailwind classes so the JIT compiler emits them.
interface ITile {
    key: TrustState;
    label: string;
    dot: string;
    ring: string;
    // The phone count line's ink when a trust is in this state; set only on states worth a link.
    text?: string;
}

const TILES: ITile[] = [
    {
        key: "online",
        label: "Online",
        dot: "bg-emerald-600",
        ring: "border-emerald-600 ring-emerald-600/40"
    },
    {
        key: "degraded",
        label: "Degraded",
        dot: "bg-amber-500",
        ring: "border-amber-500 ring-amber-500/40",
        text: "text-amber-700 dark:text-amber-300"
    },
    {
        key: "offline",
        label: "Offline",
        dot: "bg-red-500",
        ring: "border-red-500 ring-red-500/40",
        text: "text-red-700 dark:text-red-400"
    }
];

const activeTile = ref<TrustState | null>(null);

// Toggle a tile: clicking the active tile clears the filter, otherwise filters to its state.
const toggleTile = (key: TrustState): void => {
    activeTile.value = activeTile.value === key ? null : key;
};

// The list card, so a count on the phone line can take the user to the first trust in its state.
const trustList = ref<InstanceType<typeof AiCard> | null>(null);

const isCountLink = (tile: ITile): boolean => !!tile.text && stateCounts.value[tile.key] > 0;

const focusFirstTrust = async (state: TrustState): Promise<void> => {
    viewMode.value = "list";
    activeTile.value = null;
    await nextTick();
    const card = trustList.value?.$el as HTMLElement | undefined;
    const rows = [...(card?.querySelectorAll<HTMLElement>(`[data-trust-state="${state}"]`) ?? [])];
    // The phone and desktop lists are both in the DOM; focusing the visible row scrolls it into view.
    (rows.find(row => row.offsetParent !== null) ?? rows[0])?.focus();
};

// Counted off the already-derived rows, not re-derived: a second derivation takes
// its own Date.now(), so a tile could read "Online 2" while a row shows Degraded —
// and clicking that tile would then list fewer trusts than its own count claims.
const stateCounts = computed<Record<TrustState, number>>(() => {
    const counts: Record<TrustState, number> = {
        online: 0,
        degraded: 0,
        offline: 0
    };
    for (const t of sortedTrusts.value) counts[t._state]++;

    return counts;
});

// The table renders the sorted list narrowed to the active tile's state (all when no filter).
const displayedTrusts = computed<IRenderedTrust[]>(() =>
    activeTile.value ? sortedTrusts.value.filter(t => t._state === activeTile.value) : sortedTrusts.value
);

const subtitle = computed(() => {
    if (!trusts.value) return "Loading…";
    const incidentCount = sortedTrusts.value.filter(t => t._state !== "online").length;
    if (incidentCount === 0) return "All trusts reporting healthy.";

    return `${incidentCount} ${incidentCount === 1 ? "incident needs" : "incidents need"} attention.`;
});

// SVG hex colors mirror DOT_CLASSES — Tailwind class names don't translate to
// `stroke=`/`fill=` attributes, so we duplicate the palette here for the radial.
const DOT_HEX: Record<TrustState, string> = {
    online: "#059669",
    degraded: "#f59e0b",
    offline: "#ef4444"
};

const SPOKE_WIDTH: Record<TrustState, number> = {
    online: 1.8,
    degraded: 1.1,
    offline: 1.5
};

// Where an offline spoke's break starts and ends, as a percentage of the spoke.
const OFFLINE_BREAK = [45, 55] as const;
const OFFLINE_DASH = `${OFFLINE_BREAK[0]} ${OFFLINE_BREAK[1] - OFFLINE_BREAK[0]} ${100 - OFFLINE_BREAK[1]}`;

// Spokes in dark mode: a lighter shade at a higher opacity so each reads on the
// near-black card. CSS beats the SVG stroke attributes, so these apply in dark only.
const SPOKE_DARK: Record<TrustState, string> = {
    online: "dark:stroke-emerald-400 dark:[stroke-opacity:0.7]",
    degraded: "dark:stroke-amber-400 dark:[stroke-opacity:0.5]",
    offline: "dark:stroke-red-400 dark:[stroke-opacity:0.7]"
};

const radial = {
    cx: 380,
    cy: 380,
    R: 260
};

interface IRadialNode {
    id: string;
    name: string;
    code: string | null;
    region: string | null;
    last_heartbeat: string | null;
    project_count?: number | null;
    state: TrustState;
    x: number;
    y: number;
    labelX: number;
    labelY: number;
    anchor: "start" | "end" | "middle";
    r: number;
    shortLabel: string;
}

// The pulse band is one spoke long and slides from a spoke's length behind the hub
// to a spoke's length past the trust: along hub->trust the gradient's start moves
// -1 -> 1 and its end 0 -> 2, as the old bounding-box gradient did along x.
function pulseSweep(node: { x: number; y: number }) {
    const at = (from: number, to: number, t: number) => from + (to - from) * t;
    const sweep = (from: number, to: number, t0: number, t1: number) => `${at(from, to, t0)};${at(from, to, t1)}`;

    return [
        {
            attr: "x1",
            values: sweep(radial.cx, node.x, -1, 1)
        },
        {
            attr: "y1",
            values: sweep(radial.cy, node.y, -1, 1)
        },
        {
            attr: "x2",
            values: sweep(radial.cx, node.x, 0, 2)
        },
        {
            attr: "y2",
            values: sweep(radial.cy, node.y, 0, 2)
        }
    ];
}

// Pre-compute spoke endpoints + label positions so the template stays declarative.
// Node radius scales mildly with project count (capped at 6) to mirror the design.
const radialNodes = computed<IRadialNode[]>(() => {
    const arr = trusts.value ?? [];
    if (!arr.length) return [];
    const count = arr.length;

    return arr.map((t, i) => {
        const angle = (i / count) * Math.PI * 2 - Math.PI / 2;
        const x = radial.cx + Math.cos(angle) * radial.R;
        const y = radial.cy + Math.sin(angle) * radial.R;
        const labelX = radial.cx + Math.cos(angle) * (radial.R + 34);
        const anchor: "start" | "end" | "middle" =
            Math.cos(angle) > 0.1 ? "start" : Math.cos(angle) < -0.1 ? "end" : "middle";
        // The project-count line hangs below the name, so a label centred above its
        // dot is lifted by one line to clear it as far as a label below the hub does.
        const lift = showProjectCounts.value && anchor === "middle" && Math.sin(angle) < 0 ? 12 : 0;
        const labelY = radial.cy + Math.sin(angle) * (radial.R + 34) - lift;
        const r = 9 + Math.min(t.project_count ?? 0, 6) * 1.2;

        return {
            id: t.id,
            name: t.name,
            code: t.code,
            region: t.region,
            last_heartbeat: t.last_heartbeat,
            project_count: t.project_count,
            state: deriveTrustState(t, undefined, flNets.value),
            x,
            y,
            labelX,
            labelY,
            anchor,
            r,
            shortLabel: t.code || t.name
        };
    });
});

const onlineCount = computed(() => radialNodes.value.filter(n => n.state === "online").length);

const incidents = computed<IRenderedTrust[]>(() =>
    sortedTrusts.value.filter(t => t._state === "offline" || t._state === "degraded")
);

const hoveredTrust = computed<IRenderedTrust | null>(
    () => sortedTrusts.value.find(t => t.id === hoverTrustId.value) ?? null
);

// The new trust's first kit is downloaded from My Trust's settings panel (FLIP#2182), so take the admin there.
const onTrustCreated = async (newTrust: ICreatedTrust) => {
    showAddTrustModal.value = false;
    await router.push({
        path: "/my-trust",
        query: {
            trust: newTrust.id,
            settings: "1"
        }
    });
};
</script>
