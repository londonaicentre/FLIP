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
# Export the tutorial's extract of the converted cohort: the columns and rows query.sql reads, plus
# race_concept_id, which the cohort page's ethnicity chart reads (FLIP#2590).
# Visits and measurements start at the look-back window (2011-01-01); nothing earlier is read.
set -euo pipefail
source "$(dirname "$0")/env.sh"
OUT=${1:?output dir, e.g. <dir>/synthea_ehr_project}
mkdir -p "$OUT"
q() { psql_run -c "\\copy ($2) to stdout csv header" > "$OUT/$1.csv"; }
q person "select person_id, gender_concept_id, year_of_birth, birth_datetime, location_id, race_concept_id from cdm.person order by person_id"
q location "select location_id, city, state, zip, county from cdm.location order by location_id"
q condition_occurrence "select person_id, condition_start_date, condition_source_value from cdm.condition_occurrence order by person_id, condition_start_date, condition_source_value"
q visit_occurrence "select person_id, visit_start_date, visit_end_date from cdm.visit_occurrence where visit_start_date >= date '2011-01-01' order by person_id, visit_start_date, visit_end_date"
q observation "select person_id, observation_date, observation_source_value from cdm.observation where observation_source_value in ('162864005', '408512008') order by person_id, observation_date, observation_source_value"
q measurement "select person_id, measurement_date, measurement_source_value, value_as_number from cdm.measurement where measurement_source_value in ('39156-5', '4548-4', '8480-6') and measurement_date >= date '2011-01-01' and value_as_number is not null order by person_id, measurement_date, measurement_source_value, value_as_number"
q death "select person_id, death_date from cdm.death order by person_id"
wc -l "$OUT"/*.csv; du -sh "$OUT"
