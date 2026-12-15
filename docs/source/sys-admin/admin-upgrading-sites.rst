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

.. _admin-upgrading-sites:

##################
Upgrading a site
##################

A FLIP release is a git tag ``vX.Y.Z`` on ``main``. Every published image (the APIs, the FL server and client, omop-db,
Orthanc and the XNAT images) is built at that commit and tagged ``:vX.Y.Z``, so one tag names the whole platform. A
site pins that tag in its kit and moves between releases with one command.

Two rules apply throughout:

- **A site runs the release its hub runs.** The hub and its sites must agree on the FL framework version (a FLARE
  2.9 client cannot join a 2.8 server), the payload encryption and the task contract. The upgrade therefore defaults
  to the release the hub reports, and stops if the hub cannot say. It tells you when a newer release exists, but
  offers it only once the hub runs it.
- **The site operator triggers the upgrade.** Nothing on the hub pushes an upgrade. The release notes' *Site upgrade*
  section is the prompt; you run the command on your own host when you are ready. A Kubernetes Trust whose Trust Admin has
  switched on automatic upgrades runs it for the operator instead: see :ref:`admin-trust-auto-upgrade`.

.. warning::

   **Never use the first-install commands to move a live site.** ``make up-onprem-trust``, ``make -C trust
   up-trust``, ``restart-trust`` and an EC2 node's ``make -C trust/deploy/terraform/aws/ec2 deploy`` **wipe
   the XNAT archive**. On a site whose XNAT holds data they stop before touching anything; ``RESET_XNAT=1`` is the
   deliberate wipe. Use only the upgrade commands below.

.. list-table:: Upgrade command per deployment shape
   :header-rows: 1
   :widths: 20 15 65

   * - Shape
     - Who runs it
     - Command (from a FLIP checkout at the release tag)
   * - On-premises (Docker Compose)
     - Site operator
     - ``make upgrade-onprem-trust KIT=<CODE>``
   * - Kubernetes (Helm)
     - Site operator
     - ``make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env>``
   * - AWS EC2 node
     - Whoever deployed it
     - ``make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env>``
   * - Central Hub
     - FLIP admin
     - ``make -C deploy/aws deploy-centralhub HUB=prod TAG=vX.Y.Z`` (see :ref:`upgrade-hub`)

.. contents::
   :local:
   :depth: 1

**********************
The operator's runbook
**********************

This is the procedure for an on-premises (Docker Compose) site, the common case. The Kubernetes and EC2 variants
follow it.

Step 1 — Read the release
=========================

*Who: site operator*

Every GitHub Release has a *Site upgrade* section. It says:

- whether the upgrade is required;
- the order: hub first, sites first, or both in one maintenance window;
- whether you need a **refreshed kit**, because a hub-shared value changed (for example a rotated encryption key, a
  new FL kit date or a new hub URL).

If the hub goes first, wait for the FLIP admin to confirm the hub is on the release.

A site running NVFLARE job pods on Kubernetes (``flClient.nvflare.jobPods.enabled``) upgrades **before the hub** to
the release that runs each job in its project's NVFLARE study (FLIP#1678). Such a hub submits every NVFLARE job in
its project's study, and a job-pod site on an older release has no job image for that study, so the job does not
start there. Every other site is unaffected: a site that runs jobs inside the FL client ignores the study.

The site builds each project's study entry itself, when the project's job starts, so there is nothing to run after
the upgrade or after an approval.

Step 2 — Replace the Hub-shared block (refreshed kit only)
==========================================================

*Who: site operator*

If you were sent a refreshed kit, open the new ``.env.<CODE>.prod`` and copy **only** the block between
``# ── Hub-shared (managed …)`` and ``# ── Kit credentials (managed)`` into your own kit file. Keep your Host-local
profile (ports, data directories, ``FL_KIT_DIR``) and your Trust-local credentials. Do not copy the whole file over
yours.

You can also fetch the refreshed kit yourself. **Trust settings** on the trust's My Trust page
shows *Update available* (and a dot on the gear that opens it); its Trust Admin clicks **Download kit**, and on the
trust host, with no FL job running:

.. code-block:: shell

   make -C trust install-kit FILE=<path to the downloaded file>
   make -C trust down-fl-clients-kit KIT=<CODE> HUB=prod   # so the FL client remounts the new FL files

``install-kit`` asks for the file's passphrase, then replaces the Hub-shared block and the FL files and keeps the rest
of your kit file. It leaves ``DOCKER_TAG`` and ``DOCKER_FL_TAG`` alone: the upgrade command in step 4 sets them,
and recreates the containers on the new values.

On a Kubernetes cluster the one command is ``make -C trust/deploy/helm install-kit FILE=<path to the downloaded file>
KIT=<CODE> HUB=prod KUBE_CONTEXT=<kube-context>`` (``KIT_SOURCE=secret`` where the kit is in a Secret), then
``make -C trust/deploy/helm restart-fl-clients KUBE_CONTEXT=<kube-context>`` so the FL client reads the new FL files;
step 4's upgrade applies the rest.

