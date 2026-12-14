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

import { chartUnit, cohortUnit, countWithUnit } from "../cohort-units";

describe("cohortUnit", () => {
    it("counts an imaging project in studies and a tabular one in patients", () => {
        expect(cohortUnit(true)).toBe("studies");
        expect(cohortUnit(false)).toBe("patients");
    });

    it("treats a hub that omits the flag as imaging", () => {
        expect(cohortUnit(undefined)).toBe("studies");
    });
});

describe("countWithUnit", () => {
    it("names the unit, singular for one", () => {
        expect(countWithUnit(1, "studies")).toBe("1 study");
        expect(countWithUnit(1, "patients")).toBe("1 patient");
        expect(countWithUnit(0, "studies")).toBe("0 studies");
        expect(countWithUnit(145, "studies")).toBe(`${(145).toLocaleString()} studies`);
    });
});

describe("chartUnit", () => {
    it("counts age and sex per patient and modality per study", () => {
        expect(chartUnit("Age Distribution")).toBe("patients");
        expect(chartUnit("sex distribution")).toBe("patients");
        expect(chartUnit("Modality Distribution")).toBe("studies");
    });

    it("has no unit for a chart it does not know", () => {
        expect(chartUnit("Something Else")).toBeUndefined();
    });
});
