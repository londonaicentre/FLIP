..
   Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at
       http://www.apache.org/licenses/LICENSE-2.0
   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

.. _deploy-local-dev:

################################
Run FLIP locally for development
################################

This page takes you from a fresh clone to a working FLIP on one Linux machine: a **Central Hub** and two example
Trusts, **GSTT** and **KCH**. Each Trust has its own APIs, OMOP database, mock PACS (Orthanc), imaging archive (XNAT)
and federated-learning (FL) client, filled with mock patients. Everything runs in Docker, and one command starts it.

This setup is for development and for trying FLIP out. It is not a production deployment: for that, see
:doc:`deploy-central-hub` and :doc:`deploy-trust-node`.

**You need no cloud account and no registry login.** Sign-in, email and file storage all have local stand-ins, and the
container images and mock patient data are public downloads.

.. contents:: On this page
   :local:
   :depth: 1

*************
Prerequisites
*************

- A Linux host. You only need an NVIDIA GPU for GPU training; everything else runs on the CPU.
- Docker Engine with the Compose plugin. On a GPU host, also the NVIDIA Container Toolkit.
- GNU Make, ``jq``, ``curl`` and `uv <https://docs.astral.sh/uv/>`_.
- These host ports free:

  .. list-table::
     :header-rows: 1
     :widths: 40 60

     * - Service
       - Default port
     * - FLIP web application
       - 44350
     * - Hub API
       - 8080
     * - FL API
       - 8000
     * - Hub database
       - 5432
     * - Keycloak (sign-in)
       - 8180
     * - Object store (files) and its console
       - 9000 and 9001
     * - The two Trusts
       - Listed in ``trust/.env.GSTT.development.example`` and ``trust/.env.KCH.development.example``,
         plus 18042, 18044, 18105 and 18107

`CONTRIBUTING.md <https://github.com/londonaicentre/FLIP/blob/develop/CONTRIBUTING.md#prerequisites>`__ has the minimum
versions, and the extra tools you need to change FLIP's code.

**************************
Step 1 — Clone the project
**************************

.. code-block:: bash

   git clone --branch develop https://github.com/londonaicentre/FLIP.git
   cd FLIP

The full history is about 1.4 GB. To run FLIP rather than work on it, add ``--depth 1`` to the clone: under 20 MB.

Run every command on this page from the repository root, as your own user. Do not use ``sudo``, which leaves files
behind that belong to root.

***************************************
Step 2 — (Optional) Change the settings
***************************************

The defaults work, so you can go straight to Step 3: the first start creates the settings file, ``.env.development``,
and generates its passwords and keys.

To change something before the first start, create the file yourself and edit it:

.. code-block:: bash

   cp .env.development.example .env.development

The settings you are most likely to change:

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Variable
     - What to set
   * - ``UI_PORT``
     - The port of the web application. Pick a free port above 1023 if 44350 is taken.
   * - ``ADMIN_USER_PASSWORD``
     - Your sign-in password, the same for every built-in user. Do not use ``#`` or ``$`` in it. To change it on a
       running stack, edit the file and run ``make reset-keycloak``.

Leave the other ``<placeholders>`` as they are: the first start fills them in and never replaces a value you set.

.. warning::

   Put comments on their own line. A comment after a value becomes part of the value.

You do not create the Trusts' settings files either. The first start makes one for each Trust,
``trust/.env.GSTT.development`` and ``trust/.env.KCH.development``, and fills in its credentials when it registers the
Trust with the hub. FLIP calls this file the Trust's **kit file**.

.. _local-dev-start:

***************************
Step 3 — Start the platform
***************************

.. code-block:: bash

   make up

The first run takes a while, because it downloads the images and loads each Trust's mock scans. Later runs skip what is
already there. In order, it:

#. creates the settings file and its secrets, if there is none;
#. creates the certificates for the two local FL networks;
#. pulls the published images and starts the hub;
#. registers the two Trusts with the hub and writes their kit files;
#. downloads the plugins for the Trusts' XNAT, and turns on Docker's Swarm mode, which XNAT uses to run its
   image-conversion jobs;
