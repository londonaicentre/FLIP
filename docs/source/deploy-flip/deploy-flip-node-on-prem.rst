.. _deploy-flip-node-on-prem:

#########################################
Deploy on a Docker Compose host (on-prem)
#########################################

This page installs a trust node as a Docker Compose stack on an Ubuntu host the trust owns. It is step 5 of
:doc:`onboarding-a-trust`; a node inside a TRE installs the same way.

.. admonition:: Before you start
   :class: note

   Start on :doc:`onboarding-a-trust`: you need the trust's kit, either downloaded from the FLIP UI
   (:ref:`onboarding-kit-from-ui`) or as a tarball from the FLIP admin (steps 1 to 4 there). When the stack is up,
   continue at step 6 there.

.. contents:: On this page
   :local:
   :depth: 1

*************
Prerequisites
*************

The requirements every trust node shares (trust data, Central Hub, network) are on :doc:`deploy-trust-node`. The
host itself needs:

- **Ubuntu 22.04 or newer**, physical or VM, with a login user that has the access listed under
  `Access the operator needs`_ (the Ansible step also needs ``sudo``). Choose 24.04 for a new host: FLIP supports
  22.04 until its first release after May 2027, when Canonical's standard support for 22.04 ends. The readiness
  checklist's *Host OS* row warns on 22.04 until then.
- **Internet access**, to pull Docker images and packages.
- **A synchronised clock**: ``chrony`` or ``systemd-timesyncd`` with a time server the host can reach, so that
  ``timedatectl`` shows ``System clock synchronized: yes``. A Flower hub refuses a node whose clock is more than
  **5 seconds** ahead of its own, and the node's log does not say why (:ref:`ts-fl-clock-ahead`).
- **Docker in swarm mode, as a manager** (XNAT's Container Service runs its jobs as swarm services; details under
  `Access the operator needs`_).
  The readiness checklist tells you if it is missing; the one-off fix, which keeps the swarm's ports on loopback, is
  ``docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377`` (`Swarm on loopback`_).
- **A writable directory for FLIP**, default ``/opt/flip``, with the sub-directories the stack mounts. The
  :gh:`on-prem Ansible playbook <trust/deploy/ansible/onprem.yml>` creates them and shows the full list.
- **For GPU training or evaluation:** an NVIDIA GPU on driver **580 or newer** (check *Driver Version* in
  ``nvidia-smi``) and the
  `NVIDIA Container Toolkit <https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html>`_.
  The FL images bring their own CUDA 13 runtime, so the host needs no CUDA toolkit. The playbook installs neither
  the driver nor the toolkit. A CPU-only host (``NUM_AVAILABLE_GPUS=0`` in the kit) needs neither.

.. _onprem-operator-access:

*************************
Access the operator needs
*************************

No FLIP command on this page runs ``sudo`` itself. The account that runs them needs:

