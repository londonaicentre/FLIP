##############
FLIP workflow
##############

This page follows one project from the first cohort query to a trained model. It explains what happens at each stage,
who acts, and what stays inside each trust. The step-by-step instructions for the web interface are in
:doc:`user-guides`.

The same flow covers **evaluating** an existing model, a special case of training with a single round (see
`Training and results`_).

.. list-table::
   :header-rows: 1
   :widths: 22 30 48

   * - Stage
     - Who acts
     - Outcome
   * - `Cohort query`_
     - Researcher
     - The researcher knows how many matching patients each trust holds.
   * - `Project approval`_
     - Researcher, then each trust
     - Approving trusts fix the cohort and, for imaging projects, pull its images into their own XNAT.
   * - `Image enrichment`_
     - Project members (optional)
     - Images carry the labels or segmentations the model needs.
   * - `File uploads`_
     - Researcher
     - The model's code and configuration are uploaded to the hub and have passed its checks.
   * - `Job start`_
     - Researcher
     - The code is running at the participating trusts, on each trust's data.
   * - `Training and results`_
     - Automatic
     - A trained model and its metrics are ready to download.

**How to read the diagrams.** Each diagram is a swimlane: one column per person or service, with time running
downwards. The numbers on the arrows match the numbered steps in the text. Services on the left run in the Central
Hub; services on the right run inside each trust.

.. important::

   **Nothing connects into a trust.** A trust's services fetch their work from the Central Hub by polling it, and its
   FL client opens its own connection to the FL server. Patient-level data never leaves the trust; only aggregate
   statistics, model updates, training metrics and status information reach the hub.

.. contents:: On this page
   :local:
   :depth: 1

************
Cohort query
************

*Who: the project owner*

Before asking any trust to take part, the researcher checks that enough suitable patients exist. They describe the
cohort as an SQL query against the :term:`OMOP` data model, and FLIP runs it at every registered trust.

.. figure:: assets/workflow/cohort-query.svg
   :align: center
   :target: _images/cohort-query.svg
   :alt: A sequence diagram. The researcher creates a project, writes a cohort query and runs it on all trusts. The hub
         checks the query and queues a task per trust. Each trust's trust-api polls the hub over HTTPS and receives the
         encrypted task, asks data-access-api to run it, which runs validated, read-only SQL against OMOP. Only
         aggregate statistics go back to the hub, which shows the researcher the cohort size and summary per trust and
         combined.

   Cohort query.

**1–2.** The project owner creates the project, adds its members, writes the cohort query and runs it on all
registered trusts.

**3–5.** The hub checks the query, so obvious mistakes are reported at once, and queues one task per trust. Each trust
picks up its task the next time it polls the hub, a few seconds later.

**6–8.** At the trust, ``data-access-api`` checks the query again (a single read-only ``SELECT`` on the OMOP schema)
and runs it against the trust's own OMOP database.

**9–11.** The trust sends back **aggregate statistics only**, never patient rows. If the cohort has fewer patients
than the trust's minimum group size, the trust reports only that it is below the threshold; within the breakdowns,
small groups are merged. The researcher sees the results per trust and combined, and can refine and re-run the query
until the cohort is large enough.

.. seealso::

   :ref:`create-cohort-query`.

****************
Project approval
****************

*Who: the researcher stages the project; each trust's* :term:`Trust Admin` *(or a FLIP admin, if the trust has
none) approves or declines it*

Every trust decides for itself whether its patients' data may be used. Approval is also the moment the cohort is fixed
and, for imaging projects, the images are fetched.

.. figure:: assets/workflow/approval-and-imaging.svg
   :align: center
   :target: _images/approval-and-imaging.svg
   :alt: A sequence diagram. The researcher stages the project and a Trust Admin or FLIP admin approves it. The hub
         queues a freeze-cohort task and a create-imaging task, which trust-api collects on its next poll. data-access-
         api freezes the cohort membership at the trust; imaging-api creates the XNAT project and its members, who are
         sent XNAT invitation emails. imaging-api asks data-access-api for the frozen cohort's accession numbers and
         XNAT retrieves those studies from the PACS over DICOM. When the researcher opens the project page, the hub
         queues an import-status task and trust-api reports the import progress.

   Project approval and image retrieval at one trust.

