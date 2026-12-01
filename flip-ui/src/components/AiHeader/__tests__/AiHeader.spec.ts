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
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, test, vi } from "vitest";

import AiHeader from "../AiHeader.vue";

const mockGetTrustDecisions = vi.fn();

vi.mock("@/services/trust-service", async (importOriginal) => {
    const actual = await importOriginal<typeof import("@/services/trust-service")>();

    return {
        ...actual,
        getTrustDecisions: (...args: unknown[]) => mockGetTrustDecisions(...args)
    };
});

// Local stubs override the global `router-link: true` in test/setup.ts so the
// slot children (logos, nav labels, active indicator, mobile menu items) get
// rendered and we can assert on them.
const stubs = {
    "router-link": {
        props: ["to"],
        template: "<a :data-to='to'><slot /></a>"
    },
    Popover: { template: "<header><slot :open='true' :close='() => undefined' /></header>" },
    PopoverButton: { template: "<button data-test='popover-btn'><slot /></button>" },
    PopoverPanel: { template: "<div data-test='popover-panel'><slot /></div>" },
    TransitionRoot: { template: "<div><slot /></div>" },
    TransitionChild: { template: "<div><slot /></div>" },
    AiPopoverOverlay: { template: "<div data-test='popover-overlay' />" }
};

function mountHeader(options: {
    currentPage?: string;
    permissions?: string[];
    deploymentMode?: boolean;
    isDark?: boolean;
    trustAdminOf?: { id: string; code: string; name: string } | null;
} = {}) {
    const {
        currentPage = "/projects",
        permissions = [],
        deploymentMode = false,
        isDark = false,
        trustAdminOf = null
    } = options;

    return mount(AiHeader, {
        props: {
            title: "Projects",
            currentPage,
            isDark
        },
        global: {
            stubs,
            plugins: [createTestingPinia({
                createSpy: vi.fn,
                stubActions: false,
                initialState: {
                    auth: {
                        user: {
                            permissions,
                            trustAdminOf
                        }
                    },
                    siteDetails: { deploymentMode }
                }
            })],
            directives: { tippy: () => {} }
        }
    });
}

describe("AiHeader", () => {
    test("Renders the top nav with required props", () => {
        const component = mountHeader();

        // The page now owns its own H1, so the header renders only the top nav
        // (no visible title element).
        expect(component.find("[data-test='top-nav']").exists()).toBe(true);
    });

    it("renders the brand logos inside the home link", () => {
        const component = mountHeader();
        const logos = component.findAll("img");

        expect(logos.map(i => i.attributes("alt"))).toEqual(
            expect.arrayContaining(["London AI Centre", "FLIP"])
        );
    });

    it.each([
        ["AI Centre", false, "aicentre-logo-transparent.webp", "aicentre-logo-transparent-dark.webp"],
        ["AI Centre", true, "aicentre-logo-transparent-dark.webp", "aicentre-logo-transparent.webp"],
        ["FLIP text", false, "flip-logo-text.webp", "flip-logo-text-dark.webp"],
        ["FLIP text", true, "flip-logo-text-dark.webp", "flip-logo-text.webp"]
    ])("%s logo with isDark=%s shows %s, not %s", (_logo, isDark, shown, hidden) => {
        const component = mountHeader({ isDark });

        expect(component.find(`img[src="/images/${shown}"]`).exists()).toBe(true);
        expect(component.find(`img[src="/images/${hidden}"]`).exists()).toBe(false);
    });

    it("names the icon-only mobile menu button for assistive tech", () => {
        const component = mountHeader();

        expect(component.find("[data-test='mobile-menu-btn']").attributes("aria-label")).toBe("Open menu");
    });

    it("renders an entry per navigation item with the matching item marked current", () => {
        const component = mountHeader({
            currentPage: "/connectionstatus",
            permissions: ["CanAccessAdminPanel"]
        });
        const navLinks = component.find("[data-test='top-nav']").findAll("a");

        expect(navLinks.map(l => l.text())).toEqual([
            "Projects",
            "Models",
            "Connection Status",
            "Admin"
        ]);
        // Active item gets the underline indicator span; siblings don't.
        const currentLink = navLinks.find(l => l.text() === "Connection Status")!;
        expect(currentLink.find("span[aria-hidden='true']").exists()).toBe(true);
    });

    it("adds My Trust, with the count awaiting a decision, for a Trust Admin (FLIP#1258)", async () => {
        mockGetTrustDecisions.mockResolvedValue([
            { status: "PENDING" },
            { status: "PENDING" },
            { status: "APPROVED" }
        ]);
        const component = mountHeader({
            trustAdminOf: {
                id: "dta",
                code: "DTA",
                name: "Decision Trust A"
            }
        });
        await flushPromises();

        const navLinks = component.find("[data-test='top-nav']").findAll("a");
        expect(navLinks.map(l => l.attributes("data-to"))).toContain("/my-trust");
        expect(component.find("[data-test='top-nav'] [data-test='nav-badge']").text()).toBe("2");
        expect(mockGetTrustDecisions).toHaveBeenCalledWith("dta");
    });

    it("has no My Trust item for anyone who is not a Trust Admin", () => {
        const component = mountHeader();

        const navLinks = component.find("[data-test='top-nav']").findAll("a");
        expect(navLinks.map(l => l.attributes("data-to"))).not.toContain("/my-trust");
        expect(mockGetTrustDecisions).not.toHaveBeenCalled();
    });

    it.each([["CanApproveProjects"], ["CanManageDeployments"]])(
        "adds My Trust for hub support holding %s, with no badge (FLIP#2177)",
        permission => {
            const component = mountHeader({ permissions: [permission] });

            const navLinks = component.find("[data-test='top-nav']").findAll("a");
            expect(navLinks.map(l => l.attributes("data-to"))).toContain("/my-trust");
            expect(mockGetTrustDecisions).not.toHaveBeenCalled();
        }
    );

    it("hides the Admin nav item when the user lacks CanAccessAdminPanel", () => {
        const component = mountHeader({ permissions: [] });
        const navLinks = component.find("[data-test='top-nav']").findAll("a");

        expect(navLinks.map(l => l.text())).not.toContain("Admin");
    });

    it("renders the deployment-mode pulse badge when the site is in deployment mode", () => {
        const component = mountHeader({ deploymentMode: true });

        expect(component.find("[data-test='deployment-mode-status']").exists()).toBe(true);
    });

    it("omits the deployment-mode badge when not in deployment mode", () => {
        const component = mountHeader({ deploymentMode: false });

        expect(component.find("[data-test='deployment-mode-status']").exists()).toBe(false);
    });
});
