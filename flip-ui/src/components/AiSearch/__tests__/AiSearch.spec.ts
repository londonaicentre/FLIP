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

import { mount } from "@vue/test-utils";
import { describe, expect, test } from "vitest";

import AiSearch from "../AiSearch.vue";

describe("Ai Search", () => {
    test("shows its model value, placeholder and data-test on the search input", () => {
        const input = mount(AiSearch, {
            props: {
                modelValue: "alice",
                placeholder: "Search users",
                dataTest: "user-search"
            }
        }).find("input[type=search]");

        expect((input.element as HTMLInputElement).value).toBe("alice");
        expect(input.attributes("placeholder")).toBe("Search users");
        expect(input.attributes("data-test")).toBe("user-search");
    });

    test("emits update:modelValue with what is typed", async () => {
        const comp = mount(AiSearch);

        await comp.find("input").setValue("bob");

        expect(comp.emitted("update:modelValue")).toEqual([["bob"]]);
    });
});
