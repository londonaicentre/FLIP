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
    <!-- One column at the viewport's height: the layouts fill what the demo banner leaves. -->
    <div class="flex flex-col h-screen supports-[height:100dvh]:h-dvh">
        <AiRouteProgress />
        <DemoBanner v-if="isDemoBuild" class="shrink-0" />
        <div class="relative flex-1 min-h-0">
            <router-view />
        </div>
        <AiSnackbar />
    </div>
</template>

<script lang="ts" setup>
import { useDark } from "@vueuse/core";
import useSWRV from "swrv";
import { computed, onMounted, watch } from "vue";

import AiRouteProgress from "@/components/AiRouteProgress/AiRouteProgress.vue";
import AiSnackbar from "@/components/AiSnackbar/AiSnackbar.vue";
import useThemeColorMeta from "@/composables/useThemeColorMeta";

import DemoBanner from "./demo/DemoBanner.vue";
import { getHealth, type IHealthResponse } from "./services/health-service";
import { getSiteDetails } from "./services/site-service";
import { getTrustStatuses, type ITrustResponse } from "./services/trust-service";
import { useAuthStore } from "./store/auth";
import { useHealthcheckStore } from "./store/healthcheck";
import { useSiteDetailsStore } from "./store/siteDetailsStore";
import { useTrustStore } from "./store/trusts";
import { replayPostSignOutNotice } from "./utils/session-teardown";

// The literal, not the cross-module `IS_DEMO` — same tree-shaking contract as
// src/main.ts. DemoBanner statically imports mocks/demo/capture-window.ts for
// the capture dates and project count, so a gate rolldown cannot fold keeps
// those demo constants in the public production bundle. Enforced by
// scripts/assert-no-demo-artefacts.mjs.
const isDemoBuild = import.meta.env.VITE_DEMO === "true";

const healthStore = useHealthcheckStore();
const trustStore = useTrustStore();
const detailsStore = useSiteDetailsStore();
const authStore = useAuthStore();
useThemeColorMeta(useDark());

// Ending a session discards the whole document (utils/session-teardown.ts), so any
// "you've been signed out" notice is queued in sessionStorage on the way out and
// shown here, once, by the fresh instance. Runs on every boot; a normal boot finds
// nothing and does nothing.
onMounted(replayPostSignOutNotice);

// All three endpoints need a session, so fetch nothing until there is a user: a null
// key fetches nothing, and swrv fetches once the key appears. Otherwise the signed-out
// login page logs a 401 per endpoint (FLIP#702).
const signedIn = computed(() => !!authStore.user);

// A failed poll keeps the last health status, so one error does not freeze Connection Status. It does not reject:
// swrv stops polling a key while its last fetch is in error, and the status would then stay stale until a reload.
const { data: health } = useSWRV<IHealthResponse[]>(
    () => (signedIn.value ? "/trust/health" : null),
    (url: string): Promise<IHealthResponse[]> => getHealth(url).catch((error: unknown) => {
        console.warn("Could not refresh trust health; keeping the last status", error);

        return health.value ?? [];
    }),
    {
        refreshInterval: 5_000,
        dedupingInterval: 5_000,
        shouldRetryOnError: true,
        revalidateOnFocus: false,
        errorRetryCount: 3
    });

// A failed poll keeps the last list, so one error does not empty the trust store. It does not reject: swrv stops
// polling a key while its last fetch is in error, and the list would then stay stale until a reload.
const { data: trusts } = useSWRV<ITrustResponse[]>(
    () => (signedIn.value ? "/trust" : null),
    (): Promise<ITrustResponse[]> => getTrustStatuses().catch((error: unknown) => {
        console.warn("Could not refresh the trust list; keeping the last one", error);

        return trusts.value ?? [];
    }),
    {
        refreshInterval: 5_000,
        dedupingInterval: 5_000,
        shouldRetryOnError: true,
        revalidateOnFocus: false,
        errorRetryCount: 3
    });

const { data: details } = useSWRV(
    () => (signedIn.value ? "/site/details" : null),
    getSiteDetails,
    {
        refreshInterval: 30_000,
        dedupingInterval: 5_000,
        shouldRetryOnError: true,
        revalidateOnFocus: false,
        errorRetryCount: 3
    });

watch(health, (health) => {
    if(health) {
        healthStore.setHealth(health);
    }
}, { immediate: true });

watch(trusts, (trusts) => {
    if (trusts) {
        trustStore.setTrusts(trusts);
    }
}, { immediate: true });

watch(details, (details) => {
    if (details) {
        detailsStore.setSiteDetails(details);
    }
}, { immediate: true });
</script>
