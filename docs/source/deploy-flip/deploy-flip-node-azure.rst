.. _deploy-flip-node-azure:

#################################
Deploy a FLIP node on an Azure VM
#################################

A FLIP node on Azure is an on-prem node whose host is an Azure VM. It runs the same trust-side
stack (trust-api, imaging-api, data-access-api, FL client, XNAT, Orthanc) and the same on-prem
commands, and is built entirely from code in ``trust/deploy/terraform/azure``.

- The VM configures itself at first boot.
- It is operated only through Azure Run Command: there are no inbound ports and no SSH from outside.
- It receives its kit the way any trust does, from the hub admin, through a private container it
  reads with its own identity.

For a node on a Trust's own host, see :doc:`deploy-flip-node-on-prem`. To run the same trust as the
``flip-trust`` Helm chart on a one-node AKS cluster instead, see :doc:`deploy-flip-node-azure-aks`.
This node runs Docker Compose, which suits pilots and test trusts. For a production trust we recommend Kubernetes,
so use the AKS page (:ref:`why <onprem-kubernetes-recommended>`).

.. contents:: On this page
   :local:
   :depth: 2

************
Architecture
************

The diagram is drawn from the node's Terraform code, so it shows what ``make apply`` builds.
Dashed boxes exist only in some configurations: the node's own NAT gateway (no ``SUBNET_ID``),
the budget alert and the daily shutdown. The OMOP database is the site's own: the node connects to
it, and no Terraform here creates it (:ref:`azure-vm-omop-postgres`).

.. figure:: ../assets/generated/trust-node-azure-vm.png
   :align: center
   :alt: In the Azure subscription, the bootstrap layer holds the Terraform state storage account and an
         optional budget alert. The node resource group holds the VNet and node subnet with a NIC behind a
         network security group that denies all inbound traffic, and the Ubuntu VM with its managed identity, a
         data disk for /opt/flip, trust-api, the FL client and the other trust services. A NAT gateway with its
         own public IP exists only on a standalone node; an optional daily shutdown schedule stops the VM. The kit
         drop is a private blob container the VM reads with its managed identity. The operator reaches the VM
         only through Azure Run Command; every arrow to the Central Hub, GHCR, Hugging Face and GitHub leaves the
         node. The Data Access API reads the site's OMOP from Azure Database for PostgreSQL over TLS
         on port 5432: the node runs no OMOP database.

   The VM node, its kit drop and the bootstrap layer.

+---------------------------+--------------------------------------------------------------+
| Layer                     | What it holds                                                |
+===========================+==============================================================+
| Bootstrap (once)          | Terraform state storage (Entra access only), a budget alert  |
+---------------------------+--------------------------------------------------------------+
| Node (per session)        | All inbound denied at the VM's NIC, no public IP on the VM,  |
|                           | an Ubuntu 24.04 VM (Trusted Launch), a data disk for         |
|                           | ``/opt/flip``, a daily auto-shutdown. On a standalone node   |
|                           | also a VNet and subnet leaving through a NAT gateway with    |
|                           | its own IP; on a site subnet, none of these                  |
+---------------------------+--------------------------------------------------------------+
| Kit drop (with the node)  | A storage account with shared keys off and a private         |
|                           | container. Its firewall admits only the node subnet and the  |
|                           | operator's IP; a daily lifecycle run deletes each blob a     |
|                           | day after upload, so within about 48 hours                   |
+---------------------------+--------------------------------------------------------------+

.. _deploy-flip-node-azure-network:

********************
Network and security
********************

This section is for the Trust's network and security teams.

**The node never accepts a connection.** Its NIC carries its own network security group, which
denies all inbound traffic, so a permissive site subnet cannot open it. The VM has no public IP,
and nothing listens for SSH from outside. Operators reach it only through Azure Run Command,
which travels over the VM agent's own outbound channel.

.. note::

   This holds while the PACS is the mock one on the node. A site PACS pushing studies into XNAT
   needs an inbound allow for ``XNAT_PORT`` (8104) from its address only, which FLIP does not
   open yet (`FLIP#1561 <https://github.com/londonaicentre/FLIP/issues/1561>`_).

**The hub identifies the node by its credentials, not by its address.** Hub API calls carry the
Trust's API key over HTTPS. FL traffic uses TLS, authenticated by the credentials in the Trust's
FL kit (mutual TLS on NVFLARE), so the node needs no fixed public IP. The hub's FL edge does,
however, admit only declared trust addresses: **before going live, give the FLIP team the public
address the node's traffic leaves from**, and tell them whenever it changes.

