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
import { describe, expect, it } from "vitest";
import { nextTick } from "vue";

import RoleSelect from "../RoleSelect.vue";

const ROLES = [
    {
        id: "r-admin",
        rolename: "Admin",
        roledescription: "A role for administrators."
    },
    {
        id: "r-trust-admin",
        rolename: "Trust Admin",
        roledescription: "Researcher access, plus approving or declining projects for one trust."
    }
];

const stubs = {
    RoleBadge: {
        props: ["roleName"],
        template: "<span data-test='role-badge'>{{ roleName }}</span>"
    }
};

const mountSelect = (modelValue?: string) =>
    mount(RoleSelect, {
        props: {
            roles: ROLES,
            modelValue
        },
        global: { stubs },
        attachTo: document.body
    });

describe("RoleSelect", () => {
    it("shows the selected role's badge on the closed button", () => {
        const wrapper = mountSelect("r-admin");

        expect(wrapper.find("[data-test='role-select-btn'] [data-test='role-badge']").text()).toBe("Admin");
        expect(wrapper.find("[data-test='role-option-admin']").exists()).toBe(false);
        wrapper.unmount();
    });

    it("asks for a role when none is selected", () => {
        const wrapper = mountSelect();

        expect(wrapper.find("[data-test='role-select-btn']").text()).toBe("Choose a role");
        wrapper.unmount();
    });

    it("lists every role with its description, and emits the picked role's id", async () => {
        const wrapper = mountSelect("r-admin");
        await wrapper.find("[data-test='role-select-btn']").trigger("click");
        await nextTick();

        const option = wrapper.find("[data-test='role-option-trust-admin']");
        expect(option.text()).toContain("Trust Admin");
        expect(option.text()).toContain("approving or declining projects for one trust");
        expect(wrapper.find("[data-test='role-option-admin']").exists()).toBe(true);

        await option.trigger("click");

        expect(wrapper.emitted("update:modelValue")).toEqual([["r-trust-admin"]]);
        wrapper.unmount();
    });
});
