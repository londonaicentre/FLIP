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

import { flushPromises, mount, VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IServiceHealth, ITrustResponse } from "@/services/trust-service";
import { deriveTrust, SERVICE_REGISTRY } from "@/utils/connection-health";

import TrustDetailDrawer from "../TrustDetailDrawer.vue";

const now = Date.now();
const seconds = (n: number) => new Date(now - n * 1000).toISOString();

const snapshot = (): Record<string, IServiceHealth> => ({
    "trust-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: null
    },
    xnat: {
        status: "down",
        version: "1.10.0",
        response_ms: null
    },
    "imaging-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: 12
    },
    omop: {
        status: "degraded",
        version: null,
        response_ms: 1400
    },
    dicom: {
        status: "healthy",
        version: null,
        response_ms: 31
    },
    "data-access-api": {
        status: "healthy",
        version: "0.3.0",
        response_ms: 15
    }
});

const degradedTrust = (): ITrustResponse => ({
    id: "t1",
    name: "Guy's and St Thomas'",
    code: "GSTT",
    region: "London",
    last_heartbeat: seconds(6),
    project_count: 3,
    services: snapshot(),
    services_updated_at: seconds(5)
});

const offlineTrust = (): ITrustResponse => ({
    id: "t2",
    name: "Imperial College Healthcare",
    code: "IMP",
    region: "North West London",
    last_heartbeat: seconds(360),
    project_count: 7,
    services: snapshot(),
    services_updated_at: seconds(360)
});

const onlineTrust = (): ITrustResponse => {
    const services = snapshot();
    services.xnat.status = "healthy";
    services.xnat.response_ms = 220;
    services.omop.status = "healthy";
    services.omop.response_ms = 64;

    return {
        ...degradedTrust(),
        services
    };
};

// HeadlessUI's Dialog teleports its content out of the SFC tree, so panel
// content must be queried from the document (AiConfirmModal.spec idiom):
// mount attached to the body, flush, then read document.body.
const q = (sel: string): HTMLElement | null => document.body.querySelector(sel);
const qa = (sel: string): HTMLElement[] => Array.from(document.body.querySelectorAll(sel));

let wrapper: VueWrapper | null = null;

const mountDrawer = async (
    trust: ITrustResponse | null,
    show = true,
    hubVersion: string | null = null,
    hubXnatVersion: string | null = null
) => {
    wrapper = mount(TrustDetailDrawer, {
        attachTo: document.body,
        global: {
            // test/setup.ts shallow-stubs the HeadlessUI Dialog/Transition
            // components globally, which would blank the drawer's slot content.
            // This spec is ABOUT that content, so mount the real machinery.
            stubs: {
                Dialog: false,
                DialogTitle: false,
                TransitionRoot: false,
                TransitionChild: false,
                Teleport: false
            }
        },
        props: {
            // The page derives once per refresh and passes the row on; mirror that
            // so the spec exercises the same shape production uses.
            trust: trust ? deriveTrust(trust) : null,
            show,
            hubVersion,
            hubXnatVersion
        }
    });
    await flushPromises();

    return wrapper;
};

// The card's Trust kit section reads the auth store; with nobody signed in it renders nothing.
beforeEach(() => setActivePinia(createPinia()));
// Pin the clock to the fixtures' `now`, so heartbeat ages are exact however long the run
// takes. Only Date is faked, so promise flushing and timers stay real.
beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(now);
});

afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.replaceChildren();
    vi.useRealTimers();
});

