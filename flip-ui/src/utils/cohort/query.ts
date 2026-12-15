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




import type { IProjectQuery } from "@/services/project-service";

/*
 * There is deliberately no client-side SQL denylist here. A keyword regex
 * refuses legitimate SQL (the standard `SUBSTRING()` function, for one) while
 * stopping nothing an attacker would do, and any client-side re-implementation
 * of the trust's validation would drift from it.
 *
 * The layering: this form validates only that a query was entered; the
 * hub runs a parser-based validity pre-check and answers synchronously before
 * fanning the query out, so malformed SQL fails fast; and the trust's
 * data-access-api is the authority that decides what may actually run. See
 * `trust/data-access-api/README.md#cohort-query-validation`.
 */

/**
 * Restrict a list of trusts to those that participated in a cohort query.
 *
 * Returns the input unchanged when `queriedTrustIds` is undefined — that
 * signals the project (and therefore the trust set) hasn't loaded yet.
 * An empty array is a meaningful "no participants" answer and filters
 * everything out. Internally uses a Set for O(1) membership.
 */
export const filterByQueriedTrustIds = <T extends { id: string }>(
    trusts: T[],
    queriedTrustIds: string[] | undefined
): T[] => {
    if (queriedTrustIds === undefined) return trusts;
    const set = new Set(queriedTrustIds);

    return trusts.filter((t) => set.has(t.id));
};

/**
 * The element id of the project page's Project Staging card. The cohort query page links to
 * `/project/<id>#project-staging`, and the project page outlines the card when it sees this hash.
 */
export const PROJECT_STAGING_ANCHOR = "project-staging";

/**
 * The trusts a project can be staged with: those whose cohort query response gave a usable cohort.
 *
 * That is `respondedTrustIds − erroredTrustIds − emptyTrustIds`, the set the hub's stage guard accepts.
 * A trust that joined after the query, has not answered yet, could not run it, errored or returned no
 * records (a genuine zero or a privacy-suppressed count, #519) is left out. A trust still running never
 * holds the others back: it is simply not in the set until it answers.
 *
 * Returns undefined when there is no query, so callers can tell "no query yet" from "no trust ready".
 */
export const stageableTrustIds = (
    query: Pick<IProjectQuery, "respondedTrustIds" | "erroredTrustIds" | "emptyTrustIds"> | null | undefined
): string[] | undefined => {
    if (!query) return undefined;
    const excluded = new Set([...(query.erroredTrustIds ?? []), ...(query.emptyTrustIds ?? [])]);

    return (query.respondedTrustIds ?? []).filter((id) => !excluded.has(id));
};
