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

.. _onboarding-a-trust:

################
Onboard a trust
################

This page adds a trust to a running FLIP hub, on any platform. First the trust gets its **kit**: one file with its keys,
its settings and its federated-learning (FL) credentials. Then the trust installs the node, checks that it reaches the
hub, and loads its data.

There are two ways to get the kit. Use one of them, then go on to Step 5:

.. list-table::
   :header-rows: 1
   :widths: 30 34 36

   * - Route
     - Use it when
     - Where
   * - From the FLIP UI
     - The trust runs its own node. This is the usual route, and the site needs no access to the hub's AWS account.
     - `Download the kit from the FLIP UI`_
   * - From the command line
     - The FLIP team runs the node, or the kit must be changed before the node gets it.
     - Steps 1 to 4

Before you start, the trust should have worked through :doc:`trust-readiness-checklist`, and you should check the
requirements on :doc:`deploy-trust-node`.

.. contents:: On this page
   :local:
   :depth: 1

*************************
Who does what, and names
*************************

Each step says who does it:

- The **FLIP admin** runs the hub.
- The **Trust Admin** is the trust's own contact in the FLIP web application, who downloads the kit and approves the
  trust's projects.
- The **trust operator** installs and runs the node.

The commands use these placeholders:

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Placeholder
     - Meaning
   * - ``<CODE>``
     - The trust's short code, chosen in step 1.
   * - ``<N>``
     - The trust's FL slot number (``FL_KIT_SLOT_NUMBER`` in the kit file), for example ``2``.

The commands target the production hub (``HUB=prod``, kit file ``trust/.env.<CODE>.prod``). For the staging hub use
``HUB=stag`` (``.stag``).

.. _onboarding-kit-from-ui:

*********************************
Download the kit from the FLIP UI
*********************************

*Who: FLIP admin, then the trust's Trust Admin*

#. *FLIP admin:* on the **Connection Status** page, click **Add Trust** and enter the trust's name, code and region.
   The trust is registered and assigned an FL slot, but it has no keys yet and cannot connect.
#. *FLIP admin:* make the site's contact a Trust Admin of that trust (:ref:`assigning-a-trust-admin`), and tell them
   which release the hub runs (its ``/api/health`` reports it). From then on the trust's Trust Admins, not the hub,
   approve or decline its projects.
#. *Trust Admin:* open **My Trust**, click the gear at the top right for **Trust settings** and, under **Trust kit**,
   click **Download kit**. (A FLIP admin who has just added the trust lands there already.) The browser saves
   ``flip-trust-kit-<CODE>-<date>.tar.gz.enc`` and a dialog shows its passphrase once. Save the passphrase: the hub
   keeps neither it nor the file.
#. *Trust Admin or trust operator:* install the file from a checkout of that release, with the command for your
   platform:

   .. list-table::
      :header-rows: 1
      :widths: 24 76

      * - Platform
        - Command
      * - Docker Compose host
        - On the trust host (step 2 of :doc:`deploy-flip-node-on-prem`):

          ``make -C trust install-kit FILE=<file>``
      * - Kubernetes cluster
        - On the machine you run ``kubectl`` from:

          ``make -C trust/deploy/helm install-kit FILE=<file> KIT=<CODE> HUB=prod KUBE_CONTEXT=<kube-context>``

          It puts the FL files on the node, as ``stage-kit`` does. Add ``KIT_SOURCE=secret`` on a cluster that
          takes the kit from a Secret.
      * - AKS, EKS
        - From the cluster's Terraform root, in place of ``TARBALL=``:

          ``make join FILE=<file> KIT=<CODE> HUB=prod``
      * - AWS EC2
        - From ``trust/deploy/terraform/aws/ec2``, before ``plan``:

          ``make install-kit FILE=<file> KIT=<CODE> HUB=prod``

          and, once the node is provisioned, in place of ``stage-kit KIT_SRC=``:

          ``make stage-kit FILE=<file> KIT=<CODE> HUB=prod``

          Each asks for the passphrase. Plan the node with no ``KIT_BUCKET``.
      * - Azure VM
        - From ``trust/deploy/terraform/azure/vm``, in place of ``kit-upload``:

          ``make kit-upload-ui AZ_SUBSCRIPTION="$SUB" FILE=<file> KIT=<CODE> HUB=prod``

          It decrypts the file on your machine and puts it in the node's kit drop; ``join`` then installs it.

   Every command needs ``openssl`` and ``uv``, and asks for the passphrase. It creates the **kit file**,
   ``trust/.env.<CODE>.prod``, with the trust's keys, the settings it shares with the hub, and newly generated
   passwords for the trust's own services. Give ``FILE`` as an absolute path. Add ``HUB=stag`` in place of
   ``HUB=prod`` for the staging hub, and ``DELETE=1`` to delete the download once it is installed.
