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

A **trust node** is FLIP's footprint inside a participating trust: trust-api, imaging-api, data-access-api, the FL
client, an OMOP database, XNAT, a PACS (mocked by Orthanc until you connect your own) and a logging stack. It polls
the Central Hub for work over HTTPS. **All traffic to the hub is outbound**; no inbound port is opened for it.

If your trust is still deciding whether it can join, start with :doc:`trust-readiness-checklist`. It lists the
prerequisites for the data, PACS, network and host teams in plain language, by owner and in order.

Then read this page, which covers what every trust node needs whatever it runs on. Finally follow
:doc:`onboarding-a-trust`, which sends you to your platform's install page.

.. toctree::
   :maxdepth: 1
   :hidden:

   trust-readiness-checklist
   onboarding-a-trust
   deploy-flip-node-on-prem
   deploy-flip-node-kubernetes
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

********************
Choose your platform
********************

.. list-table::
   :header-rows: 1
   :widths: 22 48 30

   * - Platform
     - Use it when
     - Install guide
   * - **Docker Compose host**
     - The trust runs an Ubuntu host (physical or VM) with governed access to its own OMOP database and PACS. The
       common case.
     - :doc:`deploy-flip-node-on-prem`
   * - **Existing Kubernetes cluster**
     - The trust's platform team runs Kubernetes. The Helm chart is validated on single-node k3s, AKS and Amazon
       EKS; read its known limitations first.
     - :doc:`deploy-flip-node-kubernetes`
   * - **AWS EC2**
     - The trust builds the node from code in its own AWS account and VPC. It is a Docker Compose host on an
       EC2 instance with no public IP and no inbound rule, reached through SSM only.
     - :doc:`deploy-flip-node-aws-ec2`
   * - **Amazon EKS**
     - The trust builds a small EKS cluster from code in its own AWS account and runs the ``flip-trust`` Helm
       chart on it. Nodes have no public IP; the API endpoint admits the operator's address only.
     - :doc:`deploy-flip-node-aws-eks`
   * - **Azure VM**
     - The trust builds the node from code in its own Azure subscription. It is a Docker Compose host on a VM
       that configures itself and accepts no inbound connection.
     - :doc:`deploy-flip-node-azure`
   * - **Azure AKS**
     - The trust builds a one-node AKS cluster from code in its own Azure subscription and runs the ``flip-trust``
       Helm chart on it. Sign-in is through Entra; the API server admits the operator's address and the nodes'
       egress only.
     - :doc:`deploy-flip-node-azure-aks`
   * - **Inside a TRE**
     - Governance requires data access through a Trusted Research Environment loaded with a project-specific
       subset. The node itself installs as a Docker Compose host.
     - :doc:`deploy-flip-node-in-tre`
   * - **Snowflake Snowpark**
     - The trust already keeps its data in Snowflake, or would rather not run a host: the node runs as Snowpark
       Container Services with OMOP in native tables. Needs an Enterprise account, and an On-Demand one to reach
       a hub.
     - :doc:`deploy-flip-node-snowflake`

To run a trust on AWS, in any account, use :doc:`deploy-flip-node-aws-ec2` or :doc:`deploy-flip-node-aws-eks`.
Deploying the Central Hub does not create a trust node.

****************
Before you start
****************

Trust data
==========

The node reads two systems. Both must already exist, and agree with each other, before you deploy:

- An **OMOP database** (PostgreSQL) holding the trust's clinical data in the ``omop`` schema: OMOP CDM 5.4 plus the
  MI-CDM imaging tables (``image_occurrence``, ``image_feature``). FLIP reads it through a read-only role and writes
  nothing back.
- A **PACS** that answers a study-level query by accession number. Agree the checklist in
  :doc:`../components/component-pacs` with your PACS manager.

**The accession number links the two.** Every imaging row in ``image_occurrence`` must carry, in its ``accession_id``
column, the accession number the PACS answers to for that study (DICOM tag ``(0008,0050)``). This column is FLIP's
own addition to MI-CDM, so a standard OMOP ETL does not create it: your data team adds and fills it during the OMOP
load. :ref:`omop-accession-id` has the DDL and what to fill it from.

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

.. _deploy-trust-node-checks:

Checking a node
===============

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

.. _deploy-trust-node-network:

Network requirements
====================

**No inbound port forwarding from the internet is needed.** trust-api polls the hub, and the FL client connects out
to the FL server. Inside the trust's network the node needs rules to and from its PACS, and, if clinicians are to
use its web pages, from their machines: see `Rules inside the trust's network`_.

On a Docker Compose host, XNAT's Container Service needs a swarm, whose ports stay on loopback when it is initialised
as in :ref:`onprem-swarm-loopback`. The one port no flag moves is 4789/udp (VXLAN), which the kernel binds on every
interface whenever it is open: **the host firewall must not admit 4789/udp from the network.**

The node must reach two **separate** hub endpoints, the API and the FL server. They have different hostnames behind
different load balancers, so allow both. This is everything a node connects out to:

.. tip::

   On a Docker Compose host, ``make onboard-onprem-trust KIT=<CODE>`` probes the first three rows from the host
   itself once the kit file is in place, and prints the host:port and the failure (DNS, refused, timed out, HTTP
   status) for each one it cannot reach. That output is the evidence to hand your network team. It says only
   "reachable from this host": a firewall that filters one direction answers the probe while blocking nothing.

   When the FL endpoint probe times out, the checklist also asks ``checkip.amazonaws.com`` for the public address
   this host leaves from and prints it. Nothing depends on that lookup: if it is blocked, the hint appears without
   the address.

