-- Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--     http://www.apache.org/licenses/LICENSE-2.0
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

\echo == reconciliation
select (select count(*) from native.patients) patients, (select count(*) from cdm.person) person,
       (select count(*) from native.patients where deathdate is not null) deathdate,
       (select count(distinct patient) from native.encounters where code = '308646001') death_cert,
       (select count(*) from cdm.death) death_rows, (select count(*) from cdm.death where cause_concept_id = 0) death_no_cause;
select (select count(*) from native.encounters) encounters, (select count(*) from cdm.visit_occurrence) visits,
       (select count(*) from native.conditions) conditions, (select count(*) from cdm.condition_occurrence) condition_occurrence,
       (select count(*) from cdm.observation) observation, (select count(*) from cdm.measurement) measurement,
       (select count(*) from cdm.observation_period) observation_period;
select condition_source_value, count(distinct person_id) persons, min(condition_concept_id) concept
from cdm.condition_occurrence where condition_source_value in ('44054006','15777000','59621000','55822004') group by 1;
select observation_source_value, count(distinct person_id) persons from cdm.observation where observation_source_value in ('162864005','408512008') group by 1;
