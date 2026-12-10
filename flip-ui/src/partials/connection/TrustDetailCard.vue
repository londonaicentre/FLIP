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

<!-- One trust's identity, health banner and per-service status (FLIP#901), the side panel Connection Status and My
     Trust both open (FLIP#1258, FLIP#2182). The trust kit lives on My Trust's settings panel. The host supplies the title element (the drawer's DialogTitle) and
     any header actions (the drawer's close button) through slots. -->
<template>
    <div data-test="trust-detail-card" class="flex flex-col min-h-0">
        <!-- Header -->
        <div class="px-[22px] pt-[22px] pb-[18px] border-b border-gray-200 dark:border-dark-border">
            <div class="flex items-start justify-between gap-3">
                <div class="min-w-0">
                    <p class="text-xs text-gray-500 dark:text-gray-300">
                        Trust detail
                    </p>
                    <slot name="title" :trust-name="trust.name">
                        <h2 class="font-semibold text-[19px] mt-1 text-gray-900 dark:text-gray-100 truncate">
                            {{ trust.name }}
                        </h2>
                    </slot>
                    <p class="text-note text-gray-600 dark:text-gray-300 mt-0.5 truncate">
                        {{ codeAndRegion }}
                    </p>
                </div>
                <slot name="actions" />
            </div>
            <div class="flex items-center gap-3 mt-[14px]">
                <span
                    class="inline-block px-2 py-0.5 rounded text-xs font-medium"
                    :class="PILL_CLASSES[state]"
                >
                    {{ STATE_LABELS[state] }}
                </span>
                <span
                    data-test="drawer-heartbeat"
                    class="text-xs tabular-nums"
                    :class="state === 'offline'
                        ? 'text-red-600 dark:text-red-400'
                        : 'text-gray-600 dark:text-gray-300'"
                >
                    heartbeat {{ heartbeatText(trust.last_heartbeat) }}
                </span>
            </div>
        </div>

        <!-- Issue banner -->
        <div v-if="state !== 'online'" class="px-[14px] pt-[14px]">
            <div
                data-test="drawer-banner"
                class="flex items-start gap-2 rounded-lg border px-3 py-2.5 text-note font-semibold"
                :class="state === 'offline'
                    ? 'bg-red-500/[0.08] border-red-500/25 text-red-800 dark:text-red-300'
                    : 'bg-amber-500/10 border-amber-500/30 text-amber-800 dark:text-amber-300'"
            >
                <span aria-hidden="true">⚠</span>
                <span>{{ bannerText }}</span>
            </div>
        </div>

        <!-- Service list -->
        <div class="flex-1 overflow-y-auto px-[22px] pb-[22px] pt-2">
            <p class="text-xs text-gray-500 dark:text-gray-300 pt-4 pb-1">
                Services · {{ services.length + (flClient ? flRows.length : 0) }}
            </p>
            <div
                v-for="svc in services"
                :key="svc.key"
                data-test="container-row"
                :data-service="svc.key"
                class="flex items-start gap-3 py-[13px] border-t border-gray-200 dark:border-dark-border"
            >
                <component
                    :is="SERVICE_ICONS[svc.key]"
                    class="w-[22px] h-[22px] mt-0.5 shrink-0"
                    :class="ICON_TINT[svc.status]"
                />
                <div class="flex-1 min-w-0">
                    <div class="flex items-center justify-between gap-2">
                        <span class="font-mono text-note font-semibold text-gray-900 dark:text-gray-100 truncate">
                            {{ svc.label }}
                        </span>
                        <span
                            data-test="container-chip"
                            class="shrink-0 px-2 py-0.5 rounded-full text-xs font-bold whitespace-nowrap"
                            :class="CHIP_CLASSES[svc.status]"
                        >
                            {{ CHIP_LABELS[svc.status] }}
                        </span>
                    </div>
                    <p class="text-note text-gray-600 dark:text-gray-300 mt-0.5">
                        {{ svc.role }}
                    </p>
                    <p data-test="container-meta" class="font-mono text-xs text-gray-500 dark:text-gray-300 mt-1.5">
                        <span>{{ svc.version ?? "—" }}</span>
                        <span
                            v-if="expectedVersion(svc)"
                            data-test="version-drift"
                            class="ml-1.5 px-1.5 py-0.5 rounded-full text-xs font-bold whitespace-nowrap bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
                            :title="driftTitle(svc)"
                        >{{ driftLabel(svc) }}</span>
                        <span class="mx-2 text-gray-300 dark:text-gray-600">·</span>
                        <span
                            class="font-semibold"
                            :class="svc.status === 'degraded' ? 'text-amber-700 dark:text-amber-400' : ''"
                        >{{ svc.response_ms !== null ? `${svc.response_ms} ms` : "—" }}</span>
                    </p>
                </div>
            </div>
            <!-- One row per net the trust's FL client is on (flClientRows). The heartbeat carries the client's tag
                 and job mode; its health is what each net's FL server sees, since the client has no health
                 endpoint trust-api could probe. -->
            <template v-if="flClient">
                <div
                    v-for="row in flRows"
                    :key="row.net ?? 'fl-client'"
                    data-test="container-row"
                    :data-service="row.net ? `fl-client-${row.net}` : 'fl-client'"
                    class="flex items-start gap-3 py-[13px] border-t border-gray-200 dark:border-dark-border"
                >
                    <IconHub class="w-[22px] h-[22px] mt-0.5 shrink-0" :class="ICON_TINT[row.status]" />
                    <div class="flex-1 min-w-0">
                        <div class="flex items-center justify-between gap-2">
                            <span
                                data-test="fl-client-label"
                                class="font-mono text-note font-semibold text-gray-900 dark:text-gray-100 truncate"
                            >
                                {{ flClientLabel(row) }}
                            </span>
                            <span
                                data-test="container-chip"
                                class="shrink-0 px-2 py-0.5 rounded-full text-xs font-bold whitespace-nowrap"
                                :class="CHIP_CLASSES[row.status]"
                            >
                                {{ CHIP_LABELS[row.status] }}
                            </span>
                        </div>
                        <p data-test="fl-client-role" class="text-note text-gray-600 dark:text-gray-300 mt-0.5">
                            {{ [row.backend ?? "Federated learning client", jobMode].filter(Boolean).join(" · ") }}
                        </p>
                        <p data-test="container-meta" class="font-mono text-xs text-gray-500 dark:text-gray-300 mt-1.5">
                            <span data-test="fl-client-version">{{ flClient.version ?? "—" }}</span>
                        </p>
                    </div>
                </div>
            </template>
        </div>
    </div>
</template>

<script setup lang="ts">
import { computed, type FunctionalComponent } from "vue";

import { isImageTag, ServiceStatus } from "@/services/trust-service";
import { flClientLabel,
    heartbeatText,
    IDerivedService,
    IDerivedTrust,
    jobModeLabel,
    PILL_CLASSES,
    ServiceKey,
    STATE_LABELS } from "@/utils/connection-health";
// MDI, not Phosphor: XNAT needs mdi:radiology-box-outline, the one medical-imaging
// glyph across the sets in use (Phosphor has no radiology icon, and ph:images reads
// as a generic photo gallery). MDI ships no duotone style, so the whole row uses
// MDI's outline variants rather than mixing one flat icon into a duotone lineup.
import IconCube from "~icons/mdi/cube-outline";
import IconDatabase from "~icons/mdi/database-outline";
import IconHub from "~icons/mdi/hub-outline";
import IconLayers from "~icons/mdi/layers-outline";
import IconPowerPlug from "~icons/mdi/power-plug-outline";
import IconRadiology from "~icons/mdi/radiology-box-outline";
import IconServerNetwork from "~icons/mdi/server-network-outline";

// The host passes a row whose health it derived once for this refresh, so the card and whatever else the host
// renders from the same row cannot land on opposite sides of a threshold.
const props = defineProps<{
    trust: IDerivedTrust;
    // The release the hub runs (FLIP#1204); null until known or on a hub built before it reported one. Only
    // FLIP-built containers are compared against it, and only when both sides carry an image tag — see driftsFromHub.
    hubVersion?: string | null;
    // The XNAT the hub's release ships (FLIP#2481); null until known or on a hub that does not report one.
    hubXnatVersion?: string | null;
}>();

// The version the hub expects of a container that runs another, else null (no chip). A FLIP-built container is
// compared against the hub's build, and only when both are image tags: a pyproject number (0.3.0) is shared by
// different builds. XNAT reports its upstream version (1.10.3), so it is compared against the XNAT the hub's
// release ships. OMOP/DICOM carry no version and are never flagged.
const expectedVersion = (svc: IDerivedService): string | null => {
    if (svc.key === "xnat") {
        return props.hubXnatVersion && svc.version && svc.version !== props.hubXnatVersion
            ? props.hubXnatVersion
            : null;
    }

    return isImageTag(props.hubVersion) && isImageTag(svc.version) && svc.version !== props.hubVersion
        ? props.hubVersion
        : null;
};

// The hub runs no XNAT, so that pill names what the release expects rather than "hub".
const driftLabel = (svc: IDerivedService): string =>
    svc.key === "xnat" ? `≠ expected ${props.hubXnatVersion}` : `≠ hub ${props.hubVersion}`;

const driftTitle = (svc: IDerivedService): string =>
    svc.key === "xnat"
        ? `This XNAT runs ${svc.version}; ${props.hubVersion ? `release ${props.hubVersion}` : "the hub's release"} ships XNAT ${props.hubXnatVersion}. `
            + "Move the site with: make upgrade-onprem-trust KIT=<CODE> (a kit that pins XNAT_TAG stays on its pin)"
        : `This container runs ${svc.version}; the hub runs ${props.hubVersion}. `
            + "Move the site with: make upgrade-onprem-trust KIT=<CODE>";

const CHIP_LABELS: Record<ServiceStatus, string> = {
    healthy: "Healthy",
    degraded: "Degraded",
    down: "Down",
    unknown: "No data"
};
const CHIP_CLASSES: Record<ServiceStatus, string> = {
    healthy: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-100",
    degraded: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200",
    down: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-200",
    unknown: "bg-gray-100 text-gray-600 dark:bg-gray-800/60 dark:text-gray-300"
};
const ICON_TINT: Record<ServiceStatus, string> = {
    healthy: "text-emerald-600",
    degraded: "text-amber-500",
    down: "text-red-500",
    unknown: "text-gray-400 dark:text-gray-300"
};

// MDI outline glyph per registry key (design handoff icon table). Keyed by
// ServiceKey so adding a registry service without an icon fails to compile.
const SERVICE_ICONS: Record<ServiceKey, FunctionalComponent> = {
    "trust-api": IconPowerPlug,
    "data-access-api": IconLayers,
    "imaging-api": IconCube,
    omop: IconDatabase,
    xnat: IconRadiology,
    dicom: IconServerNetwork
};

const codeAndRegion = computed(() =>
    [props.trust.code, props.trust.region].filter(Boolean).join(" · "));

const services = computed(() => props.trust._services ?? []);
const state = computed(() => props.trust._state ?? "offline");

const bannerText = computed(() => {
    if (state.value === "offline") {
        return "Core trust-api is unreachable — no data can be collected from this Trust.";
    }
    // Failing services, down fl-clients included (deriveTrust).
    const affected = props.trust._failing?.length ?? 0;

    return `${affected} ${affected === 1 ? "service" : "services"} affecting the Trust.`;
});

// The heartbeat's fl-client entry (FLIP#1739); absent until the trust reports one. Its rows, one per net, come
// with the host's derivation, so the panel and the row it opened from agree (FLIP#2182).
const flClient = computed(() => props.trust.services?.["fl-client"] ?? null);
const flRows = computed(() => props.trust._flClients ?? []);
const jobMode = computed(() => jobModeLabel(flClient.value?.job_mode));
</script>
