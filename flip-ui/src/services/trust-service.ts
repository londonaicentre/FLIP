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

import { _http } from "./api";

// Wire vocabulary for one probed service inside a trust's health snapshot.
// Array and union derive from one literal so the runtime guard in
// connection-health.ts can never drift from the type.
export const SERVICE_STATUSES = ["healthy", "degraded", "down", "unknown"] as const;
export type ServiceStatus = (typeof SERVICE_STATUSES)[number];

// One service entry of the per-trust health snapshot (mirrors the backend
// ServiceHealthEntry): probed status plus optional version and probe latency.
export interface IServiceHealth {
    status: ServiceStatus;
    version: string | null;
    response_ms: number | null;
    // How the trust runs an FL job, on the fl-client entry only: "process" or "pods" (FLIP#1739).
    job_mode?: string | null;
}

// Trust list item with connection status — benign metadata only (no secrets),
// served by the authenticated (non-admin) GET /trust endpoint. Mirrors the
// backend ITrustStatus schema. The trust pickers only read id/name/code; the
// Connection Status page additionally uses region / last_heartbeat /
// project_count / services. `services` + `services_updated_at` are optional so
// older fixtures and the MirageJS mocks keep compiling: absent means the trust
// never reported a snapshot (pre-collector trust-api build).
export interface ITrustResponse {
    id: string;
    name: string;
    code: string | null;
    region: string | null;
    last_heartbeat: string | null;
    // Projects staged on the trust. They span every project, so only a caller who can manage projects gets
    // them: null for others.
    project_count?: number | null;
    // FL jobs this trust takes part in that are waiting or running (FLIP#1739). Hub admins only: null for others.
    jobs_queued?: number | null;
    jobs_in_progress?: number | null;
    services?: Record<string, IServiceHealth> | null;
    services_updated_at?: string | null;
}

// Bootstrap / picker list. Errors are intentionally swallowed → []: a trust-list
// failure is not actionable for the user (the surrounding forms already handle
// "no trusts available" by disabling submit), and throwing would bubble up to a
// generic SWRV error overlay with no recovery path.
export async function getTrusts(): Promise<ITrustResponse[]> {
    return getTrustStatuses().catch(() => []);
}

/** A trust's latest cohort-query answer for a project, as its Trust Admin sees it (FLIP#1258). */
export interface ITrustCohortCount {
    recordCount: number | null;
    // True when the trust withheld a below-threshold count.
    suppressed: boolean;
    error: string | null;
}

/** A project staged at a trust with the trust's decision on it — one row of the My Trust page (FLIP#1258). */
export interface ITrustDecision {
    projectId: string;
    projectName: string;
    description: string;
    ownerName: string | null;
    projectStatus: "UNSTAGED" | "STAGED" | "APPROVED";
    hasImaging: boolean;
    stagedAt: string | null;
    query: string | null;
    // null when the trust never answered the latest cohort query.
    cohort: ITrustCohortCount | null;
    status: "PENDING" | "APPROVED" | "DECLINED";
    decidedByName: string | null;
    decidedAt: string | null;
    decidedAs: "HUB" | "SITE" | null;
    // Whether the caller may decide it: the trust's own admin, or a hub admin when the trust has none (FLIP#2177).
    canDecide: boolean;
}

export async function getTrustDecisions(trustId: string): Promise<ITrustDecision[]> {
    const response = await _http.get<ITrustDecision[]>(`/trust/${trustId}/decisions`);

    return Array.isArray(response.data) ? response.data : [];
}

/** Where a trust's kit stands: whether its keys exist yet, and the last download from the UI (FLIP#1852). */
export interface ITrustKitStatus {
    // False until the first download, which mints the trust's keys (a "full" kit).
    keys_issued: boolean;
    fl_backend: "nvflare" | "flower";
    fl_kit_slot: string | null;
    download_count: number;
    // `by` is the downloader's profile name, when they have one.
    last_download: { at: string; kind: "full" | "update"; by: string | null } | null;
    update_available: boolean;
}

