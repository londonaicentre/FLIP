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

.. _admin-fl-enrolment:

############
FL enrolment
############

A Trust's FL client proves who it is to the FL server with a private key. With **FL enrolment** that key is made on
the Trust's own node and never leaves it. The hub receives only the public half, and a FLIP admin accepts it after
checking its fingerprint with the Trust's operator.

Without enrolment, the key is made centrally when the FL network is provisioned and travels to the Trust inside its
kit. Both ways work side by side: a Trust enrols when its kit says ``FL_ENROLMENT=true``, and a hub always accepts
enrolments. Moving a whole network over is a separate procedure: :ref:`admin-fl-key-switch`.

.. admonition:: Who this page is for
   :class: note

   - **Trust operators and Trust Admins**: what your node does, and the one thing you are asked for (the fingerprint).
   - **FLIP admins**: how to approve, reject and revoke, and what the hub holds.

.. contents::
   :local:
   :depth: 1

**********************
How a Trust enrols
**********************

.. list-table::
   :header-rows: 1
   :widths: 6 22 72

   * - Step
     - Who
     - What happens
   * - 1
     - FLIP admin
     - Adds the Trust (**Add Trust** on the **Connection Status** page, or ``make register-trust``). The Trust gets
       an FL slot, ``Trust_<N>``: its name on every FL network.
   * - 2
     - Trust Admin
     - Downloads the kit from **Trust settings** on **My Trust** (or receives it from the FLIP admin on the
       command-line route). See :ref:`onboarding-a-trust`.
   * - 3
     - Trust operator
     - Installs the kit and starts the node. The kit file must say ``FL_ENROLMENT=true``; ``install-kit`` sets it
       when the hub issues kits without FL keys.
   * - 4
     - The node (trust-api)
     - Makes the key pair, keeps the private key in the node's credential store, and sends the public half to the
       hub. The request is now *pending*.
   * - 5
     - Trust operator or Trust Admin
     - Reads the key's **fingerprint** (``SHA256:…``). The operator gets it from the node (`Reading the
       fingerprint`_); the Trust Admin sees it under **FL enrolment** in **Trust settings** on **My Trust**, marked
       *Request pending*.
   * - 6
     - Trust and FLIP admin
     - The Trust reads the fingerprint to the FLIP admin by phone or in person, not through a message that came
       through FLIP.
   * - 7
     - FLIP admin
     - Opens the Trust's **Trust settings**, and under **FL enrolment** clicks **Approve** and types the fingerprint
       that was read out. The page does not show a FLIP admin the pending fingerprint, so it cannot be copied: it
       has to come from the Trust. The hub accepts only the fingerprint of the pending request. **Reject** refuses
       it.
   * - 8
     - The node
     - Collects the result on its next poll and the FL client connects. Until then the FL client waits: it starts
       only once its credential exists.

What approval does depends on the FL backend:

- **Flower**: the hub registers the Trust's public key with every FL network. The key does not expire.
- **NVIDIA FLARE**: the signer (below) issues the Trust a certificate for each FL network, valid for 90 days, which
  the node renews by itself.

An approval covers every FL network or none. If one network cannot be reached, the request stays pending and the
admin approves again. Afterwards the section shows the key as *Enrolled*.

The fingerprint check is the control. Anyone holding a Trust's API key could ask to enrol a key in its name; only
the key whose fingerprint the Trust confirmed is accepted.

A **rejected** request ends there: the node does not ask again with that key. To try again, replace the key (`A
lost key`_).

Reading the fingerprint
=======================

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Node
     - Command
   * - Docker Compose host
     - ``make -C trust fl-enrolment-status KIT=<CODE>`` (add ``HUB=stag`` for the staging hub). The readiness
       checklist, ``make onboard-onprem-trust KIT=<CODE>``, shows the same in its *FL enrolment* row.
   * - Kubernetes
     - ``make -C trust/deploy/helm fl-enrolment-status``

Both print the status (``PENDING``, ``APPROVED`` or ``REJECTED``), the fingerprint and, on NVIDIA FLARE, when the
certificate expires. They read trust-api's ``/health`` (``fl_enrolment``). The trust-api log also carries
``FL enrolment requested, fingerprint SHA256:…`` when the node first asks.

*******
Renewal
*******

*NVIDIA FLARE only.* From 30 days before its certificate expires, the node asks once a day for a new one. It makes
a new key, and signs the request with the current key, so the hub can renew without asking an admin again. The
node switches to the new key and certificate only while no FL job that uses the Trust is running, and the FL client
restarts itself to pick them up.

A renewal the signer does not accept, such as one from a Trust whose certificate has already expired, is treated
as a first enrolment and needs an admin's approval.

**************
A lost key
**************

If the node's credential store is lost (a rebuilt host, a deleted volume or Secret), the node makes a new key at its
next start and asks to enrol it. The fingerprint is new, so the request is pending until a FLIP admin approves it,
exactly as in steps 5 to 7. The Trust's earlier pending requests are dropped.

To replace a key on purpose, stop trust-api, delete the key from the credential store, start trust-api again and
approve the new fingerprint. The node keeps the FL network's root certificate it already holds. On Flower, restart
the FL client afterwards.

********
Revoking
********

A FLIP admin clicks **Revoke** under **FL enrolment** in the Trust's **Trust settings**.

- **Flower**: the key is unregistered from every FL network at once.
- **NVIDIA FLARE**: the hub stops renewing. The certificate already issued stays valid until it expires, at most 90
  days later. NVIDIA FLARE has no revocation list.

Revoking does not stop the node asking. At its next poll it finds no enrolment and asks again with the same key,
which shows as a new pending request. Leave it pending, or reject it, unless you mean to let the Trust back in.

Deleting a Trust revokes its enrolment first.

*****************************
Where the private key lives
*****************************

trust-api writes the credential store and the FL client reads it. Nothing else on the node mounts it.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Node
     - Credential store
   * - Docker Compose host (on-prem, TRE, AWS EC2, Azure VM)
     - The directory ``enrolment`` under the kit's ``FL_KIT_DIR``, owned by trust-api's user and closed to others.
       ``make -C trust prepare-host-dirs`` prepares it with the other directories; the bring-up checks it.
   * - Kubernetes (Helm, AKS, EKS)
     - The Secret ``<release>-flip-trust-fl-enrolment`` in the Trust's namespace (the chart's full name plus
       ``-fl-enrolment``). The chart creates it empty and never overwrites it, and only trust-api may update it.
       With automatic upgrades the deploy creates it outside the release instead
       (``make -C trust/deploy/helm fl-enrolment-secret``, run by ``make deploy``).
   * - Snowflake
     - The encrypted internal stage ``FL_ENROLMENT`` in the Trust's own account. A stage has no file modes: the
       grants decide who reads the key (the services role reads and writes, the FL role reads).

Back it up like any other credential of the node, or accept that a restore means enrolling again.

On NVIDIA FLARE the node also holds each FL network's root certificate, from a kit issued for enrolment or else
from its first approval. It refuses a certificate from a hub that later names a different root.

*******************
What the hub holds
*******************

Public halves only: each request's public key (or certificate signing request), its fingerprint, who approved it and
when, and for NVIDIA FLARE the certificates issued. Every request, approval, rejection, renewal and revocation is in
the Trust's audit log.

On NVIDIA FLARE each FL network has one root key that certificates are signed with. It is a key in AWS KMS that
cannot be exported, and one small service, the **signer** (``fl-signer``), is the only thing allowed to sign with
it: not an account administrator, and not the Central Hub API, which asks the signer instead. The signer checks
the approving admin's sign-in token itself before issuing a Trust's first certificate, and logs every certificate
it issues. A renewal is accepted on the strength of the Trust's current certificate instead. A Flower hub has no
signer.

.. seealso::

   - :ref:`admin-fl-key-switch` to move an existing FL network to keys made on the Trusts.
   - :ref:`onboarding-a-trust` for the rest of onboarding.
