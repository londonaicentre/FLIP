# AGENTS.md — FLIP Documentation

## Documentation Index (read on demand)

| File | Topic |
|------|-------|
| `source/overview.rst` | Project overview, architecture, motivation |
| `source/components.rst` | Toctree of the component pages (Overview, Central Hub, FL nets, FL jobs, FL privacy, Trust APIs, OMOP, XNAT, PACS, Logging Stack) |
| `source/sys-admin.rst` | System administration: projects and users, user roles, platform support, upgrading sites, trust auto-upgrade, backup and restore |
| `source/user-guides.rst` | User-facing workflows and guides |
| `source/api-reference.rst` | Auto-generated Python reference (sphinx-autoapi) for `flip-utils` (`flip`), the hub (`flip_api`) and the three trust services; the REST endpoint table lives in `source/components/component-central-hub.rst` |
| `source/deploy-flip.rst` | Deployment section index: the Central Hub, a trust node, local development |
| `source/working-with-flip-apps.rst` | Building FL apps (FLARE / Flower) |
| `source/flip-workflow.rst` | End-to-end FLIP workflow |
| `source/faqs.rst` | Frequently asked questions |
| `source/glossary.rst` | Terminology definitions |
| `source/security.rst` | How FLIP addresses security at each layer (network, cloud estate, identity, clinical-data boundary, the FL process itself, storage/transport, supply chain) — written for partner trusts and information governance leads |
| `source/governance-and-compliance.rst` | Who decides what in FLIP and how the platform maps onto NHS assurance frameworks — written for information governance/Caldicott functions and research ethics committees; companion to `security.rst` |
| `source/paper.rst` | The FLIP paper (arXiv 2609.36001): citation, plus the guides reproducing its experiments under `source/paper/` (Ark+ fine-tuning, platform overhead) — the `Research` section of the `index.rst` toctree |
| `source/troubleshooting.rst` | Troubleshooting section index (symptom → cause → fix pages under `source/troubleshooting/`) |
| `source/release-notes.rst` | Where release notes live (GitHub Releases) and how releases are versioned |

## Sub-docs

