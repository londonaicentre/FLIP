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

import { chartUnit, cohortSizeLabel, cohortUnit, countWithUnit } from "../cohort-units";

describe("cohortUnit", () => {
    it("counts an imaging project's rows as studies and a tabular one's as records", () => {
        expect(cohortUnit(true)).toBe("studies");
        expect(cohortUnit(false)).toBe("records");
    });

    it("treats a hub that omits the flag as imaging", () => {
        expect(cohortUnit(undefined)).toBe("studies");
    });
});

describe("countWithUnit", () => {
    it("names the unit, singular for one", () => {
        expect(countWithUnit(1, "studies")).toBe("1 study");
        expect(countWithUnit(1, "patients")).toBe("1 patient");
        expect(countWithUnit(1, "records")).toBe("1 record");
        expect(countWithUnit(0, "studies")).toBe("0 studies");
        expect(countWithUnit(145, "studies")).toBe(`${(145).toLocaleString()} studies`);
    });
});

describe("cohortSizeLabel", () => {
    it("counts an imaging cohort in studies, whatever the patient count", () => {
        expect(cohortSizeLabel(145, 120, true)).toBe("145 studies");
        expect(cohortSizeLabel(145, 120, undefined)).toBe("145 studies");
    });

    it("counts a tabular cohort in patients, with its records beside when they differ", () => {
        expect(cohortSizeLabel(36, 12, false)).toBe("12 patients (36 records)");
        expect(cohortSizeLabel(12, 12, false)).toBe("12 patients");
    });

    it("counts a tabular cohort in records when the patient count is not known", () => {
        expect(cohortSizeLabel(36, null, false)).toBe("36 records");
        expect(cohortSizeLabel(36, undefined, false)).toBe("36 records");
    });
});

describe("chartUnit", () => {
    it("counts age and sex per patient and modality per study", () => {
        expect(chartUnit("Age Distribution")).toBe("patients");
        expect(chartUnit("sex distribution")).toBe("patients");
        expect(chartUnit("Modality Distribution")).toBe("studies");
    });

    it("counts the per-person charts per patient and the per-study charts per study", () => {
        for (const name of ["Ethnicity Distribution", "Condition Distribution", "Studies Per Patient Distribution"]) {
            expect(chartUnit(name)).toBe("patients");
        }
        for (const name of ["Body Site Distribution", "Study Year Distribution"]) {
            expect(chartUnit(name)).toBe("studies");
        }
    });

    it("has no unit for a chart it does not know", () => {
        expect(chartUnit("Something Else")).toBeUndefined();
    });
});