#. starts each Trust, loads its mock data and starts its XNAT.

It has finished when it prints ``All services started successfully!``. If it stops earlier, see `Troubleshooting`_.

.. warning::

   Every ``make up`` empties each Trust's XNAT, so it also removes the images that your projects pulled in. The rest of
   the data is kept.

To build the images from your checkout instead of pulling them, run ``make up BUILD=true``. It is slower, and you only
need it after changing a dependency or a Dockerfile.

A host that is already in a Docker swarm keeps it as it is. If that swarm listens on the network,
:ref:`onprem-swarm-loopback` says how to move it.

.. note::

   **A host that cannot reach the XNAT plugins' download sites**, behind a hospital firewall for example, needs them
   copied in first. On another machine, download the files marked ``plugin`` in :gh:`trust/xnat/artifacts.manifest`,
   keeping their names. Put them in one directory on the host and run this before ``make up``:

   .. code-block:: bash

      make -C trust prepare-artifacts ARTIFACTS_DIR=/path/to/dir

   Do the same after a pull that changes the manifest.

**************************
Step 4 — Sign in
**************************

Open ``http://localhost:44350`` (plain ``http``, and ``localhost`` rather than ``127.0.0.1``). Sign in as
``aicentreflip@gmail.com`` with the password in your settings file:

.. code-block:: bash

   grep ADMIN_USER_PASSWORD .env.development

The other built-in users are listed in ``flip-api/src/flip_api/utils/constants.py``. There is no second sign-in factor
in development.

The stack also serves:

.. list-table::
   :header-rows: 1
   :widths: 26 34 40

   * - Page
     - Address
     - Sign in with
   * - Hub API documentation
     - ``http://localhost:8080/api/docs``
     - No sign-in
   * - Keycloak console
     - ``http://localhost:8180/admin``
     - User ``admin``, and ``KEYCLOAK_ADMIN_PASSWORD`` from the settings file
   * - Object store console
     - ``http://localhost:9001``
     - Access key ``flip-dev``, secret key ``flip-dev-object-store``
   * - GSTT's XNAT
     - ``https://localhost:8105``
     - User ``flipAdmin``, and ``XNAT_ADMIN_PASSWORD`` from the Trust's kit file
   * - KCH's XNAT
     - ``https://localhost:8107``
     - The same, from KCH's kit file

Each XNAT has a self-signed certificate, so the browser warns. To stop the warning, import the Trust's own certificate
authority, ``trust/data/<CODE>/xnat/xnat-data/tls/ca.crt`` (``<CODE>`` is ``GSTT`` or ``KCH``).

If your browser is on another machine
=====================================

Forward every port the browser uses, and keep ``localhost`` in the address bar:

.. code-block:: bash

   ssh -N -L 44350:localhost:44350 -L 8080:localhost:8080 -L 8180:localhost:8180 \
          -L 9000:localhost:9000 -L 9001:localhost:9001 \
          -L 8105:localhost:8105 -L 8107:localhost:8107 \
          <user>@<stack-host>

Do not leave out port 9000. The browser uploads model files and downloads results straight from the object store, so
without it sign-in works but every upload fails.

************************
Step 5 — Check it works
************************

The end-to-end smoke test creates a project, runs a cohort query, imports images, trains a model and downloads the
results. It takes several minutes:

.. code-block:: bash

   make e2e_smoke

To do the same by hand, follow :doc:`../user-guides` with the x-ray tutorial, in
``fl-tutorials/nvflare/image_classification/xray_classification/``:

- the cohort query is ``query_novocab.sql``, and each Trust should report about 300 patients;
- the model files are in ``app_files/``.

If a cohort comes back empty or suppressed:

- **The Trusts hold only the mock chest X-ray project.** A query for other data, such as CT scans, finds nothing.
- **A query that looks clinical concepts up by name finds nothing** until you load the OMOP vocabulary (next section).
- **A very small cohort** is reported in the same way as an empty one, to protect patients' privacy.

