#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["huggingface_hub>=1.6"]
#
# [tool.uv]
# exclude-newer = "3 days"
# ///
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
"""Pin the docs GIFs a release ships: the dataset commit, in ``docs/docs-gifs-release.json`` (FLIP#1547, #2629).

``make release-prepare`` runs this after the version bump, so the pin lands in the release PR and is reviewed with
the notes. Every recording on the dataset's ``main`` carries a manifest naming the commit it was recorded from; the
release gets the newest recording whose commit it contains. ``fetch_docs_gifs.py`` reads the pin when ReadTheDocs
builds that release. The dataset is public, so no token is needed: a release writes nothing to Hugging Face.

Releases up to v0.19.0 were tagged ``vX.Y.Z`` on the dataset instead, and their builds still read those tags.
Hugging Face refuses to create a tag with a trusted-publishing token, which is why the pin moved into git.

Usage (in a full clone, at the commit being released)::

    uv run docs/scripts/freeze_docs_gifs.py [--release-commit HEAD]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from huggingface_hub import HfApi
from huggingface_hub.errors import EntryNotFoundError

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REPO = os.environ.get("FLIP_DOCS_GIFS_REPO", "londonaicentre/docs-gifs")
MANIFEST_NAME = "manifest.json"
PIN = REPO_ROOT / "docs" / "docs-gifs-release.json"


def release_version(pyproject: Path = REPO_ROOT / "pyproject.toml") -> str:
    """The version ``release.yml`` tags this release with, from the same file."""
    return tomllib.loads(pyproject.read_text())["project"]["version"]


def contains(release_commit: str, commit: str) -> bool:
    """Whether ``commit`` is in the history of ``release_commit``."""
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, release_commit], cwd=REPO_ROOT, capture_output=True
    )
    return result.returncode == 0


def shipped_recording(api: HfApi, repo: str, release_commit: str) -> tuple[str, str] | None:
    """The dataset commit and source commit of the newest recording on ``main`` the release contains, if any."""
    for commit in api.list_repo_commits(repo, repo_type="dataset"):
        try:
            manifest = api.hf_hub_download(repo, MANIFEST_NAME, repo_type="dataset", revision=commit.commit_id)
        except EntryNotFoundError:
            continue  # the dataset's first commits predate the manifest
        source = json.loads(Path(manifest).read_text())["source_commit"]
        if contains(release_commit, source):
            return commit.commit_id, source
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release-commit", default="HEAD", help="the commit being released")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--out", type=Path, default=PIN)
    args = parser.parse_args(argv)

    found = shipped_recording(HfApi(), args.repo, args.release_commit)
    if found is None:
        raise SystemExit(f"❌ no recording on {args.repo} was made from a commit in {args.release_commit}")
    commit, source = found
    pin = {"version": release_version(), "dataset_commit": commit, "source_commit": source}
    args.out.write_text(json.dumps(pin, indent=2) + "\n")
    print(f"✅ v{pin['version']} ships {args.repo}@{commit[:10]} (recorded from {source[:7]}): {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
