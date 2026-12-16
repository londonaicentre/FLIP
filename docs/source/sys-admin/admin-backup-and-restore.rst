.. Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at
       http://www.apache.org/licenses/LICENSE-2.0
   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

.. _admin-backup-and-restore:

##################
Backup and restore
##################

This page lists, for each way of deploying FLIP, where the state that matters lives, what protects it today, and how
to get it back. In short:

- **Central Hub on AWS.** Terraform turns on some protection: database backups kept for 7 days, versioned S3
  buckets, and guards against deleting the user pool, the secret and the buckets. Nothing is copied out of the AWS
  account.
- **Trust nodes.** FLIP schedules no backups. The only backup FLIP takes is the XNAT database dump that an upgrade of a
  Docker Compose site makes. Backing up a trust is the site's job, with its own tooling.
- **Some state cannot be recreated from anywhere**: a trust's kit credentials, the hub database, the user pool, and
  anything a site added to XNAT. Back these up first.

.. contents::
   :local:
   :depth: 1

******************
Central Hub on AWS
******************

*Who: FLIP admin*

What holds state
================

**Production-grade** means ``HUB=prod``. Staging (``HUB=stag``) keeps the 7-day backups and deletion protection
but takes no final snapshot.

.. list-table::
   :header-rows: 1
   :widths: 18 30 30 22

   * - Store
     - What is in it
     - Protection FLIP configures
     - Can it be recreated?
   * - Hub database (RDS PostgreSQL, ``flip-database``)
     - Projects, cohort queries, models, FL jobs with their metrics and logs, registered trusts (hashes of their
       credentials) and FL kit-slot assignments, user roles and profiles, access requests, audit records.
     - Automated backups kept for **7 days** and deletion protection, on every estate. Production-grade estates
       only: a final snapshot (``flip-database-final-…``) when Terraform or ``make destroy`` deletes the instance.
     - No.
   * - Model files bucket (``…-model-files-uploads``)
     - Model files uploaded by researchers, before and after the malware scan.
     - Versioning; previous versions expire after 30 days. Deleting an object version requires MFA. Terraform
       refuses to destroy the bucket.
     - No. Researchers would have to upload them again.
   * - FL results bucket (``…-fl-results``)
     - Training outputs that researchers download.
     - Versioning, with no expiry. Deleting an object version requires MFA. Terraform refuses to destroy the bucket.
     - No.
   * - App bundles bucket (``…-app-bundles``)
     - The FL application bundle the hub assembles for each model.
     - Versioning. Terraform refuses to destroy the bucket.
     - Its inputs live elsewhere: the model's files, and the templates inside the flip-api image.
   * - AI Centre bucket (``…-aicentre``)
     - The FL participant kits for every net and slot and, for FLARE, each net's root CA state.
     - Versioning. Terraform refuses to destroy the bucket.
     - No. Without the CA state the net must be provisioned again, which issues new kits to **every** trust.
   * - UI bucket
     - The built web UI.
     - Versioning. Terraform refuses to destroy the bucket.
     - Yes: ``make -C deploy/aws deploy-ui`` rebuilds and uploads it.
   * - Secrets Manager secret ``FLIP_API``
     - The AES key shared with every trust, and the FL API key.
     - A deleted secret can be restored for 30 days.
     - Its values also live in the admin's env file and, for CI, in the GitHub environment (see
       `Restoring the hub`_).
   * - Cognito user pool
     - User accounts, passwords and MFA enrolment.
     - Deletion protection. Terraform refuses to destroy the pool.
     - No. A new pool issues new user IDs, so the roles held in the hub database no longer match anyone.
   * - EFS file system
     - The FL server's and FL API's copy of their FL kits, plus the FL server's working files for runs.
     - None.
     - The kits are copies from the AI Centre bucket. Work in progress is lost.
   * - Admin workstation
     - The hub env file ``.env.<env>`` and every trust kit file ``trust/.env.<CODE>.<env>``.
     - None. Both are gitignored.
     - Partly: Terraform inputs can be recovered from AWS (see `Restoring the hub`_). Trust kit credentials cannot.

.. note::

   CloudWatch logs are kept for 365 days on production-grade estates and 90 days elsewhere. They are not backed up.