**Outbound traffic takes one of two paths.**

- **The Trust's own subnet** (``SUBNET_ID``): the recommended deployment. The node follows the
  Trust's routes, normally through its firewall, and FLIP creates no network, no NAT gateway and
  no public IP. The subnet needs the ``Microsoft.Storage`` service endpoint for the kit drop.
- **A standalone node** (no ``SUBNET_ID``): for trials. FLIP creates a VNet whose subnet leaves
  through a NAT gateway. The gateway's IP is created and destroyed with the node, and no address
  outlives it.

**What the Trust's firewall must allow, outbound only.** Everything in
:ref:`deploy-trust-node-network`, plus three first-boot extras on the VM:

- ``github.com``: first boot clones FLIP at a pinned commit, and the node fetches FLIP again to move to a new
  release or another commit.
- ``astral.sh`` and ``releases.astral.sh``: first boot installs uv.
- ``galaxy.ansible.com`` and ``codeload.github.com``: first boot downloads the Ansible role that installs Docker.

**What leaves the site.** Model updates during training, and aggregate results. Patient records,
images and OMOP rows stay on the node.

**Where the secrets live.** The Trust's API key and its trust-internal service key are in its
kit file, installed owner-only on the node; the hub mints the trust-internal key and never stores it. The kit
reaches the node through the kit drop, a storage account with shared keys off, a firewall that
admits only the node's subnet and the operator's IP, and a rule that deletes every kit within
about 48 hours. The node reads it with its own managed identity.

.. _deploy-flip-node-azure-prerequisites:

*************
Prerequisites
*************

- An Azure subscription you may create resources in, and its **name**. Every command takes it
  as ``AZ_SUBSCRIPTION``; nothing uses the Azure CLI's default subscription.
- A region with capacity for ``Standard_D4s_v5`` (4 vCPU). Free Trial subscriptions often
  cannot create 4-vCPU VMs in the UK regions; check with
  ``az vm list-skus --subscription "<name>" --location <region> --size Standard_D4 --all -o table``.
- On your machine:

  - Azure CLI, logged in with ``az login``
  - Terraform 1.13 or newer and GNU make
  - ``uv`` and ``yq`` (the self-test kit is provisioned on your machine, never on the node)
  - an SSH public key at ``~/.ssh/id_ed25519.pub``, or pass ``SSH_PUBLIC_KEY_FILE=<path>`` to
    ``plan`` (``destroy`` needs no key). Azure requires a key, but nothing listens for SSH, so a
    throwaway key will do.
- The FLIP commit you deploy pushed to GitHub: the VM clones it.

**************************
Build the node and test it
**************************

.. code-block:: bash

   cd trust/deploy/terraform/azure
   SUB="<subscription name>"
   REGION=<region>   # the node's region
   SUBNET=<subnet resource id>   # the site's subnet; leave empty for a standalone node (see Network and security)

   make bootstrap AZ_SUBSCRIPTION="$SUB" STATE_SA=<unique storage name> ALERT_EMAIL=<you>   # once
   cd vm
   make init      AZ_SUBSCRIPTION="$SUB"
   make plan      AZ_SUBSCRIPTION="$SUB" LOCATION=$REGION SUBNET_ID=$SUBNET
   make apply     AZ_SUBSCRIPTION="$SUB"      # shows the plan and the subscription, asks for yes
   make status    AZ_SUBSCRIPTION="$SUB"      # repeat until "provisioned: <time>"

The node's commands run in ``vm/``. Only ``bootstrap`` and ``destroy-bootstrap`` run in
``trust/deploy/terraform/azure``, because the AKS cluster shares that layer.

``init`` can be refused with a 403 for a minute or two after ``bootstrap``, while Azure applies
your access to the new state storage; run it again. First boot takes a few minutes.

The VM is built from Canonical's latest Ubuntu 24.04 image (``image_version = "latest"``). To record
the exact build a node came from, run
``az vm show -g <resource group> -n <vm name> --query storageProfile.imageReference.exactVersion -o tsv``.
Setting ``image_version`` to that value rebuilds on the same image, and replaces the VM.

A **second node in the same subscription** needs its own name and its own checkout: give every
command the same ``NAME_PREFIX=<prefix>`` (default ``flipaz``), and run them from a separate clone.
The bootstrap keeps its Terraform state in the checkout, so a different prefix in the same checkout
would rename, and so replace, the first node's bootstrap.

