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

-- EHR risk-prediction cohort: who develops type 2 diabetes in the ten years after an index date.
-- One row per person; the feature columns are the ones config.json's FEATURES lists, plus the label.
--
-- The design is a landmark (index-date) cohort, so every person is described over the same window:
--   index date    2016-01-01
--   look-back     2011-01-01 up to the index date  (counts and the last measurements)
--   follow-up     the index date up to 2026-01-01  (the label)
-- At risk: adults (18 or over in 2016), alive at the index date, never diagnosed before it, with at
-- least one visit in the look-back window (so they are under observation) and at least one condition
-- recorded before the index date (a clinical history: on a mock trust this also keeps out the
-- imaging cohorts' persons, who have visits and no conditions). The risk-factor flags read the whole
-- history before the index date; a person who dies in follow-up without a diagnosis stays in the
-- cohort as a negative (see the tutorial README).
--
-- Codes are matched on the *_source_value columns (SNOMED and LOINC codes, as Synthea emits them),
-- so the query needs no concept/vocabulary tables. Hypertension accepts both codes Synthea has used.
-- The obesity findings are read from condition_occurrence and observation: a vocabulary-mapped
-- conversion routes SNOMED findings to observation, an unmapped one leaves them with the conditions.
--
-- Dates are compared as ISO literals, with no date arithmetic, so the query also runs unchanged
-- on SQLite. datasets/synthea/build_synthea_dataframe.py mirrors this logic in pandas and
-- tests/datasets/synthea/ pins the two together: change one, change the other.
WITH first_dx AS (
    SELECT
        co.person_id,
        MIN(co.condition_start_date) AS dx_date
    FROM
        omop.condition_occurrence co
    WHERE
        co.condition_source_value = '44054006' -- SNOMED: type 2 diabetes mellitus
    GROUP BY
        co.person_id
),
visits AS (
    SELECT
        vo.person_id,
        COUNT(*) AS n_visits_lookback
    FROM
        omop.visit_occurrence vo
    WHERE
        vo.visit_start_date >= '2011-01-01'
        AND vo.visit_start_date < '2016-01-01'
    GROUP BY
        vo.person_id
),
conditions AS (
    SELECT
        co.person_id,
        MAX(CASE WHEN co.condition_source_value = '15777000' THEN 1 ELSE 0 END) AS has_prediabetes,
        MAX(CASE WHEN co.condition_source_value IN ('59621000', '38341003') THEN 1 ELSE 0 END) AS has_hypertension,
        MAX(CASE WHEN co.condition_source_value = '55822004' THEN 1 ELSE 0 END) AS has_hyperlipidemia,
        MAX(CASE WHEN co.condition_source_value IN ('162864005', '408512008') THEN 1 ELSE 0 END) AS has_obesity,
        COUNT(DISTINCT CASE WHEN co.condition_start_date >= '2011-01-01' THEN co.condition_source_value END)
            AS n_conditions_lookback
    FROM
        omop.condition_occurrence co
    WHERE
        co.condition_start_date < '2016-01-01'
    GROUP BY
        co.person_id
),
obesity_findings AS (
    SELECT DISTINCT
        o.person_id
    FROM
        omop.observation o
    WHERE
        o.observation_source_value IN ('162864005', '408512008')
        AND o.observation_date < '2016-01-01'
),
last_measured AS (
    -- The date of each person's last look-back reading of BMI, HbA1c and systolic blood pressure
    SELECT
        m.person_id,
        m.measurement_source_value,
        MAX(m.measurement_date) AS measurement_date
    FROM
        omop.measurement m
    WHERE
        m.measurement_source_value IN ('39156-5', '4548-4', '8480-6')
        AND m.measurement_date >= '2011-01-01'
        AND m.measurement_date < '2016-01-01'
        AND m.value_as_number IS NOT NULL
    GROUP BY
        m.person_id,
        m.measurement_source_value
),
measurements AS (
    SELECT
        m.person_id,
        MAX(CASE WHEN m.measurement_source_value = '39156-5' THEN m.value_as_number END) AS bmi,
        MAX(CASE WHEN m.measurement_source_value = '4548-4' THEN m.value_as_number END) AS hba1c,
        MAX(CASE WHEN m.measurement_source_value = '8480-6' THEN m.value_as_number END) AS systolic_bp
    FROM
        omop.measurement m
        JOIN last_measured lm ON lm.person_id = m.person_id
        AND lm.measurement_source_value = m.measurement_source_value
        AND lm.measurement_date = m.measurement_date
    WHERE
        m.value_as_number IS NOT NULL
    GROUP BY
        m.person_id
)
SELECT
    p.person_id,
    2016 - p.year_of_birth AS age,
    CASE WHEN p.gender_concept_id = 8532 THEN 1 ELSE 0 END AS is_female,
    c.has_prediabetes,
    c.has_hypertension,
    c.has_hyperlipidemia,
    CASE WHEN c.has_obesity = 1 OR ob.person_id IS NOT NULL THEN 1 ELSE 0 END AS has_obesity,
    c.n_conditions_lookback,
    v.n_visits_lookback,
    ms.bmi,
    ms.hba1c,
    ms.systolic_bp,
    CASE WHEN fd.dx_date < '2026-01-01' THEN 1 ELSE 0 END AS label_t2dm
FROM
    omop.person p
    JOIN visits v ON v.person_id = p.person_id
    JOIN conditions c ON c.person_id = p.person_id
    LEFT JOIN obesity_findings ob ON ob.person_id = p.person_id
    LEFT JOIN measurements ms ON ms.person_id = p.person_id
    LEFT JOIN first_dx fd ON fd.person_id = p.person_id
WHERE
    2016 - p.year_of_birth >= 18
    AND (fd.dx_date IS NULL OR fd.dx_date >= '2016-01-01')
    AND NOT EXISTS (
        SELECT 1 FROM omop.death d WHERE d.person_id = p.person_id AND d.death_date < '2016-01-01'
    )
-- Load-bearing, not cosmetic: without it the LIMIT below picks an unspecified set of rows in an
-- unspecified order, so two fetches of the same cohort can disagree. The Flower app fetches once
-- for training and again for evaluation and splits on person_id, so a differing row set would
-- shrink the held-out split rather than corrupt it -- but a stable order keeps the two fetches
-- identical, which is what makes a run reproducible.
ORDER BY
    p.person_id
LIMIT 20000
