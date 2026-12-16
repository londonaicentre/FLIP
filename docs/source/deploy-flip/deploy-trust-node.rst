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

.. _deploy-trust-node:

###################
Deploy a trust node
###################

A **trust node** is the part of FLIP that runs inside a participating trust. It answers cohort queries from the trust's
clinical records, pulls approved images from the trust's PACS, and trains models on them locally. It polls the Central
Hub for work over HTTPS. **All traffic to the hub is outbound**; no inbound port is opened for it.

Read these pages in this order:

#. :doc:`trust-readiness-checklist`, if your trust is still deciding or preparing. It lists what the data, PACS, network
   and host teams must have ready, in plain language.
#. This page. It covers what every trust node needs, and helps you choose what to run it on.
#. :doc:`onboarding-a-trust`, the steps that add the trust to a hub. It sends you to your platform's install page and
   back.

What runs on the node
=====================

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Part
     - What it does
   * - Trust API (``trust-api``)
     - Polls the hub for work and sends back the results
   * - Data Access API (``data-access-api``)
     - Runs cohort queries on the OMOP database
   * - Imaging API (``imaging-api``)
     - Moves images from XNAT to the FL client
   * - FL client
     - Trains and evaluates models on the trust's data (FL is federated learning)
   * - OMOP database
     - The trust's clinical records, in the OMOP Common Data Model
   * - XNAT
     - The imaging archive. It pulls an approved project's studies from the PACS
   * - Orthanc
     - A stand-in PACS that holds sample images, until you connect your own PACS
   * - Grafana, Loki and Alloy
     - Logs, kept on the node

.. toctree::
   :maxdepth: 1
   :hidden:

   trust-readiness-checklist
   onboarding-a-trust
   deploy-flip-node-kubernetes
   deploy-flip-node-on-prem
   deploy-flip-node-aws-ec2
   deploy-flip-node-aws-eks
   deploy-flip-node-azure
   deploy-flip-node-azure-aks
   deploy-flip-node-in-tre
   deploy-flip-node-snowflake

.. contents:: On this page
   :local:
   :depth: 1

**********
Who's who
**********

Onboarding is split between two people. Neither needs access to the other's machines.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Role
     - Has
     - Does
   * - **FLIP admin**
     - Hub AWS credentials and the hub env file
     - Creates, registers and delivers the trust's kit; opens the FL load balancer to the trust.
   * - **Trust operator**
     - The trust's host or cluster; no AWS access
     - Installs the kit, starts the node, loads the OMOP vocabulary.

The site's Trust Admin can instead download the kit from the FLIP UI, on every platform
(:ref:`onboarding-kit-from-ui`).

.. _deploy-trust-node-order:

The order of the steps
======================

**A trust is registered on the hub before its node is installed.** The node cannot start without its kit, and the
kit exists only once the hub knows the trust.

#. **Prepare** (the trust). Work through :doc:`trust-readiness-checklist`. The host, the firewall rules and the data
   can be made ready before the trust is registered, and the readiness command on a Docker Compose host changes
   nothing, so it can run before the kit arrives.
#. **Register** (FLIP admin). The trust is added to the hub and given an FL slot.
#. **Get the kit** (Trust Admin or FLIP admin). The site's Trust Admin downloads it from the FLIP UI, or the FLIP
   admin sends it.
#. **Tell the FLIP team your outbound address** (trust operator), so the hub's FL endpoint admits the node. Do it
   before the install: on a Docker Compose host the node does not start while the FL endpoint drops its address.
#. **Install** (trust operator). Check out the release the hub runs, put the kit in place and start the node, on the
   page for your platform.
#. **Check** (trust operator). The node polls the hub; on Kubernetes, also verify the DICOM path.
#. **Load the vocabulary and the data** (trust operator, data team). The OMOP vocabulary, and the trust's own data
   where the node's database does not already hold it.
#. **First project** (researcher, Trust Admin). A project is staged at the trust, the Trust Admin approves it, and
   the first training round runs.

Steps 2 to 7 are the runbook on :doc:`onboarding-a-trust`.

.. _deploy-trust-node-exchange:

