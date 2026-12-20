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

.. _trust-readiness-checklist:

##############################
Is your trust ready for FLIP?
##############################

This page is for the people at a trust who decide whether it can join FLIP and who then make it possible: the
information governance lead, the data or informatics lead, the PACS manager and the IT lead. It lists what must be
in place before the FLIP team can add the trust to a network, in plain language, grouped by who owns each item.
Each item links to the technical page behind it, so the engineer who installs the node can start from the same
list.

A tick means the item is done or formally agreed, not planned. The single hardest prerequisite is the first one in
:ref:`readiness-clinical-data`: the trust's clinical records must already be in the OMOP Common Data Model. Without
that there is nothing for FLIP to query. Imaging projects also need each imaging study linked to the records by its
accession number.

A trust can join with health records alone, and take part in any project that uses no images. It then skips the
imaging items: :ref:`readiness-health-records-only` lists what applies.

.. contents:: On this page
   :local:
   :depth: 1

**************************
What joining FLIP involves
**************************

Two things join a trust to FLIP: a decision, and a small server inside the trust's network, called the **FLIP
node**. The node holds the trust's OMOP database and an imaging archive, answers research cohort queries with counts
only, pulls an approved project's images from the trust's PACS, and trains models on them locally. It only ever
connects outwards; nothing on the internet can open a connection into the trust.

Patient data never leaves the trust. What leaves is cohort counts above a minimum group size the trust sets, model
updates and status messages. Every research project is approved separately, by the trust, before it touches that
trust's data. :doc:`../overview` has the one-page picture, and :doc:`../governance-and-compliance` the detail an
information governance function will want.

.. _readiness-who-does-what:

*****************************
Who does what, in what order
*****************************

The documented onboarding runbook (:doc:`onboarding-a-trust`) covers the last phase only: it starts when the FLIP
team creates the trust's kit and ends with the node polling the hub. Everything before it is the trust's own
preparation, and it takes far longer than the install.

.. list-table::
   :header-rows: 1
   :widths: 5 22 25 33 15

   * -
     - Phase
     - Who
     - Done when
     - Typical lead time
   * - 1
     - Decide and govern
     - Sponsoring director, information governance lead
     - The trust has decided to take part, named its Trust Admin and trust operator, and closed the data protection
       items in :ref:`readiness-governance`.
     - Weeks to months, driven by the DPIA and lawful-basis work
   * - 2
     - Prepare the clinical data
     - Data or informatics team
     - Records are in OMOP and vocabulary licences are in hand. For imaging, the imaging extension and the
       accession-number column are filled too (:ref:`readiness-clinical-data`).
     - Months for a trust new to OMOP; weeks for one that already runs it
   * - 3
     - Prepare imaging and network
     - PACS manager, network team
     - The PACS will serve FLIP's node by accession number, and the firewall allows the outbound destinations
       (:ref:`readiness-imaging`, :ref:`readiness-network`). A trust with health records alone needs only the
       firewall.
     - Weeks, through the trust's change process
   * - 4
     - Provide the host
     - IT infrastructure
     - A server sized for the projects the trust wants to run is installed and reachable by the trust operator
       (:ref:`readiness-hardware`).
     - Weeks, longer if a GPU must be procured
   * - 5
     - Onboard
     - FLIP admin, then the trust operator
     - The runbook on :doc:`onboarding-a-trust`: the FLIP team registers the trust and delivers its kit, the
       operator installs the node, checks it polls and loads the vocabularies.
     - Days
   * - 6
     - First project
     - Trust Admin, researcher
     - A researcher stages a project at the trust, the Trust Admin approves it, the first images are pulled (for
       an imaging project) and the first training round runs.
     - Days

Phases 2, 3 and 4 can run in parallel once phase 1 has decided to proceed. Phase 5 cannot start until phases 2 to 4
are done: the installation checks neither the OMOP contents nor the PACS, so a gap in either shows up only when the
first project's imaging pull runs.

.. _readiness-governance:

*********************
Governance and people
*********************

*Owner: information governance lead and the sponsoring director.*

- ☐ **The trust has decided to take part** and understands that each research project is approved separately.
  Joining commits the trust to no project; every project is a yes or no on its own, and a no leaves the trust out of
  that project's imaging pull and training.
- ☐ **A Trust Admin is named.** This person approves or declines each project staged at the trust, in the FLIP web
  application. They need a FLIP account; see :ref:`trust-admin-guide`.
- ☐ **A trust operator is named.** Someone in IT who installs the node, keeps it running and runs the occasional
  upgrade. The hub never pushes an upgrade: the operator runs it when the trust is ready
  (:ref:`admin-upgrading-sites`). A trust on Kubernetes can choose automatic upgrades instead
  (:ref:`admin-trust-auto-upgrade`).
