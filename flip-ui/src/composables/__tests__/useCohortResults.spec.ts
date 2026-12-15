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

import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { useCohortResults } from "../useCohortResults";

const project = ref<Record<string, unknown> | undefined>(undefined);
let key: () => string = () => "";

vi.mock("@/store/project", () => ({ useProjectStore: () => ({ get project() { return project.value; } }) }));
vi.mock("@/services/cohort-query-service", () => ({ getOMOPResults: vi.fn() }));
vi.mock("swrv", () => ({
    default: (keyFn: () => string) => {
        key = keyFn;

        return { data: ref(null) };
    }
}));

describe("useCohortResults", () => {
    beforeEach(() => {
        project.value = undefined;
    });

    it("fetches nothing until the project has a query", () => {
        project.value = { status: "UNSTAGED" };
        useCohortResults();

        expect(key()).toBe("");
    });

    it("requests the query's results by its id", () => {
        project.value = {
            status: "UNSTAGED",
            query: { id: "q-1" }
        };
        useCohortResults();

        expect(key()).toBe("/cohort/q-1");
    });

    it("keeps a crafted query id to one path segment", () => {
        project.value = {
            status: "UNSTAGED",
            query: { id: "../projects?x=1" }
        };
        useCohortResults();

        expect(key()).toBe("/cohort/..%2Fprojects%3Fx%3D1");
    });

    it("refuses a query id that would resolve to the parent path", () => {
        project.value = {
            status: "UNSTAGED",
            query: { id: ".." }
        };
        useCohortResults();

        expect(() => key()).toThrow(/not a path segment/);
    });
});