#. *Trust operator:* decide before the node's first start whether it takes FLIP's sample data (Step 8). A trust
   that will hold its own data adds ``TRUST_DATA_SEED=false`` to ``trust/.env.<CODE>.prod`` now. On AKS, EKS and an
   Azure VM the downloaded kit goes to the node as it is, so for real data use the hub admin's route (Steps 1–4),
   with the line added before the kit is packaged.
#. *Trust operator:* send the node's public egress IP to the FLIP admin, who admits it at the FL endpoint
   (:ref:`one command <deploy-central-hub-admit-trust-address>`). Then continue on your platform's page: step 3 of
   :doc:`deploy-flip-node-on-prem` (``FL_KIT_DIR`` is already set), or Step 2 of
   :doc:`deploy-flip-node-kubernetes`, skipping its Step 3.

.. important::

   The first download creates the trust's two keys, and it is the only download that carries them. Leave it to the
   site's Trust Admin: a FLIP admin can also download it, from **Trust settings** on the trust's My Trust page, and
   would then be the one holding the keys. Every later download is an *update* kit with the hub-shared settings and FL
   credentials only. If the first download or its passphrase is lost, see `Later — issue new keys`_.

.. warning::

   The downloaded file holds the platform encryption key and an FL TLS private key and, in a full kit, the trust's
   API key. Download it
   on a machine you trust and delete it once it is installed. Each download is recorded in the trust's audit log
   against the account that made it.

*******************************
Step 1 — Create the kit
*******************************

*Who: FLIP admin, from the repo root*

.. code-block:: shell

   make new-trust TRUST_CODE=<CODE> TRUST_NAME="<trust name>" HUB=prod

This writes ``trust/.env.<CODE>.prod`` with host defaults, random local passwords and
``<run-make-register-trust>`` placeholders for the values the hub manages.

**************************************
Step 2 — Register the trust on the hub
**************************************

*Who: FLIP admin*

.. code-block:: shell

   make -C deploy/aws register-trusts KIT=<CODE> HUB=prod

This registers the trust with the hub and writes the trust's **credentials** into its kit file (API key, internal
service key, FL slot and expected trust id), and mints the XNAT database and message-broker passwords.
No hub redeploy is needed. It then fills the **hub-shared settings**, including the encryption key and the hub
URL, from your local ``.env.prod``, and fails naming any setting missing there.

.. important::

   The hub keeps only hashes of these credentials and cannot show them again; registering the same trust again
   returns no new credentials. Keep the kit file safe. If it is lost, the trust needs new keys: see
   `Later — issue new keys`_.

*******************************************
Step 3 — Check the hub-shared settings
*******************************************

*Who: FLIP admin, from the repo root with your local* ``.env.prod`` *present*

Step 2 copied the hub-shared settings from your local env file into the kit. To refresh them later without
registering again (after you change one in ``.env.prod``):

.. code-block:: shell

   make sync-trust-kit KIT=<CODE> HUB=prod

This leaves the credentials from step 2 untouched.

.. seealso::

   :ref:`deploy-central-hub-register-trusts` for the same flow from the hub side.

*************************
Step 4 — Deliver the kit
*************************

*Who: FLIP admin*

