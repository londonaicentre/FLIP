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

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BLOB_URL_LIFETIME_MS, saveBlob } from "@/utils/save-blob";

describe("saveBlob", () => {
    const live = new Set<string>();
    let clicked: { href: string; download: string; urlLive: boolean }[];

    beforeEach(() => {
        vi.useFakeTimers();
        live.clear();
        clicked = [];
        vi.stubGlobal("URL", Object.assign(Object.create(URL), {
            createObjectURL: () => {
                live.add("blob:saved");

                return "blob:saved";
            },
            revokeObjectURL: (url: string) => live.delete(url)
        }));
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
            clicked.push({
                href: this.getAttribute("href") ?? "",
                download: this.download,
                urlLive: live.has("blob:saved")
            });
        });
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it("clicks a download link named after the file and removes it", () => {
        saveBlob(new Blob(["kit"]), "flip-trust-kit-GSTT.tar.gz.enc");

        expect(clicked).toEqual([{
            href: "blob:saved",
            download: "flip-trust-kit-GSTT.tar.gz.enc",
            urlLive: true
        }]);
        expect(document.querySelector("a[download]")).toBeNull();
    });

    it("keeps the object URL alive while the browser starts the download, then frees it", () => {
        saveBlob(new Blob(["kit"]), "kit.enc");

        vi.advanceTimersByTime(BLOB_URL_LIFETIME_MS - 1);
        expect(live.has("blob:saved")).toBe(true);

        vi.advanceTimersByTime(1);
        expect(live.has("blob:saved")).toBe(false);
    });
});