.. list-table::
   :header-rows: 1
   :widths: 26 14 13 35 12

   * - Destination
     - Port
     - When needed
     - Why
     - Measured behind a firewall
   * - The hub URL in your kit, for example ``app.flip.aicentre.co.uk``
     - 443
     - Always
     - Task polling, heartbeats and results (HTTPS, API key)
     - Yes, Oct 2026
   * - The hub's FL endpoint, for example ``fl.app.flip.aicentre.co.uk``
     - Your kit's FL port: 8002 on production, or 443 for a site whose firewall passes TLS only on 443 (below);
       8003 on staging
     - Always
     - Federated training, over TLS. **Exempt it from TLS inspection**: a proxy that re-signs the traffic
       breaks the client's certificate check. It has a fixed IP, so a firewall that filters by name only in HTTP
       rules (Azure Firewall Basic, for example) can allow it by address. The hub may admit connections here only
       from registered sites: **give the hub team the public address your node leaves from before going live**
     - Yes, Oct 2026
   * - ``ghcr.io`` **and** ``pkg-containers.githubusercontent.com``
     - 443
     - Always
     - Every container image the node runs, pulled on every deploy and upgrade: FLIP's own, and FLIP's mirrors of
       the third-party ones (Grafana, Loki, Alloy, XNAT's Docker socket proxy, the chart's ``uv`` and ``busybox``
       helpers). Nothing
       comes from Docker Hub. The second host serves the image layers, so ``ghcr.io`` alone fails every pull
     - Yes, Oct 2026
   * - ``huggingface.co`` **and** ``*.hf.co``
     - 443
     - First install
     - FLIP's sample trust data, which the first install loads by default. Downloads redirect to ``*.hf.co``, so
       ``huggingface.co`` alone fails. Not needed with ``TRUST_DATA_SEED=false`` in the kit, unless you load the
       DICOM vocabulary (:ref:`onprem-core-vocabulary`).
     - Yes, Nov 2026
   * - ``pypi.org``, ``files.pythonhosted.org``
     - 443
     - First install
     - The Python packages the sample-data loaders run. The same exceptions apply as for Hugging Face; a Kubernetes
       deployment host also fetches PyYAML for ``sync-kit``
     - Yes, Nov 2026
   * - Ubuntu's package mirrors (``archive.ubuntu.com``, ``security.ubuntu.com``), or your own
     - 80
     - Provisioning and updates
     - OS packages and their security updates. ``esm.ubuntu.com`` is not expected to be needed
     - Yes, Nov 2026
   * - ``download.docker.com``
     - 443
     - Provisioning and updates
     - Docker Engine and its updates, where FLIP's provisioning installs it
     - Yes, Nov 2026
   * - Your own Snowflake account, only where the node reads its OMOP there (:ref:`omop-snowflake-node`)
     - 443
     - Always
     - Cohort queries, which run in your account. The hosts are the ones ``SELECT SYSTEM$ALLOWLIST()`` lists in
       that account, or ``SYSTEM$ALLOWLIST_PRIVATELINK()`` for an account reached over a private link. The
       certificate status (OCSP) hosts in that list are on port 80
     - No

Some hosts are not in the table, because no running node calls them. The host a Docker Compose node is installed
from needs ``github.com`` to clone the repository, and ``astral.sh`` with ``releases.astral.sh`` where ``uv`` is
installed with its installer; where ``uv`` downloads its own Python, that comes from ``github.com`` too, redirected to
``release-assets.githubusercontent.com``. The pilot's Synthea loader (:doc:`onboarding-a-trust`) fetches from
``huggingface.co`` and the hosts it redirects downloads to, as the seed does. All are port 443.

*Measured* means a node ran behind a firewall that denied everything not listed: an Azure node in October 2026,
and an EC2 node in the hub's own Landing Zone Accelerator account in November 2026, which installed from scratch and
completed an FL round. That firewall also dropped the host's own background calls, none of which a
node needs: Ubuntu's (``api.snapcraft.io``, ``motd.ubuntu.com``, ``changelogs.ubuntu.com``, ``entropy.ubuntu.com``,
``contracts.canonical.com``, ``cdn.fwupd.org``) and the EC2 Instance Connect agent's. Expect them in your
firewall's log, and leave them blocked. Grafana and XNAT's JavaMelody also called home in that run; the trust
now turns both off.

A registry allowlist works by host name, so it admits every public package on GHCR, not only FLIP's. What the
node runs is fixed by the image references instead: FLIP's images by release tag, the third-party ones by digest
from ``ghcr.io/londonaicentre/mirror/`` (:gh:`trust/deploy/mirror-images.manifest`, byte-identical copies of
upstream's images).

The hub identifies a trust by its API key and the credentials in its FL kit, not by its address, so the node needs no fixed
public address. The hub's FL edge does, however, admit only declared trust addresses: **before going live, give the
FLIP team the public address the node's traffic leaves from**, and tell them whenever it changes.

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

The deploy commands always pull, so the registries are needed in a TRE too (see :doc:`deploy-flip-node-in-tre`). Some
platforms add destinations of their own: the Kubernetes chart (:doc:`deploy-flip-node-kubernetes`), the Azure VM's
first boot (:doc:`deploy-flip-node-azure`), AKS (:doc:`deploy-flip-node-azure-aks`), and the AWS services an EC2 node uses
(:doc:`deploy-flip-node-aws-ec2`).

A trust whose OMOP lives in Snowflake rather than on the node needs one further outbound destination, HTTPS 443
to ``<account>.snowflakecomputing.com``, and its egress proxy configured for the connector if it has one. Still
no inbound rule. See :ref:`omop-backends`.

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

On a Compose host the host's own firewall must also keep 4789/udp closed to the network (see above).