Send the operator the kit and tell them which release the hub runs (its ``/api/health`` reports it): the operator
checks out that release before installing.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Platform
     - What to send
   * - Docker Compose host (also a TRE)
     - A tarball with the kit file and this trust's share of the FL participant kit:

       .. code-block:: shell

          make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=prod

       It ships the kit as ``.env.<CODE>.prod`` with the FL kit share of its ``FL_KIT_SLOT``, and refuses to run if
       any placeholder is still unfilled. It fetches the FL kit share from S3 and writes the
       tarball under ``deploy/aws/build/trust-kits/``. It does not modify the kit file.
   * - Kubernetes
     - The same tarball, made with the same command. The operator copies the kit file out of it into ``trust/``
       and stages its ``fl-kit/net-1/services/<slot>`` folder (FLARE) or ``fl-kit/net-1`` folder (Flower) onto the
       node with ``stage-kit``. The next steps the packager prints are for a Compose host: on Kubernetes follow
       :doc:`deploy-flip-node-kubernetes` instead.

.. warning::

   Either way, the delivery holds a plaintext API key, the encryption key and an FL TLS private key. Send it over an
   encrypted channel only.

*************************************
Step 5 — Install on your platform
*************************************

*Who: trust operator*

**Decide first: FLIP's sample data, or your own.** A node loads FLIP's synthetic patients at its first start unless
its kit says ``TRUST_DATA_SEED=false``, and they would then answer cohort queries beside the trust's own data. A trust
that will hold its own data (Step 8) adds that line to the kit file before following its platform page. On AKS, EKS
and an Azure VM, ``join`` starts the node straight from the kit, so the line goes in before the kit is packaged.

Then send the host's public egress IP to the FLIP admin, who admits it at the FL endpoint
(:ref:`one command <deploy-central-hub-admit-trust-address>`): on a Docker Compose host the node does not start
until it is admitted. Follow your platform's page, and come back here for step 6:

- Kubernetes, which we recommend for production (:ref:`why <onprem-kubernetes-recommended>`):

  - **an existing cluster, or k3s on the trust's server**: :doc:`deploy-flip-node-kubernetes`
  - **Amazon EKS**: :doc:`deploy-flip-node-aws-eks`
  - **Azure AKS**: :doc:`deploy-flip-node-azure-aks`

- Docker Compose:

  - **the trust's own Ubuntu host**: :doc:`deploy-flip-node-on-prem`
  - **inside a TRE**: :doc:`deploy-flip-node-in-tre`
  - **AWS EC2**: :doc:`deploy-flip-node-aws-ec2`
  - **Azure VM**: :doc:`deploy-flip-node-azure`

**************************************
Step 6 — Check the trust is polling
**************************************

*Who: trust operator*

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Platform
     - Command
   * - Docker Compose host
     - ``docker logs -f flip-trust-trust-api-1``
   * - Kubernetes
     - ``kubectl logs -n flip-trust -l app.kubernetes.io/component=trust-api``

You should see successful polls against the Central Hub: ``POST .../api/trust/heartbeat`` and
``GET .../api/tasks/pending`` answered with ``200 OK``.

If nothing polls, check that the node is running and that the host and network firewalls allow outbound HTTPS (443)
and the FL port (see :ref:`deploy-trust-node-network`). Platform-specific checks are on
:ref:`ts-trust-node-compose` and :ref:`ts-trust-node-kubernetes`.

.. _onprem-core-vocabulary:

******************************************
Step 7 — Load the OMOP core vocabulary
******************************************

*Who: trust operator, once, after the first start*

The OMOP core vocabulary is the dictionary that cohort queries use to look clinical concepts up by name: SNOMED CT,
LOINC and others. It is licensed, so FLIP cannot ship it, and the node's OMOP database starts without it. Each site
downloads its own copy under its own licences.

.. warning::

   Without the vocabulary the node starts and passes every health check, but any cohort query that resolves
   core-vocabulary concepts returns nothing.

