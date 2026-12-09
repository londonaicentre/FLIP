###############
Logging Stack
###############

Every Trust on Docker Compose or Kubernetes runs a logging stack that collects, stores and displays its containers'
logs. The logs never leave the Trust. A Snowflake Trust runs none: its containers' logs go to the account's event
table. This page is for Trust operators and engineers who need to find out what a Trust's services did.

The stack has three layers:

1. **Structured logs** — each Trust API writes one JSON object per log line.
2. **Grafana Alloy + Loki** — Alloy collects the logs of the Trust's own containers and Loki stores them for 30
   days. Only the
   Trust APIs' JSON lines get the ``level``, ``api`` and ``event`` labels.
3. **Grafana** — a web dashboard for querying and viewing the logs.

.. contents:: On this page
   :local:
   :depth: 2

************
Architecture
************

.. code-block:: text

   ┌──────────────┐  ┌──────────────────┐  ┌──────────────┐
   │  trust-api   │  │  data-access-api │  │  imaging-api │
   │  (JSON logs  │  │  (JSON logs      │  │  (JSON logs  │
   │   to stdout) │  │   to stdout)     │  │   to stdout) │
   └──────┬───────┘  └────────┬─────────┘  └──────┬───────┘
          │                   │                   │
          └───────────────────┼───────────────────┘
                              ▼
                      ┌───────────────┐
                      │ Grafana Alloy │  Scrapes Docker logs via socket
                      │ (port 12345)  │  Parses JSON, extracts labels
                      └───────┬───────┘
                              ▼
                      ┌───────────────┐
                      │     Loki      │  Stores logs with labels
                      │  (port 3100)  │  30-day retention
                      └───────┬───────┘
                              ▼
                      ┌───────────────┐
                      │    Grafana    │  Query & visualise
                      │  (port 3000)  │
                      └───────────────┘

Each API writes its logs to standard output, where Docker captures them. Alloy finds the containers through the
Docker socket, parses the JSON and sends the logs to Loki. Grafana reads from Loki through a pre-configured data
source.

The diagram shows a Compose host. On Kubernetes, Alloy reads the pod log files on the node instead (see
`Grafana Alloy`_ below).

*******************
Application Logging
*******************

Log output format
=================

Every log line is a JSON object:

.. code-block:: json

   {
     "timestamp": "2025-06-15T10:23:45.123456+00:00",
     "level": "INFO",
     "api": "imaging-api",
     "logger": "log_config.middleware",
     "message": "Request completed",
     "request_id": "d4e5f6a7-...",
     "event": "request.completed",
     "method": "POST",
     "path": "/download/images/net-1",
     "status_code": 200,
     "duration_ms": 412
   }

Every HTTP request is logged automatically:

- a ``request_id`` is taken from the ``X-Request-ID`` header, or generated, and added to every log line written
  while handling that request;
- start, completion and failure are logged as the events ``request.started``, ``request.completed`` and
  ``request.failed``, with the method, path, status code and duration.

Structured events
=================

Log lines can carry an ``event`` field with a dotted name (for example ``request.completed`` or
``request.failed``), so the same kind of event can be filtered the same way in every service.

``trust-api`` writes one ``task.completed`` line for every task the hub gives the Trust, with the ``task_type``,
the ``task_id``, the FLIP ``project_id``, the ``outcome`` (``ok`` or ``failed``) and ``duration_ms``. It never
holds the task's payload, so no query text and no patient data. The **Activity on this node's data** dashboard is
built from these lines.

.. note::

   **For maintainers:** the three APIs share the ``log_config`` library in ``trust/observability/log_config/``.
   Tag a line with ``logger.info("Project approved", extra={"event": "project.approved", "project_id": pid})``.
   Each service sets it up once at start-up with its own name and its ``LOG_LEVEL`` setting. See the
   :gh:`observability README <trust/observability/README.md>`.

*************************
Infrastructure Components
*************************

Grafana Alloy
=============

Alloy collects container logs through the Docker socket. It:

- collects only the Trust's own containers (its Compose project and its XNAT's), not anything else that runs on
  the same host;
- looks for new containers every 5 seconds;
- labels each log with its Docker ``container``, ``service`` and ``project``;
- parses JSON log lines and turns ``level``, ``api`` and ``event`` into Loki labels, so queries on them are
  fast. ``request_id`` stays in the log body and is not a label.

Its configuration is ``trust/observability/alloy/config.alloy``.

On Kubernetes, Alloy reads the pod log files under ``/var/log/pods`` on the node instead, those of the release's
own namespace only, and labels each log with its ``namespace``, ``pod``, ``container`` and ``service`` (the
container's name, which matches the Compose service's). The JSON parsing is the same.

Loki, Alloy and Grafana are on a network of their own on a Compose Trust, and on Kubernetes a NetworkPolicy lets
only Alloy and Grafana connect to Loki. No other Trust service can read or write the logs.

Loki
====