/** An encrypted kit file with the one-time passphrase that opens it. The hub keeps neither. */
export interface ITrustKitDownload {
    file_name: string;
    kind: "full" | "update";
    passphrase: string;
    content_base64: string;
}

export async function getTrustKitStatus(trustId: string): Promise<ITrustKitStatus> {
    const response = await _http.get<ITrustKitStatus>(`/trust/${trustId}/kit`);

    return response.data;
}

export async function downloadTrustKit(trustId: string): Promise<ITrustKitDownload> {
    const response = await _http.post<ITrustKitDownload>(`/trust/${trustId}/kit`);

    return response.data;
}

// Replaces the trust's keys: the kit installed at the site stops working. The hub checks the typed code again.
export async function rotateTrustKit(trustId: string, confirmCode: string): Promise<ITrustKitDownload> {
    const response = await _http.post<ITrustKitDownload>(`/trust/${trustId}/kit/rotate`, { confirm_code: confirmCode });

    return response.data;
}

/** One FL enrolment request of a trust: the key its node made and asked the hub to accept (FLIP#1851). */
export interface IFlEnrolment {
    id: string;
    status: "PENDING" | "APPROVED" | "REJECTED";
    fl_backend: "nvflare" | "flower";
    fl_name: string;
    // "SHA256:…" of the public key, the same on the trust host and here. Null on a pending request unless the
    // viewer is the trust's own admin: a hub admin approves by typing what the trust's operator reads out.
    fingerprint: string | null;
    requested_at: string;
    decided_at: string | null;
    // The approver's email; null on an approved request means the hub renewed it without anyone.
    decided_by: string | null;
    // NVFLARE certificates expire; a Flower key does not.
    expires_at: string | null;
}

/** The enrolment a trust's FL client runs on, and a request waiting for a hub admin. */
export interface ITrustFlEnrolment {
    current: IFlEnrolment | null;
    pending: IFlEnrolment | null;
}

export async function getTrustFlEnrolment(trustId: string): Promise<ITrustFlEnrolment> {
    const response = await _http.get<ITrustFlEnrolment>(`/trust/${trustId}/fl-enrolment`);

    return response.data;
}

// The hub compares the fingerprint with the request: it is what the admin heard from the trust's operator.
export async function approveTrustFlEnrolment(
    trustId: string,
    enrolmentId: string,
    fingerprint: string
): Promise<void> {
    await _http.post(`/trust/${trustId}/fl-enrolment/${enrolmentId}/approve`, { fingerprint });
}

export async function rejectTrustFlEnrolment(trustId: string, enrolmentId: string): Promise<void> {
    await _http.post(`/trust/${trustId}/fl-enrolment/${enrolmentId}/reject`);
}

export async function revokeTrustFlEnrolment(trustId: string): Promise<void> {
    await _http.delete(`/trust/${trustId}/fl-enrolment`);
}

// Connection-status view over the same GET /trust endpoint. Readable by any
// authenticated user (Researcher / Viewer / Admin). Errors are intentionally
// NOT swallowed: a rejection lets SWRV keep the page's loader rather than
// rendering a misleading empty federation. Creating a trust stays admin-only
// (see createAdminTrust in admin-trusts-service).
export async function getTrustStatuses(): Promise<ITrustResponse[]> {
    const response = await _http.get<ITrustResponse[]>("/trust");

    return Array.isArray(response.data) ? response.data : [];
}

export interface IHubHealth {
    status: string;
    // The build the hub runs — the CI-baked image tag (v<X.Y.Z> or sha-<short7>), or the
    // pyproject version for a hub built before FLIP#1204. Absent on older hubs.
    version?: string;
}

// The hub's own unauthenticated /health. Connection Status shows its `version` beside
// the per-trust versions: a site upgrades to the release its hub runs (FLIP#1204).
export async function getHubHealth(): Promise<IHubHealth> {
    const response = await _http.get<IHubHealth>("/health");

    return response.data;
}

