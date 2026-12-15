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
# How the Synthea cohort was made

The health-records tutorial reads `omop-csv/synthea_ehr_project` on
[`londonaicentre/trust-data`](https://huggingface.co/datasets/londonaicentre/trust-data). You do not
need anything here to run the tutorial: `make -C fl-tutorials download-synthea-data` downloads the
published tables. This directory is the record of how they were produced, for whoever publishes the
next version.

The scripts are the ones the published cohort (data version `20261211`) was made with, with the
machine's paths turned into two variables, plus one flag: `00_generate.sh` now pins the end of the
simulation with `-e 20261211` (FLIP#2590). The published run had no `-e`, so Synthea simulated up to
the moment it started, on 11 December; an unpinned rerun four days later came out with 8 more
persons. Rerun from this directory with the date pinned, the generation and the conversion
reproduce the published `person`, `death`, `location` and `observation` byte for byte (`person`
without its `race_concept_id` column, added at `20261215`). `visit_occurrence`,
`condition_occurrence` and `measurement` differ in 300 of 4.3 million rows, all dated from 28
November on, because the published run also simulated part of 11 December. Two pinned runs on Synthea's
default thread pool write the same rows in a different order; only allergy reactions and payer
totals differ, and the export reads neither.

## What it takes

- A Linux host with Docker, Java 11 or later, about 100 GB of disk and 16 GB of memory for Synthea.
- `synthea-with-dependencies.jar` v3.3.0, saved as `synthea.jar` (`00_generate.sh` checks its sha256).
- An [OHDSI Athena](https://athena.ohdsi.org/) vocabulary export with SNOMED and LOINC
  (`CONCEPT.csv`, `VOCABULARY.csv`, …). It is licensed per site and is not in this repository or
  on the dataset.
- Two to three hours, most of it the conversion.

## Steps

```bash
export SYNTHEA_WORK=/path/with/space      # holds synthea.jar; the CSVs and the database land here
export SYNTHEA_VOCAB=/path/to/athena/export
cd fl-tutorials/datasets/synthea/conversion

docker build -t flip-etl-synthea:latest .
./00_generate.sh                          # 29,028 patients (25,000 alive), 19 GB of CSV
./01_setup.sh                             # Postgres, the CDM 5.4 and Synthea DDL, the vocabulary
./03_load_etl.sh                          # load, map, convert, then print the reconciliation
./09_export.sh "$SYNTHEA_WORK/publish/synthea_ehr_project"

make -C trust publish-trust-data VERSION=<YYYYMMDD> OMOP_CSV="$SYNTHEA_WORK/publish" CARD=<dataset README.md>
```

`01_setup.sh` and `03_load_etl.sh` run `02_ddl.R`, `04_maps.R`, `05_events.R` and the three SQL
files themselves. Remove the container and `$SYNTHEA_WORK` when the export is published.

## Where it departs from ETL-Synthea

- **Only the tables the tutorial reads are converted** (`05_events.R`): persons, locations, visits,
  conditions, observations and measurements. Drugs, procedures, devices, eras and cost are left out.
- **Deaths** (`06_death.sql`): upstream drops a death whose cause does not map to a condition and
  never reads a patient with a death date but no death-certificate encounter. Here every dead
  patient gets one row.
- **Counties** (`08_location_county.sql`): upstream leaves `location.county` empty; it is filled
  from Synthea's patients table, and the tutorial's `region` site cut reads it.
- **Extra indexes** on the vocabulary maps (`03_load_etl.sh`), without which the conversion runs
  for many hours.

## What the run printed

| | |
| --- | --- |
| Patients / `person` rows | 29,028 / 29,028 |
| Patients with a death date / `death` rows | 4,028 / 4,028 |
| `visit_occurrence` | 5,048,054 |
| `condition_occurrence` | 1,030,215 |
| `observation` | 24,454,724 |
| `measurement` | 47,297,820 |
| Persons with type 2 diabetes / prediabetes / hypertension / hyperlipidaemia | 2,069 / 11,034 / 10,598 / 3,024 |

The export keeps the columns and rows `query.sql` reads: visits and measurements from 2011 onwards,
three measurement codes and two observation codes. The dataset card lists them.
