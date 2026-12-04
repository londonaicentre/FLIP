/*
 * Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *     http://www.apache.org/licenses/LICENSE-2.0
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */




import useSWRV from "swrv";
import { computed, ComputedRef } from "vue";

import { IAIHeaderProps } from "@/components/AiHeader/AiHeader.vue";
import { usePermissions } from "@/composables/usePermissions";
import { getTrustDecisions } from "@/services/trust-service";
import { useAuthStore } from "@/store/auth";

export default function useNavigation(props: IAIHeaderProps): ComputedRef {
    const authStore = useAuthStore();
    const { canSupportTrusts } = usePermissions();

    // A Trust Admin's count of projects awaiting their decision (FLIP#1258). A null key fetches nothing, so
    // nobody else pays for it; the My Trust page shares the key, so the two stay in step.
    const { data: trustDecisions } = useSWRV(
        () => (authStore.trustAdminOf ? `/trust/${authStore.trustAdminOf.id}/decisions` : null),
        () => getTrustDecisions(authStore.trustAdminOf!.id),
        {
            dedupingInterval: 5_000,
            shouldRetryOnError: false,
            refreshInterval: 60_000
        }
    );
    const pendingCount = computed(() => (trustDecisions.value ?? []).filter(d => d.status === "PENDING").length);

    return computed(() => [
        {
            name: "Projects",
            href: "/projects",
            current: props.currentPage.startsWith("/project"),
            canAccess: true
        },
        {
            name: "Models",
            href: "/models",
            // startsWith, not equality: the page keeps its project scope in the query
            // (/models?project=<id>), which would otherwise light no nav item at all.
            current: props.currentPage.startsWith("/models"),
            canAccess: true
        },
        {
            name: "Connection Status",
            href: "/connectionstatus",
            current: props.currentPage === "/connectionstatus",
            canAccess: true
        },
        {
            name: "My Trust",
            href: "/my-trust",
            current: props.currentPage === "/my-trust",
            // A Trust Admin's own trust, or any trust for hub support (FLIP#2177).
            canAccess: !!authStore.trustAdminOf || canSupportTrusts.value,
            badge: pendingCount.value
        },
        {
            name: "Admin",
            href: "/admin",
            current: props.currentPage.startsWith("/admin"),
            canAccess: authStore.hasPermissions(["CanAccessAdminPanel"])
        }
    ].filter(item => item.canAccess));
}
