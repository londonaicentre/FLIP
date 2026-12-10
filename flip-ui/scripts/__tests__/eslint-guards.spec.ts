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

import path from "node:path";

import { ESLint } from "eslint";

// Lints a probe import as if it sat at each path, through the real eslint.config.mjs, so a config change
// that stops a guard applying to a file (such as a later block replacing a rule's options) fails here.
const eslint = new ESLint({ cwd: path.resolve(__dirname, "../..") });

const AMPLIFY = /FLIP#919/;
const MIRAGE = /Mirage must not be statically imported/;

async function importErrors(filePath: string, specifier: string): Promise<string[]> {
    const importLine = `import "${specifier}";\n`;
    const code = filePath.endsWith(".vue") ? `<script setup lang="ts">\n${importLine}</script>\n` : importLine;
    const [result] = await eslint.lintText(code, { filePath });
    const fatal = result.messages.filter((message) => message.fatal);
    if (fatal.length > 0) throw new Error(`${filePath} did not parse: ${fatal[0].message}`);

    return result.messages
        .filter((message) => message.ruleId === "no-restricted-imports")
        .map((message) => message.message);
}

describe("the Amplify guard (FLIP#919)", () => {
    it.each([
        ["src/store/probe.ts", "@aws-amplify/core"],
        ["src/store/probe.ts", "@aws-amplify/auth"],
        ["src/store/probe.ts", "aws-amplify"],
        ["src/main.ts", "@aws-amplify/core"],
        ["src/components/Probe/AiProbe.vue", "@aws-amplify/auth"],
        ["src/demo/DemoBanner.vue", "@aws-amplify/core"],
        ["src/store/__tests__/probe.spec.ts", "@aws-amplify/core"],
        ["src/unit-tests/pages/probe.spec.ts", "@aws-amplify/auth"]
    ])("refuses %s importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, specifier)).toEqual([expect.stringMatching(AMPLIFY)]);
    });

    it.each([
        ["src/auth/cognito-provider.ts", "@aws-amplify/core"],
        ["src/auth/cognito-provider.ts", "@aws-amplify/auth"],
        ["src/auth/__tests__/cognito-provider.spec.ts", "@aws-amplify/auth"],
        ["src/auth/__tests__/cognito-provider.wiring.spec.ts", "@aws-amplify/core"]
    ])("allows %s importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, specifier)).toEqual([]);
    });
});

describe("the static Mirage guard (FLIP#1041)", () => {
    it.each([
        ["src/main.ts", "miragejs"],
        ["src/store/probe.ts", "pretender"],
        ["src/store/probe.ts", "../../mocks/server"],
        ["src/store/probe.ts", "../../mocks/demo/capture-window"],
        ["src/components/Probe/AiProbe.vue", "miragejs"],
        ["src/auth/cognito-provider.ts", "miragejs"],
        ["src/demo/DemoBanner.vue", "miragejs"],
        ["src/demo/DemoBanner.vue", "../../mocks/demo-server"]
    ])("refuses %s importing %s", async (filePath, specifier) => {
        expect(await importErrors(filePath, specifier)).toEqual([expect.stringMatching(MIRAGE)]);
    });

    it("allows DemoBanner.vue its capture-window constants", async () => {
        expect(await importErrors("src/demo/DemoBanner.vue", "../../mocks/demo/capture-window")).toEqual([]);
    });
});
