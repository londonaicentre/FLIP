.. _flip-omop:

#############
OMOP Database
#############

FLIP needs every participating Trust to store its data in the same format, so that one query can be federated
across all sites to build a cohort. The platform shows aggregate statistics for the cohort; once a project is
approved, each site retrieves the underlying data for local model training.

The chosen format is the `OHDSI <https://www.ohdsi.org/>`_
`OMOP Common Data Model (CDM) <https://www.ohdsi.org/data-standardization/>`_, so the database in each Trust's
FLIP instance is usually called the *OMOP Database* or just *OMOP*. Trusts receive resources for preparing their
data for it during onboarding.

This page is for Trust data engineers mapping their data into OMOP, researchers writing cohort queries, and FLIP
developers running the mocked database.

.. contents:: On this page
   :local:
   :depth: 2

.. _omop-schema:

******
Schema
******

The database implements `OMOP CDM 5.4 <https://ohdsi.github.io/CommonDataModel/cdm54.html>`_ in the ``omop``
schema: all 39 standard tables, plus the two :ref:`MI-CDM imaging tables <omop-micdm>`. The DDL is the OHDSI
`CommonDataModel <https://github.com/OHDSI/CommonDataModel>`_ PostgreSQL DDL, extended in place.

Most of those 41 tables are unused by FLIP. The diagram shows the part a cohort query can draw on: clinical
context on the left, imaging metadata in the middle, values and vocabulary on the right.

.. figure:: ../assets/omop/omop-flip-schema.svg
   :alt: Entity-relationship diagram of the eight omop-schema tables a FLIP cohort query can draw
      on, showing person, visit_occurrence and procedure_occurrence linked to the MI-CDM tables
      image_occurrence and image_feature, which reach observation and measurement through a soft
      link and resolve concept ids through the concept table; image_occurrence.accession_id points
      out of the database at the Trust PACS and XNAT.
   :align: center

   The FLIP-relevant subset of OMOP CDM 5.4. Purple tables are the MI-CDM imaging extension;
   ``accession_id`` is a FLIP addition to it.

.. _omop-micdm:

The MI-CDM imaging extension
============================

Standard OMOP has nowhere to record an imaging study. The
`Medical Imaging Common Data Model (MI-CDM) <https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11031512/>`_ is the
OHDSI extension that adds one (it succeeds the earlier R-CDM radiology tables). FLIP implements it with two
tables.

**image_occurrence** holds one row per imaging study *or* per series. FLIP accepts either shape:

- **One row per series** is MI-CDM's reference shape. Each series of a study is its own row, and every row
  carries the study's accession number. The shipped prostate set uses this (three series per study).
- **One row per study** suits single-series data, such as the shipped spleen and chest X-ray sets.

The imaging pull imports each accession once, however many rows carry it. The training dataframe keeps every
row, so an app can pick the series it needs.

.. list-table::
   :widths: 34 22 44
   :header-rows: 1

   * - Column
     - Type
     - Meaning
   * - ``image_occurrence_id``
     - ``serial``
     - Primary key.
   * - ``person_id``
     - ``integer``
     - The patient. Foreign key to ``person``.
   * - ``procedure_occurrence_id``
     - ``integer``
     - The procedure that produced the images, e.g. the chest X-ray. Foreign key.
   * - ``visit_occurrence_id``
     - ``integer``
     - The encounter the imaging belongs to. Foreign key.
   * - ``anatomic_site_concept_id``
     - ``integer``
     - Body part imaged, as a concept id.
   * - ``modality_concept_id``
     - ``integer``
     - DICOM modality, as a concept id, e.g. ``4300757`` is *Computed tomography*.
   * - ``image_study_uid`` / ``image_series_uid``
     - ``varchar(64)``
     - DICOM Study and Series Instance UIDs.
   * - ``wadors_uri`` / ``local_path``
     - ``varchar(512)``
     - MI-CDM's own pointers to the pixel data. FLIP finds images through ``accession_id`` instead and does
       not read these at query time. The spleen tutorial's enrichment step does use ``local_path``, to recover
       each study's MSD case name.
   * - ``image_occurrence_date``
     - ``date``
     - Study date.
   * - ``accession_id``
     - ``varchar(255)``
     - **FLIP addition.** The PACS accession number for the study (DICOM Accession Number ``(0008,0050)``),
       the same value on every series row of that study. Never empty; see :ref:`omop-accession-id`.

**image_feature** holds findings derived from those images, one row per finding rather than per study:

.. list-table::
   :widths: 34 22 44
   :header-rows: 1

   * - Column
     - Type
     - Meaning
   * - ``image_feature_id``
     - ``serial``
     - Primary key.
   * - ``person_id`` / ``image_occurrence_id``
     - ``integer``
     - The patient and the study the finding came from. Foreign keys.
   * - ``image_feature_concept_id``
     - ``integer``
     - *Which* finding this row is about, e.g. ``4215818`` *Effusion*.
   * - ``image_feature_event_field_concept_id``
     - ``integer``
     - Which table holds the finding's **value**. ``1147304`` is the concept for ``observation``.
   * - ``image_feature_event_id``
     - ``integer``
     - The row id in that table. Not a foreign key; see below.
   * - ``image_feature_type_concept_id``
     - ``integer``
     - Provenance of the finding, e.g. read from a report versus produced by an algorithm.
   * - ``image_finding_concept_id``
     - ``integer``
     - The kind of finding the row belongs to, e.g. *nodule*, as a concept id.
   * - ``image_finding_id``
     - ``integer``
     - Groups the ``image_feature`` rows that describe one finding. Locally minted: there is no finding table
       for it to reference.
   * - ``anatomic_site_concept_id``
     - ``integer``
     - Body part the finding concerns.
   * - ``alg_system`` / ``alg_datetime``
     - ``varchar`` / ``timestamp``
     - The algorithm that produced the finding, and when, where applicable.

