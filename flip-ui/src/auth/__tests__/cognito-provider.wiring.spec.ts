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

// The provider against the real Amplify modules (cognito-provider.spec.ts mocks
// them all), with only the network stubbed. These read outcomes back from
// storage and the network: if the token provider is not wired,
// fetchAuthSession() returns no tokens and no error, and every API call after
// sign-in goes out without a bearer token; if a sign-out failure is swallowed,
// the refresh token stays valid on Cognito's side and nobody is told.

import { Amplify } from "@aws-amplify/core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CognitoAuthProvider } from "@/auth/cognito-provider";
import { AuthError } from "@/auth/provider";

const win = window as unknown as Record<string, unknown>;

const b64url = (value: object) =>
    btoa(JSON.stringify(value)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const jwt = (payload: object) => `${b64url({ alg: "none" })}.${b64url(payload)}.sig`;

const PREFIX = "CognitoIdentityServiceProvider.client-1";
const ACCESS_TOKEN_KEY = `${PREFIX}.u1.accessToken`;

// An access token as Cognito issues it. `origin_jti` is set while token
// revocation is on (the pool default), and makes Amplify's local sign-out
// revoke the refresh token too.
const accessJwt = (exp: number) => jwt({
    sub: "u1",
    username: "u1",
    origin_jti: "jti-1",
    iat: exp - 3600,
    exp
});

// What Amplify itself stores after a successful signIn.
const seedTokens = (opts: { expired?: boolean } = {}) => {
    const exp = Math.floor(Date.now() / 1000) + (opts.expired ? -60 : 3600);
    localStorage.setItem(`${PREFIX}.LastAuthUser`, "u1");
    localStorage.setItem(ACCESS_TOKEN_KEY, accessJwt(exp));
    localStorage.setItem(`${PREFIX}.u1.idToken`, jwt({
        sub: "u1",
        "cognito:username": "u1",
        email: "u@e.com",
        iat: exp - 3600,
        exp
    }));
    localStorage.setItem(`${PREFIX}.u1.refreshToken`, "refresh-1");
    localStorage.setItem(`${PREFIX}.u1.clockDrift`, "0");
};

// A Cognito user-pool API answer, as Amplify's client and the provider read it.
const cognitoResponse = (status: number, body: object) =>
    new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/x-amz-json-1.1" }
    });

const target = (init?: RequestInit) =>
    (new Headers(init?.headers).get("X-Amz-Target") ?? "").replace("AWSCognitoIdentityProviderService.", "");

