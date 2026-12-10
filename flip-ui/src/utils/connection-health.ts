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

// Pure derivation of the Connection Status page's health model (issue #901).
// A trust's state is derived from its per-service health snapshot: trust-api
// down → Offline (nothing can be collected); any other service down or
// degraded → Degraded; else Online. The trust-api row itself derives from
// heartbeat age — the snapshot rides on the heartbeat, so a fresh heartbeat is
// the ground truth that trust-api is up. With no snapshot at all (pre-collector
// trust-api builds) every non-core service is "unknown", which never degrades —
// reproducing the page's original heartbeat-only behavior exactly.

import type { IFLStatus } from "@/services/fl-service";
import { IServiceHealth, ITrustResponse, SERVICE_STATUSES, ServiceStatus } from "@/services/trust-service";
import { apiTimestampMs, relativeAgeLabel } from "@/utils/helpers";

export type TrustState = "online" | "degraded" | "offline";

// Thresholds for the trust-api row's own status — the service vocabulary, not the
// trust state: newer than HEARTBEAT_FRESH_S is "healthy"; older than
// HEARTBEAT_DEGRADED_S (or absent) is "down", which stateFromServices turns into
// Offline; in between is "degraded". The trust-side poll interval defaults to 5s,
// so 30s/300s gives ~6×/60× the poll cadence.
export const HEARTBEAT_FRESH_S = 30;
export const HEARTBEAT_DEGRADED_S = 5 * 60;

// A snapshot at most this old (inclusive) counts as live data. The hub re-stamps
// services_updated_at on every snapshot-carrying heartbeat (~5s), so the stamp
// freezes only when the trust stops sending snapshots — the collector dropped its
// snapshot (failed, hung or dead), or heartbeats stopped — about 18 missed
// heartbeats of tolerance. A trust that never reported doesn't reach this path
// (the !t.services guard catches it first). Caveat: the poller runs tasks between
// heartbeats, so a long cohort query can delay them past this window on an
// otherwise healthy trust — see FLIP#920.
export const SERVICES_STALE_S = 90;

export interface IServiceDefinition {
    key: string;
    label: string;
    role: string;
}

// Display registry, in drawer/dots order, grouped by who an operator has to
// call about a failure: the four FLIP-supplied components first (trust-api,
// data-access-api, imaging-api, XNAT), then the two the host institution owns
// (its OMOP database and its PACS/DICOM node). In production OMOP and the
// DICOM node are the trust's own systems, so a red dot there is escalated
// somewhere quite different from a red dot on the platform's own containers.
// Keys are the heartbeat wire contract with trust-api's health collector;
// payload keys outside this registry are ignored.
export const SERVICE_REGISTRY = [
    {
        key: "trust-api",
        label: "trust-api",
        role: "Core API · heartbeat & auth"
    },
    {
        key: "data-access-api",
        label: "data-access-api",
        role: "OMOP cohort queries"
    },
    {
        key: "imaging-api",
        label: "imaging-api",
        role: "DICOM query / retrieve"
    },
    {
        key: "xnat",
        label: "XNAT",
        role: "Imaging archive"
    },
    {
        key: "omop",
        label: "OMOP",
        role: "Cohort database (OMOP CDM)"
    },
    {
        key: "dicom",
        label: "dicom-node",
        role: "PACS / DICOM connector"
    }
] as const satisfies readonly IServiceDefinition[];

// Registry-key union — typing consumer maps (e.g. the drawer's icon map) with it
// turns "added a service but forgot its icon" into a compile error.
export type ServiceKey = (typeof SERVICE_REGISTRY)[number]["key"];

export interface IDerivedService extends Omit<IServiceDefinition, "key"> {
    // Narrowed to the registry union: derived rows only ever come from
    // SERVICE_REGISTRY, so consumers can index icon/label maps without casts.
    key: ServiceKey;
    status: ServiceStatus;
    version: string | null;
    // What the trust's release ships, where the service versions itself upstream (XNAT); else null.
    expected_version: string | null;
    response_ms: number | null;
}

// The statuses that count as "failing", derived from the vocabulary rather than
// restated — so a future status can't be added to one definition and not another.
export type FailingStatus = Exclude<ServiceStatus, "healthy" | "unknown">;

export interface IFailingService {
    text: string;
    status: FailingStatus;
}

// A trust row with its health derived once. The page builds these per data refresh
// and passes them on (drawer, tiles, sort), so every surface reads the same
// derivation at the same instant — deriving again elsewhere would use a second
// Date.now() and could straddle a threshold, showing Online in the row and
// Degraded in the drawer at the same moment.
export interface IDerivedTrust extends ITrustResponse {
    _state: TrustState;
    _services: IDerivedService[];
    _failing: IFailingService[];
    // The fl-client on each of the hub's nets (flClientRows); empty until the trust reports an FL client.
    _flClients: IFLClientRow[];
}

