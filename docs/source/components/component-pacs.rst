.. _flip-pacs:

####
PACS
####

The Picture Archiving and Communication System (PACS) is the clinical system that stores a trust's imaging. FLIP
holds no copy of it. Imaging is retrieved from the trust's own PACS on demand, only for studies in an approved
project's cohort, and lands in that trust's :doc:`XNAT <component-xnat>`.

This page is for the operator deploying a trust node and for the trust's PACS and network teams. It covers how
retrieval works, what each side configures, and how to check the connection.

.. contents:: On this page
   :local:
   :depth: 1

DICOM networking in brief
=========================

Three ideas are enough to follow the rest of the page.

**AE title.** A DICOM system's name on the network, at most 16 characters. A connecting system announces "I am *X*,
calling *Y*". The receiver checks that *Y* is its own name and that *X* is one it accepts. The IP and port are
configured alongside the AE title, not derived from it.

**SCU and SCP.** Client and server. An SCU (Service Class *User*) opens connections; an SCP (Service Class
*Provider*) listens for them. XNAT is an SCU when it queries the PACS and an SCP when it receives the images.

**The four operations**, in the order FLIP uses them:

.. list-table::
   :widths: 15 55 30
   :header-rows: 1

   * - Operation
     - What it does
     - Direction
   * - ``C-ECHO``
     - A DICOM ping. Confirms two systems can reach and accept each other
     - either way, for testing
   * - ``C-FIND``
     - Search — "which study has accession number ABC123?"
     - XNAT to PACS
   * - ``C-MOVE``
     - "Send that study to the system called ``FLIP_XNAT``"
     - XNAT to PACS
   * - ``C-STORE``
     - The image transfer itself
     - **PACS to XNAT**

.. important::

   **C-MOVE does not return the images on the connection that asked for them.** XNAT names a destination. The PACS
   looks that name up in its *own* table and opens a **new connection in the opposite direction** to deliver the
   study. Each of these consequences has broken a real integration:

   * The destination must be registered on the PACS in advance. It cannot deliver to a name it does not know.
   * The AE title and port XNAT advertises must match that registration exactly. XNAT rejects an association
     addressed to another name, and its query-retrieve plugin will not issue a C-MOVE to a destination that is not
     one of its own receivers.
   * The return connection needs its own firewall rule. Every other FLIP connection is outbound, so this one is easy
     to miss.

How retrieval works
===================

FLIP **pulls**: the PACS is never set up to push into XNAT. XNAT's
`DICOM Query-Retrieve (DQR) plugin <https://wiki.xnat.org/xnat-tools/dicom-query-retrieve-plugin>`_ does the
retrieval, driven over REST by the trust's imaging API when the project's XNAT project is created:

1. The trust's data access API returns the **accession numbers** of the cohort frozen when the trust approved the
   project, and nothing else. Each study is named once, even when the cohort has one row per series.
2. For each accession number, XNAT sends a **C-FIND** to the PACS at STUDY level, matching on Accession Number
   ``(0008,0050)``, to find the Study Instance UID. An accession number that matches no study, or more than one, is
   skipped.
3. The imaging API queues **one import request** for all the studies found. DQR works through it during the PACS's
   availability window, sending a **C-MOVE** that names XNAT itself as the destination.
4. The PACS **C-STOREs** each study back to XNAT's DICOM receiver. XNAT's site-wide anonymisation script runs on
   receipt, and the session goes straight into the project's archive.

Only accession numbers in an approved project's cohort are ever requested. There is no standing forward rule and no
bulk transfer.

.. important::

   Step 4 is a connection **from the PACS to XNAT**. Without a firewall rule for it, queries succeed but retrievals
   time out without an error.

.. warning::

   The anonymisation script is based on the DICOM PS3.15 Basic Profile but does not conform to it, and has only been
   run against synthetic data. Read its limits (nested UIDs, burned-in annotation, faces) in
   :ref:`DICOM Anonymization <dicom-anonymization>` before connecting a real PACS.

What the PACS team must register
================================

The PACS team registers FLIP's XNAT as a DICOM node, allowed to:

* send **C-FIND** (Study Root query/retrieve) as an SCU;
* be a **C-MOVE destination**, so retrieved studies can be returned to it;
* send and answer **C-ECHO**, for testing in both directions.