**1.** The researcher chooses the trusts whose data they need and **stages** the project. Only trusts whose query
returned a usable cohort can be chosen. Staging locks the project details and the cohort query.

**2.** Each staged trust decides in its own time. The decision is agreed offline with the trust's information
governance team, then recorded in FLIP, which notes who decided and when.

**3–5.** On approval, the hub queues two tasks for that trust: freeze the cohort, then create the imaging project. The
trust runs them in that order when it next polls.

**6–8.** **The cohort is frozen.** The trust checks its minimum group size again, runs the approved query once and
stores the list of patients and studies it returned, at the trust. From now on, training sees only those patients and
studies: a patient removed from OMOP drops out, but no new patient can join. If the cohort is now below the minimum,
nothing is frozen and no images are fetched.

**9–12.** ``imaging-api`` creates a project in the trust's :term:`XNAT` and adds the project members, creating XNAT
accounts where needed. The hub then emails each member: new users get a link to set their XNAT password, existing
users a notice that they have access.

**13–16.** **The images are fetched.** ``imaging-api`` takes the frozen cohort's accession numbers and asks XNAT to
find and import those studies from the trust's :term:`PACS`. The images stay in that trust's XNAT.

**17–21.** While the project page is open, the hub keeps asking each trust for its import progress. The trust picks up
each request on its next poll and posts back the counts.

How the decisions combine:

- The project is **approved** as soon as one trust approves it. A trust that approves later joins at that point.
- Decisions can change while the project is staged. Once it is approved they are final, and a trust that **declined**
  takes no further part: its data is never imported or trained on.
- If every trust declines, the project stays staged. A FLIP admin can unstage it so the researcher can amend it.

.. note::

   **Tabular-only projects.** A project created with **Includes imaging data** turned off only freezes its cohort
   (steps 6–8): approval creates no XNAT project and pulls nothing from PACS, there is nothing to enrich, and training
   reads the OMOP cohort data alone. Like **Convert DICOMs to NIfTI**, this option is fixed when the project is
   created.

.. seealso::

   :ref:`stage-project`, :ref:`project-approval` and :ref:`imaging-status`.

****************
Image enrichment
****************

*Who: project members (optional)*

Trust PACS hold images, not the labels or segmentations a model may learn from. Enrichment is where project members add
them, inside each trust's XNAT.

**Do you need it?** Only when the model uses data that is **not in OMOP**, such as segmentation masks or other
annotations drawn on the images. Labels that are already in OMOP, such as a lab result or a coded report finding,
reach the model as a column of the cohort query and need no enrichment.

.. figure:: assets/workflow/image-enrichment.svg
   :align: center
   :alt: A sequence diagram. The project page shows a project member the import progress per trust. The member, on a
         machine inside the trust's network, where alone XNAT is reachable, signs in to the trust's XNAT and adds
         segmentations, labels or annotations.

   Image enrichment, inside each trust's XNAT.

**1.** Enrichment can start at a trust once the project page shows its studies imported (and converted to NIfTI, if
the project converts them).

**2.** Project members sign in to that trust's XNAT, from a machine inside the trust's network: XNAT is reachable only
there. New users first set their password through the link FLIP emailed them at approval; others use their existing XNAT
login. Only the project's members are given access to it.

**3.** They add the annotations, by hand in the XNAT web interface or for the whole cohort with the ``flip-xnat``
upload tool.

.. seealso::

   :ref:`data-enrichment` covers both routes.

************
File uploads
************

*Who: researcher*

The model is the code FLIP will run at each trust. The researcher writes it as an FL app and uploads it to the hub.

