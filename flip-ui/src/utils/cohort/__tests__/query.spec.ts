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




import { filterByQueriedTrustIds, stageableTrustIds } from "@/utils/cohort/query";

describe("Query", () => {
    describe("filterByQueriedTrustIds", () => {
        const trusts = [{ id: "a" }, { id: "b" }, { id: "c" }];

        it("returns input unchanged when ids are undefined (project still loading)", () => {
            expect(filterByQueriedTrustIds(trusts, undefined)).toEqual(trusts);
        });

        it("filters to the queried subset", () => {
            expect(filterByQueriedTrustIds(trusts, ["a", "c"])).toEqual([{ id: "a" }, { id: "c" }]);
        });

        it("filters everything out when the queried list is empty", () => {
            expect(filterByQueriedTrustIds(trusts, [])).toEqual([]);
        });
    });

    describe("stageableTrustIds", () => {
        it("is undefined when there is no query", () => {
            expect(stageableTrustIds(undefined)).toBeUndefined();
            expect(stageableTrustIds(null)).toBeUndefined();
        });

        it("keeps responded trusts and drops errored and empty ones", () => {
            expect(stageableTrustIds({
                respondedTrustIds: ["a", "b", "c"],
                erroredTrustIds: ["b"],
                emptyTrustIds: ["c"]
            })).toEqual(["a"]);
        });

        it("does not wait for a trust that has not answered", () => {
            // "b" was queried but is still running: it is simply not in respondedTrustIds.
            expect(stageableTrustIds({
                respondedTrustIds: ["a"],
                erroredTrustIds: [],
                emptyTrustIds: []
            })).toEqual(["a"]);
        });

        it("treats missing id lists as empty", () => {
            const partial = {} as Parameters<typeof stageableTrustIds>[0];
            expect(stageableTrustIds(partial)).toEqual([]);
            expect(stageableTrustIds({ respondedTrustIds: ["a"] } as Parameters<typeof stageableTrustIds>[0])).toEqual(["a"]);
        });

        it("is empty, not undefined, when the query has no usable response yet", () => {
            expect(stageableTrustIds({
                respondedTrustIds: [],
                erroredTrustIds: [],
                emptyTrustIds: []
            })).toEqual([]);
        });
    });
});