- **Docker socket access**: ``docker ps`` works, and the daemon is in swarm mode as a manager (the init under
  `Swarm on loopback`_ once makes it one; a worker node cannot create the Container Service's swarm services). Socket
  access is root-equivalent on the host, so granting it is the host owner's decision, not FLIP's.
- **Bind-mount directories owned by the uid of the container that writes them.** Two ways to get there:

  - **Run the containers as yourself.** Set ``FLIP_UID`` and ``FLIP_GID`` in the kit to your own ids (``id -u``,
    ``id -g``). Every container that writes a bind mount then runs as you, so the directories you create with
    ``mkdir -p`` are already right and nothing needs root. This is the route for a host where you have Docker but
    no ``sudo``. The one exception is ``xnat-db``, which still starts as root and re-owns its own data directory
    to the image's ``postgres`` user (uid 70), as every existing site's database already is: deleting that
    directory later needs root, so a second install on the same tree does too. Decide before the first install:
    a live site's data carries the ids it was installed with, and ``make upgrade-onprem-trust`` refuses a kit that
    turns ``FLIP_UID`` on, changes it or clears it afterwards.
  - **Keep the images' own users** (the table below). Have whoever prepares the host run, once, as root:

    .. code-block:: shell

       make -C trust prepare-host-dirs KIT=<CODE> HUB=prod

    It creates every directory below with its owner (the FL kit it only gives to its uid, once you have unpacked
    it) and deletes nothing, so it is safe to re-run.

  On the first route ``make up-onprem-trust`` creates the XNAT tree itself; on the second it only checks the
  ownership, and a failed check names the fix.

  .. list-table::
     :header-rows: 1
     :widths: 40 12 48

     * - Written by
       - uid (default)
       - Directory (kit file)
     * - imaging-api, data-access-api, the FLARE client
       - 1000
       - ``BASE_IMAGES_DOWNLOAD_DIR``, ``COHORT_SNAPSHOT_STORAGE_DIR``
     * - the FLARE client alone
       - 1000
       - ``FL_KIT_DIR/net-<N>/services/<slot>``: the kit itself. The client reads ``startup/client.key``, which
         like the rest of the kit is readable by its owner alone, and writes ``local/`` and ``transfer/`` at
         start, so the whole slot directory must be that uid's. ``prepare-host-dirs`` gives it to 1000, or
         ``chown -R 1000:1000`` it yourself (Step 2); the playbook does it when it downloads the kit from S3, and
         under ``FLIP_UID`` the kit you extracted is already yours.
     * - the Flower SuperNode alone
       - 49999
       - ``FL_KIT_DIR/net-1``: ``certificates/`` and ``keys/supernode_credentials_<N>``, readable by their owner
         alone. ``prepare-host-dirs`` gives the ``net-1`` directory to 49999, or ``chown -R 49999:49999`` it
         yourself (Step 2); the playbook does it when it downloads the kit from S3, and under ``FLIP_UID`` the kit
         you extracted is already yours.
     * - xnat-web
       - 1001
       - ``XNAT_DATA_DIR``
     * - Orthanc
       - 999
       - ``ORTHANC_STORAGE_DIR``
     * - omop-db
       - 999 (Postgres)
       - ``OMOP_DATA_DIR``. omop-db starts as root and its entrypoint hands this directory to Postgres on first
         boot, so leave its owner to that rather than setting it by hand. Under ``FLIP_UID`` it runs as you instead,
         and the directory must already be yours.
     * - Flower SuperNode
       - gid 49999
       - ``BASE_IMAGES_DOWNLOAD_DIR/net-<N>``, group-writable

  The simplest way to place them is ``FLIP_DATA_ROOT`` in the kit: one absolute directory, this trust's alone, that
  holds its five data stores, each in a fixed folder (``omop``, ``orthanc``, ``xnat``, ``images``,
  ``cohort-snapshots``). The FL kit stays at ``FL_KIT_DIR``. A kit file that ``install-kit`` creates sets it to
  ``/opt/flip/<CODE>-<hub>``; to keep the stores off the root filesystem, edit it to the data disk before the first
  ``up-onprem-trust``. A store's own setting (``OMOP_DATA_DIR``, ``ORTHANC_STORAGE_DIR``,
  ``BASE_IMAGES_DOWNLOAD_DIR``, ``COHORT_SNAPSHOT_STORAGE_DIR``, ``XNAT_DATA_DIR``) still wins over it. Without
  ``FLIP_DATA_ROOT``, set those five to absolute paths: the kit template carries the development values, which are
  relative and so land inside the checkout, and unset ones fall back to per-slot defaults under ``/opt/flip``, except
  ``OMOP_DATA_DIR`` and ``ORTHANC_STORAGE_DIR``, whose fallbacks (``/opt/flip/omop/db_data``,
  ``/opt/flip/orthanc/orthanc-storage``) are the same for every trust on the host: the checklist fails a kit that
  leaves either unset with no ``FLIP_DATA_ROOT``.

  ``FLIP_DATA_ROOT`` moves no data. On a trust that is already running, every store whose own setting is unset
  would restart on an empty folder under the root: either set each to where it is now, or move the data there with
  the stack stopped. The checklist's *Data root* row fails when a store would be left behind, or when another kit on
  the host names the same root.
  The checklist's *Data dir paths* row warns on a relative path and fails on one that does not exist yet and that
  you cannot create, or whose parent you cannot even enter.
