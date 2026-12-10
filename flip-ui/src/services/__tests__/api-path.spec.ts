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

import { AxiosError, AxiosHeaders } from "axios";
import { describe, expect, it } from "vitest";

import { apiPath, errorSummary } from "@/services/api-path";

// What the browser actually requests: it resolves the path against the hub's base URL,
// collapsing any "..", and splits off a query and fragment.
const requested = (path: string) => {
    const url = new URL(`https://hub.example/api${path}`);

    return {
        path: url.pathname,
        query: url.search,
        fragment: url.hash
    };
};

describe("apiPath", () => {
    it("keeps a crafted id inside its own path segment", () => {
        const id = "../../users/abc?x=1#y";

        expect(requested(apiPath`/step/project/${id}/approve`)).toEqual({
            path: "/api/step/project/..%2F..%2Fusers%2Fabc%3Fx%3D1%23y/approve",
            query: "",
            fragment: ""
        });
    });

    it("leaves a UUID and the literal parts of the path as they are", () => {
        expect(apiPath`/projects/${"6fcbdd40-3675-45c9-899e-1a005e5245ba"}/models?pageSize=${5}`)
            .toBe("/projects/6fcbdd40-3675-45c9-899e-1a005e5245ba/models?pageSize=5");
    });

    it("encodes every value, not only the first", () => {
        expect(apiPath`/files/model/${"m-1"}/${"R&D #1.zip"}`).toBe("/files/model/m-1/R%26D%20%231.zip");
    });

    it.each(["", ".", ".."])("refuses %j, which would request the current or parent path", (value) => {
        expect(() => apiPath`/fl/stop/${value}`)
            .toThrow(`apiPath: "${value}" is not a path segment in /fl/stop/{}`);
    });

    it("keeps dots that are part of a segment", () => {
        expect(requested(apiPath`/files/model/${"m-1"}/${"...config.json"}`).path)
            .toBe("/api/files/model/m-1/...config.json");
    });
});

describe("errorSummary", () => {
    it("reduces an AxiosError to its status and message, leaving out the token and the body", () => {
        const config = {
            headers: new AxiosHeaders({ Authorization: "Bearer secret-token" }),
            url: "/users/1"
        };
        const error = new AxiosError("Request failed with status code 404", "ERR_BAD_REQUEST", config, null, {
            status: 404,
            statusText: "Not Found",
            data: { email: "someone@example.com" },
            headers: {},
            config
        });

        const summary = errorSummary(error);

        expect(summary).toBe("HTTP 404: Request failed with status code 404");
        expect(summary).not.toContain("secret-token");
        expect(summary).not.toContain("someone@example.com");
    });

    it("says when a request got no response", () => {
        expect(errorSummary(new AxiosError("Network Error", "ERR_NETWORK"))).toBe("HTTP no response: Network Error");
    });

    it("gives the message of any other error, and a non-Error as a string", () => {
        expect(errorSummary(new Error("boom"))).toBe("boom");
        expect(errorSummary("plain")).toBe("plain");
    });
});