describe("CognitoAuthProvider with the real Amplify modules", () => {
    const fetchSpy = vi.fn();
    let provider: CognitoAuthProvider;

    // Answer each Cognito operation by name; anything else is a network failure.
    const cognito = (answers: Record<string, () => Response>) =>
        fetchSpy.mockImplementation(async (_url: string, init?: RequestInit) => {
            const answer = answers[target(init)];
            if (!answer) {
                throw new Error("no network in this test");
            }

            return answer();
        });
    const operations = () => fetchSpy.mock.calls.map(([, init]) => target(init as RequestInit));
    const bodyOf = (operation: string) => {
        const call = fetchSpy.mock.calls.find(([, init]) => target(init as RequestInit) === operation);

        return JSON.parse((call?.[1] as RequestInit).body as string);
    };
    const ok = () => cognitoResponse(200, {});

    beforeEach(() => {
        win.AWS_USER_POOL_ID = "eu-west-2_POOL";
        win.AWS_CLIENT_ID = "client-1";
        fetchSpy.mockReset().mockRejectedValue(new Error("no network in this test"));
        vi.stubGlobal("fetch", fetchSpy);
        provider = new CognitoAuthProvider();
        provider.configure();
    });

    afterEach(() => {
        localStorage.clear();
        vi.unstubAllGlobals();
        delete win.AWS_USER_POOL_ID;
        delete win.AWS_CLIENT_ID;
    });

    describe("configure", () => {
        it("reads the stored Cognito tokens back without touching the network", async () => {
            seedTokens();

            expect(Amplify.getConfig().Auth?.Cognito).toMatchObject({
                userPoolId: "eu-west-2_POOL",
                userPoolClientId: "client-1"
            });
            const token = await provider.getAccessToken();
            expect(token).toBe(localStorage.getItem(ACCESS_TOKEN_KEY));
            await expect(provider.hasSession()).resolves.toBe(true);
            expect(fetchSpy).not.toHaveBeenCalled();
        });
    });

    describe("hasSession", () => {
        it("is false when storage holds no tokens", async () => {
            await expect(provider.hasSession()).resolves.toBe(false);
            expect(fetchSpy).not.toHaveBeenCalled();
        });
    });

    describe("getUser", () => {
        it("reads the username from the stored token and the attributes from Cognito's GetUser", async () => {
            seedTokens();
            fetchSpy.mockImplementation(async (_url: string, init?: RequestInit) =>
                target(init) === "GetUser"
                    ? cognitoResponse(200, {
                        Username: "u1",
                        UserAttributes: [
                            {
                                Name: "sub",
                                Value: "sub-1"
                            },
                            {
                                Name: "email",
                                Value: "u@e.com"
                            }
                        ]
                    })
                    : cognitoResponse(400, { __type: "UnexpectedCall" }));

            await expect(provider.getUser()).resolves.toEqual({
                sub: "sub-1",
                email: "u@e.com",
                username: "u1"
            });
        });
        it("falls back to the token's subject when Cognito returns no sub attribute", async () => {
            seedTokens();
            fetchSpy.mockImplementation(async () => cognitoResponse(200, {
                Username: "u1",
                UserAttributes: [
                    {
                        Name: "email",
                        Value: "u@e.com"
                    }
                ]
            }));

            await expect(provider.getUser()).resolves.toMatchObject({ sub: "u1" });
        });

        it("rejects when there is no session", async () => {
            await expect(provider.getUser()).rejects.toThrow();
        });
    });

    describe("onSessionExpired", () => {
        it("fires when Cognito rejects the refresh token, and stops after unsubscribing", async () => {
            seedTokens({ expired: true });
            fetchSpy.mockImplementation(async () => cognitoResponse(400, {
                __type: "NotAuthorizedException",
                message: "Refresh Token has been revoked"
            }));
            const cb = vi.fn();

            const unsubscribe = provider.onSessionExpired(cb);
            await expect(provider.getAccessToken()).resolves.toBeNull();
            expect(cb).toHaveBeenCalledTimes(1);

            unsubscribe();
            seedTokens({ expired: true });
            await provider.getAccessToken();
            expect(cb).toHaveBeenCalledTimes(1);
        });
    });

    describe("signOut", () => {
        it("revokes every session through GlobalSignOut, then Amplify revokes the refresh token and clears storage", async () => {
            seedTokens();
            const accessToken = localStorage.getItem(ACCESS_TOKEN_KEY);
            cognito({
                GlobalSignOut: ok,
                RevokeToken: ok
            });

            await expect(provider.signOut({ global: true })).resolves.toBeUndefined();

            expect(operations()).toEqual(["GlobalSignOut", "RevokeToken"]);
            expect(fetchSpy.mock.calls[0][0]).toBe("https://cognito-idp.eu-west-2.amazonaws.com/");
            expect(bodyOf("GlobalSignOut")).toEqual({ AccessToken: accessToken });
            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
            await expect(provider.hasSession()).resolves.toBe(false);
        });

        it("refreshes an expired access token first and revokes with the fresh one", async () => {
            seedTokens({ expired: true });
            const fresh = accessJwt(Math.floor(Date.now() / 1000) + 3600);
            cognito({
                GetTokensFromRefreshToken: () => cognitoResponse(200, {
                    AuthenticationResult: {
                        AccessToken: fresh,
                        ExpiresIn: 3600,
                        TokenType: "Bearer"
                    }
                }),
                GlobalSignOut: ok,
                RevokeToken: ok
            });

            await expect(provider.signOut({ global: true })).resolves.toBeUndefined();

            expect(operations()).toEqual(["GetTokensFromRefreshToken", "GlobalSignOut", "RevokeToken"]);
            expect(bodyOf("GlobalSignOut")).toEqual({ AccessToken: fresh });
            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
        });

        it("reports a rejected refresh as SESSION_ALREADY_ENDED, without firing onSessionExpired", async () => {
            seedTokens({ expired: true });
            cognito({
                GetTokensFromRefreshToken: () => cognitoResponse(400, {
                    __type: "NotAuthorizedException",
                    message: "Refresh Token has been revoked"
                })
            });
            const expired = vi.fn();
            const unsubscribe = provider.onSessionExpired(expired);

            const err = await provider.signOut({ global: true }).catch((e: unknown) => e);
            unsubscribe();

            expect((err as AuthError).code).toBe("SESSION_ALREADY_ENDED");
            expect(operations()).not.toContain("GlobalSignOut");
            expect(expired).not.toHaveBeenCalled();
        });

        it("surfaces a refresh that fails on the server, without firing onSessionExpired, and clears storage", async () => {
            // The refresh token may still be valid: this is "Sign-out
            // incomplete", not "session expired".
            seedTokens({ expired: true });
            cognito({
                GetTokensFromRefreshToken: () => cognitoResponse(500, {
                    __type: "InternalErrorException",
                    message: "Internal error"
                })
            });
            const expired = vi.fn();
            const unsubscribe = provider.onSessionExpired(expired);

            const err = await provider.signOut({ global: true }).catch((e: unknown) => e);
            unsubscribe();

            expect(err).toBeInstanceOf(Error);
            expect((err as AuthError).code).toBeUndefined();
            expect(expired).not.toHaveBeenCalled();
            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
        });

        it("surfaces a failed revocation and still clears the stored tokens", async () => {
            seedTokens();
            cognito({
                GlobalSignOut: () => cognitoResponse(400, {
                    __type: "TooManyRequestsException",
                    message: "Rate exceeded"
                }),
                RevokeToken: ok
            });

            await expect(provider.signOut({ global: true })).rejects.toThrow(/GlobalSignOut failed.*Rate exceeded/);

            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
            await expect(provider.hasSession()).resolves.toBe(false);
        });

        it("surfaces a network failure and still clears the stored tokens", async () => {
            seedTokens();

            await expect(provider.signOut({ global: true })).rejects.toThrow("no network in this test");

            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
        });

        it("reports tokens Cognito had already revoked as SESSION_ALREADY_ENDED", async () => {
            seedTokens();
            cognito({
                GlobalSignOut: () => cognitoResponse(400, {
                    __type: "NotAuthorizedException",
                    message: "Access Token has been revoked"
                })
            });

            const err = await provider.signOut({ global: true }).catch((e: unknown) => e);

            expect(err).toBeInstanceOf(AuthError);
            expect((err as AuthError).code).toBe("SESSION_ALREADY_ENDED");
            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
        });

        it("reports a sign-out with no session as SESSION_ALREADY_ENDED without calling Cognito", async () => {
            const err = await provider.signOut({ global: true }).catch((e: unknown) => e);

            expect((err as AuthError).code).toBe("SESSION_ALREADY_ENDED");
            expect(fetchSpy).not.toHaveBeenCalled();
        });

        it("signs out locally without GlobalSignOut by default", async () => {
            seedTokens();
            cognito({ RevokeToken: ok });

            await expect(provider.signOut()).resolves.toBeUndefined();

            expect(operations()).toEqual(["RevokeToken"]);
            expect(localStorage.getItem(ACCESS_TOKEN_KEY)).toBeNull();
        });

        it("forwards a refresh failure to onSessionExpired again once the sign-out is over", async () => {
            seedTokens();
            cognito({ GlobalSignOut: ok });
            await provider.signOut({ global: true });
            const expired = vi.fn();
            const unsubscribe = provider.onSessionExpired(expired);
            seedTokens({ expired: true });
            cognito({ GetTokensFromRefreshToken: () => cognitoResponse(400, { __type: "NotAuthorizedException" }) });

            await provider.getAccessToken();
            unsubscribe();

            expect(expired).toHaveBeenCalledTimes(1);
        });
    });
});
