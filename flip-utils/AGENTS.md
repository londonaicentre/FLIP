# AGENTS.md — flip-utils

The `flip` package, published to PyPI as `flip-utils`. Uploaded apps import it; the FL images bake it in; the
templates in `fl-apps/` and every tutorial in `fl-tutorials/` are built on it. A change here reaches all of them.

| Path | Purpose |
|------|---------|
| `flip/` | The package (layout below) |
| `tests/unit/` | pytest, one folder per subpackage; `tests/unit/nvflare/` is also the heavy suite |
| `README.md` | GitHub and the PyPI project page |
| `CONTRIBUTING.md` | Versioning, the `develop` → `main` gates, publishing, release notes, where the docs live |
| `release.sh` | Manual PyPI publish, the fallback to `release-pypi.yml` |
| `scripts/inspect_checkpoint.py` | Print a checkpoint's keys and shapes |

## Commands

```bash
make -C flip-utils unit-test   # ruff, format check, mypy, pytest with coverage; not part of the root unit_test
make -C flip-utils help        # the other targets
```

CI: `unit-tests.yml` on push, `unit-tests-heavy.yml` (`tests/unit/nvflare/` with the `full` extra) on push or
dispatch, `check-package-metadata.yml` and `check-version-bump.yml` on a PR that touches `flip-utils/**`, and the
FL image builds, which `flip-utils/**` also triggers.

## Who the modules are for

App authors use `flip.FLIP` (`flip.core`), `flip.constants`, `flip.studies`, `flip.training`,
`flip.nvflare.recipes`, `flip.flower.{identity,model_state,privacy,strategy,selection}`, `flip.export`,
`flip.xnat` (with the `flip-xnat` console script) and `flip.exceptions`. Everything else runs the platform: the rest
of `flip.nvflare` (components, controllers, `site_config`, `server_site_config`, `site_policy`, `k8s_job_mode`,
`project_launcher`, `prune_job_pods`), `flip.flower.{metrics,progress}`, and `flip.monai`, the groundwork for the
MONAI training-bundle on-ramp (no app path yet; `docs/adr/0003`–`0005`). The researcher docs
(`docs/source/working-with-flip-apps/flip-utils-package.rst`) draw the same line; move a module across it in both.

## Rules

- **Backends are extras.** `nvflare` and `flwr` are imported only under `flip.nvflare` and `flip.flower`, whose
  `__init__` raises an `ImportError` naming the extra. `import flip` and every other module work with neither.
- **FL clients hold no hub credential.** `FLIP.update_status`, `send_metrics`, `send_event`,
  `send_handled_exception` and `upload_results_to_s3` run only on the FL server; a client's metrics travel to it
  (FLARE's `SummaryWriter`, a Flower reply). A client-side Flower module never imports `flip.flower.metrics`,
  `progress`, `selection` or `strategy`.
- **Dev and prod implement one interface.** `FLIP()` returns `FLIPStandardDev` when `LOCAL_DEV` is set, else
  `FLIPStandardProd` (`flip/core/standard.py`). A new `FLIPBase` method gets both, and the dev one touches no
  network.
- **The README is the PyPI page.** Markdown, every link and image absolute, checked by `twine check --strict`.
- **Docstrings are the API reference** (sphinx-autoapi): Google style, with `Args`/`Returns`/`Raises`.
- **Two release trains.** The version is `__version__` in `flip/__init__.py`, tagged `flip-utils-v<X.Y.Z>`, and
  advances on its own: `make release-prepare` bumps it only when the package changed. The FL images of a platform
  release carry the package at that release's tag: `CONTRIBUTING.md`.

## Terms

- **Client API**: FLARE's `flare.init()` / `receive()` / `send()`. Every FLARE job type uses it; the old
  Executor-style apps (`flip_trainer.py`, `FLIP_TRAINER`) no longer run.
- **Recipe** (`flip.nvflare.recipes`): describes a FLARE job in a tutorial's `job.py`, for the simulator (`SimEnv`)
  or `--export`. On the platform the job is assembled from the `fl-apps/` template instead.
- **Inference bundle** vs **training bundle**: `flip.export` *writes* an inference bundle (TorchScript with
  `inference.json` and `metadata.json`) for a MONAI Application Package; `flip.monai` *reads* a Model Zoo training
  bundle (`configs/train.json` plus a `monai-flip.yaml` overlay). They are different configs, not a round trip, so
  never write bare "bundle".