What ``make destroy`` keeps
===========================

.. code-block:: shell

   make -C deploy/aws destroy HUB=<env>

It lists what it will remove and asks you to type ``yes``.

It **removes**:

- the database (once you have lifted its deletion protection), after a final snapshot on production-grade estates,
  with its parameter and subnet groups;
- the bastion, the security groups and the EC2 IAM role and instance profile;
- the SES email templates;
- any resources Terraform finds depend on these.

It **keeps** everything else, including the Cognito user pool, the ``FLIP_API`` secret, every S3 bucket, the ACM
certificates and Route 53 records, the CloudWatch logs, and the platform's VPC (which this stack does not own).

.. warning::

   **On staging the destroy command takes no final snapshot of the database**, and on every estate AWS deletes the
   automated backups with the instance. With ``HUB=prod`` it deletes the instance with a final snapshot,
   ``flip-database-final-<UTC time>``, and stops before destroying anything else if that snapshot is not available
   afterwards. Deletion protection stops it on every estate; if you remove the protection on staging, take a manual
   snapshot (below) before you run ``make destroy``.

Recommended backups
===================

#. **Take a manual database snapshot** before risky changes, or whenever you need more than 7 days:

   .. code-block:: shell

      aws rds create-db-snapshot --db-instance-identifier flip-database \
          --db-snapshot-identifier flip-database-<yyyymmdd>

   Manual snapshots are kept until you delete them.

#. **Keep the admin workstation's files in a secure store**: the hub env file and every trust kit file. They hold
   secrets, and the kit credentials exist nowhere else (for an EC2 trust, not even on the trust host).

#. **Copy data out of the account if you need to.** FLIP configures no S3 replication, no AWS Backup plan and no
   export of the Cognito user pool. Use your own AWS tooling if your policy requires an off-account copy.

Restoring the hub
=================

The hub database
   AWS restores a snapshot, or a point in time within the last 7 days, into a **new** DB instance. FLIP has no
   runbook for putting that instance behind the hub (flip-api is given the instance's address by Terraform, which
   manages the instance by its name), so plan the cut-over with the AWS documentation. Restore onto the release that
   wrote the backup or a later one: flip-api upgrades the schema when it starts, but cannot move it backward.

   A trust registered after the restore point is unknown to the restored database, so the hub rejects its
   credentials. Register it again (``make -C deploy/aws register-trusts KIT=<CODE> HUB=<env>``), which
   issues new credentials, and send the site its new kit. Or add it again with **Add Trust** and have the site
   download its kit (:ref:`onboarding-kit-from-ui`).

A deleted or overwritten S3 object
   Restore the previous version with S3's versioning. In the model files bucket, previous versions last only 30 days.

The ``FLIP_API`` secret
   Within 30 days of deletion, restore it with ``aws secretsmanager restore-secret --secret-id FLIP_API``. After that,
   its values survive only in the admin's env file and the GitHub environment. If the AES key changes, every site needs
   a refreshed kit: see :ref:`admin-upgrading-sites`, "Refreshing site kits".

A lost hub env file
   Rebuild the Terraform inputs from the deployed environment with
   ``deploy/aws/scripts/reconcile_ci_env.py`` (see the :gh:`AWS deployment README
   <deploy/aws/README.md>`, "Recovering an environment's true values"). It recovers Terraform inputs only, not
   trust, XNAT, Orthanc or OMOP settings.

The Cognito user pool
   FLIP has no way to restore it.

*************************************************
Trust node on Docker Compose (on-premises or EC2)
*************************************************

*Who: site operator* (for an AWS node: whoever deployed it)

What holds state
================

Every trust store is a directory on the host, bind-mounted into the containers. Your kit file's Host-local profile
names each directory; the table gives the default the production stack uses when the kit leaves it unset.