#. **Download the vocabularies.** You need at least those in the
   :gh:`core vocabulary roster <trust/omop-db/README.md>` ("The core vocabulary bundle").

   - From `OHDSI Athena <https://athena.ohdsi.org/>`_, with your own account, accepting each vocabulary's licence.
   - The UK editions (SNOMED CT UK, dm+d, Read v2) from `NHS TRUD <https://isd.hscic.gov.uk/trud/>`_, under the NHS
     national licences.

#. **Unzip the export into one directory.** The loader reads these nine files from its top level: ``CONCEPT.csv``,
   ``CONCEPT_ANCESTOR.csv``, ``CONCEPT_CLASS.csv``, ``CONCEPT_RELATIONSHIP.csv``, ``CONCEPT_SYNONYM.csv``,
   ``DOMAIN.csv``, ``DRUG_STRENGTH.csv``, ``RELATIONSHIP.csv`` and ``VOCABULARY.csv``.

#. **Load it.** You need ``psql`` (``sudo apt-get install postgresql-client``). From the ``trust/omop-db`` directory
   of your checkout, with the four ``OMOP_*`` values from your kit file:

   .. code-block:: shell

      OMOP_DB_HOST=127.0.0.1 OMOP_DB_PORT=<OMOP_DB_PORT> OMOP_POSTGRES_DB=<OMOP_POSTGRES_DB> \
        OMOP_POSTGRES_USER=<OMOP_POSTGRES_USER> OMOP_POSTGRES_PASSWORD='<OMOP_POSTGRES_PASSWORD>' \
        ./files/load_core_vocab.sh <export dir> files/OMOPCDM_postgresql_5.4_constraints.sql

   The full roster takes up to about 25 minutes, depending on the database's disk: a few minutes on a fast local
   disk. Re-running is safe: tables that already hold the vocabulary are skipped.
   On Kubernetes, run it over a ``kubectl port-forward`` to the ``omop-db`` service, or stage the same folder onto
   the node and let the chart load it; see "Load the OMOP core vocabulary" on :doc:`deploy-flip-node-kubernetes`.

#. **Check it.** With the same variables, ``./files/load_core_vocab.sh --check`` loads nothing and exits 0 once every
   table is loaded.

#. **If a cohort query returned patients before the load,** restart data-access-api so it drops that cached answer
   (an empty or suppressed answer is never cached):

   .. list-table::
      :header-rows: 1
      :widths: 22 78

      * - Platform
        - Command
      * - Docker Compose host
        - ``docker restart flip-trust-data-access-api-1``
      * - Kubernetes
        - ``kubectl -n flip-trust rollout restart deployment/trust-release-flip-trust-data-access-api``

.. note::

   **The DICOM vocabulary, on a trust without FLIP's sample data** (``TRUST_DATA_SEED=false``). The sample data
   normally brings the free DICOM vocabulary with it. FLIP's services do not need it, but imaging rows that refer to
   DICOM attributes do. If your OMOP database lacks it, load it once, after the core vocabulary, with the same four
   values (on Kubernetes, over the same port-forward):

   .. code-block:: shell

      make -C trust/omop-db load-dicom-vocab OMOP_DB_PORT=<OMOP_DB_PORT> OMOP_POSTGRES_DB=<OMOP_POSTGRES_DB> \
        OMOP_POSTGRES_USER=<OMOP_POSTGRES_USER> OMOP_POSTGRES_PASSWORD='<OMOP_POSTGRES_PASSWORD>'

   It skips itself when the vocabulary is already there. It needs ``uv`` and access to PyPI, and downloads the bundle
   from Hugging Face; on a host that cannot reach Hugging Face, fetch ``vocab_dicom_paulnagy_20260109.zip`` from the
   ``londonaicentre/trust-data`` dataset elsewhere and copy it in first:

   .. code-block:: shell

      mkdir -p trust/omop-db/data && cp vocab_dicom_paulnagy_20260109.zip trust/omop-db/data/

.. _onboarding-load-data:

*********************************
Step 8 — Load the trust's data
*********************************

*Who: trust operator with the trust's data team, after the vocabulary*

A node installed with FLIP's sample data (the default) already answers cohort queries, on synthetic patients. A trust
that will hold its own data has set ``TRUST_DATA_SEED=false`` in the kit before the first start (Step 5), and loads its
own OMOP extract here. FLIP does not convert data to OMOP: the trust brings an extract that is already in OMOP.