.. important::

   **Put any agreed PACS retrieval window in the kit before you upgrade.** The upgrade sets XNAT's PACS availability
   schedule from the kit (``PACS_AVAILABILITY_*``, ``PACS_THREADS``, ``PACS_UTILIZATION_PERCENT``) and overwrites
   any window set in XNAT's DQR admin page. A window that crosses midnight (``19:00``–``07:00``) is refused: use
   ``19:00``–``24:00`` plus ``00:00``–``07:00``, or whole days.

.. important::

   **A site whose firewall passes container traffic only from named ranges** sets ``TRUST_NETWORK_SUBNET`` in the
   kit (for example ``172.31.0.0/16``) and has the firewall allow that range, before upgrading to the first release
   that runs the trust on a bridge network (FLIP#2356). That upgrade recreates the trust's network, and without the
   setting Docker picks the range itself, usually one from its default pool.

Step 3 — Move your FLIP checkout to the release
===============================================

*Who: site operator*

The compose files, Makefiles, XNAT's compose files and the upgrade command itself come from your git checkout, not from the
images. The checkout must be at the same tag as the images you are about to run.

.. code-block:: shell

   cd <your FLIP checkout>
   git fetch --tags origin
   git checkout vX.Y.Z    # the release named in the Site upgrade section

Your kit file, the FL kit and the data directories are untracked, so checking out a tag never touches them. The
upgrade refuses a release from a checkout at any other tag (exit code 6).

.. note::

   **Kits with the old file names.** Older kits were named ``.env.<slot>.production``, ``.env.<slot>.lza-prod`` or a
   bare ``.env.<slot>``, and the commands took ``PROD=`` where they now take ``HUB=``.

   - Run ``unset PROD`` first if your shell still exports it (a ``sudo -E`` prefix passes it through too). Any
     ``PROD`` now stops make.
   - An old-named kit keeps working for one release. The commands find it and print the exact rename.
   - Rename it to ``trust/.env.<slot>.prod`` before the next release, but only once you will not roll back past this
     one. Earlier releases know only the old names.
   - Move it (``mv``), never copy it. Two names for one kit stop make.
   - The running stack needs nothing, because the commands recognise it as this trust under either name. Never move the
     trust to another slot because of the rename.

.. note::

   **Upgrading from v0.7.0 or earlier.** The ``upgrade-onprem-trust`` command does not exist in those checkouts; it
   arrives with the checkout in this step. A hub on v0.7.0 or earlier does not report its release either, so until
   the hub has moved past it, pass ``TAG=vX.Y.Z`` explicitly.

Step 4 — Run the upgrade
========================

*Who: site operator*

From the checkout, as a user with Docker socket access (``sudo -E make …`` on a host provisioned by the on-prem
playbook; see :ref:`onprem-operator-access`):

.. code-block:: shell

   make upgrade-onprem-trust KIT=<CODE>                # e.g. KIT=GSTT; targets the hub's release
   make upgrade-onprem-trust KIT=<CODE> TAG=vX.Y.Z     # or pin the release explicitly
   make check-onprem-trust KIT=<CODE>                  # the upgrade ends with this check; re-run it at any time

.. list-table:: Options
   :header-rows: 1
   :widths: 30 70

   * - Option
     - Effect
   * - ``KIT=<CODE>``
     - Required. The name in your kit file, ``trust/.env.<KIT>.prod``: the trust's code, or its FL slot (for
       example ``Trust_2``) for a kit packaged before FLIP#1419.
   * - ``TAG=vX.Y.Z``
     - The release to move to. Default: the release the hub reports.
   * - ``HUB=<env>``
     - Which hub the site joins, and so which kit file to use. Default ``prod``: ``trust/.env.<KIT>.prod``. ``stag``
       joins the staging hub.
   * - ``FORCE=1``
     - Allow a move to an older release (including a release's own release candidates).
   * - ``YES=1``
     - Skip the prompts, for a scripted run.
   * - ``FL_TAG=<tag>``
     - Pin the FL client apart from the rest (``sha-`` targets only). On NVFLARE, never to a build older than your
       checkout's compose files (see the note below).
   * - ``ALLOW_CHECKOUT_DRIFT=1``
     - Skip the checkout-at-tag check. Only for testing a branch that is not a release.
   * - ``SKIP_GPU_CHECK=1``
     - Upgrade even though this host's ``nvidia-smi`` fails (see *Check the GPU driver* below). The new FL client will
       likely not start: reboot instead when you can.

**What the upgrade does**, in order. Every check runs before anything changes; if one fails, nothing was changed.

#. **Readiness checklist**, the same gate as the first install. Its *Hub-shared block current* row compares your
   kit's encryption key with the hub's and warns when the kit pins a release behind the hub. A just-refreshed kit
   passes with a warning that trust-api still runs the old key; the upgrade recreates it.
#. **Check the GPU driver**, for a kit with ``NUM_AVAILABLE_GPUS`` above 0 on the host Docker runs on (a local
   socket or loopback address): ``nvidia-smi`` must answer. After an NVIDIA update without a reboot it fails with
   ``Driver/library version mismatch``, and no new GPU container can start, so the upgrade stops and names the reboot
   to do. ``SKIP_GPU_CHECK=1`` skips the check. An EC2 node upgraded from its Terraform root is not checked: reboot it
   after an NVIDIA update.
