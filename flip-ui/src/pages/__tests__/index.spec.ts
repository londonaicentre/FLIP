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

import generatedRoutes from "virtual:generated-pages";
import { describe, expect, test } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

describe("Index Page", () => {
    test("redirects / to Projects", async () => {
        // The routes vite-plugin-pages builds from src/pages, the index page's <route> block included.
        const router = createRouter({
            history: createMemoryHistory(),
            routes: generatedRoutes
        });

        await router.push("/");

        expect(router.currentRoute.value.name).toBe("Projects");
        expect(router.currentRoute.value.redirectedFrom?.path).toBe("/");
    });
});