What the node's database expects
================================

- **OMOP CDM 5.4**, in the ``omop`` schema. The node creates every table, empty, at its first start. An extract
  made for CDM 5.3 does not load as it is: ``visit_occurrence``, for one, has other column names in 5.4
  (``admitted_from_concept_id``, ``discharged_to_concept_id``).
- **The core vocabulary loaded first** (Step 7). That load also applies the foreign keys, so from then on a row
  whose concept id is not in the vocabulary, or whose person is not in ``person``, is refused. Load the tables in
  this order: ``location``, ``care_site``, ``provider``, ``person``, ``observation_period``, ``visit_occurrence``,
  ``visit_detail``, then the clinical tables (``condition_occurrence``, ``drug_exposure``,
  ``procedure_occurrence``, ``measurement``, ``observation``, ``death``, ...).
- **Imaging projects** also need ``image_occurrence``, the table that ties a person to a study in the PACS by its
  ``accession_id``. It is the OHDSI medical-imaging extension, and the node creates it with the rest. A project on
  health-record data alone needs none of it.
- **Every cohort query must return** ``person_id``\ **.** A query for an imaging project must also return
  ``accession_id``, with one row for each study. The node counts distinct patients
  before it answers, and gives no answer below the trust's threshold (``COHORT_QUERY_THRESHOLD`` in the kit, 10 unless
  changed).

Connect to the database
=======================

The database user and password are ``OMOP_POSTGRES_USER`` and ``OMOP_POSTGRES_PASSWORD`` in the kit file, and the
database is ``OMOP_POSTGRES_DB``. You need ``psql`` on the host.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Platform
     - How to reach it
   * - Docker Compose host
     - ``127.0.0.1``, port ``OMOP_DB_PORT`` from the kit file. The port is published on the host itself only.
   * - Kubernetes
     - The database has no port on the host. Forward one for the length of the load, from the machine you run
       ``kubectl`` on, and use ``127.0.0.1`` port ``5999``:

       .. code-block:: shell

          kubectl -n flip-trust port-forward svc/omop-db 5999:5432 &

Load the tables
===============

Any tool that writes to PostgreSQL works, including the trust's own ETL pointed at this database. For an extract
that is a folder of CSV files, one per table, each with a header row of column names, load each table with
``psql``'s ``\copy``, all in one transaction so that a failure leaves the database as it was:

.. code-block:: shell

   export PGPASSWORD='<OMOP_POSTGRES_PASSWORD>'
   psql -v ON_ERROR_STOP=1 -h 127.0.0.1 -p <port> -U <OMOP_POSTGRES_USER> -d <OMOP_POSTGRES_DB> <<'SQL'
   BEGIN;
   \copy omop.person (person_id, gender_concept_id, year_of_birth, ...) FROM 'person.csv' WITH (FORMAT csv, HEADER true)
   \copy omop.visit_occurrence (visit_occurrence_id, person_id, ...) FROM 'visit_occurrence.csv' WITH (FORMAT csv, HEADER true)
   COMMIT;
   SQL

Name the columns as the file has them, in the file's order. The load runs on the host: the file is read where
``psql`` runs, and no file is copied into the node.

Three faults stop most first loads. Each one fails the whole transaction and names the table and the row:

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Error
     - Cause
   * - ``column "admitting_source_concept_id" of relation "visit_occurrence" does not exist``
     - The extract is CDM 5.3. Rename the columns to their 5.4 names.
   * - ``violates foreign key constraint ... Key (visit_detail_id)=(0) is not present``
     - The extract writes ``0`` where it has no value. An optional key with no value must be empty (NULL).
   * - ``duplicate key value violates unique constraint "measurement_pkey"``
     - The extract repeats an id, or the table already holds those rows from an earlier load.

Check it
========

