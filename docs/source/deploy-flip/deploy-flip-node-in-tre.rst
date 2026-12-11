.. _tre-deployment:

===========================
Deploy a FLIP node in a TRE
===========================

.. contents:: Table of Contents
   :local:
   :depth: 3

Overview
========

FLIP supports two deployment modes for trust-side services:

- **On-premise**: The FLIP node runs directly on Trust infrastructure (e.g. NVIDIA DGX)
  with live access to the Trust's OMOP database and PACS. This is the primary deployment
  model and provides full access to the Trust's electronic health records for cohort
  discovery and imaging data.

- **Trusted Research Environment (TRE)**: The FLIP node runs inside a TRE that has been
  pre-populated with a project-specific subset of data. This mode supports Trusts where
  governance or infrastructure constraints require data access through a TRE rather than
  direct on-premise compute.

This guide covers the TRE deployment mode: what the TRE operator provides, how data
reaches the node, and what may leave the TRE.

To install the node itself, treat it as a **Docker Compose host**:

- The FLIP admin and the TRE operator follow :doc:`onboarding-a-trust`.
- At step 5 of that guide, install the node using :doc:`deploy-flip-node-on-prem`.
- The requirements every node shares are on :doc:`deploy-trust-node`.

.. note::

   TRE deployment is an alternative to on-premise deployment, not a replacement. The
   on-premise model remains the recommended approach where Trust infrastructure and
   governance permit it.

TRE operator responsibilities
=============================

Deploying FLIP inside a TRE involves coordination between the FLIP team and the TRE
operator. The TRE operator is responsible for:

**Data provisioning (one-off, per project)**

- Ingesting the anonymised OMOP dataset and DICOM imaging data into the TRE via the TRE's
  standard SOP (after DAC approval).
- Provisioning an OMOP PostgreSQL database and a PACS instance (e.g. Orthanc) inside the
  TRE, with consistent pseudonymisation so records can be linked across them.

**Compute provisioning**

- Providing a host that meets the `Prerequisites`_ below.
- Creating the writable host paths the FLIP stack expects under ``/opt/flip/``, for certs,
  FL data, OMOP DB volumes, and observability storage. The
  :gh:`on-prem Ansible playbook <trust/deploy/ansible/onprem.yml>` shows the full list.

**Container images**

Everything a trust node runs comes from one registry, the GitHub Container Registry (GHCR),
under ``ghcr.io/londonaicentre/``. Nothing is pulled from Docker Hub.