describe("TrustDetailDrawer", () => {
    it("renders nothing while hidden", async () => {
        await mountDrawer(degradedTrust(), false);
        expect(q("[data-test='drawer-panel']")).toBeNull();
    });

    it("renders header identity: eyebrow, name, code · region, status pill and heartbeat", async () => {
        await mountDrawer(degradedTrust());

        const panel = q("[data-test='drawer-panel']");
        expect(panel).not.toBeNull();
        expect(panel?.textContent).toContain("Trust detail");
        expect(panel?.textContent).toContain("Guy's and St Thomas'");
        expect(panel?.textContent).toContain("GSTT · London");
        expect(panel?.textContent).toContain("Degraded");
        expect(q("[data-test='drawer-heartbeat']")?.textContent).toMatch(/heartbeat \d+s ago/);
        // The name is the Dialog's own title (aria-labelledby), passed into the shared card's title slot.
        expect(q("[id^='headlessui-dialog-title']")?.textContent?.trim()).toBe("Guy's and St Thomas'");
    });

    it("lists all six containers in registry order with status chips", async () => {
        await mountDrawer(degradedTrust());

        const rows = qa("[data-test='container-row']");
        expect(rows).toHaveLength(6);
        expect(rows.map(r => r.getAttribute("data-service"))).toEqual([
            "trust-api",
            "data-access-api",
            "imaging-api",
            "xnat",
            "omop",
            "dicom"
        ]);
        const chip = (row: HTMLElement) => row.querySelector("[data-test='container-chip']")?.textContent?.trim();
        expect(chip(rows[3])).toBe("Down");      // xnat
        expect(chip(rows[4])).toBe("Degraded");  // omop
        expect(chip(rows[0])).toBe("Healthy");   // trust-api
    });

    it("shows role text and a version · response meta line with em-dash fallbacks", async () => {
        await mountDrawer(degradedTrust());
        const rows = qa("[data-test='container-row']");
        const meta = (row: HTMLElement) => row.querySelector("[data-test='container-meta']")?.textContent ?? "";

        // imaging-api: healthy with version + latency.
        expect(rows[2].textContent).toContain("DICOM query / retrieve");
        expect(meta(rows[2])).toContain("0.3.0");
        expect(meta(rows[2])).toContain("12 ms");
        // xnat is down: version still shown, response falls back to an em dash.
        expect(meta(rows[3])).toContain("1.10.0");
        expect(meta(rows[3])).toContain("—");
        // omop has no version: em dash for version, latency shown.
        expect(meta(rows[4])).toContain("—");
        expect(meta(rows[4])).toContain("1400 ms");
    });

    it("flags a FLIP service whose build differs from the hub's release (FLIP#1204)", async () => {
        // Builds report the image tag they were made from (v<X.Y.Z> or sha-<short7>); a site
        // that has fallen behind the hub is what `make upgrade-onprem-trust` exists to fix, and
        // this pill is how an admin sees it without opening every kit.
        const trust = degradedTrust();
        trust.services!["trust-api"].version = "v0.5.0";
        trust.services!["imaging-api"].version = "v0.6.0";
        trust.services!["data-access-api"].version = "sha-badcff1";
        await mountDrawer(trust, true, "v0.6.0");
        const rows = qa("[data-test='container-row']");
        const drift = (row: HTMLElement) => row.querySelector("[data-test='version-drift']");

        expect(drift(rows[0])?.textContent?.trim()).toBe("≠ hub v0.6.0");  // trust-api v0.5.0
        expect(drift(rows[2])).toBeNull();                                  // imaging-api matches
        expect(drift(rows[1])?.textContent?.trim()).toBe("≠ hub v0.6.0");  // data-access-api on a sha
        expect(drift(rows[3])).toBeNull();                                  // XNAT is not on a FLIP tag
    });

    it("flags an XNAT other than the one the hub's release ships (FLIP#2481)", async () => {
        // XNAT reports its upstream version, so it is held to the XNAT the hub's release ships, not the hub's tag.
        const trust = degradedTrust();
        trust.services!.xnat.version = "1.10.2.1";
        await mountDrawer(trust, true, "v0.18.0", "1.10.3");
        const xnat = qa("[data-test='container-row']")[3];
        const pill = xnat.querySelector("[data-test='version-drift']");

        expect(pill?.textContent?.trim()).toBe("≠ expected 1.10.3");  // the hub runs no XNAT, so not "≠ hub"
        expect(pill?.getAttribute("title")).toContain("This XNAT runs 1.10.2.1; release v0.18.0 ships XNAT 1.10.3");
    });

    it("leaves XNAT unflagged when it matches, or when either version is unknown", async () => {
        const matching = degradedTrust();
        matching.services!.xnat.version = "1.10.3";
        await mountDrawer(matching, true, "v0.18.0", "1.10.3");
        expect(qa("[data-test='version-drift']")).toHaveLength(0);

        wrapper?.unmount();
        document.body.replaceChildren();
        await mountDrawer(degradedTrust(), true, "v0.18.0", null);  // an older hub reports no XNAT version
        expect(qa("[data-test='version-drift']")).toHaveLength(0);

        wrapper?.unmount();
        document.body.replaceChildren();
        const versionless = degradedTrust();
        versionless.services!.xnat.version = null;  // buildInfo answered 401/403
        await mountDrawer(versionless, true, "v0.18.0", "1.10.3");
        expect(qa("[data-test='version-drift']")).toHaveLength(0);
    });

    it("never flags drift when the hub's release is unknown or a version is not an image tag", async () => {
        const trust = degradedTrust();
        trust.services!["trust-api"].version = "0.3.0";  // a pyproject number, pre-FLIP#1204 build
        await mountDrawer(trust, true, "v0.6.0");
        expect(qa("[data-test='version-drift']")).toHaveLength(0);

        wrapper?.unmount();
        document.body.replaceChildren();
        const behind = degradedTrust();
        behind.services!["trust-api"].version = "v0.5.0";
        await mountDrawer(behind, true, null);
        expect(qa("[data-test='version-drift']")).toHaveLength(0);
    });

    it("tints each container icon by its status", async () => {
        await mountDrawer(degradedTrust());
        const rows = qa("[data-test='container-row']");
        const icon = (row: HTMLElement) => row.querySelector("svg");

        // The icons are MDI outline throughout — XNAT carries mdi:radiology-box-outline,
        // and MDI has no duotone style, so no row can stay on the old Phosphor duotone set.
        expect(icon(rows[0])?.getAttribute("data-icon")).toBe("mdi:power-plug-outline");
        expect(icon(rows[0])?.classList).toContain("text-emerald-600");
        expect(icon(rows[3])?.getAttribute("data-icon")).toBe("mdi:radiology-box-outline");
        expect(icon(rows[3])?.classList).toContain("text-red-500");
        expect(icon(rows[4])?.classList).toContain("text-amber-500");
    });

    it("renders No data chips when the trust is offline and the snapshot stale", async () => {
        await mountDrawer(offlineTrust());

        const chips = qa("[data-test='container-chip']").map(c => c.textContent?.trim());
        // trust-api chip derives from heartbeat age → Down; the rest are No data.
        expect(chips[0]).toBe("Down");
        for (const chip of chips.slice(1)) {
            expect(chip).toBe("No data");
        }
    });

    it("shows the degraded issue banner with the affected-service count", async () => {
        await mountDrawer(degradedTrust());

        // xnat down + omop degraded → 2 services affecting the Trust.
        expect(q("[data-test='drawer-banner']")?.textContent).toContain("2 services affecting the Trust.");
    });

    it("shows the offline issue banner when trust-api is unreachable", async () => {
        await mountDrawer(offlineTrust());

        expect(q("[data-test='drawer-banner']")?.textContent).toContain(
            "Core trust-api is unreachable — no data can be collected from this Trust."
        );
    });

    it("hides the issue banner when the trust is online", async () => {
        await mountDrawer(onlineTrust());

        expect(q("[data-test='drawer-banner']")).toBeNull();
        expect(q("[data-test='drawer-panel']")?.textContent).toContain("Online");
    });

    it("labels the service section with the count", async () => {
        await mountDrawer(degradedTrust());
        expect(q("[data-test='drawer-panel']")?.textContent).toContain("Services · 6");
    });
    it("emits close from the ✕ button", async () => {
        const w = await mountDrawer(degradedTrust());

        q("[data-test='drawer-close']")?.click();
        await flushPromises();
        expect(w.emitted("close")).toHaveLength(1);
    });

    it("keeps rendering content through the close transition when the page nulls the trust", async () => {
        // The page clears selectedTrustId on @close, so `trust` and `show` flip in
        // the same tick while the 250ms leave transition still renders the panel.
        // The panel div must stay unconditional (a v-if would hand HeadlessUI's
        // TransitionChild a comment vnode -> render error) and the cached trust
        // keeps the slide-out from going blank.
        const w = await mountDrawer(degradedTrust());
        expect(q("[data-test='drawer-panel']")).not.toBeNull();

        await w.setProps({
            trust: null,
            show: false
        });
        await flushPromises();
        // No render error thrown; the leaving panel still shows the trust's content.
        expect(q("[data-test='drawer-panel']")?.textContent).toContain("Guy's and St Thomas'");
    });

    it("reopens cleanly after a close on the same mounted component", async () => {
        const w = await mountDrawer(degradedTrust());

        await w.setProps({ show: false });
        await flushPromises();
        await w.setProps({ show: true });
        await flushPromises();

        expect(q("[data-test='drawer-panel']")).not.toBeNull();
        expect(qa("[data-test='container-row']")).toHaveLength(6);
    });

    it("renders nothing before the first open", async () => {
        await mountDrawer(null, false);
        expect(q("[data-test='drawer-panel']")).toBeNull();
    });
});


describe("TrustDetailDrawer guards", () => {
    it("every registry service renders an icon", async () => {
        // SERVICE_ICONS is typed Record<ServiceKey, …>, but nothing in CI runs a
        // type-checker (vue-tsc is not in the test or build workflow), so the
        // compile-time guarantee needs a runtime backstop: a missing icon renders
        // <component :is="undefined"> — a silently blank glyph in production.
        await mountDrawer(degradedTrust());

        const icons = qa("[data-test='container-row'] svg");
        expect(icons).toHaveLength(SERVICE_REGISTRY.length);
        for (const icon of icons) {
            expect(icon.getAttribute("data-icon")).toBeTruthy();
        }
    });

    it("the observer mocks are constructible", () => {
        // HeadlessUI's Dialog does `new ResizeObserver(...)` when mounted un-stubbed.
        // An arrow-function mock throws "not a constructor" as an unhandled rejection,
        // which fails the vitest run while every test still reports as passing —
        // so assert the constructor form directly rather than relying on that signal.
        expect(() => new ResizeObserver(() => {})).not.toThrow();
        expect(() => new IntersectionObserver(() => {})).not.toThrow();
    });
});