Then run the **hubless self-test**, once per FL backend: ``FL_BACKEND=nvflare`` as below, then
again with ``FL_BACKEND=flower``.

- ``selftest-kit`` provisions a throwaway FL kit on your machine, packs only the client's files and
  puts them in the kit drop. It can run while the node is still booting.
- ``selftest`` has the node fetch that kit, bring the trust stack up with no hub, check it and tear
  it down.

.. code-block:: bash

   make selftest-kit AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare
   make selftest     AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare
   make logs         AZ_SUBSCRIPTION="$SUB" UNIT=flip-selftest-nvflare
   make report       AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare

The report checks:

- the delivered kit, the kit staged for the FL client, and the kit file
- the stack starting
- then everything an on-prem node checks after bring-up (:ref:`the list <onprem-node-check>`): the services, the sample data,
  a real DICOM C-STORE from Orthanc into XNAT and its conversion, the FL client staying up, what the node's network
  lets out, the FL client kept apart from the data stores, and no configuration drift

The node has no hub at this stage, so the two hub rows are skipped and say why: an unreachable hub is not a failure.
The drift row must pass here, on a stack started moments earlier.

On a new node the first self-test takes about 20 minutes, most of it loading the mock OMOP and
Orthanc data; later runs reuse that data and take about 10. ``make report`` shows the last
*finished* run, so check its start time to confirm it is the run you started. On a new node it
shows nothing until the first run ends.

.. note::

   The node runs one Run Command at a time. Let each ``make`` call return before starting the
   next; a second one is refused with
   ``Conflict: Run command extension execution is in progress``.

The reports stay on the node, under ``/opt/flip/selftest/`` (``selftest-<backend>-<time>.md``,
``.json`` and ``.html``), and ``make destroy`` deletes them: keep a copy of each ``make report`` first.

.. _deploy-flip-node-azure-join:

**********
Join a hub
**********

The hub admin, who holds the hub's AWS credentials and env file, runs the same steps as for any
on-prem trust, from the root of a FLIP checkout:

.. code-block:: bash

   make new-trust TRUST_CODE=<CODE> TRUST_NAME="<name>" HUB=<env>
   make -C deploy/aws register-trusts KIT=<CODE> HUB=<env>
   make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=<env>

.. note::

   The published mock data has two partitions. A test trust takes the one for its slot, wrapped round them
   (``Trust_3`` gets partition 1, ``Trust_4`` partition 2), and so shares it with another trust;
   ``SOURCE_TRUST=1`` (or ``2``) in its kit picks one.

.. important::

   ``join`` needs the trust's OMOP database, named in the kit as ``OMOP_EXTERNAL_HOST``: the node runs none, and a kit
   without the line is refused. A test trust sets one up first (:ref:`azure-vm-omop-postgres`). For a trust with its own
   data the kit also says ``TRUST_DATA_SEED=false``, or FLIP's sample studies are loaded into its PACS at first start. The
   hub admin adds both lines before packaging the tarball. With the UI download route below, install the kit and add them
   before ``kit-upload-ui``.

The hub admin hands the tarball to the node operator. From ``trust/deploy/terraform/azure/vm``, the
operator uploads it to the kit drop and installs it with ``join``:

.. code-block:: bash

   make kit-upload AZ_SUBSCRIPTION="$SUB" TARBALL=flip-trust-kit-<slot>-<date>.tar.gz
   make join       AZ_SUBSCRIPTION="$SUB" NAME=flip-trust-kit-<slot>-<date>.tar.gz KIT=<CODE> HUB=<env>
   make logs       AZ_SUBSCRIPTION="$SUB" UNIT=flip-join-<CODE>

A kit downloaded from the FLIP UI (:ref:`onboarding-kit-from-ui`) needs no hub admin and no tarball. It is
encrypted and the node takes a plain tarball, so ``kit-upload-ui`` asks for the passphrase on your machine, packs the
tarball, uploads it and removes its own copy:

.. code-block:: bash

   make kit-upload-ui AZ_SUBSCRIPTION="$SUB" FILE=<downloaded file> KIT=<CODE> HUB=<env>
   make join          AZ_SUBSCRIPTION="$SUB" NAME=flip-trust-kit-<CODE>.tar.gz KIT=<CODE> HUB=<env>

The kit file it creates stays in your checkout as ``trust/.env.<CODE>.<env>``: keep it, because an update kit carries
no keys and is merged into that file.

