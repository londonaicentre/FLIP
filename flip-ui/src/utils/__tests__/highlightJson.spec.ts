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

import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { defineComponent, type ObjectDirective, ref } from "vue";

import { vHighlightjs } from "@/utils/highlightJson";

describe("highlightJson directive", () => {
    it("lazily highlights JSON code blocks in the bound element", async () => {
        const el = document.createElement("div");
        el.innerHTML = "<pre><code class=\"json\">{ \"net\": \"net-1\", \"online\": true }</code></pre>";

        // mounted returns the lazy-import promise, so tests can await the work.
        await ((vHighlightjs as ObjectDirective<HTMLElement>).mounted as (element: HTMLElement) => Promise<void>)(el);

        // highlight.js wraps tokens in hljs-* spans once it has run.
        expect(el.querySelector("code")?.innerHTML).toContain("hljs-");
    });

    it("leaves a highlighted block alone, without a warning, when its host re-renders", async () => {
        // highlight.js logs its warnings as console.log("WARN: ...").
        const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
        const log = vi.spyOn(console, "log").mockImplementation(() => undefined);
        const tick = ref(0);
        const wrapper = mount(defineComponent({
            directives: { highlightjs: vHighlightjs },
            setup: () => ({ tick }),
            template: "<div :data-tick=\"tick\"><pre v-highlightjs><code class=\"json\">{ \"a\": 1 }</code></pre></div>"
        }));
        await vi.waitFor(() => expect(wrapper.find("code").html()).toContain("hljs-"));
        const highlighted = wrapper.find("code").html();

        tick.value++;
        await flushPromises();
        await new Promise(resolve => setTimeout(resolve, 0));

        expect(wrapper.find("code").html()).toBe(highlighted);
        expect(warn).not.toHaveBeenCalled();
        expect(log).not.toHaveBeenCalled();
        vi.restoreAllMocks();
    });
});
