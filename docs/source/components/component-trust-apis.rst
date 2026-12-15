.. _flip-trust-apis:

##########
Trust APIs
##########

Three FastAPI services make up FLIP's footprint inside a Trust's Secure Enclave:

- ``trust-api`` — the Trust's only link to the Central Hub;
- ``imaging-api`` — drives the Trust's XNAT;
- ``data-access-api`` — runs cohort queries against the Trust's OMOP database.

They run as containers alongside XNAT, the OMOP database, the FL clients and the logging stack, either under
Docker Compose on a Trust host, from the Kubernetes Helm chart, or as a Snowflake Snowpark
Container Services node. This page is for engineers and Trust operators
who need to know what each service does, what it talks to and which privacy controls it enforces.

.. contents:: On this page
   :local:
   :depth: 2

**************
The Trust node
**************

**Nothing connects into a Trust.** The ``trust-api`` fetches work from the hub over outbound HTTPS, and every
other call stays on the Trust's private container network:

.. code-block:: text

   Central Hub (flip-api)
        ^  outbound HTTPS, TRUST_API_KEY
        |
   trust-api  ---- TRUST_INTERNAL_SERVICE_KEY ---->  imaging-api  ---- REST ---->  XNAT  <-- DICOM -- PACS
        |                                                 |                        (web + DB)
        |                                                 | accession numbers
        |                                                 v
        +------- TRUST_INTERNAL_SERVICE_KEY ---->  data-access-api
                                                          |
                                                    omop-db (read-only role)

   fl-client-net-N ---- derived FL client key ---->  imaging-api / data-access-api
                        (job routes only; no hub URL, no hub credential)

All of a Trust's configuration comes from one kit file, ``trust/.env.<CODE>.<env>``, written when the Trust is
registered.

.. _trust-authentication:

Trust authentication
====================

The hub identifies a Trust by its **API key**, not by IP address or hostname: any host whose kit file holds a
Trust's credentials can act as that Trust. Two keys protect two boundaries:

- The **Trust API key** authenticates the Trust to the hub. It lives only in the Trust's kit file, and as a hash
  on the hub.
- The **Trust-internal service key** authenticates every call inside the Trust, to ``imaging-api`` and
  ``data-access-api``. It never leaves the Trust. Only ``/health`` endpoints are exempt. The FL client gets a
  one-way derivative of it instead, which opens only its job's routes. The threat model is on
  :ref:`trust-internal-service-authentication`.

The kit file carries the settings for both keys, and the other values the Trust needs to reach the hub:

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Setting
     - Purpose
   * - ``TRUST_API_KEY``
     - The Trust API key, sent on every call to the hub.
   * - ``TRUST_API_KEY_HEADER``
     - The header it is sent in. It must match the hub's; the platform default is ``Authorization``.
   * - ``CENTRAL_HUB_API_URL``
     - The public hub API URL the Trust polls, e.g. ``https://app.flip.aicentre.co.uk/api``.
   * - ``AES_KEY_BASE64``
     - The key shared with the hub for task payloads (AES-256-GCM). It must match the hub's key exactly; a mismatch
       fails every task with ``failed authentication``. Payloads in the older CBC format are not accepted, so a
       hub and its Trusts move across that change together.
   * - ``TRUST_INTERNAL_SERVICE_KEY``
     - The Trust-internal service key.
   * - ``EXPECTED_TRUST_ID`` (optional)
     - A self-check: if the hub resolves this host's API key to a different Trust, trust-api stops instead of acting
       as the wrong one (see `Task poller`_).

A Trust must be **registered on the hub** before it can connect, by step 2 of :doc:`/deploy-flip/onboarding-a-trust`
or through the Add-Trust admin flow. Command-line registration writes the API key and internal service key into the
kit file. A Trust added in the UI has no keys until its kit is first downloaded from
**Trust settings** on **My Trust**; ``make -C trust
install-kit`` then writes them into the kit file on the trust host (:ref:`onboarding-kit-from-ui`). No
hub redeploy is needed: the hub reads its Trust list live on every request.