``join`` fetches the kit with the node's identity, installs its kit file (owner-only) with the
node's own settings appended, stages the FL kit for the client that reads it and runs
``up-onprem-trust``, whose readiness checklist must pass before anything starts and which ends by
checking the running stack (``make check-onprem-trust KIT=<CODE>`` on the node repeats that check). The node's FL
client dials the hub's FL edge outbound. The edge admits only declared trust addresses, so the FLIP
team must have added the node's egress address first (see :ref:`deploy-flip-node-azure-network`).

.. _azure-vm-omop-postgres:

**************************************
OMOP in Azure Database for PostgreSQL
**************************************

The node runs no OMOP database. It connects to the one the site already has, in Azure Database for PostgreSQL or any
PostgreSQL it reaches: :ref:`omop-managed-postgres` has the kit lines and the read-only login, and ``join`` refuses a kit
that names no database. A production site gives the server private access in its own VNet, and passes the node a subnet
that reaches it (``SUBNET_ID``).

Setting up a test database
==========================

A test trust has no OMOP of its own, so create one after ``apply`` and fill it before ``join`` (:ref:`omop-test-database`).

Create the server and its database, in a resource group of their own, so that ``destroy`` never touches them. On the
node's own network, ``apply`` prints its outbound IP, and the server's firewall admits that address alone:

.. code-block:: bash

   az provider register --subscription "$SUB" --namespace Microsoft.DBforPostgreSQL --wait   # once per subscription
   az group create --subscription "$SUB" -n <resource group> -l <location>
   az postgres flexible-server create --subscription "$SUB" -g <resource group> -n <server name> -l <location> \
     --version 17 --tier Burstable --sku-name Standard_B1ms --storage-size 32 \
     --admin-user omopadmin --admin-password '<password>' --public-access <outbound IP>
   az postgres flexible-server db create --subscription "$SUB" -g <resource group> -s <server name> -n trustomopdb

The server's name is ``<server name>.postgres.database.azure.com``: it goes in the kit file as
``OMOP_EXTERNAL_HOST``.

The admin's login travels in the kit tarball as ``omop-admin.env``. ``kit-upload-ui`` adds it when given
``OMOP_ADMIN_ENV_FILE``; with a hub admin's tarball, add it yourself:

.. code-block:: bash

   # a kit downloaded from the FLIP UI: install it, add OMOP_EXTERNAL_HOST to trust/.env.<CODE>.<env>, then upload it
   make -C ../../../.. install-kit FILE=<downloaded file> HUB=<env> KIT=<CODE> FL_KIT_OUT="$(mktemp -d)"
   make kit-upload-ui AZ_SUBSCRIPTION="$SUB" FILE=<downloaded file> KIT=<CODE> HUB=<env> OMOP_ADMIN_ENV_FILE=omop-admin.env

   # or a tarball whose kit file the hub admin has already given the line
   gunzip flip-trust-kit-<slot>-<date>.tar.gz
   tar -rf flip-trust-kit-<slot>-<date>.tar omop-admin.env && gzip flip-trust-kit-<slot>-<date>.tar
   make kit-upload AZ_SUBSCRIPTION="$SUB" TARBALL=flip-trust-kit-<slot>-<date>.tar.gz

   # set the database up, then join
   make prepare-omop AZ_SUBSCRIPTION="$SUB" NAME=<uploaded tarball> KIT=<CODE> HUB=<env>
   make logs         AZ_SUBSCRIPTION="$SUB" UNIT=flip-prepare-omop-<CODE>
   make join         AZ_SUBSCRIPTION="$SUB" NAME=<uploaded tarball> KIT=<CODE> HUB=<env>

``join`` deletes the admin's login from the node. The uploaded tarball is deleted from the kit drop within about 48 hours.

.. _deploy-flip-node-azure-upgrade:

******************************
Move the node to a new release
******************************

A node that has joined a hub moves to a new FLIP release with ``upgrade``, from ``vm/``. Its data stays: this is the
on-premises upgrade (:ref:`admin-upgrading-sites`), run on the node.

.. code-block:: bash

   make upgrade AZ_SUBSCRIPTION="$SUB" KIT=<CODE> HUB=<env>               # the release the hub runs
   make upgrade AZ_SUBSCRIPTION="$SUB" KIT=<CODE> HUB=<env> TAG=vX.Y.Z    # or a release you name
   make logs    AZ_SUBSCRIPTION="$SUB" UNIT=flip-upgrade-<CODE>

On the node, ``upgrade``:

#. Refuses unless the node joined as ``KIT`` and holds that trust's kit file for ``HUB``, with the line that names its
   OMOP database (:ref:`azure-vm-omop-postgres`).
