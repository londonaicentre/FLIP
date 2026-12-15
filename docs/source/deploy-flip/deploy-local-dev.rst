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

This page walks you from a fresh clone to a working FLIP on one Linux host: a
**Central Hub** plus the two shipped example Trusts, **GSTT** and **KCH**, each
with its own trust APIs, OMOP database, mocked PACS (Orthanc), XNAT and FL
client. Everything runs in Docker and is started with one command,
``make up``.

It is a development and debugging setup, not a production deployment. For the
hub on AWS see :doc:`deploy-central-hub`; for a real Trust see
:doc:`deploy-flip-node-on-prem` or :doc:`deploy-flip-node-in-tre`.

.. contents:: On this page
   :local:
   :depth: 1

*******************************
What you need from AWS: nothing
*******************************

A local deployment needs no **cloud account and no AWS credentials**, for the
hub or for either Trust. Sign-in is a local Keycloak container, email is
printed to the flip-api log, and model files, FL app bundles and results live
in a local S3-compatible object store (RustFS, data under ``./object-store/``).
The Trusts' XNAT WAR and plugins are public upstream downloads, and the mock
patient data (OMOP rows and DICOM studies) comes anonymously from the public
Hugging Face dataset ``londonaicentre/trust-data``. The walkthrough below,
including the x-ray tutorial and ``make e2e_smoke``, runs with no AWS CLI
installed and no credentials configured.

The one thing that *can* come from AWS is the **OMOP core vocabulary** (Step
7), and only for AI Centre staff. It is licensed (SNOMED CT, LOINC, ...), so it
is never published, and ``make -C trust/omop-db load-omop-vocab`` fetches the
AI Centre's copy from the ``vocab/`` prefix of a FLIP deployment's S3 bucket.
You do not need it for the standard walkthrough: the x-ray tutorial and the
end-to-end smoke test run without it, through ``query_novocab.sql``, a copy of
the tutorial's cohort query with the names of the handful of concepts the mock
data uses written in. You need the vocabulary for the tutorials' own
``query.sql`` and for any query of yours that looks concepts up by name.

*************
Prerequisites
*************

- A Linux host. A CUDA GPU is only needed for GPU training; the stack itself
  runs on CPU.
- Docker Engine with the Compose plugin and Swarm mode (XNAT's Container Service
  runs its jobs as Swarm services), plus the NVIDIA Container Toolkit on GPU hosts.
- GNU Make, ``jq``, ``curl``, and `uv <https://docs.astral.sh/uv/>`_ (minimum
  version in ``CONTRIBUTING.md``).
- Optional, AI Centre team only, and only for the vocabulary in Step 7: the
  `AWS CLI v2 <https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html>`_
  and an AWS IAM Identity Center user in the ``FLIPDeveloper`` group (Step 3).
  Nothing else in this guide uses it.
- Free host ports for the hub (``UI_PORT``, default ``44350``; ``8080`` API, ``5432`` database, ``8180``
  Keycloak, ``9000``/``9001`` object store) and for the two Trusts (their ports
  are listed in ``trust/.env.GSTT.development.example`` and
  ``trust/.env.KCH.development.example``).

The full tool list is in `CONTRIBUTING.md <https://github.com/londonaicentre/FLIP/blob/develop/CONTRIBUTING.md#prerequisites>`__.

**************************
Step 1 — Clone the project
**************************

.. code-block:: bash

   git clone --branch develop https://github.com/londonaicentre/FLIP.git
   cd FLIP

The full history is about 1.4 GB. To run FLIP rather than work on it, add
``--depth 1`` to the clone: under 20 MB.

Run every command below from the repository root, as your own user (never
with ``sudo`` — the containers run with your UID).

************************************
Step 2 — Create the environment file
************************************

All hub settings live in one file, ``.env.development``. You do not have to
create it: the first ``make up`` (Step 6) copies ``.env.development.example``
and generates the three secrets it leaves as ``<placeholders>``:
``POSTGRES_PASSWORD``, ``AES_KEY_BASE64`` and ``ADMIN_USER_PASSWORD``, the
password you sign in with (read it from the file).

To change a setting before the first run, create the file yourself, edit it,
and let ``make up`` fill whatever placeholders are left. To fill them straight
away instead, run ``make generate-dev-secrets``. A value you set is never
replaced, and ``make up`` refuses a file that still holds a ``<placeholder>``,
naming the key:

