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

import { getInitials } from "@/utils/helpers";

/**
 * Role colour-coding for the admin user-management screens.
 *
 * Roles arrive from the API as names (`Admin`, `Researcher`, `Viewer`, `Trust Admin`),
 * so tones are keyed by role name rather than by id. `gold`, the brand yellow, is
 * Trust Admin's alone (FLIP#1258).
 */

/** Role tones from the design handoff, plus the brand gold for Trust Admin. */
export type RoleToneName = "magenta" | "steel" | "gray" | "gold";

/** A single role tone: foreground (text + dot), background tint and avatar ring. */
export interface RoleTone {
    fg: string;
    bg: string;
    ring: string;
}

/** Hex ramps for every role tone. */
export const ROLE_TONES: Record<RoleToneName, RoleTone> = {
    magenta: {
        fg: "#9F1751",
        bg: "#FCE7F1",
        ring: "#F5C5DA"
    },
    steel: {
        fg: "#34557A",
        bg: "#E7EEF6",
        ring: "#C5D6E8"
    },
    gray: {
        fg: "#4B5563",
        bg: "#F3F4F6",
        ring: "#E5E7EB"
    },
    // Brand yellow (AI Centre palette): soft gold fill, the gold ramp's dark text for contrast, bright gold ring.
    gold: {
        fg: "#523D05",
        bg: "#FFD987",
        ring: "#F4BE1D"
    }
};

/** The tone of each of the hub's roles (lower-cased keys). */
const NAMED_ROLE_TONES = new Map<string, RoleToneName>([
    ["admin", "magenta"],
    ["researcher", "steel"],
    ["viewer", "gray"],
    ["trust admin", "gold"]
]);

/** Honorifics dropped before deriving a person's initials. */
const HONORIFICS = new Set([
    "dr", "prof", "professor", "mr", "mrs", "ms", "mx", "miss", "sir", "dame"
]);

/**
 * Resolve a role name to its tone name.
 *
 * Args:
 *     roleName (string | null | undefined): The role's display name.
 *
 * Returns:
 *     RoleToneName: The role's tone, or gray for any other name.
 */
export function roleToneName(roleName: string | null | undefined): RoleToneName {
    const key = (roleName ?? "").trim().toLowerCase();

    return NAMED_ROLE_TONES.get(key) ?? "gray";
}

/**
 * Resolve a role name to its tone (fg/bg/ring hex values).
 *
 * Args:
 *     roleName (string | null | undefined): The role's display name.
 *
 * Returns:
 *     RoleTone: The tone object for the resolved tone name.
 */
export function roleTone(roleName: string | null | undefined): RoleTone {
    return ROLE_TONES[roleToneName(roleName)];
}

/**
 * Derive up-to-two-character initials for a user's avatar.
 *
 * Honorifics are stripped from the name first ("Dr Amara Okonkwo" -> "AO"). When
 * no usable name is present the email's local part is used instead, split on its
 * separators ("tomas.ribeiro@nhs.uk" -> "TR").
 *
 * Args:
 *     name (string | null | undefined): The user's full name.
 *     email (string | null | undefined): The user's email, used as a fallback.
 *
 * Returns:
 *     str: The initials, or "?" when neither input yields anything usable.
 */
export function userInitials(name: string | null | undefined, email: string | null | undefined): string {
    const meaningfulName = (name ?? "")
        .split(/\s+/)
        .filter((word) => word && !HONORIFICS.has(word.replace(/\./g, "").toLowerCase()))
        .join(" ");
    if (meaningfulName) {
        const initials = getInitials(meaningfulName);
        if (initials) {
            return initials;
        }
    }

    // Email local parts follow `first-initial.lastname` patterns where the first
    // segment is often a single letter, so derive initials per-segment rather
    // than via getInitials (which discards one-letter words).
    const emailSegments = (email ?? "").split("@")[0].split(/[._+-]+/).filter(Boolean);
    if (emailSegments.length >= 2) {
        return (emailSegments[0][0] + emailSegments[emailSegments.length - 1][0]).toUpperCase();
    }
    if (emailSegments.length === 1) {
        return emailSegments[0].slice(0, 2).toUpperCase();
    }

    return "?";
}