// Trust-state display vocabulary, shared by the page's status pills and the
// drawer header (single home so the two can't drift — role-appearance.ts idiom).
export const STATE_LABELS: Record<TrustState, string> = {
    online: "Online",
    degraded: "Degraded",
    offline: "Offline"
};
export const PILL_CLASSES: Record<TrustState, string> = {
    online: "bg-emerald-100 text-emerald-900 dark:bg-emerald-900/40 dark:text-emerald-100",
    degraded: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200",
    offline: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-200"
};

// The trust-api service status, derived from heartbeat age (the snapshot rides
// on the heartbeat, so this is the one service the payload cannot vouch for).
export const trustApiStatus = (t: ITrustResponse, nowMs: number = Date.now()): ServiceStatus => {
    const beatMs = apiTimestampMs(t.last_heartbeat);
    if (beatMs === null) return "down";
    const ageS = (nowMs - beatMs) / 1000;
    if (ageS < HEARTBEAT_FRESH_S) return "healthy";
    if (ageS < HEARTBEAT_DEGRADED_S) return "degraded";

    return "down";
};

const snapshotIsFresh = (t: ITrustResponse, nowMs: number): boolean => {
    if (!t.services) return false;
    const stampMs = apiTimestampMs(t.services_updated_at);
    if (stampMs === null) return false;

    return (nowMs - stampMs) / 1000 <= SERVICES_STALE_S;
};

// Hub-side validation guarantees the vocabulary at write time; guard anyway so
// a newer backend can extend it without breaking older UIs mid-deploy.
const payloadStatus = (entry: IServiceHealth): ServiceStatus =>
    SERVICE_STATUSES.includes(entry.status) ? entry.status : "unknown";

// Registry-ordered per-service rows for the dots column and the drawer.
export const deriveServices = (t: ITrustResponse, nowMs: number = Date.now()): IDerivedService[] => {
    const fresh = snapshotIsFresh(t, nowMs);

    return SERVICE_REGISTRY.map(def => {
        if (def.key === "trust-api") {
            // Status from heartbeat age; version is static info, so the last
            // reported value stays useful even when the snapshot has gone stale.
            return {
                ...def,
                status: trustApiStatus(t, nowMs),
                version: t.services?.["trust-api"]?.version ?? null,
                expected_version: null,
                response_ms: null
            };
        }
        const entry = fresh ? t.services?.[def.key] : undefined;

        return {
            ...def,
            status: entry ? payloadStatus(entry) : "unknown",
            version: entry?.version ?? null,
            expected_version: entry?.expected_version ?? null,
            response_ms: entry?.response_ms ?? null
        };
    });
};

export const isFailing = (s: IDerivedService): s is IDerivedService & { status: FailingStatus } =>
    s.status === "down" || s.status === "degraded";

const trustApiDown = (services: IDerivedService[]): boolean =>
    services.find(s => s.key === "trust-api")?.status === "down";

// The design's pure state derivation over an already-derived row set: trust-api
// down → Offline; any service down/degraded → Degraded; else Online. "unknown"
// never degrades.
export const stateFromServices = (services: IDerivedService[]): TrustState => {
    if (trustApiDown(services)) return "offline";
    if (services.some(isFailing)) return "degraded";

    return "online";
};

// An fl-client a net's FL server does not see keeps the trust out of that net's jobs (FLIP#2182), so it degrades
// the trust like any failing service; trust-api down still makes it Offline.
const withFLClients = (state: TrustState, flClients: IFLClientRow[]): TrustState =>
    (state === "online" && flClients.some(r => r.status === "down") ? "degraded" : state);

export const deriveTrustState = (
    t: ITrustResponse,
    nowMs: number = Date.now(),
    flNets?: IFLStatus[] | null
): TrustState => withFLClients(stateFromServices(deriveServices(t, nowMs)), flClientRows(t, flNets));

// Caption parts for a non-online row ("XNAT down · OMOP degraded"), down first —
// except when trust-api is down, where the caption collapses to just that, since
// nothing else can be known about a trust that isn't reporting.
export const failingFromServices = (services: IDerivedService[]): IFailingService[] => {
    if (trustApiDown(services)) {
        return [
            {
                text: "trust-api down",
                status: "down"
            }
        ];
    }
    const failing = services.filter(isFailing);
    failing.sort((a, b) => (a.status === b.status ? 0 : a.status === "down" ? -1 : 1));

    return failing.map(s => ({
        text: `${s.label} ${s.status}`,
        status: s.status
    }));
};

