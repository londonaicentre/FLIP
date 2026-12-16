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

.. _user-projects:

###############################
Projects and cohort queries
###############################

.. admonition:: Before you start
   :class: note

   You need to be signed in to FLIP with a suitable :term:`RBAC` role (see :ref:`rbac-roles`). Viewers can open the
   projects they are assigned to but cannot create or change anything.

A **project** groups the people, the cohort and the models of one piece of work. This page covers the project from
creation to the point where the Trusts have approved it and imaging is arriving at each Trust.

Who can do what on a project:

- The **owner**, who created it, or a FLIP administrator edits it, runs and changes its cohort query, stages it and
  deletes it.
- **Members** the owner added open it and, with the ``researcher`` role, add and train their own models.
- Once the project is **staged**, its details, members and cohort query are locked. A FLIP administrator can
  un-stage it, but only until the first Trust approves. After that it cannot be changed: a different cohort or set of
  members needs a new project.

.. contents:: On this page
   :local:
   :depth: 1

*********************
The Projects page
*********************

After signing in you land on the Projects page. It lists every project you can access: the ones you created and the
ones you were added to. Users with the ``admin`` role see all projects.

You can filter the list, for example by owner or by a keyword in the name or description. Each project carries a type
chip, **Imaging + OMOP** or **OMOP only** (its icons, named by the tooltip); on a wide screen the list view's Type column
names it in one word instead, **Imaging** or **Tabular**. The type filter (**All types**, **Imaging + OMOP**, **OMOP
only**) narrows the list to one kind.

.. figure:: ../assets/generated/gifs/flip/filter-project.gif
   :width: 600
   :align: center

   Filtering list of projects.

.. _create-project:

****************
Create a project
****************

1. Click **Create project** in the top right-hand corner of the Projects page.
2. Enter the project name and description.
3. Choose whether the project **includes imaging data**:

   - Leave it on for an imaging cohort. You can then also choose whether to **convert DICOMs to NIfTI** when the images
     are imported into XNAT.
   - Turn it off for a tabular-only cohort, such as EHR data. No imaging is pulled from PACS, no XNAT project is created
     at the Trusts, and the project page shows no imaging status.

4. Optionally, enter the email addresses of other FLIP users and click **Add** for each, so they can view and
   contribute to the project.
5. Click **Create Project**.

.. important::

   Both imaging options are fixed once the project is created. To change them, create a new project.

.. figure:: ../assets/generated/gifs/flip/create-project.gif
   :width: 600
   :align: center

   Creating a new project.

**************
Edit a project
**************

1. On the project page, click **Edit Project**.
2. Update the project details, such as the name, description and members.
3. Click **Update Project**.

.. figure:: ../assets/generated/gifs/flip/edit-project.gif
   :width: 600
   :align: center

   Editing a project.

.. note::

   You can edit a project until it is staged for approval. After that, your FLIP administrator can **un-stage** it so
   you can edit it again, but only until the first Trust approves it. From then on the project cannot be changed.

****************
Delete a project
****************

Only the project owner or a user with the ``admin`` role can delete a project. You can delete it at any time.

1. Click **Edit Project**.
2. Under **Advanced Options**, click **Delete Project**.
3. Enter the project name.
4. Click **Continue**.

.. figure:: ../assets/generated/gifs/flip/delete-project.gif
   :width: 600
   :align: center

   Deleting a project.

.. warning::

   Deleting a project deletes any training runs in progress; they can no longer be reached.

What happens to imaging already pulled to the Trusts:

- It is **kept** in each Trust's XNAT on purpose. Images could be pulled from PACS again, but the segmentations,
  contours and annotations added during data enrichment could not, so deleting a project never destroys them.
- The project stays visible in XNAT to users who have access to it there. It is no longer reachable through FLIP.
- Removing a Trust's imaging is a **separate administrator action** at the Trust, not part of deleting a project.

Deleting a project is a soft delete: the platform keeps the record and audits the deletion.

.. _cohort-query:

*************
Cohort query
*************

The cohort query is the SQL that selects your project's patients and data at each Trust. Cohort data is held in each
Trust's database in the OMOP Common Data Model, extended with the :term:`MI-CDM` imaging tables. Write every table as
``omop.<table>`` in PostgreSQL's SQL: each Trust runs your query against its own OMOP tables, wherever it keeps them
(:ref:`omop-schema-mapping`), so the same query works at every Trust. See :ref:`the schema reference <omop-schema>` for the tables you can query and
:ref:`omop-sample-queries` for two worked examples.