There is no ``image_study`` table; the study identifier is the ``image_study_uid`` column.

Three things matter when you write a cohort query:

``accession_id`` is how a cohort row reaches its images
   This column is not part of upstream MI-CDM; FLIP adds it. XNAT uses it to pull the study out of the Trust
   PACS, so **every cohort query that wants imaging must select it**. If a query omits it, the imaging step
   fails with an error rather than quietly producing a cohort with no images.

The link from ``image_feature`` to its value is a soft one
   ``image_feature`` does not hold the finding's value. ``image_feature_event_field_concept_id`` names the table
   that does (``observation`` in the tutorial queries, ``measurement`` for numeric values), and
   ``image_feature_event_id`` gives the row id in it. Nothing in the schema enforces or reveals the target, so
   your query must filter on the field concept itself (``= 1147304`` for ``observation``) before joining. The
   image tables' ``*_concept_id`` columns also have no foreign key to ``concept``.

Concept ids mean nothing until they are joined
   Every ``*_concept_id`` resolves through ``omop.concept``. The licensed core vocabulary that fills it is
   loaded by a separate step, not with the data. Until then a join on a SNOMED CT or LOINC id matches nothing,
   even though ``omop.concept`` already has rows (the DICOM vocabulary), so counting its rows proves nothing.
   See :ref:`omop-dev-instance`.

.. _omop-accession-id:

****************************************************
The ``accession_id`` contract for a trust's own OMOP
****************************************************

FLIP's mock databases get ``accession_id`` from the DICOM they are generated with. A Trust bringing its own
OMOP must provide it itself, because no standard DDL or ETL knows about the column.

#. **Add the column.** Run this once against the Trust's OMOP database, after the stock OHDSI 5.4 schema:

   .. code-block:: sql

      ALTER TABLE omop.image_occurrence ADD COLUMN IF NOT EXISTS accession_id varchar(255);

#. **Populate it from the PACS.** For every imaging row, set ``accession_id`` to the DICOM Accession Number
   ``(0008,0050)`` of that study *exactly as the PACS knows it*. XNAT finds the study with a study-level C-FIND
   on this value (see :doc:`component-pacs`), so a value the PACS does not recognise means the study is never
   pulled. With one row per series, every series row of a study carries the same value.

The value must follow these rules:

- **Exactly one study's number: never empty, never a pattern.** To a PACS, an empty C-FIND key matches every
  study, ``*`` and ``?`` are wildcards, and ``\`` separates a list of values. The imaging API therefore drops
  any such value before it reaches the PACS and logs a warning with the count in the Trust's imaging-api log.
  The researcher sees nothing: the row is simply a study that is never pulled. Rows without a study belong in
  the clinical tables, not in ``image_occurrence``.
- **Exact, including case.** A study is imported only when exactly one PACS study matches the value exactly. If
  the PACS matches loosely (Orthanc ignores case) and returns other studies, or holds two studies under one
  accession number, the row is skipped with a warning rather than guessed.
- **Pseudonymise both sides or neither.** If imaging is de-identified on its way into the PACS (in a TRE, for
  instance), OMOP must hold the accession number of the de-identified study, not the original.

.. seealso::

   The dataset converters under ``fl-tutorials/datasets/`` are a working reference: each copies the
   ``AccessionNumber`` of the DICOM it writes into ``accession_id``. Before a dataset is published, FLIP checks
   that the accession numbers in the DICOM and in ``image_occurrence`` are the same set, both ways.

.. _omop-sample-queries:

*********************
Sample cohort queries
*********************

Each tutorial in ``fl-tutorials/`` ships the cohort query it was written against. The three below cover the
range of what a query has to do, shown in full without the licence header. The Flower tutorials use identical
copies: cohort queries do not depend on the FL backend.

Chest X-ray classification — labels out of OMOP
===============================================

.. literalinclude:: ../../../fl-tutorials/nvflare/image_classification/xray_classification/query.sql
   :language: sql
   :start-after: -- limitations under the License.
   :caption: ``fl-tutorials/nvflare/image_classification/xray_classification/query.sql``

This is the general shape of a supervised imaging query:

#. ``feature_observation`` keeps only the ``image_feature`` rows whose value lives in ``observation``
   (``image_feature_event_field_concept_id = 1147304``), which makes ``image_feature_event_id`` safe to join on.
#. ``observation_value`` **pivots**. A study with three findings has three ``image_feature`` rows; the
   ``MAX(CASE WHEN image_feature_concept_id = ... THEN ... END)`` idiom turns them into one row per study with
   one column per finding. The findings here are ``4215818`` *Effusion*, ``4196943`` *Edema* and ``40481136``
   *Lungs in normal arrangement*. This CTE also joins ``omop.concept`` to decode each Yes/No answer, so it is
   the first thing an unseeded vocabulary breaks.
#. The outer ``SELECT`` joins ``omop.concept`` again to turn modality and anatomy ids into names, and aliases
   each pivoted column.

**The aliases must match the app.** ``flip.get_dataframe`` returns columns named exactly as the query outputs
them, and the tutorial matches them by exact string against the ``LESIONS`` map in its ``config.json``
(``"Effusion"``, ``"Edema"``, ``"Lungs in normal arrangement"``).

.. warning::

   Renaming a *lesion* column in the query but not in ``config.json`` makes training fail with a ``KeyError``
   on that lesion. Renaming the *normality* column fails silently: the negative override stops applying and
   every study keeps its per-lesion values.

3D spleen segmentation — labels not in OMOP
===========================================

