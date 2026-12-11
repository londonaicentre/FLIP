# Type 2 diabetes risk from health records

Federated training of a small **multi-layer perceptron (MLP)** that predicts **type-2-diabetes
(T2DM) onset** from OMOP tabular features — patient demographics plus pre-diagnosis condition and
visit history. It runs on the **FLARE Client API** (`nvflare.client`): the whole job is defined in
Python via `FlipFedAvgRecipe`, with no hand-written JSON configs.

This is a **tabular / EHR-only** example. The imaging tutorials pull DICOM into XNAT. This one fetches its entire cohort through `flip.get_dataframe` (SQL over each trust's OMOP CDM database) and touches **no imaging at all**: no Orthanc, no XNAT, no PACS pull, no data-enrichment step. **CPU is enough** to train it.

## At a glance

| Item | Value |
|---|---|
| What you upload | everything in `app_files/` |
| Job type | standard |
| Imaging | off |
| Cohort query | `query.sql` |
| Dataset (simulator) | `make -C fl-tutorials download-synthea-data` |
| Dataset (dev stack) | `make -C trust load-synthea-ehr TRUST_INDEX=<1\|2> OMOP_DB_PORT=<5434\|5436>` |
| Simulator | `make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction` (CPU) |

---

## Table of contents

- [The use case](#the-use-case)
- [Data](#data)
- [Features and label](#features-and-label)
- [Preprocessing](#preprocessing)
- [The model](#the-model)
- [Metrics and best-model selection](#metrics-and-best-model-selection)
- [Expected performance](#expected-performance)
- [How to run](#how-to-run)
- [Honest caveats](#honest-caveats-what-a-rigorous-study-would-add)
- [Swapping the label](#swapping-the-label)

---

## The use case

Predicting who is at risk of developing type-2 diabetes is a canonical electronic-health-record
(EHR) risk-prediction task. The clinically interesting part for FLIP is that **the training signal
never leaves each site**: every trust holds its own patients' OMOP records, computes features and
labels locally, and only model weight-updates are exchanged and averaged. No patient row, and no
fitted preprocessing statistic, crosses a trust boundary.

## Data

The reference dataset is the fully synthetic 1k-person
[Synthea dataset in OMOP CDM format](https://registry.opendata.aws/synthea-omop/) from the **AWS Open
Data Registry** — anonymous HTTPS, no credentials, no privacy restrictions, ~5 MB. Synthea generates
realistic-but-fake patients from disease-progression modules; this export is those patients already
mapped to the OMOP Common Data Model, so it drops straight into the platform's OMOP path.

There are **two** data paths, because there are two ways to run the tutorial:

### 1. Local simulation — a derived CSV

For `make run-tutorial` (the FLARE simulator), the cohort is a local CSV:

```bash
make -C fl-tutorials download-synthea-data
```

That runs [`datasets/synthea/build_synthea_dataframe.py`](../../../datasets/synthea/build_synthea_dataframe.py), which downloads
three OMOP tables (`person`, `condition_occurrence`, `visit_occurrence`), derives **one feature row
per person**, and writes `fl-tutorials/data/synthea/dataframe.csv` plus per-site `site1/`/`site2/` splits
(`person_id` modulo — the same convention the mock trusts use). Nothing is committed; the raw tables
are cached under `fl-tutorials/data/synthea/.synthea-raw/`.

### 2. On the platform — loaded into OMOP

For a real deployed run (or a `make e2e_smoke` against the dev stack), each trust's data-access-api
executes [`query.sql`](query.sql) against that trust's OMOP database. The **shipped mock OMOP carries
no `condition_occurrence` rows**, so before running the tutorial on the dev stack you load the same
Synthea data into each trust's OMOP once:

```bash
make -C trust load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5434   # GSTT
make -C trust load-synthea-ehr TRUST_INDEX=2 OMOP_DB_PORT=5436   # KCH
```

Details: [`trust/omop-db/README.md`](../../../../trust/omop-db/README.md), "Tutorial cohorts: Synthea EHR and ADNI".

- **Trust on Kubernetes:** it publishes no host port. Use the port-forward form in
  [`trust/deploy/helm/README.md`](../../../../trust/deploy/helm/README.md) ("Local clusters (kind)"), then restart its data-access-api.
- **Real trust:** skip this step. Real condition data is already there, and `query.sql` runs against it unchanged.

The builder's feature logic deliberately **mirrors `query.sql`** (the SQL a deployed run sends to
each trust). Both pin the label SNOMED code and the feature codes in one place each, and both limit the cohort to persons with at least one recorded condition. This is a reasonable 'has clinical history' inclusion criterion, and it also excludes the dev mock's imaging-only persons. **If you change one, change the other to match.**

## Features and label

[`app_files/config.json`](app_files/config.json)'s `FEATURES` list defines the model inputs — the
order is the input layout, and the model sizes its first layer from the list length:

| Feature | Meaning |
| --- | --- |
| `age` | Age in 2023, the dataset's export year (so the value is deterministic) |
| `is_female` | `gender_concept_id == 8532` |
| `has_prediabetes` | SNOMED `15777000`, before first T2DM diagnosis |
| `has_obesity` | SNOMED `162864005` |
| `has_severe_obesity` | SNOMED `408512008` |
| `has_hypertension` | SNOMED `38341003` |
| `has_hyperlipidemia` | SNOMED `55822004` |
| `n_prior_conditions` | Distinct pre-diagnosis condition codes |
| `n_prior_visits` | Pre-diagnosis visit count |

Conditions are matched on `condition_source_value` (the raw SNOMED code, as Synthea emits it), so the
query needs **no concept/vocabulary tables** and runs on a vocabulary-free trust.

`LABEL_COLUMN` (`label_t2dm`) is 1 for persons with a type-2-diabetes diagnosis (SNOMED `44054006`).
Features count only events **strictly before** each positive person's first diagnosis, so the label
is never leaked into its own features.

## Preprocessing

[`app_files/feature_engineering.py`](app_files/feature_engineering.py) (byte-identical with the
[Flower version of this tutorial](../../../flower/tabular_classification/ehr_risk_prediction/README.md)) imputes missing values with medians and z-scores with mean/std fitted **on the local
training split only**. No fitted state crosses sites, so there is nothing to federate and no
train/eval leakage. The training loss is `BCEWithLogitsLoss` with `pos_weight` from the local class
balance (~6 % positive); validation and test use the plain unweighted loss so sites of differing
prevalence stay comparable.

## The model

A one-hidden-layer MLP — `Linear(n_features, 32) → ReLU → Dropout(0.2) → Linear(32, 1)`, ~350
parameters — effectively a small, regularised logistic regression with a non-linearity. Both backends
build it from the same factory and exchange plain torch **state-dicts**, which is why the model is
torch rather than scikit-learn.

## Metrics and best-model selection

Per-epoch `TRAIN_LOSS`, `VAL_LOSS`, `VAL-AUROC` and `VAL-ACCURACY` stream to the platform analytics;
cross-site evaluation reports `TEST_LOSS` / `TEST-AUROC` / `TEST-ACCURACY` on the held-out split.
`BEST_MODEL_METRIC` (`VAL-AUROC`) enables the server-side `IntimeModelSelector`, exactly as in the
imaging tutorials. On a split containing only one class, AUROC is undefined: it is computed as NaN and published to the platform as 0.0. A degenerate split therefore stays visible instead of silently being picked as "best".

## Expected performance

On the reference Synthea cohort, the aggregated global model reaches roughly **0.87–0.99 held-out
AUROC** after the default 5 rounds (mean 0.94 over five seeds, simulator, 2 sites). Model capacity
and training length matter here: the shipped config (hidden layer of 32, 8 local epochs × 5 global
rounds, LR 0.02 → 0.001) was tuned for this — a narrower 16-unit layer or a single epoch/round
plateaus markedly lower.

**Read this number as a check that the pipeline trains, not as a measure of diabetes risk.** Most of
it comes from the cohort's observation window, not from the risk factors (see
[Honest caveats](#honest-caveats-what-a-rigorous-study-would-add)). The range is wide because each
site's held-out split holds about 7 positive persons.

The learning-rate decay restarts every global round: each round runs `LR_START` → `LR_END` over its
`LOCAL_ROUNDS` local epochs, the same schedule as the Flower twin. The Adam optimizer is kept across
rounds here, while the Flower twin builds a new one each round; on this cohort the two measure the
same.

## How to run

### Export the job config (no GPU, no data needed)

From this tutorial's directory, produce a complete FLARE job directory under `./fl_job/flip_fedavg/`:

```bash
make export
```

### Local simulation (CPU is enough)

```bash
make -C fl-tutorials download-synthea-data                          # once
make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction
```

Each simulated site resolves its own split via `SITE{N}_DATAFRAME` from `.env.app` (falling back to
slicing the shared `DEV_DATAFRAME` by `person_id` modulo), so the run stays genuinely federated even
off a single file. Override the round/client counts inline, e.g.
`make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction NUM_ROUNDS=10`.

### On the platform (or `make e2e_smoke`)

On the dev stack, first load the Synthea data into each trust's OMOP (`make -C trust load-synthea-ehr`, see [Data](#2-on-the-platform--loaded-into-omop)). Then:

1. Create the project with **"Includes imaging data" turned off** (`has_imaging=false`). The hub then skips the imaging stage entirely: no XNAT project at the trusts, no PACS pull, and no imaging status on the project page. With imaging on, this cohort is rejected at submission, because an imaging project's cohort query must return an `accession_id` column and this one has none.
2. Upload [`app_files/`](app_files) as the model files of a **`standard`**-job-type model.
3. Submit [`query.sql`](query.sql) as the project's cohort query.

To run the same flow as an end-to-end smoke test against a running stack, use the `e2e_smoke_ehr` target. It passes `--no-imaging` for you and needs **no enrichment flags**:

```bash
make e2e_smoke_ehr
```

### How the project ID and query reach the trainer

`FLIP_PROJECT_ID` and `FLIP_QUERY` are read from environment variables (stubs in `.env.app`), **not**
CLI flags, because the SQL query contains spaces and FLARE splits task arguments on whitespace. `job.py` passes them to the
recipe, which writes the query into the generated `config_fed_client.json`. At run time the trainer reads it
from there via `load_query()`.

## Honest caveats (what a rigorous study would add)

This is a teaching example, not a validated clinical model. What a real patient-level prediction
study would address (FLIP#2517 tracks the redesign):

- **Observation window — this is where the score comes from.** Never-diagnosed persons contribute
  their whole history, while positives have a truncated pre-diagnosis window. The export keeps about
  ten years of visits (2009 to early 2019) and the median first diagnosis is in 1997, so a positive
  person has about 5 prior visits and a negative person about 28. Logistic regression on the same
  nine features (pooled cohort, 5-fold cross-validation) measures:

  | Features | AUROC |
  | --- | --- |
  | All nine | 0.93 |
  | `n_prior_visits` alone (fewer visits = positive) | 0.94 |
  | Without `n_prior_visits` and `n_prior_conditions` | 0.80 |
  | The five condition flags and `is_female` | 0.57 |

  Prediabetes does not predict the label here: 17 % of positives carry it before diagnosis against
  27 % of negatives. A rigorous design would define a per-person **index date**, a fixed look-back
  window for features and a fixed time-at-risk window for the outcome (see the OHDSI
  patient-level-prediction literature). A landmark at 1 January 2011 leaves 10 later diagnoses among
  750 adults at risk, so that design needs a larger cohort than this export.
- **The sites are one population.** The two sites are a `person_id` modulo split, so a model trained
  on one site alone scores the same as the federated one. The run shows the federated pipeline
  working, not a gain from federation.
- **Not an at-risk cohort.** Children are included (147 persons under 18), and `age` is taken in 2023,
  not at diagnosis.
- **No lab/vital values.** The 1k Synthea-OMOP export carries no numeric measurements
  (`value_as_number` is empty throughout), which is why the features are condition-history flags
  rather than HbA1c/BMI values.

## Swapping the label

To use a different label (e.g. another condition in the dataset), change the label SNOMED code in both
[`datasets/synthea/build_synthea_dataframe.py`](../../../datasets/synthea/build_synthea_dataframe.py) and `query.sql` (see [Data](#data)). Prefer labels with ≥30 positives per site. Below that, the
builder warns that validation AUROC will be mostly noise.