#. **Pick the target**: ``TAG=``, else the hub's reported version, and print ``site <current> → target <release>``.
   A hub deployed by CI reports a ``sha-`` build; from a checkout at that commit's release tag, the release tag is
   targeted instead (same code).
#. **Look for a newer release** on GitHub. If the hub already runs it, you choose to continue or to stop (exit code 4)
   and check it out first. Otherwise it is only a warning: a site cannot run ahead of its hub.
#. **Check the checkout** is at the target release (not checked for a ``sha-`` target).
#. **Check the registry** for every image the site pulls (trust APIs, Orthanc, omop-db, XNAT, FL client) at the target
   tag, or at the kit's own ``OMOP_DB_TAG`` / ``ORTHANC_TAG`` / ``XNAT_TAG`` pin.
#. **Confirm**, then write the tag into the kit's ``DOCKER_TAG`` and ``DOCKER_FL_TAG``, so the kit records what is
   installed.
#. **Create XNAT's prearchive folder** (``$XNAT_DATA_DIR/xnat-data/prearchive/``) as xnat-web's uid if the site
   lacks it. Older releases kept XNAT's prearchive inside the container, so sessions waiting there when you first
   upgrade from one of them are lost.
#. **Pull** the new images.
#. **Back up XNAT** while it runs:

   - dump ``xnat-db`` with ``pg_dumpall`` into ``$XNAT_DATA_DIR/backups/``, written as xnat-web's uid. Without a complete
     dump the upgrade stops before touching XNAT. An upgrade before this release made ``backups/`` as root; the first
     upgrade after it stops there and prints the one-time ``chown`` to run as root;
   - when the release moves ``xnat-db`` to a newer PostgreSQL major (12 to 16 with FLIP#1812), stop ``xnat-web`` and
     dump the ``xnat`` database beside the running cluster. The new ``xnat-db`` restores it into a fresh cluster on its
     first start, before XNAT can connect, and leaves the old cluster where it was.
#. **Move the trust to its current layout**, on a node installed before FLIP#2356. Such a node runs XNAT as a Docker
   Swarm stack on a swarm overlay network, and after a Docker restart (a reboot, an unattended containerd update) its
   containers could fail to come back. Its names also carry the FL kit slot (``trust<N>``, ``xnat<N>``,
   ``deploy_trust-network-<N>``); they become ``flip-trust``, ``flip-xnat`` and ``flip-trust-network``. The upgrade
   removes the XNAT stack and the trust's containers, replaces the overlay with a bridge network (on the kit's
   ``TRUST_NETWORK_SUBNET`` when set), copies the Loki and Grafana volumes to the new names (the old ones stay until you
   remove them), and both come back below on Docker Compose. OMOP, Orthanc and XNAT data are not touched. A container outside the trust still attached to the overlay
   stops the upgrade before anything is stopped, named: disconnect it (``docker network disconnect``) and run the
   upgrade again. If the step fails after stopping XNAT, run the same upgrade again with ``XNAT_PREPARED=1``: XNAT was
   backed up just before, and with XNAT down the backup cannot run again. On a node already on a bridge this step does
   nothing.
#. **Recreate** only the containers whose image or configuration changed. OMOP, Orthanc and XNAT data stay on their
   bind mounts.
#. **Re-apply the OMOP read-only role's grants** in the running ``omop-db``, from the script its new image ships. The
   database is kept, and its entrypoint provisions that role only when the database is first created, so this is how
   an existing site receives a change to what the role may do. It changes no data and not the role's password. If it
   fails, the upgrade continues and prints the command to run it again: ``make -C trust omop-db-roles KIT=<CODE>
   HUB=prod``.
#. **Upgrade XNAT in place**:

   - recreate XNAT's services (Compose project ``flip-xnat``) on the new images (XNAT migrates its own schema on boot);
   - re-apply XNAT's configuration: DICOM receiver, DQR lockdown, PACS registration, PACS availability schedule (from
     the kit, see step 2), Container Service backend and the dcm2niix command.
#. **Check the node** (``make check-onprem-trust``). On a site with the sample data loaded it sends one sample study
   to XNAT, so every upgrade leaves one more session in XNAT's prearchive; a site with ``TRUST_DATA_SEED=false``
   sends nothing.

The upgrade never re-seeds data and never resets XNAT.

