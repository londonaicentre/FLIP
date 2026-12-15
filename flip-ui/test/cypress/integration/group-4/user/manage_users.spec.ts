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




const adminRoleId = "8ce0351a-33cc-432b-8d6e-161122c712dd";

describe("Manage Users as Researcher", () => {
    it("Should not allow you on the users page without the CanManageUsers Permission", () => {
        cy.login({ permissionsFixture: "user/getPermissionsResearcher" });
        cy.intercept("GET", "/users/**/permissions", { fixture: "user/getPermissionsResearcher" })
            .as("getPermissionsResearcher");
        cy.visit("/admin/users");
        cy.url().should("include", "projects");
    });
});

describe("Manage Users as Administrator", () => {
    beforeEach(() => {
        cy.login();
        cy.intercept("GET", "/users/**/permissions", { fixture: "user/getPermissions" })
            .as("getPermissions");
        cy.intercept("GET", "/users?pageNumber=1&pageSize=20", { fixture: "user/getUsers" })
            .as("getUsers");
        cy.intercept("GET", "/roles", { fixture: "user/getRoles" })
            .as("getRoles");
        cy.intercept("GET", "/users/*/projects", { fixture: "user/getUserProjects" })
            .as("getUserProjects");
        cy.visit("/admin/users");
    });

    it("Should show a user read-only until Edit User is clicked", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("selected-user-role").should("contain", "Researcher");
        cy.getBySel("user-detail-pane").find("input").should("not.exist");
        cy.getBySel("edit-user-drawer").should("not.exist");

        cy.getBySel("edit-user-btn").click();
        cy.getBySel("selected-user-name-field").should("have.value", "Researcher User");
        cy.getBySel("save-user-btn").should("be.disabled");
    });

    it("Should list the user's projects with a count", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.wait("@getUserProjects");
        cy.getBySel("user-project-count").should("have.text", "3");
        cy.getBySel("user-owned-project-count").should("contain", "Owner of 1");
        cy.getBySel("user-project").should("have.length", 3).first().should("contain", "Brain tumour segmentation");
    });

    it("Should allow you to remove a user from a project they do not own", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("edit-user-btn").click();
        cy.intercept("DELETE", "/users/*/projects/*", { statusCode: 204 }).as("removeFromProject");
        // The owned project has no Remove button, so the first one is on the second row.
        cy.getBySel("remove-from-project-btn").should("have.length", 2).first().click();
        cy.getBySel("trust-imaging-warning").should("be.visible");
        cy.getBySel("confirm-modal-btn").click();
        cy.wait("@removeFromProject").its("request.url").should("match", /\/projects\/6a0f2c1e-3b7d-4e58-9c41-0d2e5f7a8b11$/);
        cy.contains("Removed from project").should("be.visible");
    });

    it("Should allow you to change a user's role", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("edit-user-btn").click();
        cy.getBySel("role-select-btn").should("contain", "Researcher").click();
        cy.getBySel("role-option-admin").click();
        cy.intercept("POST", "/users/**/roles", { statusCode: 200 }).as("postRoles");
        cy.getBySel("save-user-btn").click();
        cy.wait("@postRoles").its("request.body").should("deep.equal", {
            roles: [adminRoleId],
            trustId: null
        });
    });

    it("Should save one selected role for users with existing multiple roles", () => {
        cy.getBySel("user").contains("Multiple Role User").click();
        cy.getBySel("edit-user-btn").click();
        cy.intercept("POST", "/users/**/roles", { statusCode: 200 }).as("postRoles");
        // The dropdown opens on roles[0] (Researcher); picking another role saves that one alone.
        cy.getBySel("role-select-btn").should("contain", "Researcher").click();
        cy.getBySel("role-option-admin").click();
        cy.getBySel("save-user-btn").click();
        cy.wait("@postRoles").its("request.body").should("deep.equal", {
            roles: [adminRoleId],
            trustId: null
        });
    });

    it("Should mark the user's role as the selected option", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("edit-user-btn").click();
        cy.getBySel("role-select-btn").click();
        cy.getBySel("role-option-researcher").should("have.attr", "aria-selected", "true");
        cy.getBySel("role-option-admin").should("have.attr", "aria-selected", "false");
    });

    it("Should allow you to register a user", () => {
        cy.getBySel("register-user-btn").click();
        cy.getBySel("name-field").type("Test Person");
        cy.getBySel("organisation-field").type("King's College London");
        cy.getBySel("email-field").type("test.person@kcl.ac.uk");
        cy.getBySel("role-select").click();
        cy.getBySel("role-select-option").contains("Researcher").click();
        cy.intercept("POST", "/users", { fixture: "user/postRegisterUser" }).as("registerUser");
        cy.getBySel("register-user-confirm-btn").click();

        cy.wait("@registerUser")
            .its("request.body")
            .should("deep.equal", {
                "email": "test.person@kcl.ac.uk",
                "name": "Test Person",
                "organisation": "King's College London",
                "roles": [
                    "da2d1b85-6bdd-4089-b2fa-3594cc233327"
                ]
            });
        cy.contains("The user has been registered successfully").should("be.visible");
    });

    it("handles error on attempt to register a user", () => {
        cy.getBySel("register-user-btn").click();
        cy.getBySel("name-field").type("Test Person");
        cy.getBySel("organisation-field").type("King's College London");
        cy.getBySel("email-field").type("test.person@kcl.ac.uk");
        cy.getBySel("role-select").click();
        cy.getBySel("role-select-option").contains("Researcher").click();
        // a 200 with an empty response body if user registration fails
        cy.intercept("POST", "/users", {}).as("registerUser");
        cy.getBySel("register-user-confirm-btn").click();

        cy.contains("User not registered").should("be.visible");
        cy.contains("There was an error, please try again.").should("be.visible");
    });

    it("Should not allow you to register a user with invalid email", () => {
        cy.getBySel("register-user-btn").click();
        cy.getBySel("role-select").click();
        cy.getBySel("role-select-option").contains("Researcher").click();
        cy.getBySel("name-field").type("Test Person");
        cy.getBySel("organisation-field").type("King's College London");
        cy.getBySel("email-field").type("testperson");
        cy.getBySel("register-user-confirm-btn").click();
        // RegisterUserModal renders validation errors as plain
        // <div class="text-sm text-red-500"> next to the field, with no CSS hook.
        // Match on the message text instead, which is the actual contract.
        cy.contains("Please enter a valid email address").should("be.visible");
    });

    it("Should not allow you to register a user without a role", () => {
        cy.getBySel("register-user-btn").click();
        cy.getBySel("name-field").type("Test Person");
        cy.getBySel("organisation-field").type("King's College London");
        cy.getBySel("email-field").type("testperson@test.com");
        cy.getBySel("register-user-confirm-btn").click();
        // Same as the email-validation case — the modal's role chooser surfaces
        // its yup error inline. The wording changed with the Listbox refactor
        // (84a2004f): "Please select a role", where the superseded multi-select
        // said "Select at least 1 role".
        cy.contains("Please select a role").should("be.visible");
    });

    it("Should allow you to disable access for a user", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("edit-user-btn").click();
        cy.intercept("PUT", "/users/**", { statusCode: 200 }).as("disableUser");
        cy.getBySel("disable-user-btn").click();
        cy.getBySel("confirm-modal-btn").click();
        cy.wait("@disableUser");
        cy.get("@disableUser").its("request.body").should("deep.equal", { disabled: true });
        cy.contains("The user has been disabled.").should("be.visible");
    });

    it("Should allow you to enable access for a disabled user", () => {
        cy.getBySel("user").contains("Disabled User").click();
        cy.getBySel("edit-user-btn").click();
        cy.intercept("PUT", "/users/**", { statusCode: 200 }).as("enableUser");
        cy.getBySel("enable-user-btn").click();
        cy.getBySel("confirm-modal-btn").click();
        cy.wait("@enableUser");
        cy.get("@enableUser").its("request.body").should("deep.equal", { disabled: false });
        cy.contains("The user has been enabled.").should("be.visible");
    });

    it("allows reset of a user's password", () => {
        cy.getBySel("user").contains("Researcher User").click();
        cy.getBySel("edit-user-btn").click();
        cy.intercept("POST", "/users/*/password/reset", { statusCode: 200 }).as("passwordReset");
        cy.getBySel("reset-password-btn").click();
        cy.getBySel("confirm-modal-btn").click();
        cy.wait("@passwordReset");
        cy.contains("The user has been emailed a way to set a new password").should("be.visible");
    });

    it("Should support pagination", () => {
        cy.intercept("GET", "/users?pageNumber=2&pageSize=20", { fixture: "user/getUsersPageTwo" })
            .as("pageTwo");
        cy.getBySel("page-btn-2").click();
        cy.wait("@pageTwo");
        cy.contains("Test User").should("be.visible");
    });
});
