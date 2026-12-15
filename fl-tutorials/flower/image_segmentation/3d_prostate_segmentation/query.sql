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

-- Every prostate bpMRI study, one row each, with the per-study clinical facts prostate_project
-- carries as observations, so a cohort can be narrowed on them (e.g. add `AND c.cspca = 'Yes'` or
-- `AND c.isup_grade_group >= 2`). A study has three image_occurrence rows, one per series (t2w, adc,
-- hbv) under one shared accession; `studies` keeps the first of them, so the row count is the study
-- count. The platform pulls a study with all its series by accession_id, and the app picks the scan
-- it trains on from the pulled files.
-- The segmentation labels themselves are not in OMOP: they arrive through XNAT data enrichment
-- (fl-tutorials/datasets/prostate/upload_prostate_labels_to_xnat.py).
-- person_id is what gives the project page its age and sex charts: a trust draws them only for a
-- cohort that returns it.
WITH clinical AS (
    SELECT
        o.visit_occurrence_id,
        MAX(CASE WHEN o.observation_concept_id = 602257 THEN o.value_as_number END) AS isup_grade_group,
        MAX(CASE WHEN o.observation_concept_id = 4163261 THEN yes_no.concept_name END) AS cspca,
        MAX(CASE WHEN o.observation_concept_id = 2128008964 THEN o.value_as_number END) AS max_pirads
    FROM omop.observation o
    LEFT JOIN omop.concept yes_no ON yes_no.concept_id = o.value_as_concept_id
    GROUP BY o.visit_occurrence_id
),
studies AS (
    SELECT MIN(io.image_occurrence_id) AS image_occurrence_id
    FROM omop.image_occurrence io
    WHERE io.anatomic_site_concept_id = 4165732 -- Prostatic structure
      AND io.modality_concept_id = 4013636      -- Magnetic resonance imaging
    GROUP BY io.accession_id
)
SELECT
    io.person_id,
    io.accession_id,
    io.image_occurrence_date AS "Image date",
    modality.concept_name AS "Modality",
    site.concept_name AS "Anatomy",
    c.isup_grade_group AS "ISUP grade group",
    c.cspca AS "Clinically significant cancer",
    c.max_pirads AS "PI-RADS"
FROM studies s
JOIN omop.image_occurrence io ON io.image_occurrence_id = s.image_occurrence_id
JOIN omop.concept modality ON modality.concept_id = io.modality_concept_id
JOIN omop.concept site ON site.concept_id = io.anatomic_site_concept_id
LEFT JOIN clinical c ON c.visit_occurrence_id = io.visit_occurrence_id
-- ORDER BY is load-bearing: the query is re-run at every platform stage (approval, image pull,
-- training), and without a deterministic order a LIMIT could hand each stage a different subset.
ORDER BY io.image_occurrence_id
LIMIT 1000
