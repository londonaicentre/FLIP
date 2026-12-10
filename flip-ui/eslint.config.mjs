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

import stylistic from "@stylistic/eslint-plugin";
import { defineConfigWithVueTs, vueTsConfigs } from "@vue/eslint-config-typescript";
import importX from "eslint-plugin-import-x";
import simpleImportSort from "eslint-plugin-simple-import-sort";
import pluginVue from "eslint-plugin-vue";

const TEST_FILES = ["src/**/*.spec.ts", "src/**/__tests__/**", "src/unit-tests/**"];
const COGNITO_PROVIDER = "src/auth/cognito-provider.ts";
const COGNITO_PROVIDER_SPECS = [
    "src/auth/__tests__/cognito-provider.spec.ts",
    "src/auth/__tests__/cognito-provider.wiring.spec.ts",
];
const DEMO_BANNER = "src/demo/DemoBanner.vue";

// Auth seam (FLIP#919). The UI's authentication is behind src/auth (an AuthProvider per identity backend,
// selected from window.AUTH_BACKEND), and @aws-amplify/* is the Cognito provider's private dependency. A
// second importer would tie the app back to Cognito and break the Keycloak dev stack, so only the Cognito
// provider and its own specs may reach the SDK. The plain aws-amplify patterns keep the umbrella package
// from coming back around the guard.
const AMPLIFY = {
    group: ["aws-amplify", "aws-amplify/*", "@aws-amplify/*"],
    message: "@aws-amplify/* is the Cognito provider's private dependency — go through "
        + "getAuthProvider() from src/auth (FLIP#919).",
};

const MIRAGE_MESSAGE = "Mirage must not be statically imported from production source — load it via a "
    + "dynamic import() inside a folded branch. See bootstrap() in src/main.ts.";

// No static Mirage in production source (FLIP#1041). miragejs is a `dependency` (build:demo ships it), so
// the dependency-scoping rule cannot flag it, and a static import puts Mirage, Pretender and all of lodash
// in the production entry chunk. The demo mock server stays behind a dynamic import() inside its folded
// branch (see bootstrap() in src/main.ts); the rule ignores dynamic imports, so that stays legal.
// scripts/assert-no-demo-artefacts.mjs backstops this at the artefact level, where a fold failure (which
// no source lint can see) would land.
const MIRAGE = {
    group: ["miragejs", "miragejs/*", "pretender", "pretender/*", "**/mocks/**"],
    message: MIRAGE_MESSAGE,
};

// The one sanctioned static import across the src/ <- mocks/ boundary: src/demo/DemoBanner.vue reads
// EARLIEST_/LATEST_CAPTURE_DATE and PROJECT_COUNT from mocks/demo/capture-window.ts, constants with no
// imports of their own that are meant to ship in the demo bundle (see the isDemoBuild comment in
// src/App.vue, and scripts/assert-no-demo-artefacts.mjs, which keeps the demo roster out of every other
// build). The exception is scoped to that file, so every other src/ file importing anything under mocks/
// is still an error. It cannot be narrowed inside MIRAGE: these are gitignore-style patterns, where
// excluding mocks/demo also excludes its contents and "!" cannot re-include a file whose parent directory
// is excluded. MOCK_SERVERS bars the files under mocks/ and mocks/demo/ rather than the directories, so the one
// file can be let back in: the demo mock server, the roster and every other demo module stay barred, and
// the exception cannot grow into one.
const MOCK_SERVERS = {
    group: [
        "miragejs", "miragejs/*", "pretender", "pretender/*",
        "**/mocks/demo-server*", "**/mocks/__tests__/**", "**/mocks/demo/**", "!**/mocks/demo/capture-window",
    ],
    message: MIRAGE_MESSAGE,
};

// no-restricted-imports does not see import() expressions, so wherever the Amplify group applies its
// dynamic imports are barred too. Mirage's dynamic import() stays legal: it is how the demo mock server loads.
const AMPLIFY_DYNAMIC_IMPORTS = [
    "ImportExpression[source.value=/^@?aws-amplify/]",
    "ImportExpression[source.quasis.0.value.raw=/^@?aws-amplify/]",
].map((selector) => ({ selector, message: AMPLIFY.message }));

const restrictImports = (...groups) => ({
    "no-restricted-imports": ["error", { patterns: groups }],
    ...(groups.includes(AMPLIFY) && { "no-restricted-syntax": ["error", ...AMPLIFY_DYNAMIC_IMPORTS] }),
});

