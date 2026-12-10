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

/**
 * Fails a NON-demo build whose output still carries the public demo register or
 * the MirageJS mock stack.
 *
 * scripts/check-build-flags.mjs inspects the *environment* — it proves the
 * build was invoked without VITE_DEMO. This script inspects the *artefact*,
 * which is the thing actually published. The two are not equivalent: the demo
 * register once shipped inside the public production entry chunk from a build
 * whose environment was entirely clean, because the branch guarding it was a
 * cross-module const that rolldown could not fold away (FLIP#794 review). Only
 * an output check catches that class of regression. The Mirage sentinels guard
 * the same class for the demo mock server itself: the `flip-ui/restricted-imports/*`
 * lint blocks stop a static re-import at source, but only this check would see
 * a folded branch that stops folding.
 *
 * Runs from `postbuild:deploy`, i.e. on exactly the build `make deploy-ui`
 * publishes to the production CloudFront origin. `postbuild:demo` runs it the
 * other way round, with `--expect-present`: the demo bundle must carry every
 * sentinel, so a needle that no longer matches what the demo emits (a renamed
 * log line, a re-recorded fixture) fails there instead of passing every deploy
 * build vacuously.
 *
 * Usage: node scripts/assert-no-demo-artefacts.mjs [distDir]
 *        node scripts/assert-no-demo-artefacts.mjs --expect-present [demoDistDir]
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const UI_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const ROSTER = join(UI_ROOT, "mocks/demo/roster.json");

/** The demo roster, read from its one source rather than duplicated. */
function roster() {
    try {
        return JSON.parse(readFileSync(ROSTER, "utf8"));
    }
    catch (error) {
        throw new Error(
            `Could not read ${relative(UI_ROOT, ROSTER)} (${error.message}). Update this script together with it; `
            + "do not delete the check."
        );
    }
}

/**
 * The demo viewer's user id, read from the roster so a change there cannot leave
 * this check asserting on a value nothing emits any more.
 */
export function demoUserId() {
    return roster().user.id;
}

/**
 * Strings that must not appear in a deploy build, each standing in for one
 * class of leaked content: recorded register data, the demo boot branch, or the
 * Mirage/Pretender library code itself.
 */
export function sentinels() {
    return [
        {
            label: "demo viewer user id (a Cognito sub shape)",
            needle: demoUserId()
        },
        {
            label: "recorded OMOP cohort SQL",
            needle: "WITH project_images AS"
        },
        {
            label: "demo roster site id",
            needle: roster().sites[0].id
        },
        {
            label: "demo-mode boot branch",
            needle: "Running in FLIP demo mode"
        },
        // Mirage itself, not just the register: a bundle can ship
        // Mirage/Pretender without any register data (miragejs patches
        // Error.prototype at module scope, so rolldown keeps any module that
        // imports it). These literals live in the libraries' own code and
        // survive minification.
        {
            label: "MirageJS library code",
            needle: "Mirage: Passthrough request for "
        },
        {
            label: "Pretender library code",
            needle: "Pretender intercepted"
        }
    ];
}

function walk(dir) {
    const out = [];

    for (const entry of readdirSync(dir)) {
        const full = join(dir, entry);

        if (statSync(full).isDirectory()) {
            out.push(...walk(full));
        }
        else {
            out.push(full);
        }
    }

    return out;
}

/**
 * Scan `distDir` and return every sentinel occurrence found.
 *
 * @returns {{ file: string, label: string, needle: string }[]} empty when clean.
 */