To train on health records alone, with no images, see :doc:`../working-with-flip-apps/health-records-quickstart`.

.. _local-dev-vocabulary:

**********************************
Optional: load the OMOP vocabulary
**********************************

The OMOP vocabulary is the dictionary behind clinical concepts: SNOMED CT, LOINC and others. You need it only for a
cohort query that looks concepts up by name, such as the tutorials' own ``query.sql``. The x-ray tutorial's
``query_novocab.sql`` and the smoke test do without it.

The vocabulary is licensed, so FLIP cannot publish it. Each site downloads its own copy:

#. Request an export from `OHDSI Athena <https://athena.ohdsi.org/>`_, with a free account and under your own licences.
   `The core vocabulary bundle
   <https://github.com/londonaicentre/FLIP/blob/develop/trust/omop-db/README.md#the-core-vocabulary-bundle>`__ lists the
   vocabularies to choose.
#. Unzip the export into ``trust/omop-db/data/vocab_aicentre_core_20240916/``. The loader looks for this exact folder,
   with ``CONCEPT.csv`` and the other files directly in it.
#. Load it into both Trusts, then restart the services that cache query results. You need ``psql``, PostgreSQL's
   command-line client, on the host:

   .. code-block:: bash

      make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.GSTT.development
      make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.KCH.development

      docker restart trust1-data-access-api-1 trust2-data-access-api-1

   Each load takes around fifteen minutes.

Afterwards the ``omop.concept`` table holds about six million rows, against under ten thousand before. To run the smoke
test with a query that needs the vocabulary:

.. code-block:: bash

   make e2e_smoke QUERY_FILE=fl-tutorials/nvflare/image_classification/xray_classification/query.sql

.. note::

   **AI Centre developers** can skip the first two steps: with the AI Centre's AWS sign-in, the load command downloads
   the AI Centre's own copy. See `Setting up AWS access
   <https://github.com/londonaicentre/FLIP/blob/develop/docs/developer/dev-environment.md#setting-up-aws-access>`__ in
   the developer guide.

**************
Day-to-day use
**************

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Command
     - Does
   * - ``make down``
     - Stop everything (data is kept)
   * - ``make up-no-trust``
     - Start the hub and its FL services, without the Trusts
   * - ``make up-trusts``
     - Start the Trusts only, against a hub that is already running
   * - ``make central-hub``
     - Start the hub API, its database, Keycloak and the object store only. It runs in the foreground and holds the
       terminal.
   * - ``make restart-no-trust``
     - Recreate the hub API container alone, in the background. The database,
       the FL services and the trusts keep running; a stopped database, Keycloak
       or object store is started first.
   * - ``make up BUILD=true``
     - Rebuild images after a dependency or Dockerfile change. Ordinary source edits are bind-mounted and reload live
       (see `Running the stack
       <https://github.com/londonaicentre/FLIP/blob/develop/CONTRIBUTING.md#running-the-stack-pull-vs-build>`__).
   * - ``make up FL_BACKEND=flower``
     - Use Flower instead of FLARE (``make up`` provisions its networks too). See
       the :gh:`Flower service guide <fl-services/flower/README.md>`.
   * - ``make clean-object-store``
     - Empty the local object store
   * - ``make reset``
     - Stop everything and delete its data, the hub's and the Trusts', so the
       next ``make up`` starts afresh. Your settings file and the kit files
       stay. It asks first.

Where the Trusts keep their data
================================

The two Trusts run as separate Compose projects, ``trust1`` (GSTT) and ``trust2`` (KCH). Each keeps its data in one
folder of your checkout, laid out as a deployed Trust's is and ignored by git:

.. code-block:: text

   trust/data/<CODE>/
   ├── omop/               the OMOP database
   ├── orthanc/            the mock PACS's studies
   ├── xnat/               XNAT's archive, working folders and certificate
   ├── images/             the studies cached for training
   └── cohort-snapshots/   each approved project's cohort