.. list-table::
   :header-rows: 1
   :widths: 17 25 30 28

   * - Store
     - Kit setting (default)
     - What is in it
     - Can it be recreated?
   * - OMOP database
     - ``OMOP_DATA_DIR`` (``/opt/flip/omop/db_data``)
     - The published mock data, seeded at first install; the OMOP core vocabulary you loaded; anything else your
       site loaded.
     - Mock data: yes, by re-seeding. Vocabulary: reload it from your own export (see
       :ref:`onprem-core-vocabulary`). Anything else: no.
   * - Orthanc (the mock PACS)
     - ``ORTHANC_STORAGE_DIR`` (``/opt/flip/orthanc/orthanc-storage``)
     - The published mock DICOM studies.
     - Yes, by re-seeding.
   * - XNAT database and archive
     - ``XNAT_DATA_DIR`` (``/opt/flip/xnat-trust<N>``)
     - ``xnat-db-data/`` (the database), ``xnat-data/archive/`` (the images) and XNAT's working folders. Holds the
       studies pulled from the PACS for approved projects and anything added at the site, such as labels and
       segmentations. Also ``backups/``, where upgrades write database dumps.
     - Pulled images could be fetched from the PACS again; local additions could not. FLIP has no command to rebuild
       a lost archive.
   * - Cohort snapshot store
     - ``COHORT_SNAPSHOT_STORAGE_DIR`` (``/opt/flip/cohort-snapshots/trust-<N>``)
     - The frozen cohort of each approved project: person and accession IDs. Also ``rows.json``, the project's cohort
       rows: patient data, deleted from the store after 10 days. Leave those files out of the backup; they are read
       from OMOP again.
     - Partly. Re-freezing rebuilds it from the live database, which may no longer match the original cohort.
   * - Kit file
     - ``trust/.env.<CODE>.prod`` in the checkout. For an EC2 trust it stays on the admin's workstation.
     - The trust's credentials, the hub-shared settings, your host profile and your local passwords.
     - Hub-shared settings: yes, the admin can refresh them. **Credentials: no** (see below).
   * - Governance document
     - ``ACCESS_POLICY_FILE``
     - Your site's access and disclosure rules, if you set any.
     - Only from your own copy.
   * - FL kit
     - ``FL_KIT_DIR`` (``/opt/flip/fl-kit`` in the kit template)
     - The FL client's certificates and keys.
     - Yes: the admin can package it again.
   * - Images cache
     - ``BASE_IMAGES_DOWNLOAD_DIR`` (``/opt/flip/data/trust-<N>``)
     - Images downloaded from XNAT for FL runs.
     - Yes: it is a cache.
   * - Logs and dashboards
     - Docker volumes ``trust-local-loki-data`` and ``trust-local-grafana-data`` (on EC2: ``/opt/flip/volumes``)
     - Loki logs and Grafana state.
     - Not needed to run the trust.

``<N>`` is ``FL_KIT_SLOT_NUMBER`` from the kit file. When the kit sets ``FLIP_DATA_ROOT``, each of these five whose
own setting is unset is a folder under it: ``omop``, ``orthanc``, ``xnat``, ``cohort-snapshots`` and ``images``. To see the exact host paths a running trust uses, inspect its
containers on the trust host:

.. code-block:: shell

   N=1   # FL_KIT_SLOT_NUMBER from your kit file
   for c in omop-db orthanc data-access-api imaging-api; do
     docker inspect --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' trust${N}-$c-1
   done

**Mock data is re-seedable; site data is not.** The mock OMOP rows and Orthanc studies come from the published trust
dataset, at the version pinned in ``trust/.data_version``, so seeding can always rebuild them. Nothing your site added
on top (the core vocabulary, other OMOP data, XNAT enrichment) can be rebuilt by FLIP.

.. important::

   **Back up the kit file.** The hub keeps only hashes of the trust's credentials and cannot show them again.
   Registering a trust that already exists returns no credentials, so a lost kit file cannot be re-issued as it was
   (see `Restoring a trust node`_).

Recommended backups
===================

*Who: site operator, on the trust host*

FLIP schedules none of these. Take them with the site running: a first-install command starts a stopped site only by
wiping XNAT (see the warning under `Restoring a trust node`_).

#. **Copy the kit file and the governance document** to a secure store. The kit file holds secrets.

