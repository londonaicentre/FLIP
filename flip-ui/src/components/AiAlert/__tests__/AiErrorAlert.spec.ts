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
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, test } from "vitest";

import { useErrorStore } from "@/store/error";

import AiErrorAlert from "../AiErrorAlert.vue";

describe("AiErrorAlert", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    const mountAlert = (props = {}) => mount(AiErrorAlert, { props });

    test("shows a generic message by default and the given text when passed", () => {
        expect(mountAlert().text()).toContain("Something went wrong, please try again later.");
        expect(mountAlert({ text: "The hub is unreachable" }).text()).toContain("The hub is unreachable");
    });

    test("Close clears the error", async () => {
        const errorStore = useErrorStore();
        errorStore.setError();

        await mountAlert().find("button").trigger("click");

        expect(errorStore.hasError).toBe(false);
    });
});