- **Read access to the checkout and the FL kit** (``FL_KIT_DIR``).
- **The logging config** (Loki, Alloy, Grafana) is mounted from the checkout's ``trust/observability`` folder, so
  keep the checkout where it is while the stack runs. A host the playbook provisioned mounts the copy it made under
  ``/opt/flip/config/observability`` instead, for as long as that copy matches the checkout (after an upgrade the
  checkout's is used), and ``OBSERVABILITY_CONFIG_DIR`` in the kit names any other folder.
- **Python 3.11 or later** for the readiness checklist and ``make -C trust check-governance``. ``uv`` installs one when
  it can download it; otherwise the host must provide a ``python3.11`` or newer. The checklist refuses an older
  interpreter up front.

How you run the commands on this page depends on the host:

- **Provisioned by the Ansible playbook below.** The playbook creates the directories but deliberately does not add
  the login user to the ``docker`` group. Run every command as ``sudo -E make …`` (``-E`` keeps your ``$HOME``, so
  root's Docker reads your ``~/.docker/config.json``, which holds the containers' proxy setting behind a
  :ref:`forward proxy <onprem-forward-proxy>`).
- **Docker access but no** ``sudo`` (common in trusted research environments). Run the commands as yourself, with
  ``FLIP_UID``/``FLIP_GID`` set to your ids or once the host owner has run ``prepare-host-dirs``.
- **No Docker available to you.** Use the Helm chart (:doc:`deploy-flip-node-kubernetes`).

Rootless Docker is untested and not supported: its container uids map to subordinate ids of your account, so
``FLIP_UID`` would have to name container root, which has never been tested.

.. _onprem-swarm-loopback:

*****************
Swarm on loopback
*****************

Only this host's XNAT uses the swarm: its Container Service creates each job as a swarm service through the local
Docker socket, and no other host joins. So the swarm's ports stay on loopback:

.. code-block:: shell

   docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377

Its manager port (2377/tcp) and its gossip port (7946/tcp and udp) then listen on ``127.0.0.1`` only. A plain
``docker swarm init``, or ``--advertise-addr 127.0.0.1`` without ``--listen-addr``, leaves both open on every
interface. The readiness checklist's *Docker swarm* row warns when either listens beyond loopback.

No flag moves 4789/udp, the VXLAN port of the swarm's overlay networks: whenever it is open, the kernel binds it on
every interface (``--data-path-addr 127.0.0.1`` included). FLIP's jobs use no overlay network, but **the host firewall
must not admit 4789/udp from the network**. To see what the swarm listens on:

.. code-block:: shell

   ss -lntu | grep -E ':(2377|7946|4789)\b'

Move a host that is already in a swarm
======================================

``docker swarm update`` cannot change where a swarm listens, so a host initialised the old way leaves the swarm and
initialises it again. Leaving deletes everything the swarm holds: its services (a Container Service job still running is lost),
its overlay networks (``ingress`` included), its secrets and its configs. Containers outside the swarm, bridge
networks, volumes and images stay. Do it only:

- on a trust at release v0.18.0 or later. Before that (FLIP#2356) XNAT itself ran as a swarm stack on an overlay
  network, which leaving would remove: upgrade first (:doc:`/sys-admin/admin-upgrading-sites`);
- when ``docker service ls`` lists nothing, so no job is running, and ``docker network ls --filter driver=overlay``
  lists ``ingress`` alone;
- on a swarm that is this host's alone (``docker info --format '{{.Swarm.Nodes}}'`` prints ``1``). A swarm shared with
  other hosts must stay reachable by them: admit 2377/tcp and 7946/tcp+udp from those hosts only.

.. code-block:: shell

   docker swarm leave --force
   docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377

The new swarm starts from Docker's defaults. FLIP sets no other option when it creates one, but if the site's first
init gave one (``--default-addr-pool``, ``--data-path-port``, ``--autolock``), give it again on the second line.

Then run the readiness checklist again (``make onboard-onprem-trust KIT=<CODE>``): its *Docker swarm* row passes
without a warning.

.. _onprem-forward-proxy:

**********************
Behind a forward proxy
**********************

Where all outbound traffic goes through a proxy, as in most trusted research environments, four settings matter:

- **Image pulls** use the Docker daemon's own proxy setting (a systemd drop-in). The host owner sets it.
- **Containers** get no proxy unless you give them one. Without it, trust-api cannot reach the hub and a Flower
  SuperNode cannot reach the FL server. Put it in your Docker client config, ``~/.docker/config.json``; Compose
  passes it to every container it creates. ``noProxy`` must name the stack's own services, or their calls to each
  other go to the proxy too. Add your site's internal domains to it.

  .. code-block:: json

     {
       "proxies": {
         "default": {
           "httpProxy": "http://proxy.example.nhs.uk:3128",
           "httpsProxy": "http://proxy.example.nhs.uk:3128",
           "noProxy": "localhost,127.0.0.1,trust-api,data-access-api,imaging-api,orthanc,omop-db,xnat-web,loki"
         }
       }
     }

  Merge the ``proxies`` key into the file if it exists; containers created before the change keep their old
  environment until they are recreated. The proxy must also allow the FL server's port (the kit's
  ``FL_EDGE_PORT_OVERRIDE``, else ``FL_EDGE_PORT``, else ``FL_SERVER_PORT``) where it is not 443. The NVIDIA FLARE
  client does not use the proxy, so a FLARE trust needs a firewall rule to that port instead.
- **A proxy that inspects HTTPS** re-signs every response with a certificate from your organisation's own CA.
  The host already trusts that CA. A container does not, so trust-api's calls to the hub fail with
  ``CERTIFICATE_VERIFY_FAILED``. Set ``SITE_CA_BUNDLE`` in the kit to the absolute path of the host's CA bundle:
  ``/etc/ssl/certs/ca-certificates.crt`` on Debian and Ubuntu, ``/etc/pki/tls/certs/ca-bundle.crt`` on RHEL.
  trust-api, the one container that calls the hub, gets that file read-only and verifies the hub against it. You
  create no certificate. On a running trust, ``make upgrade-onprem-trust KIT=<CODE>`` recreates trust-api with
  the bundle. The FL connection is not covered and must stay exempt from inspection
  (:ref:`deploy-trust-node-network`).
- **Your shell** may export ``http_proxy`` too. Then ``curl http://127.0.0.1:<port>`` goes to the proxy, and a
  published port seems not to answer. Use ``curl --noproxy '*' …``, or export ``NO_PROXY=localhost,127.0.0.1``
  (and ``no_proxy``). The readiness checklist's loopback probe of trust-api bypasses the proxy; its hub and
  registry probes go through it, as the containers will.

*******************************
Provision the host with Ansible
*******************************

*Who: whoever prepares the host.* Run this **on the trust host**, from the repo root of a FLIP checkout (it needs
`uv <https://docs.astral.sh/uv/guides/install-python/>`_):

.. code-block:: shell

   read -rsp 'Sudo password: ' ANSIBLE_BECOME_PASS && export ANSIBLE_BECOME_PASS
   make -C deploy/aws provision-local-trust KIT=<CODE> HUB=<hub>

It installs Docker and the base packages, creates the directories under ``/opt/flip``, pre-creates the FL kit tree
under ``/opt/flip/fl-kit`` and copies the logging stack's config into place.

.. note::

   The target also reads the hub env file and downloads the FL participant kit from S3, so as shipped it suits a
   host the FLIP team provisions. A trust operator without AWS access prepares the host to the prerequisites above
   and gets the FL kit in the tarball instead. The :gh:`Ansible README <trust/deploy/ansible/README.md>` has the
   details, including the FL slot the playbook pre-creates (``Trust_2`` by default).

******************************
Step 1 — Check out the release
******************************

*Who: trust operator, on the trust host*

Check out the release the hub runs; the admin tells you the version. Never use a branch tip: the compose files and
Makefiles that run the images come from this checkout. On a host with no checkout yet, clone the repository first
(the host needs ``github.com`` for this):

.. code-block:: shell

   git clone https://github.com/londonaicentre/FLIP.git && cd FLIP

Then, in the checkout:

.. code-block:: shell

   git fetch --tags origin && git checkout v<X.Y.Z>

``make help`` from the repo root lists the commands this page uses.

******************************
Step 2 — Put the kit in place
******************************

*Who: trust operator, from the repo root*

The kit reaches a Docker Compose host in one of two ways. Use the one your site was given.

A kit downloaded from the FLIP UI
=================================

This is the usual route. The site's Trust Admin downloads ``flip-trust-kit-<CODE>-<date>.tar.gz.enc`` from
**My Trust** and saves its passphrase (:ref:`onboarding-kit-from-ui`). Copy the file to the host and run:

.. code-block:: shell

   make -C trust install-kit FILE=<path to the downloaded file>

It asks for the passphrase, writes the kit file ``trust/.env.<CODE>.prod``, generates the trust-local passwords on
the host and puts the FL files under the kit's ``FL_KIT_DIR`` with the right owner. Nothing is unpacked by hand. Add
``HUB=stag`` for the staging hub. It needs ``openssl`` and ``uv``, and a relative ``FILE`` is read from ``trust/``,
not the repo root, so give an absolute path. The whole route is in :ref:`onboarding-kit-from-ui`.

A tarball from the FLIP admin
=============================

.. code-block:: shell

   mkdir -p $HOME/flip-trust-kit
   tar -C $HOME/flip-trust-kit -xzf flip-trust-kit-<slot>-<date>.tar.gz
   cp $HOME/flip-trust-kit/.env.<CODE>.prod trust/

The tarball holds the kit file ``.env.<CODE>.prod`` (``.stag`` for the staging hub) and an ``fl-kit/`` folder. Keep ``fl-kit/`` exactly as it is: the
stack mounts that layout into the FL client.

Everything in ``fl-kit/`` is readable by its owner alone (files ``600``, folders ``700``), because it holds the FL
client's private key, so the client's uid must own it. Run the one command for your kit's backend; the FLIP admin's
packager prints it for you. On FLARE (uid 1000), the slot directory:

.. code-block:: shell

   sudo chown -R 1000:1000 $HOME/flip-trust-kit/fl-kit/net-1/services/<slot>

On Flower (uid 49999), the whole ``net-1`` directory. Never run this on a FLARE kit: it takes the slot directory
from uid 1000 too.

.. code-block:: shell

   sudo chown -R 49999:49999 $HOME/flip-trust-kit/fl-kit/net-1

Skip the ``chown`` when the kit sets ``FLIP_UID`` to your own uid, or when the host owner runs ``prepare-host-dirs``
in Step 4: it gives the kit to the same uid. Run the readiness checklist with ``sudo -E`` afterwards to let it look
inside the kit, or it reports the kit as not checked. A kit unpacked from an older tarball has world-readable files:
run ``chmod -R go-rwx`` on its ``fl-kit/`` folder too (``prepare-host-dirs`` does that as well).

***********************************
Step 3 — Edit the kit for your host
***********************************

*Who: trust operator*

In ``trust/.env.<CODE>.prod``, change only the settings below. Leave the *Hub-shared* and *Kit credentials* blocks alone;
the admin manages them.

.. list-table::
   :header-rows: 1
   :widths: 30 55 15

   * - Setting
     - What to set
     - Required?
   * - ``FL_KIT_DIR``
     - Path to the extracted ``fl-kit/`` folder (the one that contains ``net-1/``). Already set by ``install-kit``.
     - Yes
   * - ``XNAT_PORT`` and ``XNAT_WEB_PORT``
     - XNAT's DICOM receiver port and its web UI port. The web UI is published on the host, and so is the
       receiver when ``PACS_HOST`` names a real PACS, so they **must differ** (shipped defaults: 8104 and 8105).
       The web UI is HTTPS.
     - Yes
   * - ``WEB_TLS_CERT_FILE`` and ``WEB_TLS_KEY_FILE``
     - The web UIs' certificate (the full chain, leaf first) and its private key, as paths on the host,
       from your trust's certificate authority. Without them the node makes a self-signed certificate under a
       CA of its own on first start, and browsers warn until that CA is installed on clinicians' machines: it
       is ``xnat-data/tls/ca.crt`` under the XNAT data directory. Set ``WEB_TLS_HOSTNAMES`` to the host's name
       or address as clinicians type it (comma-separated), so the self-signed certificate covers it.
     - Recommended
   * - ``PACS_UI_PORT`` and ``PACS_UI_BIND_HOST``
     - Orthanc's web UI, over HTTPS under the same certificate as XNAT's. Published on the host's loopback unless
       ``PACS_UI_BIND_HOST`` names the interface clinicians browse from. Orthanc's own plain HTTP stays on the
       loopback, on ``PACS_LOOPBACK_PORT`` (``PACS_UI_PORT`` + 10000 unless set). Clinicians' access also needs a
       rule in the trust's firewall (:ref:`deploy-trust-node-internal-rules`).
     - No
   * - Other host ports, e.g. ``OMOP_DB_PORT``, ``TRUST_API_PORT``, ``GRAFANA_PORT``
     - The stack publishes these on the host's loopback interface only (``TRUST_BIND_ADDRESS``, default
       ``127.0.0.1``), so reach Grafana or the database over an SSH tunnel. Change any that clash
       with something already there.
     - If needed
   * - ``TRUST_NETWORK_SUBNET``
     - The address range of the trust's own Docker network, which its services and XNAT share, e.g.
       ``172.31.0.0/16``. Set it only when the host's firewall passes container traffic from ranges it names, and
       before the trust first starts; unset, Docker picks one.
     - If needed
   * - ``FLIP_DATA_ROOT``
     - One absolute directory, this trust's alone, for all five data stores (:ref:`onprem-operator-access`). In a
       kit that came as a tarball, also comment out ``ORTHANC_STORAGE_DIR``, ``BASE_IMAGES_DOWNLOAD_DIR`` and
       ``XNAT_DATA_DIR``: they carry development paths inside the checkout, and a store's own line wins over the
       root. ``install-kit`` has already done both.
     - Yes
   * - Other storage and bind-mount directories
     - Only to place one store somewhere else than under the root.
     - If needed
   * - ``FLIP_UID`` and ``FLIP_GID``
     - Your own ids (``id -u``, ``id -g``) to run the containers as you, so the directories you create need no root
       to prepare (:ref:`onprem-operator-access`). Leave unset to keep the images' own users. A first-install
       choice: the upgrade verb refuses a kit that changes it on a live site.
     - If needed
   * - Trust-local passwords
     - Nothing to do on a kit from ``install-kit`` or the FLIP admin: every password in the *Trust-local credentials*
       section, XNAT's administrator (``XNAT_ADMIN_PASSWORD``) and service account (``XNAT_SERVICE_PASSWORD``)
       included, is already a random value for this trust alone. A kit scaffolded from an older template still
       carries shared sample values, and the readiness checklist refuses it for a ``prod`` or ``stag`` trust, whatever
       its file is called. Replace each value the checklist names with a random one of letters and digits, for
       example from ``openssl rand -hex 24``.
     - Check
   * - ``TRUST_DATA_SEED``
     - ``false`` for a trust whose OMOP database and PACS hold real data. The first start then loads none of FLIP's
       sample data and fetches nothing from Hugging Face or PyPI; neither does a later start or upgrade. Leave it
       unset on a test trust, which gets the sample data. The DICOM vocabulary normally comes with the sample data:
       see :ref:`onprem-core-vocabulary`.
     - Real trusts
   * - ``NUM_AVAILABLE_GPUS``
     - Number of GPUs for FL jobs. The kit ships ``1``: set ``0`` on a host with no NVIDIA GPU, or the first
       start fails with ``could not select device driver``.
     - CPU-only hosts
   * - ``SITE_CA_BUNDLE``
     - The host's CA bundle, where a proxy re-signs HTTPS with your organisation's own CA
       (:ref:`onprem-forward-proxy`).
     - Inspecting proxy
   * - ``OMOP_EXTERNAL_HOST``
     - The PostgreSQL server holding your OMOP, where the node should not run one. Fill it with ``prepare-omop``
       before the first start (:ref:`omop-managed-postgres`).
     - OMOP in another PostgreSQL
   * - ``OMOP_BACKEND``
     - ``snowflake`` where your OMOP is in your own Snowflake account: cohort queries then run there and the node
       runs no OMOP database. It needs the ``SNOWFLAKE_*`` lines beside it (:ref:`omop-snowflake-node`).
     - OMOP in Snowflake
   * - ``FL_LOG_LEVEL``
     - Log level of the FL client itself (FLARE only); ``INFO`` when unset.
     - Optional
   * - ``FL_SITE_PRIVACY_POLICY`` and its parameters
     - Your site's own privacy filter on FL updates (FLARE only). See :ref:`onprem-site-privacy-policy`.
     - Optional