Loki stores the logs on the local filesystem. Its configuration is ``trust/observability/loki/loki-config.yml``.
Lines leave only when they reach the retention period: Loki's delete API is turned off.

.. list-table::
   :header-rows: 1

   * - Setting
     - Value
   * - Retention period
     - 720 hours (30 days)
   * - Schema version
     - v13 (TSDB)
   * - Storage backend
     - Local filesystem
   * - Index rotation
     - 24 hours
   * - Compaction interval
     - 10 minutes

Grafana
=======

Grafana is the web UI for exploring logs. It starts with a Loki data source and three dashboards already set up,
so no manual configuration is needed, and opens on the **Node overview**. Under Compose it is published on the host's loopback
(``TRUST_BIND_ADDRESS``, default ``127.0.0.1``): open ``http://localhost:3000`` (or ``GRAFANA_PORT``) on the Trust
host, or through an SSH tunnel to it. Sign in as ``admin`` with ``GRAFANA_ADMIN_PASSWORD`` from the Trust's kit file.

On Kubernetes, Grafana has no external address; port-forward it from a machine with cluster access:

.. code-block:: shell

   kubectl -n <namespace> port-forward svc/grafana 3000:3000

Node overview dashboard
-----------------------

The page Grafana opens on. It answers one question for the Trust operator: is the node working?

.. figure:: ../assets/logging/node-overview.png
   :alt: The Node overview dashboard: four status tiles, a table of services, errors per hour and contact with the hub.
   :width: 100%

   The Node overview, on a development Trust.

- **Hub** — green while the hub has answered the node in the last two minutes.
- **Failed health checks** — the node checks its own services every few seconds (the image service, the data
  service, XNAT, the PACS and the database). The tile counts the checks that failed in the last five minutes and
  is green at none.
- **Services** — one row per service, with its lines in the last five minutes and its errors in the last hour.
  **Quiet** means no lines for five minutes: normal for an idle service, and what a stopped one looks like.
- **Errors per hour, by service** — a dashed line marks each time the node's hub link started, so errors that
  follow an upgrade or a restart are easy to tell from the rest.
- **Contact with the hub** — a gap in the green bars is time the node could not reach the hub.
- **Latest errors** — the lines themselves, newest first, to copy into a report to FLIP.

.. figure:: ../assets/logging/node-overview-services.png
   :alt: The Services table: each service with its lines in the last five minutes and its errors in the last hour.
   :width: 70%

   The Services table, sorted by errors.

Activity dashboard
------------------

**Activity on this node's data** shows what the hub and the federated-learning runs did here: by default over the
last seven days, and at most over the 30 days the logs are kept.

.. figure:: ../assets/logging/node-activity.png
   :alt: The activity dashboard: counts of tasks and training runs, a table of tasks from the hub and a table of runs.
   :width: 100%

   Activity on this node's data, after one project's lifecycle on a development Trust.

- **What the hub asked this node to do** — one row per task: cohort queries, imaging project set-up, study
  imports and the rest, each with its FLIP project, whether it was done, and how long it took. A cohort query the
  node refused counts as failed.
- **Training runs** — a started and an ended row per run, with the exit code. On a Trust whose federated-learning
  backend is NVFLARE; a Flower Trust shows none.
- **Approved study lists served, by project** — how often the image service or a training run asked for a
  project's approved studies, and how long the list was. The data stays on the node.
- **Refusals** — what the node declined to do, why, and how many times.

Tasks appear from the release that added the ``task.completed`` line; earlier ones are not shown.

.. note::

   Both dashboards read ``INFO`` lines: the hub contact tile, the task tables and the training runs. They need
   ``TRUST_LOG_LEVEL=INFO``, which is the default. At ``WARNING`` the hub tile shows **No contact** on a healthy
   node and the activity tables stay empty.
 Each table can
be downloaded as CSV from its panel menu (**Inspect**, then **Data**).

Trust APIs dashboard
--------------------

The **Trust APIs** dashboard, in the **Observability** folder, is for engineers. It shows request-level detail of the
three Trust APIs:

- **Stat panels** — request rate, error count, p95 latency, active APIs
- **Time series** — request rate and error rate by API over time
- **p95 request duration** — latency trends by API
- **Status code distribution** — breakdown of HTTP response codes
- **Slowest requests** — completed requests sorted by duration
- **Recent errors** — ``ERROR``-level log entries
- **All logs** — the full log stream, filterable by label

Use the **API** dropdown at the top to show ``trust-api``, ``data-access-api``, ``imaging-api``, or all three.

*************
Configuration
*************

Environment variables
=====================

Set these in the Trust's kit file (``trust/.env.<CODE>.<env>``):