*********
Trust API
*********

The ``trust-api`` exposes a single route, ``GET /health``. Everything else it does is outbound, from two
background loops. If either loop dies, ``/health`` reports ``degraded`` and names it. ``/health`` also shows
what the hub reported on the last heartbeat: its release, and whether this Trust's ``AES_KEY_BASE64`` matches the
hub's.

Task poller
===========

Every ``POLL_INTERVAL_SECONDS`` (default 5) the poller:

1. sends a heartbeat to the hub, with the latest health snapshot (below) when there is one;
2. fetches the Trust's pending tasks;
3. decrypts each task, runs it and posts the result back, one task at a time. Posting a result is retried with
   backoff if the hub does not accept it.

A Trust never pushes progress on its own; the hub only answers this poll.

If the kit file sets ``EXPECTED_TRUST_ID``, the poller checks it against the hub's view of its identity on its
first exchange, and **exits if they differ**. A mis-copied kit file therefore cannot act
as another Trust.

.. list-table::
   :header-rows: 1
   :widths: 24 38 38

   * - Task type
     - What it does
     - Calls
   * - ``cohort_query``
     - Runs the project's cohort query and posts the aggregate statistics to the hub.
     - ``data-access-api`` ``POST /cohort``; hub ``POST /cohort/results``
   * - ``persist_cohort``
     - At approval, records the approved cohort's membership on this Trust (see
       `Approved cohort membership`_). Queued before ``create_imaging``.
     - ``data-access-api`` ``POST /cohort/snapshot``
   * - ``create_imaging``
     - Creates the project's XNAT project and starts retrieving its studies.
     - ``imaging-api`` ``POST /projects/create-project-from-central-hub-project``
   * - ``delete_imaging``
     - Removes the project's XNAT project.
     - ``imaging-api`` ``DELETE /projects/{id}``
   * - ``get_imaging_status``
     - Reports how many of the project's studies are queued, processing, imported and failed. The hub queues it
       whenever the project page asks for the imaging status.
     - ``imaging-api`` ``GET /retrieval/import_status_count/{id}``
   * - ``reimport_studies``
     - Retries the studies the PACS did not deliver.
     - ``imaging-api`` ``PUT /retrieval/reimport_imaging_project_studies/{id}``
   * - ``update_user_profile``
     - Propagates a hub user's profile change to their XNAT account.
     - ``imaging-api`` ``PUT /users``

Health collector
================

Every 30 seconds the collector checks the Trust's own services and grades each one ``healthy``, ``degraded``
(slow), ``down`` or ``unknown``:

- ``imaging-api`` and ``data-access-api``, through their health endpoints;
- XNAT;
- the PACS, through ``imaging-api``'s DICOM ping;
- the OMOP database, with a plain network connection check (on Snowflake, through ``data-access-api``'s
  ``/health/omop``).

The snapshot travels with the next heartbeat and is what the hub's connection-status drawer shows. If a check
cycle fails or hangs, the snapshot is dropped rather than resent, so the hub shows *no data* instead of a stale
green. The PACS ping opens a connection to the hospital PACS, so it runs **at most every five minutes**; the
cycles in between reuse its last result.

***********
Imaging API
***********

The ``imaging-api`` is the only FLIP service that reads or changes anything in XNAT; ``trust-api`` only checks
that XNAT is up. Every route except ``/health`` needs a key, and each router takes exactly one of the two: the
Trust-internal service key, or the FL client's key (``TRUST_FL_CLIENT_KEY``, derived from it). The FL client runs
researcher code, so it holds only its own key, which opens ``/download`` and ``/upload`` and nothing else.

