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

import { readdirSync } from "node:fs";
import path from "node:path";

import { ESLint, type Linter } from "eslint";

// Runs the import guards through the real eslint.config.mjs, so a config change that stops a guard
// applying to a file (such as a later block replacing a rule's options) fails here: the probes lint
// imports as if they sat at a path, and the sweep checks the resolved config of every src/ file.
const ROOT = path.resolve(__dirname, "../..");
const eslint = new ESLint({ cwd: ROOT });

const AMPLIFY = /FLIP#919/;
const MIRAGE = /Mirage must not be statically imported/;

const COGNITO_PROVIDER = "src/auth/cognito-provider.ts";
const COGNITO_PROVIDER_SPECS = [
    "src/auth/__tests__/cognito-provider.spec.ts",
    "src/auth/__tests__/cognito-provider.wiring.spec.ts"
];
const DEMO_BANNER = "src/demo/DemoBanner.vue";

async function importErrors(filePath: string, statement: string): Promise<string[]> {
    const code = filePath.endsWith(".vue") ? `<script setup lang="ts">\n${statement}\n</script>\n` : `${statement}\n`;
    const [result] = await eslint.lintText(code, { filePath });
    const fatal = result.messages.filter((message) => message.fatal);
    if (fatal.length > 0) throw new Error(`${filePath} did not parse: ${fatal[0].message}`);

    return result.messages
        .filter((message) => message.ruleId === "no-restricted-imports" || message.ruleId === "no-restricted-syntax")
        .map((message) => message.message);
}

const staticImport = (specifier: string) => `import "${specifier}";`;
const dynamicImport = (specifier: string) => `void import("${specifier}");`;

describe("the Amplify guard (FLIP#919)", () => {
    it.each([
        ["src/store/probe.ts", "@aws-amplify/core"],
        ["src/store/probe.ts", "@aws-amplify/auth"],
        ["src/store/probe.ts", "aws-amplify"],
        ["src/main.ts", "@aws-amplify/core"],
        ["src/components/Probe/AiProbe.vue", "@aws-amplify/auth"],
        [DEMO_BANNER, "@aws-amplify/core"],
        ["src/store/__tests__/probe.spec.ts", "@aws-amplify/core"],
        ["src/unit-tests/pages/probe.spec.ts", "@aws-amplify/auth"],
        ["src/auth/__tests__/cognito-provider-probe.spec.ts", "@aws-amplify/auth"]
    ])("refuses %s importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, staticImport(specifier))).toEqual([expect.stringMatching(AMPLIFY)]);
    });

    it.each([
        ["src/store/probe.ts", "@aws-amplify/auth"],
        ["src/store/probe.ts", "aws-amplify"],
        ["src/pages/probe.vue", "@aws-amplify/core"],
        [DEMO_BANNER, "@aws-amplify/auth"],
        ["src/store/__tests__/probe.spec.ts", "@aws-amplify/core"]
    ])("refuses %s dynamically importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, dynamicImport(specifier))).toEqual([expect.stringMatching(AMPLIFY)]);
    });

    it("refuses a dynamic import written as a template literal", async () => {
        expect(await importErrors("src/store/probe.ts", "void import(`@aws-amplify/auth`);"))
            .toEqual([expect.stringMatching(AMPLIFY)]);
    });

    it.each([
        [COGNITO_PROVIDER, staticImport("@aws-amplify/core")],
        [COGNITO_PROVIDER, staticImport("@aws-amplify/auth")],
        [COGNITO_PROVIDER, dynamicImport("@aws-amplify/auth")],
        ...COGNITO_PROVIDER_SPECS.map((spec) => [spec, staticImport("@aws-amplify/auth")])
    ])("allows %s: %s", async (filePath, statement) => {
        expect(await importErrors(filePath, statement)).toEqual([]);
    });
});

describe("the static Mirage guard (FLIP#1041)", () => {
    it.each([
        ["src/main.ts", "miragejs"],
        ["src/store/probe.ts", "pretender"],
        ["src/store/probe.ts", "../../mocks/demo/capture-window"],
        ["src/components/Probe/AiProbe.vue", "miragejs"],
        [COGNITO_PROVIDER, "miragejs"],
        [DEMO_BANNER, "miragejs"],
        [DEMO_BANNER, "../../mocks/demo-server"],
        [DEMO_BANNER, "../../mocks/demo-server.ts"],
        [DEMO_BANNER, "../../mocks/demo/registry"],
        [DEMO_BANNER, "../../mocks/demo/roster.json"]
    ])("refuses %s importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, staticImport(specifier))).toEqual([expect.stringMatching(MIRAGE)]);
    });

    it("allows DemoBanner.vue its capture-window constants", async () => {
        expect(await importErrors(DEMO_BANNER, staticImport("../../mocks/demo/capture-window"))).toEqual([]);
    });

    it("allows the demo mock server's dynamic import()", async () => {
        expect(await importErrors("src/main.ts", dynamicImport("../mocks/demo-server"))).toEqual([]);
    });
});

describe("every tracked src/ file", () => {
    interface Guards { amplify: boolean, dynamicAmplify: boolean, mirage: boolean }

    async function guardsFor(file: string): Promise<Guards> {
        const config: Linter.Config = await eslint.calculateConfigForFile(file);
        const imports = config.rules?.["no-restricted-imports"];
        const syntax = config.rules?.["no-restricted-syntax"];
        const groups: string[][] = Array.isArray(imports)
            ? (imports[1] as { patterns: { group: string[] }[] }).patterns.map((pattern) => pattern.group)
            : [];
        const selectors: string[] = Array.isArray(syntax)
            ? syntax.slice(1).map((entry) => (entry as { selector: string }).selector)
            : [];

        return {
            amplify: groups.some((group) => group.includes("@aws-amplify/*")),
            dynamicAmplify: selectors.some((selector) => selector.includes("aws-amplify")),
            mirage: groups.some((group) => group.includes("**/mocks/**"))
        };
    }

    const isSpec = (file: string) => /\.spec\.ts$|\/__tests__\/|^src\/unit-tests\//.test(file);
    // From the tree, not git: `make unit_test` runs this in the flip-ui container, which mounts flip-ui/ without .git.
    const files = readdirSync(path.join(ROOT, "src"), { recursive: true, encoding: "utf8" })
        .filter((file) => /\.(ts|vue)$/.test(file))
        .map((file) => `src/${file.split(path.sep).join("/")}`)
        .sort();

    it("finds the source tree", () => {
        expect(files.length).toBeGreaterThan(100);
        expect(files).toContain(COGNITO_PROVIDER);
        expect(files).toContain(DEMO_BANNER);
    });

    it("bars Amplify, static and dynamic, everywhere but the Cognito provider and its specs", async () => {
        const unguarded: string[] = [];
        for (const file of files) {
            if (file === COGNITO_PROVIDER || COGNITO_PROVIDER_SPECS.includes(file)) continue;
            const guards = await guardsFor(file);
            if (!guards.amplify || !guards.dynamicAmplify) unguarded.push(file);
        }
        expect(unguarded).toEqual([]);
    });

    it("bars static Mirage in all production source but DemoBanner.vue", async () => {
        const unguarded: string[] = [];
        for (const file of files) {
            if (isSpec(file) || file === DEMO_BANNER) continue;
            if (!(await guardsFor(file)).mirage) unguarded.push(file);
        }
        expect(unguarded).toEqual([]);
    });
});
