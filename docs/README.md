<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# Documentation

Sphinx source for the FLIP documentation published on Read the Docs. The Python API pages are generated from docstrings with [sphinx-autoapi](https://sphinx-autoapi.readthedocs.io/en/latest/).

## Prerequisites

- [uv](https://docs.astral.sh/uv/) — installs the pinned Sphinx toolchain from `pyproject.toml` / `uv.lock`.
- graphviz (`dot` on PATH, e.g. `apt-get install graphviz`). At build time `source/conf.py` renders the Central Hub
  AWS diagrams from `../deploy/aws/architecture/central_hub.py`, and the build fails without graphviz.
  Read the Docs installs it through `build.apt_packages`.
- Network access to `huggingface.co` and `*.hf.co`. The user-guide GIFs are not tracked in git (FLIP#1236).
  `source/conf.py` fetches them from the public dataset `aicentreflip/docs-gifs` into the gitignored
  `source/assets/generated/gifs/` and verifies every file. The build fails if it cannot fetch them.
  - A normal build takes the newest recording.
  - A release build takes that release's own set (FLIP#1547).
  - A repeat build downloads only what changed.

To build without graphviz or network access, see [Text-only build](#text-only-build).

## Build

From the repository root:

```bash
make -C docs clean
make -C docs docs
```

From inside `docs/`, run `make clean` and then `make docs`.

### Text-only build

On a host without graphviz or network access, skip the diagrams, the GIF fetch, or both:

```bash
FLIP_DOCS_SKIP_DIAGRAMS=1 FLIP_DOCS_SKIP_GIF_FETCH=1 make -C docs docs
```

- `FLIP_DOCS_SKIP_DIAGRAMS=1`: the two Central Hub deployment pages then warn about their missing images.
- `FLIP_DOCS_SKIP_GIF_FETCH=1`: the user-guide pages then warn about their missing images.

## Tests

```bash
make -C docs test
```

Runs the GIF fetcher, publisher and release-tagger suites.

## Building the documentation

The ReadTheDocs site is Sphinx over `docs/`; build it locally with `make -C docs docs` (see
[`docs/README.md`](README.md)). Two things about that build are easy to trip over:

- It needs **graphviz** (`dot` on PATH). `docs/source/conf.py` renders the Central Hub AWS diagrams from
  `deploy/aws/architecture/central_hub.py` at build time — no PNG is committed for the site — and
  fails loudly without it. `FLIP_DOCS_SKIP_DIAGRAMS=1 make -C docs docs` gives a text-only build on a host
  without graphviz. ReadTheDocs and the docs CI job install graphviz themselves.
- Those diagrams are **drift-guarded against the Terraform**: `deploy/aws/tests/test_architecture_diagram.py`
  fails when a drawn resource disappears from the `.tf` files or a load-bearing one (an ECS service, bucket,
  load balancer, …) is added without being drawn. A Terraform change of that kind updates
  `TERRAFORM_ADDRESSES` in the script in the same PR, then `make aws-diagram` refreshes the two committed
  copies the AWS README embeds.
- It needs **network access to huggingface.co** (and `*.hf.co`). The user-guide GIFs are not tracked in git
  (FLIP#1236): `conf.py` fetches them from the public dataset `aicentreflip/docs-gifs` into the gitignored
  `docs/source/assets/generated/gifs/`, verifying every file against the published manifest, and fails loudly
  if it cannot. A repeat build downloads only what changed.
  `FLIP_DOCS_SKIP_GIF_FETCH=1 make -C docs docs` builds text-only offline (the user-guide pages then warn
  about their missing images). See "Documentation GIFs" below.

## Documentation GIFs

The animated walkthroughs in the user guides (`docs/source/user-guides/*.rst` and
`docs/source/sys-admin/admin-project-and-user-management.rst`) are Cypress recordings of the UI against a
fully mocked backend. **They are not tracked in git** (FLIP#1236 — 65 MB that re-recording rewrote on every
run was 95% of a clone). Instead:

- `.github/workflows/regenerate_docs_gifs.yml` runs on every push to `develop` that touches `flip-ui/src/**`,
  the Cypress docs harness (`flip-ui/test/cypress/docs/**`, `cypress.docs.config.ts`,
  `scripts/videos-to-gifs.sh`) or the workflow itself, or by hand via *Run workflow*: its `record` job mints
  the version `YYYYMMDDTHHMMSSZ-<sha7>`, records the demo specs under
  `flip-ui/test/cypress/docs/<category>/<name>.spec.ts` and converts each video to
  `docs/source/assets/generated/gifs/<category>/<name>.gif` with `ffmpeg`; its `publish` job — **`develop`
  only**; a dispatch from a branch records without publishing — publishes that directory to the public Hugging
  Face dataset [`aicentreflip/docs-gifs`](https://huggingface.co/datasets/aicentreflip/docs-gifs) as **one
  commit on its `main`** (`docs/scripts/publish_docs_gifs.py`) and checks it resolves anonymously. Nothing
  comes back to git and nothing needs approving (FLIP#1547).
- The docs build (`make -C docs docs`, the docs CI job, ReadTheDocs) fetches at build time
  (`docs/scripts/fetch_docs_gifs.py`, called from `docs/source/conf.py`, see "Building the documentation"):
  `latest`, PR previews and local builds get the newest recording; a release version gets the set it shipped.
- **Each release freezes its GIFs**: `release.yml`'s `docs-gifs` job tags the newest recording the release
  contains as `vX.Y.Z` on the dataset (`docs/scripts/freeze_docs_gifs.py`) before it pushes the git tag, so
  that release's docs, and git `main`'s, keep showing them. Release tags are never moved or deleted.
- **GIFs CI cannot record** (the MONAI Label walkthrough needs a live trust) are listed in
  `docs/scripts/live-recorded-gifs.txt`, with each one's sha256, instead of having a spec. Recorded by hand,
  they go to the dataset branch of the PR that pins them, which that PR's ReadTheDocs preview then shows (see
  "Publishing by hand"). The next CI publish after that PR merges fetches the pinned bytes from its `pr-<N>`;
  every later one carries them forward unchanged from `main`. Only CI writes the dataset's `main`; delete
  the dataset branch `pr-<N>` (not the git branch) once `main`'s manifest lists the pinned sha256.

### Adding a new GIF

Authoring is two-step, because a PR cannot ship the GIF itself:

1. Add the demo spec `flip-ui/test/cypress/docs/<category>/<name>.spec.ts` (the filename maps 1:1 to the GIF;
   reuse the functional suite's fixtures and `globalIntercepts`, and layer the cursor overlay from
   `flip-ui/test/cypress/docs/support/demoCursor.ts` so the recording reads as visible user actions) and the
   figure `.. figure:: ../assets/generated/gifs/<category>/<name>.gif` in the rst. `make -C docs test` checks
   the two agree. Until the GIF is published, the docs build warns "image file not readable" for that one
   figure — expected, and deliberately not fatal.
2. Once the PR merges to `develop`, the workflow records and publishes everything, and the next `latest`
   build renders the new figure.

### Previewing locally

```bash
cd flip-ui
npm run docs:record   # records videos under test/cypress/videos/
npm run docs:gifs     # ffmpeg → docs/source/assets/generated/gifs/<category>/*.gif (requires ffmpeg on PATH)
FLIP_DOCS_SKIP_GIF_FETCH=1 make -C ../docs docs   # build on YOUR recordings, not the published ones
```

Without the skip flag the build restores the published bytes over any file that differs.

### Publishing by hand

Only for GIFs CI cannot record, and only to the dataset branch of your PR (the script refuses `main`). From a
laptop with an account that can write to the dataset, with the full set under
`docs/source/assets/generated/gifs/` (fetch the rest with `uv run docs/scripts/fetch_docs_gifs.py`, then add
yours) and each of yours pinned by its sha256 in `docs/scripts/live-recorded-gifs.txt`:

```bash
uvx --from 'huggingface_hub>=1.6' hf auth login
uv run docs/scripts/publish_docs_gifs.py --branch pr-<N> --source-commit "$(git rev-parse HEAD)" --dry-run
uv run docs/scripts/publish_docs_gifs.py --branch pr-<N> --source-commit "$(git rev-parse HEAD)"
```

Then rebuild the PR's ReadTheDocs preview. `--gifs-dir` points at a different tree; `FLIP_DOCS_GIFS_REPO` /
`FLIP_DOCS_GIFS_REVISION` (e.g. `pr-945`, `v0.12.0`) let a build read another dataset or another ref, mirroring
`HF_TRUST_DATA_REVISION`.
