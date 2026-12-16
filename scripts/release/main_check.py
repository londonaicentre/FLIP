#!/usr/bin/env python3
# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Check the ``develop`` → ``main`` release PR is ready, and print what follows the merge (FLIP#1608).

``make release-main-check TAG=v0.13.0 [PR=<n>] [OWED=<file>]``

Read-only: opens, merges and approves nothing. It finds the open PR titled ``Release vX.Y.Z (develop → main)``
(or ``PR``) and fails unless GitHub reports it MERGEABLE, ``validate_branch_origin`` passed,
``check-version-bump`` passed whenever ``flip-utils/**`` changed (it runs only then), the release-notes
preview comment is present, and ``docs/docs-gifs-release.json`` pins the docs GIFs of this version. It then
prints the after-merge checklist, with a re-seed step when the release moves the trust-data pin
(``trust/.data_version``): nothing re-seeds a trust that already holds data (FLIP#2111). With no such PR it
prints the ``gh pr create`` command to open one, its body carrying the checklist and the owed after-merge
items (one per line in ``OWED``).
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_lib import REPO, ReleaseError, git, parse_tag  # noqa: E402

PREVIEW_MARKER = "<!-- release-notes-preview -->"  # pr-release-notes-preview.yml
ORIGIN_WORKFLOW = "Validate PR Source Branch"  # validate_branch_origin.yml
VERSION_WORKFLOW = "Check version bump for PR to main"  # check-version-bump.yml, only on flip-utils/** changes
DATA_VERSION = "trust/.data_version"  # the trust-data pin, a tag on londonaicentre/trust-data
DOCS_GIFS_PIN = "docs/docs-gifs-release.json"  # the docs GIFs the release ships (freeze_docs_gifs.py)


def title(tag: str) -> str:
    """The release PR's title."""
    return f"Release {tag} (develop → main)"


def after_merge(tag: str, data_version: str | None = None) -> list[str]:
    """What happens after the merge, in order (the skill's *After the bump PR merges*).

    ``data_version`` is the trust-data pin the release moves to, when it moves one.
    """
    steps = [
        "Merge with a **merge commit** — never squash or rebase.",
        "Two prod Terraform applies follow: the push apply at `sha-<short7>`, then `release.yml`'s apply at "
        f"`{tag}` once every image build is green. Either can hold on the FL gate; only the user attests "
        "`fl_quiesced`.",
        "Nothing merges to `main` until the release apply has run.",
        f"Check the Release page, GHCR `:{tag}` on every image the release builds publish, PyPI if flip-utils was "
        f"bumped, and that prod `/api/health` reports `{tag}`.",
        "Check that the release apply's *Publish flip-ui (prod)* jobs passed (#1186). The same run publishes the "
        "public demo to its own host (#2012): open the live demo host (`DEMO_SITE_URL`) and see that it loads.",
        "Sites upgrade themselves: point operators to *Site upgrade* and "
        "`docs/source/sys-admin/admin-upgrading-sites.rst`.",
    ]
    if data_version:
        steps.append(
            f"The trust-data pin moves to `{data_version}`, and nothing re-seeds a trust that already holds data "
            "(FLIP#2111). Once each sample-data trust runs the release, re-seed it with the projects it holds: "
            '`make -C trust seed KIT=<CODE> PROJECTS="…" CLEAR=1` on Compose (`seed-trusts … CLEAR=1` for the '
            "dev pair), `make -C trust/deploy/helm reseed KIT=<CODE>` on Kubernetes, `make seed RESEED=1` from "
            "an EC2 node's root. That covers the staging pool and the production sample-data sites, whose "
            "operators get the command with the release. A cut that changed a project's person ids needs "
            "`CLEAN=all` or an unseed first, as the bump PR says."
        )
    return steps


def _passed(rollup: list[dict], workflow: str) -> bool | None:
    """Whether a workflow's checks all succeeded; None when it did not run."""
    runs = [c for c in rollup if c.get("workflowName") == workflow]
    if not runs:
        return None
    return all((c.get("conclusion") or c.get("state")) in ("SUCCESS", "NEUTRAL", "SKIPPED") for c in runs)


def problems(pr: dict, flip_utils_changed: bool) -> list[str]:
    """Why the PR is not ready to merge (empty when it is), from ``gh pr view --json`` output."""
    out = []
    if pr.get("baseRefName") != "main" or pr.get("headRefName") != "develop":
        out.append(f"#{pr['number']} is {pr.get('headRefName')} → {pr.get('baseRefName')}, not develop → main")
    if pr.get("mergeable") != "MERGEABLE":
        out.append(f"GitHub reports #{pr['number']} as {pr.get('mergeable')}, not MERGEABLE")
    rollup = pr.get("statusCheckRollup") or []
    if not _passed(rollup, ORIGIN_WORKFLOW):
        out.append(f"'{ORIGIN_WORKFLOW}' (validate_branch_origin) has not passed")
    version = _passed(rollup, VERSION_WORKFLOW)
    if flip_utils_changed and not version:
        out.append(f"flip-utils changed, and '{VERSION_WORKFLOW}' (check-version-bump) has not passed")
    if version is False:
        out.append(f"'{VERSION_WORKFLOW}' (check-version-bump) failed")
    if not any(PREVIEW_MARKER in (c.get("body") or "") for c in pr.get("comments") or []):
        out.append("no release-notes preview comment yet (pr-release-notes-preview.yml)")
    return out


def docs_gifs_problem(tag: str, pin: str | None) -> str | None:
    """Why the docs GIFs pin (``DOCS_GIFS_PIN``'s text, None when absent) does not fit ``tag``, if it does not."""
    if pin is None:
        return f"{DOCS_GIFS_PIN} is missing: run `make release-prepare` (or freeze_docs_gifs.py) on the bump PR"
    version = json.loads(pin).get("version")
    if version != tag.removeprefix("v"):
        return f"{DOCS_GIFS_PIN} pins the docs GIFs of {version}, not {tag}: run freeze_docs_gifs.py on develop"
    return None


def develop_docs_gifs_pin() -> str | None:
    """``DOCS_GIFS_PIN`` as develop has it, or None when develop has none."""
    try:
        return git("show", f"origin/develop:{DOCS_GIFS_PIN}")
    except subprocess.CalledProcessError:
        return None


def create_command(tag: str, owed: list[str], data_version: str | None = None) -> str:
    """The ``gh pr create`` command that opens the release PR, with its body skeleton."""
    lines = [
        "## Summary",
        "",
        f"Release {tag}: merges `develop` into `main`. The bump PR, its notes and the *Release checks* evidence "
        "were reviewed on `develop`.",
        "",
        "## Merge and after",
        "",
        *(f"- [ ] {step}" for step in after_merge(tag, data_version)),
        *(f"- [ ] {item}" for item in owed),
    ]
    body = "\n".join(lines)
    return (
        f"gh pr create --base main --head develop --label release --title {shlex.quote(title(tag))}"
        f" --body {shlex.quote(body)}"
    )


def find_pr(tag: str) -> str | None:
    """The open develop → main PR carrying the release title."""
    out = subprocess.run(
        ["gh", "pr", "list", "--base", "main", "--head", "develop", "--state", "open", "--json", "number,title"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return next((str(p["number"]) for p in json.loads(out or "[]") if p["title"] == title(tag)), None)


def view(pr: str) -> dict:
    """The PR fields the checks read."""
    fields = "number,title,baseRefName,headRefName,mergeable,statusCheckRollup,comments"
    out = subprocess.run(
        ["gh", "pr", "view", pr, "--json", fields], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out)


def develop_changes(path: str) -> bool:
    """Whether develop changes ``path`` relative to main, as last fetched."""
    return bool(git("diff", "--name-only", "origin/main", "origin/develop", "--", path))


def data_version_moved() -> str | None:
    """The trust-data pin develop moves ``main`` to, or None when the release keeps the pin."""
    return git("show", f"origin/develop:{DATA_VERSION}").strip() if develop_changes(DATA_VERSION) else None


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--pr", default="")
    parser.add_argument("--owed", default="", help="file with one owed after-merge item per line")
    a = parser.parse_args(argv)
    try:
        parse_tag(a.tag)
        owed = [line.strip() for line in Path(a.owed).read_text().splitlines() if line.strip()] if a.owed else []
        git("fetch", "--quiet", "origin", "main", "develop")
        data_version = data_version_moved()
        number = a.pr or find_pr(a.tag)
        if not number:
            print(f"No open PR titled '{title(a.tag)}'. To open it (only when asked to):\n")
            print(create_command(a.tag, owed, data_version))
            return 1
        found = problems(view(number), develop_changes("flip-utils/"))
        gifs = docs_gifs_problem(a.tag, develop_docs_gifs_pin())
        if gifs:
            found.append(gifs)
        for line in found:
            print(f"  ✗ {line}")
        if found:
            print(f"❌ #{number} is not ready to merge")
            return 1
        print(f"✅ #{number} is ready. Merging is the user's call. After the merge:")
        for i, step in enumerate([*after_merge(a.tag, data_version), *owed], 1):
            print(f"  {i}. {step}")
    except (ReleaseError, subprocess.CalledProcessError, OSError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