.. code-block:: bash

   cp .env.development.example .env.development

The example has safe defaults for almost everything. The settings you are
most likely to change:

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Variable
     - What to set
   * - ``UI_PORT``
     - The host port for the UI. The default ``44350`` works; set another free
       port above 1023 if it is taken or you run a second stack (ssh cannot
       forward a lower one without root, Step 8).
   * - ``ADMIN_USER_PASSWORD``
     - A sign-in password of your choosing (it is set on every built-in dev
       user in Keycloak). Do not use ``#`` or ``$`` in it: make cuts the
       value at ``#`` and expands ``$``. After changing it on a running stack,
       run ``make reset-keycloak``.

Leave these alone: ``POSTGRES_PASSWORD``, ``AES_KEY_BASE64``, ``FL_API_KEY``, ``FLOWER_SUPEREXEC_SECRET`` and
``FLOWER_SUPERVISOR_KEY`` (``make up`` generates them), the Cognito and SES settings (staging and production only) and the object-store keys (defaults
are in ``deploy/compose/compose.development.yml``).

.. warning::

   Put comments on their own line: an inline ``#`` comment becomes part of
   the value (the header of ``.env.development.example`` explains why).

You do **not** need to create the Trust files by hand. ``make up`` copies
``trust/.env.GSTT.development.example`` and ``trust/.env.KCH.development.example``
to ``trust/.env.<CODE>.development`` on the first run and fills in each
Trust's credentials when it registers it with the hub.

Each Trust keeps its data in one folder of your checkout, laid out as a deployed
Trust's is and ignored by git:

.. code-block:: text

   trust/data/<CODE>/
   ├── omop/               the OMOP database
   ├── orthanc/            the mock PACS's studies
   ├── xnat/               XNAT's archive and database
   ├── images/             the studies cached for training
   └── cohort-snapshots/   each approved project's cohort

To keep it elsewhere, set ``FLIP_DATA_ROOT`` in the Trust's kit file to an
absolute path. Never point two Trusts, or two checkouts, at the same folder.

.. note::

   A kit file made before this layout names each folder itself and keeps using
   them. To move it over, run ``make reset``, delete its ``OMOP_DATA_DIR``,
   ``ORTHANC_STORAGE_DIR``, ``XNAT_DATA_DIR``, ``BASE_IMAGES_DOWNLOAD_DIR`` and
   ``COHORT_SNAPSHOT_STORAGE_DIR`` lines, all of them, and run ``make up``: the
   sample data loads again.

*******************************************************
Step 3 — (Optional) Set up AWS SSO for the vocabulary
*******************************************************

**Skip this step unless you are on the AI Centre team** and want the licensed
vocabulary from its bucket (Step 7). Without it the stack stays entirely
AWS-free, up to and including a training run. Outside the AI Centre, download an
equivalent vocabulary export from `OHDSI Athena <https://athena.ohdsi.org/>`_
under your own licence instead — see
`the core vocabulary bundle <https://github.com/londonaicentre/FLIP/blob/develop/trust/omop-db/README.md#the-core-vocabulary-bundle>`__.
That route needs no AWS account either.

1. Ask a maintainer for an AWS IAM Identity Center user in the ``FLIPDeveloper``
   group, follow its sign-in email, and set a password and MFA at
   https://londonaicentre.awsapps.com/start. The group's ``FLIPDeveloperAccess``
   role can read the vocabulary bucket and nothing else.

2. Add the ``dev`` profile to ``~/.aws/config``, with the staging account ID
   your maintainer gives you:

   .. code-block:: ini

      [sso-session FLIP_LZA]
      sso_start_url = https://londonaicentre.awsapps.com/start
      sso_region = eu-west-2
      sso_registration_scopes = sso:account:access

      [profile dev]
      sso_session = FLIP_LZA
      sso_account_id = <staging-account-id>
      sso_role_name = FLIPDeveloperAccess
      region = eu-west-2

3. Sign in (repeat when the session expires, usually after a working day) and
   check access:

   .. code-block:: bash

      aws sso login --sso-session FLIP_LZA
      aws s3 ls s3://flip-lza-stag-aicentre/vocab/ --profile dev

