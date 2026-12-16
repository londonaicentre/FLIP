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




import { ProjectStatus } from "@/services/project-service";
import { IRole } from "@/services/role-service";
import { Snackbar } from "@/utils/snackbar";

import { _http, IPaginatedResponse } from "./api";
import { apiPath } from "./api-path";

/** The trust a Trust Admin administers (FLIP#1258). */
export interface ITrustAdminOf {
    id: string;
    code?: string | null;
    name: string;
}

interface IUserPermissions {
    permissions: string[];
    trustAdminOf?: ITrustAdminOf | null;
}

export interface IUser {
    id: string;
    email: string;
    name: string;
    organisation: string;
    roles: IRole[];
    // Set for a Trust Admin, whose one role is shown with this trust.
    trustAdminOf?: ITrustAdminOf | null;
    isDisabled: boolean;
}

/** A project a user owns or is a member of, as `GET /users/{id}/projects` returns it. */
export interface IUserProject {
    id: string;
    name: string;
    status: ProjectStatus;
    isOwner: boolean;
    // Approved with imaging: the trusts hold an XNAT project that leaving the hub project does not touch.
    hasTrustImaging: boolean;
}

export interface IRegisterUserDto {
    email: string,
    name: string,
    organisation: string,
    roles: string[],
    // The trust a Trust Admin administers; sent only with the Trust Admin role.
    trustId?: string
}

export interface IUserDisabledStateDto {
    disabled: boolean
}

export interface IUserProfileDto {
    name: string,
    organisation: string
}

export interface IProjectUser {
    id: string;
    email: string;
    name: string;
    organisation: string;
    isDisabled: boolean;
}

/**
 * A project member as `GET /users/lookup` and `GET /projects/{id}` return it.
 *
 * Deliberately narrower than IProjectUser: the hub withholds `name` and `organisation` from
 * everyone who lacks CAN_MANAGE_USERS, so project members never carry them (FLIP#907, FLIP#996).
 */
export interface IProjectUserLookup {
    id: string;
    email: string;
    isDisabled: boolean;
}

export interface IAccessRequest {
    email: string;
    fullName: string;
    reasonForAccess: string;
}

export type AccessRequestStatus = "PENDING" | "ENROLLED" | "DISMISSED";

export interface IAccessRequestRecord {
    id: string;
    email: string;
    fullName: string;
    reasonForAccess: string;
    status: AccessRequestStatus;
    emailNotified: boolean;
    handledByUserId: string | null;
    createdAt: string;
    updatedAt: string;
}

export async function getUserPermissions(id: string): Promise<IUserPermissions> {
    try {
        const response = await _http.get<IUserPermissions>(apiPath`/users/${id}/permissions`);

        return response.data;
    } catch (e) {
        // Authorization is fail-closed (`hasPermissions` returns false on
        // an empty list), but a silent return would leave the user with
        // a half-broken UI and no diagnostic. 401 is already handled by
        // the response interceptor (sign-out + "Not Authorised"
        // snackbar), so a second snackbar here would just duplicate.
        // Surface only on 5xx / network / parse errors — exactly the
        // cases the user needs to know about.
        // Status and message only: the AxiosError itself carries the
        // request's Authorization header.
        const status = (e as { response?: { status?: number } }).response?.status;
        if (status !== 401) {
            console.error("Failed to fetch user permissions:", {
                status,
                message: (e as Error).message
            });
            Snackbar.error({
                title: "Couldn't load your permissions",
                text: "Some features may be unavailable. Please reload the page."
            });
        }

        return { permissions: [] };
    }
}

export async function getUsers(url: string): Promise<IPaginatedResponse<IUser>> {
    const response = await _http.get<IPaginatedResponse<IUser>>(url);

    return response.data;
}

export async function updateUserRoles(
    userId: string,
    roleIds: string[],
    trustId: string | null = null
): Promise<string[]> {
    const response = await _http.post<string[]>(apiPath`/users/${userId}/roles`, {
        roles: roleIds,
        trustId
    });

    return response.data;
}

export async function registerUser(user: IRegisterUserDto): Promise<IRegisterUserDto> {
    const response = await _http.post<IRegisterUserDto>("/users", user);

    return response.data;
}

export async function updateUserDisabledState(userId: string, state: IUserDisabledStateDto):
Promise<IUserDisabledStateDto> {
    const response = await _http.put<IUserDisabledStateDto>(apiPath`/users/${userId}`, state);

    return response.data;
}

// Only for a disabled user who owns no live project and holds no Trust Admin grant; the hub refuses otherwise (409).
export async function deleteUser(userId: string): Promise<void> {
    await _http.delete(apiPath`/users/${userId}`);
}

export async function updateUserProfile(userId: string, profile: IUserProfileDto): Promise<IUserProfileDto> {
    const response = await _http.put<IUserProfileDto>(apiPath`/users/${userId}`, profile);

    return response.data;
}

export async function getCurrentUser(): Promise<IProjectUser> {
    const response = await _http.get<IProjectUser>("/users/me");

    return response.data;
}

export async function lookupProjectUser(email: string): Promise<IProjectUserLookup> {
    const response = await _http.get<IProjectUserLookup>(apiPath`/users/lookup?email=${email}`);

    return response.data;
}

export async function getUserProjects(url: string): Promise<IUserProject[]> {
    const response = await _http.get<IUserProject[]>(url);

    return response.data;
}

// Works at any project status; the hub refuses (409) to remove a project's owner.
export async function removeUserFromProject(userId: string, projectId: string): Promise<void> {
    await _http.delete(apiPath`/users/${userId}/projects/${projectId}`);
}

export async function resetUserMfa(userId: string): Promise<void> {
    await _http.post(apiPath`/users/${userId}/mfa/reset`);
}

export async function resetUserPassword(userId: string): Promise<void> {
    await _http.post(apiPath`/users/${userId}/password/reset`);
}

export async function getMfaStatus(): Promise<{ enabled: boolean; required: boolean }> {
    const response = await _http.get<{ enabled: boolean; required: boolean }>("/users/me/mfa/status");

    return response.data;
}

export async function submitAccessRequest(requestBody: IAccessRequest): Promise<void> {
    await _http.post<string>("/users/access", requestBody, { headers: { Authorization: "" } });
}

export async function getAccessRequests(url: string): Promise<IPaginatedResponse<IAccessRequestRecord>> {
    const response = await _http.get<IPaginatedResponse<IAccessRequestRecord>>(url);

    return response.data;
}

export async function updateAccessRequestStatus(
    id: string,
    status: AccessRequestStatus
): Promise<IAccessRequestRecord> {
    const response = await _http.patch<IAccessRequestRecord>(apiPath`/users/access/${id}`, { status });

    return response.data;
}