#. **Count the rows** and compare with the extract:

   .. code-block:: shell

      psql -h 127.0.0.1 -p <port> -U <OMOP_POSTGRES_USER> -d <OMOP_POSTGRES_DB> -c \
        "select 'person', count(*) from omop.person union all select 'visit_occurrence', count(*) from omop.visit_occurrence"

#. **Restart data-access-api** (the commands are in Step 7). It keeps the answers to earlier cohort queries, and an
   answer given before the load would be given again.

#. **Run a cohort query** from a project in the FLIP web application, or ask the FLIP team to. The count it shows
   for the trust should match what the same query returns in ``psql``.

A pilot on synthetic data
=========================

A site in a pilot (:ref:`readiness-pilot`) loads the synthetic data it was given the same way. For a first check
with no data of its own, the public 29,028-patient Synthea dataset loads with one command, each trust taking a
different share of the patients. ``NUM_TRUSTS`` is the number of trusts sharing the dataset and ``TRUST_INDEX`` a
number from 1 to ``NUM_TRUSTS``, different at each trust. Without them the loader splits the dataset in two and
takes the trust's FL slot wrapped round the halves, so the trusts on slots 1 and 3 would load the same people and a
run across them would count every patient twice. On a Docker Compose host:

.. code-block:: shell

   make -C trust load-synthea-ehr KIT=<CODE> HUB=prod TRUST_INDEX=<i> NUM_TRUSTS=<n>

It refuses a trust whose kit sets ``TRUST_DATA_SEED=false`` (Step 5), since it would add patients to the trust's own
data; ``FORCE_SEED=1`` runs it anyway. On Kubernetes, over the port-forward above:

.. code-block:: shell

   make -C trust/omop-db load-synthea-ehr TRUST_INDEX=<i> NUM_TRUSTS=<n> \
     OMOP_DB_HOST=127.0.0.1 OMOP_DB_PORT=5999 OMOP_POSTGRES_USER=<OMOP_POSTGRES_USER> \
     OMOP_POSTGRES_PASSWORD='<OMOP_POSTGRES_PASSWORD>' OMOP_POSTGRES_DB=<OMOP_POSTGRES_DB>

It loads ``person``, ``condition_occurrence``, ``visit_occurrence``, ``observation``, ``measurement`` and
``death`` (about 120 MB to download, and a minute or two to load), needs ``uv`` and access to PyPI and to
``huggingface.co``, and is safe to run again. Restart data-access-api afterwards.

The trust is now onboarded. The sections below are for later.

.. _onprem-site-privacy-policy:

**********************************************
Optional — set a site privacy policy (FLARE)
**********************************************

*Who: trust operator*

As the data holder, you can apply your own privacy filter to everything the FL client sends to the FL server,
whatever the researcher's app configures. The filter does not replace reviewing the researcher's code: that code runs
inside the FL client, so it could send data in a way the filter does not see.

#. In your kit file, uncomment ``FL_SITE_PRIVACY_POLICY`` and, optionally, its parameters. An invalid combination
   stops the FL client at startup, by design.
#. Apply it:

   - **Docker Compose host:** ``make onboard-onprem-trust KIT=<CODE>`` from the repo root validates the
     settings; then restart the FL clients with ``make -C trust up-fl-clients-kit KIT=<CODE> HUB=prod``.
   - **Kubernetes:** re-run the deploy (Step 4 on :doc:`deploy-flip-node-kubernetes`), which carries the settings
     into the chart.

#. The FL client log then shows ``[site-privacy] site privacy policy ACTIVE: ...``.

To change or remove the policy later, edit the kit file and apply it the same way.

.. seealso::

   :doc:`../components/component-fl-privacy`, "Site-enforced privacy policy", for the parameters and how they are
   enforced. A trust's governance document can set the same filter instead; set it in one place only.

**********************************
Later — rotate hub-shared settings
**********************************

When the admin changes a hub-shared value (the encryption key, image tags or FL backend), the credentials do not need
to be re-issued.

**From the FLIP UI.** On **My Trust**, the gear at the top right carries a dot and **Trust
settings** shows *Update available* when a hub-shared setting or the date of the FL kits has changed since the kit was
last downloaded from the UI. A trust whose kit was never downloaded there shows no such label.

