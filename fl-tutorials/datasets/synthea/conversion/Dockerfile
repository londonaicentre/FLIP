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
#
# The conversion's R environment: OHDSI ETL-Synthea and the CDM DDL package at the commits the
# published cohort was converted with. A workbench image, built locally and never published.
FROM rocker/r-ver:4.4.1

RUN apt-get update && apt-get install -y --no-install-recommends \
      default-jdk libssl-dev libcurl4-openssl-dev libxml2-dev git \
    && rm -rf /var/lib/apt/lists/* \
    && R CMD javareconf
RUN R -e "install.packages(c('remotes','rJava','DBI','SqlRender','DatabaseConnector'))"
RUN R -e "remotes::install_github('OHDSI/CommonDataModel@4a910305b2cb74a4fc2b2c34baf44eb0542ff03f', upgrade='never')"
RUN R -e "remotes::install_github('OHDSI/ETL-Synthea@9ee6eb1b933c70af7b80711332aa92327af1f7c5', upgrade='never')"
ENV DATABASECONNECTOR_JAR_FOLDER=/drivers
RUN R -e "DatabaseConnector::downloadJdbcDrivers('postgresql', pathToDriver='/drivers')"
RUN R -e "library(ETLSyntheaBuilder); library(readr); cat('SMOKE OK\n')"
WORKDIR /work