.. note::

   **Older kits without** ``XNAT_WEB_PORT``. A kit that sets only ``XNAT_PORT`` gives the DICOM receiver and the web
   UI the same number, so ``up-onprem-trust`` is **refused** with a message naming both values and the file to edit.
   Add ``XNAT_WEB_PORT`` (for example 8105) to the kit before your next deployment.

********************************************************
Step 4 — Run the readiness checklist and start the stack
********************************************************

*Who: trust operator, from the repo root*

Skip this if you run as root, on a host the playbook provisioned, or with ``FLIP_UID``/``FLIP_GID`` set to your own ids.
Otherwise the host owner first runs ``make -C trust prepare-host-dirs KIT=<CODE> HUB=prod`` as root
(:ref:`onprem-operator-access`). On a playbook-provisioned host, run the commands below as ``sudo -E make …``.

.. code-block:: shell

   make onboard-onprem-trust KIT=<CODE>   # readiness checklist
   make up-onprem-trust KIT=<CODE>        # starts only if every check passes

Both default to the production hub (``HUB=prod``); add ``HUB=stag`` for staging. The checklist prints a ✅ or ❌ for
each precondition: the host's Ubuntu release (a warning only), the kit file, Docker swarm (a warning when it listens
beyond loopback), the hub-shared settings and credentials being filled in, the hub API and the FL endpoint reachable
from this host (the image registries too, as a warning), trust-local passwords, ``FL_KIT_DIR`` and the FL kit
contents, and GPU capacity. Fix every ❌ row; ``up-onprem-trust`` runs the same checks and will not start until they
pass.