.. literalinclude:: ../../../fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation/query.sql
   :language: sql
   :start-after: -- limitations under the License.
   :caption: ``fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation/query.sql``

The query is short because there is nothing to pivot. A segmentation mask is a 3D volume and OMOP has no column for
one, so the query only names the studies (``modality_concept_id = 4300757`` is *Computed tomography*), returning
the ``person_id`` and ``accession_id`` of each. The masks reach the model separately: they are uploaded into XNAT
alongside the converted images during :doc:`data enrichment </user-guides/user-data-enrichment>`.

This gives a simple test for a new app:

- If the label already exists in OMOP, select it as a column. No enrichment is needed.
- If it does not (anything spatial or image-derived), the query only selects the cohort and the labels are
  enriched into XNAT.

EHR risk prediction — no imaging at all
=======================================

.. literalinclude:: ../../../fl-tutorials/nvflare/tabular_classification/ehr_risk_prediction/query.sql
   :language: sql
   :start-after: -- limitations under the License.
   :caption: ``fl-tutorials/nvflare/tabular_classification/ehr_risk_prediction/query.sql``

This cohort has no images. The query never touches ``image_occurrence``: it builds one row per patient from
``person``, ``condition_occurrence`` and ``visit_occurrence``. The label is a later type-2-diabetes diagnosis;
the features are demographics plus the conditions and visits recorded *before* that diagnosis. The FL client
reads the result with ``flip.get_dataframe`` and calls no imaging helper.

Two consequences:

- Everything the model sees comes from this one query, so the window that keeps post-diagnosis history out of
  the features lives in the SQL, not the training code.
- The mocked OMOP database ships **no** ``condition_occurrence`` rows, so on a fresh dev Trust this query
  returns nothing until the Synthea cohort is loaded. See :ref:`omop-synthea-ehr`.

.. note::

   A cohort query must be a single ``SELECT``-shaped statement of at most 10 KiB, using only tables in the ``omop``
   schema, with literal integer ``LIMIT``/``OFFSET`` values. The Trust's Data Access API enforces this: it parses the
   query, checks it and runs its own re-emitted copy, in which ``omop`` names the Trust's real OMOP schema
   (``POSTGRES_SCHEMA`` or ``SNOWFLAKE_SCHEMA``; ``omop`` unless the Trust sets it). See :ref:`create-cohort-query` for
   the user workflow.

.. _omop-backends:

******************************
Where a Trust's OMOP can live
******************************

FLIP reads a Trust's OMOP through one configured **backend**, chosen in the Trust's own deployment and
nowhere else. The Central Hub is not involved: where a Trust's clinical data lives, and what credentials reach
it, are the Trust's decisions.

.. list-table::
   :widths: 18 30 52
   :header-rows: 1

   * - ``OMOP_BACKEND``
     - Where OMOP is
     - Notes
   * - ``postgres`` (default)
     - The PostgreSQL database on the Trust node
     - The shipped default and the dev/CI path. A kit file that names no backend selects this, so an existing
       Trust needs no change at all.
   * - ``postgres`` with ``OMOP_EXTERNAL_HOST``
     - A PostgreSQL the node does not run: Azure Database for PostgreSQL, Amazon RDS, or a server of the site's own
     - The node runs no OMOP database. Prepared once with the database admin's login, then read over TLS with a
       read-only one (:ref:`omop-managed-postgres`).
   * - ``snowflake``
     - The Trust's own Snowflake warehouse
     - For a Trust that has migrated its OMOP into Snowflake. The query executes in the Trust's own Snowflake
       tenancy, reached over outbound HTTPS on 443.

**One query, every backend.** Cohort queries are authored once, in PostgreSQL dialect, and the hub fans the same
string out to every Trust in a project. Each Trust parses it, applies the identical safety rules, and re-emits
it for its own engine with ``sqlglot``. There is no per-Trust query authoring and no hub-side change when a
Trust migrates. Result column names also come back as PostgreSQL names them on every backend (Snowflake's
upper-cased unquoted names are folded back to lower case), so ``flip.get_dataframe`` consumers and the tutorial
transform chains cannot tell the difference.

.. _omop-schema-mapping:

Where ``omop`` points at each Trust
===================================

A cohort query names its tables ``omop.<table>``, and the same query goes to every Trust. Each Trust's Data Access
API rewrites ``omop`` to wherever that Trust keeps its OMOP tables, from its kit, before it runs the query:

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - The query says
     - A Trust on PostgreSQL runs
     - A Trust on Snowflake with ``SNOWFLAKE_SCHEMA=CDM`` runs
   * - ``FROM omop.person``
     - ``FROM omop.person`` in the database ``OMOP_POSTGRES_DB`` (``POSTGRES_SCHEMA`` changes the schema)
     - ``FROM FLIP_TRUST_GSTT.CDM.person`` (the database is ``SNOWFLAKE_DATABASE``)

FLIP's own statistics SQL is rewritten the same way. A query that names the Trust's real schema, or any schema but
``omop``, is refused.

The table and column names are OMOP's. A Trust whose tables are named or keyed differently creates views with the
OMOP names, in the schema FLIP reads, over its own tables:

.. code-block:: sql

   CREATE VIEW CDM.PERSON AS
   SELECT patient_id AS person_id, sex_concept_id AS gender_concept_id, …
   FROM PROD.EHR.PATIENTS;

That keeps one query meaning the same thing at every Trust, and FLIP's read-only role sees only what the Trust put
in those views.

.. _omop-managed-postgres:

OMOP in a managed PostgreSQL
============================

A Trust connects to the OMOP database it already has when that database is in a PostgreSQL the Trust runs: Azure
Database for PostgreSQL, Amazon RDS or any server its node can reach. FLIP reads it through a read-only login, and never
creates, upgrades or backs up the server.