.. list-table::
   :header-rows: 1
   :widths: 16 16 68

   * - Router
     - Key
     - Purpose
   * - ``/projects``
     - Trust-internal
     - Create a hub project's XNAT project (``POST /projects/create-project-from-central-hub-project``) and delete
       it (``DELETE /projects/{id}``).
   * - ``/retrieval``
     - Trust-internal
     - Import status counts and study re-import for a project. Counts come from XNAT's REST API;
       ``imaging-api`` has no access to XNAT's database.
   * - ``/imaging``
     - Trust-internal
     - Ping the PACS.
   * - ``/download``
     - FL client
     - Fetch a study's resources out of XNAT for FL training (``POST /download/images/{net_id}``).
       ``GET /download/project/{hub project id}`` tells the NVFLARE job launcher which XNAT project this trust
       holds for a hub project, and whether a session is archived in it.
   * - ``/upload``
     - FL client
     - Write result files back into an XNAT experiment (``PUT /upload/images/{net_id}``).
   * - ``/users``
     - Trust-internal
     - Update a hub user's XNAT profile (``PUT /users``). Creating a project creates its users and adds them to it.

Creating a project from the hub
===============================

The ``create_imaging`` task runs these steps:

1. Create the XNAT project and set its prearchive rules.
2. Subscribe the project to the XNAT event that converts new DICOM scans to NIfTI. The subscription is active
   only when the project has DICOM-to-NIfTI conversion on, and it fires on new scans only; on a Compose Trust, scans
   already archived are converted with ``make -C trust reconvert-nifti KIT=<CODE> HUB=<env> LAUNCH=1``; without
   ``LAUNCH=1`` it only reports (see :doc:`component-xnat`). A Snowflake node has no XNAT Container Service and skips
   this step; its scans are converted by ``make -C trust/deploy/snowflake reconvert-nifti``.
3. Create or add the hub project's members as XNAT users. The hub then emails each new user a link to set
   their XNAT password, and tells existing users they have been added.
4. Start retrieval in the background. ``imaging-api`` asks ``data-access-api`` for the cohort's **accession
   numbers only** and hands them to XNAT, which retrieves the studies from the Trust's PACS. ``imaging-api``
   never talks DICOM to the PACS itself.

.. seealso::

   Where studies end up, and how anonymisation and conversion run: :doc:`component-xnat`. The PACS side of
   retrieval: :doc:`component-pacs`.

Download cache
==============

The first time an FL client asks for an accession's resources, ``imaging-api`` pulls the study out of XNAT onto
the Trust host, under that net's own images directory. Later requests are served from disk: the next FL round
and, on Flower, the next job. On a Kubernetes Trust running NVFLARE job pods, a job pod holds only its own
project's studies. Each project is an NVFLARE study whose job pods mount that project's folder of the images
directory, read-only, and nothing else; where job pods cannot attach that volume, they mount none and stream each study
from ``imaging-api`` into their own directory. A Trust can instead have job pods mount the project's own directory
of XNAT's archive, read-only, and read each study in place, in which case nothing is copied out of XNAT.

A study unused for seven days is deleted from disk; it is downloaded again from XNAT if a job asks for it later.
Trust operators can change the period with ``IMAGE_CACHE_RETENTION_HOURS`` in the kit file (``imagingApi.env`` on
Kubernetes); ``0`` keeps every study.

What this means for training code:

- Call ``flip.get_by_accession_number`` every round; **do not add your own caching**. Each call checks the
  study's file counts and sizes in XNAT and downloads it again if they have changed.
- Uploads through ``flip.add_resource`` refresh the cached copy automatically.
- Each FL client sees only its own net's directory, so a job cannot read another net's cached studies.

Imaging follows the approved cohort
===================================

A patient who has left a project's approved cohort, for example through the national data opt-out, stops being served
by ``data-access-api`` within 10 days, when it next looks in OMOP (``COHORT_REFRESH_DAYS``, below). From then
``imaging-api`` keeps the project's imaging to the same list:

- **Downloads** of that patient's studies are refused within a minute.
- **The cached copy** on the Trust host is removed within 15 minutes.
- **The study in XNAT** is deleted once it has been off the list for 24 hours, and the patient's XNAT subject
  with it when none of their studies is left. The wait is there because a Trust that reloads its OMOP tables
  can give a shorter list for a while, and only a new pull from the PACS brings a deleted study back; OMOP is asked
  once more before anything is deleted. Each removal
  is logged at the Trust with the project and the accession number.

Nothing is removed while ``data-access-api`` cannot say what the list is. Both times are settings of the Trust
(``COHORT_RECONCILE_MINUTES``, ``COHORT_REMOVAL_GRACE_HOURS``).

***************
Data Access API
***************

The ``data-access-api`` runs the project's cohort query against the Trust's OMOP database in three ways. As in
``imaging-api``, each route takes one key: the FL client's key opens only ``/cohort/dataframe``.

.. list-table::
   :header-rows: 1
   :widths: 30 16 54

   * - Endpoint
     - Key
     - Returns
   * - ``POST /cohort``
     - Trust-internal
     - Aggregate statistics the researcher sees while refining the query: the record count, the age, sex,
       ethnicity and condition-category breakdowns of its patients, and the modality, body site, study year and
       studies-per-patient breakdowns of its imaging. Called by ``trust-api``; researcher code cannot run live
       queries against OMOP.
   * - ``POST /cohort/dataframe``
     - FL client
     - The row-level table an FL client trains on (``flip.get_dataframe``).
   * - ``POST /cohort/accession-ids``
     - Trust-internal
     - The accession numbers whose imaging is pulled into XNAT.

Query validation
================

This service is the **authoritative** check on cohort SQL. The hub's own check only gives the researcher fast
feedback; it is not a security control, and a Trust stays safe whatever the hub accepted. The query is parsed
once, checked, and **rebuilt from the checked version** before it reaches the database. A query is accepted only
if it:

1. is shorter than the configured maximum length;
2. is exactly one non-empty statement;
3. is a ``SELECT`` (no ``COPY``, ``EXPLAIN``, or statements that change data or schema);
4. contains no ``INSERT``, ``UPDATE``, ``DELETE`` or ``MERGE`` anywhere, including inside a ``WITH`` clause;
5. reads only the ``omop`` schema — tables without a schema are pointed at ``omop``, and only a short list of
   table-returning functions is allowed;
6. uses only literal integers for ``LIMIT`` and ``OFFSET``, which blocks one way of extracting data a little at
   a time.

There is **no keyword blocklist**. Instead, queries run as a **read-only database role** whose access is limited
to the ``omop`` schema, under both Compose and Kubernetes, so a statement that got past the checks still cannot
write. The schema rule (5) is still checked on the query itself, in addition to the role's limits.

.. seealso::

   The full rationale is in the :gh:`data-access-api README <trust/data-access-api/README.md#cohort-query-validation>`
   and on :ref:`security`.

Disclosure threshold
====================

``COHORT_QUERY_THRESHOLD`` (default 10), set in the kit file, is the Trust's own **disclosure floor**:

- Aggregate statistics are suppressed when the cohort has fewer distinct patients than the threshold, and
  smaller categories are folded into *Other (grouped)*. When those come to less than the threshold, the smallest
  category shown joins them, so a hidden count cannot be worked out by subtracting the rest from the total.
- Patients are counted from the query's ``person_id`` column, which every query returns. A query whose SELECT list
  leaves it out is refused as invalid before it runs, with a reason naming the column to add; one that selects
  ``*`` is counted from ``person_id`` or, failing that, ``accession_id``, and suppressed like a small cohort when it
  has neither.
- An imaging cohort, one with ``accession_id``, has one row per study. A cohort that clears the threshold but repeats
  an ``accession_id`` is refused as invalid, with a reason saying how to collapse the series rows, so its record
  count is a study count. A cohort without ``accession_id`` may repeat a ``person_id`` (one row per visit); the Trust
  then reports its distinct patients beside the record count. The check reads the rows, so it runs only past the
  threshold, where a refusal cannot reveal anything about a small cohort, and the patient count is released only
  there too.
