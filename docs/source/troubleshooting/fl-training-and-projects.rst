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

.. _ts-fl-training-and-projects:

###############################
FL training and projects
###############################

Problems you see in the FLIP UI while a project is approved, its images are imported, or a model trains. Most of
them are fixed at a Trust, so each entry says who acts and links to the trust-side fix.

.. contents:: On this page
   :local:
   :depth: 2

******************************
Projects and the image import
******************************

Each Trust's import progress shows on the project page (:ref:`imaging-status`); start there to see which Trust
is stuck and in which state.

.. _ts-awaiting-creation:

A Trust stays on "Awaiting creation…"
=====================================

*Who: FLIP admin, with the trust operator*

**Cause.** The Trust has not yet created the matching imaging project in its XNAT. It picks up the request the
next time it polls the hub. A request the Trust took but never answered is handed out again after 30 minutes, at
most three times. A creation the Trust **reports as failed is not retried**: the Trust stays on *Awaiting creation*
until a FLIP admin queues the request again (see the note at the end of this entry), once the cause at the Trust is
fixed.

**Fix.**

#. Open :ref:`connection-status`. An **Offline** Trust is not polling: its operator starts with the trust-api
   logs. A **Degraded** Trust names the failing service in its detail drawer.
#. If the Trust is online, its operator checks the XNAT entries for their deployment shape:

   - Compose: :ref:`ts-compose-xnat-setup-page`, :ref:`ts-compose-imaging-api-hung` and
     :ref:`ts-compose-xnat-401`.
   - Kubernetes: :ref:`ts-k8s-xnat-401`.

.. note::

   There is no button to queue the creation again. A FLIP admin does it in the hub database; the SQL is in
   :gh:`deploy/aws/TROUBLESHOOTING.md` (section 3.3).

.. _ts-queuefailed:

Every study shows as QueueFailed right after approval
=====================================================

*Who: trust operator*

**Cause.** The Trust's PACS answered none of the cohort's accession numbers, so nothing was queued. Either the PACS
holds no studies (a mock Orthanc that was never seeded) or the ``accession_id`` values in the Trust's OMOP database
are not the accession numbers the PACS knows.

**Fix.**

- On the AWS-hosted trust, see :ref:`ts-compose-orthanc-empty`.
- On a real PACS, check the accession numbers with the data and PACS teams: :ref:`omop-accession-id` says what the
  column must hold.
- On Kubernetes, also check :ref:`ts-k8s-pacs-not-storable`, which stops every request from being stored.

.. _ts-stuck-processing:

A Trust stays on "Processing" and re-import does nothing
========================================================

*Who: trust operator*

The imaging-api log shows ``No studies to retry import for project ...`` each time the re-import runs.

**Cause.** An earlier pull left request records in XNAT's database. imaging-api counts every study with such a
record as *Processing*, and re-imports only studies counted as *Failed* or *QueueFailed*, so the stale records block
the retry.

**Fix.** Delete the stale records, then trigger the re-import: :ref:`ts-k8s-force-repull`. On Compose, run the same
two ``DELETE`` statements with ``psql`` in the trust's ``xnat-db`` container.

******************
Training
******************

For a run that stalls, check the **Connection Status** page first (:ref:`connection-status`): it shows whether a
Trust's FL client and services are reporting.

.. _ts-num-samples-zero:

Training fails with ``num_samples=0``
=====================================

*Who: trust operator, or the researcher for missing labels*

The model's log shows:

.. code-block:: text

   ValueError: num_samples should be a positive integer value, but got num_samples=0

This looks like a bug in the training code, but it almost never is. The cohort is not empty; the Trust's FL client
found no images to train on. Find which of these applies before changing anything.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - What the Trust's logs show
     - Cause and fix
   * - imaging-api returns 500 with ``Permission denied`` on ``/app/data/images/net-<N>``
     - imaging-api cannot write the images directory: :ref:`ts-compose-images-permission`.
   * - Images imported, but scans have no NIfTI
     - DICOM-to-NIfTI conversion did not run. On Kubernetes see :ref:`ts-k8s-dcm2niix-not-registered`,
       :ref:`ts-k8s-dcm2niix-no-nifti` and :ref:`ts-k8s-dcm2niix-stale-image`; on Compose
       :ref:`ts-compose-dcm2niix`. Scans already archived without NIfTI need :ref:`ts-k8s-nifti-backlog`.
   * - Images and NIfTI present; the app reports ``No image/label pairs found``
     - Labels were never uploaded: see :ref:`enrichment-troubleshooting`.

.. _ts-fl-client-401:

The FL client gets ``401 Client Error: Unauthorized`` from data-access-api or imaging-api
=========================================================================================

*Who: trust operator*

.. code-block:: text

   requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: http://data-access-api:8000//cohort/dataframe

