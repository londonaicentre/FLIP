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

.. _ts-trust-node-compose:

##############################
Trust node on Docker Compose
##############################

Problems on a trust node that runs the Docker Compose stack: an on-prem host
(:doc:`../deploy-flip/deploy-flip-node-on-prem`) or a VM node on AWS or Azure.

**Where commands run.** ``make -C …`` commands run from the repo root. ``docker`` commands run on the trust host,
as a user with Docker socket access (``sudo -E`` on a host provisioned by the on-prem playbook; see
:ref:`onprem-operator-access`). An AWS EC2 node is reached with ``ssh flip-<env>-<code>``, which
``make -C trust/deploy/terraform/aws/ec2 ssh-config KIT=<CODE> HUB=<env>`` sets up.

**Kit and environment.** ``make -C trust …`` commands name the trust's kit and hub:

- On an on-prem host the kit file is ``trust/.env.<CODE>.prod``: pass ``KIT=<CODE> HUB=prod``.
- For the AWS-hosted trust, run them on the workstation with ``KIT=<CODE> HUB=<env>``.

Without ``HUB`` they fall back to the development setup.

**Container names.** A trust's containers are named ``flip-trust-<service>-1`` and its XNAT's ``flip-xnat-<service>-1``
(Compose projects ``flip-trust`` and ``flip-xnat``, on the bridge network ``flip-trust-network``). A node not yet
upgraded past FLIP#2356 still uses ``trust<N>``, ``xnat<N>`` and ``deploy_trust-network-<N>``, where ``<N>`` is the FL
kit slot the hub assigned (``FL_KIT_SLOT_NUMBER`` in the kit file). ``docker ps``
lists them.

.. contents:: On this page
   :local:
   :depth: 2

.. warning::

   Several fixes below mention the first-install commands (``make up-onprem-trust``,
   ``make -C trust/deploy/terraform/aws/ec2 deploy``, ``make -C trust/xnat up-xnat``). They **wipe the XNAT
   archive**. On a deployed trust whose XNAT holds data they stop before touching anything; ``RESET_XNAT=1`` is the
   deliberate wipe. Never use them to move a live site to a new release; see
   :ref:`admin-upgrading-sites`.

***********************
Bring-up and deployment
***********************

.. _ts-compose-orthanc-mount:

``invalid spec: :/var/lib/orthanc/db: empty section between colons``
====================================================================

**Cause.** ``docker compose`` was run by hand on the development compose file with ``ORTHANC_STORAGE_DIR`` missing
from the kit file, so the Orthanc data mount has no host path. ``make -C trust up-trust`` does not hit this: it hands
compose the directory it prepared, the kit's value or the default.

**Fix.** Bring the stack up with ``make``, or add the line to the kit file's host-local section.

A deployed trust (``HUB=stag`` or ``prod``) never shows this error. With ``OMOP_DATA_DIR`` or
``ORTHANC_STORAGE_DIR`` unset and no ``FLIP_DATA_ROOT`` it mounts ``/opt/flip/omop/db_data`` and ``/opt/flip/orthanc/orthanc-storage``, the
same two directories for every trust on the host, so the readiness checklist fails the kit until both are set to
paths of the trust's own. A site already running with a line unset keeps its data by setting it to that path:

.. code-block:: text

   OMOP_DATA_DIR=/opt/flip/omop/db_data
   ORTHANC_STORAGE_DIR=/opt/flip/orthanc/orthanc-storage

.. _ts-compose-disk-full:

``no space left on device`` while the AWS-hosted trust pulls images
===================================================================

**Cause.** The trust image set (the FL client with its PyTorch dependencies, XNAT, Orthanc, OMOP and the APIs)
needs more room than a 50 GB root volume, which older nodes were created with. Terraform provisions 100 GB, but
growing an existing volume leaves the partition and filesystem at the old size.

**Fix.** After ``terraform apply`` has grown the volume, resize once on the host and retry the deployment:

.. code-block:: shell

   ssh flip-<env>-<code> 'sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1'
   ssh flip-<env>-<code> 'df -h /'     # should show about 100 GB

.. _ts-compose-images-permission:

imaging-api returns 500 with ``Permission denied`` on ``/app/data/images/net-<N>``
==================================================================================

Training later fails with ``num_samples=0`` (see :ref:`ts-num-samples-zero`).

**Cause.** The host directory behind the images mount is owned by root, usually because Docker created it. Each
FL client mounts only its own ``net-<N>`` folder and writes to it too, so the folder must be writable by both
imaging-api and the FL client:

- **NVIDIA FLARE:** the client runs as the same user as imaging-api, so the owner of the images directory with mode
  ``0755`` is enough.
- **Flower:** the client runs as uid/gid ``49999``, so each ``net-<N>`` folder needs group ``49999`` and mode
  ``0775``.

**Fix.** On an on-prem host, the bring-up checks these folders and stops with a message naming the exact
``chown`` and ``chmod`` to run. On the AWS-hosted trust, where the directories are ``/opt/flip/data/trust-<N>``:

.. code-block:: shell

   # NVIDIA FLARE
   ssh flip-<env>-<code> 'sudo chown -R 1000:1000 /opt/flip/data/trust-<N>'
   # Flower: also open each net folder to the client's group
   ssh flip-<env>-<code> 'sudo chown 1000:49999 /opt/flip/data/trust-<N>/net-{1,2} && \
                          sudo chmod 0775 /opt/flip/data/trust-<N>/net-{1,2}'

.. tip::

   Wherever a non-root container bind-mounts a host path, create that path with the right owner before the
   container starts. A path Docker creates is owned by root.

.. _ts-compose-upgrade-data-dirs:

``upgrade-onprem-trust`` stops at ``Data dir paths: cannot create``
===================================================================

**Symptom.** On a site that is already running, the upgrade stops at its readiness checklist::

   ❌ Data dir paths:  cannot create: OMOP_DATA_DIR (/opt/flip/omop is not writable, and the seed marker is written there); ...
   Status: NOT READY

Nothing has been changed at that point.

**Cause.** A checkout older than v0.16 asks whether you can write the folder that holds each data directory,
where a first install writes a seed marker. On a site that root installed, that folder is root's. From v0.16
the upgrade no longer asks, and releases after FLIP#2111 write no marker at all.

**Fix.** On a checkout older than v0.16, read the checklist once on its own and confirm this is the only failing
row:

.. code-block:: shell

   make onboard-onprem-trust KIT=<CODE>

Then run the upgrade verb itself, which is what ``upgrade-onprem-trust`` calls after the checklist:

.. code-block:: shell

   make -C trust upgrade-trust KIT=<CODE> HUB=<env> TAG=vX.Y.Z

It still refuses a release your checkout is not at, checks the registry for every image, and asks before it
changes anything.

.. _ts-compose-xnat-backup-writable:

The upgrade stops: ``backups is not writable by uid``
=====================================================

**Symptom.** The upgrade prints the new tags, then stops before any container changes::

   ✅ .env.<CODE>.<env>: DOCKER_TAG=vX.Y.Z, DOCKER_FL_TAG=vX.Y.Z
   ❌ <XNAT_DATA_DIR>/backups is not writable by uid 1001:1001, which writes the XNAT backup ...
      chown -R 1001:1001 <XNAT_DATA_DIR>/backups

**Cause.** The upgrade dumps the XNAT database before touching XNAT, as the user XNAT runs as. On a site
installed by an older release the ``backups`` folder belongs to root.

**Fix.** Run the printed ``chown`` as root, then the same upgrade command again.

The kit file already names the new release while the containers still run the old one, so do not start or
restart the stack in between. If the retry has to wait, put ``DOCKER_TAG`` and ``DOCKER_FL_TAG`` in the kit back
to the old release until then.

*****************
Imaging and XNAT
*****************

.. _ts-compose-orthanc-empty:

Every study goes straight to QueueFailed on the AWS-hosted trust
================================================================

imaging-api logs ``POST /xapi/dqr/query/studies`` answered with ``204`` for every accession, and XNAT's
``dqr.log`` shows nothing queued.

