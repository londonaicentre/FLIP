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

import { spawnSync } from "node:child_process";
import path from "node:path";

const SCRIPT = path.resolve(__dirname, "../generate-window-js.sh");

const COGNITO = {
    AUTH_BACKEND: "cognito",
    AWS_COGNITO_USER_POOL_ID: "eu-west-2_POOL",
    AWS_COGNITO_APP_CLIENT_ID: "client-1"
};
const KEYCLOAK = {
    AUTH_BACKEND: "keycloak",
    KEYCLOAK_PUBLIC_URL: "http://localhost:8081",
    KEYCLOAK_REALM: "flip",
    KEYCLOAK_CLIENT_ID: "flip-ui"
};

// Only PATH (for `node`) is inherited, so a variable set in the developer's
// shell cannot stand in for one the case leaves unset.
const run = (env: Record<string, string>) =>
    spawnSync("sh", [SCRIPT], {
        env: {
            PATH: process.env.PATH ?? "",
            ...env
        },
        encoding: "utf8"
    });

describe("generate-window-js.sh", () => {
    it.each([
        ["cognito", COGNITO],
        ["keycloak", KEYCLOAK]
    ])("exits 1 with %s when CENTRAL_HUB_API_URL is unset", (_backend, env) => {
        const result = run(env);

        expect(result.status).toBe(1);
        expect(result.stderr).toContain("CENTRAL_HUB_API_URL is not set");
        expect(result.stdout).toBe("");
    });

    it("exits 1 when CENTRAL_HUB_API_URL is empty", () => {
        expect(run({
            ...COGNITO,
            CENTRAL_HUB_API_URL: ""
        }).status).toBe(1);
    });

    it("writes the API URL it was given into window.js", () => {
        const result = run({
            ...COGNITO,
            CENTRAL_HUB_API_URL: "https://hub.example.org/api"
        });

        expect(result.status).toBe(0);
        expect(result.stdout).toContain('window.AWS_BASE_URL            = "https://hub.example.org/api";');
        expect(result.stdout).not.toContain("localhost");
    });
});
