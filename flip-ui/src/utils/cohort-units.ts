/*
 * Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *     http://www.apache.org/licenses/LICENSE-2.0
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

// What one cohort row is (FLIP#2582). The trust refuses a cohort with more than one row per
// accession_id, or, with no such column, per person_id, so a cohort's record count is its study count
// for an imaging project and its patient count for a tabular one. Every figure built from it says which.

export type CohortUnit = "studies" | "patients";

const SINGULAR: Record<CohortUnit, string> = {
    studies: "study",
    patients: "patient"
};

// A project's cohort unit. A hub predating the has_imaging flag omits it, and absent means imaging.
export const cohortUnit = (hasImaging: boolean | undefined): CohortUnit => (hasImaging === false ? "patients" : "studies");

// "145 studies", "1 patient".
export const countWithUnit = (count: number, unit: CohortUnit): string =>
    `${count.toLocaleString()} ${count === 1 ? SINGULAR[unit] : unit}`;

// The unit each trust chart counts in. Age and sex belong to a patient and are counted once per
// patient; modality belongs to a study and is counted once per study, so one patient with a CT and
// an MR is one in the first two and two in the third. Keyed by the series name the trust sends.
const CHART_UNITS: Record<string, CohortUnit> = {
    "age distribution": "patients",
    "sex distribution": "patients",
    "modality distribution": "studies"
};

export const chartUnit = (chartName: string): CohortUnit | undefined => CHART_UNITS[chartName.trim().toLowerCase()];