**Cause.** The mock Orthanc is empty. The deployment evaluates the Compose files on the workstation that drives
it, so a relative or workstation path in the kit file (such as the template's ``./orthanc/...``) is used as-is on
the EC2. Docker creates that directory empty and Orthanc starts with no studies.

**Fix.**

#. Check where Orthanc's data actually lives:

   .. code-block:: shell

      ssh flip-<env>-<code> 'docker inspect flip-trust-orthanc-1 --format "{{json .Mounts}}"'

#. Set host paths (``/opt/flip/...``) for ``ORTHANC_STORAGE_DIR`` and the other host-local entries in the kit file.
   Check the other containers' mounts the same way.
#. Redeploy the trust, which stops the stack, seeds OMOP and Orthanc on the host and starts it again. This is a
   first-install command: it wipes the XNAT archive (see the warning at the top of this page), and on a node whose
   XNAT holds data it needs ``RESET_XNAT=1`` to do so.

   .. code-block:: shell

      make -C trust/deploy/terraform/aws/ec2 deploy KIT=<CODE> HUB=<env> RESET_XNAT=1

#. Re-trigger the import from the project page.

.. _ts-compose-xnat-setup-page:

Image import fails with HTTP 500 and ``<title>XNAT Setup</title>``
==================================================================

**Cause.** XNAT was configured but its web container is still serving the first-run setup page. It needs a
restart to pick up the saved configuration.

**Fix.** Restart the XNAT web service and wait about 90 seconds for Tomcat to start:

.. code-block:: shell

   docker compose -p flip-xnat restart xnat-web

.. _ts-compose-imaging-api-hung:

Image import tasks fail with ``ReadTimeout`` and imaging-api stops answering
============================================================================

**Cause.** imaging-api is stuck on a call to XNAT, for example while XNAT's container service hangs. Requests
queue behind it.

**Fix.** Restart imaging-api:

.. code-block:: shell

   docker restart flip-trust-imaging-api-1

If it hangs again, check that XNAT itself answers (:ref:`ts-compose-xnat-401`).

.. _ts-compose-xnat-401:

imaging-api gets HTTP 401 from XNAT
===================================

imaging-api's calls to XNAT fail with 401. The XNAT web UI itself still loads.

**Cause.** imaging-api's password for the XNAT service account does not match the one XNAT holds. The usual
reason is a ``#`` or ``$`` in ``XNAT_SERVICE_PASSWORD``: the kit file is also read by ``make``, which treats ``#``
as the start of a comment and ``$`` as a variable. XNAT was configured with the truncated value, while imaging-api
got the whole one.

**Fix.**

#. Check what ``make`` sees. Run from the repo root, replacing ``trust/.env.<CODE>.prod`` with your kit file's
   path if it differs (for example ``trust/.env.<CODE>.<env>`` for the AWS-hosted trust):

   .. code-block:: shell

      printf 'include trust/.env.<CODE>.prod\nall:\n\t@echo "[$(XNAT_SERVICE_PASSWORD)]"\n' | make -f -

   If the output stops at the first ``#``, this is the cause.
#. Choose a password of letters, digits and ``-_=+!@`` only, and set it as ``XNAT_SERVICE_PASSWORD`` in the kit
   file.
#. Give XNAT's service account the same password. Either set it through XNAT's user API as the XNAT admin (the
   same call as in :ref:`ts-k8s-xnat-401`), or, as a last resort, reset XNAT:

   .. code-block:: shell

      make -C trust/xnat up-xnat KIT=<CODE> HUB=prod RESET_XNAT=1

   ``up-xnat`` deletes the XNAT archive and database and configures a new XNAT from the kit; without
   ``RESET_XNAT=1`` it refuses an XNAT that holds data. For the AWS-hosted trust, run it from the workstation against
   the node's Docker context, as ``make -C trust/deploy/terraform/aws/ec2 deploy`` does:

   .. code-block:: shell

      DOCKER_CONTEXT=flip-<env>-<code> make -C trust/xnat up-xnat KIT=<CODE> HUB=<env> RESET_XNAT=1
#. Recreate imaging-api so it reads the new value. A plain ``docker restart`` keeps the old environment. The
   command to recreate one container is in "Changing the log level" on
   :doc:`../components/component-logging-stack`.

.. warning::

   Never change the password with SQL on XNAT's ``xdat_user`` table. XNAT rejects hashes written that way.

.. _ts-compose-dcm2niix:

Images import, but no NIfTI is ever produced
============================================

The configure log says ``does not hold the ContainerManager role``, or creating a project fails with
``XNAT has 0 'dcm2niix-scan' wrappers on the pinned ...``.

**Cause.** XNAT's DICOM-to-NIfTI command (dcm2niix) is not registered, or is registered against an older image
than the one this release pins. The causes are the same as on Kubernetes: :ref:`ts-k8s-dcm2niix-not-registered`
and :ref:`ts-k8s-dcm2niix-stale-image`.

**Fix.** Re-run XNAT's configuration against the live instance. It keeps all data, grants the admin the role and
moves the command to the pinned image in place:

.. code-block:: shell

   make -C trust/xnat xnat-configure KIT=<CODE> HUB=prod XNAT_PROJECT=flip-xnat

Scans archived before the fix still have no NIfTI: convert them as in :ref:`ts-compose-nifti-backlog`.

.. _ts-compose-nifti-backlog:

Some archived scans have no NIfTI
=================================

**Cause.** Conversion runs once, when a scan is archived. Scans archived while the conversion trigger was missing
or broken are never converted afterwards.

**Fix.** List them, then convert one project and follow the conversions. Run this on an idle trust:

.. code-block:: shell

   make -C trust reconvert-nifti KIT=<CODE> HUB=prod                           # report only
   make -C trust reconvert-nifti KIT=<CODE> HUB=prod PROJECT="<id>" LAUNCH=1   # convert and follow

``WAIT=<minutes>``, ``MAX_ATTEMPTS=<n>`` and ``RELAUNCH_UNFINISHED=1`` tune it. What it selects and its exit codes
are explained in :ref:`ts-k8s-nifti-backlog`.

**********
Governance
**********

.. _ts-compose-governance:

data-access-api or the FL client will not start after a governance edit
=======================================================================

**Cause.** The trust's governance document is invalid. Both services refuse to start rather than ignore a rule,
and say why in their logs: the FL client half prints ``[site-privacy] FATAL: <what is wrong, and where>``.

**Fix.** Validate the document, then apply it without touching data:

.. code-block:: shell

   make -C trust check-governance KIT=<CODE> HUB=prod
   make -C trust reload-governance KIT=<CODE> HUB=prod

``reload-governance`` recreates data-access-api (and, on NVIDIA FLARE, the FL clients), so apply it between
training runs. The usual mistakes are listed in :ref:`ts-k8s-governance`.

.. seealso::

   "Trust governance document (per trust)" on :ref:`fl-update-privacy`.
