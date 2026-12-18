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




import { defineStore } from "pinia";

import type { ICreatedTrust } from "@/services/admin-trusts-service";
import type { ITrustResponse } from "@/services/trust-service";

type TrustState = {
    trusts: ITrustResponse[];
    createdTrusts: ITrustResponse[];
};

const toTrustResponse = (trust: ICreatedTrust): ITrustResponse => ({
    id: trust.id,
    name: trust.name,
    code: trust.code,
    region: trust.region ?? null,
    last_heartbeat: null,
    project_count: 0,
    services: {},
    services_updated_at: null
});

export const useTrustStore = defineStore("trust", {
    state: (): TrustState => {
        return {
            trusts: [],
            createdTrusts: []
        };
    },
    actions: {
        setTrusts(trusts: ITrustResponse[]) {
            const polledIds = new Set(trusts.map(t => t.id));
            this.createdTrusts = this.createdTrusts.filter(t => !polledIds.has(t.id));
            this.trusts = [
                ...trusts,
                ...this.createdTrusts
            ];
        },
        addCreatedTrust(trust: ICreatedTrust) {
            const entry = toTrustResponse(trust);
            this.createdTrusts = [
                ...this.createdTrusts.filter(t => t.id !== entry.id),
                entry
            ];
            if (!this.trusts.some(t => t.id === entry.id)) {
                this.trusts = [
                    ...this.trusts,
                    entry
                ];
            }
        }
    }
});
