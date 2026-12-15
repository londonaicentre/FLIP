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

import { createTestingPinia } from "@pinia/testing";
import { shallowMount } from "@vue/test-utils";
import { describe, expect, test, vi } from "vitest";
import { AnySchema } from "yup";

import RegisterUserModal from "../RegisterUserModal.vue";

vi.mock("@/services/user-service", () => ({ registerUser: vi.fn() }));

const valid = {
    name: "Jane Doe",
    organisation: "GSTT",
    role: "role-1"
};

function schema(): AnySchema {
    const wrapper = shallowMount(RegisterUserModal, {
        props: { roles: [] },
        global: { plugins: [createTestingPinia({ createSpy: vi.fn })] }
    });

    return (wrapper.vm as unknown as { schema: AnySchema }).schema;
}

describe("register user form schema", () => {
    test("accepts a complete user", async () => {
        await expect(schema().validate({
            ...valid,
            email: "jane.doe@nhs.net"
        })).resolves.toBeTruthy();
    });

    // yup 1.x checks addresses with the browser's <input type="email"> rule.
    test("accepts an address with no dot in the domain", async () => {
        await expect(schema().validate({
            ...valid,
            email: "jane@localhost"
        })).resolves.toBeTruthy();
    });

    test.each(["josé@nhs.net", "\"jane\"@nhs.net", "not-an-email"])("rejects %j as badly formatted", async (email) => {
        await expect(schema().validate({
            ...valid,
            email
        })).rejects.toThrow("Please enter a valid email address");
    });

    test("rejects an empty address as missing", async () => {
        await expect(schema().validate({
            ...valid,
            email: ""
        })).rejects.toThrow("An email address is required");
    });
});