#. **Dump the XNAT database.** This is the dump the upgrade takes, run on its own:

   .. code-block:: shell

      make -C trust/xnat xnat-backup KIT=<CODE> HUB=prod

   It writes ``$XNAT_DATA_DIR/backups/xnat-db-<timestamp>.sql.gz`` and keeps it only if the dump is complete. Copy it
   off the host: the first-install commands delete the whole ``XNAT_DATA_DIR``, dumps included. The dump holds XNAT's
   password hashes and token secrets, so it and ``backups/`` are readable only by the user that wrote them (the kit's
   ``FLIP_UID``, or XNAT's own uid when the kit sets none): copy it as that user or as root.

#. **Copy the XNAT archive** (``$XNAT_DATA_DIR/xnat-data/archive/``) with your backup tooling, at the same time as the
   dump. A database restored without its archive files, or the other way round, points at images that do not exist.

#. **Copy the cohort snapshot store.** It is small: one record per approved project.

#. **Dump the OMOP database** if your site loaded anything beyond the mock data, with PostgreSQL's ``pg_dump`` against
   ``127.0.0.1:<OMOP_DB_PORT>`` and the ``OMOP_*`` credentials from your kit file.

Instead of steps 2 to 5, you can snapshot the whole data volume (``FLIP_DATA_ROOT``, or ``/opt/flip`` by default)
with your platform's volume or snapshot tooling.

.. note::

   For an AWS EC2 node, FLIP's Terraform takes no snapshots of the instance's disk. Use AWS's own EBS snapshot
   tooling if the trust holds data you need to keep.

Restoring a trust node
======================

*Who: site operator*

FLIP has no restore command for a trust. When you restore one with your own tooling, these points apply:

.. warning::

   **Never run a first-install command on a restored site.** ``make up-onprem-trust``, ``make -C trust up-trust``,
   ``make -C trust restart-trust`` and an EC2 node's ``make -C trust/deploy/terraform/aws/ec2 deploy`` delete the whole
   ``XNAT_DATA_DIR`` (archive, database and dumps). Starting a stopped site with them has the same effect. While it
   holds data they stop before touching anything; ``RESET_XNAT=1`` is the deliberate wipe.

- **The upgrade command touches no data.** It recreates the trust containers on their existing directories (see
  :ref:`admin-upgrading-sites`). It does not start a stopped XNAT stack, though: its XNAT step dumps the running XNAT
  database first and stops if there is none. FLIP has no command that starts a stopped XNAT stack without wiping it.
- **XNAT database.** The rollback note in :ref:`upgrade-rolling-back` restores a dump into a fresh ``xnat-db-data``
  directory with the stack stopped. Restore the archive from the same point in time.
- **Directory owners.** The containers need their directories owned as they expect: XNAT's tree by ``1001:1001``,
  Orthanc's by ``999``, the cohort snapshot store by ``1000:1000``. The upgrade fixes the snapshot store's owner
  itself, and checks XNAT's and prints the ``chown`` to run.
- **Lost cohort snapshot store.** Ask the FLIP admin to re-freeze the site's projects with
  ``POST /api/projects/{project_id}/cohort-snapshots?include_frozen=true``. Sites that still hold their cohort keep it;
  yours freezes afresh from its live database. Until then your site refuses the project's training and imaging pulls.
- **Lost OMOP core vocabulary.** Load it again from your own export: :ref:`onprem-core-vocabulary`.
- **Lost kit file.** The hub cannot show a trust's keys again, so the trust is issued new ones, from **Trust settings**
  on **My Trust** in the FLIP UI or by the admin from the command line: "Later — issue new keys" on :doc:`/deploy-flip/onboarding-a-trust`.
  The trust-local passwords were only ever in the kit file; the databases on the host still expect them.

.. warning::

   **Do not delete a trust on the hub and register it again to give it new credentials**
   (``make -C deploy/aws delete-trust NAME=<trust-name> HUB=<env>``). Deleting a
   trust also deletes its records on the hub: its task queue, project and model links, FL job participation, metrics
   and logs, cohort results, cohort snapshot and imaging status, and user roles scoped to it. It also retires the
   trust's FL slot for good, so the hub needs a free one for the new registration.

************************
Trust node on Kubernetes
************************

*Who: site operator*

What holds state
================

The Helm chart keeps each store on a PersistentVolumeClaim. Whether it survives
``make -C trust/deploy/helm undeploy`` (``helm uninstall``) depends on how the chart creates it.

.. list-table::
   :header-rows: 1
   :widths: 25 45 30

   * - Volume
     - What is in it
     - After ``undeploy``
   * - ``omop-db`` (StatefulSet)
     - The OMOP database.
     - Kept.
   * - ``xnat-db`` (StatefulSet)
     - The XNAT database.
     - Kept.
   * - ``loki`` (StatefulSet)
     - Logs.
     - Kept.
   * - ``<release>-orthanc``
     - The mock PACS store.
     - **Deleted.**
   * - ``<release>-xnat-web``
     - The XNAT archive and working folders.
     - **Deleted.**
   * - ``<release>-cohort-snapshots``
     - The frozen cohort of each approved project.
     - **Deleted.**
   * - ``<release>-shared-images``
     - The images cache.
     - **Deleted.**
   * - ``<release>-grafana``
     - Grafana state.
     - **Deleted.**

Outside the cluster's volumes, the FL kit stays on the node where ``stage-kit`` put it (``flClient.kitHostPath``) or,
with ``flClient.kit.source=secret`` (the default on AKS), in a Kubernetes Secret created by ``kit-secret``. The kit
file stays on your workstation; the chart's Secret is generated from it. On a trust with automatic upgrades the
trust Secret (``<release>-flip-trust-secrets``: every password of the node and its hub API key) stays too, because
FLIP applies it outside the release. Both Secrets survive an undeploy.

.. warning::

   **Undeploying deletes the PACS store, the XNAT archive and the cohort snapshots.** A later ``deploy`` comes back
   with the OMOP and XNAT databases but an empty archive, and XNAT then points at images that no longer exist.
   Snapshot those volumes first if the data matters.

Recommended backups
===================

FLIP provides none. Use your cluster's volume snapshot or backup tooling for the PersistentVolumes, and keep the kit
file in a secure store as for Compose.

Restoring a Kubernetes node
===========================

- **Restore the XNAT database and archive volumes from the same point in time.**
- **A restored** ``xnat-db`` **keeps its old superuser password.** The ``xnat`` application role's password is
  re-applied at every pod start, but the ``postgres`` superuser's is set only when the database is first created. See
  the :gh:`Helm chart README <trust/deploy/helm/README.md>` for rotating it by hand.
- **Mock-data seeding runs on every upgrade** while ``trustData.seed.enabled`` is on, and loads the mock projects
  into a store that has no imaging data yet. If your stores hold real data, turn seeding off by setting
  ``TRUST_DATA_SEED=false`` in the kit file.

***********************
Local development stack
***********************

Nothing in the development stack is backed up. What each clean-up command removes:

.. list-table::
   :header-rows: 1
   :widths: 34 22 22 22

   * - State
     - ``make down``
     - ``make clean``
     - ``make clean-object-store``
   * - Hub database (``flip-db``)
     - **Lost**
     - **Lost**
     - Kept
   * - Object store (``./object-store/``)
     - Kept
     - Kept
     - **Deleted**
   * - Trust OMOP and Orthanc directories
     - Kept
     - Kept
     - Kept
   * - Kit files (``trust/.env.<CODE>.development``)
     - Kept
     - Kept
     - Kept

All three run from the repo root. Things to know:

- **The hub database lives inside its container.** ``flip-db`` has no named volume, so removing the container
  (``make down`` does) loses it; the next ``make up`` starts an empty hub database and registers the trusts again.
- **Every** ``make up`` **resets XNAT.** It deletes each trust's XNAT data directory and starts it empty.
- ``make clean`` also removes locally built images and runs ``docker system prune -f``, which removes every stopped
  container, unused network and dangling image on the host, FLIP's or not, and leaves volumes alone. It asks you to
  type ``yes`` first; ``YES=1`` skips the question. ``make -C trust/xnat clean`` stops every XNAT stack, then prunes
  the host the same way; it removes no built image.
- **Keycloak** keeps nothing: it re-imports ``deploy/keycloak/flip-realm.json`` at every start.

.. seealso::

   - Upgrading a site, and the first-install commands to avoid: :doc:`admin-upgrading-sites`
   - Deploying the hub on AWS: :doc:`/deploy-flip/deploy-central-hub-aws-lza`
   - Onboarding a site: :doc:`/deploy-flip/onboarding-a-trust`