.. admonition:: What you and the FLIP team exchange

   **You send:**

   - the trust's name, a short code for it and its region (step 2);
   - the account (email address) of the person who will be the trust's Trust Admin (step 3);
   - the public address the node's traffic leaves from, and any later change to it (step 4).

   **You receive:**

   - which hub the node joins (production or staging) and the release it runs, which is the version you check out;
   - the FL framework of the hub's network (NVIDIA FLARE or Flower): the kit carries it, and it decides what your
     firewall must allow (:ref:`deploy-trust-node-network`);
   - the kit: downloaded by your Trust Admin from the FLIP UI, or sent by the FLIP admin;
   - for a pilot on shared synthetic data, your ``TRUST_INDEX`` and the pilot's ``NUM_TRUSTS``
     (:doc:`onboarding-a-trust`, "A pilot on synthetic data").

What is a kit?
==============

A trust's **kit** is everything it needs to join one FLIP network:

- **The kit file**, ``trust/.env.<CODE>.<hub>`` (``<CODE>`` is the trust's short code). It holds four blocks:

  - *Hub-shared* settings, the same for every trust on the hub (encryption key, hub URL, FL backend, image tags);
  - *Kit credentials*, this trust's own keys and FL slot, written when the trust is registered from the command line
    or when its kit is first downloaded from the FLIP UI;
  - *Host-local profile*, ports and directories for this host;
  - *Trust-local credentials*, passwords for the node's own databases and services.

  The admin owns the first two; the operator edits only the last two.

- **This trust's share of the FL participant kit**: the certificates and keys its FL client uses to reach the FL
  server.

.. warning::

   A kit holds a plaintext API key, the encryption key and an FL TLS private key. Move it over an encrypted channel
   only.

.. seealso::

   :ref:`trust-authentication` for what each credential does and how the hub identifies a trust.

.. _deploy-trust-node-platform:

********************
Choose your platform
********************

**For a production trust we recommend Kubernetes**, on a cluster the trust already has or on a single server running
k3s. :ref:`The Docker Compose page <onprem-kubernetes-recommended>` gives the reasons, and says when Docker Compose is
the better fit.

.. list-table::
   :header-rows: 1
   :widths: 22 48 30

   * - Platform
     - Use it when
     - Install guide
   * - **Kubernetes, on premises**
     - Production. The trust runs a Kubernetes cluster, or has a server to install single-node k3s on. Read the
       page's known limitations first.
     - :doc:`deploy-flip-node-kubernetes`
   * - **Kubernetes, on AWS (EKS)**
     - Production. The trust builds a small cluster from code in its own AWS account.
     - :doc:`deploy-flip-node-aws-eks`
   * - **Kubernetes, on Azure (AKS)**
     - Production. The trust builds a one-node cluster from code in its own Azure subscription.
     - :doc:`deploy-flip-node-azure-aks`
   * - **Docker Compose, on premises**
     - Pilots, test trusts, and sites that cannot run Kubernetes. The trust runs one Ubuntu host, physical or VM.
     - :doc:`deploy-flip-node-on-prem`
   * - **Docker Compose, on AWS (EC2)**
     - The same, on one instance built from code in the trust's own AWS account.
     - :doc:`deploy-flip-node-aws-ec2`
   * - **Docker Compose, on Azure (VM)**
     - The same, on one VM built from code in the trust's own Azure subscription.
     - :doc:`deploy-flip-node-azure`
   * - **Inside a TRE**
     - Governance requires data access through a Trusted Research Environment loaded with a project-specific
       subset. The node installs as a Docker Compose host.
     - :doc:`deploy-flip-node-in-tre`
   * - **Snowflake Snowpark**
     - The trust already keeps its data in Snowflake, or would rather not run a host: the node runs as Snowpark
       Container Services with OMOP in native tables. Needs an Enterprise account, and an On-Demand one to reach
       a hub.
     - :doc:`deploy-flip-node-snowflake`

Deploying the Central Hub does not create a trust node.

****************
Before you start
****************

Trust data
==========

The node reads two systems. Both must already exist, and agree with each other, before you deploy. A trust with health
records alone needs only the first.

- An **OMOP database** (PostgreSQL, or the trust's own Snowflake: :ref:`omop-snowflake-node`) holding the trust's
  clinical data in the ``omop`` schema: OMOP CDM 5.4 plus the MI-CDM imaging tables (``image_occurrence``,
  ``image_feature``). FLIP reads it through a read-only role and writes nothing back.
- A **PACS** that answers a study-level query by accession number. Agree the checklist in
  :doc:`../components/component-pacs` with your PACS manager.

**The accession number links the two.** Every imaging row in the OMOP database must carry the accession number the PACS
knows that study by. It goes in a column that is FLIP's own addition to the standard model, so a standard OMOP
conversion does not create it: your data team adds and fills it. :ref:`omop-accession-id` has the column and what to
fill it from.

Rows may be per study or per series; FLIP imports each study once. Each value must be exactly one study's accession
number:

- never empty;
- never containing ``*``, ``?`` or ``\``. A PACS treats these as wildcards, so FLIP refuses to send them. The row is
  dropped with a warning in the imaging-api log, and **that study is never pulled**.

.. important::

   The deployment checks neither system. A gap only shows up when the first project's imaging pull runs, so confirm
   both with the data and PACS teams first.

**Sample data or your own: decide before the first start.** A node loads FLIP's synthetic patients into its OMOP
database (and its PACS, on Docker Compose or with Kubernetes' mock-PACS overlay) at first start, unless its kit says
``TRUST_DATA_SEED=false``. Those patients would then sit beside your own data and answer every project's cohort
queries. A trust that will hold real data adds ``TRUST_DATA_SEED=false`` to its kit file before the first start; a
test or pilot trust leaves it unset.

Central Hub
===========

The hub must be deployed in AWS (:doc:`deploy-central-hub-aws-lza`) before a trust can be registered and receive its
FL participant kit. Shared prerequisites are in :doc:`deploy-central-hub`.

.. _deploy-trust-node-network:

********************
Network requirements
********************

This section is for the trust's network team.

**No inbound connection from the internet is needed.** The node opens every connection to the hub. Inside the trust's
own network it needs rules to and from the PACS, and, if clinicians are to use its web pages, from their machines: see
`Rules inside the trust's network`_.

The hub has two **separate** addresses, one for its API and one for federated learning (FL). They have different host
names, so allow both. This is everything a node connects out to:

.. list-table::
   :header-rows: 1
   :widths: 30 16 14 40

   * - Destination
     - Port
     - When needed
     - Why
   * - The hub URL in your kit, for example ``app.flip.aicentre.co.uk``
     - 443
     - Always
     - Task polling, heartbeats and results (HTTPS, API key)
   * - The hub's FL endpoint, for example ``fl.app.flip.aicentre.co.uk``
     - Your kit's FL port: 8002 on production, or 443 for a site whose firewall passes TLS only on 443 (below);
       8003 on staging
     - Always
     - Federated training, over TLS. **Exempt it from TLS inspection**: a proxy that re-signs the traffic
       breaks the client's certificate check. It has a fixed IP, so a firewall that cannot filter this traffic by
       name can allow it by address
   * - ``ghcr.io`` **and** ``pkg-containers.githubusercontent.com``
     - 443
     - Always
     - Every container image the node runs, pulled on every deploy and upgrade: FLIP's own, and FLIP's mirrors of
       the third-party ones (Grafana, Loki, Alloy, XNAT's Docker socket proxy, the chart's ``uv`` and ``busybox``
       helpers). Nothing
       comes from Docker Hub. The second host serves the image layers, so ``ghcr.io`` alone fails every pull
   * - ``huggingface.co`` **and** ``*.hf.co``
     - 443
     - First install
     - FLIP's sample trust data, which the first install loads by default. Downloads redirect to ``*.hf.co``, so
       ``huggingface.co`` alone fails. Not needed with ``TRUST_DATA_SEED=false`` in the kit, unless you load the
       DICOM vocabulary (:ref:`onprem-core-vocabulary`).
   * - ``pypi.org``, ``files.pythonhosted.org``
     - 443
     - First install
     - The Python packages the sample-data loaders run. The same exceptions apply as for Hugging Face; a Kubernetes
       deployment host also fetches PyYAML for ``sync-kit``
   * - Ubuntu's package mirrors (``archive.ubuntu.com``, ``security.ubuntu.com``), or your own
     - 80
     - Provisioning and updates
     - OS packages and their security updates. ``esm.ubuntu.com`` is not expected to be needed
   * - ``download.docker.com``
     - 443
     - Provisioning and updates
     - Docker Engine and its updates, where FLIP's provisioning installs it
   * - Your own Snowflake account, only where the node reads its OMOP there (:ref:`omop-snowflake-node`)
     - 443
     - Always
     - Cohort queries, which run in your account. The hosts are the ones ``SELECT SYSTEM$ALLOWLIST()`` lists in
       that account, or ``SYSTEM$ALLOWLIST_PRIVATELINK()`` for an account reached over a private link. The
       certificate status (OCSP) hosts in that list are on port 80

The machine you install a Docker Compose node from also needs these, all on port 443. A running node does not:

- ``github.com``, to clone the repository;
- ``astral.sh`` and ``releases.astral.sh``, where you install ``uv`` with its installer;
- ``release-assets.githubusercontent.com``, where ``uv`` downloads its own Python.

Some platforms add destinations of their own: :doc:`Kubernetes <deploy-flip-node-kubernetes>`,
:doc:`AKS <deploy-flip-node-azure-aks>`, :doc:`EKS <deploy-flip-node-aws-eks>`, the
:doc:`Azure VM <deploy-flip-node-azure>` and :doc:`EC2 <deploy-flip-node-aws-ec2>`. In a TRE, see
:doc:`deploy-flip-node-in-tre`.

.. note::

   Every row except the Snowflake one was tested in October and November 2026, with nodes behind a firewall that denied
   everything not listed. That firewall also blocked the operating system's own background calls, such as
   ``api.snapcraft.io``, ``motd.ubuntu.com`` and ``contracts.canonical.com``. No node needs them: expect them in your
   firewall's log, and leave them blocked.

   A rule for ``ghcr.io`` works by host name, so it admits every public image there, not only FLIP's. What the node runs
   is fixed by the image references instead: FLIP's images by release tag, the third-party ones by digest
   (:gh:`trust/deploy/mirror-images.manifest`).

Tell the FLIP team your outbound address
========================================

The hub identifies a trust by its API key and the credentials in its FL kit, so the node needs no fixed public address.
The hub's FL address does, however, admit only the trusts it has been told about. **Before going live, give the FLIP
team the public address the node's traffic leaves from**, and tell them whenever it changes.

Test the connection
===================

On a Docker Compose host, the readiness checklist tries the hub, the FL address and the image registries from the host,
and prints each one it cannot reach with the failure. That output is the evidence to hand to your network team:

.. code-block:: shell

   make onboard-onprem-trust KIT=<CODE>

When the FL address times out, the checklist also prints the public address the host leaves from, looked up at
``checkip.amazonaws.com``. Nothing depends on that lookup.

A connection that opens and then drops is a different problem from a blocked port, and needs a different request.
Check it from the node, with the FL endpoint and port from the kit:

.. code-block:: shell

   openssl s_client -connect <FL endpoint>:<FL port> -servername <FL endpoint> </dev/null

- A server certificate chain comes back: the path is open. On production
  (``fl.app.flip.aicentre.co.uk``) it is ``CN = fl.app.flip.aicentre.co.uk``, issued by ``CN = net-1``. The
  handshake then fails for want of a client certificate, which is expected outside the kit.
- ``Connection timed out`` or ``Connection refused``: a blocked port, no route, or an address the hub's FL edge has
  not admitted yet.
- The connection is reset with nothing read back after the TLS hello: an application-aware firewall rejecting TLS
  on a non-default port. Production also listens on 443 for such a site: the FLIP team admits its address there,
  and its kit file sets ``FL_EDGE_PORT_OVERRIDE=443``. Otherwise the network team must allow the ``ssl``
  application on the kit's FL port. The :ref:`pre-onboarding check <readiness-fl-port-check>` shows
  whether a site's firewall does this, before its address is admitted.

.. _deploy-trust-node-internal-rules:

Rules inside the trust's network
================================

The table above is everything the node reaches outside the trust. Inside it, the node also talks to the PACS, and
clinicians may open its web pages. None of these rules opens anything to the internet. On Kubernetes, the chart's
NetworkPolicies are a second lock: each rule also needs its entry in the site's values, given below.

.. list-table::
   :header-rows: 1
   :widths: 24 24 14 38

   * - Connection
     - Port
     - When needed
     - Detail
   * - Node → the PACS's query/retrieve port
     - The PACS's DICOM port
     - Imaging
     - C-ECHO, C-FIND and C-MOVE by accession number. Kubernetes: ``networkPolicies.allowedEgressCIDRsWithPorts``.
   * - PACS → the node's DICOM receiver (XNAT)
     - ``XNAT_PORT`` on Compose (8104 by default); ``xnat.web.dicomNodePort`` on Kubernetes
     - Imaging
     - The PACS sends the retrieved studies back on a connection of its own. Without this rule queries succeed and
       retrievals time out. A clustered PACS sends from whichever node is active, so the rule lists every node's
       address. Kubernetes: ``networkPolicies.allowedIngressCIDRsWithPorts``, on the pod's port. A
       vendor-managed PACS may also need its supplier to open its own firewall. The request to hand to the network
       team is under :ref:`pacs-network-request`.
   * - Clinicians' machines → the node's web pages
     - XNAT: ``XNAT_WEB_PORT`` on Compose, ``webProxy.listeners.xnat.service.nodePort`` on Kubernetes (its
       ``service.port`` for a ``LoadBalancer``). Orthanc's
       UI: ``PACS_UI_PORT``, or the ``orthanc`` listener's. MONAI Label: ``MONAI_LABEL_PORT``, or the
       ``monailabel`` listener's
     - Optional
     - Only for clinicians to use XNAT and its viewer (including the links in XNAT's emails), Orthanc's UI or
       MONAI Label from their own machines. HTTPS through ``web-proxy``. Scope the rule to the ranges they browse
       from; on Kubernetes list the same ranges in the listener's ``allowedCIDRs``. On Compose, XNAT's port is
       published on every interface of the host, Orthanc's and MONAI Label's only on ``PACS_UI_BIND_HOST`` and
       ``MONAI_LABEL_BIND_HOST``.
   * - A system sending studies → the node's Orthanc
     - 4242, or ``orthanc.dicomService.nodePort``
     - Optional, Kubernetes
     - The node's Orthanc is itself optional: it is the stand-in PACS that holds the sample data, and a site with
       a real PACS can turn it off (``orthanc.enabled``). This rule is only for a site that keeps it as a drop-off
       point, where another system sends it studies for XNAT to retrieve, instead of XNAT querying the PACS
       itself. Expose it with ``orthanc.dicomService`` and list the senders'
       addresses on port 4242 in ``networkPolicies.allowedIngressCIDRsWithPorts``.

**On a Docker Compose host, the host's own firewall must not admit 4789/udp from the network.** Docker opens that port
on every interface for its Swarm mode, which XNAT uses to run jobs, and no setting moves it
(:ref:`onprem-swarm-loopback`).

.. _deploy-trust-node-checks:

***************
Checking a node
***************

Every platform runs the same checks against a running node and writes the same report: JSON, markdown and one HTML
page. A report is headed by what it checked and closes with what a pass does not show.

.. list-table::
   :header-rows: 1
   :widths: 24 40 36

   * - Platform
     - Command
     - Runs by itself
   * - Docker Compose host
     - ``make check-onprem-trust KIT=<CODE>`` (:ref:`what it checks <onprem-node-check>`)
     - After every install and upgrade
   * - AWS EC2
     - ``make check-node KIT=<CODE> HUB=<env>`` in ``trust/deploy/terraform/aws/ec2``
     - After every deploy and upgrade
   * - Azure VM
     - ``make selftest`` in ``trust/deploy/terraform/azure/vm`` (:doc:`deploy-flip-node-azure`)
     - On request, on a throwaway stack with no hub; after ``join``, as a Compose host
   * - Kubernetes (k3s, EKS, AKS)
     - ``make -C trust/deploy/helm selftest`` (:doc:`deploy-flip-node-kubernetes`)
     - On request; the hub rows only with ``HUB_CHECK=1``

On a Compose host the readiness checklist (``make onboard-onprem-trust KIT=<CODE>``) checks the host and the kit
before anything starts, and writes the same kind of report. A Snowflake node has its own self-test
(:doc:`deploy-flip-node-snowflake`).
