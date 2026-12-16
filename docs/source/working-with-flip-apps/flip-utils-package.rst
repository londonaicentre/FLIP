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

.. _flip-utils-package:

#######################
The flip Python package
#######################

``flip-utils`` is the Python package your app uses to reach FLIP. It is published on
`PyPI <https://pypi.org/project/flip-utils/>`_ and imported as ``flip``. Every FL client and server
image already has it installed, so an uploaded app imports it and never installs it. You install it only on your
own machine, to write the app and run it on the local simulator.

.. figure:: ../assets/fl/flip-app.svg
   :alt: Three areas. Your app: trainer.py or client_app.py, models.py, config.json and your own modules, uploaded
         to flip-api on the FLIP Central Hub. On the hub, flip-api hands the FL server your files on FLIP's template,
         and the FL server reports status, metrics and the trained model back to flip-api. At each Trust, the FL
         client opens a TLS connection to the FL server and runs your code, which calls flip.get_dataframe() on
         data-access-api (OMOP) and flip.get_by_accession_number() on imaging-api (XNAT).
   :target: ../_images/flip-app.svg

   Your files run on FLIP's template for the job type. At each Trust your code reads its data through ``flip``; the
   server side, which reports to the hub, is FLIP's.

*******
Install
*******

.. code-block:: bash

   pip install "flip-utils[nvflare,full]"   # an NVIDIA FLARE app
   pip install "flip-utils[flower,full]"    # a Flower app

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Extra
     - What it adds
   * - ``nvflare``
     - NVIDIA FLARE, for ``flip.nvflare``
   * - ``flower``
     - Flower, for ``flip.flower``
   * - ``full``
     - The ML stack (PyTorch, MONAI, …), for training code and ``flip.export``
   * - ``segmentation``
     - TotalSegmentator, for inference jobs that run it; install it with ``full``

Install the version your FLIP deployment runs, so the simulator behaves as the platform does. A FLIP release's FL
images are built from the ``flip-utils`` at its tag, so that version is ``__version__`` in
``flip-utils/flip/__init__.py`` at the tag: for FLIP v0.19.0, see
`v0.19.0/flip-utils/flip/__init__.py <https://github.com/londonaicentre/FLIP/blob/v0.19.0/flip-utils/flip/__init__.py>`_.
The two version numbers are kept separately and need not match.

***************
The FLIP object
***************

``FLIP()`` returns the object your code calls. It connects to the Trust's services on its own, so it needs no
configuration:

.. code-block:: python

   from flip import FLIP

   flip = FLIP()
   cohort = flip.get_dataframe(project_id, query)   # the cohort query's rows, as a pandas DataFrame

Only some of its methods belong in your code. The FL clients hold no Central Hub credential, so a call that reaches
the hub fails there.

.. list-table::
   :header-rows: 1
   :widths: 34 40 26

   * - Method
     - What it does
     - Call it from
   * - ``get_dataframe``
     - Runs the project's cohort query on the Trust's OMOP database and returns the rows
     - Your client code
   * - ``get_by_accession_number``
     - Fetches a study's images from the Trust's XNAT and returns the local folder
     - Your client code, usually through ``StudyFetcher``
   * - ``add_mask``, ``add_resource``
     - Store a mask, or other files, on a scan in the Trust's XNAT
     - Your client code (inference jobs)
   * - ``update_status``, ``upload_results_to_s3``
     - Report the model's status; upload the results users download
     - The server side: FLIP's on FLARE, the template ``ServerApp`` on Flower
   * - ``send_metrics``, ``send_event``, ``send_handled_exception``, ``cleanup``
     - Used by FLIP's server components
     - Not from your app

Each call's arguments and behaviour are described in :ref:`flip-package-calls`.

**Metrics** reach the model page without ``send_metrics``. A FLARE trainer logs them with
``SummaryWriter.add_scalar``, and a Flower client returns them in its reply; the FL server forwards them to the hub.
The guides show both: :doc:`create-flip-app-from-flare` and :doc:`create-flip-app-from-flower`.

**********************
Other helpers for apps
**********************

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Module
     - Use it to
   * - ``flip.studies``
     - Fetch each study in the cohort with ``StudyFetcher``, which skips and counts a study the Trust has no
       images for; its ``check()`` stops the job when too few could be fetched
   * - ``flip.training``
     - Skip a batch whose labels are all masked, or whose loss is not finite (``skip_degenerate_batch``; needs the
       ``full`` extra)
   * - ``flip.constants``
     - Name image resource types (``ResourceType``), model states (``ModelStatus``) and job types (``JobType``)
   * - ``flip.nvflare.recipes``
     - Describe a FLARE job in ``job.py`` to run it on the simulator (``FlipFedAvgRecipe``, ``FlipFedOptRecipe``,
       ``FlipEvalRecipe``, ``FlipInferenceRecipe``)
   * - ``flip.flower.identity``
     - Name the site a Flower client runs at, and split the cohort into train, validation and test by patient
   * - ``flip.flower.model_state``
     - Send and load a Flower model's floating-point state
   * - ``flip.flower.privacy``
     - Add local differential privacy to a Flower client (``flip_local_dp_mod``)
   * - ``flip.flower.strategy``
     - Aggregate on the Flower server with FLIP's reporting (``FlipFedAvg``); the template's ``ServerApp`` uses it
   * - ``flip.export``
     - Package a trained checkpoint as a MONAI bundle for clinical deployment
       (:doc:`wrap-model-for-deployment`)
   * - ``flip.xnat`` and the ``flip-xnat`` command
     - Upload labels into a Trust's XNAT before training, from your workstation rather than in a job
       (:ref:`data-enrichment`)

The rest of the package runs FLIP itself: the FLARE server components, controllers and site configuration under
``flip.nvflare``, and ``flip.monai``, the groundwork for importing MONAI Model Zoo training bundles, which is not
yet an app you can upload. Your app does not import them. Every module is in the :doc:`/api-reference`.

*****************
Local development
*****************

With ``LOCAL_DEV=true``, ``FLIP()`` reads local files instead of the Trust's services, and calls that would reach
the hub only log what they would have sent.

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Variable
     - What it does
   * - ``DEV_DATAFRAME``
     - A CSV that ``get_dataframe`` returns as it is. Give it the columns your cohort query returns: ``accession_id``
       for an imaging project, ``person_id`` for a health-records one
   * - ``DEV_IMAGES_DIR``
     - ``get_by_accession_number`` returns ``DEV_IMAGES_DIR/<accession_id>``. A missing folder is created empty, so
       that study gives no samples rather than an error
   * - ``DEV_MASKS_DIR``
     - Optional. ``add_mask`` writes masks here instead of uploading them

The tutorials set these in their ``.env.app``. To run one on the simulator from the repository root:

.. code-block:: bash

   make -C fl-tutorials download-xray-data
   make -C fl-tutorials run-tutorial TUTORIAL=xray_classification                    # FLARE
   make -C fl-tutorials run-tutorial TUTORIAL=xray_classification FL_BACKEND=flower  # Flower

The guides cover local runs in full: :ref:`flare-local-testing` for FLARE, and :doc:`create-flip-app-from-flower`
for Flower.