FLIP supplies its own AE title, host and DICOM port for the registration. In return, ask the trust for the items
below. The first three are needed before anything can be configured; the rest are the questions that most often
turn out to matter.

.. list-table::
   :widths: 32 68
   :header-rows: 1

   * - What to ask for
     - Why it matters
   * - AE title, host/IP and query/retrieve port of the PACS
     - The details XNAT dials. The port must be reachable from the XNAT container
   * - Whether C-MOVE is served by a **different AE** to the query service
     - Some PACS separate the query and retrieve roles; if so, both must be known
   * - The **AE title and every address the PACS sends C-STORE from**
     - FLIP's receiver accepts only these when ``PACS_STORE_SENDERS`` is set (see `Restricting who may send`_).
       They are often not the query AE title or host. A clustered PACS sends from whichever of its nodes is active,
       so ask for the address of every node: the firewall rule and the allow-lists need them all
   * - Confirmation that STUDY-level matching on Accession Number ``(0008,0050)`` is supported
     - This is the only key FLIP queries by. Without it, nothing resolves
   * - Whether relational queries / extended negotiation are supported
     - Enabled by default; a PACS that does not support it rejects the association, and needs
       ``PACS_SUPPORTS_EXTENDED_NEGOTIATIONS=false``
   * - The transfer syntax studies will be sent in
     - Compressed or transcoded data still has to be readable by XNAT once archived
   * - Any per-connection or per-session limit on how much may be retrieved
     - A production PACS may refuse further associations after a certain volume; see
       `Scheduling and throughput`_
   * - Whether DICOM TLS is required
     - FLIP does not currently support TLS on the DIMSE connection, so this needs to be established
       before committing to a design
   * - Which port they want used for bulk retrieval
     - A port already used for teleradiology may be configured for single studies rather than the
       sustained retrieval FLIP performs

.. tip::

   A trust PACS has many AE titles configured, so choose one that names the platform, for example ``FLIP_XNAT``. It
   must be the same on both sides: the PACS opens the C-STORE with the AE title it has registered, and XNAT's
   receiver rejects any other.

.. note::

   **Start the registration early.** The PACS team often cannot add a node on their own. Depending on how the PACS
   is managed, they may need to raise a call with the supplier to enable the connection and issue credentials. This
   usually sets the lead time.

   If FLIP has been connected to this PACS before, ask for old FLIP or XNAT node entries to be removed at the same
   time. A retrieval addressed to a stale entry for a decommissioned host goes nowhere, without an error.

.. _pacs-network-request:

What the network team must open
===============================

Two rules, both inside the trust's network. Neither opens anything to the internet. A node on the same network
segment as the PACS may need neither. A node in a segregated zone, such as a research enclave, needs both, each as
a change on the trust's firewall.

The table below is the request to hand to the network team, with the site's own values filled in:

.. list-table::
   :widths: 6 24 24 14 32
   :header-rows: 1

   * - Rule
     - Source
     - Destination
     - Port
     - Purpose
   * - 1
     - The address XNAT's connections leave the node from
     - The PACS's query/retrieve host
     - TCP, the PACS's query/retrieve port
     - XNAT asks the PACS for a study (C-ECHO, C-FIND, C-MOVE)
   * - 2
     - **Every** address the PACS sends from
     - The address of the node's DICOM receiver
     - TCP, the receiver's port (8104 by default)
     - The PACS returns the study on a new connection (C-STORE)

- **Give addresses, not ranges.** A rule for the PACS's whole subnet admits every other system on it.
- **Rule 2 lists every sending node.** A rule for only the node that answered the first test works until the PACS
  fails over to another.
- **Say what the traffic is for.** A network team will usually need a written justification before raising the
  change: the project, that the node only requests studies of an approved cohort by accession number, and that both
  ends are inside the trust.
- **Allow for the lead time.** A firewall change goes through the trust's change process and is applied in a
  scheduled window, so it can take weeks from the request. Ask at the same time as the PACS registration.

On Kubernetes each rule also needs its entry in the site's values (:ref:`deploy-trust-node-internal-rules`).

Example: Sectra PACS
====================

These values show the shape of the exchange with a Sectra PACS. **They are examples, not defaults**: each trust
supplies its own.

From the trust's PACS team:

.. code-block:: text

   Query/Retrieve node (PACS)
     AE Title:  QR_SCP_EXAMPLE
     IP:        10.0.0.10
     Port:      8059