.. list-table::
   :header-rows: 1

   * - Variable
     - Service
     - Description
   * - ``TRUST_LOG_LEVEL``
     - All three APIs (as ``LOG_LEVEL`` inside each container)
     - Python log level for the Trust APIs. The kit template sets ``INFO``. ``DEBUG`` adds the APIs' own
       debug lines; the libraries they use stay at ``INFO``. On Kubernetes the chart's ``logLevel`` value
       sets it instead (default ``INFO``).
   * - ``GRAFANA_PORT``
     - Grafana
     - Host port for the Grafana UI (default ``3000``)
   * - ``GRAFANA_ADMIN_PASSWORD``
     - Grafana
     - Admin password for Grafana
   * - ``LOKI_PORT``
     - Loki
     - Host port for the Loki API (default ``3100``). Always on the host's loopback address.

Docker Compose services
=======================

The stack is part of the Trust's Compose files: ``trust/deploy/compose/compose_trust.development.yml`` (configurable
ports) and ``trust/deploy/compose/compose_trust.prod.yml`` (persistent data, automatic restart). It adds three
services. The Helm chart uses the same images, and its ``observability.enabled`` value switches all three on or off:

.. list-table::
   :header-rows: 1

   * - Service
     - Image
     - Role
   * - ``loki``
     - ``ghcr.io/londonaicentre/mirror/grafana/loki:3.4.0``
     - Log storage
   * - ``alloy``
     - ``ghcr.io/londonaicentre/mirror/grafana/alloy:v1.9.0``
     - Log collector (starts after Loki)
   * - ``grafana``
     - ``ghcr.io/londonaicentre/mirror/grafana/grafana:11.5.0``
     - Dashboard (starts after Loki)

The images are FLIP's byte-identical mirrors of upstream's, pinned by digest, so a trust pulls them from GHCR
alongside FLIP's own images (:gh:`trust/deploy/mirror-images.manifest`).

In production, Loki and Grafana keep their data in named Docker volumes. To keep it under host paths instead, set
``LOKI_DATA_VOLUME`` and ``GRAFANA_DATA_VOLUME`` in the kit file; the AWS EC2 and Azure Ansible plays create
``/opt/flip/volumes/loki`` and ``/opt/flip/volumes/grafana`` for that.

*************
Querying logs
*************

Accessing Grafana
=================

1. Open Grafana in a browser: ``http://localhost:3000`` (or your ``GRAFANA_PORT``) on the Trust host or through an
   SSH tunnel under Compose, or the port-forward above on Kubernetes.
2. Sign in as ``admin`` with ``GRAFANA_ADMIN_PASSWORD`` from the Trust's kit file.
3. Grafana opens on the **Node overview**. The other dashboards are linked at its top right and are in the
   **Observability** folder. For your own queries go to **Explore** and choose the **Loki** data source.

Example LogQL queries
=====================

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - To find
     - Query
   * - All logs from one API
     - ``{api="trust-api"}``
   * - Errors only
     - ``{level="ERROR"}``
   * - Requests that raised an unhandled error
     - ``{event="request.failed"}``
   * - Text within one service
     - ``{api="data-access-api"} |= "timeout"``
   * - One request across services (replace ``<request-id>`` with the ``request_id`` from any of its lines)
     - ``{api=~"trust-api|data-access-api|imaging-api"} |= "<request-id>"``

***************
Troubleshooting
***************

Logs not appearing in Grafana
=============================

On Kubernetes, see :doc:`/troubleshooting/trust-node-kubernetes`. On a Compose Trust host:

1. Check that the API containers are running:

   .. code-block:: shell

      docker ps --filter name=flip-trust-

2. Check that Alloy can reach Loki:

   .. code-block:: shell

      docker logs flip-trust-alloy-1

3. Check that the Docker socket (``/var/run/docker.sock``) is mounted into the Alloy container. Alloy cannot
   find containers without it.
4. Check that Loki is healthy:

   .. code-block:: shell

      curl http://localhost:3100/ready   # use your LOKI_PORT if you changed it

High disk usage from Loki
=========================

Loki keeps logs for 30 days. If disk space is tight:

- lower ``retention_period`` in ``trust/observability/loki/loki-config.yml``;
- check that the compactor is running (it runs every 10 minutes);
- watch the size of Loki's data volume (the ``LOKI_DATA_VOLUME`` path, when the kit sets one).

Changing the log level
======================

The log level is read only when a container is created. On Compose, update ``TRUST_LOG_LEVEL`` in the Trust's
kit file, then recreate each API container with the same compose files and kit file the stack was started with
(add your usual ``-f`` and ``--env-file`` options). For example, for trust-api:

.. code-block:: shell

   docker compose up -d --force-recreate trust-api

Repeat for ``data-access-api`` and ``imaging-api``: ``TRUST_LOG_LEVEL`` applies to all three. On Kubernetes, change
the chart's ``logLevel`` value instead.

.. note::

   ``docker compose restart`` is not enough: it restarts the existing container with its old environment.

``DEBUG`` is meant for an investigation: set it, reproduce the problem, then set ``INFO`` again. The debug
lines name request headers and body fields but never print their values. Releases before v0.16.0 did print
them, so a site that ran one of those at ``DEBUG`` should rotate both of its Trust keys
(:ref:`deploy-central-hub-rotate-trust-keys`).