| Directory | Topic |
|-----------|-------|
| `source/components/` | Per-component deep dives: `overview` (component map), `component-central-hub` (hub services, deployment-agnostic), `component-fl-nets` (nets, kit slots, scheduler, GPUs, quiesce), `component-fl-jobs` (job types, required files, config.json, meta.json, `flip.*` calls), `component-fl-privacy` (privacy filters, site policy, governance document), `component-trust-apis` (trust-api / imaging-api / data-access-api), OMOP, XNAT, PACS, logging stack |
| `source/sys-admin/` | Admin tasks: project/user management, user roles, platform support, upgrading sites, automatic Trust upgrades (Kubernetes Trusts only: the My Trust switch, the in-cluster agent's checks, failure handling), backup and restore |
| `source/user-guides/` | Researcher guides: `getting-started`, `user-common` (landing) with `user-account` / `user-projects` / `user-models` / `user-training`, data enrichment, trust admin |
| `source/deploy-flip/` | Deployment guides: `deploy-central-hub` (shared hub operations) with child `deploy-central-hub-aws-lza` (the architecture and the generated diagrams; the old `deploy-central-hub-aws` URL redirects there); `deploy-trust-node` (landing) with `trust-readiness-checklist` (the prerequisites for a trust's IG, data, PACS and IT leads: plain language, by owner, in order), `onboarding-a-trust` (the shared runbook) and the per-platform pages `deploy-flip-node-on-prem` (Docker Compose), `deploy-flip-node-kubernetes` (Helm on an existing cluster), `deploy-flip-node-aws-ec2` (AWS EC2), `deploy-flip-node-aws-eks` (Amazon EKS), `deploy-flip-node-azure` (Azure VM), `deploy-flip-node-azure-aks` (Azure AKS), `deploy-flip-node-in-tre`, `deploy-flip-node-snowflake` (Snowflake SPCS); `deploy-local-dev` (the one-host `make up` walkthrough) |
| `source/working-with-flip-apps/` | `choosing-an-fl-framework`, `health-records-quickstart` (the tabular path, simulator to UI), `flip-utils-package` (the flip-utils SDK), the paired FLARE / Flower app-authoring pages, `wrap-model-for-deployment` (MAP tutorial) and `map-toolchain-reference` |
| `source/troubleshooting/` | Symptom-first troubleshooting: FL training/projects, Central Hub on AWS, trust on Compose, trust on Kubernetes (index: `source/troubleshooting.rst`) |

## Contributor guides (not built by Sphinx)

`docs/developer/` holds the contributor runbooks that `CONTRIBUTING.md` links to, in Markdown, outside `source/` so the
ReadTheDocs build never sees them: `dev-environment.md`, `dependencies.md`, `ci-checks.md`, `testing.md` and
`releasing.md` (the release procedure that `scripts/release/` and the release skill follow). Building these docs, and
the user-guide GIFs, is in `docs/README.md`.

## Paired pages

`source/working-with-flip-apps/create-flip-app-from-flare.rst` and `create-flip-app-from-flower.rst` are twins: same section order, same SDK touchpoints, each ending in a `Common pitfalls` list, and each carrying a note at the top pointing at the other. When one page changes — a new SDK call, a renamed run-config key, a new pitfall, a restructured section — check whether the other needs the same change, and make both edits in the same PR. The backend-specific facts differ (the comparison table at the top of the FLARE page summarises them), but the *shape* of the two pages should not drift apart.

## Figures

A figure in the docs or in a README — an architecture, a sequence diagram, a flowchart, a state diagram — is a
FLIP-themed SVG, never a Mermaid block (FLIP#2520). Mermaid draws in its own look rather than FLIP's, and its labels
run over lifelines or get clipped. The SVGs follow the FLIP diagram style: FLIP APIs in magenta `#921861`, data stores
in steel `#8BACC8`, FL clients and servers in charcoal, the hub in purple `#5C2D82`, HTTPS in magenta and TLS in teal,
and every connector starting at a dot. The cloud-architecture diagrams that `conf.py` renders with graphviz (Build
Commands below) are the one exception: they are drawn from the Terraform's own node maps.

- Draw a figure in `scripts/figures.py`, as a function listed in `FIGURES` with the path it is committed at:
  `source/assets/<topic>/` for the docs, the tutorial's `docs/` for a README. Sequence diagrams go through
  `sequence()`, flowcharts and state diagrams through `Flow`; the platform figures place their boxes by hand.
- `make figures` redraws them all; commit the SVGs with the change. `tests/test_figures.py` (part of `make test`)
  fails when a committed SVG differs from what the script draws, or when no page or README shows a listed figure.
- Show it with `.. figure::`, its caption and an `:alt:` that describes the drawing, or `![alt](docs/<name>.svg)` in
  Markdown. A figure wider than the content column (about 940 px) also gets `:target:` to its `_images/` copy, so a
  reader can open it full size.
- Look at it before committing (`rsvg-convert -z 1.5 <svg> -o <png>`): a label crossing a line or leaving the canvas
  is a layout bug.
- The `no-mermaid` pre-commit hook, which `secret-scanning.yml` runs on every PR, fails on a Mermaid block in any
  tracked `.rst` or `.md` file.

## How to Read

When implementing a feature that touches documentation, read the relevant `.rst` file(s) above. These are ReStructuredText format used by Sphinx for ReadTheDocs builds.

## Build Commands

```bash
cd docs && make clean    # Clean built docs (also drops source/assets/generated/)
cd docs && make docs     # Build Sphinx HTML documentation
cd docs && make test     # pytest over tests/ + ruff over scripts/, tests/, conf.py
cd docs && make figures  # Redraw the FLIP-themed SVG figures (see Figures)
```

The build needs graphviz (`dot`) on PATH: `conf.py`'s `builder-inited` hook renders the architecture
diagrams (the Central Hub's from `deploy/aws/architecture/central_hub.py`, the trust nodes' on AWS EC2, Amazon
EKS and Azure from `trust/deploy/terraform/{aws/ec2,aws/eks,azure}/architecture/`) into the gitignored
`source/assets/generated/` and fails loudly without it (ReadTheDocs installs it via `build.apt_packages`,
the CI jobs via `.github/actions/install-graphviz`, which retries a mirror outage, FLIP#1988). A ReadTheDocs build
that fails in its `apt_packages` step (`apt-get update`, `Failed to fetch … archive.ubuntu.com`) never reached
Sphinx: it is an Ubuntu mirror outage, which no project setting can retry (that step runs before any build job,
and the jobs have no root), so rebuild it from the ReadTheDocs UI rather than looking for a docs error. `FLIP_DOCS_SKIP_DIAGRAMS=1 make docs` builds text-only on a host without
graphviz — with a warning, and missing-image warnings on the Central Hub and trust-node deployment pages. Pages renamed in FLIP#364
keep their old URLs through `sphinx-reredirects` (`redirects` in `conf.py`).

The user-guide GIFs are **not tracked in git** (FLIP#1236). A second `builder-inited` hook in `conf.py` fetches
them from the public HF dataset `londonaicentre/docs-gifs` (`scripts/fetch_docs_gifs.py`) into
`source/assets/generated/gifs/<cat>/<name>.gif`, which is where the rst figures point and where
`flip-ui/scripts/videos-to-gifs.sh` writes a local recording. There is no pin (FLIP#1547): the build picks the
revision from ReadTheDocs' build variables — a release tag `vX.Y.Z` (and git `main` / RTD `stable`, via the
`pyproject.toml` version) gets the dataset tag of that name, a PR preview #N gets dataset branch `pr-N` if
someone published a hand recording there, everything else gets dataset `main` (the newest recording) — and falls
back to `main` when the first choice is missing. It resolves that ref to a commit and reads every file at it,
verifying sha256 + size against `manifest.json`. A fetch failure is a `SphinxError` naming the URL;
`FLIP_DOCS_SKIP_GIF_FETCH=1` builds text-only (and is how a local recording is previewed — without it the
published bytes win per file). `FLIP_DOCS_GIFS_REPO` / `FLIP_DOCS_GIFS_REVISION` override the dataset / the
revision. Recordings are published by `.github/workflows/regenerate_docs_gifs.yml` on every UI push to `develop`
(`scripts/publish_docs_gifs.py --branch main`, one commit, nothing back to git); `make release-prepare` pins
the recording a release ships in `docs-gifs-release.json` (`scripts/freeze_docs_gifs.py`; releases up to v0.19.0
are dataset tags instead, FLIP#2629). The card
is `scripts/docs_gifs_card.md`. Adding a GIF is a spec + an rst figure in one PR; it renders once that PR
reaches `develop` and is recorded — `tests/test_docs_gifs_wiring.py` keeps figures and specs in step.

GIFs that need a live trust (the MONAI Label walkthrough: GPU + the real XNAT OHIF viewer) are listed in
`scripts/live-recorded-gifs.txt` instead of having a spec; `expected_gifs()` joins them to the spec set, so the
wiring test and the publisher treat them alike. They are cut by `make -C trust/monailabel-demo demo-gifs` and
published by hand to dataset branch `pr-<N>` of the PR that re-cuts them (its preview shows them). The list pins
each one's sha256, so a CI publish, which cannot record them, fetches exactly the reviewed bytes from whichever
dataset ref holds them (the branch it publishes to, `main`, any `pr-<N>`, then any tag): a cancelled merge run loses nothing, and a dataset branch
edited after review changes nothing.