.. _onprem-node-check:

Once the stack is up, ``up-onprem-trust`` checks it and writes a report. The check never changes the outcome of the
install: a service that is still starting shows as a ❌ row, and you run the check again when it has settled:

.. code-block:: shell

   make check-onprem-trust KIT=<CODE>

It checks, in this order:

- **The stack works.** Every service is running, the FL client sees its kit, the three APIs answer, OMOP and Orthanc
  hold data, Orthanc refuses a request without credentials, a study sent from Orthanc reaches XNAT and is converted,
  and the FL client stays up.
- **The node has joined its hub.** trust-api's heartbeat has reached the hub, and the hub API and the FL server
  answer from the containers that use them. The node's clock is compared with the hub's: more than 5 seconds ahead
  or 305 behind fails the check, and a reading too close to the 5 second limit to tell, or more than 60 seconds
  behind, is a ⚠️ row.
- **What the network lets out.** It tries two hosts no trust needs (``example.com``, ``www.wikipedia.org``) from
  inside the stack. One that answers is a ⚠️ row naming it, for your network and governance teams, and never fails
  the check. It is a sample of two hosts, not a proof.
- **The FL client is kept apart.** The FL client runs the researcher's code. From its container, the check connects
  to imaging-api and must reach none of Orthanc, XNAT and the OMOP database. One that answers fails the check.