From FLIP, to register on the PACS as a destination:

.. code-block:: text

   Destination node (FLIP XNAT SCP receiver)
     AE Title:  FLIP_XNAT
     IP:        10.0.0.20
     Port:      8104

Firewall rules, in both directions:

.. list-table::
   :widths: 40 20 40
   :header-rows: 1

   * - Connection
     - Direction
     - Purpose
   * - XNAT host → PACS query/retrieve port
     - Outbound
     - C-ECHO, C-FIND, C-MOVE requests
   * - PACS → XNAT host DICOM port
     - **Inbound**
     - C-STORE of the retrieved studies

.. important::

   If the PACS is vendor-managed, opening the trust's own firewall may not be enough. The vendor may run a separate
   firewall that must also allow the connection; raise it through the trust's service desk as a request to the PACS
   supplier.

Configuring FLIP
================

These are FLIP's own settings. The operator deploying the trust node sets them: in the trust's kit file for a
Compose deployment, or in the Helm values for Kubernetes. The PACS team supplies the values (see
`What the PACS team must register`_), not the settings themselves.

.. important::

   The defaults below describe the **mocked PACS that ships with FLIP for development**. Replace every one with the
   real details when connecting to a trust PACS.

.. list-table::
   :widths: 25 22 33 20
   :header-rows: 1

   * - Kit setting
     - Helm value
     - Description
     - Development default
   * - ``XNAT_AETITLE``
     - ``xnat.web.dicomAet``
     - XNAT's own AE title, used for the DICOM receiver, the DQR calling AE and the C-MOVE destination
     - ``FLIP_XNAT``
   * - ``XNAT_PORT``
     - ``xnat.web.dicomPort``
     - DICOM receiver port
     - ``8104``
   * - ``PACS_AETITLE``
     - ``pacs.aeTitle``
     - AE title of the trust PACS
     - ``ORTHANC``
   * - ``PACS_HOST``
     - ``pacs.host``
     - Hostname or IP of the trust PACS
     - ``orthanc``
   * - ``PACS_QR_PORT``
     - ``pacs.qrPort``
     - Query/retrieve port on the trust PACS. Must be reachable *from the XNAT container*; this is not a
       host-published port
     - ``4242``
   * - ``PACS_STORE_SENDERS``
     - ``pacs.storeSenders``
     - Who may C-STORE into XNAT's receiver: comma-separated ``AE@IP``, IP/CIDR or AE title entries (see
       `Restricting who may send`_)
     - empty: any sender
   * - ``XNAT_WEB_PORT``
     - none (Compose only)
     - Host-published port for XNAT's web UI and REST API, over HTTPS (the site's certificate from
       ``WEB_TLS_CERT_FILE`` and ``WEB_TLS_KEY_FILE``, else a self-signed one). Unrelated to DICOM, but it must differ from
       ``XNAT_PORT`` because a real PACS's receiver is host-published too. The deploy refuses a collision, with
       the mocked PACS as well
     - none; every kit must set it (``8105`` in the kit template)
   * - ``PACS_SUPPORTS_EXTENDED_NEGOTIATIONS``
     - ``pacs.supportsExtendedNegotiations``
     - Whether the PACS supports relational queries / extended negotiation. A capability of the PACS, not a
       preference (see the table above)
     - ``true``
   * - ``PACS_AVAILABILITY_DAYS`` / ``_START`` / ``_END``
     - ``pacs.availability.days`` / ``.start`` / ``.end``
     - When retrieval may run: days as a comma-separated list (``MONDAY`` to ``SUNDAY``, in capitals), and a daily
       window whose start is before its end (see `Scheduling and throughput`_)
     - all week, ``00:00``–``24:00``
   * - ``PACS_THREADS`` / ``PACS_UTILIZATION_PERCENT``
     - ``pacs.availability.threads`` / ``.utilizationPercent``
     - How hard to drive the PACS during that window
     - ``1`` / ``100``
   * - ``DQR_MAX_PACS_REQUEST_ATTEMPTS`` / ``DQR_RETRY_WAIT_SECONDS``
     - ``pacs.dqr.maxRequestAttempts`` / ``.retryWaitSeconds``
     - How many times, and how far apart, to retry a study the PACS did not deliver
     - ``100`` / ``300``
   * - ``PACS_ADDITIONAL``
     - ``pacs.additional``
     - More PACS registered beside the one above; see `More than one PACS`_
     - none