.. note::

   **XNAT data accounts (FLIP#2011).** From the release that carries them, downloads and uploads for the FL client no
   longer run as XNAT's site administrator. Each FLIP project has an XNAT account of its own
   (``flip_data_<project id>``) that can read and upload within that project and nothing else. imaging-api creates
   these accounts itself when it starts after the upgrade, on every kind of trust, so there is nothing to add to the
   kit and no step to run. To check, read imaging-api's ``/health`` on the trust: ``xnat_data_account`` reads
   ``ready`` once every project has its account. ``unavailable`` means XNAT refused a step; imaging-api tries again
   every minute and its log names the step, and the hub shows imaging-api as *degraded* meanwhile.

.. note::

   **After a PostgreSQL major upgrade** the old XNAT database stays on disk, so going back to the previous release
   (pin ``XNAT_TAG`` to it) still finds it. A pin to a release before web-proxy (FLIP#2549) asks for a
   ``web-proxy`` image that was never published: on Compose the XNAT stack does not start, so roll back the whole
   checkout instead ("Rolling back to a release before web-proxy"); on Kubernetes web-proxy alone waits to pull,
   and XNAT runs without its web pages until the pin is removed. Once XNAT is confirmed on the new release, remove it:

   .. code-block:: shell

      make -C trust/xnat xnat-db-remove-old-cluster KIT=<CODE> HUB=<env>          # shows what would go
      make -C trust/xnat xnat-db-remove-old-cluster KIT=<CODE> HUB=<env> YES=1    # deletes it

   An upgrade after a rollback keeps the newer database the site rolled back from as ``pg16.replaced-<timestamp>/``,
   until the command above removes it.

.. important::

   **Only the upgrade commands can move** ``xnat-db`` **across a PostgreSQL major.** ``xnat-db`` refuses to start
   beside an older database it has no dump of, rather than starting XNAT empty. That happens when the new image is
   deployed by anything other than ``make upgrade-onprem-trust`` or ``make -C trust upgrade-trust``. To recover, pin
   ``XNAT_TAG`` back to the previous release, then upgrade with one of those commands. Resume an upgrade that failed or
   was interrupted the same way, never with a plain deploy.

.. note::

   **Release tags versus** ``sha-`` **tags.** A release tag is built for every image. A ``sha-`` tag only exists for
   the images that commit changed, so ``TAG=sha-…`` is refused when any image was never built at it. To move to a
   ``sha-`` tag anyway, hold the missing images at their own build: ``FL_TAG=sha-…`` for the FL client, and
   ``OMOP_DB_TAG`` / ``ORTHANC_TAG`` in the kit for those data services. ``XNAT_TAG`` pins all three XNAT images
   together, whose builds no longer share ``sha-`` tags. Set it to a release tag (or ``stag``/``prod``) published
   for all three images. Never pin XNAT ahead of the trust APIs: from the release that ships DQR 3.1.0, xnat-web
   needs imaging-api from the same release or later (see the Kubernetes note on ``xnat.image.pin`` below).

   Never hold the NVFLARE FL client behind the compose files or chart either. From FLIP#1570 on they mount the
   client's kit read-only and render it in a one-shot ``fl-client-init`` step that runs the fl-client image's init
   script, and from FLIP#2140 on they call it and the entrypoint at ``/opt/flip/``. So ``FL_TAG`` (or
   ``flClient.image.pin``) must name an fl-client image from the same release as the compose files or chart, or later.
   An older one stops the FL client: ``fl-client-init`` finds no script, and an older client entrypoint cannot write
   its read-only kit.

.. list-table:: Exit codes
   :header-rows: 1
   :widths: 10 50 40

   * - Code
     - Meaning
     - What to do
   * - 0
     - Upgrade completed.
     - Verify (step 5).
   * - 1
     - The readiness checklist failed, or the GPU driver check did.
     - Fix the rows marked as failing, or what the GPU check prints, and re-run.
   * - 2
     - No usable target: the hub did not report a release, the kit has no hub URL, or ``FL_TAG`` is not an image tag.
     - Pass ``TAG=vX.Y.Z`` from the release page.
   * - 3
     - The target is older than the installed release.
     - Re-run with ``FORCE=1`` if the downgrade is intended (see :ref:`upgrade-rolling-back`).
   * - 4
     - Not confirmed: you declined the prompt, or chose to stop for a newer release.
     - Check out the release you want and re-run.
   * - 5
     - An image is not published at the target tag, or the registry could not be asked.
     - Pick a tag built for every image, or pin the odd image; for a registry fault check ``docker login`` and the
       network.
   * - 6
     - The checkout is not at the target tag, or git could not read the checkout.
     - Check out the tag (step 3), or apply the printed ``safe.directory`` fix.

Exit codes 2 to 6 all mean **nothing was changed**.

Because the upgrade runs through ``make``, a failing run shows make's own exit status, 2, in your shell. Read the
upgrade's code from make's first ``*** … Error <code>`` line.

Step 5 — Verify
===============

*Who: site operator*

On your host, once the upgrade has finished:

.. code-block:: shell

   curl -s http://127.0.0.1:${TRUST_API_PORT:-8020}/health

A healthy reply looks like
``{"status":"ok","version":"vX.Y.Z","hub_version":"vX.Y.Z","hub_key_match":true,"hub_key_fingerprint":"…","dead_tasks":[]}``.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Field
     - Meaning
   * - ``version``
     - The build the trust-api container runs.
   * - ``hub_version``
     - The release the hub reports.
   * - ``hub_key_match``
     - ``true`` when trust-api's encryption key matches the hub's.

The hub fields are ``null`` until the next accepted heartbeat (a few seconds), and again whenever the hub rejects one.
Run ``make onboard-onprem-trust KIT=<CODE>`` to see every checklist row again.

On the hub, the FLIP admin sees the same versions in *Connection Status → trust drawer*. Any container still on another
build shows an amber ``≠ hub`` pill.

Kubernetes
==========

*Who: site operator.* Check out the release tag first (step 3); the chart templates come from the checkout and the
command refuses a release from any other checkout.

.. code-block:: shell

   make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> [TAG=vX.Y.Z] [KUBE_CONTEXT=<ctx>]

Every FLIP-built image follows one chart value, ``global.image.tag`` (the observability images and ``xnat-dcm2niix``
keep their upstream versions). The command pins the target in your kit as on Compose, regenerates the Helm override
and Secret from the kit, and runs ``helm upgrade``. PersistentVolumeClaims survive, the vocabulary load is skipped on
populated data, and the API deployments roll onto the new images.

``KUBE_CONTEXT`` defaults to kubectl's current context; name it on a workstation with several clusters.

**PostgreSQL major upgrades** (for example 12 to 16 with FLIP#1812). When a release moves ``xnat-db`` to a newer
PostgreSQL major, the chart's own pre-upgrade hook:

#. scales ``xnat-web`` to zero and dumps the ``xnat`` database onto the ``xnat-db`` volume;
#. lets ``helm upgrade`` start the new ``xnat-db``. It restores the dump into a fresh cluster before XNAT can
   connect, and ``xnat-web`` comes back with the upgrade.

The old cluster stays on the volume for a rollback until
``make -C trust/deploy/helm xnat-db-remove-old-cluster [YES=1]`` removes it.

Because the dump is a chart hook, every Helm path takes it — ``upgrade-trust-k8s``, a plain ``helm upgrade`` of the
published chart, and automatic upgrades (:ref:`admin-trust-auto-upgrade`). If it fails, ``xnat-web`` is started again
on the old server and the upgrade stops, leaving the site on the release it was on. After a rollback the old cluster
has run again since the dump was taken, so ``xnat-db`` refuses that dump; the next upgrade dumps it again and moves
the newer, now stale, cluster aside. Under Helm 4, an upgrade to v0.17.0 can then stop on a conflict over
``xnat-web``'s replicas: :ref:`ts-k8s-xnat-web-replicas-conflict`.

Helm must be told to wait longer than the hook can take, or it gives up on a dump that is still running and leaves
``xnat-web`` at zero behind a failed upgrade. ``make`` targets are covered: ``HELM_TIMEOUT`` defaults to 45m and
``preflight`` refuses a value below the hook's ceiling. A plain ``helm upgrade`` needs ``--timeout`` of 40m or more
(with the default ``xnat.db.migrateDump.timeoutSeconds: 1800``).

If ``xnat-db`` has refused to start:

#. Pin ``xnat.image.pin`` (or the kit's ``XNAT_TAG``) to the previous release and redeploy.
#. Delete the ``xnat-db`` pod. Kubernetes does not replace a crash-looping StatefulSet pod on its own.
#. When it is up on the old release, remove the pin and run ``upgrade-trust-k8s``.

.. warning::

   Unlike Compose, the chart's mock-data seed also runs on upgrade. While ``trustData.seed.enabled`` is on, every
   upgrade re-applies the listed mock projects (only those projects' rows are replaced). For a site whose stores
   hold real data only, set ``TRUST_DATA_SEED=false`` in the kit; ``sync-kit`` carries it into the release.

**Databases initialised before the role split.** If your XNAT database volume was created by an older chart, it
holds a single superuser named ``xnat`` and no ``postgres`` role. Releases from ``v0.14.0`` connect as whichever role
the volume has, so the upgrade completes and re-syncs the application role's password. Until the roles are converged,
the application role stays the database superuser (see :ref:`ts-k8s-xnat-db-roles`). The move to PostgreSQL 16
converges them, because the database is restored into a cluster with the current two roles.

**The two XNAT database passwords must differ.** xnat-db's ``guard-xnat-db-passwords.sh`` refuses to start it when these are equal:

- in the kit: ``XNAT_DATASOURCE_PASSWORD`` and ``XNAT_DATASOURCE_ADMIN_PASSWORD``;
- in ``values-secrets.yaml``: ``xnat-datasource-password`` and ``xnat-datasource-admin-password``.

(``xnat-admin-password`` is a different secret, XNAT's web admin password.) If you ever set the two to the same value,
rotate one of them before the upgrade, or the pod stops for that reason instead.

**Per-image pins.** The kit's opt-outs reach the chart as pins that override ``global.image.tag`` for one image
(or all three XNAT images for ``xnat.image.pin``):

.. list-table::
   :header-rows: 1

   * - Kit value
     - Chart value
   * - ``OMOP_DB_TAG``
     - ``omopDb.image.pin``
   * - ``ORTHANC_TAG``
     - ``orthanc.image.pin``
   * - ``XNAT_TAG``
     - ``xnat.image.pin``
   * - ``DOCKER_FL_TAG`` (when it names a release or ``sha-`` tag)
     - ``flClient.image.pin`` (on NVFLARE, an image from FLIP#1570 or later; see the note on release versus
       ``sha-`` tags)

A release tag never needs a pin. They are the only way to move a Kubernetes site to a ``sha-`` tag that some images
were never built at: a StatefulSet rolled onto a tag that does not exist stays down. The three XNAT builds no longer
share ``sha-`` tags, so set ``XNAT_TAG`` (or ``xnat.image.pin``) to a release tag (or ``stag``/``prod``) published for all
three.

.. note::

   ``xnat.image.pin`` also selects the XNAT configure script, which the ``xnat-init`` Job runs from the xnat-web image.
   Older xnat-web images (v0.12.0, for example) carry a Docker-only script, and the Job refuses them by name. Hold
   XNAT back only to an xnat-web image from the release that ships your chart, or later.

   Do not pin XNAT ahead of the trust APIs either. An xnat-web image that carries DQR 3.1.0 needs imaging-api from
   the same release or later: DQR 3.1.0 marks every import ``FAILED`` as its C-MOVE ends, and an older imaging-api
   reports the studies still arriving as failed, so the hub pulls them from the PACS again.

AWS EC2 node
============

*Who: whoever deployed the node*, from their workstation, with the checkout at the release tag. It uses the same SSH
Docker context as ``make deploy`` in ``trust/deploy/terraform/aws/ec2``.

.. code-block:: shell

   make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env> [TAG=vX.Y.Z]

It takes the same options as the on-premises upgrade and never re-seeds data. It ends with the node check, as the
on-premises upgrade does; ``make -C trust/deploy/terraform/aws/ec2 check-node KIT=<CODE> HUB=<env>`` runs it again. ``make deploy`` remains the
first-install command: it seeds an empty OMOP and Orthanc and resets the XNAT archive. On a node whose XNAT holds
data it stops before touching anything; ``RESET_XNAT=1`` is the deliberate wipe.

.. _upgrade-rolling-back:

Rolling back
============

Check out the previous release's tag, then run the upgrade with that tag and ``FORCE=1``:

.. code-block:: shell

   make upgrade-onprem-trust KIT=<CODE> TAG=vX.Y.Z FORCE=1

**Rolling back to a release before web-proxy (FLIP#2549).** Older releases do not know the ``web-proxy`` container
and do not remove it, so it keeps ``XNAT_WEB_PORT`` and ``PACS_UI_PORT`` and the rollback stops when Orthanc cannot
bind its port. Remove it first (``docker ps --filter name=web-proxy`` shows its name), then run the rollback:

.. code-block:: shell

   docker rm -f <xnat-stack>-web-proxy-1

**Rolling back to v0.7.0 or earlier.** Those releases have no ``:vX.Y.Z`` images (the registry check refuses
``TAG=v0.7.0``) and their checkouts have no upgrade command. Stay on your current checkout and use the images built from
that release's commit:

.. list-table::
   :header-rows: 1

   * - Release
     - Image tag
   * - v0.7.0
     - ``sha-23cf331``
   * - v0.6.0
     - ``sha-22d845f``

.. code-block:: shell

   make upgrade-onprem-trust KIT=<CODE> TAG=sha-23cf331

A ``sha-`` tag has no release order, so the command does not see this as a downgrade and needs no ``FORCE=1``: check the
printed ``site <current> → target sha-…`` yourself. The old images then run under the newer checkout's compose files, a
pairing no release was tested in. Use it to get back, not to stay. On NVFLARE the FL client does not start in that
pairing at all: those images predate the read-only client kit (FLIP#1570) that the newer compose files expect.

.. warning::

   **XNAT schema migrations are forward-only.** To roll back across an XNAT version change, stop the stack, restore the
   dump the upgrade took (``$XNAT_DATA_DIR/backups/xnat-db-<stamp>.sql.gz``) into a fresh ``xnat-db-data``
   directory, and redeploy at the old tag.

**On Kubernetes**, check out the previous release's tag (the chart comes from the checkout) and run:

.. code-block:: shell

   make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> TAG=vX.Y.Z FORCE=1

FLIP takes no XNAT database dump on Kubernetes, except before a move to a newer PostgreSQL major version. To be able
to roll back across an XNAT version change, snapshot the volumes with your cluster's tooling before the upgrade
(:ref:`admin-backup-and-restore`), and restore the XNAT database volume before redeploying at the old tag.

****************
The admin's part
****************

Refreshing site kits
====================

*Who: FLIP admin*

Needed when a release changes the Hub-shared block, or a hub deploy changed a shared value under the sites. For
example, a hub Terraform apply writes the encryption key from its inputs; a site on its old kit then fails every task
until it is re-keyed. On the admin workstation:

#. **Reconcile your env file with the deployed hub.** The deployed inputs are the source of truth.

   .. code-block:: shell

      cd deploy/aws
      uv run --no-project --with boto3 python scripts/reconcile_ci_env.py \
          --env prod --compare ../../.env.prod

#. **Refresh every local kit's Hub-shared block** from the reconciled env file.

   .. code-block:: shell

      make sync-trust-kits HUB=prod

#. **Package each site's kit** and send it over the encrypted channel used at onboarding. It packs the FL kit share
   of the kit's ``FL_KIT_SLOT``:

   .. code-block:: shell

      make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=prod

Then mark *Refreshed kit needed: yes* in the release's Site upgrade section, with the keys that changed, so operators
replace the block before upgrading.

A site on a Docker Compose host or a Kubernetes cluster needs none of these three steps. Once the hub runs the new values, the site's Trust
Admin downloads an update kit from Trust settings on My Trust and the operator installs it with ``install-kit``
(step 2 of the operator's part). A kit downloaded from the UI is built from the deployed hub's own settings, not from
your env file.

.. _upgrade-hub:

Upgrading the hub
=================

*Who: FLIP admin*. Enable Deployment Mode, wait until ``GET /fl/quiesce`` reports no FL work in flight, then deploy:

.. code-block:: shell

   make -C deploy/aws deploy-centralhub HUB=prod TAG=vX.Y.Z

.. seealso::

   :gh:`deploy/aws/README.md` and *Cutting a release* in :gh:`docs/developer/releasing.md` for the full hub procedure.

Approved cohorts after an upgrade
=================================

*Who: project approver or FLIP admin*

A site releases row-level data only for a cohort membership **frozen** when the project was approved. A project approved
on an earlier release has no frozen membership, so every site refuses it (training and the imaging pull both stop) until
it is frozen. The project page shows those sites as *not frozen*.

To freeze them:

- **One project:** ``POST /api/projects/{project_id}/cohort-snapshots``.
- **Every approved project** (hub on Docker Compose):

  .. code-block:: shell

     make -C flip-api backfill_cohort_snapshots                       # add EXTRA_ARGS="--dry-run" to preview

Both skip sites whose membership is already frozen. To re-freeze those too (the recovery for a site that lost its
snapshot store), add ``?include_frozen=true`` to the endpoint or ``EXTRA_ARGS="--include-frozen"`` to the backfill. A
site that still holds its membership keeps it unchanged; one that lost it freezes afresh from its live database.

*****************
What can go wrong
*****************

``Could not read the hub's version … Pass the release explicitly: TAG=vX.Y.Z``
   The hub is unreachable from this host, or it is on v0.7.0 or earlier and reports a version number rather than an
   image tag. Pass ``TAG=`` from the release page.

``this kit's AES key differs from the hub's``
   Your Hub-shared block is stale. Ask the admin for a refreshed kit (see `Refreshing site kits`_) and replace the
   block, or download an update kit from Trust settings on My Trust and install it (step 2). Once the kit carries the hub's key, the row becomes a warning that trust-api still runs the old key, and the
   upgrade recreates it.

``Could not ask the registry whether … is published``
   Not a missing image: the registry refused or did not answer. Check ``docker login`` for the registry and this host's
   route to it, then re-run. Nothing was changed. The site images are public, so ``denied`` from ``ghcr.io`` means this
   host presents a stale or expired login: run ``docker logout ghcr.io`` (with ``sudo`` as well, if you upgrade under
   ``sudo``) and re-run.

``XNAT_WEB_PORT (…) and XNAT_PORT (…) must differ``
   A kit written before FLIP#993 sets only ``XNAT_PORT``, which was then the web UI's port and is now the DICOM
   receiver's. Add ``XNAT_WEB_PORT`` to the kit with a free port for the web UI, then re-run. Nothing was changed.

``xnat-web's loopback port for KIT=… is '…'`` or ``XNAT_LOOPBACK_PORT (…) must differ``
   Since FLIP#2524 the XNAT web UI on ``XNAT_WEB_PORT`` is HTTPS, and xnat-web keeps plain HTTP only on the host's
   loopback, at ``XNAT_WEB_PORT`` + 10000 unless the kit sets ``XNAT_LOOPBACK_PORT``. Set ``XNAT_LOOPBACK_PORT`` to a
   free port up to 65535 that differs from the other two, then re-run. Nothing was changed.

XNAT's web UI answers only ``https://`` after the upgrade
   Expected since FLIP#2524: plain ``http://`` to the same port is redirected. With no ``WEB_TLS_CERT_FILE`` in the kit
   the certificate is self-signed, so browsers warn until the trust's CA, ``xnat-data/tls/ca.crt`` under the kit's
   ``XNAT_DATA_DIR``, is installed on clinicians' machines; or set ``WEB_TLS_CERT_FILE`` and ``WEB_TLS_KEY_FILE`` to a
   certificate from your trust's CA and upgrade again. Since FLIP#2549 Orthanc's UI on ``PACS_UI_PORT``, and MONAI
   Label on ``MONAI_LABEL_PORT``, are ``https://`` too, under the same certificate; Orthanc's own plain HTTP is on the
   host's loopback only, at ``PACS_LOOPBACK_PORT``. Orthanc's UI is now bound to ``PACS_UI_BIND_HOST``, loopback
   unless the kit sets it, rather than ``TRUST_BIND_ADDRESS``: a site whose staff open it from the hospital network
   sets ``PACS_UI_BIND_HOST`` to the host's address on that network.

``… is not published for every image this site runs`` naming ``web-proxy:<tag>``
   The kit pins ``XNAT_TAG`` to a release from before FLIP#2549, which has no ``web-proxy`` image. Set ``XNAT_TAG`` to
   the release you are upgrading to, or remove it, then re-run. Nothing was changed. On Kubernetes the same pin,
   ``xnat.image.pin``, leaves the web-proxy pod unable to pull its image: raise or remove it and upgrade again.

``MONAI_LABEL_PUBLIC_URL is http://…, but web-proxy serves MONAI Label over https``
   Since FLIP#2549 ``MONAI_LABEL_PORT`` is web-proxy's HTTPS listener, and the https viewer blocks an http MONAI Label.
   Change the kit's value to the ``https://`` address the message prints, then re-run. Nothing was changed. On
   Kubernetes, ``monailabel.publicUrl`` is refused the same way: set it to web-proxy's address,
   ``https://<node>:<webProxy.listeners.monailabel.service.nodePort>``.

``XNAT_TLS_CERT_FILE is now WEB_TLS_CERT_FILE (FLIP#2549)`` (or ``_KEY_FILE``, ``_HOSTNAMES``)
   The proxy that serves XNAT's web UI now serves Orthanc's and MONAI Label's too, so its kit keys were renamed. Rename
   the key in the kit file the message names, keeping its value, then re-run. Nothing was changed.

``xnat.nginx is now webProxy (FLIP#2549)``, or a ``monailabel`` key "is now" or "is gone"
   On Kubernetes the proxy's values moved to ``webProxy``, and MONAI Label is reached through it rather than on its own
   NodePort. Move the keys in the site's values file as the message says, then upgrade again. A Service of
   ``xnat-web``, ``orthanc`` or ``monailabel`` set to anything but ``ClusterIP`` is refused the same way: expose
   ``webProxy.listeners.<name>`` instead (the chart README, "Opening the trust web UIs").

``orthanc.dicomService.type is … but networkPolicies.allowedIngressCIDRsWithPorts has no entry on port 4242``
   Orthanc's DICOM port, opened to systems outside the cluster that send it studies, must list their addresses: add an
   ``allowedIngressCIDRsWithPorts`` entry on port 4242 (never ``0.0.0.0/0``) and, for a ``NodePort``, set
   ``orthanc.dicomService.nodePort``. Then upgrade again.

``webProxy.listeners.<name>.service.type is … but networkPolicies.enabled is false`` (or ``orthanc.dicomService.type is …``)
   The allowed ranges are enforced only by NetworkPolicies, so the chart will not expose a web page or Orthanc's
   DICOM port without them. Turn ``networkPolicies.enabled`` back on, or set the Service back to ``ClusterIP``
   while they are off. Then upgrade again.

``PACS_LOOPBACK_PORT is '…' (PACS_UI_PORT is '…'), not a port``
   Orthanc's own HTTP is published on loopback at ``PACS_UI_PORT`` + 10000, which must be a port: set
   ``PACS_UI_PORT`` below 55536, or ``PACS_LOOPBACK_PORT`` to a free port, in the kit file. Nothing was changed.

*Data dir paths* fails: ``COHORT_SNAPSHOT_STORAGE_DIR (unset, so /opt/flip/cohort-snapshots/trust-<N>; … is not writable)``
   A site installed before approved cohorts were frozen (FLIP#857) has no ``COHORT_SNAPSHOT_STORAGE_DIR`` in its kit,
   and its default under ``/opt/flip`` needs root to create. Either set it in the kit to a directory you can create,
   beside your other data, or have the host owner run the printed command once, as root. That command names your kit
   and hub (``sudo -E make -C trust prepare-host-dirs KIT=<CODE> HUB=prod``); without them it prepares the
   development paths instead.

*Data dir paths* warns that paths are relative
   The kit keeps OMOP, Orthanc or XNAT data inside the FLIP checkout. That works, and the upgrade leaves the data where
   it is. Moving it to the data disk means moving the data too: plan it as a separate step with the stack stopped,
   never as part of an upgrade.

``git could not say which commit … is at``
   git refused to read the checkout, usually "dubious ownership" because the checkout belongs to another user than the
   one running the upgrade (typically under ``sudo``). Run the printed ``git config --global --add safe.directory``
   command as that user and re-run.

``No running …_xnat-db to back up`` / ``The XNAT database dump failed or is incomplete``
   The upgrade never migrates XNAT without a complete dump. Check it with ``docker compose -p flip-xnat ps`` and re-run.
   Nothing was upgraded. The exception is a re-run after the move to a bridge network stopped partway (it says so):
   XNAT was backed up before it stopped, so add ``XNAT_PREPARED=1`` to the same command.

``XNAT bind-mount sources … are not all owned by 1001:1001``
   Sites installed before XNAT ran as non-root have a root-owned archive that the new image cannot read. Run the
   printed ``chown -R`` once and re-run the upgrade.

``[fl-client-init] cannot write …/local`` after an upgrade
   The kit's ``local/`` directory, or files the old root-running FL client left in it, are owned by root. ``chown``
   them to the kit directory's owner (uid 1000), then re-run the step with ``make -C trust up-fl-clients-kit
   KIT=<CODE> HUB=prod``, which starts ``fl-client-init`` before the clients. A plain restart of the client does not
   re-run it, and the client refuses to start on a missing render. ``fl-client-init`` does every write into the kit;
   the client itself mounts ``local/`` and ``startup/`` read-only (FLIP#1570). On Kubernetes the message is in
   ``kubectl logs <fl-client pod> -c fl-client-init``, and the pod retries the step itself.

.. seealso::

   - Onboarding a site: :doc:`/deploy-flip/onboarding-a-trust`
   - Deployment mode and the FL quiesce gate: :ref:`deployment-mode`