- Both row-level endpoints refuse a cohort with fewer distinct patients than the threshold. They use one fixed
  message, so a below-threshold cohort looks the same as an empty one.
- The FL client is given the same value, so an app that releases site-level statistics instead of model weights
  (the biomarker causal-discovery tutorial) refuses below it as well.
- The hub cannot change it. A Trust's optional **governance document** can raise it, never lower it, and can
  also deny these routes for chosen projects; a denial looks the same as a below-threshold cohort. See the
  :gh:`Trust README <trust/README.md#trust-governance-policy-optional>`.

The threshold is checked at approval and again on every request. A cohort that shrinks below it stops being
served, and raising it affects projects that are already approved.

Approved cohort membership
==========================

The row-level endpoints serve only the cohort **as it stood at project approval**. At approval, each Trust runs the
approved query once (the ``persist_cohort`` task), records which patients and studies it returned, and saves the
rows. Recording or deleting a cohort (``/cohort/snapshot`` and
``/cohort/snapshot/delete``) takes the Trust-internal key, which the FL client never holds, so training code cannot
change the recorded cohort. After that:

- ``/cohort/dataframe`` serves the saved rows to every model and every round of training. Once they are 10 days old
  (``COHORT_REFRESH_DAYS``), the next training read runs the approved query again, keeps only the approved patients
  and studies, and saves the result in their place.
- ``/cohort/accession-ids`` serves the approved studies that were in OMOP when it last looked: with the rows, and at
  least every 10 days even if nobody trains.
- Both ignore any SQL the caller sends, and refuse a project with no recorded membership.

So a cohort can **shrink but never grow**. A patient removed from OMOP, for example after an opt-out, drops out
when the rows are next read; no new patient or study can join. Only the membership is fixed, not the records: a new
measurement, visit or condition added later for an approved patient is served from then on. The national data
opt-out works per patient, so it acts on membership.

**The saved rows are patient data on the Trust's node.** They hold only the columns the approved query returns, only
the Data Access API's own user can read the file, and it is deleted when it is 10 days old, whether or not the project
still exists on the hub. FLIP does not encrypt it, because the key would be on the same node: keep
``COHORT_SNAPSHOT_STORAGE_DIR`` on an encrypted disk. A Trust that wants no copy sets ``COHORT_REFRESH_DAYS=0``, and
every training read then queries OMOP: twice a round on Flower, once a job on NVIDIA FLARE. To make a removal from OMOP
take effect at once, delete the project's ``rows.json`` and ``imaging.json`` in that directory.

Query cache
===========

Statistics queries are cached in memory, so that refining a query in the UI does not re-run earlier versions
against OMOP each time. By default an entry lasts up to 60 days, the cache holds at most 64 entries, and results
over 50,000 rows are never cached. The cache is per container and is lost on restart.

The cache is never invalidated by changes in OMOP: re-running the same statistics query within 60 days can
return the earlier result. The approval-time snapshot and the row-level endpoints always bypass it. The schema that queries run against is on :doc:`component-omop-database`.

*************
Observability
*************

All three services write single-line JSON logs with a per-request id. Grafana Alloy collects them into Loki,
and you view them in Grafana inside the Trust; see :doc:`component-logging-stack`. Each service's Swagger UI
(``/docs``) is enabled only outside production.

***************
Further reading
***************

- :gh:`trust/README.md` — bringing a Trust
  up, the kit file, standalone operation
- :gh:`trust-api <trust/trust-api/README.md>`,
  :gh:`imaging-api <trust/imaging-api/README.md>` and
  :gh:`data-access-api <trust/data-access-api/README.md>`
  READMEs — deployment, configuration and troubleshooting per service
- Module reference: :doc:`API reference </api-reference>`
