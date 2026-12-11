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
| Dataset (dev stack) | `make -C trust load-synthea-ehr KIT=GSTT` and `KIT=KCH` |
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

The reference dataset is a fully synthetic cohort of 29,028 patients, generated with
[Synthea](https://github.com/synthetichealth/synthea) v3.3.0 and converted to the OMOP Common Data
Model with OHDSI's ETL-Synthea. It is published as `omop-csv/synthea_ehr_project` on the
[`londonaicentre/trust-data`](https://huggingface.co/datasets/londonaicentre/trust-data) dataset —
anonymous HTTPS, no credentials, no privacy restrictions, about 120 MB. Synthea generates
realistic-but-fake patients from disease-progression modules; the published tables are the extract
`query.sql` reads (the dataset card lists the columns and rows kept; how the cohort was made is in
[`datasets/synthea/conversion/`](../../../datasets/synthea/conversion/README.md)). The download is
checked against the sha256 that `trust/.data_manifest.json` pins for each table. 16,593 of the patients are
adults at risk on the index date, and 578 of them (3.5 %) are diagnosed in follow-up.

There are **two** data paths, because there are two ways to run the tutorial:

### 1. Local simulation — a derived CSV

For `make run-tutorial` (the FLARE simulator), the cohort is a local CSV:

```bash
make -C fl-tutorials download-synthea-data
```

That runs [`datasets/synthea/build_synthea_dataframe.py`](../../../datasets/synthea/build_synthea_dataframe.py), which downloads
seven OMOP tables (`person`, `location`, `condition_occurrence`, `visit_occurrence`, `observation`,
`measurement`, `death`), derives **one feature row per person at risk**, and writes
`fl-tutorials/data/synthea/dataframe.csv` plus per-site `site1/`/`site2/` splits (`person_id` modulo —
the same convention the mock trusts use) and `sites.csv`, every person's site under the other ways of
cutting the cohort (`--split-by`). Nothing is committed; the raw tables
are cached under `fl-tutorials/data/synthea/.synthea-raw/`.

### 2. On the platform — loaded into OMOP

For a real deployed run (or a `make e2e_smoke` against the dev stack), each trust's data-access-api
executes [`query.sql`](query.sql) against that trust's OMOP database. The **shipped mock OMOP carries
no `condition_occurrence` rows**, so before running the tutorial on the dev stack you load the same
Synthea data into each trust's OMOP once:

```bash
make -C trust load-synthea-ehr KIT=GSTT
make -C trust load-synthea-ehr KIT=KCH
```

Details: [`trust/omop-db/README.md`](../../../../trust/omop-db/README.md), "Tutorial cohorts: Synthea EHR and ADNI".

- **Trust on Kubernetes:** it publishes no host port. Use the port-forward form in
  [`trust/deploy/helm/README.md`](../../../../trust/deploy/helm/README.md) ("Local clusters (kind)"), then restart its data-access-api.
- **Real trust:** skip this step. Real condition data is already there, and `query.sql` runs against it unchanged.

The builder's feature logic deliberately **mirrors `query.sql`** (the SQL a deployed run sends to
each trust). Both pin the label SNOMED code and the feature codes in one place each, and both limit the cohort to persons with at least one condition recorded before the index date. This is a reasonable 'has clinical history' inclusion criterion, and it also excludes the dev mock's imaging-only persons. **If you change one, change the other to match.**

## Features and label

[`app_files/config.json`](app_files/config.json)'s `FEATURES` list defines the model inputs — the
order is the input layout, and the model sizes its first layer from the list length:

| Feature | Meaning |
| --- | --- |
| `age` | Age in 2016, the index year |
| `is_female` | `gender_concept_id == 8532` |
| `has_prediabetes` | SNOMED `15777000`, any time before the index date |
| `has_hypertension` | SNOMED `59621000` or `38341003` (Synthea has used both) |
| `has_hyperlipidemia` | SNOMED `55822004` |
| `has_obesity` | SNOMED `162864005` or `408512008`, among the conditions or the observations |
| `n_conditions_lookback` | Distinct condition codes first recorded in the look-back window |
| `n_visits_lookback` | Visits in the look-back window |
| `bmi` | Last look-back value of LOINC `39156-5` |
| `hba1c` | Last look-back value of LOINC `4548-4` |
| `systolic_bp` | Last look-back value of LOINC `8480-6` |

The cohort is a **landmark (index-date) cohort**, so every person is described over the same window:

| | |
| --- | --- |
| Index date | 1 January 2016 |
| Look-back (counts and last measurements) | 1 January 2011 up to the index date |
| Follow-up (the label) | the index date up to 1 January 2026 |
| At risk | adults (18 or over), alive and never diagnosed at the index date, with at least one look-back visit and one earlier condition |

`LABEL_COLUMN` (`label_t2dm`) is 1 for a first type-2-diabetes diagnosis (SNOMED `44054006`) in
follow-up. Every feature reads only what was recorded before the index date and the label only what
came after, so the label cannot leak into its own features and a diagnosed person's history is not
cut shorter than anyone else's. A missing measurement is imputed with the site's training median.

Codes are matched on the `*_source_value` columns (the raw SNOMED and LOINC codes, as Synthea emits
them), so the query needs **no concept/vocabulary tables** and runs on a vocabulary-free trust.

## Preprocessing

[`app_files/feature_engineering.py`](app_files/feature_engineering.py) (byte-identical with the
[Flower version of this tutorial](../../../flower/tabular_classification/ehr_risk_prediction/README.md)) imputes missing values with medians and z-scores with mean/std fitted **on the local
training split only**. No fitted state crosses sites, so there is nothing to federate and no
train/eval leakage. The training loss is `BCEWithLogitsLoss` with `pos_weight` from the local class
balance (3.5 % positive); validation and test use the plain unweighted loss so sites of differing
prevalence stay comparable.

## The model

`config.json`'s `MODEL` key picks one of two models:

| `MODEL` | Model | Parameters |
| --- | --- | --- |
| `mlp` (shipped) | `Linear(n_features, 32) → ReLU → Dropout(0.2) → Linear(32, 1)` | about 420 |
| `logistic` | Logistic regression: `Linear(n_features, 1)` | 12 |

Both are plain torch modules, so both backends build them from the same factory and exchange
**state-dicts**, which is why the models are torch rather than scikit-learn. To compare the two on
the platform, upload the app twice into one project, once with each value: both models then train
on the same approved cohort.

## Metrics and best-model selection

Per-epoch `TRAIN_LOSS`, `VAL_LOSS`, `VAL-AUROC` and `VAL-ACCURACY` stream to the platform analytics;
cross-site evaluation reports `TEST_LOSS` / `TEST-AUROC` / `TEST-ACCURACY` on the held-out split.
`BEST_MODEL_METRIC` (`VAL-AUROC`) enables the server-side `IntimeModelSelector`, exactly as in the
imaging tutorials. On a split containing only one class, AUROC is undefined: it is computed as NaN and published to the platform as 0.0. A degenerate split therefore stays visible instead of silently being picked as "best".

## Expected performance

On the reference Synthea cohort (16,593 adults at risk, 578 diagnosed in follow-up) the aggregated
global model reaches about **0.72 held-out AUROC** after the default 5 rounds, and between 0.68 and
0.76 depending on the seed. A simulator run with the shipped seed gives 0.72 at site 1 and 0.77 at
site 2, in about a minute on a laptop CPU (0.71 and 0.78 with `MODEL` set to `logistic`). Each
site's held-out split holds about 58 diagnosed
persons, so two runs that differ by 0.02 are not different.

![ROC curves: logistic regression against the MLP trained federated, then the MLP trained at each site alone, federated and centralised when one site is small and when the sites differ in age](docs/model_comparison.png)

*Left: the two models `config.json`'s `MODEL` key offers, trained federated across two like-for-like
sites. Middle and right: the MLP trained at each site alone, federated, and centralised, under the
two site cuts where the curves separate. Held-out persons of both sites together, mean and ± 1 SD
over 10 seeds.*

The table has both models under five ways of cutting the cohort into two sites (`--split-by` in the
dataset builder). **Centralised** is one model trained on both sites' training data put together,
which a real deployment cannot do; it is the reference federation aims for. AUROC on the held-out
persons of both sites, mean ± SD over 10 seeds, the highest of each row in bold:

| Sites | Persons (diagnosed) | Model | First site alone | Second site alone | Federated | Centralised |
| --- | --- | --- | --- | --- | --- | --- |
| Like-for-like halves (`person_id`) | 8,349 (292) / 8,244 (286) | Logistic regression | 0.705 ± 0.019 | 0.707 ± 0.024 | **0.709 ± 0.022** | 0.708 ± 0.021 |
| | | MLP | 0.700 ± 0.024 | 0.705 ± 0.020 | **0.720 ± 0.019** | 0.719 ± 0.018 |
| Larger / smaller counties (`region`) | 9,458 (309) / 7,135 (269) | Logistic regression | 0.706 ± 0.020 | 0.707 ± 0.020 | **0.709 ± 0.021** | **0.709 ± 0.020** |
| | | MLP | 0.708 ± 0.021 | 0.687 ± 0.022 | **0.721 ± 0.017** | 0.715 ± 0.014 |
| Large / small site (`size`) | 14,984 (538) / 1,609 (40) | Logistic regression | **0.709 ± 0.021** | 0.673 ± 0.030 | 0.708 ± 0.021 | 0.708 ± 0.022 |
| | | MLP | 0.715 ± 0.017 | 0.619 ± 0.044 | 0.712 ± 0.016 | **0.717 ± 0.017** |
| More / fewer diagnosed (`outcome`) | 8,436 (379) / 8,157 (199) | Logistic regression | 0.705 ± 0.022 | 0.705 ± 0.020 | 0.707 ± 0.020 | **0.710 ± 0.021** |
| | | MLP | 0.703 ± 0.015 | 0.696 ± 0.016 | **0.721 ± 0.017** | 0.717 ± 0.019 |
| Younger / older (`age`) | 8,297 (202) / 8,296 (376) | Logistic regression | 0.627 ± 0.026 | 0.679 ± 0.017 | 0.687 ± 0.019 | **0.709 ± 0.020** |
| | | MLP | 0.609 ± 0.032 | 0.648 ± 0.015 | 0.670 ± 0.013 | **0.716 ± 0.015** |

What the comparison shows:

- **The two models score the same.** Federated, the MLP leads logistic regression by 0.01, inside
  the spread between seeds. The signal in these eleven features is close to linear.
- **Federated matches centralised in four of the five cuts**, for both models: like-for-like
  halves, regions, unequal sizes and unequal diagnosis rates. The data never left the sites and
  nothing was lost. Centralised is a reference, not a strict ceiling: where federated scores a few
  thousandths higher, the difference is smaller than its spread between seeds.
- **A small site gains the most.** With 1,600 persons and 40 diagnosed, a site's own MLP scores
  0.62 and varies widely between seeds; the federated model it helps train scores 0.71.
- **Logistic regression needs less data.** The small site's own logistic regression scores 0.67,
  and at sites of 8,000 persons it is already within 0.005 of the federated model. The MLP has
  more to gain from federation (about 0.02 at those sites) and more to lose alone.
- **Federated falls short of centralised when one predictor is distributed differently** (younger /
  older: 0.67 against 0.72 for the MLP, 0.69 against 0.71 for logistic regression, still above
  either site alone). Each site standardises its features with its own statistics, so the same
  standardised age means a different age at each site. Federated statistics would close part of
  that gap; the tutorial keeps per-site scaling for simplicity.

### Does a site do better on its own patients?

The table above scores every model on both sites' held-out persons together. A site asks a
narrower question: on *my* patients, is the federated model better than the one I can train alone?
The MLP on each site's own held-out persons (same runs, the highest of each row in bold):

| Site | Its own model | The other site's model | Federated | Centralised |
| --- | --- | --- | --- | --- |
| First half | 0.686 ± 0.023 | 0.700 ± 0.022 | **0.708 ± 0.024** | 0.707 ± 0.022 |
| Second half | 0.711 ± 0.035 | 0.716 ± 0.033 | **0.734 ± 0.025** | **0.734 ± 0.029** |
| Larger counties | 0.708 ± 0.033 | 0.684 ± 0.037 | **0.723 ± 0.027** | 0.712 ± 0.029 |
| Smaller counties | 0.690 ± 0.028 | 0.707 ± 0.026 | **0.718 ± 0.029** | 0.716 ± 0.031 |
| Large site | 0.711 ± 0.019 | 0.618 ± 0.044 | 0.708 ± 0.016 | **0.712 ± 0.018** |
| Small site | 0.637 ± 0.083 | 0.778 ± 0.056 | **0.784 ± 0.060** | **0.784 ± 0.054** |
| More diagnosed | 0.717 ± 0.020 | 0.703 ± 0.018 | **0.731 ± 0.018** | 0.726 ± 0.019 |
| Fewer diagnosed | 0.685 ± 0.040 | 0.679 ± 0.026 | **0.702 ± 0.030** | 0.700 ± 0.030 |
| Younger | 0.663 ± 0.045 | 0.509 ± 0.041 | 0.634 ± 0.047 | **0.680 ± 0.050** |
| Older | 0.697 ± 0.017 | 0.597 ± 0.033 | 0.685 ± 0.028 | **0.704 ± 0.017** |

- **A small site gains a lot** (0.64 → 0.78), and the gain comes from the large site's data.
- **A large or mid-sized site gains little on its own patients**: nothing for the large site
  beside a small one, 0.01 to 0.03 at sites of about 8,000 persons.
- **When the sites' populations differ strongly, a site's own model is the better one for its own
  patients** (younger / older: 0.66 against 0.63 federated at the younger site, 0.70 against 0.69
  at the older). The federated model is the only one that works at both: each site's own model
  drops to 0.51 to 0.60 on the other site's patients.
- Logistic regression shows the same pattern with smaller gains (small site 0.68 → 0.75; younger
  site 0.71 own against 0.67 federated). `make comparison-figure` prints its table too.

The small site's row rests on about 320 held-out persons and 8 diagnosed per seed, hence its wide
spread. So the honest answer to "will federation improve my site's score?" is: clearly, if the site
is small or the outcome is rare there; marginally, if the site already has plenty of data; and what
a large site gains is a model that holds up beyond its own patients.

The figure and tables come from `make comparison-figure` in this directory (about 15 minutes on a
laptop CPU). It trains with the app's own modules and hyperparameters and averages weights as the
FedAvg recipe does, outside the simulator; the simulator run above is the check that the two agree.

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

This is a teaching example on synthetic patients, not a validated clinical model. What a real
patient-level prediction study would address:

- **Deaths in follow-up.** A person who dies in follow-up without a diagnosis stays in the cohort
  as a negative (about 1,100 of the 16,593). A rigorous design would treat death as a competing
  risk or model time to diagnosis.
- **One fixed index date.** Everyone is assessed on the same calendar day. A real study would
  usually index each person on a clinical event (a visit, a birthday) and check several dates.
- **Follow-up is assumed complete.** Synthea records every person until death or the end of the
  simulation. Real records end when a patient moves away, which needs a censoring rule.
- **Discrimination only.** The tutorial reports AUROC and accuracy. A risk model also needs
  calibration, and a decision threshold chosen for its use.
- **Synthetic data.** The associations are the ones Synthea's disease modules encode, so the scores
  say how the pipeline behaves, not how well type 2 diabetes can be predicted.

## Swapping the label

To use a different label (e.g. another condition in the dataset), change the label SNOMED code in both
[`datasets/synthea/build_synthea_dataframe.py`](../../../datasets/synthea/build_synthea_dataframe.py) and `query.sql` (see [Data](#data)). Prefer labels with ≥30 positives per site. Below that, the
builder warns that validation AUROC will be mostly noise.