.. important::

   **Every query must select** ``person_id``. Each Trust counts the distinct patients in your cohort from it before it
   reports anything, and draws the age and sex charts from it. A query whose SELECT list leaves it out is rejected
   when you submit it, and the message tells you to add it. A query that selects ``*`` from tables with neither
   ``person_id`` nor ``accession_id`` cannot be checked in advance: each Trust shows it as **suppressed**, as it
   does a cohort below its privacy threshold.

   **An imaging query returns one row per study.** It returns one row per ``accession_id``, so a study with several
   series (an MRI with T2, ADC and DWI) is one row, not one per series. A Trust refuses a query that repeats a study,
   with a message saying how to fix it, so the cohort size each Trust reports is a count of studies. It checks this
   only for a cohort large enough to be reported at all. A query without ``accession_id`` may return several rows
   for a patient, one per visit or measurement; the cohort size is then shown in patients, with the number of
   records beside it.

   **Imaging projects must select** ``accession_id``. This column of ``image_occurrence`` identifies the DICOM study;
   XNAT uses it to retrieve the images from PACS. If an imaging project's query names its columns explicitly and leaves
   out ``accession_id``, the query is rejected when you submit it, and the message tells you how to fix it.

   A project created without imaging data needs no ``accession_id``. If an existing imaging project's cohort has no
   imaging, re-create the project with **Includes imaging data** turned off.

.. _create-cohort-query:

Create a cohort query
=====================

The query must return ``person_id``, which each Trust counts patients by, and:

- **Imaging project**: ``accession_id`` too, which FLIP uses to fetch each study's images, with one row per study.
  The cohort size is shown in studies. A query that names its columns and leaves ``accession_id`` out is refused
  when you submit it.
- **Health-records project** (created with **Includes imaging data** turned off): one row per person, or one per
  visit or measurement for a longitudinal cohort, with your features and labels as columns. The cohort size is shown
  in patients, with the records beside it when a patient has more than one. Your app receives these rows as they
  are; with several rows per patient, split them by ``person_id`` so no patient is on both sides of a split.

1. On the project page, click **Create Cohort Query** in the **Cohort Query** card on the left.
2. Enter the query in SQL. For an imaging project, for example:

   .. code-block:: sql

       SELECT DISTINCT p.person_id, r.accession_id, c.concept_name, p.year_of_birth FROM omop.person p
       JOIN omop.image_occurrence r ON r.person_id = p.person_id
       JOIN omop.concept c ON p.gender_concept_id = c.concept_id
       WHERE p.year_of_birth < 1980

   ``image_occurrence`` holds one row per series, so ``DISTINCT`` keeps one row per study.

   For a health-records project, for example, one row per person born before 1980 with a flag for a recorded type 2
   diabetes diagnosis (SNOMED ``44054006``):

   .. code-block:: sql

       SELECT p.person_id,
              2023 - p.year_of_birth AS age,
              CASE WHEN EXISTS (
                  SELECT 1 FROM omop.condition_occurrence co
                  WHERE co.person_id = p.person_id AND co.condition_source_value = '44054006'
              ) THEN 1 ELSE 0 END AS label_t2dm
       FROM omop.person p
       WHERE p.year_of_birth < 1980

   The type 2 diabetes tutorial's ``query.sql`` (:ref:`health-records-quickstart`) is a full example.

3. Click **Run on all trusts**. The query is saved and sent to each Trust.
4. View the results from each Trust as they come back. A Trust that could not run the query at all shows **failed**:
   ask your FLIP administrator to check that Trust, then run the query again.
5. As soon as one Trust has returned a cohort, **Run on all trusts** becomes **Re-run query** and a **Next: stage
   project** button appears beside it. Click it to go to :ref:`stage-project`. You do not have to wait for every
   Trust: one that is still running, or never answers, is simply not offered for staging.

Below the query, the charts describe the cohort: age, sex, ethnicity, conditions by body system, modality, body site,
study year and studies per patient. Each bar is the count over every Trust, split into one segment per Trust in that
Trust's colour, with the largest Trust at the bottom. The Trusts are listed above the charts:

- **Point at a Trust**, in the list or at its part of a bar, to pick it out in every chart; the other Trusts fade.
  The tooltip gives its count, its share of that bar, and its share of its own records in the chart (not for
  conditions, where one patient can count in several categories).
