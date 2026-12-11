################
Platform support
################

.. contents:: On this page
   :local:
   :depth: 1

**********
Networking
**********

**All trust traffic is outbound.** Trusts poll the Central Hub for tasks over HTTPS (through its load balancer), and
FL clients connect out to the FL server through the hub's network load balancer (NLB). The hub never connects in to a
trust, so trust hosts need no inbound firewall rules or port forwarding from the internet. The one inbound rule, the
PACS return leg, is on the site's own network (see `Firewall rules`_ below).

.. seealso::

   :ref:`security` explains why FLIP is built this way and the wider controls around it.

.. mermaid::
   :caption: FLIP's network paths. The trust opens every connection to the hub; the PACS return leg stays on the
             site's network.
   :alt: In the trust's network, trust-api polls flip-api over HTTPS 443 through the hub's CloudFront and load
         balancer, and the FL client connects to the FL server over TLS through the hub's network load balancer.
         The node pulls its images from ghcr.io over HTTPS 443. XNAT queries the local PACS, and the PACS sends the
         images back to XNAT on the site's network.

   flowchart LR
       subgraph SITE["Trust network"]
           direction TB
           TA[trust-api]
           FC[FL client]
           X[XNAT] -- "DICOM query/retrieve" --> P[(Local PACS)]
           P -- "C-STORE return leg<br/>(the one inbound rule)" --> X
       end
       subgraph HUB["Central Hub (AWS)"]
           direction TB
           EDGE[CloudFront and<br/>load balancer] --> API[flip-api]
           NLB[Network load<br/>balancer] --> FLS[FL server]
       end
       REG[(ghcr.io)]
       TA -- "HTTPS 443: task polling" --> EDGE
       FC -- "TLS: FL edge port" --> NLB
       SITE -. "HTTPS 443: image pulls" .-> REG

       style HUB fill:#F8EAF2,stroke:#61366E,color:#61366E
       style SITE fill:#EAEDF2,stroke:#2C3E6B,color:#2C3E6B

.. _site-to-site-vpn:

Site-to-site VPN
================

Most trusts do not need one: the FL client reaches the hub's FL endpoint over the internet, on 443 where the site's
firewall resets TLS on other ports. Use a VPN if site policy forbids internet egress for the trust's traffic to
the hub. Both legs then run over an IPsec tunnel between the trust's network and the hub's networking account: the FL
client → FL server leg, and trust-api's polling of the hub's API. The tunnel is set up on request, not by default.

Agree these points in one meeting before you start. Each one discovered later costs weeks:

- **Address range.** The tunnel ends in a small dedicated range on the hub side. It is a /24 that must not overlap the
  trust's own ranges, including the NHS network's 10.0.0.0/8.
- **Routing type.** Choose policy-based or BGP. The choice is fixed when the connection is created and cannot be
  changed in place.
- **Pre-shared key.** Exchange it out of band.
- **Cost.** The hub side costs about $140 a month.

When the tunnel is up, the FL client must dial the tunnel's address instead of the public edge. Add a hosts entry for
this, because the name in the kit resolves to the public edge. The tunnel's edge listens on 8002 only, so also set
``FL_EDGE_PORT_OVERRIDE=8002`` in the trust's kit file. Hub tooling never overwrites that key, so the trust keeps
dialling 8002 while new kits default to 443.

trust-api needs a hosts entry too, for the host of ``CENTRAL_HUB_API_URL``, pointing at the same tunnel address on
443. Leave the URL unchanged: the tunnel's edge passes TLS through to the hub, which presents the certificate for its
usual name. On Kubernetes set ``trustApi.hostAliases`` beside ``flClient.hostAliases`` (the upgrade agent takes the
same entries); on Compose add ``extra_hosts`` to trust-api. Until both entries are set the trust has two routes to the
hub, and it shows online while FL is down whenever the tunnel drops. On this route the trust's API calls do not pass
the hub's public edge, so its web application firewall does not see them; the hub's own authentication still applies.
Image and chart pulls from GHCR stay on the internet.

Allow time: the first such tunnel took three months from first configuration to working traffic.

Firewall rules
==============

.. list-table:: Firewall rules
   :header-rows: 1
   :widths: 50 25 25
   :align: center

   * - Description
     - Inbound
     - Outbound
   * - DICOM query/retrieve from the local PACS (XNAT → PACS)
     -
     - local PACS query/retrieve port
   * - DICOM C-STORE return leg (PACS → XNAT)
     - XNAT DICOM port (``XNAT_PORT``, 8104 by default)
     -
   * - Trust → Central Hub task polling (HTTPS)
     -
     - 443
   * - FL client → FL server (via NLB)
     -
     - the kit's ``FL_EDGE_PORT_OVERRIDE``, else ``FL_EDGE_PORT``, else ``FL_SERVER_PORT``: 8002 on production (443
       for a site admitted on the 443 listener), 8003 on staging
   * - Image pulls, OS packages and mock data (hosts in :ref:`deploy-trust-node-network`)
     -
     - 443; 80 for OS packages
   * - Operator access to trust host
     - none (SSM Session Manager on an AWS node; the site's own access elsewhere)
     -

The PACS return leg is the one inbound rule; :doc:`../components/component-pacs` explains it. Port 22 (SSH) is never
opened.

Operator access
===============

On an AWS EC2 node, operators connect through AWS Systems Manager (SSM) Session Manager. To open a shell on the node:

.. code-block:: bash

   make -C trust/deploy/terraform/aws/ec2 shell

XNAT, Orthanc and the trust-api Swagger docs are reachable only through SSM port forwarding, using the
``AWS-StartPortForwardingSession`` document (``aws ssm start-session --document-name AWS-StartPortForwardingSession``).

On-prem and Kubernetes nodes are reached through the site's own access, such as SSH or ``kubectl port-forward``.

Once you reach Orthanc, it asks for a username and password: use ``ORTHANC_USERNAME`` and ``ORTHANC_PASSWORD`` from the
trust's kit file.

*****************
Data and backups
*****************

Types of data
=============

FLIP handles three types of data:

1. **OMOP data** (persistent): the OMOP Common Data Model, covering demographics, diagnoses and imaging details.
2. **XNAT image data**: images retrieved from the Trust PACS, which can be pulled again (a cache), possibly enriched
   locally with segmentations, labels and other annotations, which cannot be recreated.
3. **Log files**: event logs and other records of the system's operation.

.. important::

   **Deleting a project does not delete its XNAT data.** A project delete in FLIP only marks the platform record as
   deleted. The images could be pulled from PACS again, but local enrichment (segmentations, labels, contours,
   annotations) could not, so FLIP leaves the data in place. Removing it is an explicit action by an administrator at
   the Trust.

Backup
======

FLIP does not run scheduled backups of trust data; a trust backs up its data stores with its own tooling and
arrangements. :doc:`admin-backup-and-restore` lists where each deployment shape keeps state, what FLIP can recreate
and what it cannot, and how to restore.

******
Access
******

- A FLIP administrator grants access to FLIP.
- Access is reviewed every year, and dormant accounts are removed.
- Access is role-based, managed through the FLIP UI and API. There are four roles: **Admin**, **Researcher**,
  **Viewer** and **Trust Admin** (a Researcher who also approves or declines projects for one Trust). See
  :ref:`rbac-roles` for what each can do.