.. seealso::

   :gh:`trust/xnat/README.md` (PACS configuration) for every PACS setting and how a configure run applies them.

Exposing the DICOM receiver
===========================

The PACS must be able to reach XNAT's DICOM receiver. How the receiver is exposed depends on the deployment.

.. warning::

   **Use the same DICOM port number everywhere:** the port XNAT binds, the port on its receiver, the port advertised
   as the C-MOVE destination, and the port the PACS connects to. DQR matches the C-MOVE destination to a receiver by
   exact AE title and port, so any translation between these layers breaks retrieval.

Compose
-------

The receiver is **published on the host only when the kit names a real PACS**: ``PACS_HOST`` set to anything but
``orthanc``, the same test the Helm chart applies. A trust on the mocked PACS publishes no DICOM port; Orthanc reaches
the receiver over the container network. ``XNAT_WEB_PORT`` and ``XNAT_PORT`` must still differ on every kit, so a
trust can move to a real PACS without reallocating ports.

Trusts on FLIP v0.6.0 to v0.16.2 published the receiver whatever the PACS. A trust on the mocked PACS stops publishing
it at its next upgrade.

Where it is published, the publication binds **every interface** of the host, not just loopback, and a host firewall
rule does not close it: XNAT runs in a Docker container, and Docker forwards a published port before the host
firewall sees the traffic. Restrict the port to the PACS's sending addresses on the network the host sits on.

The receiver is published as an ordinary Compose port, straight from the node, so XNAT sees each sender's real
address and ``PACS_STORE_SENDERS`` can restrict by it.

.. warning::

   **We recommend Kubernetes, not Compose, for a trust with a real hospital PACS.** On Compose the only controls on
   the DICOM port are the network in front of the host and XNAT's sender whitelist; the chart adds a NetworkPolicy
   that the deploy refuses to leave open.

Kubernetes
----------

These Helm values are closed by default (a ``ClusterIP`` Service and empty rule lists):

.. code-block:: yaml

   xnat:
     web:
       # The DICOM receiver has its own Service (xnat-web-dicom). Exposing it never exposes the
       # web console, which stays ClusterIP.
       dicomService:
         type: NodePort
       # A fixed port gives the PACS a stable destination. It must be inside the API server's
       # --service-node-port-range. If you cannot widen that range, use type: LoadBalancer and omit this.
       dicomNodePort: 8104

   networkPolicies:
     # The C-STORE return leg. Scope it to the PACS itself, never the whole trust network.
     allowedIngressCIDRsWithPorts:
       - cidrs: ["10.0.0.10/32"]
         port: 8104
     # The outbound query. Without it, C-FIND never leaves the cluster.
     allowedEgressCIDRsWithPorts:
       - cidrs: ["10.0.0.10/32"]
         port: 8059

When ``pacs.host`` names a real PACS (anything but the mocked ``orthanc``), the chart refuses to render a
configuration that would leave either direction closed or the inbound path too wide:

- ``dicomService.type`` left at ``ClusterIP``, or ``NodePort`` without ``dicomNodePort``;
- no egress rule to the PACS's query/retrieve port;
- no ingress entry on ``xnat.web.dicomPort`` (the failure where queries succeed and retrievals time out);
- an ingress entry for ``0.0.0.0/0``.

On every install it also refuses an externally exposed web console (``xnat.web.service.type`` other than
``ClusterIP``): browsers reach XNAT through ``web-proxy`` (``webProxy.listeners.xnat``).

It also refuses any ingress entry with no ``port``, which Kubernetes reads as *all* ports.

The ingress ``port`` is the pod's container port (``xnat.web.dicomPort``, default 8104), not ``dicomNodePort``: a
NetworkPolicy matches after the node has translated the NodePort back.

.. note::

   Setting ``dicomService.type`` to ``NodePort`` or ``LoadBalancer`` also sets ``externalTrafficPolicy: Local`` on
   that Service. Under the default ``Cluster`` policy, the node rewrites the PACS's source address before the pod
   sees it, so the ingress rule would never match and the C-STORE would be dropped.

   ``Local`` keeps the source address only behind a pass-through load balancer (MetalLB, an AWS NLB). A proxying
   load balancer rewrites it regardless, so scope the rule to the proxy's address instead. ``Local`` also means only
   nodes running the pod answer, which suits the single-pod trust deployment.