- ☐ **Data protection is settled for the federated flow:** who is controller for each flow, the lawful basis for
  the research use (where confidential data is used without consent, the relevant support, for example CAG
  section 251) and a Data Protection Impact Assessment. These must be closed before the node handles patient
  data. The "Data protection roles and impact assessment" section of :doc:`../governance-and-compliance` lists
  what to record.
- ☐ **The national data opt-out has been applied** to the trust's OMOP data, and the trust has agreed how often it is
  re-applied. FLIP queries only what that database holds, so an opt-out applied there is honoured in every project:
  at once in a new one, and within 10 days in the training of one already approved (``COHORT_REFRESH_DAYS``).
- ☐ **The node's disks are encrypted.** The node holds the scans and, for up to 10 days, the cohort rows of approved
  projects. FLIP does not encrypt these files itself.
- ☐ **The trust has chosen its minimum group size** for cohort counts. The default is 10 patients; a smaller cohort is
  reported as if it were empty. The hub cannot lower a trust's setting.
- ☐ **The trust understands what leaves.** Approving a project also approves the release of the trained model to the
  research team, and a trained model is derived data whose disclosiveness the trust should consider.
- ☐ **The trust knows which FL framework the network runs**, NVIDIA FLARE or Flower; the FLIP team says which. Two
  things differ on Flower and belong in the trust's assessment:

  - the privacy filter on model updates is applied only if the researcher's code enables it, where on FLARE it is
    always applied and a trust can enforce its own;
  - the working copy of images the FL client keeps is deleted after each run on FLARE, but on Flower only by the
    retention sweep, seven days after a study was last used (``IMAGE_CACHE_RETENTION_HOURS`` in the kit).

  :doc:`../governance-and-compliance` has the detail under "Data residency and what actually moves" and "Retention
  and deletion".
- ☐ *Optional:* the trust wants its own privacy filter or access rules on top of the defaults. A per-trust governance
  document can tighten them; see "Trust governance document (per trust)" on :ref:`fl-update-privacy`.

.. _readiness-clinical-data:

*************
Clinical data
*************

*Owner: data, informatics or research data team.*

FLIP asks every trust the same cohort question in the same language, and that language is the OMOP Common Data
Model. A trust whose records are not in OMOP cannot answer any cohort query, so no project can use it.

Every trust:

- ☐ **The trust's clinical records are in an OMOP database.** OMOP CDM version 5.4, in PostgreSQL or in the trust's own
  Snowflake account (:ref:`omop-snowflake-node`). FLIP reads it through a read-only account and writes nothing back. See
  :doc:`../components/component-omop-database`.
- ☐ **The conversion covers what researchers will ask for.** FLIP's own cohort queries use the person, condition,
  procedure, observation, visit and imaging tables. The more of the record and the more years the conversion
  covers, the more projects the trust can take part in. FLIP sets no minimum beyond the tables above.
