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

.. _admin-fl-key-switch:

############################################
Switching an FL network to Trust-made keys
############################################

This is the runbook for moving an FL network that was provisioned with centrally made keys to
:ref:`FL enrolment <admin-fl-enrolment>`, where each Trust makes its own key. It is for the FLIP admin who runs the
hub. Each Trust's operator has one step in it, and its timing matters.

.. contents::
   :local:
   :depth: 1

**********************
What kind of change
**********************

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Backend
     - What the switch is
   * - **NVIDIA FLARE**
     - One cut-over per FL network, in a maintenance window. An NVIDIA FLARE server trusts exactly one root
       certificate, so there is **no overlap period**: a client holds either a certificate from the old root or one
       from the new, and the server accepts only the root it was started with. Every Trust on the network moves at
       the same moment.
   * - **Flower**
     - One Trust at a time, no cut-over. The SuperLink keeps a list of public keys, and enrolling a Trust replaces
       that Trust's entry only.

*************
Prerequisites
*************

- The hub and **every** Trust on the network run a release that has FL enrolment. A Trust on an older release cannot
  enrol and would be left behind by the cut-over. Upgrade first: :ref:`admin-upgrading-sites`.
- On NVIDIA FLARE, the hub's signer is deployed and the Central Hub API reaches it (``FL_SIGNER_URL``). Without it
  approvals fail with a 503. On AWS the hub's Terraform creates the root key and the signer.
- On Flower, a hub on a Docker Compose host must let the SuperLink's user (uid 49999) write
  ``/opt/flip/services/net-1/keys``: approving an enrolment adds the Trust's public key there.
- You can reach each Trust's operator by phone, to confirm fingerprints and to agree the window.
- **Rehearse on staging first**, end to end, including the clean-up, with the staging Trusts.

******************************
NVIDIA FLARE, per FL network
******************************

Run the ``make`` commands from the repository root, in a checkout of the release the hub runs. ``<N>`` is the
network's number and ``<env>`` is ``stag`` or ``prod``.

.. warning::

   A Trust's FL client leaves the old network when its node is restarted with ``FL_ENROLMENT=true`` (step 3), and
   cannot join again until the server is switched (step 6). No FL job can use that Trust in between. Keep steps 3
   to 7 inside one agreed window.

#. **Provision the network again, without keys.** Use a new workspace directory, because provisioning deletes the
   network's old one, and that still holds the old root until the clean-up. Provision at least as many slots as the
   network has, so every Trust keeps its slot name.

   .. code-block:: shell

      make -C fl-services/nvflare provision-prod KEYLESS=1 NET_NUMBER=<N> \
        PROD_WORKSPACE_DIR=provision/workspace-prod-keyless

   (``provision-stag`` and ``STAG_WORKSPACE_DIR`` on staging.) The kits it writes hold no key, no certificate and no
   root, and there is no ``state/`` directory.

#. **Issue the hub's own certificates.** The FL server and the hub's FL API each need a key and a certificate from
   the new root. The keys are made in the workspace; the signer returns the certificates.

   .. code-block:: shell

      make -C fl-services/nvflare issue-hub-certs HUB=<env> NET_NUMBER=<N> \
        SIGNER_URL=<signer URL> PROD_WORKSPACE_DIR=provision/workspace-prod-keyless

   It asks for your approver token: your own FLIP sign-in token, as a hub admin. Set it in ``FL_SIGNER_TOKEN`` or
   paste it at the prompt; never put it on the command line. The signer listens inside the hub's network only, so
   run this through a tunnel to it. Then upload the kits under a **new** kit date, leaving the old ones in place:

   .. code-block:: shell

      make -C fl-services/nvflare upload-kits-to-s3 HUB=<env> NET_NUMBER=<N> FLARE_KIT_DATE=<new date> \
        PROD_WORKSPACE_DIR=provision/workspace-prod-keyless DRYRUN=

