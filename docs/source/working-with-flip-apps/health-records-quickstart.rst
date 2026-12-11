..  Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.

.. _health-records-quickstart:

######################
A health-records model
######################

This page is for a model that learns from health records alone: tables in each Trust's OMOP database, with no
images. It takes you from a clone of the FLIP repository to a model trained on a local FLIP stack, using the type 2
diabetes risk tutorial, which ships for both FL frameworks. No step needs a GPU.

The tutorial's README explains the model, its features and its label:

- :gh:`NVIDIA FLARE version <fl-tutorials/nvflare/tabular_classification/ehr_risk_prediction/README.md>`
- :gh:`Flower version <fl-tutorials/flower/tabular_classification/ehr_risk_prediction/README.md>`

.. contents:: Steps
   :local:
   :depth: 1

***************************
Step 1 — Run the simulator
***************************

The simulator runs two federated sites on your machine from a local CSV. It needs no FLIP stack and no Docker. From
the root of the repository:

.. code-block:: shell

   make -C fl-tutorials download-synthea-data                                         # once, about 5 MB
   make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction                     # NVIDIA FLARE
   make -C fl-tutorials run-tutorial TUTORIAL=ehr_risk_prediction FL_BACKEND=flower   # Flower

The data is the public synthetic `Synthea dataset in OMOP format <https://registry.opendata.aws/synthea-omop/>`__, so
there is nothing to apply for. Each run takes a minute or two and ends with the global model's held-out AUROC.

This is where you change the model. The app reads its cohort with ``flip.get_dataframe``, one row per person, so
the same code later runs unchanged at each Trust.

**************************************
Step 2 — Load the records into a stack
**************************************

Start a local stack as described in :doc:`../deploy-flip/deploy-local-dev`. Its Trusts' OMOP databases hold no
condition records, so load the same Synthea data into each, once:

.. code-block:: shell

   make -C trust load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5434   # GSTT
   make -C trust load-synthea-ehr TRUST_INDEX=2 OMOP_DB_PORT=5436   # KCH

Each load takes a few seconds and gives the Trust its own half of the dataset. The ports are those in the Trusts'
kit files (``OMOP_DB_PORT`` in ``trust/.env.GSTT.development`` and ``trust/.env.KCH.development``); use those if
you changed them.

If you ran a cohort query against a Trust before loading it, restart its data-access API, which keeps a query's
result, empty ones included:

.. code-block:: shell

   docker restart trust1-data-access-api-1 trust2-data-access-api-1

The names are the default stack's; with ``FLIP_INSTANCE`` set they carry its prefix, and ``docker ps`` lists them.

On a real Trust you skip this step: ``query.sql`` runs against the Trust's own records unchanged.

*****************************
Step 3 — Run the smoke test
*****************************

The end-to-end smoke test does what a researcher would do in the web interface: it creates a project with imaging
turned off, runs the tutorial's cohort query at both Trusts, stages and approves the project, uploads the app,
trains it and downloads the results. It takes about a minute:

.. code-block:: shell

   make e2e_smoke_ehr                     # NVIDIA FLARE
   make e2e_smoke_ehr FL_BACKEND=flower   # Flower, on a stack started with make up FL_BACKEND=flower

A pass ends with ``Smoke passed``. The project it made stays on the hub, so you can open it in the web interface.

******************************************
Step 4 — Do the same in the web interface
******************************************

Sign in at ``http://localhost:<UI_PORT>`` and follow :doc:`../user-guides/getting-started`, with three differences:

- Create the project with **Includes imaging data** turned off. You cannot change it later, and an imaging project
  must have a query that returns ``accession_id``.
- Use the tutorial's ``query.sql`` as the cohort query. It returns one row per person, with ``person_id``, the
  features and the label.
- Upload the tutorial's ``app_files/`` (NVIDIA FLARE) or ``app/`` folder (Flower) as the model files, with job type
  ``standard``. There is no data enrichment, but you still switch on **Dataset enriched** to confirm the data is
  ready before you start training.

**********
Where next
**********

- :ref:`create-cohort-query` — what a cohort query must return, and what it may contain.
- :doc:`create-flip-app-from-flare` or :doc:`create-flip-app-from-flower` — adapting your own app.