#. Fetches the release tags and, without ``TAG``, asks the hub which release it runs. A hub on the ``sha-`` build of a
   release commit names that release; a hub on any other build is refused, and you pass ``TAG``.
#. Checks the release from the code the trust runs now. A move to an older release, or to a release whose images are
   not all published, is refused here, with nothing changed.
#. Moves the node's checkout to the release tag.
#. Runs ``make upgrade-onprem-trust KIT=<CODE> HUB=<env> TAG=<release> YES=1``: the readiness checklist, then the
   upgrade (pull the release's images, recreate what changed and upgrade XNAT in place, with no re-seed and no XNAT
   reset), then the node check.
#. Installs that release's ``flip-node``, once the upgrade has finished.

It runs as a unit on the node, so Run Command's time limit does not cut it off: follow it with ``make logs``. If it
stops after the checkout has moved, the checkout stays at the release and the node keeps the ``flip-node`` that
started the upgrade: fix what the log names and run the same ``make upgrade`` again. When the log says XNAT was backed
up and then stopped (an upgrade that moves an older layout stops it), the backup cannot be taken again with XNAT down:
resume with ``make upgrade ... TAG=<the same release> XNAT_PREPARED=1``, which skips it.

Keep the node running until the upgrade finishes: a ``make stop`` or the evening auto-shutdown part-way through stops
it, and it does not resume on its own. Start it well before the 19:00 shutdown, or turn the shutdown off for the day
(the Terraform variable ``auto_shutdown_enabled``).

``upgrade`` moves the code with a checkout and does not run the provisioning play again. The play sets up the host,
which a release upgrade does not need, and it would reset the ownership of the images directories for the FL backend
the node was first built with, not the joined kit's. When a release's notes ask for a host change, run
``make reprovision`` (without ``REF``) after the upgrade.

.. note::

   ``upgrade`` is newer than v0.18.0. On a node whose code is older, the node answers it with ``flip-node``'s usage
   line. Move its code once with ``make reprovision REF=vX.Y.Z``, the release you are moving to, then run
   ``make upgrade ... TAG=vX.Y.Z``. That reprovision runs the provisioning play under the running trust, with the
   effects above: it may restart Docker, and it sets the images directories' owners for the FL backend the node was
   first built with, which on a node that joined a kit for the other backend is the wrong one. Do it when no job is
   running.

``upgrade`` only moves forward: it refuses an older release and takes no ``FORCE``. Rolling a node back is not a node
command yet; talk to the FLIP team first.

******************
Operate and remove
******************

Run these from ``vm/`` with ``AZ_SUBSCRIPTION="$SUB"``, like every node command.

- ``make reprovision REF=<sha or vX.Y.Z>`` moves the node's code without rebuilding it, and leaves the running trust on
  its release: ``make upgrade`` moves both (:ref:`deploy-flip-node-azure-upgrade`). Without ``REF`` it runs the play
  again on the code the node is already at: the ref given to ``plan`` is the one for first boot only.
- ``make stop`` / ``make start`` deallocate and start the VM (a stopped VM costs only its disks,
  plus the NAT gateway on a standalone node). The VM also shuts itself down at 19:00 UK time by default.
- ``make destroy`` (with the same ``SUBNET_ID``) removes the node, its network and the kit drop,
  and keeps the bootstrap layer. It also deletes the self-test reports on the node.
- ``make destroy-bootstrap``, run in ``trust/deploy/terraform/azure``, removes the bootstrap layer.
  It refuses while a node or an AKS cluster exists.

***************
Troubleshooting
***************

- **First boot fails.** ``make status`` shows cloud-init's state and ``make logs
  UNIT=cloud-final`` its output; the portal's boot diagnostics show the serial console. Fix the
  cause in the repo, push, then ``make reprovision REF=<new sha>``.
- **The node cannot fetch its kit.** It retries for about five minutes, then names the HTTP
  status:

  - **403 right after an apply**: the node's read role is still propagating.
  - **403 that persists on a site subnet** (``SUBNET_ID``): the subnet lacks the
    ``Microsoft.Storage`` service endpoint the kit drop's firewall needs.
  - **404**: the kit was never uploaded or has expired (kits are deleted within about 48 hours).
- **kit-upload is refused (403).** Your public IP has changed since ``plan``: plan and apply
  again (or pass ``OPERATOR_IP=<ip>``).
- **A self-test check fails.** The report names it. Fix the cause in the repo and reprovision;
  do not edit the node by hand.