- FLIP's own images.
- Byte-identical copies of the third-party images (Grafana, Loki, Alloy, XNAT's Docker socket
  proxy, the chart's ``uv`` and ``busybox`` helpers), under ``ghcr.io/londonaicentre/mirror/``
  and pinned by digest in the compose files and the Helm chart
  (:gh:`trust/deploy/mirror-images.manifest`).

Where the TRE lets the FLIP host pull directly (the CREATE TRE does this, for example), its proxy needs the two GHCR
hosts in :ref:`deploy-trust-node-network`. A proxy allowlist works by host name: it cannot be
narrowed to FLIP's packages and admits every public image on GHCR. The control over what the node
runs is the image references themselves, release tags for FLIP's images and digests for the
mirrored ones, not the allowlist.

Otherwise, TREs typically block direct pulls from public registries,
so images have to come in through the TRE's normal file-ingress process, for example as
``docker save`` tarballs loaded with ``docker load``, or through a TRE-internal registry.

.. important::

   The FLIP make targets do not support this today. A production trust always pulls: the
   production compose files name the ``ghcr.io/londonaicentre`` images directly, the trust
   Makefile fixes the registry to GHCR and starts the stack with ``--pull always``. Without a
   route to GHCR, ``up-onprem-trust`` fails even when the images are already loaded. Running FLIP in an
   air-gapped TRE therefore needs site-specific adaptation; agree it with the FLIP team
   before the TRE build starts.

XNAT's plugins are built into the XNAT image, so the node downloads no plugins at start, on Compose or Kubernetes.

**Network policy**

- Allow the outbound connections in :ref:`deploy-trust-node-network`. The Central Hub API
  and the FL server are **separate** hosts, and the FL server must be exempt from TLS
  inspection. The hub's HTTPS may be inspected (see `Networking`_). Once the kit file is on the
  host, ``make onboard-onprem-trust KIT=<CODE>`` probes them from there and prints what it
  cannot reach: run it before and after the firewall change.
- No inbound ports need to be opened on the TRE perimeter.

**Output review**

- Operating the TRE's standard output-checking (airlock) process for the aggregate metrics
  that leave the TRE during federated evaluation.
- Deciding, per project, whether federated training may release model artefacts and on what
  conditions. See `What leaves the TRE, and under what policy`_.

Architecture
============

In the on-premise model, the FLIP node has direct access to the Trust's full OMOP database
and can pull imaging data live from PACS. In the TRE model, the FLIP node operates on a
pre-populated subset of data inside the TRE boundary.

Two communication pathways connect the FLIP node to the Central Hub (hosted on AWS):

1. **Central Hub FLIP API <-> Trust API**: Cohort queries, project creation, imaging project
   management, and status updates.

2. **FL Server <-> FL Client**: Model distribution (for evaluation) and model weight exchange
   (for federated training), orchestrated via the FL framework (e.g. NVIDIA FLARE, Flower).

Both pathways use **outbound-only** connections; the next section explains how.

.. mermaid::
   :caption: A FLIP node in a TRE. Data comes in only through the TRE's own ingress; the node opens every connection
             to the hub.
   :alt: The Trust's data team sends a DAC-approved, anonymised project extract through the TRE's ingress process
         into an OMOP database and a PACS inside the TRE. Inside the TRE, the FLIP node's data-access-api reads the
         OMOP database and XNAT retrieves images from the PACS. trust-api polls the hub's flip-api over HTTPS 443, and
         the FL client connects out to the FL server over TLS. Nothing connects in to the TRE.

   flowchart LR
       SRC[(Trust EHR<br/>and PACS)] -- "DAC-approved extract,<br/>anonymised" --> AIR
       subgraph TRE["TRE boundary"]
           direction TB
           AIR[TRE ingress<br/>process] --> O[(OMOP:<br/>project subset)]
           AIR --> P[(PACS:<br/>project subset)]
           subgraph NODE["FLIP node"]
               direction TB
               TA[trust-api]
               DA[data-access-api]
               X[XNAT]
               FC[FL client]
           end
           DA --> O
           X -- "C-FIND / C-MOVE" --> P
       end
       subgraph HUB["Central Hub"]
           direction TB
           API[flip-api]
           FLS[FL server]
       end
       TA -- "HTTPS 443: polls for work" --> API
       FC -- "TLS: model updates<br/>and metrics" --> FLS

       style HUB fill:#F8EAF2,stroke:#61366E,color:#61366E
       style TRE fill:#EAEDF2,stroke:#2C3E6B,color:#2C3E6B
       style NODE fill:#FFFFFF,stroke:#2C3E6B,color:#2C3E6B

Communication: outbound-only design
-----------------------------------

TREs are "walled garden" environments that block inbound network connections. All
communication from the FLIP node is initiated from inside the TRE outward to the
Central Hub. No inbound ports need to be opened on the TRE side.

**FL Server <-> FL Client**

The FL channel uses a client-pull model. The FL client initiates all communication: it
connects outbound to the FL server, polls for tasks, executes locally, and pushes results
back. The FL server never initiates inbound connections to client sites:

- In NVIDIA FLARE, the FL client sends ``GET_TASK`` requests to the FL server and receives
  tasks in the response, then returns results via ``SUBMIT_RESULT``.

- In Flower (flwr 1.40 and later), each SuperNode is an HTTPS client (HTTP/1.1 over TLS)
  that calls the Fleet API outbound, through the Central Hub's fleet proxy. SuperNodes
  initiate all requests and do not accept incoming connections.

The TRE need only allow outbound TLS to the FL server endpoint: a WebSocket under mutual TLS for
NVIDIA FLARE, HTTPS (HTTP/1.1) for Flower.

**Central Hub FLIP API <-> Trust API**

The Trust API uses an outbound polling model to communicate with the Central Hub. Rather
than the Central Hub pushing requests inbound, the Trust API periodically polls the
Central Hub for new instructions:

- The Trust API calls the Central Hub FLIP API to check for new projects, cohort query
  requests, and status updates.

- When a new project is created on the Central Hub, the Trust API discovers it on its next
  poll cycle and initiates the local workflow (cohort query against OMOP, imaging pull from
  PACS into XNAT).

- Results (cohort statistics, project status) are pushed outbound from the Trust API to the
  Central Hub.

The Trust API makes exactly four calls to the hub, which is the list a TRE's security team needs in
order to allow the hub narrowly (a forward proxy that inspects HTTPS can limit it to these):

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Call
     - What it carries
   * - ``GET /api/tasks/pending``
     - Nothing; the reply lists the trust's pending tasks.
   * - ``POST /api/trust/heartbeat``
     - The trust's health and versions.
   * - ``POST /api/tasks/{id}/result``
     - A task's outcome (status, and errors without patient data).
   * - ``POST /api/cohort/results``
     - Aggregate cohort statistics, released only above the trust's disclosure threshold.

The Trust API polls every few seconds (``POLL_INTERVAL_SECONDS``, default 5). The settings it
polls with, and how the hub authenticates it, are on :ref:`trust-authentication`.

Data flow
=========

The key difference between on-premise and TRE deployment is how data enters the FLIP node.

On-premise data flow
--------------------

1. FLIP user submits a cohort query on the Central Hub.
2. The query is federated to all FLIP nodes.
3. The Trust API queries the full OMOP database and returns aggregated cohort statistics.
4. Once the project is approved by the Data Access Committee (DAC), the imaging API pulls
   DICOMs from the Trust's production PACS into a DICOM staging server (e.g. Orthanc).
5. XNAT pulls from the staging server into a dedicated project, where images can be
   enriched.
6. FL training or evaluation jobs run on the local data.

TRE data flow
-------------

The TRE model splits the workflow into two phases:

**Phase 1: Pre-FLIP (TRE data ingestion)**

Before the FLIP user interacts with the system, the Trust's data team:

1. Estimates the cohort size against the full Trust EHR (outside FLIP).
2. Submits and receives DAC approval for the project.
3. Exports anonymised OMOP records and DICOM imaging data through the TRE's standard
   operating procedure (SOP), including anonymisation and defacing where required (e.g.
   brain CT scans).
4. Loads the anonymised data into:

   - An **OMOP database** inside the TRE.
   - A **PACS instance** (e.g. Orthanc) inside the TRE.

.. note::

   The OMOP database and PACS inside the TRE must use consistent pseudonymisation so that
   clinical records and imaging data can be linked within the TRE.

**Phase 2: FLIP workflow (inside the TRE)**

Once data is loaded, the FLIP workflow proceeds largely as normal:

1. When a FLIP project is created on the Central Hub, the Trust API inside the TRE
   discovers it (via outbound polling) and triggers the local workflow.
2. The FLIP user runs a cohort query. The ``data-access-api`` queries the OMOP database
   inside the TRE. This selects from the pre-loaded project subset, not the full Trust
   population.
3. Once the cohort is selected, XNAT pulls DICOMs from the TRE's internal PACS, using the
   same C-FIND/C-MOVE pattern it would use against a production PACS.
4. The FLIP user submits FL training or evaluation jobs.

.. important::

   In the TRE model, cohort queries operate on a **pre-scoped dataset**. The FLIP user can
   refine and select within the approved data, but cannot discover patients beyond what was
   loaded into the TRE. Cohort size estimation across the full Trust population must happen
   before the DAC application, outside FLIP.

Prerequisites
=============

The TRE must provide the following capabilities.

Compute and software
--------------------

The host must meet the prerequisites of a Docker Compose host
(:doc:`deploy-flip-node-on-prem`). In a TRE you typically install these yourself rather than
with the Ansible playbook:

- Docker Engine (>= 24.0) in swarm mode (XNAT's Container Service runs its jobs as swarm services), and Docker
  Compose (>= 2.40)
- NVIDIA driver (>= 580) and the NVIDIA Container Toolkit, for GPU work
- Python 3.13
- PostgreSQL client libraries (``postgresql-client``)
- Make

A GPU is needed for imaging training at any useful scale; its memory requirement depends on the model
architecture. A CPU-only node (``NUM_AVAILABLE_GPUS=0``) can still run federated evaluation and tabular
training: on 4 CPUs and 8 GB of memory, the spleen evaluation tutorial scored 12 CT studies in about a
minute, using under 1 GB, once its data loader ran in-process. Imaging training on such a node needs the
tutorial's CPU settings (fewer crops per step, no loader workers). Cap the FL client's memory there (a
``mem_limit`` in a compose override; ``docker update --memory`` lasts only until the container is recreated),
so a job that overruns ends itself rather than the node's other services.

**A host where you cannot install software.** Some TREs give the operator Docker but not root, and an
older Python. The FLIP node runs without root (:ref:`onprem-operator-access`): set ``FLIP_UID`` and
``FLIP_GID`` in the kit to your own ids before the first install, not on the command line for some services
only, or the FL client and imaging-api end up under different uids and the client cannot clean the image
cache. The upgrade command (``make upgrade-onprem-trust``) runs its release check through ``uv``, so it fails
on a host without ``uv``. There, upgrade by hand: check out the release tag, set ``DOCKER_TAG`` and
``DOCKER_FL_TAG`` in the kit, and pull and recreate the services with ``docker compose`` and the same
compose files and project name the bring-up used. XNAT's in-place upgrade (``make -C trust/xnat
upgrade-xnat``) needs only ``make`` and Docker.

Sample data
-----------

Set ``TRUST_DATA_SEED=false`` in the kit file before the node's first start. Otherwise the node fetches FLIP's
synthetic patients from outside the TRE when it first starts, and loads them into its OMOP database and PACS, where
they answer cohort queries beside the project's extract.

Networking
----------

Settle the questions on :ref:`readiness-network` first. Then allow the outbound connections
in :ref:`deploy-trust-node-network`. No inbound connections are needed.

The FL connection goes direct, not through an inspecting proxy (see below). Production kits dial 8002. If
the TRE's firewall passes TLS only on 443, the FLIP team admits the node's address on production's 443
listener and the kit file sets ``FL_EDGE_PORT_OVERRIDE=443``. If it opens 8002 and not 443, set
``FL_EDGE_PORT_OVERRIDE=8002``, so the node stays on 8002 if the hub's default moves. Hub tooling never
overwrites that key.

The hub's HTTPS can go through a proxy that inspects it. Such a proxy re-signs each response with a
certificate from the institution's own CA, which the TRE host trusts and a container does not. On a Docker
Compose node, set ``SITE_CA_BUNDLE`` in the kit file to the host's CA bundle: trust-api, the only container
that calls the hub, then verifies the hub against it (:ref:`onprem-forward-proxy`). Nobody issues a
certificate for FLIP. A Kubernetes node has no such setting yet.

The two FL frameworks look different on the wire:

- **Flower**: the SuperNode speaks plain HTTPS (HTTP/1.1).
- **NVIDIA FLARE**: the client opens a WebSocket under mutual TLS (FLARE's ``http`` driver,
  which FLIP's kits are provisioned with). It starts as an ordinary HTTP/1.1 request, then upgrades.

An appliance that classifies traffic by port and protocol sees both as TLS on a non-default
port. An appliance that understands only HTTP/1.1 can tell them apart only by decrypting the
traffic, and decryption breaks the FL connection on any port.

Data
----

- An **OMOP database** (PostgreSQL) pre-populated with the project's anonymised clinical
  data, in the ``omop`` schema.
- A **PACS instance** (e.g. Orthanc) pre-populated with the project's anonymised DICOM
  imaging data.
- Consistent pseudonymisation between the two, so they can be linked within the TRE. The
  link is the **accession number**, and pseudonymisation must change it in both or neither.

The schema and accession-number rules are the same as for any node; see "Trust data" on
:doc:`deploy-trust-node`.

Observability
-------------

FLIP deploys a log-aggregation stack (Grafana Alloy, Loki, Grafana) alongside the Trust
APIs. **The stack runs entirely inside the TRE boundary**: no log data is sent to the Central
Hub. See
:doc:`/components/component-logging-stack` for configuration, ports, and persistent volumes.

On AzureTRE
-----------

FLIP has not yet been deployed on an `AzureTRE <https://github.com/microsoft/AzureTRE>`_. These notes come from
reading AzureTRE v0.29.1 (September 2026) and cover what differs from the requirements above.

- **The host comes from a template you register.** A workspace runs only what a registered template deploys, and
  FLIP does not ship one. The nearest starting point is AzureTRE's Guacamole Linux VM user resource
  (``templates/workspace_services/guacamole/user_resources/guacamole-azure-linuxvm``), which already installs
  Docker from cloud-init on Ubuntu 22.04; a workspace service of its own is the longer-lived option. FLIP's Azure
  VM Terraform (:doc:`deploy-flip-node-azure`) does not drop in, because it creates its own network and kit drop.
- **Open the FL port at both layers.** A workspace's network security group allows outbound internet traffic on
  443 only. The FL port (8002 on production, 8003 on staging) needs an outbound NSG rule, unless the node dials
  production's 443 listener. Either way the FL endpoint needs a firewall rule. The firewall runs no DNS proxy, so
  that rule names the FL endpoint's fixed IP addresses, not its hostname.
- **Allow the HTTPS hosts in the firewall.** Add the 443 hosts from :ref:`deploy-trust-node-network` as rules in
  the template's ``pipeline`` section (AzureTRE's
  `firewall rules guide <https://github.com/microsoft/AzureTRE/blob/main/docs/tre-workspace-authors/firewall-rules.md>`_).
  The shared Nexus mirror proxies Docker Hub but not GHCR, so ``ghcr.io`` and
  ``pkg-containers.githubusercontent.com`` need rules of their own.
- **Agree the FL channel alongside the airlock.** The airlock is AzureTRE's route for data in and out, with human
  approval. Model updates over the FL port do not pass through it, so agree the egress policy first (see
  `What leaves the TRE, and under what policy`_). Federated evaluation, which returns metrics only, is the easier
  start.
- **Bring FLIP's own data services.** AzureTRE's OHDSI service runs ATLAS against Azure Synapse, and its health
  services deploy the Azure DICOM service, which speaks DICOMweb. FLIP needs PostgreSQL with an ``omop`` schema
  and a PACS it can query with C-FIND and C-MOVE (`Data`_ above), so load the project extract into the node's own
  OMOP database and Orthanc.

Use case 1: federated evaluation
================================

Federated evaluation is the most TRE-compatible FLIP workflow. A pretrained model is
distributed from the Central Hub to FLIP nodes for local evaluation, and only **aggregate
metrics** (AUC, Dice scores, sensitivity, specificity, confusion matrices) are returned.

Why evaluation is TRE-friendly
------------------------------

- **Model ingress**: The pretrained model file is sent from the FL server to the FL client
  inside the TRE. TREs routinely handle data ingress.

- **Metrics-only egress**: Only aggregate evaluation metrics leave the TRE. No model
  weights or other model artefact leave, so the disclosure risks specific to model artefacts
  do not arise. The metrics are standard summary statistics that TRE output-checking
  processes (airlocks) are designed to review.

- **Single egress event**: Unlike training, which requires iterative weight exchange across
  many rounds, evaluation produces a single set of results that can go through standard TRE
  output review.

Evaluation data flow
--------------------

1. A pretrained model is uploaded to the Central Hub.
2. The FL server distributes the model to FL clients at each FLIP node (including TRE
   nodes) via the FL framework's evaluation workflow.
3. Each FL client runs inference on local data and computes evaluation metrics.
4. Only the aggregate metrics are sent back to the FL server.

.. note::

   For TRE nodes, the aggregate metrics leaving the TRE should comply with the TRE's
   output-checking policy. Ensure that subgroup analyses on small populations (fewer than
   the TRE's minimum cell count, typically 5-10) are suppressed before egress.

Use case 2: federated training
==============================

Federated training in a TRE involves iterative exchange of model weights between the FL
client (inside the TRE) and the FL server (on the Central Hub). This is more complex from
a governance perspective than evaluation.

Training data flow
------------------

1. The FL server sends the initial global model to all FL clients.
2. Each FL client trains locally for a number of local rounds.
3. The FL client sends updated model weights back to the FL server.
4. The FL server aggregates weights from all clients (e.g. via FedAvg) and distributes the
   updated global model.
5. Steps 2-4 repeat for the configured number of global rounds until convergence.

What leaves the TRE, and under what policy
------------------------------------------

The weights sent back at step 3 above are what this section calls a **model update**: a set of
numbers derived from the local data, not the records themselves. Two things follow, and they
are what a TRE's output-checking policy has to account for:

- An output checker cannot read a model update and judge whether it is safe to release, the
  way they can read a table or a chart.
- A training run produces one update per round (tens to hundreds of them) rather than one
  output per project.

How an output checker should assess a trained model before it leaves a TRE is still being agreed across UK TREs:
`UK TRE federation landscape`_ summarises the consensus work under way.

`SATRE v2.0.1 <https://satre-specification.readthedocs.io/en/v2.0.1/specification.html#satre-3-3-07>`_
addresses this case directly. Requirement **3.3.07** (Mandatory) asks a TRE for a documented
policy covering outputs that cannot be manually checked, and names trained model weights as its
example: the policy "must address whether model artefacts may be exported, and if so, what
technical controls are required before egress is approved". This supersedes the position in
SATRE v1, where declining such egress outright was offered as a complete answer.

FLIP's position, which a TRE operator can adopt or adapt:

- **Federated evaluation releases no model artefact at all.** Only summary metrics leave, and
  they go through your existing output-checking process. Where a project's question can be
  answered by evaluation, this is the path to prefer.

- **Federated training does release model artefacts**, once per round, and is therefore a
  per-project decision taken by the TRE operator together with the Data Access Committee,
  against the controls set out below. It is a decision to be made: neither a blanket
  prohibition nor an automatic approval.

The reason the decision needs controls attached is that a model trained on sensitive records
can retain traces of them. A model update is not equivalent to an aggregate statistic, even
though it looks like a block of numbers.

Controls applied before anything leaves
---------------------------------------

This is the answer to the second half of SATRE 3.3.07: what technical controls apply before
egress is approved. Read the "Who controls it" column closely: some of these are yours to set,
and one of them does nothing until you turn it on.

.. list-table::
   :header-rows: 1
   :widths: 24 14 38 24

   * - What leaves
     - When
     - What constrains it
     - Who controls it
   * - Evaluation results
     - Once per job
     - Aggregate metrics only: accuracy, Dice scores, sensitivity, specificity, confusion
       matrices. Ordinary summary statistics of the kind your output-checking process already
       handles.
     - You, through your existing airlock
   * - Model updates, FLARE backend
     - Every round
     - Each update is reduced before it leaves the node: a share of the values is discarded
       rather than transmitted. FLIP applies this itself, and a job's settings cannot switch it
       off or weaken it. The job's own code runs beside the filter, though, so reviewing that
       code before approval remains the control on what the code does.
     - FLIP, on every training job
   * - Model updates, Flower backend
     - Every round
     - The equivalent protection is part of the application the researcher uploads, so it is
       assured by reviewing that code before approval rather than by the platform. Establish
       which backend your node runs before approving a training project.
     - Project review, not the platform
   * - Model updates, your own site rule
     - Every round
     - **The control you own.** On the FLARE backend a trust can apply its own reduction to
       every update leaving its node. It is set in the configuration file the trust holds
       locally, a job's settings cannot override or weaken it (the job's code is a matter for
       review, as above), and a node whose setting is invalid refuses to start rather than
       sending updates unprotected.
     - You -- **inactive until enabled**
   * - Cohort results
     - On each query
     - Suppressed below a minimum group size that you set locally. The Central Hub cannot
       lower it, and the suppression runs on your own deployment next to the data.
     - You, in your node's configuration
   * - All of the above
     - Continuously
     - The channel is mutually authenticated and outbound-only. The FL client, which runs the
       researcher's code, holds no Central Hub credentials. The node's trust service holds one
       key that works for this trust alone, and a new key can be issued at any time, which
       cuts off the old one.
     - FLIP

.. admonition:: If you permit training, enable your own site control

   The "your own site rule" row is the one item on this page that needs an action from you. On
   the FLARE backend, set the following in your node's kit file and restart the FL clients:

   .. code-block:: shell

      FL_SITE_PRIVACY_POLICY=percentile

   It is not on by default, so a node that has never been configured for it is sending updates
   constrained only by the platform-side reduction. See
   :doc:`../components/component-fl-nets` for the parameters and exact semantics.

What these controls do not do
-----------------------------

State these alongside the controls when you document your policy. They are the residual risks
that a project-specific approval accepts, or mitigates by other means.

- **The reduction applied on the FLARE backend is not differential privacy.** It lowers how
  much any single update reveals, but it adds no calibrated noise, carries no privacy budget,
  and most of each update still leaves the node. Describing it as differential privacy to an
  ethics committee or information governance panel would misstate it. The Flower backend does
  offer a formal mechanism, but its shipped settings are demonstration values rather than a
  defensible privacy budget, and the cumulative cost of repeated rounds is not accounted for.

- **Updates are not hidden from the aggregating server.** FLIP does not implement secure
  aggregation or homomorphic encryption, so the Central Hub sees each contributing node's
  update. The hub is operated by the platform, not by the other participating sites.

- **FLIP does not inspect results on the way out.** Downloading a trained model is restricted
  to authorised users of that project, but no content check is applied at that point.

- **Researcher-supplied training code runs on your hardware and is not sandboxed at runtime.**
  Uploaded files are scanned before use and the container that runs them is hardened, but the
  accepted control for this class of risk is review of the uploaded code. See :doc:`/security`
  for the full reasoning.

.. admonition:: Approving a training project: a checklist

   Where federated training is proposed, agree the following with the FLIP team and record the
   outcome alongside your usual project documentation:

   1. **Confirm evaluation would not answer the question.** If it would, prefer it: it
      releases no model artefact and needs no new policy.
   2. **Enable your own site control** if your node runs the FLARE backend (see above), and
      note the settings you applied.
   3. **Record the decision**: which controls were applied, what was permitted to leave, and
      who approved it. SATRE 3.3.09 points towards keeping this as a structured,
      machine-readable record linked to the released output. FLIP does not yet produce one
      automatically, so this remains a documentation step on your side.
   4. **Agree the artefact plan before the project starts**, as SATRE 3.1.16 recommends: what
      will be trained, whether the result may be exported, and on what conditions.
   5. **Optionally, test the released model.** SACRO-ML (see `UK TRE federation landscape`_) can simulate attacks
      against a trained model after the fact, which some operators use as supporting evidence
      for a release decision.

Differences from on-premise deployment
======================================

.. list-table::
   :header-rows: 1
   :widths: 25 35 35

   * - Aspect
     - On-Premise
     - TRE
   * - OMOP database
     - Live sync from Trust EHR, updated via National Data Opt-Out
     - Pre-populated with anonymised project subset
   * - PACS
     - Trust production PACS (live pull)
     - Orthanc inside TRE, pre-populated with anonymised DICOMs
   * - Cohort query scope
     - Full Trust population
     - Project-specific subset only
   * - Cohort discovery
     - Via FLIP (step 1 of workflow)
     - Outside FLIP, before DAC application
   * - Data freshness
     - Live / near-real-time
     - Snapshot at time of TRE data load
   * - Networking
     - Outbound-only (HTTPS + FL over TLS to Central Hub)
     - Outbound-only (HTTPS + FL over TLS to Central Hub)
   * - Central Hub <-> Trust API
     - Poll (outbound)
     - Poll (outbound)
   * - Evaluation egress
     - Aggregate metrics via FL channel
     - Aggregate metrics via FL channel (TRE airlock review)
   * - Training egress
     - Model updates via FL channel
     - Model updates via FL channel (**per-project approval; see the egress policy above**)
   * - GPU access
     - Trust-managed DGX / GPU servers (NVIDIA driver >= 580)
     - TRE-provided GPU compute with NVIDIA Container Toolkit (NVIDIA driver >= 580)

UK TRE federation landscape
===========================

Deploying federated learning across TREs is an active area of development in the UK. The
`DARE UK <https://dareuk.org.uk/>`_
`TREvolution programme <https://dareuk.org.uk/trevolution/enable-federation/>`_
(UKRI-funded, launched 2025)
is developing standardised federation capabilities across UK TREs, including reference
architecture, semi-automated output checking, and federated analysis. TREvolution introduces
**Patterns** and **Weaves**: configurable combinations of analysis type, technology
services, and egress rules. The first Weave is the **Five Safes TES**. It adopts the
`GA4GH Task Execution Service (TES) <https://ga4gh.github.io/task-execution-schemas/>`_
standard as the basis for interoperability, so TREs can receive and execute standardised
workflow tasks through a common API.

Related projects include
`TRE-FX <https://trefx.uk/>`_ (which developed the
`Five Safes RO-Crate <https://trefx.uk/5s-crate/>`_ packaging format for governance metadata
around workflow outputs) and
`SACRO <https://github.com/AI-SDC/ACRO>`_ (which provides semi-automated output checking
tools, including an ML extension for attack simulation against trained models).

HDR UK's webinar `Can the Model Leave the Room? <https://youtu.be/Y39EWYesWeY>`_ (3 Nov 2026, by the SACRO and
SDC-Reboot teams) launched a Delphi consensus on when a trained model may leave a TRE. Its draft, still under
consultation, keeps in models that store training data (such as k-nearest neighbours) and generative models, and lets
models that predict each input independently (regression, classification, segmentation) leave after checks: from
metrics only, through an access-controlled server, to open release with
`SACRO-ML <https://github.com/AI-SDC/SACRO-ML>`_ attack checks and differentially private training. For FLIP,
federated evaluation is the metrics-only case; per-round federated training is not yet covered, and FLARE's update
reduction is not differential privacy (`What these controls do not do`_).