#. **Each Trust enrols.** The operator sets ``FL_ENROLMENT=true`` in the kit file and applies it
   (``make upgrade-onprem-trust KIT=<CODE> YES=1`` on a Docker Compose host; a re-deploy on Kubernetes). The node
   makes its key and asks the hub to enrol it. ``make -C trust fl-enrolment-status KIT=<CODE>`` (on Kubernetes
   ``make -C trust/deploy/helm fl-enrolment-status``) then shows ``PENDING`` and the fingerprint.

#. **Approve each fingerprint.** For every Trust, confirm the fingerprint with its operator and approve it, as in
   :ref:`admin-fl-enrolment`. The signer issues each certificate from the new root, which does not depend on the
   server having been switched.

#. **Quiesce FL.** Turn deployment mode on and wait until no net is busy: :ref:`deployment-mode`.

#. **Switch the hub.** Point the hub at the new kit date (``FLARE_KIT_DATE``) and set ``FL_ENROLMENT_REQUIRED=true``
   (on AWS the Terraform variable ``fl_enrolment_required``), then deploy. Re-sync the FL server's kit and restart
   the FL server and the hub's FL API, so both start on the new certificates. From now on the hub hands out kits
   without FL keys, each carrying the network's new root certificate.

#. **Restart every Trust's FL client**, then turn deployment mode off.

   .. code-block:: shell

      make -C trust down-fl-clients-kit KIT=<CODE> HUB=<env>
      make -C trust up-fl-clients-kit KIT=<CODE> HUB=<env>

#. **Check every Trust connected.** Look at each Trust's card on the **Connection Status** page (or **My Trust**):
   its FL client must show as connected on this network.

   .. important::

      An NVIDIA FLARE client holding a certificate the server does not accept fails **without logging anything**:
      its log simply stops after start-up. Do not wait for an error. Judge by the connection state on the Trust's
      card, and for a Trust that stays disconnected check its **FL enrolment** shows *Enrolled* and restart its FL
      client.

#. **Delete the old keys**, once every Trust is connected and a test job has run:

   - the old root: ``fl-flare-ca-state/<old kit date>/net-<N>/`` in the kit bucket, with its ``cert.json``;
   - the old kits, which hold every Trust's pre-made key: ``fl-flare-participant-kits/<old kit date>/net-<N>/``;
   - earlier versions of both (the bucket is versioned, so a plain delete leaves them behind);
   - on every workstation that provisioned or packaged kits: the old ``provision/workspace-<env>/net-<N>/`` and any
     kit tarballs under ``deploy/aws/build/trust-kits/``;
   - on each Trust: the old ``client.key`` in its FL kit folder. Installing an update kit replaces the folder with
     the keyless one. On Snowflake, remove the old key from the ``FL_KIT`` stage by hand (``snow stage remove``):
     ``sync-kit`` uploads no key for an enrolling Trust but does not delete one already there.

Until step 9 you can go back: return the hub to the old kit date with ``FL_ENROLMENT_REQUIRED=false``, restart the
FL server and FL API, and have each Trust set ``FL_ENROLMENT=false``. After step 9 the old root is gone.

*****************
Flower, per Trust
*****************

No window is needed, but do it while no job that uses the Trust is running: a key changed during a run is registered
when the run ends.

#. The operator sets ``FL_ENROLMENT=true`` in the kit file and applies it. The node makes its key and asks the hub to
   enrol it; its FL client waits.
#. Confirm the fingerprint and approve it (:ref:`admin-fl-enrolment`). The hub replaces the Trust's public key on
   every FL network, and the FL client connects with the new key.
#. Check the Trust's card shows its FL client connected.

When every Trust has enrolled, set ``FL_ENROLMENT_REQUIRED=true`` on the hub **together with**
``FL_KIT_SLOT_NAMES`` (a JSON list such as ``["Trust_1", "Trust_2"]``): with no private key left to derive the
slot names from, a Flower hub takes its slot pool from that setting, and with it unset no new Trust can be added.
Then delete the pre-made private keys: ``keys/supernode_credentials_<N>`` under
``fl-flower-participant-kits/<kit date>/`` in the kit bucket (and earlier versions), the copies under
``fl-services/flower/provision/creds/`` on workstations, and each Trust's copy in its FL kit folder (on Snowflake,
on its ``FL_KIT`` stage).