Calls from trust-api work; only the FL client's calls fail.

**Cause.** Every call inside a Trust carries the Trust's internal service key, and data-access-api and imaging-api
refuse a call without a matching one. An FL client image older than the trust APIs does not send the key at all.

**Fix.** Run the same release on every service of the Trust: upgrade the whole site to the release its hub runs,
using the upgrade command for your deployment shape (:ref:`admin-upgrading-sites`).

.. seealso::

   :ref:`trust-internal-service-authentication` for how the key is used.

.. _ts-model-queued:

A model stays on ``Model Queued``
=================================

*Who: researcher, with the FLIP admin*

**Cause.** Each net trains one job at a time, in the order the jobs were queued. The number in brackets is the
model's place in the queue. Two things hold a job back even at position 1:

- **Deployment mode** is on (:ref:`deployment-mode`): no queued job starts until a FLIP admin turns it off.
- **One of its trusts is upgrading itself**, or its last automatic upgrade failed. No job that involves that
  trust starts until the upgrade ends or an operator clears the failure on My Trust
  (:ref:`admin-trust-auto-upgrade`); jobs behind it that do not involve the trust go ahead.

**Fix.** Wait, or ask your FLIP administrator which of these holds the job. You can withdraw your own queued model
with **Abort job** (:ref:`user-training`).

.. _ts-waiting-for-resources:

The activity feed shows "Waiting for resources · this trust cannot provide 1 GPU"
=================================================================================

*Who: researcher, with the trust operator*

**Cause.** On NVIDIA FLARE, the job asked each Trust for more GPUs than that Trust's FL client declares. FLIP never
lowers the request to fit. NVIDIA FLARE retries for about 40 minutes, then marks the model ``ERROR`` and frees the
net.

**Fix.** Lower the job's GPU request, or ask the Trust whether it has the GPUs. See
"GPU requirements and FLARE's scheduler" on :ref:`flip-fl-nets`.

.. _ts-run-never-starts:

The run never starts a round, or the Trust reports ``cannot sync with server Runner``
=====================================================================================

*Who: researcher*

**Cause.** The app downloads something while it runs, typically pretrained weights (``pretrained=True``,
``torch.hub.load(...)``, ``from_pretrained(...)``). The FL server and Trust hosts have no internet route, so the
download hangs. On NVIDIA FLARE the Trust reports ``cannot sync with server Runner``; on Flower the run never starts
a round.

**Fix.** Upload the weights as one of the model's files and load them from beside your code. If the server-side
process dies, the hub's job watchdog sets the model to ``ERROR`` and frees the net.

.. seealso::

   :ref:`model-files`, and the job watchdog on :ref:`flip-fl-nets`.

.. _ts-fl-target-unreachable:

The Trust's FL client logs ``cannot send to 'server': target_unreachable``
==========================================================================

*Who: trust operator*

**Cause.** Usually the FL server restarted, for example during a hub deployment. The NVIDIA FLARE client
reconnects on its own, retrying every 10 seconds.

**Fix.** Wait a minute. If the client never reconnects:

- On an on-prem host, check that the host and network firewalls still allow outbound traffic on the FL port (see
  :ref:`deploy-trust-node-network`).
- On Kubernetes, check the egress policy: :ref:`ts-k8s-fl-port-blocked`.
- A FLIP admin of an AWS-hosted hub can confirm the server sees the client:

  .. code-block:: shell

     aws logs tail /ecs/fl-server-net-1 --since 10m --profile <aws-profile> | grep -E 'Client|Re-activate'

.. _ts-fl-clock-ahead:

On Flower, a Trust never joins and its FL client logs ``waiting for the SuperLink (exit 0)``
============================================================================================

*Who: trust operator*

The FL client's container is running and the Trust is online on **Connection Status**. Its log shows
``SuperNode terminated gracefully`` and then ``supernode: waiting for the SuperLink (exit 0)``.

**Cause.** One cause is the node's clock. Flower signs every request from a Trust with the time, and the hub accepts
it only from 5 seconds ahead of its own clock to 305 seconds behind. It does not tell the Trust why it refused.
NVIDIA FLARE does not compare the node's clock with the server's, so a node whose clock is minutes off runs on it.

**Fix.** Run the node check of a node joined to its hub, which compares the node's clock with the hub's in its *clock
matches hub* row (:ref:`deploy-trust-node-checks`): ``make check-onprem-trust`` on a Compose node, ``make check-node``
on an EC2 node, and on Kubernetes the self-test with ``HUB_CHECK=1``. On a Compose host, ``make onboard-onprem-trust``
also checks the host clock against the hub's ``/health`` ``Date`` header on its *Clock matches hub* row before bring-up.
If the row fails or warns, repair time
synchronisation on the node: ``timedatectl`` shows ``System clock synchronized: yes`` when it works.