export default defineConfigWithVueTs(
    {
        name: "flip-ui/ignores",
        ignores: [
            "**/*.js",
            "dist/**",
            "dist-demo/**",
            "coverage/**",
            "public/**",
            "node_modules/**",
        ],
    },

    pluginVue.configs["flat/recommended"],
    vueTsConfigs.recommended,

    {
        name: "flip-ui/rules",
        plugins: {
            "simple-import-sort": simpleImportSort,
            "@stylistic": stylistic,
        },
        rules: {
            "simple-import-sort/imports": "error",
            "@stylistic/indent": ["error", 4, { SwitchCase: 1 }],
            "comma-spacing": ["error", { before: false, after: true }],
            "object-curly-spacing": ["error", "always"],
            "object-curly-newline": ["error", {
                ObjectExpression: { multiline: true, minProperties: 2 },
                ImportDeclaration: "never",
            }],
            "object-property-newline": ["error", { allowAllPropertiesOnSameLine: false }],
            "@typescript-eslint/no-explicit-any": "error",
            semi: ["error", "always"],
            "no-trailing-spaces": "error",
            "comma-dangle": "error",
            "max-len": ["warn", {
                tabWidth: 4,
                code: 120,
                ignoreUrls: true,
                // ignoreStrings / ignoreTemplateLiterals below only see <script> tokens: vue-eslint-parser
                // keeps <template> expression tokens out of the stream max-len inspects, so long Tailwind
                // strings inside multiline :class bindings slip through. ignorePattern IS matched on raw line
                // text, so mirror that intent here for single-quoted strings and template literals (single
                // quotes are template-only — `quotes: "double"` enforces double quotes everywhere else).
                ignorePattern: "(class=\"([\\s\\S]*?)\")|(d=\"([\\s\\S]*?)\")|(=\"([\\s\\S]*?)\")|(@apply\\s([^;]*);)|('[^']*')|(`[^`]*`)",
                ignoreStrings: true,
                ignoreTemplateLiterals: true,
            }],
            quotes: ["error", "double"],
            "padding-line-between-statements": ["error", {
                blankLine: "always",
                prev: "*",
                next: "return",
            }],
            "vue/html-indent": ["error", 4],
            "vue/max-attributes-per-line": ["error", {
                singleline: 4,
                multiline: 1,
            }],
            "no-console": process.env.NODE_ENV === "production" ? "warn" : "off",
            "no-debugger": process.env.NODE_ENV === "production" ? "warn" : "off",
            "@typescript-eslint/no-empty-object-type": ["error", { allowInterfaces: "with-single-extends" }],
            "vue/html-closing-bracket-newline": ["error", {
                singleline: "never",
                multiline: "always",
            }],
        },
    },

    {
        name: "flip-ui/pages",
        files: ["src/pages/**/*.vue", "src/layouts/**/*.vue"],
        rules: {
            "vue/multi-word-component-names": "off",
        },
    },

    {
        name: "flip-ui/legacy-single-word-components",
        // Grandfathered single-word component names that predate the multi-word rule.
        // Renaming them ripples across imports and templates app-wide, so the exception is
        // scoped to these specific files; the rule still applies to every other partial.
        files: [
            "src/partials/models/Timeline.vue",
            "src/partials/models/Training.vue",
            "src/partials/projects/Filter.vue",
        ],
        rules: {
            "vue/multi-word-component-names": "off",
        },
    },

    {
        name: "flip-ui/tests",
        files: [
            "**/__tests__/**/*.{js,ts,jsx,tsx}",
            "**/tests/unit/**/*.spec.{js,ts,jsx,tsx}",
        ],
        languageOptions: {
            globals: {
                describe: "readonly",
                it: "readonly",
                test: "readonly",
                expect: "readonly",
                beforeAll: "readonly",
                beforeEach: "readonly",
                afterAll: "readonly",
                afterEach: "readonly",
            },
        },
    },

    {
        // Dependency scoping guard (FLIP#1041). Production source may not import a
        // package that is only declared in `devDependencies`, nor one that is declared
        // nowhere and resolves solely through npm's hoisting of a parent's tree.
        //
        // The point is not the build - vite bundles whatever the entry points reach,
        // whichever stanza a package sits in. It is that Dependabot derives a security
        // alert's scope label from the stanza, so a shipped package left in
        // `devDependencies` yields an alert labelled "Development" that reads as
        // not-user-facing. See flip-ui/README.md -> Dependency scoping.
        //
        // `mocks/` is deliberately NOT exempt: mocks/demo-server.ts ships in the public
        // demo bundle, so its imports are production imports.
        name: "flip-ui/dependency-scoping",
        files: ["src/**/*.ts", "src/**/*.vue", "mocks/**/*.ts"],
        ignores: ["**/*.spec.ts", "**/__tests__/**", "src/unit-tests/**"],
        plugins: { "import-x": importX },
        rules: {
            "import-x/no-extraneous-dependencies": ["error", {
                devDependencies: false,
                optionalDependencies: false,
                peerDependencies: true,
                includeTypes: false,
            }],
        },
    },

    // Import guards. Each file gets one block, so its no-restricted-imports entry carries every group that
    // applies to it: in flat config a later block's options for a rule replace an earlier block's, so two
    // blocks setting the rule on the same file would leave only the last one's groups in force.
    // scripts/__tests__/eslint-guards.spec.ts lints probe imports to prove each group still applies.
    {
        name: "flip-ui/restricted-imports/production",
        files: ["src/**/*.ts", "src/**/*.vue"],
        ignores: [...TEST_FILES, COGNITO_PROVIDER, ...COGNITO_PROVIDER_SPECS, DEMO_BANNER],
        rules: restrictImports(AMPLIFY, MIRAGE),
    },
    {
        name: "flip-ui/restricted-imports/tests",
        files: TEST_FILES,
        ignores: COGNITO_PROVIDER_SPECS,
        rules: restrictImports(AMPLIFY),
    },
    {
        name: "flip-ui/restricted-imports/cognito-provider",
        files: [COGNITO_PROVIDER],
        rules: restrictImports(MIRAGE),
    },
    {
        name: "flip-ui/restricted-imports/demo-banner",
        files: [DEMO_BANNER],
        rules: restrictImports(AMPLIFY, MOCK_SERVERS),
    },
);