- **Nothing has drifted.** It compares the running containers with what the compose files and your kit describe
  now, and names any service that differs: run it from the checkout the stack was started from. XNAT's own stack is
  not part of that comparison, nor is a change made to a running container without recreating it
  (``docker network connect``, ``docker update``).

It starts no service. With the sample data loaded it sends one sample study from Orthanc to XNAT, where it stays in
the prearchive, and converts one in a throwaway XNAT project that it deletes. On a kit with
``TRUST_DATA_SEED=false`` the node holds your own data: no study is sent, and the rows that need sample data are
skipped, saying why.

Both the checklist and this check write a report under ``build/checks/`` in the checkout, as JSON, markdown and one
HTML page that opens and prints with no internet access. A report is headed by what it checked (the kit, the FLIP
release and images the node runs, the hub, and the version of the checks) and closes with a **Not covered** list:
what a pass of its rows does not show. Keep the report as the record of the install.

The install has worked when trust-api's log shows its polls answered ``200 OK``
(``docker logs -f flip-trust-trust-api-1``) and, within about 30 seconds, the hub's **Connection Status** page shows
the trust online. Then continue at step 6 of :doc:`onboarding-a-trust`.

.. tip::

   The checklist changes nothing, so you can run it at any time, even before the kit is in place.

.. warning::

   ``up-onprem-trust`` is the first-install command and resets XNAT. On a trust whose XNAT already holds data it
   stops before touching anything and names the upgrade command; ``RESET_XNAT=1`` is the deliberate wipe, for
   example to repeat a first install that failed part-way. To change a running trust, use the rotate and
   upgrade sections of :doc:`onboarding-a-trust`.

