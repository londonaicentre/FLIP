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

import { IUserProject } from "@/services/user-service";

import UserProjects from "../UserProjects.vue";

const project = (n: number, overrides: Partial<IUserProject> = {}): IUserProject => ({
    id: `p${n}`,
    name: `Project ${n}`,
    status: "APPROVED",
    isOwner: false,
    hasTrustImaging: false,
    ...overrides
});

const stubs = {
    // Overrides the global `router-link: true` so the link and its slot render.
    "router-link": {
        props: ["to"],
        template: "<a :href='to'><slot /></a>"
    },
    AiSkeleton: { template: "<div data-test='skeleton' />" },
    AiPagination: {
        name: "AiPagination",
        props: {
            totalPages: Number,
            currentPage: Number,
            slim: Boolean
        },
        emits: ["pageUpdate"],
        template: "<div data-test='pagination' />"
    }
};
const mountList = (props: { projects?: IUserProject[]; pageSize?: number; removable?: boolean }) =>
    mount(UserProjects, {
        props: {
            pageSize: 6,
            ...props
        },
        global: { stubs }
    });

const names = (wrapper: ReturnType<typeof mountList>) =>
    wrapper.findAll("[data-test='user-project']").map(row => row.find("a, span").text());

describe("UserProjects", () => {
    it("shows skeletons while the projects load", () => {
        const wrapper = mountList({});

        expect(wrapper.find("[data-test='user-projects-loading']").exists()).toBe(true);
        expect(wrapper.find("[data-test='user-projects-empty']").exists()).toBe(false);
    });

    it("says so when the user is in no project", () => {
        const wrapper = mountList({ projects: [] });

        expect(wrapper.find("[data-test='user-projects-empty']").text()).toBe("This user is not a member of any project.");
    });

    it("links each project, marks the owned ones and calls an unstaged project a draft", () => {
        const wrapper = mountList({
            projects: [
                project(1, { isOwner: true }),
                project(2, { status: "UNSTAGED" }),
                project(3, { status: "STAGED" })
            ]
        });

        const rows = wrapper.findAll("[data-test='user-project']");
        expect(rows.map(row => row.find("a").attributes("href"))).toEqual(["/project/p1", "/project/p2", "/project/p3"]);
        expect(rows.map(row => row.text().replace(/\s+/g, ""))).toEqual(["Project1OwnerApproved", "Project2Draft", "Project3Staged"]);
        expect(wrapper.find("[data-test='remove-from-project-btn']").exists()).toBe(false);
    });

    it("shows no pagination for a list that fits one page", () => {
        const wrapper = mountList({ projects: [1, 2, 3, 4, 5, 6].map(n => project(n)) });

        expect(wrapper.findAll("[data-test='user-project']")).toHaveLength(6);
        expect(wrapper.find("[data-test='pagination']").exists()).toBe(false);
    });

    it("pages a longer list and says which rows are shown", async () => {
        const wrapper = mountList({ projects: [1, 2, 3, 4, 5, 6, 7, 8].map(n => project(n)) });

        expect(wrapper.findAll("[data-test='user-project']")).toHaveLength(6);
        expect(wrapper.find("[data-test='user-projects-range']").text()).toBe("1–6 of 8");
        const pagination = wrapper.findComponent({ name: "AiPagination" });
        expect(pagination.props()).toMatchObject({
            totalPages: 2,
            currentPage: 1,
            slim: true
        });

        await pagination.vm.$emit("pageUpdate", 2);

        expect(names(wrapper)).toEqual(["Project 7", "Project 8"]);
        expect(wrapper.find("[data-test='user-projects-range']").text()).toBe("7–8 of 8");
    });

    it("steps back a page when the last page empties", async () => {
        const projects = [1, 2, 3, 4, 5].map(n => project(n));
        const wrapper = mountList({
            projects,
            pageSize: 4,
            removable: true
        });
        await wrapper.findComponent({ name: "AiPagination" }).vm.$emit("pageUpdate", 2);
        expect(names(wrapper)).toEqual(["Project 5"]);

        await wrapper.setProps({ projects: projects.slice(0, 4) });

        expect(names(wrapper)).toEqual(["Project 1", "Project 2", "Project 3", "Project 4"]);
    });

    it("offers Remove on every project the user does not own, and no links, when removable", async () => {
        const owned = project(1, { isOwner: true });
        const joined = project(2);
        const wrapper = mountList({
            projects: [owned, joined],
            removable: true
        });

        const rows = wrapper.findAll("[data-test='user-project']");
        expect(wrapper.find("a").exists()).toBe(false);
        expect(rows[0].find("[data-test='remove-from-project-btn']").exists()).toBe(false);
        expect(rows[0].text()).toContain("Owner");

        const remove = rows[1].find("[data-test='remove-from-project-btn']");
        expect(remove.attributes("aria-label")).toBe("Remove from Project 2");
        await remove.trigger("click");

        expect(wrapper.emitted("remove")).toEqual([[joined]]);
    });
});