4. Export the profile in your shell:

   .. code-block:: bash

      export AWS_PROFILE=dev

   Export it rather than setting it in ``.env.development``: the root
   Makefile reads that file, but ``make -C trust/omop-db load-omop-vocab``
   never does. The vocabulary targets read ``flip-lza-stag-aicentre`` by
   default; ``VOCAB_S3_BUCKET`` names another bucket.

The containers never see your AWS credentials; only the host-side download
steps use them.

*********************************
Step 4 — Pull or build the images
*********************************

``make up`` pulls the published images from GitHub Container Registry
(``ghcr.io/londonaicentre``). They are public, so there is nothing to log in
to. To build them from your checkout instead (slower), add ``BUILD=true`` to
the ``make up`` command in Step 6.

*********************************************************
Step 5 — (Offline hosts only) Fill the XNAT plugin cache
*********************************************************

On its first run ``make up`` also downloads the Trusts' XNAT plugins from their
public upstream URLs (Step 6). FLIP does not redistribute the XNAT WAR or its
plugins:
`trust/xnat/artifacts.manifest <https://github.com/londonaicentre/FLIP/blob/develop/trust/xnat/artifacts.manifest>`__
lists each file with its upstream URL and SHA-256.

Skip this step unless the host cannot reach those URLs (behind a hospital
firewall, for example). Then download the ``plugin`` files listed there on
another machine, keeping their upstream file names, put them in one directory,
and fill the cache from it. The same checksums are verified:

.. code-block:: bash

   make -C trust prepare-artifacts ARTIFACTS_DIR=/path/to/dir

Do the same after a pull that changes the manifest.

***************************
Step 6 — Start the platform
***************************

.. code-block:: bash

   make up

The first run also does the one-off setup, each part only if it is missing:
it creates ``.env.development`` with its secrets (Step 2), provisions the two
local federated-learning networks (their participant kits go to the gitignored
``fl-services/nvflare/provision/workspace-dev/``), downloads the Trusts' XNAT
plugins (Step 5) and turns on Docker Swarm mode, where XNAT's Container Service
runs its jobs, with its ports on loopback only. A host already in a swarm keeps
it as it is: to move one that listens on every interface, see
:ref:`onprem-swarm-loopback`.

Then, in order, it generates the FL API key, creates the Docker networks
and the object-store buckets, starts the hub, registers GSTT and KCH with it
and writes their kit files. Then, one Trust at a time, it starts the Trust
stack, seeds it with the mock data pinned in ``trust/.data_version`` and starts
its XNAT.

The first run takes a while: images are pulled and each Trust's mock DICOM is
loaded into Orthanc. Later runs skip anything already seeded.

.. note::

   Before each Trust's XNAT starts, ``make up`` resets its data directory. When
   it first creates the Trusts' kit files it writes your user and group ids into
   them (``FLIP_UID`` and ``FLIP_GID``), so the Trusts' containers run as you
   and the reset needs no password. With passwordless sudo the containers keep
   their images' own users instead, as a site runs them. Do not run the whole
   command as ``sudo make up``, which leaves root-owned files behind (see
   `Troubleshooting`_).

The two Trusts run side by side on one host as separate Compose projects,
``trust1`` (GSTT) and ``trust2`` (KCH), each with its own network, data
directories and host ports from its kit file. KCH's trust API publishes no host
port: Trusts only ever dial out to the hub.

To start only part of the stack:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Command
     - Starts
   * - ``make central-hub``
     - Keycloak, database, object store and flip-api. Runs in the
       foreground and holds the terminal; skips the FL kit check.
   * - ``make up-no-trust``
     - The hub plus the FL API and FL servers
   * - ``make up-trusts``
     - The Trusts only, against an already-running hub

********************************************
Step 7 — (Optional) Load the OMOP vocabulary
********************************************

**Optional** — skip it unless you need concept names in your own cohort
queries (see `What you need from AWS: nothing`_). The published OMOP data
carries only the freely licensed DICOM vocabulary. To add the core vocabulary,
load it once per Trust, naming each Trust's kit file so the loader uses that
Trust's port and credentials, then restart the data-access APIs so they drop
cached results. The first load downloads the bundle with the ``dev`` profile
(Step 3) into ``trust/omop-db/data/``; later loads reuse that copy:

