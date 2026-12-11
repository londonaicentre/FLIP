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

# The inserts the FLIP tutorials read. Drugs, procedures, devices, eras, payer plans and cost are left out
# (cost alone ran for over an hour in the September run); death is patched in 06_death.sql.
library(ETLSyntheaBuilder)
cd <- DatabaseConnector::createConnectionDetails(dbms = "postgresql", server = paste0(Sys.getenv("PGHOST"), "/synthea"),
  user = "postgres", password = Sys.getenv("PGPW"), port = 5432, pathToDriver = "/drivers")
conn <- DatabaseConnector::connect(cd)
run <- function(f, must = TRUE) {
  t0 <- Sys.time()
  sql <- SqlRender::loadRenderTranslateSql(sqlFilename = file.path("cdm_version/v540", f), packageName = "ETLSyntheaBuilder",
    dbms = "postgresql", cdm_schema = "cdm", synthea_schema = "native", synthea_version = "3.3.0",
    cdm_version = "5.4", cdm_source_name = "FLIP Synthea 25k", cdm_source_abbreviation = "FLIP-Synthea",
    cdm_holder = "London AI Centre", source_description = "Synthea v3.3.0, 25,000 living persons, full history, seed 2517",
    warnOnMissingParameters = FALSE)
  ok <- tryCatch({ DatabaseConnector::executeSql(conn, sql, progressBar = FALSE); TRUE },
    error = function(e) { cat("FAILED", f, ":", substr(conditionMessage(e), 1, 600), "\n"); if (must) stop(e); FALSE })
  cat(f, if (ok) "ok" else "skipped", round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1), "s\n")
}
for (f in c("insert_location.sql", "insert_care_site.sql", "insert_person.sql", "insert_observation_period.sql",
            "insert_provider.sql", "insert_visit_occurrence.sql", "insert_condition_occurrence.sql", "insert_cdm_source.sql")) run(f)
run("insert_observation.sql", must = FALSE)
run("insert_measurement.sql", must = FALSE)
DatabaseConnector::disconnect(conn)
cat("EVENTS OK\n")