- **Click a Trust** in the list to take it out of every chart, and click it again to bring it back.
- **Double-click a Trust** (or Shift+click it) to show that Trust alone, then click others to add them. Double-click
  it again, or click **Show all trusts**, to bring every Trust back.
- The page icon at the top right of a chart shows its numbers as a table.

The first eight Trusts, by number of records, have a colour each; any more share one grey segment.

Each Trust hides any group smaller than its privacy threshold. Small groups are combined into **Other (grouped)**.
If those come to less than the threshold, the smallest group shown is combined with them too, so the hidden numbers
cannot be worked out from the totals. A chart with no group large enough to show is named under the charts instead.
**Not recorded** counts patients or studies with no value for that chart.

.. figure:: ../assets/generated/gifs/flip/cohort-query.gif
   :width: 600
   :align: center

   Creating a cohort query.

What a query may contain:

- **One** ``SELECT`` **statement** against the ``omop`` schema.
- **No writes or schema changes**: ``INSERT``, ``UPDATE``, ``DELETE``, ``MERGE``, ``CREATE``, ``ALTER`` and ``DROP``
  are rejected wherever they appear in the query.
- ``LIMIT`` and ``OFFSET`` **only as literal whole numbers**.

Each Trust parses and checks the query itself, rather than matching keywords, so ordinary read-only functions such as
``SUBSTRING()`` are allowed. The Trust also runs the query as a read-only database user, so it cannot change any data.

Edit a cohort query
===================

You can change and re-run the query, for example after a timeout, until the project is staged. After that, your FLIP
administrator can un-stage the project, until the first Trust approves it (see :ref:`stage-project`).

1. On the project page, click **View Query**.
2. Change the query and run it again, as in :ref:`create-cohort-query`.

.. _stage-project:

***************
Stage a project
***************

Staging asks the Trusts to approve your project. You can stage once the project has a saved cohort query.

1. On the project page, use the switch next to each Trust to include or exclude it. Included Trusts are asked for
   approval and take part in training. Only Trusts that returned a cohort are listed. **Next: stage project** on the
   cohort query page brings you straight here.
2. Click **Stage Project**.

.. figure:: ../assets/generated/gifs/flip/stage-project.gif
   :width: 600
   :align: center

   Staging a project.

.. warning::

   Staging **locks** the project details, members and cohort query. Until the first Trust approves, your FLIP
   administrator can un-stage the project so you can change them. Once a Trust has approved, they cannot be changed:
   a different cohort or set of members needs a new project.

.. _project-approval:

****************
Project approval
****************

Each staged Trust decides **offline** and in its own time. The decision is recorded in FLIP by your FLIP administrator
or, if the Trust has one, by the Trust's own Trust Admin (see :ref:`trust-admin-guide`).

The **Trust Approval** section of the project page shows each Trust as *Pending*, *Approved* or *Declined*, with who
decided and when. The project is approved as soon as one Trust approves it.

.. note::

   Trusts that decline are left out of the imaging import and of training. If every Trust declines, the project stays
   staged: ask your FLIP administrator to un-stage it, amend it and stage it again.

.. _imaging-status:

************************
Imaging project status
************************

After approval, FLIP creates an XNAT project at each participating Trust and imports the cohort's images from that
Trust's PACS (see :ref:`flip-xnat`). The **Imaging project status** section of the project page shows the import's
progress at each Trust.

.. figure:: ../assets/generated/gifs/flip/imaging-status.gif
   :width: 600
   :align: center

   Imaging status overview.

Large imports from PACS can take a long time, and single studies can fail when the system is under strain. FLIP
re-imports failed studies automatically; the **reimport count** shows how often.

Each Trust's card shows the latest counts it reported. If a Trust stops reporting, its card keeps the last counts,
marked **Last known** with the time they were confirmed, and the footer says why:

- *Trust XNAT not reachable*: the Trust's XNAT did not respond.
- *Trust XNAT reachable, but project not found*: XNAT answered but no longer holds the imaging project, for example
  after the Trust's deployment was reset.

The card returns to normal once the Trust reports again.

.. figure:: ../assets/generated/gifs/flip/study-reimport-max.gif
   :width: 600
   :align: center

   Reimport cap has been reached.

.. important::

   Once the **reimport cap** is reached, failed studies are no longer re-imported. If failures remain, contact an XNAT
   administrator; the studies may need manual attention.

Next, add any labels your model needs that are not in OMOP: see :ref:`data-enrichment`.