.. figure:: assets/workflow/file-uploads.svg
   :align: center
   :alt: A sequence diagram. The researcher creates a model in the project and uploads its code and config.json; the hub
         checks each file in the background and shows each file's status on the model page.

   File uploads.

**1.** The researcher creates a model in the approved project. A project can hold several models.

**2.** They upload the training code, its ``config.json`` and any other files the code needs. The hub refuses file
types it does not accept and files over the size limit before the upload starts.

**3.** The hub checks each file in the background. Model checkpoints are scanned for unsafe content, and a file that
fails is removed. Python files get an advisory code check that never blocks them.

**4.** The model page lists each file with its status and ticks off the files the job type requires. Training can
start once every required file is uploaded and checked.

.. seealso::

   :doc:`working-with-flip-apps` for how to write the code and which files each job type requires, and
   :ref:`upload-model-files`.

*********
Job start
*********

*Who: researcher*

Training starts once the images are in place and the code is uploaded. FLIP sends the same code to each participating
trust, where it runs next to the data.

.. figure:: assets/workflow/job-start.svg
   :align: center
   :target: _images/job-start.svg
   :alt: A sequence diagram. The researcher confirms the dataset is enriched and starts training. The hub queues the job
         until an FL net is free, then submits it to that net's FL server, which sends the app to each FL client over
         the client's own TLS connection. The FL client fetches its cohort rows from data-access-api and each study
         through imaging-api, which downloads it from XNAT; derived files can go back to the XNAT project through
         imaging-api.

   Job start.

**1.** On the model page, the researcher switches on **Dataset enriched** (**Data ready** in a project without
imaging; required even when no enrichment was needed), picks the participating trusts and starts training.

**2.** FLIP queues the job until one of its training networks (*FL nets*) is free.

**3–4.** The hub combines the uploaded code with FLIP's app template and hands it to the FL server of the free net.
Each picked trust's FL client is already connected out to that server and receives the code over that connection;
the other trusts on the net receive nothing, on both FL backends.

**5–6.** The code asks ``data-access-api`` for its data and gets OMOP rows for the frozen cohort, read fresh each time.

**7–9.** For imaging projects, ``imaging-api`` fetches each study from the trust's XNAT into a local folder kept for
that net, and gives the code its path.

**10–11.** The code can also send derived files, such as processed images, back to the XNAT project for later runs.

.. seealso::

   :ref:`initiate-training`.

********************
Training and results
********************

*Who: automatic; the researcher collects the results*

Federated training runs in **rounds**. Each trust trains on its own data, and only the model changes travel to the
hub, where they are combined into one model.

.. figure:: assets/workflow/training-rounds.svg
   :align: center
   :alt: A sequence diagram. In every round the FL server sends the current global model to each FL client, which trains
         on local data and returns a model update and metrics over its TLS connection; the server passes the metrics to
         the hub and combines the updates. After the last round the server sends the final model, each client returns
         test metrics on local data, and the hub shows the researcher the metrics charts and Download Results.

   Training rounds and results.

**1–2.** The FL server sends the current model to each trust, which trains it on local data.

**3.** Each trust sends back its **model update** with the metrics its code recorded. On NVIDIA FLARE the update is
always privacy-filtered before it leaves the trust, and a trust can enforce its own filter. On Flower it is filtered
only if the app adds FLIP's privacy mod (a Flower client plug-in), as all the tutorials do. See
:doc:`components/component-fl-privacy`.

**4–5.** The FL server passes the metrics to the hub, where they appear as charts on the model page while training
runs, and combines the updates into the next global model.

**6–7.** After the last round, each trust tests the final model on its own data.

**8–9.** The FL server saves the final model and results to the hub and marks the model **Results uploaded**, which
frees the net. Project members download them with **Download Results**.

.. note::

   **Evaluation** is a special case of training: one round, in which each trust runs an uploaded model on its own data
   and returns metrics only. No model update leaves the trust.

.. seealso::

   :ref:`training-metrics` and :ref:`view-results`.