.. code-block:: bash

   make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.GSTT.development
   make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.KCH.development

   docker restart trust1-data-access-api-1 trust2-data-access-api-1

The container names assume the default stack; with ``FLIP_INSTANCE`` set they
carry its prefix (``<instance>-trust1-...``). ``docker ps`` lists them.

Each load takes around fifteen minutes. Check the result rather than the
closing message, which is printed even when the target database was already
loaded: ``omop.concept`` holds about six million rows afterwards, against
under ten thousand before.

Without the vocabulary, a cohort query of your own that joins ``omop.concept`` with an
inner ``JOIN`` returns zero rows, and the project later fails staging with
``returned no cohort records`` — which looks like a
privacy-threshold problem but is the missing vocabulary.

**************************
Step 8 — Sign in and check
**************************

- UI: ``http://localhost:44350`` (your ``UI_PORT``; plain ``http``)
- API docs: ``http://localhost:8080/api/docs``
- Keycloak console: ``http://localhost:8180/admin`` (user ``admin``, password
  ``KEYCLOAK_ADMIN_PASSWORD`` from ``.env.development``, which ``make up`` generates)
- Object store console: ``http://localhost:9001`` (access key ``flip-dev``,
  secret key ``flip-dev-object-store`` unless you set
  ``OBJECT_STORE_ACCESS_KEY`` / ``OBJECT_STORE_SECRET_KEY``)

Sign in as ``aicentreflip@gmail.com`` with your ``ADMIN_USER_PASSWORD``. Other
built-in users are listed in ``flip-api/src/flip_api/utils/constants.py``. MFA
is off in development. The realm behind sign-in is described in
`deploy/keycloak/README.md <https://github.com/londonaicentre/FLIP/blob/develop/deploy/keycloak/README.md>`__.

.. note::

   **Running the stack on another machine.** If the browser is not on the
   host running the stack, forward every port the browser talks to and keep
   using ``localhost`` in the address bar. The UI port and the API and
   Keycloak ports are not enough: model-file uploads and result downloads go
   straight from the browser to the object store on port ``9000``, through
   URLs the hub signs for ``localhost:9000``. Without that port forwarded,
   sign-in works but every upload fails with "Error uploading file" (the
   browser console shows ``net::ERR_CONNECTION_REFUSED``).

   .. code-block:: bash

      ssh -N -L <UI_PORT>:localhost:<UI_PORT> -L 8080:localhost:8080 \
             -L 8180:localhost:8180 -L 9000:localhost:9000 -L 9001:localhost:9001 \
             <user>@<stack-host>

   Add ``-L 8105:localhost:8105 -L 8107:localhost:8107`` to view the Trusts'
   XNAT in the browser, at ``https://localhost:8105`` and ``https://localhost:8107``. Each
   Trust's XNAT has a self-signed certificate under a CA of its own,
   ``trust/data/<CODE>/xnat/xnat-data/tls/ca.crt``: import it into the browser to
   stop the warning. FLIP's XNAT administrator is ``flipAdmin``, and each Trust's
   password is ``XNAT_ADMIN_PASSWORD`` in its kit (``trust/.env.GSTT.development``,
   ``trust/.env.KCH.development``), minted by ``make register-trusts``.

To prove the whole chain works — create a project, run a cohort query, import
images, train, download results — run the end-to-end smoke test (several
minutes):

.. code-block:: bash

   make e2e_smoke

The smoke test talks to ``http://localhost:<API_PORT>/api``, the ``API_PORT``
in ``.env.development`` (``8080`` by default). To point it at another hub,
set ``FLIP_E2E_BASE_URL``: ``FLIP_E2E_BASE_URL=<hub URL>/api make e2e_smoke``.

On a development stack the smoke test submits the x-ray tutorial's
``query_novocab.sql``, which needs no vocabulary. Pass
``QUERY_FILE=fl-tutorials/nvflare/image_classification/xray_classification/query.sql``
to smoke the vocabulary-backed query instead, once Step 7 is done.

To run the same job by hand, sign in to the UI and follow
:doc:`../user-guides`, using the cohort query and app files of
``fl-tutorials/nvflare/image_classification/xray_classification/``
(``query_novocab.sql`` and ``app_files/``). Each Trust should report about 300
subjects.

