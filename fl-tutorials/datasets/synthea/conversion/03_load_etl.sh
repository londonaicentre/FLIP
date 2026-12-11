#!/usr/bin/env bash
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
# Load Synthea's CSVs, build the vocabulary maps, run the event inserts the tutorial reads.
set -euo pipefail
source "$(dirname "$0")/env.sh"
for f in "$SYNTHEA_WORK"/out25k/csv/*.csv; do
  t=$(basename "$f" .csv)
  # Synthea writes some files the conversion has no table for (patient_expenses.csv).
  [ "$(psql_run -At -c "select to_regclass('native.$t') is not null")" = t ] || { echo "$t: no native table, skipped"; continue; }
  psql_run -c "truncate native.$t" -c "copy native.$t from '/w/out25k/csv/$t.csv' with (format csv, header)" | tail -1 | sed "s/^/$t: /"
done
psql_run -c "analyze"
etl_run 04_maps.R
# Without these the event inserts join the maps by sequential scan and run for hours.
psql_run -c "create index if not exists stsvm_code on cdm.source_to_standard_vocab_map(source_code)" \
  -c "create index if not exists stsvm2_code on cdm.source_to_source_vocab_map(source_code)" \
  -c "create index if not exists fvi_enc on cdm.final_visit_ids(encounter_id)" -c "analyze"
etl_run 05_events.R
psql_run -f - < "$ETL_DIR/06_death.sql"
psql_run -f - < "$ETL_DIR/08_location_county.sql"
psql_run -f - < "$ETL_DIR/07_reconcile.sql"
echo "ETL DONE"
