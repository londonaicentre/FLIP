# AGENTS.md — FL Tutorials

Tutorials and shared dataset tooling for both FL backends. The tutorial *apps* are
built on the templates in `fl-apps/`; the images they run on are built from
`fl-services/` (see [`../fl-services/AGENTS.md`](../fl-services/AGENTS.md)).

| Path | Purpose |
|------|---------|
| `nvflare/image_*` | FLARE imaging tutorials — all Client-API apps |
| `nvflare/image_inference/totalsegmentator_inference` | FLARE-only tutorial of the `inference` job type: TotalSegmentator on CT, masks stored on each scan. No checkpoint and no labels. Runs in the flip-utils environment with the `segmentation` extra, on weights staged by `make download-weights` |
| `nvflare/tabular_classification` | FLARE tabular (OMOP-only) EHR risk-prediction tutorial |
| `nvflare/tabular_causal_discovery` | FLARE tabular (OMOP-only) biomarker causal-discovery tutorial: bootstrapped FCI federated through the ordinary FedAvg job (`federated_fci.py` — pooled sufficient statistics, or FedPC-style layer voting); the cohort is real ADNI data the user obtains under their own licence and converts with `datasets/ad_biomarkers/make_adni_cohort.py` (`convert-adni-cohort`) — ADNI is access-controlled, so the repo ships the converter, never rows |
| `flower/{image_classification/xray_classification,image_segmentation/{3d_spleen_segmentation,3d_prostate_segmentation,3d_prostate_nnunet_fingerprint},image_evaluation/3d_spleen_segmentation_evaluation}` | Flower imaging tutorials (prostate: nnU-Net-planned DynUNet on PI-CAI, three scans per study, masks as enrichment — `prepare-prostate-local-data` for the simulator; `3d_prostate_nnunet_fingerprint` is the `fingerprint`-type job run before it (FLIP-owned client, the researcher uploads only `cases.py`), which pools the sites' nnU-Net fingerprint as histograms through plain FedAvg so the shared plan needs no host that reads every site: `make plan FINGERPRINT=<its model>` in the segmentation tutorial) |
| `flower/tabular_classification/ehr_risk_prediction` | Flower tabular (OMOP-only) EHR risk-prediction tutorial |
| `flower/tabular_causal_discovery/biomarker_causal_discovery` | Flower twin of the causal-discovery tutorial (shared module, model, config and query byte-identical with the NVFLARE copy via `scripts/check_tutorial_sync.sh`) |
| `datasets/` | Shared dataset tooling (download/derive/enrich), one copy for both backends |
| `datasets/utils/` | The OMOP CDM contract shared by the per-dataset generation chains (#1092): schemas, concept mappings, per-project surrogate-key blocks (`omop_ids.py`), and the one verification gate (`verify_omop_tables.py --project <name>`) |
| `data/` | Gitignored output of the dataset targets |
| `tests/` | CPU-only pytest over the tutorial transform chains (#871) plus a static `min_clients` wiring guard covering `fl-apps/flower` |
| `../.claude/skills/tutorial-contract/` | The tutorial contract as a project skill (#1444): what a tutorial is and the questions that settle its shape, the copy-from table, the per-backend file sets and traps, the shapes (imaging / tabular / evaluation / fine-tune), verification and what moves when flip-utils, an `fl-apps` template or a guard changes; `references/readme-shape.md` and `registration-checklist.md` are the two lookups. `/new-tutorial` and `/audit-tutorial` (`.claude/commands/`) drive it. `tests/test_tutorial_catalogue.py` is the catalogue guard (twin query pinned in the sync script, `fl_job/` ignored, Flower identity from the context, cohort-query shape) |

```bash
make -C fl-tutorials test   # ruff + both CPU-only pytest suites (tutorial-app + per-dataset;
                            # no GPU, no dataset download, no FL image — a first-run uv sync
                            # per project still resolves wheels)
```

## Layout

- `fl-tutorials/` — FL tutorials per backend (all FLARE ones are Client-API apps): both trees are <backend>/<category>/<name> (#1500): fl-tutorials/nvflare/{image_*,tabular_classification,tabular_causal_discovery}/…, fl-tutorials/flower/{image_classification/xray_classification,image_segmentation/{3d_spleen_segmentation,3d_prostate_segmentation},image_evaluation/3d_spleen_segmentation_evaluation,tabular_classification/ehr_risk_prediction,tabular_causal_discovery/biomarker_causal_discovery} (`fl-tutorials/Makefile` forwards by FL_BACKEND — the repo-root Makefile forwards no tutorial target; a tutorial is addressed by <name> on both); xray classification, Ark+ fine-tuning (`arkplus_fine_tuning`) and the two Ark+ evaluations (`arkplus_baseline_classification_evaluation`, `arkplus_multimodel_classification_evaluation`; all three FLARE-only, on the raw Ark+ checkpoint from `make download-raw-checkpoint`), spleen seg/eval, prostate zonal seg (PI-CAI, nnU-Net-planned, Flower only), image generation (brain MRI latent diffusion in two jobs, chest X-ray diffusion; FLARE-only), EHR risk prediction (tabular/OMOP-only, Synthea open data → `make -C trust load-synthea-ehr`), biomarker causal discovery (tabular/OMOP-only; bootstrapped FCI federated as pooled statistics through the plain FedAvg job; real ADNI data under the reader's own licence → `make -C fl-tutorials convert-adni-cohort ADNI_DIR=<IDA download>`, nothing derived from it committed — the tutorial-contract skill's access-controlled shape). Shared dataset tooling in fl-tutorials/datasets/ (download/derive/enrich, single copy for both backends — the download-*-data + upload-spleen-labels / upload-prostate-labels targets), outputs in the shared gitignored fl-tutorials/data/. fl-tutorials/datasets/utils/ holds the OMOP CDM contract shared by the per-dataset generation chains (#1092): schemas, concept mappings, the per-project surrogate-key blocks (omop_ids.py), the one verification gate (verify_omop_tables.py --project <name>) and the deterministic NIfTI→DICOM writer + synthetic identities (dicom_writer.py, synthetic_identity.py) the converters share. fl-tutorials/datasets/arkplus/ downloads the Ark+ chest X-ray splits (TRAIN + HOLD-OUT) backing the three Ark+ tutorials; fl-tutorials/datasets/xrays_mini_300/ downloads the reference x-ray dataset backing xray_classification (both backends). spleen and brain_mri carry the full chain from a public MSD download (`convert-<dataset>-to-dicom`, `create-<dataset>-metadata-table`, `build-<dataset>-omop-tables`, `build-<dataset>-canonical`, `verify-<dataset>-dicom`, `seed-<dataset> KIT=`, plus the reproducible-path/verification targets); their DICOM sets are regenerated locally and never published (only the OMOP tables + metadata table go to HF). cxr carries the OMOP conversion only (`reproduce-cxr-omop`) because image generation lives in the private londonaicentre/xraycat. Plus fl-tutorials/tests/ — CPU-only pytest over the tutorial transform chains (#871) plus a static `min_clients` wiring guard covering fl-apps/flower too, run by `make -C fl-tutorials test`

## Running the tutorials

The FLARE tutorials live in `fl-tutorials/` and are all **Client-API** apps (the `*_client_api`
job-type names are accepted aliases for models created under those names). Each tutorial carries a `.env.app` and a `job.py` driving a FLIP recipe;
`make run` delegates to `make sim`, which runs the FLARE simulator (SimEnv) in the flip-utils venv
with the `full` ML extra (needs a GPU; per-tutorial `make export` builds the full job config with no
GPU). From the repo root:

```bash
make -C fl-tutorials help                                # researcher verbs; help-data: the trust-data publishing steps
make -C fl-tutorials list-tutorials
make -C fl-tutorials download-xray-data                  # xray dataset (HF); spleen: download-spleen-data
make -C fl-tutorials download-arkplus-finetuning-data    # Ark+ TRAIN splits (HF, ~6.3 GB): arkplus_fine_tuning
make -C fl-tutorials download-arkplus-eval-data          # Ark+ HOLD-OUT splits (HF, ~1.6 GB): the two arkplus evaluation tutorials
make -C fl-tutorials run-tutorial TUTORIAL=xray_classification
make -C fl-tutorials run-all-tutorials                   # every tutorial (heavy; stops on first failure)
make -C fl-tutorials run-tutorial TUTORIAL=xray_classification FL_BACKEND=flower   # Flower's simulator (= sim-tutorial)
```

The two backends mirror each other: `run-tutorial` and `run-all-tutorials` (the release check) run
the simulator, and `sim-tutorial` is an alias for `run-tutorial`. On Flower that is `flwr run` against
a local SuperLink flwr starts itself (`flower/sim-tutorial.sh`: no SuperLink container, no
SuperNodes, no fl-api, no Docker). On both backends the FL images, the fl-api submit path and
SuperNode registration are exercised by `make e2e_smoke` on the dev stack (FLIP#1435);
`fl-services/flower`'s `make up` / `make submit` runs the Flower containers by hand. The app code is identical either way — site identity comes from
`context.node_config`'s `partition-id`, falling back to the `SUPERNODE_NAME` a container sets
(`flip.flower.identity`). Under `LOCAL_DEV` both paths hand every client the same
`DEV_DATAFRAME`, so `partition_cohort` slices it per site; deployed, each trust's
data-access-api already serves its own cohort and no partitioning happens. The one thing the
Flower simulator supplies in place of fl-api's submit step is the evaluation tutorial's
checkpoint: `sim-tutorial.sh` passes `--run-config` pointing `flip-job-dir` at
`fl-tutorials/data/model_checkpoints` (fetched by `download-spleen-checkpoint`, part of
`download-spleen-data`) and `checkpoint` at `model.pt`, so
`make -C fl-tutorials sim-tutorial TUTORIAL=3d_spleen_segmentation_evaluation FL_BACKEND=flower`
runs unchanged app code too. The wrapper's exit status is the **run's** — it reads the run id off
the stream and asks the SuperLink (`flwr ls`) for the terminal status, because `flwr run --stream`
returns 0 whatever became of the run — and it refuses to start while a local SuperLink it did not
start still listens on `127.0.0.1:${FLWR_LOCAL_SUPERLINK_HTTP_API_PORT:-39091}` (#1249): `flwr run . local`
reuses whatever is there, so a SuperLink another worktree left behind would run the app in *that*
checkout's environment with nothing in the output saying so. Each checkout also keeps its own `FLWR_HOME` (`<checkout>/.flwr`, gitignored, #2069): flwr keeps the local SuperLink's database there, and shared, a SuperLink another checkout started on *another* port would pick this checkout's run up from it. The stale-process cleanup deliberately
spares other checkouts (it matches this checkout's `flip-utils/` venv path, so the main checkout never
matches a worktree nested under it), so the fix is to stop the named pid (or run from that checkout);
an `ss` that cannot probe the port counts as taken, never as free. The tabular EHR tutorial maps
`DEV_DATAFRAME` only (`fl-tutorials/data/synthea/dataframe.csv`, from `download-synthea-data`), as does the
causal-discovery one (`fl-tutorials/data/ad_biomarkers/dataframe.csv`, from `convert-adni-cohort ADNI_DIR=<the user's
own ADNI download>` — there is no public or synthetic stand-in; the tutorial README has the application steps).

The three FLARE Ark+ tutorials (`arkplus_fine_tuning` and the two `arkplus_*_evaluation` apps) cap
the dataframe rows each simulated site reads with `MAX_SAMPLES` (Makefile default `128`, a
deterministic class-balanced subset — `cap_dataframe` in each app's `data_utils.py`), so a plain
`make sim` is a few-minute smoke; `MAX_SAMPLES=0` runs the full dataset, and `reproduce-overhead`
pins it. Only the `LOCAL_DEV` branch of `_load_dataframe` reads it, so a deployed job is never capped
(each app's `tests/nvflare/.../app_files/test_data_utils.py`, sharing
`tests/arkplus_sim_cap_contract.py`, pins both halves).

To iterate on the FL images, `make build-fl` builds them locally as `:dev` (see `fl-services/nvflare/README.md`);
run the stack on them with `make up DOCKER_FL_REGISTRY= DOCKER_FL_TAG=dev`.

The tutorials' mock OMOP data is generated in-tree, per dataset, under `fl-tutorials/datasets/`
(FLIP#1092). Each project is reproducible without root from a pinned published metadata table and
verified against the published export by one shared gate
(`datasets/utils/verify_omop_tables.py --project <name>`). `make -C fl-tutorials help-data` lists every
step below. Every target `fl-tutorials/Makefile` forwards is listed by `help` or `help-data`, and each
tutorial Makefile's `##`-described targets by its own `make help`; `tests/test_fl_tutorials_make_targets.py`
fails on one that is not (FLIP#2319):

```bash
make -C fl-tutorials reproduce-spleen-omop          # fetch -> build -> verify, chained
make -C fl-tutorials reproduce-brain-mri-omop       # same three for brain_mri_project
make -C fl-tutorials reproduce-cxr-omop             # same three for cxr_project
make -C fl-tutorials reproduce-arkplus-omop         # same three for arkplus_project (FLIP#2084)
make -C fl-tutorials fetch-spleen-metadata-table    # or step by step: pinned metadata table
make -C fl-tutorials build-spleen-omop-tables       # -> omop/<trust>/spleen_project/*.csv
make -C fl-tutorials verify-spleen-omop-tables      # diff against the published export
make -C fl-tutorials convert-spleen-to-dicom        # full regeneration: NIfTI -> DICOM (deterministic, no root)
make -C fl-tutorials create-spleen-metadata-table   # full regeneration: DICOM -> metadata table
make -C fl-tutorials build-spleen-canonical         # the source_trust form that gets published/seeded
make -C fl-tutorials verify-spleen-dicom            # regenerated DICOMs <-> canonical tables, both ways
make -C fl-tutorials seed-spleen KIT=GSTT           # both halves of a RUNNING dev trust from the local tree
make -C fl-tutorials download-brain-mri-msd-raw     # brain_mri: the same chain, targets convert-brain-mri-to-dicom
                                                    # ... build-brain-mri-canonical verify-brain-mri-dicom seed-brain-mri KIT=
```

**Scope differs per dataset, and it is not an oversight.** Spleen and brain_mri carry the whole
chain from a public MSD download; their DICOM sets are **regenerated locally and never
published** (MSD is open data) — the converters are deterministic (`datasets/utils/dicom_writer.py`,
every UID and identity a function of the case id), so the regenerated tree reproduces byte-for-byte
and only the OMOP tables + `source/dicom_metadata.csv` go to `aicentreflip/trust-data`; a trust is
seeded from the local tree (`seed-<dataset> KIT=`, both halves local, which also lets a pull be proven
before a data version is tagged). **cxr carries only the OMOP conversion** — the synthetic chest X-rays,
their DICOM write and their metadata extraction live in the private `londonaicentre/xraycat` repo, so
the in-tree provenance chain starts at the published metadata table and its DICOM set is still
re-hosted (`dicom/cxr_project.tar.gz`). **arkplus** (FLIP#2084) is the Ark+ tutorials' public HF dataset
as a seedable project: its metadata table is built from the downloaded DICOMs and labels, its DICOM set
is published with three required tags filled (`prepare-arkplus-dicom`), and `source_trust` is the
dataset's own site (`site1` → 1, `site2` → 2), a non-IID split by design — see `datasets/arkplus/README.md`.

See `fl-tutorials/datasets/README.md` ("OMOP mock-data generation") for all three chains, the shared
contract in `datasets/utils/`, and the `download-<dataset>-msd-raw` regeneration-path first step.

## End-to-end on the platform

Running a tutorial through the full platform lifecycle (project → cohort → image pull →
training → results) is the `e2e_smoke` harness, driven from flip-api — see
[`../flip-api/AGENTS.md`](../flip-api/AGENTS.md#end-to-end-smoke-test). The spleen
tutorials additionally need the data-enrichment label upload documented there.

Seeding a trust with the spleen or brain MRI set:

```bash
make -C fl-tutorials seed-spleen KIT=GSTT      # spleen / brain_mri: DICOMs regenerate locally (#1221), so their
make -C fl-tutorials seed-brain-mri KIT=GSTT   # seeding runs from fl-tutorials (CANONICAL_DIR / DICOM_SOURCE / TABLES_DIR)
```

## FL apps never download at run time (#1206)

- **FL apps never download at run time** (#1206). No `pretrained=True`, `weights=<torchvision enum>`, `torch.hub.load`, `from_pretrained("org/x")`, `load_state_dict_from_url` or MONAI bundle download in anything under `fl-tutorials/**/app*/` or `fl-apps/`, and no `PerceptualLoss`/`LPIPS` construction unless the module first stages a torch.hub dir: on a platform-managed estate the FL server has no internet route, nor does a trust host behind an NHS firewall (the server-side job process hangs; on FLARE the client dies with `cannot sync with server Runner`, on Flower the run never issues a round; the net stays BUSY), and a run-time fetch skips the upload path — the file a Trust can inspect is no longer the file that runs. That path checks file names and runs a denylist scan over pickle files, which is no guarantee: what makes loading a checkpoint safe is `weights_only=True` or `.safetensors` (below). Weights ship as uploaded files (`.safetensors` preferred); a tutorial that needs one stages it with its own `make weights` (shared, hash-checked download `make -C fl-tutorials download-weights ARCH=<arch>`, checkpoints listed in `fl-tutorials/datasets/weights/fetch_weights.py`). `fl-tutorials/tests/test_offline_apps.py` is the AST guard (import aliases and module constants resolved; a lint, not a sandbox); `fl-tutorials/datasets/` (host-side download tooling) is exempt by design. The same guard holds every `torch.load` in those app dirs to an explicit `weights_only=True` (#1245/#1249): leaving it off is only safe while torch's default says so, and a checkpoint that unpickles arbitrary objects is the same code-execution class. Raw upstream checkpoints that need full unpickling are converted host-side in the tutorials' `process_tools/`, outside the walked app dirs.