A node in a cloud (:doc:`Azure VM </deploy-flip/deploy-flip-node-azure>`,
:doc:`AKS </deploy-flip/deploy-flip-node-azure-aks>`,
:doc:`EC2 </deploy-flip/deploy-flip-node-aws-ec2>`, :doc:`EKS </deploy-flip/deploy-flip-node-aws-eks>`) always reads its
OMOP this way, or from the Trust's Snowflake: it runs no OMOP database, and a kit that names none is refused. On an
on-premises host or a Kubernetes cluster of the Trust's own it is a choice.

Connecting a Trust to its database
----------------------------------

The Trust's database administrator does this once, on a database that holds the OMOP CDM 5.4 tables in a schema named
``omop``:

#. Let the node, and nothing else of FLIP's, reach the server on its port.
#. Create the read-only login. The script below, run as the database's admin from a FLIP checkout, creates
   ``data_analyst_reader`` with ``SELECT`` on the ``omop`` schema and nothing else:

   .. code-block:: shell

      psql "host=<server> dbname=<database> user=<admin> sslmode=require" -v ON_ERROR_STOP=1 \
        -v data_analyst_password='<password>' -f trust/omop-db/files/create_readonly_users.sql

#. Set these lines in the Trust's kit file. With a kit from the hub admin, ask them to add the lines before they package
   the tarball. With one downloaded from the UI, install it first and add them to ``trust/.env.<CODE>.<env>``:
   installing the same kit again keeps them.

.. list-table::
   :widths: 36 18 46
   :header-rows: 1

   * - Kit line
     - Default
     - What it is
   * - ``OMOP_EXTERNAL_HOST``
     - unset
     - The server's name, as the cloud gives it. Setting it is what selects this mode.
   * - ``OMOP_EXTERNAL_PORT``
     - ``5432``
     - The server's port.
   * - ``OMOP_EXTERNAL_SSLMODE``
     - ``verify-full``
     - The connection is encrypted, and the server's certificate and name are checked against the public certificate
       authorities and Amazon RDS's. Any libpq ``sslmode`` is accepted, for a server of the Trust's own.
   * - ``OMOP_POSTGRES_DB``
     - ``trustomopdb``
     - The database on that server.
   * - ``DATA_ACCESS_POSTGRES_PASSWORD``
     - generated
     - The read-only login's password. It is the only database login the node holds.
   * - ``TRUST_DATA_SEED``
     - ``true``
     - ``false`` for a Trust with its own data, so that FLIP's sample studies are not loaded into its PACS either.

Leave ``OMOP_BACKEND`` unset: a kit with both ``OMOP_BACKEND=snowflake`` and ``OMOP_EXTERNAL_HOST`` is refused.

Then start the Trust as on any node of its kind (``join``, ``deploy`` or ``up-onprem-trust``). The start ends by reading
the database as a cohort query would: when it is unreachable, its certificate is refused or it holds no ``omop`` schema,
the start fails and prints the reason. Run the same check at any time with
``make -C trust check-omop KIT=<CODE> HUB=<env>``, or with the ``check-omop`` target of ``trust/deploy/helm`` on
Kubernetes.

The Trust API keeps asking the Data Access API's ``/health/omop``, which opens a session with the read-only login, so
the hub shows OMOP down when the database stops answering.

.. _omop-test-database:

Setting up a test database
--------------------------

A test Trust has no OMOP of its own, so one is made for it first, in two steps that are separate from starting the
Trust:

#. Create a small server and an empty database named as ``OMOP_POSTGRES_DB``. FLIP uses no extension; PostgreSQL 17 is
   the version its own OMOP image runs. The page of each kind of node has the commands, with the smallest size the cloud
   sells.
#. Put the server's name in the kit as ``OMOP_EXTERNAL_HOST`` and run ``prepare-omop``. It signs in as the database's
   admin, creates the ``omop`` schema and the read-only login, then loads the DICOM vocabulary and FLIP's sample
   patients.

The Trust then connects to that database as it would to a real one. The admin's login goes in a file of its own, and
never in the kit:

.. code-block:: shell

   # omop-admin.env, readable by you alone (chmod 600); the values are not quoted
   OMOP_POSTGRES_USER=<admin>
   OMOP_POSTGRES_PASSWORD=<password>

.. list-table::
   :widths: 26 74
   :header-rows: 1

   * - Node
     - ``prepare-omop``
   * - On-premises host
     - ``make -C trust prepare-omop KIT=<CODE> HUB=<env> OMOP_ADMIN_ENV_FILE=<file>``, on the host
   * - AWS EC2
     - The same target of ``trust/deploy/terraform/aws/ec2``, after ``provision`` (:ref:`ec2-omop-rds`)
   * - Azure VM
     - The file goes in the kit tarball, then ``make prepare-omop`` before ``join`` (:ref:`azure-vm-omop-postgres`)
   * - Kubernetes, with AKS and EKS
     - The same target of ``trust/deploy/helm``, before the first deploy (:ref:`aks-omop-postgres`, :ref:`eks-omop-rds`)

It runs on the node, or in the cluster, so the database never has to admit an operator's machine. It can be repeated: a
database that already holds the OMOP tables keeps them and their rows, and only the read-only login, its password and
its grants are applied again. ``RESEED=true`` loads the sample patients again. It is refused for a Trust with
``TRUST_DATA_SEED=false``, which connects to its own data.

The licensed vocabulary is not loaded, and cohort queries that name concepts through ``omop.concept`` need it. The x-ray
tutorial ships a ``query_novocab.sql`` that does not. To load your own copy (:ref:`onprem-core-vocabulary`), run
``trust/omop-db/files/load_core_vocab.sh`` with the admin's login on a machine that reaches the database.