Restricting who may send
------------------------

DICOM networking carries no authentication, and XNAT archives what its receiver accepts. ``PACS_STORE_SENDERS``
(``pacs.storeSenders`` on Helm) turns on XNAT's sender whitelist, so only the listed senders can store. Each entry is
one of:

- ``AE@IP``: that AE title, from that address or CIDR. **Use this form.** It is the only one that restricts both
  who the sender claims to be and where it connects from;
- an IP address or CIDR: any AE title from that address;
- an AE title alone: from anywhere. The sender chooses its own AE title, so this guards against a misdirected
  sender, not a deliberate one.

For example, ``PACS_STORE_SENDERS=PACSSTORE@10.0.0.10``. Unset or empty, the whitelist is off and any sender that
reaches the port can store. On a real-PACS trust the onboarding checklist warns about that, and about any entry that is
an AE title alone.

To apply a changed list:

- **Compose:** ``make -C trust/xnat upgrade-xnat KIT=<CODE> HUB=<hub>``. XNAT reads the list from its container's
  environment, which only a redeploy of its stack changes, so re-running the configure step alone keeps the old list.
  The upgrade keeps XNAT's data.
- **Kubernetes:** ``helm upgrade`` with the new ``pacs.storeSenders``. The XNAT init job applies it. Give several
  entries as a list in a values file, or ``--set 'pacs.storeSenders={A@10.0.0.10,B@10.0.0.11}'``: in a plain
  ``--set``, Helm reads a comma as the start of another key.

The whitelist covers every sender, so a test C-STORE from the trust's own Orthanc is refused too. While it is on, the
checks that send one against the deployed trust skip it and say why: ``smoke-cstore`` and ``selftest`` on Kubernetes,
and ``smoke-cstore`` on Snowflake. Verify the DICOM path by importing one study from the PACS instead.

.. warning::

   **Use the AE title and address the PACS stores from.** These are often not ``PACS_AETITLE`` or ``PACS_HOST``,
   which answer queries. A wrong list rejects the PACS's own C-STORE: queries succeed and retrievals time out, with
   nothing logged on the PACS side. After setting it, import one study (see `Verification`_).

The whitelist is a second layer, not a replacement for restricting ``XNAT_PORT`` on the network to the PACS's
sending addresses.

.. note::

   An address entry only works where XNAT sees the PACS's own address. FLIP arranges that on Compose (a port published
   straight from the node) and Kubernetes (``externalTrafficPolicy: Local``). It has not been checked for a Snowflake trust: before
   relying on an IP entry there, send one study and read the sender address in XNAT's ``received.log``.

Scheduling and throughput
=========================

A production PACS may limit how much can be retrieved before it refuses further connections, and bulk retrieval
competes with clinical use. Agree a retrieval schedule with the trust's PACS manager, then set it in FLIP:

- ``DQR_MAX_PACS_REQUEST_ATTEMPTS`` / ``DQR_RETRY_WAIT_SECONDS`` control how failed studies are retried;
- ``PACS_AVAILABILITY_DAYS`` / ``_START`` / ``_END``, ``PACS_THREADS`` and ``PACS_UTILIZATION_PERCENT`` set the
  days, a daily window, a thread count and a utilisation percentage.

The Helm equivalents are in `Configuring FLIP`_.

If the trust has a test or pre-production PACS, connect FLIP to that first. This is usually a separate service
request.

.. important::

   **The kit sets the schedule.** Every configure run (bringing XNAT up or upgrading it, or ``helm upgrade``) makes
   the registered PACS's schedule match the kit. A change made on XNAT's DQR administration page is reverted, and the
   log names what it replaced. Put the window agreed with the PACS manager in the kit.

.. warning::

   **A window cannot cross midnight.** DQR would run a ``19:00``–``07:00`` window inverted, during the day, so FLIP
   refuses it. For out-of-hours retrieval use ``19:00``–``24:00``, ``00:00``–``07:00`` or whole days.

More than one PACS
==================

A trust can have two image sources at once. For example, XNAT queries the hospital PACS directly, and the PACS
vendor's anonymise-and-export tool also fills an Orthanc inside the trust, which XNAT can retrieve from. XNAT can hold
a registration for each, and exactly one of them is the **default**.