// Derive every health-related field for one trust, in one pass at one instant. `flNets` is GET /fl/status, for the
// fl-client rows; without it they read unknown and change nothing.
export const deriveTrust = (
    t: ITrustResponse,
    nowMs: number = Date.now(),
    flNets?: IFLStatus[] | null
): IDerivedTrust => {
    const services = deriveServices(t, nowMs);
    const flClients = flClientRows(t, flNets);
    const failing = failingFromServices(services);
    const state = withFLClients(stateFromServices(services), flClients);

    return {
        ...t,
        _state: state,
        _services: services,
        // trust-api down collapses the caption to that alone; otherwise the down fl-clients join it.
        _failing: state === "offline"
            ? failing
            : [
                ...failing,
                ...flClients.filter(r => r.status === "down").map(r => ({
                    text: `${flClientLabel(r)} down`,
                    status: "down" as const
                }))
            ],
        _flClients: flClients
    };
};

// The Jobs column (FLIP#1739): a trust's in-progress and queued FL jobs, one line each, zeros left out.
export const jobLines = (t: ITrustResponse): string[] => [
    ...(t.jobs_in_progress ? [`${t.jobs_in_progress} in progress`] : []),
    ...(t.jobs_queued ? [`${t.jobs_queued} queued`] : [])
];

const JOB_MODE_LABELS = new Map([
    ["process", "jobs run in the client container"],
    ["pods", "a pod per job"]
]);

// How a trust runs an FL job, from its fl-client heartbeat entry. A mode this build does not know is shown as sent.
export const jobModeLabel = (mode: string | null | undefined): string | null =>
    mode ? JOB_MODE_LABELS.get(mode) ?? mode : null;

// Per-service dot colours: Connection Status's Services column and My Trust's node cell (whole literal Tailwind
// classes so the JIT compiler emits them). unknown = "no data", not a failure.
export const SERVICE_DOT_CLASSES: Record<ServiceStatus, string> = {
    healthy: "bg-emerald-600",
    degraded: "bg-amber-500",
    down: "bg-red-500",
    unknown: "bg-gray-400"
};

export const FL_BACKEND_LABELS: Record<NonNullable<IFLStatus["fl_backend"]>, string> = {
    nvflare: "NVIDIA FLARE",
    flower: "Flower"
};

/** One fl-client row: the trust's client on one of the hub's nets, or the client alone with no FL status (FLIP#2182). */
export interface IFLClientRow {
    // The net, e.g. "net-1"; null for the single row shown before the FL status is known.
    net: string | null;
    backend: string | null;
    status: ServiceStatus;
}

// The FL client has no health endpoint; each net's FL server reports the clients it sees (GET /fl/status, the data
// behind the FL nets card). Every trust is expected on every net: its one kit slot
// is provisioned on each, and the scheduler sends a job to whichever net is free with all the project's trusts. So
// each of the hub's nets gets a row: Healthy while its server sees the client, Down when it does not (a dead client,
// or none running there, either of which keeps the trust out of jobs on that net), and unknown when that net's
// server did not answer or its current run leaves the trust out. With no FL status at all, one row stands for the
// client, unknown.
export const flClientRows = (
    trust: Pick<ITrustResponse, "name" | "code" | "services">,
    nets: IFLStatus[] | null | undefined
): IFLClientRow[] => {
    // No row until the trust reports an FL client in its heartbeat.
    if (!trust.services?.["fl-client"]) return [];
    if (!nets?.length) {
        return [{
            net: null,
            backend: null,
            status: "unknown"
        }];
    }

    return nets.map(net => {
        const client = net.clients.find(c => (trust.code && c.code ? c.code === trust.code : c.name === trust.name));
        let status: ServiceStatus = "unknown";
        // A Flower run admits only its selected trusts: the rest read NOT_IN_RUN, which says nothing about the client.
        if (net.online !== false && client?.status !== "NOT_IN_RUN") status = client?.online ? "healthy" : "down";

        return {
            net: net.name,
            backend: net.fl_backend ? FL_BACKEND_LABELS[net.fl_backend] : null,
            status
        };
    });
};

// "fl-client (net-1)", or "fl-client" for the row shown before the FL status is known.
export const flClientLabel = (row: IFLClientRow): string => (row.net ? `fl-client (${row.net})` : "fl-client");

// "6s ago"-style heartbeat age; "never" when absent or unparseable.
export const heartbeatText = (iso: string | null, nowMs: number = Date.now()): string => {
    const beatMs = apiTimestampMs(iso);
    if (beatMs === null) return "never";

    return relativeAgeLabel((nowMs - beatMs) / 1000);
};