Removing the node leaves the database, and its bill, in place: delete a test database when the test is over.

Configuring a Snowflake Trust
=============================

These are environment variables of the Trust's Data Access API. They are kept in the **Trust-local
credentials** section of the Trust's kit file (``trust/.env.<CODE>.<env>``), hand-edited by the operator and
never written by ``register-trust``:

.. code-block:: shell

   OMOP_BACKEND=snowflake
   SNOWFLAKE_ACCOUNT=<account locator>
   SNOWFLAKE_WAREHOUSE=FLIP_<CODE>_WH
   SNOWFLAKE_DATABASE=FLIP_TRUST_<CODE>
   SNOWFLAKE_SCHEMA=OMOP   # optional: the schema the OMOP views are in
   SNOWFLAKE_ROLE=FLIP_<CODE>_OMOP_READER
   # Off Snowpark Container Services only: the service user and its private key
   SNOWFLAKE_USER=<service user>
   SNOWFLAKE_PRIVATE_KEY_FILE=/etc/flip/snowflake_key.p8
   # or, in place of the key, a programmatic access token
   # SNOWFLAKE_PAT_FILE=/etc/flip/snowflake_pat

A Docker Compose or Kubernetes node reads them from the kit (:ref:`omop-snowflake-node`). The Snowpark Container
Services node sets them in its own service spec and signs in with its token.

Authentication is **never** by password, and there is no setting for one. Three modes are supported:

- **Snowpark Container Services OAuth token.** A service running inside SPCS is handed a short-lived token at
  ``/snowflake/session/token`` and connects back to its own account through ``SNOWFLAKE_HOST``. Nothing is
  stored, and the token is re-read on every connect so a rotation is picked up. This is how an SPCS service is
  meant to authenticate, and it is used when the Trust sets neither of the files below.
- **Key pair**, the one to prefer for a Trust node outside Snowflake: a ``TYPE = SERVICE`` Snowflake user, which cannot
  have a password at all, with its private key mounted into the Data Access API as a read-only file. The key is an
  unencrypted PKCS#8 PEM: a passphrase would be stored beside it on the same node, so it would protect nothing. Convert
  an encrypted key with ``openssl pkcs8 -topk8 -nocrypt -in <key> -out <file>``.
- **Programmatic access token**, for a site that issues its service users tokens and not key pairs
  (:ref:`omop-snowflake-pat`). It expires, and the token itself is sent at each sign-in, which a private key never
  is. A kit names a key or a token, not both.

**The read-only role is a prerequisite, and the Trust creates it.** FLIP cannot: the Trust owns its Snowflake
account. The script to run is shipped at :gh:`trust/data-access-api/sql/snowflake_readonly_grants.sql`; it
grants ``SELECT`` on the OMOP schema and nothing else, no write or DDL privilege of any kind, and a statement
timeout. Treat it exactly as the PostgreSQL read-only role below is treated: the Trust cannot be onboarded until
it exists.

**Network.** One new outbound destination from the Trust node: the Trust's own Snowflake account, on HTTPS 443.
The account's host is not the only one the connector calls (large results come from the account's stage storage,
and certificates are checked against OCSP hosts on port 80), so take the list from the account itself:
``SELECT SYSTEM$ALLOWLIST()``, or ``SYSTEM$ALLOWLIST_PRIVATELINK()`` for an account reached over a private link.
No inbound rule, and no change to the claim that Trust systems accept no inbound connections. A Trust that
egresses through a proxy needs that proxy configured for the connector.