- The settings in `Configuring FLIP`_ describe the default PACS. **Every retrieval uses the default.** A trust with
  one PACS sets nothing else and is unaffected.
- ``PACS_ADDITIONAL`` (Compose kit) or ``pacs.additional`` (Helm values) lists the others. Each is registered in
  XNAT, kept in step with the list on every configure run, given its own availability schedule, and pinged for the
  trust's health. Nothing is retrieved from it.
- A registration that is neither the default nor in the list is removed on the next configure run, as before.

Use it to prepare a second source before switching to it, or to keep the first one registered after a switch. **To
change a trust's source, exchange the two sets of values**: the entry in the list takes the default PACS's values and
the default settings take the entry's. Both registrations keep their XNAT ids and the default flag moves. A label left
in place moves to the other registration: ``PACS_LABEL`` (Helm ``pacs.label``) labels whichever registration is the
default, and an entry's label the one the entry describes. Exchange the labels as well to keep each one where it is.
Choosing a PACS per project is not available (`issue 2343 <https://github.com/londonaicentre/FLIP/issues/2343>`_).

Each entry needs a ``name``, ``aeTitle``, ``host`` and ``qrPort``. ``label`` (the name when left out),
``supportsExtendedNegotiations`` (``true``) and ``availability`` (all week, all day, one thread, 100%) are optional,
with the meanings and rules of the default PACS's settings. An entry cannot be marked as the default, and a name, a
label, or an AE title, host and port that appears twice is refused before XNAT is changed, as is a label over 100
characters (XNAT's limit, ``PACS_LABEL`` included). XNAT keeps one PACS per label, so the labels must also differ from
the default PACS's (``PACS_LABEL``, Helm ``pacs.label``); an entry without a label is labelled with its name.

On Kubernetes, in the values file:

.. code-block:: yaml

   pacs:
     host: orthanc              # the default PACS: every retrieval uses it
     aeTitle: ORTHANC
     qrPort: 4242
     additional:
       - name: hospital
         aeTitle: HOSPITAL_PACS
         host: pacs.example.org
         qrPort: 104
         availability:
           days: MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY
           start: "19:00"
           end: "24:00"

On Compose, the same list as JSON on one line of the kit file, applied with
``make -C trust/xnat upgrade-xnat KIT=<CODE> HUB=<hub>``:

.. code-block:: bash

   PACS_ADDITIONAL=[{"name":"hospital","aeTitle":"HOSPITAL_PACS","host":"pacs.example.org","qrPort":104}]

.. note::

   - XNAT has one DICOM receiver, so every PACS registers the same XNAT AE title and port as its destination (see
     `What the PACS team must register`_).
   - XNAT must reach each PACS's query/retrieve port. On Kubernetes add an egress rule for each
     (``networkPolicies.allowedEgressCIDRsWithPorts``); the chart checks it only for the default PACS.
   - Only the default PACS stores into XNAT, so the rules in `Exposing the DICOM receiver`_ and
     `Restricting who may send`_ follow the default PACS. Review both when the default changes.
   - The hub's Connection Status page shows the default PACS. The trust also reports each other registered PACS in
     its health snapshot, as ``dicom-<XNAT id>``, pinged separately: one that does not answer is reported down and
     does not change the default PACS's status.

Switching the default for a while
---------------------------------

The exchange works both ways, so a trust can retrieve from its other source for a while and then go back: exchange
the two sets of values and apply them, and when done exchange them back and apply again. Each time:

- **Exchange the schedule too.** The default PACS's schedule is ``PACS_AVAILABILITY_*``, ``PACS_THREADS`` and
  ``PACS_UTILIZATION_PERCENT`` (Helm: ``pacs.availability``); an entry's is its ``availability``, all week and all
  day when left out. Exchanging only the AE title, host and port gives the new default the old one's window.
- **Apply with a configure run:** ``make -C trust/xnat upgrade-xnat KIT=<CODE> HUB=<hub>`` on Compose, or
  ``helm upgrade`` on Kubernetes, whose ``xnat-init`` job applies it.
- **Review who may send.** The new default must be allowed to store into XNAT (see the note above).
- **Imports already queued keep their PACS.** imaging-api names the default PACS in each import request when it
  queues it, and DQR retries the request with the same one. The previous default stays registered, so those imports
  still complete while XNAT can reach it within its schedule.

Verification
============

Work outwards from the network layer:

1. **Open a TCP connection to the PACS's query/retrieve port** from where XNAT runs (on Kubernetes, from inside the
   ``xnat-web`` pod), for example ``timeout 15 bash -c '</dev/tcp/<pacs-host>/<port>'``. DICOM runs over TCP, so this
   tests rule 1 of :ref:`pacs-network-request` on its own, before any DICOM setting can confuse the result.
