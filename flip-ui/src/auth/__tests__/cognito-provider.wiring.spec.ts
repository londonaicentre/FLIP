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

// configure() against the real Amplify modules (cognito-provider.spec.ts mocks
// them all). If the token provider is not wired, fetchAuthSession() returns no
// tokens and no error, and every API call after sign-in goes out without a
// bearer token; only a test that reads stored tokens back can see that.

import { Amplify } from "@aws-amplify/core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CognitoAuthProvider } from "@/auth/cognito-provider";

const win = window as unknown as Record<string, unknown>;

const b64url = (value: object) =>
    btoa(JSON.stringify(value)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const jwt = (payload: object) => `${b64url({ alg: "none" })}.${b64url(payload)}.sig`;

describe("CognitoAuthProvider.configure with the real Amplify modules", () => {
    const fetchSpy = vi.fn().mockRejectedValue(new Error("no network in this test"));

    beforeEach(() => {
        win.AWS_USER_POOL_ID = "eu-west-2_POOL";
        win.AWS_CLIENT_ID = "client-1";
        vi.stubGlobal("fetch", fetchSpy);

        // What Amplify itself stores after a successful signIn.
        const exp = Math.floor(Date.now() / 1000) + 3600;
        const prefix = "CognitoIdentityServiceProvider.client-1";
        localStorage.setItem(`${prefix}.LastAuthUser`, "u1");
        localStorage.setItem(`${prefix}.u1.accessToken`, jwt({
            sub: "u1",
            username: "u1",
            iat: exp - 3600,
            exp
        }));
        localStorage.setItem(`${prefix}.u1.idToken`, jwt({
            sub: "u1",
            email: "u@e.com",
            iat: exp - 3600,
            exp
        }));
        localStorage.setItem(`${prefix}.u1.clockDrift`, "0");
    });

    afterEach(() => {
        localStorage.clear();
        vi.unstubAllGlobals();
        delete win.AWS_USER_POOL_ID;
        delete win.AWS_CLIENT_ID;
    });

    it("reads the stored Cognito tokens back without touching the network", async () => {
        const provider = new CognitoAuthProvider();
        provider.configure();

        expect(Amplify.getConfig().Auth?.Cognito).toMatchObject({
            userPoolId: "eu-west-2_POOL",
            userPoolClientId: "client-1"
        });
        const token = await provider.getAccessToken();
        expect(token).toBe(localStorage.getItem("CognitoIdentityServiceProvider.client-1.u1.accessToken"));
        await expect(provider.hasSession()).resolves.toBe(true);
        expect(fetchSpy).not.toHaveBeenCalled();
    });
});