export function scan(distDir) {
    // Text formats only: a leak has to be readable to be a leak, and hashing
    // every font/image wastes the budget this check is meant to fit inside.
    const scannable = walk(distDir).filter(f => /\.(js|mjs|cjs|css|html|json|map|txt)$/i.test(f));
    if (scannable.length === 0) {
        // An empty build output must not pass vacuously: nothing scanned is
        // nothing proven (the Ark+ review's residual, FLIP#1746).
        throw new Error(`no scannable build output under ${distDir}`);
    }
    const hits = [];

    for (const file of scannable) {
        const content = readFileSync(file, "utf8");

        for (const { label, needle } of sentinels()) {
            if (content.includes(needle)) {
                hits.push({
                    file: relative(UI_ROOT, file),
                    label,
                    needle
                });
            }
        }
    }

    return {
        hits,
        scanned: scannable.length
    };
}

export function runCli(argv, io) {
    if (argv[0] === "--expect-present") {
        return expectPresent(resolve(UI_ROOT, argv[1] ?? "dist-demo"), io);
    }

    const distDir = resolve(UI_ROOT, argv[0] ?? "dist");
    let result;

    try {
        result = scan(distDir);
    }
    catch {
        io.error(`assert-no-demo-artefacts: ERROR — no build output at ${distDir}`);
        io.exit(1);

        return 1;
    }

    if (result.hits.length > 0) {
        io.error("assert-no-demo-artefacts: FAILED — demo/mock artefacts found in a non-demo build.\n");

        for (const { file, label, needle } of result.hits) {
            io.error(`  ${file}\n    ${label}: ${JSON.stringify(needle)}`);
        }

        io.error(
            "\nThis output is published unauthenticated to the production CloudFront origin.\n"
            + "Cause is almost always a mock branch guarded by a value rolldown cannot fold at\n"
            + "build time — gate on the `import.meta.env.VITE_DEMO === \"true\"` literal in\n"
            + "the same module, never on a const imported from another one — or a\n"
            + "static import of a mock server, which the flip-ui/restricted-imports/* lint\n"
            + "blocks flag at source. See src/main.ts.\n"
        );
        io.exit(1);

        return 1;
    }

    io.log(
        `assert-no-demo-artefacts: OK — ${sentinels().length} sentinels absent from `
        + `${result.scanned} files in ${relative(UI_ROOT, distDir)}/`
    );

    return 0;
}

/**
 * The demo bundle is the one build that must carry every sentinel. A sentinel
 * missing here no longer matches anything the app emits, so its absence from a
 * deploy build proves nothing: fail until it is updated.
 */
function expectPresent(distDir, io) {
    let result;

    try {
        result = scan(distDir);
    }
    catch {
        io.error(`assert-no-demo-artefacts: ERROR — no demo build output at ${distDir}`);
        io.exit(1);

        return 1;
    }

    const found = new Set(result.hits.map(hit => hit.needle));
    const missing = sentinels().filter(({ needle }) => !found.has(needle));

    if (missing.length > 0) {
        io.error(
            `assert-no-demo-artefacts: FAILED — ${missing.length} sentinel(s) absent from the demo build `
            + `in ${relative(UI_ROOT, distDir)}/. A sentinel the demo does not emit cannot catch a leak:\n`
        );

        for (const { label, needle } of missing) {
            io.error(`  ${label}: ${JSON.stringify(needle)}`);
        }

        io.error("\nUpdate sentinels() in scripts/assert-no-demo-artefacts.mjs to match what the demo emits.\n");
        io.exit(1);

        return 1;
    }

    io.log(
        `assert-no-demo-artefacts: OK — all ${sentinels().length} sentinels present in `
        + `${result.scanned} files in ${relative(UI_ROOT, distDir)}/`
    );

    return 0;
}

// Bootstrap: only when invoked directly, so importing this module from a spec
// never scans or exits. Mirrors check-build-flags.mjs.
/* v8 ignore start */
const invokedDirectly =
    process.argv[1] !== undefined &&
    import.meta.url === pathToFileURL(process.argv[1]).href;

if (invokedDirectly) {
    runCli(process.argv.slice(2), {
        log: (msg) => console.log(msg),
        error: (msg) => console.error(msg),
        exit: (code) => process.exit(code)
    });
}
/* v8 ignore stop */
