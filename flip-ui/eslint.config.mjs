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

export default defineConfigWithVueTs(
    {
        name: "flip-ui/ignores",
        ignores: [
            "**/screenshotter.ts",
            "**/*.js",
            "**/test/ui/**",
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
        name: "flip-ui/globals",
        languageOptions: {
            globals: {
                defineProps: "readonly",
                withDefaults: "readonly",
                defineEmits: "readonly",
            },
        },
    },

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

    {
        // Auth-seam guard (FLIP#919). The UI's authentication is behind
        // `src/auth` (an `AuthProvider` per identity backend, selected from
        // `window.AUTH_BACKEND`); `@aws-amplify/*` is the Cognito provider's
        // private dependency. A second importer would tie the app back to
        // Cognito and silently break the Keycloak dev stack, so only the
        // Cognito provider — and its own specs — may reach the SDK. The plain
        // `aws-amplify` patterns stay so the umbrella package cannot come back
        // around the guard.
        name: "flip-ui/no-amplify-outside-provider",
        files: ["src/**/*.ts", "src/**/*.vue"],
        ignores: ["src/auth/cognito-provider.ts", "src/auth/__tests__/cognito-provider*.spec.ts"],
        rules: {
            "no-restricted-imports": ["error", {
                patterns: [{
                    group: ["aws-amplify", "aws-amplify/*", "@aws-amplify/*"],
                    message: "@aws-amplify/* is the Cognito provider's private dependency — go through "
                        + "getAuthProvider() from src/auth (FLIP#919).",
                }],
            }],
        },
    },

    {
        // Static-import guard for Mirage (FLIP#1041 review). `miragejs` is a
        // legitimate `dependency` — build:demo ships it — so the scoping rule above
        // cannot flag a static re-import from production source, which is exactly the
        // regression that put ~230 modules (Mirage, Pretender and all of lodash) in
        // the production entry chunk. Both mock servers must stay behind a dynamic
        // import() inside their folded branch (see the bootstrap() comment in
        // src/main.ts); this rule ignores dynamic imports, so those stay legal.
        // assert-no-demo-artefacts.mjs backstops this at the artefact level, where a
        // fold failure — the class no source lint can see — would land.
        name: "flip-ui/no-static-mirage",
        files: ["src/**/*.ts", "src/**/*.vue"],
        // src/demo/DemoBanner.vue is the one sanctioned exception — its own block follows.
        ignores: ["**/*.spec.ts", "**/__tests__/**", "src/unit-tests/**", "src/demo/DemoBanner.vue"],
        rules: {
            "no-restricted-imports": ["error", {
                patterns: [{
                    group: [
                        "miragejs",
                        "miragejs/*",
                        "pretender",
                        "pretender/*",
                        "**/mocks/**",
                    ],
                    message: "Mirage must not be statically imported from production source — load it via a "
                        + "dynamic import() inside a folded branch. See bootstrap() in src/main.ts.",
                }],
            }],
        },
    },

    {
        // The single sanctioned static import across the src/ <- mocks/ boundary.
        // src/demo/DemoBanner.vue reads EARLIEST_/LATEST_CAPTURE_DATE and PROJECT_COUNT
        // from mocks/demo/capture-window.ts — constants with no imports of its own, so it
        // cannot reach Mirage, and they are meant to ship in the demo bundle (see the
        // isDemoBuild comment in src/App.vue, and scripts/assert-no-demo-artefacts.mjs,
        // which keeps the demo roster out of every other build).
        //
        // The exception is scoped to the file that owns it rather than widened into the
        // group above, so the rule above stays a rule about the tree: every other src/
        // file importing anything under mocks/ — capture-window.ts included — is an error.
        // The narrower spellings are not available: these are gitignore-style patterns,
        // where excluding the mocks/demo directory also excludes its contents and "!"
        // cannot re-include a file whose parent directory is excluded.
        //
        // The mock servers stay barred here, so this exception cannot grow into one.
        name: "flip-ui/no-static-mirage-demo-banner",
        files: ["src/demo/DemoBanner.vue"],
        rules: {
            "no-restricted-imports": ["error", {
                patterns: [{
                    group: [
                        "miragejs",
                        "miragejs/*",
                        "pretender",
                        "pretender/*",
                        "**/mocks/server",
                        "**/mocks/demo-server",
                    ],
                    message: "Mirage must not be statically imported from production source — load it via a "
                        + "dynamic import() inside a folded branch. See bootstrap() in src/main.ts.",
                }],
            }],
        },
    },
);
