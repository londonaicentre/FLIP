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

library(ETLSyntheaBuilder)
cd <- DatabaseConnector::createConnectionDetails(dbms = "postgresql", server = paste0(Sys.getenv("PGHOST"), "/synthea"),
  user = "postgres", password = Sys.getenv("PGPW"), port = 5432, pathToDriver = "/drivers")
if ("CreateExtraIndices" %in% ls("package:ETLSyntheaBuilder"))
  tryCatch(ETLSyntheaBuilder::CreateExtraIndices(connectionDetails = cd, cdmSchema = "cdm", syntheaSchema = "native", syntheaVersion = "3.3.0"),
           error = function(e) cat("extra indices skipped:", conditionMessage(e), "\n"))
ETLSyntheaBuilder::CreateMapAndRollupTables(connectionDetails = cd, cdmSchema = "cdm", syntheaSchema = "native",
  cdmVersion = "5.4", syntheaVersion = "3.3.0")
cat("MAPS OK\n")