- Once you have loaded the vocabulary (Step 7), ``query.sql`` returns the same
  cohort.
- The Trusts hold only the chest X-ray project the seed loads, so a query for
  other data (``flip-api/tests/example_query.sql`` looks for spleen CT, for
  example) comes back empty.
- Until you load the vocabulary, any query that filters on concept names also
  comes back empty.
- An empty cohort and one below the Trust's privacy threshold are reported the
  same way, as suppressed.

For a model that learns from health records alone, with no images, load the
synthetic records into both Trusts and run ``make e2e_smoke_ehr`` instead:
:doc:`../working-with-flip-apps/health-records-quickstart`.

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
   * - ``make restart-no-trust``
     - Recreate the hub API container alone, in the background. The database,
       the FL services and the trusts keep running; a stopped database, Keycloak
       or object store is started first.
   * - ``make up BUILD=true``
     - Rebuild images after a dependency or Dockerfile change. Ordinary
       source edits are bind-mounted and reload live (see
       `Running the stack <https://github.com/londonaicentre/FLIP/blob/develop/CONTRIBUTING.md#running-the-stack-pull-vs-build>`__).
   * - ``make up FL_BACKEND=flower``
     - Use Flower instead of FLARE (``make up`` provisions its networks too). See
       the `Flower service guide <https://github.com/londonaicentre/FLIP/blob/develop/fl-services/flower/README.md>`__.
   * - ``make clean-object-store``
     - Empty the local object store
   * - ``make reset``
     - Stop everything and delete its data, the Hub's and the Trusts', so the
       next ``make up`` starts afresh. Your ``.env.development`` and the kits
       stay. It asks first and needs no ``sudo``.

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
   cache from a directory (Step 5) and run ``make up`` again.

Uploading a model file fails with "Error uploading file"
   The browser cannot reach the object store on port ``9000``. This happens
   when the browser runs on another machine and only the UI, API and Keycloak
   ports are forwarded. Forward port ``9000`` too (see Step 8).

The UI loads but sign-in fails
   Open the UI at ``http://localhost:<UI_PORT>``, not ``127.0.0.1``: the hub
   API only accepts browser requests from the ``localhost`` origin, and a
   refused request shows only "There was a problem logging you in". Also check
   that ``UI_PORT`` is the port in the address bar and that nothing else is
   using port ``8180``.

``make up`` asks for a sudo password, or stops with ``sudo: a terminal is required …``
   Your kit files predate ``FLIP_UID`` and ``FLIP_GID`` (Step 6), so the XNAT
   reset needs root. sudo-rs words the error ``A terminal is required to
   authenticate``. To run the Trusts as you from now on, hand yourself their
   data once and add your ids to both kits:

   .. code-block:: bash

      make down
      cd trust
      sudo chown -R "$(id -u):$(id -g)" data
      printf 'FLIP_UID=%s\nFLIP_GID=%s\n' "$(id -u)" "$(id -g)" | tee -a .env.GSTT.development .env.KCH.development
      cd .. && make up

Cohort queries return no records
   If the query joins ``omop.concept``, load the OMOP vocabulary (Step 7). An
   empty or suppressed answer is never cached, so a query run before you loaded
   the data or vocabulary sees it at once.

``permission denied`` on ``object-store/`` or ``jobs/``
   A container created the directory as root, usually after a plain
   ``docker compose up``. Fix the owner with
   ``sudo chown -R "$(id -u):$(id -g)" object-store jobs`` and use ``make up``.

****************
Where to go next
****************

- `CONTRIBUTING.md <https://github.com/londonaicentre/FLIP/blob/develop/CONTRIBUTING.md>`__ — environment details, tests and the contribution flow
- `trust/README.md <https://github.com/londonaicentre/FLIP/blob/develop/trust/README.md>`__ — the Trust stack, kit files and data seeding
- `deploy/README.md <https://github.com/londonaicentre/FLIP/blob/develop/deploy/README.md>`__ — the Compose files and running a second stack
- `trust/deploy/ansible/README.md <https://github.com/londonaicentre/FLIP/blob/develop/trust/deploy/ansible/README.md>`__ — provisioning an on-prem Trust host
- :doc:`../working-with-flip-apps` — build your own FL application
