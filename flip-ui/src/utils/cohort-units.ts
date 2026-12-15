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

// What one cohort row is (FLIP#2582). The trust refuses an imaging cohort with more than one row per
// accession_id, so its record count is its study count. A tabular cohort may have one row per patient
// or one per visit or measurement, so its rows are records, and the trust reports the patients behind
// them beside the count. Every figure built from them says which.

export type CohortUnit = "studies" | "patients" | "records";

const SINGULAR: Record<CohortUnit, string> = {
    studies: "study",
    patients: "patient",
    records: "record"
};

// What a project's cohort rows are. A hub predating the has_imaging flag omits it, and absent means imaging.
export const cohortUnit = (hasImaging: boolean | undefined): CohortUnit => (hasImaging === false ? "records" : "studies");

// "145 studies", "1 patient".
export const countWithUnit = (count: number, unit: CohortUnit): string =>
    `${count.toLocaleString()} ${count === 1 ? SINGULAR[unit] : unit}`;

// A cohort's size: "145 studies" for imaging. A tabular cohort is counted in patients when the trusts
// reported them, with its records beside when a patient has more than one ("1,200 patients (4,800
// records)"), and in records alone when the patient count is not known (a trust that predates it).
export const cohortSizeLabel = (
    records: number,
    patients: number | null | undefined,
    hasImaging: boolean | undefined
): string => {
    const unit = cohortUnit(hasImaging);

    if (unit === "studies" || patients === null || patients === undefined) {
        return countWithUnit(records, unit);
    }

    const patientLabel = countWithUnit(patients, "patients");

    return patients === records ? patientLabel : `${patientLabel} (${countWithUnit(records, "records")})`;
};

// The unit each trust chart counts in. Age, sex, ethnicity and condition belong to a patient and are
// counted once per patient, as is the band of studies a patient has; modality, body site and study year
// belong to a study and are counted once per study, so one patient with a CT and an MR is one in the
// patient charts and two in modality. Keyed by the series name the trust sends.
const CHART_UNITS: Record<string, CohortUnit> = {
    "age distribution": "patients",
    "sex distribution": "patients",
    "ethnicity distribution": "patients",
    "condition distribution": "patients",
    "studies per patient distribution": "patients",
    "modality distribution": "studies",
    "body site distribution": "studies",
    "study year distribution": "studies"
};

export const chartUnit = (chartName: string): CohortUnit | undefined => CHART_UNITS[chartName.trim().toLowerCase()];