FLIP's TRE deployment model aligns with this direction. As TREvolution matures, its Patterns
framework could formalise different egress rules for different federated workflows (for
example metrics-only for evaluation, against a protected-update rule for training). That
would build on the policy position that SATRE 3.3.07 already establishes.

SATRE v2 also added a **Federation** pillar. Its requirement 5.6.01 asks a federation to agree
one definition of a safe output that every member implements, covering both data moving between
members and results leaving the federation altogether. That is the shape of a FLIP deployment
spanning several TREs, and a useful frame for operators agreeing terms with each other rather
than only with the platform.

GPU resource management
=======================

TRE environments may offer the ability to dynamically provision and release GPU resources
based on workload requirements. Unlike on-premise deployments where dedicated GPU hardware
(e.g. DGX systems) is always available, cloud-based TREs can scale GPU compute on demand.

FLIP's architecture supports this: some trust-side services (e.g. the ``data-access-api``
for OMOP queries) do not require GPU, while the FL client only needs GPU resources during
active training or evaluation jobs. TRE operators may wish to:

- Provision GPU instances only when FL jobs are scheduled, and release them between jobs.
- Periodically re-evaluate GPU resource allocation based on model size, training duration,
  and concurrent workload.
- Use spot/preemptible GPU instances for evaluation jobs (which can be restarted) and
  reserved instances for training jobs (which benefit from continuity).

The FLIP Docker Compose configuration separates GPU-dependent services (FL client) from
non-GPU services (Trust API, data access API, XNAT), making it straightforward to run
them on different compute tiers within the TRE.
