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

import { isAxiosError } from "axios";

/**
 * Tagged template for hub API paths. Every interpolated value is percent-encoded as one path segment or
 * one query value, so an id can never add segments, a query or a fragment to the request:
 * `apiPath\`/fl/stop/${modelId}\`` with modelId "../users" requests "/fl/stop/..%2Fusers".
 * An empty value, ".", or ".." throws: encodeURIComponent leaves dots alone, and the browser would
 * resolve them to the current or parent path.
 */
export const apiPath = (strings: TemplateStringsArray, ...values: (string | number)[]): string =>
    strings.reduce((path, part, i) => {
        const value = String(values[i - 1]);
        if (value === "" || value === "." || value === "..") {
            throw new Error(`apiPath: "${value}" is not a path segment in ${strings.join("{}")}`);
        }

        return path + encodeURIComponent(value) + part;
    });

/**
 * A one-line description of a failure that is safe to log: the HTTP status and message only. An AxiosError
 * also carries the request config, whose headers hold the bearer token, and the response body, and a
 * request URL may be a presigned storage URL; none of them belongs in the console.
 */
export const errorSummary = (error: unknown): string => {
    if (isAxiosError(error)) {
        return `HTTP ${error.response?.status ?? "no response"}: ${error.message}`;
    }

    return error instanceof Error ? error.message : String(error);
};
