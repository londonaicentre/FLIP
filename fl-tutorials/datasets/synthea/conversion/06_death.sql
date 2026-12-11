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

-- cdm.death, one row per dead person. Upstream insert_death.sql inner-joins the vocabulary map on the
-- cause, so a death whose cause is outside the Condition domain loses its whole row, and a patient
-- with a DEATHDATE but no death-certification encounter is never read. Here the cause is optional
-- (0 when unmapped) and patients.deathdate fills the rest.
truncate cdm.death;
with cause as (
    select source_code, min(target_concept_id) as target_concept_id, min(source_concept_id) as source_concept_id
    from cdm.source_to_standard_vocab_map
    where target_domain_id = 'Condition' and source_domain_id = 'Condition'
      and target_vocabulary_id = 'SNOMED' and source_vocabulary_id = 'SNOMED'
      and target_standard_concept = 'S' and target_invalid_reason is null
    group by source_code
), cert as (
    select distinct on (e.patient) e.patient, e.start, e.reasoncode
    from native.encounters e where e.code = '308646001' order by e.patient, e.start
)
insert into cdm.death (person_id, death_date, death_datetime, death_type_concept_id, cause_concept_id, cause_source_value, cause_source_concept_id)
select p.person_id, coalesce(c.start::date, pt.deathdate), coalesce(c.start, pt.deathdate::timestamp), 32817,
       coalesce(m.target_concept_id, 0), c.reasoncode, coalesce(m.source_concept_id, 0)
from native.patients pt
join cdm.person p on p.person_source_value = pt.id
left join cert c on c.patient = pt.id
left join cause m on m.source_code = c.reasoncode
where pt.deathdate is not null or c.patient is not null;