- ☐ **The trust can obtain the OMOP vocabularies under its own licences.** Cohort queries resolve clinical concepts
  through SNOMED CT, LOINC and the other standard vocabularies, which every site downloads itself: the FLIP team
  cannot hand on its copy. Without them the node starts and passes every health check, but every cohort query
  that names a clinical concept returns nothing. What this involves:

  - **Cost:** no licence fees for an NHS trust. SNOMED International charges nothing for SNOMED CT in member
    countries and the UK is one, so the affiliate licence is free; LOINC is free with a registered account; the
    OHDSI vocabularies themselves are free. The UK editions (SNOMED CT UK, dm+d) come from NHS England's TRUD
    service, where most subscriptions are accepted automatically.
  - **Lead time:** days, not months. The trust needs up to three free accounts (OHDSI Athena, TRUD and, if it wants
    LOINC's own release, LOINC) and accepts each vocabulary's licence on sign-up. Athena assembles the chosen
    vocabularies into one bundle and emails a download link, which is valid for 72 hours. The bundle FLIP uses is
    about 600 MB zipped and 3.6 GB unpacked, and loading it into the node takes about 25 minutes.
  - **Owner:** the data team, since the same vocabularies are what their OMOP conversion maps to. Start it in
    phase 2, not at install time.

  The list of vocabularies FLIP's queries need, and how to load them, are in step 7 of :doc:`onboarding-a-trust`.

Only a trust that offers imaging, in addition:

- ☐ **The imaging extension is present.** The MI-CDM tables that describe imaging studies exist and are filled, so an
  imaging study is a row a cohort query can find (:ref:`omop-micdm`).
- ☐ **Every imaging row carries the study's accession number**, exactly as the PACS knows it. This column is FLIP's
  own addition to the standard model, so a standard OMOP conversion does not create it; the data team adds and fills
  it. It is the only link between a patient's records and their images. A row without it, or with a value the PACS
  does not recognise, is a study FLIP can never pull, and nobody is told. :ref:`omop-accession-id` has the rules.
- ☐ **Pseudonymisation is consistent on both sides.** Either records and images are both pseudonymised the same way,
  or neither is. A mismatch breaks the link above.

.. _readiness-imaging:

*******
Imaging
*******

*Owner: PACS manager.*

The node contains an imaging archive (XNAT) that asks the trust's PACS for an approved project's studies by
accession number, removes identifying fields from the image headers as they arrive, and stores the images for
training. The PACS team has to let that happen.

A trust with health records alone skips this section. Its node still installs the imaging archive, which stays
idle.

- ☐ **The PACS answers a study-level query by accession number.** Standard DICOM networking (C-FIND and C-MOVE).
  Every mainstream PACS does this; the question is whether the trust's configuration allows it for a new node.
- ☐ **The PACS team will register the FLIP node as a DICOM destination**: an application entity title, the node's
  address and port, as for any other modality or workstation. "What the PACS team must register" on
  :doc:`../components/component-pacs` lists exactly what.
- ☐ **Two network rules inside the trust**, where a firewall sits between the node and the PACS. One lets the node
  ask the PACS for a study. The other lets the PACS send the images back to the node, and it is the only inbound
  rule FLIP requires. A PACS that runs on several servers can send from any of them, so the second rule lists them
  all. Both are internal to the trust's network. :ref:`What the network team must open <pacs-network-request>` on
  the same page is the request to give the network team; allow for the trust's change process.
- ☐ **A retrieval window is agreed.** Image pulls run on a schedule set in the node so they never compete with
  clinical use.
- ☐ **The PACS holds exactly one study per accession number**, and matches the value exactly. Duplicates and loose
  matches are skipped rather than guessed.

.. _readiness-network:

**************
Network and IT
**************

*Owner: network and security team.*

The node only ever connects outwards. No port is opened to the internet, and the Central Hub cannot start a connection
into the trust. The firewall must allow a short list of outbound destinations. The full list, noting which destinations
have been tested behind a deny-everything firewall, is on :ref:`deploy-trust-node-network`.

- ☐ **Outbound HTTPS to the Central Hub**, and to the hub's separate federated-learning endpoint. The addresses and
  port come with the trust's kit. The hub is HTTPS on port 443. The federated-learning endpoint is TLS on port 8002
  on production (8003 on staging), or on 443 for a site whose firewall passes TLS only on 443 (see below). The
  federated-learning connection must also be exempt from TLS inspection.
- ☐ **Outbound access to the container registries and package sources** the node installs and updates from, as
  listed on :ref:`deploy-trust-node-network`. A trust with no route to the registries needs a mirror; see
  :doc:`deploy-flip-node-in-tre`.
- ☐ **Optional: clinicians' access to the node's web pages.** For clinicians to open XNAT (its viewer and the links in
  its emails included), Orthanc's UI or MONAI Label from their own machines, one rule inside the trust from their
  network to the node, on the ports listed in :ref:`deploy-trust-node-internal-rules`. Internal only, never from the
  internet.
- ☐ **A secure channel to receive the kit.** The kit is a small file holding the trust's keys and must not travel by
  plain email.
- ☐ **The FLIP team has the trust's outbound address.** The hub identifies a trust by its certificates and API key,
  not by its address, and the node needs no fixed public address of its own. The FLIP team still needs the address
  the node's traffic leaves the trust from, so the hub's federated-learning edge admits declared trusts only. Tell
  them whenever it changes.

.. rubric:: Questions for your network team

Most sites need only the usual outbound 443 rule. These answers, which only the network team has, show whether
yours needs more. Settle them before the node is built:

- **How does the node reach the internet?** Directly, through a firewall with an allow-list, is the normal case and
  needs one rule. A site whose only route is an explicit web proxy can run a Flower trust on a Docker Compose host
  through it (:ref:`onprem-forward-proxy`); the NVIDIA FLARE client does not use a proxy and needs a firewall
  rule to the FL port instead, and a Kubernetes node behind a proxy has not been tested. A site with no internet
  route for this traffic needs a site-to-site VPN (:ref:`site-to-site-vpn`).
- **Does the firewall classify traffic by application?** Palo Alto, Fortinet and Check Point devices do. A rule that
  allows ``ssl`` only on its default port resets TLS on any other port, whatever the protocol: the TCP connection opens,
  the TLS handshake starts, and the connection is reset with nothing read back. The production FL endpoint also listens
  on 443 for this reason. The FL traffic is not gRPC: NVIDIA FLARE carries a WebSocket inside mutual TLS, and Flower
  carries HTTPS. A trust that dials another port needs the ``ssl`` application allowed on it, or an application
  override.
- **Is outbound TLS decrypted?** Then the FL endpoint needs an exemption. The FL client accepts only the hub's
  own certificate, so a re-signed connection fails its check. The hub's HTTPS can stay inspected on a Docker
  Compose host: the kit names the host's CA bundle (``SITE_CA_BUNDLE``, :ref:`onprem-forward-proxy`).
- **Can rules name a host, or only an address?** The FL endpoint has a fixed address, so either works; give both.
- **Can the node resolve public names?** Some enclaves have no public DNS. The node then needs a hosts entry for the
  hub and the FL endpoint.
- **How long may an idle connection live?** The FL client holds a long-lived connection to the FL server. A firewall
  that drops idle flows after a few minutes forces reconnects. It does not break training, but it is worth knowing.

The request itself, in a form a firewall team can copy:

   From the FLIP node to the FL endpoint host, at its fixed address, TCP 8002
   (or 443, see below), TLS, exempt from decryption.

.. _readiness-fl-port-check:

.. rubric:: Check the firewall before the address is admitted

The hub's FL edge admits only declared trust addresses, so the FL endpoint cannot be tested until the FLIP team has
added yours. These two commands use public test servers instead, and can run from the node at any time:

.. code-block:: shell

   openssl s_client -connect tls-v1-2.badssl.com:1012 </dev/null   # TLS on a non-standard port
   openssl s_client -connect badssl.com:443 </dev/null              # TLS on 443

If the first is reset (``errno=104``, no certificate) and the second returns a certificate, the firewall passes TLS
only on 443. Tell the FLIP team: they admit the trust's address (one entry in the hub's trust list covers both of
production's FL listeners), and the kit file sets ``FL_EDGE_PORT_OVERRIDE=443``. Once the address is admitted, the check on
:ref:`deploy-trust-node-network` tests the FL endpoint itself.

On a Compose node, the trust operator can run ``make onboard-onprem-trust KIT=<CODE>`` to probe the hub, the FL
endpoint and the image registries from the host and list what it cannot reach.

.. _readiness-hardware:

********
Hardware
********

*Owner: IT infrastructure.*

One Linux server inside the trust is enough. For production we recommend running FLIP on Kubernetes, which can be a
single-node k3s on that same server (:ref:`why <onprem-kubernetes-recommended>`). The alternatives, in the cloud or in a
TRE, are listed after the checklist below and compared under :ref:`deploy-trust-node-platform`. The governance and data
items are the same whichever the trust picks.

How big the server must be depends on the kind of projects the trust wants to take part in, so decide that first:

.. list-table::
   :header-rows: 1
   :widths: 22 30 48

   * - Projects the trust wants
     - GPU
     - What FLIP's own examples needed
   * - **Health-record (tabular) models only**: risk prediction from coded data, no imaging
     - None. A CPU-only host takes part in every project that asks for no GPU
     - The whole node, with the sample data, runs on 4 cores and 16 GB of memory, the size FLIP's own cloud nodes
       default to
   * - **2D imaging**: classification of X-rays and other single images
     - One current NVIDIA GPU
     - FLIP's X-ray classification and fine-tuning examples; the fine-tuning example needs about 15 GB of free
       disk, of which the dataset is about 6 GB
   * - **3D imaging**: segmentation of CT or MRI volumes
     - One GPU with 16 GB of memory or more
     - FLIP's prostate segmentation example peaks at about 12 GB of GPU memory per site, and its spleen segmentation
       and TotalSegmentator examples at about 3 GB
   * - **Generative models**: diffusion models trained on the trust's images
     - One GPU with 24 GB of memory, or more
     - FLIP's brain MRI diffusion example used about 10 GB of GPU memory per site at the smallest batch size and about
       20 GB at the batch size its README recommends, and trained for 12 hours (autoencoder stage) plus 6 hours
       (diffusion stage) on a 32 GB workstation GPU

Whatever the tier:

- ☐ **An Ubuntu 22.04 or newer server or virtual machine**, with an administrator account and internet access for
  installation (:ref:`deploy-flip-node-on-prem`). Choose 24.04 for a new server: FLIP supports 22.04 until its first
  release after May 2027.
- ☐ **Disk for the imaging archive.** The node keeps a copy of each approved project's images, and keeps it after
  the project closes: deleting it is the trust's own decision, under its retention schedule ("Retention and
  deletion" on :doc:`../governance-and-compliance`). Size the disk to the largest cohort the trust expects to
  offer. FLIP's own cloud nodes start at 100 GB for everything, archive included. A chest X-ray study is a few
  megabytes; a CT or MRI study is hundreds.
- ☐ **For GPU tiers, an NVIDIA GPU with driver version 580 or newer, and the NVIDIA Container Toolkit.** FLIP's
  training images bring their own CUDA runtime, so the host needs no CUDA toolkit. A trust can start CPU-only and
  add a GPU later.

Instead of a single server, a trust can use:

- the Helm chart on its own Kubernetes (:doc:`deploy-flip-node-kubernetes`);
- FLIP's own infrastructure code in the trust's cloud account: an AWS EC2 instance
  (:doc:`deploy-flip-node-aws-ec2`) or EKS cluster (:doc:`deploy-flip-node-aws-eks`), or an Azure VM
  (:doc:`deploy-flip-node-azure`) or AKS cluster (:doc:`deploy-flip-node-azure-aks`);
- a Trusted Research Environment, where governance bars live access to the hospital systems. The node then runs
  inside the TRE against a project-specific extract that the TRE operator loads (:doc:`deploy-flip-node-in-tre`).

.. _readiness-health-records-only:

**********************************
A trust with health records alone
**********************************

A trust whose records are in OMOP but which offers no imaging can join FLIP and take part in any project that uses
no images, such as a risk-prediction model trained on coded diagnoses and visits. Researchers create such projects
with imaging turned off.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Applies
     - Notes
   * - :ref:`readiness-governance`
     - All of it. The records are patient data, whether or not images come with them.
   * - :ref:`readiness-clinical-data`
     - The items for every trust: the OMOP database, the conversion's coverage and the vocabularies.
   * - :ref:`readiness-network`
     - All of it. The node makes the same outbound connections.
   * - :ref:`readiness-hardware`
     - The health-record tier: no GPU is needed.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Does not apply
     - Why
   * - The imaging extension, the accession number and the pseudonymisation items in :ref:`readiness-clinical-data`
     - They link records to images, and there are none.
   * - :ref:`readiness-imaging`
     - Nothing is pulled from the PACS. The node still installs its imaging archive, which stays idle.

If the trust adds imaging later, the imaging items apply from then on, and it takes part in imaging projects only
once they are ticked.

.. _readiness-pilot:

*********************************
A pilot or test on synthetic data
*********************************

A site can join a FLIP network with synthetic data only, to evaluate the platform or to rehearse the installation
before real data is involved. The node, the network rules and the install are the same; most of the preparation
above falls away because no patient data is involved.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Still applies
     - Why
   * - A named trust operator and Trust Admin
     - Someone installs the node, and someone approves each project in the FLIP web application.
   * - :ref:`readiness-network`
     - The node makes the same outbound connections whatever data it holds. This is usually the slowest item.
   * - :ref:`readiness-hardware`
     - Sized for the projects in the pilot. A pilot on health-record data alone needs no GPU.
   * - The site's own change and security approval for a new server
     - The site's process, not FLIP's. :doc:`../security` describes what the node runs and connects to.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Falls away
     - Why
   * - The DPIA, lawful basis and controller items in :ref:`readiness-governance`
     - They concern patient data. Record that the pilot holds synthetic data only, and who confirmed it.
   * - The national data opt-out
     - No patient is in the data.
   * - :ref:`readiness-imaging`
     - The node brings a mock PACS. A pilot on health-record data alone uses no imaging at all: the node still
       installs its imaging services (there is no node without them yet), and they stay idle.
   * - The trust's own OMOP conversion
     - The node's own database is loaded with the synthetic data instead:
       :ref:`onboarding-load-data`.

Two things to settle with the FLIP team before the install:

- **Which hub the pilot joins.** A cohort query runs at every trust registered on a hub, so a node holding synthetic
  data answers every project on that hub, with counts of synthetic patients. The FLIP team names a hub where that
  is expected.
- **Which data, and how it is split.** Sites in the same pilot must hold different patients, or a federated run
  counts the same people several times.

A pilot does not shorten the path for real data later: the items that fell away all return, and a node that has
held synthetic data must be emptied first.

**********
Next steps
**********

When every item above is ticked, tell the FLIP team which platform the trust has chosen. They start the runbook on
:doc:`onboarding-a-trust` and tell the trust operator which release the hub runs; the operator picks the runbook
up at step 5.
