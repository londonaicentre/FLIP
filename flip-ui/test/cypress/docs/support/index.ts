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

// Docs-suite support entry. Loads the same commands and global intercepts as
// the functional suite, then layers the demo cursor + pacing on top.

import "../../support/commands";
import "../../support/globalIntercepts";
import "cypress-localstorage-commands";
import "./demoCursor";

// Cypress headless captures the whole runner window (command-log sidebar,
// URL bar, AUT iframe) into the recorded mp4 rather than the AUT viewport only.
// This injects CSS into the runner document to hide the command-log sidebar,
// but its selectors target the runner's internal DOM and no longer match it:
// the sidebar is still in the 15.21.2 and 16.5.1 recordings. What keeps it out
// of the GIFs is the AUT crop in scripts/videos-to-gifs.sh.
//
// Cypress is pinned to an exact version in package.json so that a bump is
// deliberate: before bumping it, re-run docs:record and check that the crop
// still frames the app alone (the probe command is in videos-to-gifs.sh).
before(() => {
    const top = window.parent;
    if (!top || !top.document || top.document.getElementById("docs-aut-fullbleed")) {
        return;
    }
    const style = top.document.createElement("style");
    style.id = "docs-aut-fullbleed";
    style.textContent = `
        .reporter-wrap, .reporter, [data-cy="reporter"],
        .specs-list-container, .specs-list,
        [data-cy="runnable-header"], .runnable-header,
        .toggle-specs-text, .reporter-running-row,
        body > div.toggle-specs-text {
            display: none !important;
        }
    `;
    top.document.head.appendChild(style);
});