#. *Trust Admin:* open **Trust settings**, click **Download kit** and save the passphrase. This is an update kit: it
   carries no keys and leaves the trust's own untouched.
#. *Trust operator:* with no FL job running, install it and apply it from the repo root:

   .. code-block:: shell

      make -C trust install-kit FILE=<path to the downloaded file>
      make -C trust down-fl-clients-kit KIT=<CODE> HUB=prod   # so the FL client remounts the new FL files
      make upgrade-onprem-trust KIT=<CODE> YES=1

   ``install-kit`` replaces the hub-shared settings and the FL files and keeps everything the site set. It also keeps
   the image tags (``DOCKER_TAG``, ``DOCKER_FL_TAG``): those move only with ``upgrade-onprem-trust``.

   On a Kubernetes cluster the same steps are:

   .. code-block:: shell

      make -C trust/deploy/helm install-kit FILE=<path to the downloaded file> KIT=<CODE> HUB=prod KUBE_CONTEXT=<kube-context>
      make -C trust/deploy/helm restart-fl-clients KUBE_CONTEXT=<kube-context>   # so the FL client reads the new FL files
      make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=prod TAG=<the release the trust runs> KUBE_CONTEXT=<kube-context>

   Add ``KIT_SOURCE=secret`` to the first where the kit is in a Secret (AKS, EKS).

**Command-line route.**

#. *FLIP admin:* refresh the kit from the repo root, then send it to the operator over the same encrypted channel.

   .. code-block:: shell

      make sync-trust-kit KIT=<CODE> HUB=prod

#. *Trust operator:* replace only the *Hub-shared* block in your kit file, then apply it:

   - **Docker Compose host:** ``make upgrade-onprem-trust KIT=<CODE> YES=1`` from the repo root.
   - **Kubernetes:** re-run the deploy (Step 4 on :doc:`deploy-flip-node-kubernetes`); it re-patches the keys into
     the Secret and restarts the API services.

.. warning::

   On a Docker Compose host, do not use ``up-onprem-trust`` on a running trust. It is the first-install command and
   resets XNAT.

**********************
Later — issue new keys
**********************

*Who: the trust's Trust Admin or a FLIP admin, then the trust operator*

Do this when a trust's keys may have been exposed, or when its kit or the passphrase of its first download is lost.
The trust keeps its id, code and FL slot. The FL kit of that slot is not renewed: if it may have been exposed as well,
tell the FLIP admin (:ref:`deploy-central-hub-rotate-trust-keys`).

.. warning::

   The hub refuses the old API key at once. The trust is offline until the new kit is installed and its containers
   are recreated, so agree a time with the site and make sure no FL job is running.

#. In **Trust settings** on My Trust, click **Issue new keys** and type the trust's code to confirm. The browser saves a
   kit that carries the new keys, and the dialog shows its passphrase once.
#. *Trust operator:* install and apply it exactly as an update kit above. The trust-internal service key changes
   with the API key, and ``upgrade-onprem-trust`` recreates every container that holds either.

On a host whose kit file is lost as well, ``install-kit`` writes a new one with new trust-local passwords. The
databases already on the host keep the passwords they were created with, so copy those into the new kit file before
starting anything.

A trust registered from the command line gets update kits and new keys from **Trust settings** in the same way;
it shows *Update available* only after a first download from the UI. For a node this page gives no
update commands for (AWS EC2, Azure VM), the FLIP admin rotates from the command line instead:
:ref:`deploy-central-hub-rotate-trust-keys`.

********************************
Later — upgrade to a new release
********************************

*Who: trust operator*

Check out the new release tag, then:

- **Docker Compose host:** ``make upgrade-onprem-trust KIT=<CODE>`` from the repo root.
- **Kubernetes:** ``make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=prod``; see "Upgrading" on
  :doc:`deploy-flip-node-kubernetes`.

By default both move the site to the release the hub runs.

.. seealso::

   :doc:`/sys-admin/admin-upgrading-sites` for the full runbook, including when the admin must re-issue kits first.