***************
Troubleshooting
***************

Every trust container is named ``flip-trust-<service>-1``, and XNAT's ``flip-xnat-<service>-1``.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Symptom
     - Check
   * - Trust not polling the hub
     - Is the stack running (``docker ps``)? Look for polling errors in ``docker logs flip-trust-trust-api-1``.
   * - ``CERTIFICATE_VERIFY_FAILED`` in the trust-api log
     - A proxy is re-signing the hub's HTTPS with a CA the container does not trust. Set ``SITE_CA_BUNDLE``
       (:ref:`onprem-forward-proxy`). If it still fails and the message names a missing key identifier, the
       proxy's certificates do not pass Python 3.13's strict X.509 checks: that is for the proxy's owner to fix.
   * - ``Connection timed out`` (FL)
     - Is a host or network firewall blocking outbound traffic on the FL port (the kit's ``FL_EDGE_PORT_OVERRIDE``,
       else ``FL_EDGE_PORT``, else ``FL_SERVER_PORT``; 8002 on production, or 443 on its 443 listener; 8003 on
       staging)? Has the FLIP team
       admitted the node's public address?
   * - Connection reset after the TLS hello (FL)
     - An application-aware firewall rejecting TLS on a non-default port, not a closed port. Confirm with the
       ``openssl`` check on :ref:`deploy-trust-node-network`. Use production's 443 listener: ask the FLIP team to
       admit the node's address on it, and set ``FL_EDGE_PORT_OVERRIDE=443`` in the kit file. Otherwise the network
       team must allow the ``ssl`` application on the kit's FL port.
   * - Ansible ``Permission denied``
     - Does the user have ``sudo``? Is ``ANSIBLE_BECOME_PASS`` exported in the same shell (see `Provision the host with
       Ansible`_)? If the playbook targets a remote host, is the SSH key correct?

.. seealso::

   :ref:`ts-trust-node-compose` for storage, XNAT, imaging and governance problems on a Compose node.