// An immutable image tag as the CI publishes them. Only these are comparable across
// hub and trusts: a pyproject number (0.6.0) is shared by different builds, and
// XNAT reports its own upstream version.
const IMAGE_TAG = /^(v\d+\.\d+\.\d+([-.][0-9A-Za-z.-]+)?|sha-[0-9a-f]{7})$/;

export const isImageTag = (value: string | null | undefined): value is string =>
    typeof value === "string" && IMAGE_TAG.test(value);

/** Where a trust's automatic upgrade stands (FLIP trust auto-upgrade). */
export type AutoUpgradeState =
    | "UP_TO_DATE"
    // Nothing to compare: the hub names no release (it runs a sha- build), or the trust reports none.
    | "NO_TARGET"
    | "UNKNOWN"
    | "PENDING"
    | "IN_PROGRESS"
    | "SUCCEEDED"
    | "FAILED";

/** Why a pending upgrade has not started yet; empty when nothing holds it back. */
export type AutoUpgradeBlocker =
    | "JOBS_RUNNING"
    | "OUTSIDE_WINDOW"
    | "SITE_UNHEALTHY"
    | "AGENT_OFFLINE";

/** The auto-upgrade policy and status of one trust, as its Trust Admin sees it. */
export interface IAutoUpgrade {
    enabled: boolean;
    // The release the hub runs, i.e. what the trust upgrades to; null until the hub reports one.
    targetRelease: string | null;
    // The release the trust's FL client reports; null when the trust has not reported one.
    currentRelease: string | null;
    // "HH:MM" in `timezone`; both null means any time of day.
    windowStart: string | null;
    windowEnd: string | null;
    timezone: string | null;
    state: AutoUpgradeState;
    blockers: AutoUpgradeBlocker[];
    // The agent's own words for the current blocker, when it sent any: the code says a check
    // failed, this says which one. Null when there is no blocker or the agent sent no detail.
    blockerDetail: string | null;
    // Set from the moment a newer release is waiting.
    pendingSince: string | null;
    lastAttempt: {
        state: "SUCCEEDED" | "FAILED";
        release: string;
        at: string;
        // A captured log tail on failure; an operator clears the failure in the portal before a retry.
        detail: string | null;
    } | null;
    // Who last changed the settings or cleared a failure: the trust's own admin (SITE) or hub support (HUB), FLIP#2177.
    lastChange: {
        by: string;
        at: string;
        actedAs: "HUB" | "SITE";
    } | null;
}

/** The part of the policy a Trust Admin edits. */
export interface IAutoUpgradeSettings {
    enabled: boolean;
    windowStart: string | null;
    windowEnd: string | null;
    timezone: string | null;
}

export async function getAutoUpgrade(trustId: string): Promise<IAutoUpgrade> {
    const response = await _http.get<IAutoUpgrade>(`/trust/${trustId}/auto-upgrade`);

    return response.data;
}

export async function updateAutoUpgrade(trustId: string, settings: IAutoUpgradeSettings): Promise<IAutoUpgrade> {
    const response = await _http.put<IAutoUpgrade>(`/trust/${trustId}/auto-upgrade`, settings);

    return response.data;
}

/** Release a FAILED attempt so the agent may try that release again, once an operator has checked the Trust. */
/**
 * One row of the Connection page's upgrade column: every trust's state in one call.
 *
 * Admins only — a Trust Admin reads their own trust through `getAutoUpgrade`. The view is the same
 * object My Trust renders, so the column and the card cannot disagree about what a state means.
 */
export interface IAutoUpgradeFleetRow {
    trust_id: string;
    name: string;
    code: string | null;
    view: IAutoUpgrade;
}

export async function getAutoUpgradeFleet(): Promise<IAutoUpgradeFleetRow[]> {
    const response = await _http.get<IAutoUpgradeFleetRow[]>("/trusts/auto-upgrade");

    return response.data;
}

export async function clearAutoUpgradeFailure(trustId: string): Promise<IAutoUpgrade> {
    const response = await _http.post<IAutoUpgrade>(`/trust/${trustId}/auto-upgrade/clear-failure`);

    return response.data;
}
