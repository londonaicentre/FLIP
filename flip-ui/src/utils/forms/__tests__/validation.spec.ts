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

import { describe, expect, test } from "vitest";

import { emailValidation, passwordValidation, signInPasswordValidation } from "../validation";

describe("passwordValidation", () => {
    // "" pins the custom required message (yup's default would regress the forms'
    // UX); "Aa1!" passes every character-class matcher, so only min(8) fires.
    test.each([
        ["", "A password is required"],
        ["Aa1!", "Your password must be at least 8 characters"],
        ["Password!", "Your password must contain a number"],
        ["password1!", "Your password must contain an uppercase character"],
        ["Password1", "Your password must contain a special character"]
    ])("rejects %j with \"%s\"", async (input, message) => {
        await expect(passwordValidation.validate(input)).rejects.toThrow(message);
    });

    test("accepts a fully-valid password", async () => {
        await expect(
            passwordValidation.validate("Password1!")
        ).resolves.toBe("Password1!");
    });
});

describe("signInPasswordValidation", () => {
    test("rejects an empty password", async () => {
        await expect(signInPasswordValidation.validate("")).rejects.toThrow("A password is required");
    });

    // The identity provider decides whether a password is right. A strength
    // check here locks out a user whose password the provider accepts.
    test.each(["password", "Aa1!", "Password123"])("accepts %j, which the new-password rules reject", async (input) => {
        await expect(passwordValidation.validate(input)).rejects.toThrow();
        await expect(signInPasswordValidation.validate(input)).resolves.toBe(input);
    });
});

describe("emailValidation", () => {
    test.each([
        ["", "An email address is required"],
        ["not-an-email", "Please enter a valid email address"]
    ])("rejects %j with \"%s\"", async (input, message) => {
        await expect(emailValidation.validate(input)).rejects.toThrow(message);
    });

    test("accepts a well-formed address", async () => {
        await expect(emailValidation.validate("u@e.com")).resolves.toBe(
            "u@e.com"
        );
    });

    // yup 1.x checks addresses with the browser's <input type="email"> rule, which
    // allows a domain without a dot and refuses non-ASCII and quoted addresses. The
    // hub's EmailStr is the authority and still rejects the first two on submit.
    test.each(["user@localhost", "a@b"])("accepts %j, which has no dot in the domain", async (input) => {
        await expect(emailValidation.validate(input)).resolves.toBe(input);
    });

    test.each(["josé@nhs.net", "a@münchen.de", "\"quoted\"@e.com", "a@e_x.com"])(
        "rejects %j with \"Please enter a valid email address\"",
        async (input) => {
            await expect(emailValidation.validate(input)).rejects.toThrow("Please enter a valid email address");
        }
    );

    // A null value now fails as missing, with the form's own message, not yup's type error.
    test("rejects null with the required message", async () => {
        await expect(emailValidation.validate(null)).rejects.toThrow("An email address is required");
    });
});