2. **C-ECHO in both directions**: from XNAT to the PACS, and from the PACS to XNAT's AE title and port. From XNAT,
   use ``GET /xapi/pacs/{id}/status`` on its REST API (``{id}`` is the PACS's ID in XNAT), or the **Ping** button
   beside the PACS under *Administer > Plugin Settings > DQR Settings*. Only the PACS team can run the echo towards
   XNAT, and it is the only test of rule 2 short of a retrieval.
3. **Query one accession number**: on XNAT's REST API, ``POST /xapi/dqr/query/studies`` should return the matching
   study. Search by a real accession number: a PACS may answer a wide query, such as a date range alone, with no
   matches.
4. **Import one study**, and check it archives into the expected project with anonymisation applied (see below).
5. **Run a full project import**, watching the import status counts.

What a failure means:

.. list-table::
   :widths: 34 66
   :header-rows: 1

   * - What you see
     - Where to look
   * - The TCP connection or the echo times out
     - A firewall: the trust's (rule 1) or the PACS supplier's own. On Kubernetes, also the chart's egress policy
   * - The connection opens but the association is rejected
     - The AE titles or the port. The PACS does not know the AE title XNAT calls from, or XNAT calls the wrong one
   * - The echo passes but the query returns nothing or is refused
     - The PACS's permissions for this node (C-FIND at STUDY level), extended negotiation
       (``PACS_SUPPORTS_EXTENDED_NEGOTIATIONS``), or the accession number itself
   * - The query finds the study but the import never completes
     - The return leg: rule 2, the list of sending addresses, ``PACS_STORE_SENDERS``, or the destination AE title
       registered on the PACS. The PACS's own log says whether it tried to send

**Importing one study.** Agree one accession number with the PACS manager, ideally a test or phantom study. It is
patient data: keep it out of tickets, chat and notes. Create an XNAT project for the test by hand, apart from any
FLIP project, and decide beforehand whether the study is kept or deleted afterwards. On the project's page, *Import
From PACS* runs the query and the import for that one accession number. Have the PACS team watch their log while it
runs, and note which of their nodes sent the study.

.. important::

   **A passing C-ECHO does not show that a study can be stored.** An echo never reaches XNAT's importer, and it uses
   one PACS node in one direction. The path is proven only when a study has arrived and archived.

.. note::

   XNAT holds its DICOM port while it runs. To test from the command line with a tool such as ``storescp`` on the
   same port, stop XNAT first.

Development: the mocked PACS
============================

FLIP ships an `Orthanc <https://orthanc.uclouvain.be/>`_ DICOM server that stands in for the trust PACS in
development and testing. It is seeded with synthetic studies whose accession numbers match the mocked OMOP database,
so a cohort query resolves to real studies and the whole retrieval path can run without a hospital PACS.

Orthanc is a genuine DICOM node: it answers C-FIND and C-MOVE as a production PACS would and returns studies by
C-STORE. Only the peer differs. That is why the development defaults name it:

* ``PACS_HOST=orthanc``: the container name on the FLIP network
* ``PACS_AETITLE=ORTHANC``: Orthanc's AE title
* ``PACS_QR_PORT=4242``: Orthanc's DICOM port

The one material difference is the network. Orthanc shares the container network with XNAT; a real PACS is outside
it, which is why only a real-PACS trust publishes the receiver on the host (see `Compose`_).

.. note::

   The mocked PACS is for development and testing only. In a trust deployment the imaging comes from the trust's own
   PACS, and Orthanc is either absent or confined to the FLIP node: its DICOM port is not published to the wider
   network, unless a Kubernetes site keeps it as a drop-off point for another system's studies and exposes it with
   ``orthanc.dicomService`` (:doc:`/deploy-flip/deploy-trust-node`).