**Health.** ``data-access-api`` exposes ``/health/omop``, which opens a session and reports what happened (on
Snowflake with the driver's heartbeat, which runs no query: the Trust API asks every 30 seconds); the
Trust API uses it instead of the TCP port probe whenever the OMOP database is not on the node, so a Snowflake Trust
reports a truthful OMOP status rather than a permanently red port.

.. _omop-snowflake-node:

A Docker Compose or Kubernetes node on Snowflake
================================================

With ``OMOP_BACKEND=snowflake`` in the kit, the node's services stay where they are and only the cohort queries
leave it, for the Trust's own Snowflake account. No copy of the OMOP database is made. The node does save the rows
of an approved project's cohort, for up to 10 days, so that training does not query Snowflake every round; a patient
removed from the Trust's OMOP is gone from them when they are next read (:doc:`component-trust-apis`).

What changes on the node:

- **No OMOP database runs.** Docker Compose starts no ``omop-db`` and the Helm chart renders none, nor its
  vocabulary load. The first install loads no sample OMOP rows; sample imaging still goes to the PACS unless
  the kit has ``TRUST_DATA_SEED=false``. The ``make`` targets that work on ``omop-db`` (``seed-omop``,
  ``omop-db-roles`` and the rest) refuse, saying why.
- **The private key is a file, never a value.** ``SNOWFLAKE_PRIVATE_KEY_FILE`` is the key's path outside the
  container. On Docker Compose that is a path on the Trust host, mounted read-only into the Data Access API; the
  container's user (``FLIP_UID``, else 1000) must be able to read it. On Kubernetes it is a path on the machine
  that runs the deploy: ``make deploy`` copies the key into a Secret of its own,
  ``<release>-flip-trust-snowflake-key``, which the pod mounts
  (``make -C trust/deploy/helm snowflake-key-secret KIT=<CODE>`` does that step alone, for a rotated key). The key
  is in no values file and not in ``helm get values``. An access token (``SNOWFLAKE_PAT_FILE``) is handled the same
  way, in the Secret ``<release>-flip-trust-snowflake-pat``, which ``snowflake-pat-secret`` writes.
- **A kit that is half filled in is refused** before any container is touched, naming the missing line.

To move a running Docker Compose node from its own ``omop-db`` to Snowflake, stop it first
(``make -C trust down-trust KIT=<CODE>``), then edit the kit and start it again. The old database's data
directory is left as it is.

What the Trust's Snowflake administrator provides:

- **A service user, the read-only role and a warehouse**, with
  :gh:`trust/data-access-api/sql/snowflake_readonly_grants.sql` (section 5 creates the user and its network policy). You
  make the key pair and send only the public half (:ref:`omop-snowflake-key`). Give FLIP a small warehouse of its own
  with a credit limit: the script sets a statement timeout on the warehouse, and a warehouse of its own shows what FLIP
  costs.
- **A schema of OMOP views**, ``OMOP`` unless the kit's ``SNOWFLAKE_SCHEMA`` names another. Cohort queries
  still call it ``omop`` (:ref:`omop-schema-mapping`), and a Trust whose tables are named or keyed differently
  builds views with the OMOP names there.
- **A route from the node to the account**: the hosts under *Network* above, and the node's outbound address in
  the account's network policy if it has one.

FLIP's own SQL reads these columns, whatever the cohort queries read on top. The cohort's charts are drawn from
them: a chart whose column is missing comes back empty, and the rest of the answer is unchanged.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Table
     - Columns
   * - ``person``
     - ``person_id`` (integer), ``gender_concept_id``, ``gender_source_value``, ``year_of_birth``,
       ``race_concept_id``
   * - ``image_occurrence``
     - ``person_id``, ``accession_id``, ``modality_concept_id``, ``anatomic_site_concept_id``,
       ``image_occurrence_date``
   * - ``condition_occurrence``
     - ``person_id``, ``condition_concept_id``
   * - ``concept``
     - ``concept_id``, ``concept_name``, ``vocabulary_id``, ``concept_code``
   * - ``concept_ancestor``
     - ``ancestor_concept_id``, ``descendant_concept_id``, ``min_levels_of_separation``. When it is empty,
       queries still run, but a cohort of no one logs an error saying the vocabulary is not loaded

**Cost.** Every query runs on the Trust's warehouse. Cohort statistics are cached. An approved project's cohort is
read once at approval and again when training finds it more than 10 days old (``COHORT_REFRESH_DAYS``); training
rounds and the project page are served from the saved copy. Give FLIP a warehouse of its own with a
credit limit, and a short ``AUTO_SUSPEND`` (60 seconds): the default keeps it running for 10 minutes after each query.

.. _omop-snowflake-key:

Making and keeping the key
--------------------------

Make the key pair where the private key will be kept, and send only the public half. On Docker Compose that is
the Trust host; on Kubernetes, the machine you deploy from.

.. code-block:: shell

   openssl genrsa 2048 | openssl pkcs8 -topk8 -nocrypt -out snowflake_key.p8   # the private key
   chmod 600 snowflake_key.p8
   openssl rsa -in snowflake_key.p8 -pubout | grep -v -- '-----' | tr -d '\n'   # the public key, on one line

The last command prints the value the Snowflake administrator sets as the user's ``RSA_PUBLIC_KEY``. To check
that the account holds the matching key, compare the ``RSA_PUBLIC_KEY_FP`` of ``DESC USER <user>`` with
``SHA256:`` followed by the output of
``openssl rsa -in snowflake_key.p8 -pubout -outform DER | openssl dgst -sha256 -binary | openssl enc -base64``.

**Keep one copy, and no backup.** A lost key is replaced with a new pair, as in a rotation below, so a copy
anywhere else only adds a place it can leak from. It never travels by email, chat or a shared drive.

- **On Docker Compose** the key stays on the Trust host, outside the repository, at the kit's
  ``SNOWFLAKE_PRIVATE_KEY_FILE``. It is owned by the Data Access API's user (``FLIP_UID``, else 1000), mode
  ``600``.
- **On Kubernetes** it stays on the machine you deploy from, outside the repository, mode ``600``: every deploy
  reads it again into the ``<release>-flip-trust-snowflake-key`` Secret. In the cluster, whoever can read Secrets
  in the namespace can read the key. Ask the cluster's administrator whether Secrets are encrypted at rest, and
  check who can read them with ``kubectl auth can-i get secrets -n <namespace> --as=<user>``.

**Make a stolen key useless elsewhere.** Ask the Snowflake administrator for a network policy on the user that
admits only the node's outbound address (section 5 of the grant script). A policy on a user takes precedence over
the account's.

**Rotating the key**, with no downtime:

#. Make a new pair as above, in a new file.
#. The Snowflake administrator adds the new public key in the user's second slot:
   ``ALTER USER <user> SET RSA_PUBLIC_KEY_2 = '<new public key>';``. Both keys now sign in.
#. Put the new key in place.

   - Docker Compose: copy it over the old file, ``cp <new file> <SNOWFLAKE_PRIVATE_KEY_FILE>``, which keeps the
     file the container mounts, then restart the Data Access API container.
   - Kubernetes: replace the file at the kit's path, then
     ``make -C trust/deploy/helm snowflake-key-secret KIT=<CODE>`` and
     ``kubectl rollout restart deployment/<release>-flip-trust-data-access-api -n <namespace>``.

#. Once the Trust's OMOP status is healthy again, the administrator removes the old key:
   ``ALTER USER <user> UNSET RSA_PUBLIC_KEY;``. The next rotation uses the first slot.

.. _omop-snowflake-pat:

Signing in with a programmatic access token
-------------------------------------------

Use a token only where the Snowflake administrator will not set a public key on the service user. The administrator
creates it for the read-only role:

.. code-block:: sql

   ALTER USER <user> ADD PROGRAMMATIC ACCESS TOKEN FLIP_DATA_ACCESS
     ROLE_RESTRICTION = '<SNOWFLAKE_ROLE>'
     DAYS_TO_EXPIRY = 90;

By default Snowflake gives a service user a token only if a network policy applies to that user (section 5 of the
grant script) and the token names its role. A token lasts 15 days unless ``DAYS_TO_EXPIRY`` says otherwise, 365 at
most, and its expiry cannot be changed later.

Put the token, and nothing else, in a file of mode ``600``, where the key would be kept (above), and name the file in
the kit as ``SNOWFLAKE_PAT_FILE``, with no ``SNOWFLAKE_PRIVATE_KEY_FILE``. Write it with an editor: a token typed into
a command stays in the shell's history.

**Renew it before it expires.** Once it has, the Trust's OMOP status goes down, and new cohort queries, approvals and
the renewal of saved cohort rows fail until there is a new one. Put the date in a calendar; FLIP does not warn of it.

#. The administrator runs ``ALTER USER <user> ROTATE PROGRAMMATIC ACCESS TOKEN FLIP_DATA_ACCESS;``, which prints a new
   token with the same lifetime. The old one works for 24 more hours.
#. Put the new token in place. The Data Access API reads the file each time it opens a session, so it needs no restart.

   - Docker Compose: copy it over the old file with ``cp``, which keeps the file the container mounts.
   - Kubernetes: replace the file at the kit's path, then
     ``make -C trust/deploy/helm snowflake-pat-secret KIT=<CODE>``. The pod sees it within a couple of minutes.

A node that moves from a token to a key keeps the old Secret: delete ``<release>-flip-trust-snowflake-pat`` once the
Trust's OMOP status is healthy, and have the administrator remove the token from the user.

**************
Access control
**************

On the ``postgres`` backend the Data Access API runs cohort queries as a **read-only database user**
(``DATA_ACCESS_POSTGRES_USER``, ``data_analyst_reader`` by default). Its grants are:

- ``CONNECT`` on the database, ``USAGE`` on the ``omop`` schema, and ``SELECT`` on its tables and sequences;
- ``INSERT``, ``UPDATE``, ``DELETE``, ``TRUNCATE`` and ``CREATE`` explicitly revoked;
- at most five connections and a 300-second statement timeout.

This is the database half of the Data Access API's query validation. Compose and Kubernetes apply the same
grants, at different times: Compose when the database is first initialised, the Kubernetes chart on every pod
start, so an upgrade also narrows a role created by an older chart. A database the node does not run gets them from
``prepare-omop`` (:ref:`omop-managed-postgres`).

.. note::

   The admin of a managed PostgreSQL is not a superuser, so it cannot withdraw what the service itself grants to every
   login, such as connecting to the server's other databases or calling some built-in functions. ``prepare-omop``
   withdraws what it may and prints one warning for each kind that stays. Writing to OMOP is refused either way. Give
   FLIP a server of its own if the others on it must stay out of reach.

.. note::

   On Kubernetes, the narrowing comes from the ``omop-db`` image. An ``omop-db`` image older than the release that added
   this narrowing leaves an existing role's wider access in place, and logs a warning saying so. The upgrade path is in
   the :gh:`chart README <trust/deploy/helm/README.md>`. The query validator's ``omop``-schema pin applies either way.

On the ``snowflake`` backend the equivalent is the ``FLIP_<CODE>_OMOP_READER`` role created by the grant script
above: ``USAGE`` on the database, the OMOP schema and the warehouse, ``SELECT`` on the OMOP tables and views,
and nothing else — no write, no DDL, no other schema, and a ``STATEMENT_TIMEOUT_IN_SECONDS``. The query
validator's rules are identical on both backends; only the list of unrecognised functions it refuses is
engine-specific, because PostgreSQL's ``pg_catalog`` surface and Snowflake's ``SYSTEM$…`` / ``RESULT_SCAN`` /
stage surface are different problems.

**Results are also gated on the Trust's disclosure threshold** (``COHORT_QUERY_THRESHOLD``, default 10), and a
project's cohort membership is fixed at approval. Both are described on :doc:`component-trust-apis`;
:doc:`/security` covers all the controls around the clinical data boundary.

.. _omop-dev-instance:

*******************************
Mocked instance for development
*******************************

Development and staging Trust stacks run a mocked OMOP database, the ``ghcr.io/londonaicentre/omop-db`` PostgreSQL image
built from ``trust/omop-db/``. Its synthetic cohort data is a single canonical CSV dataset on the public Hugging Face
dataset `londonaicentre/trust-data <https://huggingface.co/datasets/londonaicentre/trust-data>`_, split
deterministically across however many mock Trusts you stand up.

Getting the data
================

The container starts with an empty schema. The Trust's slice of the mock projects is then seeded from the
published per-project tables:

- A data version is a git tag on the dataset, pinned in ``trust/.data_version`` (one pin for OMOP and Orthanc).
- ``trust/.data_manifest.json`` records the commit that tag was published at and the sha256 of every file. The
  tables and DICOM sets are fetched at that commit, and a file whose bytes differ is refused before it is loaded. A
  version the manifest does not pin is refused unless ``TRUST_DATA_UNPINNED=1`` is set.
- The download is anonymous; no AWS credentials are needed.
- Bringing a Trust up seeds an empty database automatically, and later starts reuse the seeded volume. A change
  to the pinned version does not reach a seeded Trust on its own: re-seed it with ``make -C trust seed`` and
  ``CLEAR=1``.
- By default only the chest X-ray project is seeded this way. The spleen and brain MRI projects regenerate their
  DICOM locally, so they are seeded from ``fl-tutorials`` instead, for example with
  ``make -C fl-tutorials seed-spleen KIT=GSTT``. See the :gh:`datasets README <fl-tutorials/datasets/README.md>`.

To seed by hand:

.. code-block:: shell

   make -C trust ensure-seeded KIT=GSTT             # seed an empty OMOP and PACS; leave a seeded one alone
   make -C trust seed KIT=GSTT PROJECTS="…"         # load further published projects
   make -C trust seed KIT=GSTT PROJECTS="…" CLEAR=1 # move a seeded Trust to a new pinned version

Every row carries a ``source_trust`` column, its OMOP partition: N Trusts are a deterministic split of the one dataset.

.. seealso::

   The :gh:`omop-db README <trust/omop-db/README.md>` for the partition modes.

.. _omop-synthea-ehr:

Condition rows for the EHR tutorial
===================================

The seeded data carries the imaging cohorts (persons, visits, ``image_occurrence``) but **no**
``condition_occurrence`` rows, so any query that filters on a diagnosis returns nothing on a fresh dev Trust.
The EHR risk-prediction tutorial adds them with a separate step. It downloads a synthetic 29,028-person
Synthea cohort from the ``londonaicentre/trust-data`` dataset on Hugging Face (anonymous, about 120 MB) and
appends this Trust's slice.

Run it once per Trust, with the stack up, naming the Trust's kit. The loader logs in with the kit's OMOP
credentials, takes the Trust's half from its slot (or ``SOURCE_TRUST=``, as the seed does), and refuses a
Trust whose kit sets ``TRUST_DATA_SEED=false``:

.. code-block:: shell

   make -C trust load-synthea-ehr KIT=GSTT          # the dev stack's two Trusts
   make -C trust load-synthea-ehr KIT=KCH
   make -C trust load-synthea-ehr KIT=<CODE> HUB=prod   # a site's own Trust

- Each Trust gets a disjoint slice by ``person_id``, so the federated run sees genuinely partitioned cohorts.
- The loader is safe to re-run: it tags its rows in ``person_source_value`` and replaces only those, leaving the
  imaging cohorts untouched.

.. tip::

   A Trust on Kubernetes publishes no host port. Port-forward ``svc/omop-db``, pass the connection as ``make``
   variables, then restart its data-access-api. The recipe is in the
   :gh:`chart README <trust/deploy/helm/README.md>`, "OMOP core vocabulary".

``KIT=`` is refused on a Trust whose OMOP is a database of its own (:ref:`omop-managed-postgres`). For a test Trust,
run the loader from a machine that reaches the database, with the login that set it up:

.. code-block:: shell

   PGSSLMODE=require make -C trust/omop-db load-synthea-ehr TRUST_INDEX=<i> NUM_TRUSTS=<n> \
     OMOP_DB_HOST=<host> OMOP_DB_PORT=5432 OMOP_POSTGRES_USER=<admin> \
     OMOP_POSTGRES_PASSWORD='<password>' OMOP_POSTGRES_DB=<database>

The ADNI cohort for the causal-discovery tutorial
=================================================

The biomarker causal-discovery tutorial uses ADNI, which is access-controlled, so this seed step downloads
nothing. The licence holder first converts their own ADNI download
(``make -C fl-tutorials convert-adni-cohort``), then appends each Trust's slice the same way as the EHR loader:

.. code-block:: shell

   make -C trust load-adni-cohort TRUST_INDEX=<1|2> OMOP_DB_PORT=<5434|5436>

.. warning::

   Use this on a local development stack only. Nothing derived from ADNI may be loaded into a shared Trust.

Seeding the vocabulary
======================

The published image and trust data contain **no licensed vocabulary**. SNOMED CT, LOINC, Read v2 and dm+d are
licensed, so each environment loads the bundle it is licensed to use into its own running database, once.

``load-omop-vocab`` needs the bundle unpacked in ``trust/omop-db/data/vocab_aicentre_core_20240916/``. Get it
first, in one of two ways:

- **AI Centre developers**: ``AWS_PROFILE=dev make -C trust/omop-db fetch-vocab-core``, with the ``dev`` profile
  set up as in :gh:`Setting up AWS access <docs/developer/dev-environment.md>`. It reads the AI Centre staging bucket by
  default (``VOCAB_S3_BUCKET`` names another). ``load-omop-vocab`` runs this for you; it skips the download if the
  directory exists, and fails without AWS access if it does not.
- **Every other site**: build an equivalent export from `OHDSI Athena <https://athena.ohdsi.org/>`_ under your
  own licences and unpack it into that directory, as :ref:`onprem-core-vocabulary` describes.

With the bundle in place, load it:

.. code-block:: shell

   make -C trust/omop-db load-omop-vocab                    # Trust_1 (GSTT, port 5434)
   make -C trust/omop-db load-omop-vocab OMOP_DB_PORT=5436  # Trust_2 (KCH)

.. warning::

   Until this has run, **a cohort query that resolves core-vocabulary concepts returns nothing**, including the
   chest X-ray query above. The stack starts cleanly and the result looks like an empty cohort.

   To diagnose it, do not count ``omop.concept`` (it holds the DICOM vocabulary either way). The empty table is
   ``omop.concept_ancestor``. When a cohort comes back empty, the Data Access API checks it and logs an error
   naming this cause and the command to fix it. The empty answer is not cached, so the query works as soon
   as the vocabulary is loaded.

   The spleen query still works on an unseeded stack: it filters on a concept id but never joins
   ``omop.concept``.

The DICOM vocabulary is freely redistributable and the trust-data seed already loads it, so it needs no step of
its own.

.. seealso::

   The :gh:`omop-db README <trust/omop-db/README.md>` for the full vocabulary roster, versions and licensing.