To keep it elsewhere, set ``FLIP_DATA_ROOT`` in the Trust's kit file to an absolute path. Never point two Trusts, or
two checkouts, at the same folder.

.. note::

   An older kit file names each folder itself and keeps using them. To move it to this layout:

   #. Run ``make reset``.
   #. Delete these lines from the kit file, all of them: ``OMOP_DATA_DIR``, ``ORTHANC_STORAGE_DIR``, ``XNAT_DATA_DIR``,
      ``BASE_IMAGES_DOWNLOAD_DIR`` and ``COHORT_SNAPSHOT_STORAGE_DIR``.
   #. Run ``make up``. The sample data loads again.

***************
Troubleshooting
***************

``make up`` stops at the FL kit check
   Its message names the missing net and the command that provisions it.
   ``make up`` provisions a missing net itself, except into an
   ``FL_PROVISIONED_DIR`` given on the command line, which is yours to fill.

Deleting the clone, or ``git clean``, fails with ``Permission denied``
   Some data directories belong to the containers' users. Run ``make reset``
   first, which deletes them without ``sudo``.

Image pulls fail with ``denied`` or ``unauthorized``
   Docker is sending a stale ``ghcr.io`` login, which GHCR refuses even for
   public images. Run ``docker logout ghcr.io``, or use ``make up BUILD=true``.

``make up`` stops downloading an XNAT plugin
   The host cannot reach the plugin's upstream URL, or the file there no
   longer matches the checksum in ``trust/xnat/artifacts.manifest``. Fill the
   cache from a directory (:ref:`Step 3 <local-dev-start>`) and run ``make up`` again.

Uploading a model file fails with "Error uploading file"
   The browser cannot reach the object store on port ``9000``. This happens
   when the browser runs on another machine and only the UI, API and Keycloak
   ports are forwarded. Forward port ``9000`` too (`If your browser is on another machine`_).

The UI loads but sign-in fails
   Open the UI at ``http://localhost:<UI_PORT>``, not ``127.0.0.1``: the hub
   API only accepts browser requests from the ``localhost`` origin, and a
   refused request shows only "There was a problem logging you in". Also check
   that ``UI_PORT`` is the port in the address bar and that nothing else is
   using port ``8180``.

``make up`` asks for a sudo password, or stops with ``sudo: a terminal is required …``
   Your kit files do not say which user the containers run as (``FLIP_UID`` and ``FLIP_GID``), as newer ones do, so the
   XNAT reset needs root. sudo-rs words the error ``A terminal is required to
   authenticate``. To run the Trusts as you from now on, hand yourself their
   data once and add your ids to both kits:

   .. code-block:: bash

      make down
      cd trust
      sudo chown -R "$(id -u):$(id -g)" data
      printf 'FLIP_UID=%s\nFLIP_GID=%s\n' "$(id -u)" "$(id -g)" | tee -a .env.GSTT.development .env.KCH.development
      cd .. && make up

Cohort queries return no records
   If the query joins ``omop.concept``, load the OMOP vocabulary (:ref:`local-dev-vocabulary`). Without it an inner
   join finds no rows, and the project later fails staging with ``returned no cohort records``. That looks like a
   privacy-threshold problem, but it is the missing vocabulary. Run the query again after the load.

``permission denied`` on ``object-store/`` or ``jobs/``
   A container created the directory as root, usually after a plain
   ``docker compose up``. Fix the owner with
   ``sudo chown -R "$(id -u):$(id -g)" object-store jobs`` and use ``make up``.

****************
Where to go next
****************

- :gh:`CONTRIBUTING.md` — environment details, tests and the contribution flow
- :gh:`trust/README.md` — the Trust stack, kit files and data seeding
- :gh:`deploy/README.md` — the Compose files and running a second stack
- :gh:`trust/deploy/ansible/README.md` — provisioning an on-prem Trust host
- :doc:`../working-with-flip-apps` — build your own FL application
