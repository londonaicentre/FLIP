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

.. _deploy-flip-node-kubernetes:

########################################
Deploy on an existing Kubernetes cluster
########################################

The ``flip-trust`` Helm chart deploys the trust node onto a Kubernetes cluster the trust already runs. Use it when
the trust's platform team operates Kubernetes rather than standalone hosts. To build a cluster for the chart from
code instead, see :doc:`deploy-flip-node-aws-eks` or :doc:`deploy-flip-node-azure-aks`. This page is step 5 of
:doc:`onboarding-a-trust`.

As on every platform, **all traffic to the hub is outbound**. Every application Service is ``ClusterIP``; the one
optional inbound path is the DICOM receiver for a real PACS (see `Connect a real PACS`_).

.. admonition:: Before you start
   :class: note

   Do steps 1 to 4 of :doc:`onboarding-a-trust` first: you need the kit file and this trust's FL participant kit.
   When the node is deployed and its DICOM path verified, continue at step 6 there.

The chart is validated on single-node k3s, and its self-test passes on AKS (:doc:`deploy-flip-node-azure-aks`) and
Amazon EKS (:doc:`deploy-flip-node-aws-eks`) with both FL backends. On a cluster the trust runs itself, use k3s (see
`A self-managed cluster: k3s`_); kind is for development only. Read `Known limitations`_, particularly storage
and Pod Security, before choosing it for a production trust. The :gh:`Helm chart README <trust/deploy/helm/README.md>` has the full values
and secrets reference.

.. contents:: On this page
   :local:
   :depth: 1

******************
What gets deployed
******************

.. list-table::
   :header-rows: 1
   :widths: 30 50 20

   * - Values block
     - Service
     - Keeps data?
   * - ``trustApi``
     - API gateway; polls the Central Hub
     - No
   * - ``imagingApi``
     - DICOM image retrieval
     - No
   * - ``dataAccessApi``
     - OMOP database queries (plus a small approved-cohort store)
     - Yes
   * - ``flClient``
     - FL participant (FLARE or Flower)
     - No
   * - ``omopDb``
     - OMOP PostgreSQL database
     - Yes
   * - ``orthanc``
     - DICOM PACS (mocked)
     - Yes
   * - ``xnat.web``, ``xnat.db``
     - XNAT and its database
     - Yes
   * - ``webProxy``
     - The HTTPS proxy in front of the web UIs: XNAT, Orthanc and MONAI Label
     - Yes (the generated CA)
   * - ``observability.loki``, ``.alloy``, ``.grafana``
     - Log storage, log collection (a DaemonSet) and dashboards
     - Yes (Loki, Grafana)

OMOP can be in a PostgreSQL database outside the cluster instead, such as a cloud's managed one: set
``OMOP_EXTERNAL_HOST`` in the kit file (`OMOP in a managed PostgreSQL`_).

*************
Prerequisites
*************

The requirements every trust node shares (trust data, Central Hub, network) are on :doc:`deploy-trust-node`.

Deployment host
===============

The machine you run the ``make`` targets from. It needs a FLIP checkout and:

- ``kubectl`` 1.28 or newer, configured for the target cluster;
- ``helm`` 4.x (the version CI tests; 3.16 or newer also works);
- ``uv``, which runs the kit sync and upgrade scripts with the Python and PyYAML they declare;
- Python 3, for ``make status``;
- ``docker`` only for a kind development cluster, where ``stage-kit`` copies through it (see
  `Step 3 — Stage the FL participant kit`_). On any other cluster it is not needed.

Cluster
=======

- **Kubernetes 1.28 or newer** (EKS, AKS or on-prem).
- **Room for the chart's resource requests: about 7 CPU and 14 GiB with the defaults.** The FL client alone requests
  4 CPU and 8 GiB, so on a smaller node it stays ``Pending``. On a single 4-CPU, 16 GiB node, add
  ``values-small-node.yaml`` (``K8S_PLATFORM_VALUES`` in the kit, or ``PLATFORM_VALUES=``): it lowers the requests and
  keeps the limits.
- **Synchronised clocks on every node**: ``chrony`` or ``systemd-timesyncd`` with a time server the node can reach,
  so that ``timedatectl`` on the node shows ``System clock synchronized: yes``. A Flower hub refuses a trust whose
  clock is more than **5 seconds** ahead of its own, and the FL client's log does not say why
  (:ref:`ts-fl-clock-ahead`).
- **A default StorageClass.** Without one, every PersistentVolumeClaim stays ``Pending``. Default sizes are below;
  change any with ``<block>.persistence.size`` and pick a class with ``<block>.persistence.storageClassName``.
- **A CNI that enforces NetworkPolicy** (Calico, Cilium, Antrea and similar). On one that ignores them, such as
  default flannel, the chart's policies render but do nothing (k3s pairs flannel with its own policy controller, so
  it does enforce them).
- **The API server's address, where it does not listen on 443.** XNAT's Container Service (which runs dcm2niix as
  Jobs) and NVFLARE's job launcher call the Kubernetes API, and NetworkPolicy matches the API server's real endpoint,
  not the ``kubernetes`` Service. k3s and kind listen on 6443, minikube on 8443: find it with
  ``kubectl get endpointslices -n default -l kubernetes.io/service-name=kubernetes`` and set
  ``networkPolicies.apiServer`` (``cidrs`` and ``port``). AKS and EKS listen on 443, which the chart already allows.
- **RBAC.** Cluster-admin works. The least an account needs is the built-in ``admin`` role in the trust's
  namespace, the right to write ResourceQuotas there (``admin`` only reads them, and the chart creates one for
  XNAT's conversion jobs), and the namespace created for it by a cluster administrator. ``make preflight`` names any
  kind of object the account cannot create before the deploy starts. The namespace is ``flip-trust`` unless you pass
  ``NAMESPACE=``. Reading StorageClasses is optional (the preflight's default-class check). ``stage-kit`` and
  ``stage-vocab`` outside kind also read the nodes and create and exec into a root pod with a ``hostPath``, which is
  as good as root on that node (Step 3). The roles to grant are under :ref:`ts-k8s-namespaced-account`.

.. list-table:: Default volume sizes
   :header-rows: 1
   :widths: 50 20 30

   * - Volume
     - Size
     - Survives uninstall?
   * - Shared images (imaging-api and FL client)
     - 100Gi
     - No
   * - XNAT archive
     - 100Gi
     - No
   * - Orthanc
     - 50Gi
     - No
   * - XNAT database
     - 20Gi
     - Yes
   * - OMOP database
     - 10Gi
     - Yes
   * - Loki
     - 10Gi
     - Yes
   * - Approved-cohort store (data-access-api)
     - 5Gi
     - No
   * - Grafana
     - 1Gi
     - No

Every volume is ``ReadWriteOnce`` by default. On a **multi-node** cluster, see `Known limitations`_.

These sizes are requests. k3s's default ``local-path`` class neither sets the space aside nor enforces it: the volumes
share the free space of the node's disk, so size that disk for the data the trust will hold.

GPUs
====

GPU training needs the `NVIDIA GPU Operator <https://github.com/NVIDIA/gpu-operator>`_ and an NVIDIA driver of
**580 or newer** on the GPU nodes, because the FL images ship PyTorch built for CUDA 13. The operator installs the
driver itself, so pin its ``driver.version`` to a 580+ release, or set ``driver.enabled=false`` and pre-install one on
the node. Then set ``flClient.gpu.enabled: true`` and ``flClient.gpu.count: 1`` (on NVFLARE the chart accepts only 1;
see `Key values`_). The client then requests ``nvidia.com/gpu`` (``flClient.gpu.allocation: devicePlugin``, the
default), so Kubernetes reserves a GPU for it and places it on a node that has one. On a single node with no device
plugin, whose default container runtime is ``nvidia`` (a k3s workstation), set ``flClient.gpu.allocation: runtime``
instead: the pod then takes that node's GPU 0 without a reservation.

The trust offers the FL scheduler only the GPUs it is configured with. A trust left at the default
``flClient.gpu.enabled: false`` offers none, so every job that asks for a GPU waits and then fails, and the hub shows
the trust as "waiting for resources". To lend a cluster's GPUs one per job instead of holding one around the clock,
use NVFLARE job pods (``flClient.nvflare.jobPods``, with ``maxGpus`` set to the GPUs FLIP may use); see the chart
README's "NVFLARE job pods" section.
With job pods, each project's job gets its NVFLARE study entry (its job image, and the mount of its own studies) when
it starts at this trust: there is nothing to run after an approval or an upgrade.

Job pods are NVFLARE only, and the chart refuses them with ``flBackend: flower``. Before a trust that uses them
switches to Flower (``FL_BACKEND=flower`` in its kit), give the GPU to the client in the values file that turns them on
(usually the one its kit names in ``K8S_PLATFORM_VALUES``): ``flClient.nvflare.jobPods.enabled: false``, with
``flClient.gpu.enabled: true`` and ``flClient.gpu.count: 1`` as above. Otherwise ``upgrade-trust-k8s`` stops at the
preflight, which prints the chart's error.

Extra network egress
====================

On top of :ref:`deploy-trust-node-network`:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Destination
     - Needed for
   * - FL server, the kit's FL port
     - ``sync-kit`` adds this port to the chart's egress policy for you.
   * - ``github.com``, ``codeload.github.com``, ``raw.githubusercontent.com``
     - The sample-data seed job (``trustData.seed``) fetches its scripts from FLIP's repository, on install and on
       every upgrade while it is enabled. It also needs the sample-data hosts in the general table. Neither is needed
       with ``TRUST_DATA_SEED=false`` in the kit (see Step 1).

To restrict egress further, see :gh:`NETWORK-POLICY.md <trust/deploy/helm/NETWORK-POLICY.md>`.

A self-managed cluster: k3s
===========================

For a trust that runs its own Kubernetes, use single-node `k3s <https://k3s.io>`_, the shape FLIP tests; kind is
for development only. *Who: the node's administrator, with root for the install only.*

.. code-block:: shell

   curl -sfL https://get.k3s.io | sudo INSTALL_K3S_EXEC="--data-dir /data/k3s --disable traefik \
     --default-runtime nvidia" sh -
   sudo install -D -o "$USER" -m 600 /etc/rancher/k3s/k3s.yaml ~/.kube/config   # once, for the operator

- ``--data-dir``: where container images and every PersistentVolume go (the default ``local-path`` StorageClass
  writes under ``<data-dir>/storage``). Pick a disk with room for the volumes above plus about 30 GB of images.
  This is the Kubernetes counterpart of a Compose trust's ``FLIP_DATA_ROOT``: the chart's stores are volumes, so
  k3s places them, not the kit. Set ``FLIP_DATA_ROOT`` in the kit too, on the same disk, and the two folders staged
  straight onto the node go under it: the FL kit (Step 3) and the vocabulary (`Load the OMOP core vocabulary`_).
- ``--disable traefik``: the chart brings no Ingress, and nothing on the node needs to listen on 80 or 443.
- The kubeconfig is cluster-admin, and with ``hostPath`` pods that is root on the node, so keep it ``600`` and copy
  it only to the operator. Its context is ``default`` (``KUBE_CONTEXT=default``).
- ``--default-runtime nvidia``: on a GPU node only, once the NVIDIA driver (580 or newer) and the NVIDIA Container
  Toolkit are installed. The chart sets no ``runtimeClassName``, so pods reach the GPU only through containerd's
  default runtime. To add it to an existing install, put ``default-runtime: nvidia`` in
  ``/etc/rancher/k3s/config.yaml`` and run ``sudo systemctl restart k3s``; pods that use the GPU, and the device
  plugin, pick it up only when recreated.

Then, as the operator, without root:

- Install ``kubectl`` (the server's version) and ``helm`` in your own ``PATH``, ahead of ``/usr/local/bin``. k3s's
  ``/usr/local/bin/kubectl`` is a link to the k3s binary, which, run as a normal user, unpacks itself into
  ``~/.rancher`` (about 300 MB).
- k3s enforces NetworkPolicy, and its API server listens on the node's address, port 6443. Set
  ``networkPolicies.apiServer`` to the node's address (see `Cluster`_), for example in your values file:

  .. code-block:: yaml

     networkPolicies:
       apiServer:
         cidrs: ["<node IP>/32"]
         port: 6443

  Without it ``xnat-init`` fails with ``Container Service cannot reach its kubernetes backend``, and with job pods
  no job pod is ever created.
- On a GPU node, install the `NVIDIA device plugin <https://github.com/NVIDIA/k8s-device-plugin>`_ (or the GPU
  Operator). The plugin's chart runs only on nodes labelled by Node Feature Discovery or
  ``nvidia.com/gpu.present=true``; without Node Feature Discovery, label the node yourself:

  .. code-block:: shell

     helm repo add nvdp https://nvidia.github.io/k8s-device-plugin
     helm upgrade --install nvdp nvdp/nvidia-device-plugin --namespace nvidia-device-plugin --create-namespace
     kubectl label node <node> nvidia.com/gpu.present=true
     kubectl get node <node> -o jsonpath='{.status.allocatable.nvidia\.com/gpu}'   # the GPU count

- Stage the FL kit with ``stage-kit`` (Step 3). It reaches the node through a short-lived pod, so it needs no
  docker or shell on the host.

*****************************************************
Step 1 — Check out the release and copy in the kit
*****************************************************

*Who: trust operator.* Run this and every later command from the repo root of a FLIP checkout. ``<env>`` is the
``HUB`` value the kit was made for (``prod`` or ``stag``).

.. code-block:: shell

   git fetch --tags origin && git checkout v<X.Y.Z>   # the release the hub runs
   cp <received kit file> trust/

The chart templates come from the checkout, so never deploy from a branch tip. The chart never registers anything
itself: the kit file ``trust/.env.<CODE>.<env>`` is what the admin's registration produced.

**A trust with real data:** add ``TRUST_DATA_SEED=false`` to the kit file before the first deploy. Every
``deploy-trust-k8s KIT=<CODE>`` and ``upgrade-trust-k8s`` then turns the chart's mock-data seed job off
(``trustData.seed.enabled``), so FLIP's sample data never reaches your OMOP database or PACS. Any other ``deploy``
that names ``KIT=<CODE>`` turns it off as well, with or without the override; only a ``deploy`` naming no kit leaves
the chart's default, which seeds. On AKS and EKS, ``join`` installs the kit from the tarball and deploys in
one step, so ask the hub admin to add the line before packaging the kit. Leave it unset on a test trust. A test trust
that takes part in imaging rounds also needs ``trustData.seed.orthanc: true`` in your values file (see `Key values`_):
the default seeds OMOP only, so its cohorts match patients whose studies its PACS does not have. For the
DICOM vocabulary that normally comes with the sample data, see :ref:`onprem-core-vocabulary`.

**A test trust on FL slot 3 or above** shares its sample data with another trust. The sample data has two
partitions, and the seed takes the trust's slot (``FL_KIT_SLOT_NUMBER`` in the kit) wrapped round them: slot 3 gets
partition 1, slot 4 partition 2. To pick one, set ``SOURCE_TRUST=1`` (or ``2``) in the kit, or
``trustData.seed.sourceTrust`` in your values file, before the first deploy.

**********************************
Step 2 — Generate the secrets file
**********************************

*Who: trust operator*

The kit holds the per-trust keys. The chart's other secrets (OMOP, XNAT, Orthanc and Grafana passwords) go in
``values-secrets.yaml``, generated from the kit:

.. code-block:: shell

   python3 trust/deploy/helm/scripts/generate_values.py \
     --env-file trust/.env.<CODE>.<env> \
     --output-dir build --secrets-file trust/deploy/helm/values-secrets.yaml

This writes ``trust/deploy/helm/values-secrets.yaml`` (mode ``0600``). The other file it writes,
``values-override.yaml``, goes to the gitignored ``build/``: the deploy does not read it, and the chart's own copy is
tracked, so writing over it would stop the next upgrade's ``git checkout``. It builds ``orthanc-registered-users`` from
the kit's ``ORTHANC_USERNAME`` and ``ORTHANC_PASSWORD``, as Compose does; Orthanc will not start without it.

.. warning::

   ``values-secrets.yaml`` holds live trust credentials. It is gitignored; never commit it. The tracked
   ``values-secrets.yaml.example`` is only a field reference with every slot empty.

XNAT's administrator
====================

FLIP configures XNAT as its own administrator, ``flipAdmin`` (the chart's ``xnat.web.adminUser``), with the kit's
``XNAT_ADMIN_PASSWORD``, and disables XNAT's built-in ``admin`` account, as XNAT recommends for a production site.
XNAT never runs on its factory ``admin`` / ``admin``: on a new database, xnat-web creates ``admin`` with
``XNAT_ADMIN_PASSWORD``. The ``xnat-init`` job then signs in as ``admin``, creates ``flipAdmin`` and disables
``admin``. Every later deploy signs in as ``flipAdmin``. ``new_trust.py`` mints ``XNAT_ADMIN_PASSWORD`` for you;
otherwise set it to the trust's own value (for example from ``openssl rand -hex 24``) before the first deploy.

``flipAdmin`` holds XNAT's ``non_expiring`` role. XNAT expires a password a year after it was set and then
refuses the account's API calls, which would stop every deploy.

**A trust installed before FLIP#1569** still runs as ``admin`` with ``XNAT_ADMIN_PASSWORD``. Its next deploy
migrates it the same way: it creates ``flipAdmin`` with that password and disables ``admin``. Nothing changes in
the kit.

**A kit whose** ``XNAT_ADMIN_PASSWORD`` **is still** ``admin``, the value the kit template used to ship, gives
every site the same password. Put a new value in the kit, generate the secrets file again and deploy: the
``xnat-init`` job signs in with ``admin`` once, sets the kit's new password and carries on. This works only while
XNAT still holds ``admin``. Any other password is changed in XNAT first, as below. Do the same for
``XNAT_SERVICE_PASSWORD`` if it is still ``flip``. Every deploy sets the service account's password to the kit's, so
changing only the kit is enough there.

**People use their own accounts.** ``flipAdmin`` is FLIP's account for configuring XNAT. It is not for people
to sign in with. FLIP creates an XNAT account for each member of an approved project. An administrator who needs
one signs in as ``flipAdmin`` once, creates a personal account with the roles they need, and uses that account
from then on.

**Changing the password later.** Change ``flipAdmin``'s password in XNAT first, signed in with the current one. Then
put the same value in the kit's ``XNAT_ADMIN_PASSWORD``, generate the secrets file again and deploy.

.. warning::

   Do not change only the kit, unless XNAT still holds ``admin`` (above). XNAT then accepts the password for
   neither account, the ``xnat-init`` job
   fails, and every retry counts towards XNAT locking the account after about 20 failed sign-ins.

*************************************
Step 3 — Stage the FL participant kit
*************************************

*Who: trust operator*

**The chart never fetches the FL kit.** A trust holds no FLIP AWS credentials, so the kit must be on the node before
the FL client starts.

**A kit downloaded from the FLIP UI** (:ref:`onboarding-kit-from-ui`) needs no ``KIT_SRC``. One command decrypts it,
creates or updates the kit file and stages its FL files, so run it before Step 2 and skip the rest of this step:

.. code-block:: shell

   make -C trust/deploy/helm install-kit FILE=<downloaded file> KIT=<CODE> HUB=<env> KUBE_CONTEXT=<kube-context>

On a trust that is already running, follow it with ``make -C trust/deploy/helm restart-fl-clients
KUBE_CONTEXT=<kube-context>`` while no FL job runs: a running FL client keeps the kit it started with.

``NODE`` and ``KIT_MOVED`` mean what they mean for ``stage-kit`` below, and ``KIT_SOURCE=secret`` writes the kit
Secret instead (see the managed-cluster section). The decrypted FL files exist only for the length of the command, in
an owner-only folder under the chart's ``build/``.

**A kit that came as a tarball** is staged from its folder:

.. code-block:: shell

   make -C trust/deploy/helm stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<slot-kit-dir> KUBE_CONTEXT=<kube-context>

- ``KIT_SRC`` is the slot's own kit: for FLARE the folder holding ``local/``, ``startup/`` and ``transfer/``; for
  Flower ``certificates/`` and ``keys/`` with this slot's credential only. The target reads the backend from that
  shape and refuses a folder with neither shape or both (``FL_BACKEND=nvflare|flower`` overrides).
- ``KUBE_CONTEXT`` is required, so the kit never lands in whichever cluster ``kubectl`` happens to point at.
- The kit goes to the path the kit file names: ``fl-kit/`` under its ``FLIP_DATA_ROOT``, else its ``FL_KIT_DIR``
  (``/opt/flip/fl-kit`` in every kit as shipped). Every deploy and upgrade of that kit mounts the same path, so pass
  the same ``KIT`` and ``HUB`` here and at the deploy; a ``KIT`` that names no kit file is refused. Any previous kit
  there is removed first. To use another path, set it in the kit file before you stage. To move a deployed trust's
  kit (a ``FLIP_DATA_ROOT`` added to its kit file moves it too), change the kit file, then pass ``KIT_MOVED=1`` to
  ``stage-kit`` and to the next deploy or upgrade: without it, ``stage-kit`` refuses to stage anywhere else than the
  release mounts, and a deploy that would change that path stops before it changes anything. Once the FL client is
  running from the new path, delete the old folder on the node yourself: ``stage-kit`` clears only the folder it
  copies to, and the old one still holds the kit's private key.
- ``NODE=<name>`` names the node the kit goes to. A one-node cluster needs none. With several, ``stage-kit`` refuses
  to guess: name the node the FL client runs on, which is imaging-api's unless ``flClient.affinity`` says otherwise.

.. note::

   On a kind development cluster ``stage-kit`` copies with ``docker cp``. On any other cluster (k3s, a VM) it starts
   a short-lived root pod on the node, with the kit's path mounted as a ``hostPath``, and copies with
   ``kubectl cp``. That needs no docker or shell on the host, but RBAC to read the nodes and to create and exec
   into that pod, which is as good as root on the node. If the cluster will not run the pod, ``stage-kit`` prints
   the same steps as one command to run as root on the node. A namespace under Pod Security ``baseline`` refuses
   every ``hostPath``, the chart's own kit mount included, so use the kit Secret below there. Otherwise place the
   kit at that path by your site's own means, owned by uid 1000 (FLARE) or 49999 (Flower) and readable by no one
   else. On a host
   shared with people, check that uid isn't a person's account: whoever holds it can read the kit's private key.

If you skip this step, the FL client pod stays ``Pending`` with a ``hostPath type check failed`` event naming the
missing path.

On a managed cluster (AKS, EKS): the kit from a Secret
======================================================

A managed node pool replaces nodes at will, so nothing may live on one. Put the kit in a Secret instead and deploy
with ``flClient.kit.source=secret``:

.. code-block:: shell

   make -C trust/deploy/helm kit-secret KIT_SRC=<slot-kit-dir> KUBE_CONTEXT=<kube-context>
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> \
     PLATFORM_VALUES=values-aks.yaml KUBE_CONTEXT=<kube-context>

- ``values-aks.yaml`` carries what belongs to a managed cluster rather than to the trust: the kit from the Secret,
  XNAT's Postgres data below the fresh disk's ``lost+found``, and no OMOP database in the cluster.
  ``PLATFORM_VALUES`` layers it after the per-trust override. Better, put ``K8S_PLATFORM_VALUES=values-aks.yaml`` in the kit file: every
  ``deploy``, ``deploy-trust-k8s`` and ``upgrade-trust-k8s`` with that ``KIT`` then applies it. A run without it
  moves XNAT's PGDATA back to the volume root (its database crash-loops), starts an empty OMOP database
  and looks for the kit on the node (the FL client stays ``Pending``).
- On EKS the overlay is ``values-eks.yaml`` (the same settings, for the EBS CSI default class, plus XNAT's archive
  on the ``ReadWriteMany`` ``xnat-efs`` class). The
  :doc:`EKS root <deploy-flip-node-aws-eks>` creates the cluster and runs both steps for you with
  ``make -C trust/deploy/terraform/aws/eks join``; the :doc:`AKS root <deploy-flip-node-azure-aks>` does the same
  with ``make -C trust/deploy/terraform/azure/aks join``.
- The overlays live beside the chart in the repository, not in the packaged chart, so a deploy from a chart tarball
  passes a checkout's copy by path.
- ``kit-secret`` makes one key per mounted file in ``<release>-flip-trust-fl-kit``. It refuses a kit missing its
  backend's files, a nested directory, or more than a Secret's 1 MiB, and a Flower kit holding anything beyond
  ``certificates/ca.crt`` and one ``keys/supernode_credentials_<slot>``, so a whole provisioning tree never lands
  in one trust's Secret. Set ``flClient.kit.secretName`` only for a Secret you build yourself with
  ``scripts/kit_secret.py --name``.
- At pod start the ``stage-fl-kit`` init container copies the files into the pod's own kit volume, because a Secret
  volume is read-only and NVFLARE writes into ``local/``, ``startup/`` and ``transfer/``. That volume lives as long
  as the pod, so anything NVFLARE leaves in ``transfer/`` goes with it.

***************
Step 4 — Deploy
***************

*Who: trust operator*

.. code-block:: shell

   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> [KUBE_CONTEXT=<ctx>]

This runs, in order:

#. **Override.** Regenerates ``trust/deploy/helm/k8s-trust-<CODE>.yaml`` from the kit: hub URL, FL backend, image
   tag, kit path, the FL server's egress port and whether the mock-data seed runs. The file holds no secrets and is
   rewritten on every deploy, so **do not edit it by hand**.
#. **Preflight.** Checks tools and versions, cluster access, a default StorageClass, the chart files and the kit, and
   runs ``helm lint``. A failed required check stops the deploy; a missing default StorageClass is only a warning.
#. **Install.** ``helm upgrade --install`` of release ``trust-release`` into namespace ``flip-trust``, with the
   chart's ``values.yaml``, ``values-secrets.yaml`` and the override, in that order. It then waits for the core
   workloads to roll out and runs the ``xnat-init`` job (see the wait budget below).
#. **Keys.** Patches the kit's per-trust keys into the release Secret and restarts trust-api, imaging-api and
   data-access-api. This runs even if the install step failed, so trust-api never polls with a stale key; the
   command still exits with the install's status.

To check a host before deploying, run the preflight alone:
``make -C trust/deploy/helm preflight KIT=<CODE> HUB=<env>``.

.. note::

   The chart's plain ``make -C trust/deploy/helm deploy`` installs the chart **without** the per-trust override
   and without patching the keys. Use the ``deploy-trust-k8s KIT=<CODE>`` form above for a registered trust; the
   repo-root ``make deploy-trust-k8s KIT=<CODE> HUB=<env>`` runs the same recipe.

The preflight refuses a first install that has no ``values-secrets.yaml`` (step 2) on a cluster that holds no trust
Secret: the chart would create none, and every pod would wait on it for the whole ``HELM_TIMEOUT``. If an earlier
install was interrupted in that state, see :ref:`ts-k8s-pending-install`.

The wait budget: ``HELM_TIMEOUT``
=================================

The deploy waits for the core workloads to roll out, then for the ``xnat-init`` job, which configures XNAT after
install. ``HELM_TIMEOUT`` (default ``45m``) bounds each of those waits (the rollout wait is one budget shared by all the
core workloads), and the standalone ``make -C trust/deploy/helm xnat-init`` uses the same budget. Time one run on
your cluster (``kubectl get job -n flip-trust -w``), then raise it if needed:

.. code-block:: shell

   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> HELM_TIMEOUT=60m

.. warning::

   Set below the job's real duration, the deploy fails **after** the new release is applied and rolled out, with
   ``xnat-init did not complete``. The job itself keeps running in the cluster; re-run
   ``make -C trust/deploy/helm xnat-init`` once it has finished or with a larger budget. Run with no values, as the
   message prints it, it renders the job from the values the release was deployed with.

If you add ``--wait`` to your own ``helm upgrade``, note that Helm 4 waits until workloads are genuinely ready, so size
``--timeout`` for the slowest service rather than for the API call.

******************************
Step 5 — Verify the DICOM path
******************************

*Who: trust operator*

Polling (step 6 of :doc:`onboarding-a-trust`) does not prove imaging works: the two share no code. Run both checks;
neither implies the other.

.. code-block:: shell

   make -C trust/deploy/helm status [KUBE_CONTEXT=<ctx>]
   make -C trust/deploy/helm smoke-cstore [KUBE_CONTEXT=<ctx>]

``status``
   Shows the Helm release and runs the chart's health checks: pod readiness, volumes, HTTP endpoints, and that XNAT
   in each running ``xnat-web`` pod lists every plugin and answers its DQR route.

``smoke-cstore``
   Sends a real DICOM C-STORE from Orthanc to XNAT and checks XNAT received it. It needs an Orthanc that already
   holds an instance (``trustData.seed.orthanc: true``). Exit 0 is a pass and 1 a failure. An **inconclusive** result
   prints a yellow warning but still exits 0: re-run it with the PACS idle before trusting the path.

.. important::

   A DICOM C-ECHO is not a substitute. It never reaches XNAT's importer and passes even when every store is aborted.

The trust self-test
===================

``make -C trust/deploy/helm selftest KUBE_CONTEXT=<ctx>`` runs the acceptance checklist that every trust shape
shares, the same one as the VM node self-test, against the deployed release:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Check
     - Passes when
   * - services ready
     - Every Deployment, StatefulSet and DaemonSet of the release has finished rolling out (all replicas updated and
       ready, no old pod left).
   * - fl kit delivered
     - The FL client sees its kit (``/app/startup/fed_client.json``; Flower: ``/certs/ca.crt`` and ``/keys``).
   * - trust-api / imaging-api / data-access-api health
     - Each answers its own ``/health`` with ``"status":"ok"``.
   * - omop seeded
     - ``omop.image_occurrence`` has rows (persons alone may be Synthea's).
   * - orthanc seeded
     - Orthanc holds studies.
   * - orthanc requires auth
     - Orthanc answers 401 without credentials.
   * - xnat c-store
     - ``smoke-cstore`` exits 0; its inconclusive exit 2 fails the check.
   * - dcm2niix conversion
     - The smallest CR, CT, MR or PET series among the first 50 Orthanc lists, imported into a throwaway
       ``FLIPSELFTEST`` project, is converted by a dcm2niix job: its container ends ``Complete`` and the scan holds a ``.nii``/``.nii.gz`` file within 10 minutes
       (``--conversion-timeout``).
   * - gpu driver
     - ``nvidia-smi`` answers on the machine the self-test runs on. It fails whenever ``nvidia-smi`` fails, notably
       after an NVIDIA library update without a reboot (``Driver/library version mismatch``), which stops every new
       GPU pod; with no ``nvidia-smi`` it warns. It runs only when the release asks for a GPU (the FL client's
       ``flClient.gpu.enabled``, NVFLARE job pods with ``maxGpus``, or MONAI Label's ``gpu.enabled``) and the
       kubeconfig's API server is a loopback address or local socket (k3s's own kubeconfig, on the node); a server
       named by the node's own IP counts as another machine. Otherwise it skips and says why. ``upgrade-trust-k8s``
       refuses to start in the same state, before anything is replaced (``SKIP_GPU_CHECK=1`` overrides). The
       automatic upgrade agent does not check it: on a GPU node, reboot after an NVIDIA driver update before its
       next tick.
   * - fl client running
     - The FL client is running, with no restart, at two samples 45 s apart.
   * - hub heartbeat
     - Only with ``HUB_CHECK=1``, otherwise skipped: trust-api's last heartbeat reached the hub and the hub holds the
       same key. A heartbeat the hub refused, for a wrong API key for example, fails this row.
   * - declared endpoints reachable
     - Only with ``HUB_CHECK=1``: the hub API answers trust-api's pod, and the FL server answers the FL client's
       (through the pod's proxy on Flower, as the client's own traffic goes).
   * - clock matches hub
     - Only with ``HUB_CHECK=1``: the clock of trust-api's pod, which is its node's, compared with the hub's, read
       from the ``Date`` header of the hub's ``/health`` answer to within about a second. A Flower hub refuses a trust
       more than 5 seconds ahead or 305 behind (:ref:`ts-fl-clock-ahead`), so either fails the row. A reading too
       close to the 5 second limit to tell, or more than 60 seconds behind, is a **warning**. On a cluster with
       several nodes, the FL client's node is not asked if it is another one.
   * - undeclared destinations blocked
     - Two hosts no trust needs (``example.com``, ``www.wikipedia.org``) do not answer on 443 from the trust-api and
       FL client pods. One that answers is a **warning** that names it and does not fail the self-test: what your
       network allows is your decision. A firewall's block page or a TLS-inspecting proxy answering in their place
       counts as blocked. It is a sample of two hosts, not a proof. The chart's default egress policy
       allows 443 to any address, so expect the warning unless you have narrowed it
       (:gh:`NETWORK-POLICY.md <trust/deploy/helm/NETWORK-POLICY.md>`) or a firewall does.
   * - fl client isolated
     - The FL client's pod connects to imaging-api and to none of Orthanc (4242, 8042), XNAT (8104, 8080) and the OMOP
       database (5432), each tried by pod address. The FL client runs the researcher's code, so one that answers
       **fails** the self-test. The chart's NetworkPolicies are what keep it out: this row fails on a cluster whose
       network plugin does not enforce them, or with ``networkPolicies.enabled`` off.
   * - no configuration drift
     - Every object of the release matches the manifest Helm deployed (``kubectl diff``), and nothing but Helm and the
       cluster's own controllers has set a field the manifest does not declare. A failure names each object, and for a field set by hand,
       which field, by what and when. It never prints a value. ``kubectl rollout restart``, labels and annotations
       added by hand, and the kit keys ``patch-kit-secrets`` writes are not drift; a chart label or annotation that
       was changed is.

Each report is headed by what it checked (the release, each service's image, the hub when ``HUB_CHECK=1``, and the
version of the checks) and closes with a **Not covered** list: what a pass of its rows does not show.

A check that needs sample data the release does not load passes as *skipped*, with the reason:

- With ``trustData.seed.enabled`` off (``TRUST_DATA_SEED=false`` in the kit) the release holds your own data:
  ``omop seeded``, ``xnat c-store`` and ``dcm2niix conversion`` skip, so no study is sent, and ``orthanc seeded``
  skips while Orthanc holds no study.
- With only ``trustData.seed.orthanc`` off (the chart default): ``orthanc seeded``, ``xnat c-store`` and
  ``dcm2niix conversion`` skip while Orthanc holds no study. If it holds studies anyway, loaded another way, the
  self-test sends one to XNAT and converts one series, as a cohort pull would.
- ``dcm2niix conversion`` also skips when Orthanc holds no CR, CT, MR or PET series, for example only DX chest
  X-rays: XNAT's Container Service does not convert those (X-ray projects read DICOM, with conversion off).

- **No hub needed.** An unreachable hub or FL server is not a failure, unless you ask for the heartbeat row with
  ``HUB_CHECK=1`` on a release that is joined to a hub.
- **No extra permissions in the cluster.** The checks run in pods the release already has, so the self-test adds no
  RBAC or NetworkPolicy exception. The drift row is the exception to "in a pod": it reads the release with your own
  ``helm`` and ``kubectl``, and ``kubectl diff`` needs the right to dry-run a patch of the release's objects.
- **Conversion check.** A C-STORE alone shows XNAT received a study, not that this cluster can convert it. So the
  check starts one dcm2niix job and deletes its ``FLIPSELFTEST`` project when it ends, pass or fail. If other
  conversions are queued, its job waits for a slot under the cap (:ref:`ts-k8s-dcm2niix-jobs-cap`), so run the
  self-test on an idle trust.
- **Report.** It writes ``selftest-k8s-<backend>-<stamp>.json``, ``.md`` and ``.html`` (and ``latest-k8s-<backend>.md``
  and ``.html``; the HTML is one page that needs no internet access to open or print) under
  ``SELFTEST_OUT`` (default ``build/selftest/`` in the checkout) and exits non-zero on any failure.

Continue at step 6 of :doc:`onboarding-a-trust`.

*****************************
Load the OMOP core vocabulary
*****************************

*Who: trust operator.* Why the vocabulary is needed, and how to export it, is step 7 of :doc:`onboarding-a-trust`.
After a default install, Helm prints a warning that it is not loaded. If you already have the folder, do steps 1 to 3
before the first deploy and Step 4 loads it in the same run. The chart loads it from a folder you stage
onto the node; it fetches nothing and needs no cloud credentials, so this works without AWS access:

1. Get the vocabulary as a folder of Athena CSVs. With access to the AI Centre bucket, run
   ``make -C trust/deploy/helm download-vocab`` on your own machine (it uses your AWS CLI profile). Otherwise export
   it from OHDSI Athena as step 7 of :doc:`onboarding-a-trust` describes, and unzip the export into a folder.
2. Stage it onto the node: ``make -C trust/deploy/helm stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<folder>
   KUBE_CONTEXT=<kube-context>``. It lands at ``omop-vocab/`` under the kit's ``FLIP_DATA_ROOT``, else
   ``/opt/flip/omop-vocab``, the same way ``stage-kit`` reaches the node (Step 3). With more than
   one node, name it with ``NODE=<name>`` and pin the load job to it with ``omopDb.vocabLoad.nodeSelector`` (for
   example ``kubernetes.io/hostname: <node>``). The folder is read only for the first load: once the database holds the
   vocabulary, later upgrades skip it, so you may remove it.
3. Set ``OMOP_VOCAB_DIR`` in the kit to the path ``stage-vocab`` printed (the kit ships the line commented out:
   remove the ``#`` and put your path), then run (or re-run) Step 4. The full roster loaded in about eight minutes on
   an NVMe disk; on slower storage allow up to the 25 minutes step 7 of :doc:`onboarding-a-trust` gives. ``sync-kit`` writes it into
   ``omopDb.vocabLoad.hostPath`` and a load job runs after each install or upgrade, loading only what is missing.

.. warning::

   The load runs as a Helm hook. If the vocabulary is not loaded yet and nothing is staged at that path on the node
   the job runs on, the hook fails and **the whole release is marked failed**, not just the vocabulary load. The
   deploy does not roll it back.

``values-aks.yaml`` and ``values-eks.yaml`` keep the load off, because a managed node pool keeps nothing staged on a
node; ``NO_VOCAB_LOAD=1`` does the same for ``sync-kit`` on any other cluster. Load the vocabulary there with the loader
from :ref:`onprem-core-vocabulary` over a ``kubectl port-forward`` to the ``omop-db`` service, or run the trust
without it: cohort queries that name concepts through ``omop.concept`` then return nothing. The x-ray tutorial ships
``query_novocab.sql`` for this, and ``make e2e_smoke`` on a dev stack (``HUB`` unset) smokes such a trust with it.
With ``HUB`` set, pass it by hand:
``QUERY_FILE=fl-tutorials/nvflare/image_classification/xray_classification/query_novocab.sql`` (Flower:
``fl-tutorials/flower/image_classification/xray_classification/query_novocab.sql``).

.. note::

   Charts before FLIP#923 fetched the bundle from S3 inside the cluster. A values file that still sets
   ``omopDb.vocabLoad.s3Bucket``, ``bundleName``, ``awsProfile``, ``hostAwsMount``, ``fetchResources`` or
   ``workDirSize`` now fails to render; the chart README, "Upgrading: the chart no longer fetches the vocabulary from
   S3", has the steps.

.. seealso::

   The chart README, "OMOP core vocabulary", for the port-forward commands and loading the Synthea EHR cohort the
   same way.

**********
Key values
**********

Most values come from the kit through ``sync-kit``. Those you may set yourself are below. Keep them in a values file
of your own and pass it to the deploy targets with ``VALUES_FILE=<your file>``: it is layered over the chart
defaults. It is passed first, so ``values-secrets.yaml``, the generated override and any ``PLATFORM_VALUES``
overlay win for the keys they set. Do not pass settings with
``helm upgrade --set``: the next deploy does not reuse them, so they silently disappear.

.. list-table::
   :header-rows: 1
   :widths: 32 18 50

   * - Value
     - Default
     - What it does
   * - ``flClient.kitHostPath``
     - ``fl-kit/`` under the kit's ``FLIP_DATA_ROOT``, else its ``FL_KIT_DIR``, else ``/opt/flip/fl-kit`` (set by the Makefile deploys)
     - Path **on the node** holding the FL kit. Required whenever the FL client is enabled with the default
       ``flClient.kit.source=hostPath``; unused with ``flClient.kit.source=secret`` (AKS). A deploy that names a
       kit takes it from the kit file: ``fl-kit/`` under ``FLIP_DATA_ROOT``, else ``FL_KIT_DIR`` (see Step 3).
   * - ``flBackend``
     - from the kit
     - ``nvflare`` or ``flower``.
   * - ``global.image.tag``
     - from the kit
     - The release every FLIP-built image runs. Set from the kit's ``DOCKER_TAG``; ``upgrade-trust-k8s TAG=`` moves
       it.
   * - ``flClient.gpu.enabled`` / ``flClient.gpu.count`` / ``flClient.gpu.allocation``
     - ``false`` / ``0`` / ``devicePlugin``
     - Give the FL client a GPU. Needs the GPU Operator (see `GPUs`_); ``allocation: runtime`` for a node with no
       device plugin.
   * - ``trustData.seed.enabled``
     - ``true``
     - Loads the **mock** projects into an empty OMOP (and Orthanc), on install or any later upgrade that finds it
       empty; a store that holds data is left alone. ``make -C trust/deploy/helm reseed`` moves a seeded trust to a
       new ``trustData.version``. A site whose stores hold real data turns it off with ``TRUST_DATA_SEED=false`` in
       the kit (see Step 1).
   * - ``trustData.seed.orthanc``
     - ``false``
     - Also load the mock DICOM studies into Orthanc (about 2 GB per trust). A test trust taking part in imaging
       rounds needs it, as do ``smoke-cstore`` and three of the self-test's checks.
   * - ``omopDb.vocabLoad.hostPath``
     - ``""``
     - Node folder holding the staged OMOP vocabulary; empty skips the load (see above).
   * - ``omopDb.vocabLoad.nodeSelector``
     - ``{}``
     - Pins the vocabulary load job to the node holding that folder, on a cluster with more than one node.
   * - ``omopDb.enabled`` / ``omopDb.external.host``
     - ``true`` / ``""``
     - Use an external OMOP database instead of the in-cluster one. ``sync-kit`` sets both from the kit's
       ``OMOP_EXTERNAL_HOST``, with ``.port`` and ``.sslmode`` (``verify-full``).
   * - ``<block>.persistence.storageClassName`` / ``.size``
     - cluster default / see above
     - Storage class and size per volume (``sharedImagesPvc.*`` for the shared images volume).
   * - ``pacs.*``, ``xnat.web.dicomService.type``, ``xnat.web.dicomNodePort``
     - mocked Orthanc
     - Point XNAT at the trust's real PACS and expose its DICOM receiver (see `Connect a real PACS`_).
   * - ``networkPolicies.allowedEgressCIDRs`` / ``allowedEgressCIDRsWithPorts``
     - ``[]``
     - Extra egress rules, for example to a PACS or an external database.
   * - ``networkPolicies.apiServer.cidrs`` / ``.port``
     - ``[]`` / ``443``
     - The Kubernetes API server's real endpoint where it does not listen on 443 (k3s and kind 6443, minikube 8443),
       so ``xnat-web`` and the job-pod parent can reach it (see `Cluster`_).
   * - ``imagePullSecrets``
     - ``[]``
     - Registry credentials for private images.
   * - ``namespace.create``
     - ``false``
     - Let the chart create the namespace with Pod Security labels. ``make deploy`` creates the namespace itself,
       without those labels. The ``baseline`` profile the labels enforce does not admit ``hostPath`` volumes, which
       the FL kit (``flClient.kitHostPath``) and the vocabulary load (``omopDb.vocabLoad.hostPath``) both use: with
       either, set ``podSecurity.enforce`` to ``privileged``.

**Governance policy.** A trust's optional governance document is set through the kit, not as a value: point
``ACCESS_POLICY_FILE`` at it in the kit file, validate it with ``make -C trust check-governance KIT=<CODE>
HUB=<env>``, then re-run Step 4. The chart README's "Trust governance policy" section has the details.

OMOP in a managed PostgreSQL
============================

A site whose OMOP is already in Azure Database for PostgreSQL, Amazon RDS or a PostgreSQL server of its own sets
``OMOP_EXTERNAL_HOST`` in the kit file. The release then runs no OMOP database and opens that one's port to the Data
Access API alone (:ref:`omop-managed-postgres`). It is the only way on AKS and EKS. For a test trust,
``make -C trust/deploy/helm prepare-omop`` first fills an empty database from a Job in the cluster
(:ref:`omop-test-database`).

OMOP in your own Snowflake account
==================================

A site whose OMOP is in Snowflake sets ``OMOP_BACKEND=snowflake`` and the ``SNOWFLAKE_*`` lines in the kit file.
The next ``deploy-trust-k8s`` or ``upgrade-trust-k8s`` then installs the service user's private key as a Secret,
points the Data Access API at the account and runs no OMOP database in the cluster. What your Snowflake
administrator provides first, and what changes on the node, is in :ref:`omop-snowflake-node`.

Connect a real PACS
===================

By default XNAT retrieves from the chart's mocked Orthanc over the cluster network. For the trust's own PACS, set
``pacs.host``, ``pacs.aeTitle`` and ``pacs.qrPort``, expose the DICOM receiver with ``xnat.web.dicomService.type``
(``NodePort`` with ``xnat.web.dicomNodePort``, or ``LoadBalancer``), and open both directions in
``networkPolicies``. The chart refuses to render a real PACS without both the egress and the ingress rule.

Give clinicians the web UIs
===========================

Browsers reach XNAT, Orthanc's UI and MONAI Label only through ``web-proxy``, over HTTPS. Its listeners have no
address outside the cluster by default, and the apps' own Services must stay ``ClusterIP``. An operator reaches a UI
with ``kubectl port-forward svc/web-proxy-xnat 18443:443``. To give clinicians a UI, expose its listener on a fixed
node port with the ranges they browse from, and name the address they type, so the certificate covers it:

.. code-block:: yaml

   webProxy:
     tls:
       hostnames: ["<node name or address>"]
     listeners:
       xnat:
         service: {type: NodePort, nodePort: 30443}
         allowedCIDRs: ["<clinicians' range>"]

Unless ``webProxy.tls.existingSecret`` names the site's certificate, the proxy makes one under a CA of its own, to
install on the clinicians' machines. The chart README, "Opening the trust web UIs", has the command that prints it.

The trust's own firewall must also let those ranges reach the node on that port: request the rule with the
others in :ref:`deploy-trust-node-internal-rules`.

.. seealso::

   :doc:`../components/component-pacs`, "Exposing the DICOM Receiver", for the values and the network rules.

*********
Upgrading
*********

*Who: trust operator*

Check out the new release tag first, then:

.. code-block:: shell

   make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> [TAG=vX.Y.Z] [KUBE_CONTEXT=<ctx>]

``TAG`` defaults to the release the hub runs. The command pins it in your kit, regenerates the override and Secret
from the kit, and runs ``helm upgrade``. Volumes survive and the API deployments roll onto the new images.

When the admin refreshes your kit's hub-shared settings, see "Later — rotate hub-shared settings" on
:doc:`onboarding-a-trust`.

.. warning::

   While ``trustData.seed.enabled`` is on, every upgrade loads the mock projects into a store that has no imaging
   data yet. A site whose stores hold real data must set ``TRUST_DATA_SEED=false`` in the kit (see
   `Step 1 — Check out the release and copy in the kit`_); the upgrade carries it into the release.

   An upgrade never re-seeds a store that holds data (FLIP#2111). After a release that moves ``trustData.version``,
   move a sample-data trust to it with:

   .. code-block:: shell

      make -C trust/deploy/helm reseed KIT=<CODE> HUB=<env>

.. note::

   Every platform release also publishes this chart to GHCR as a versioned OCI artifact (FLIP#1646), whose chart
   version, ``appVersion`` and ``global.image.tag`` all carry the release:

   .. code-block:: shell

      helm pull oci://ghcr.io/londonaicentre/charts/flip-trust --version X.Y.Z

   The in-tree chart is deliberately unversioned (``0.0.0-dev``, floating image tag), so the Make targets above
   deploy what the checkout holds. The chart README's "The published chart" section has the details.

.. seealso::

   :doc:`/sys-admin/admin-upgrading-sites` for the full runbook, per-image pins and rolling back.

************
Uninstalling
************

*Who: trust operator*

.. code-block:: shell

   make -C trust/deploy/helm undeploy

This asks for a typed ``yes``, naming the release, namespace and context, then runs ``helm uninstall`` on the release
(``make undeploy-trust-k8s`` from the repo root does the same; ``YES=1`` skips the question in a script). To see
what is installed: ``make -C trust/deploy/helm list``.

.. warning::

   Uninstalling **deletes data**. Helm removes the release's own volume claims, and the volumes go with them under
   the usual ``Delete`` reclaim policy: Orthanc's PACS store, XNAT's archive, the shared images volume, Grafana and
   data-access-api's approved-cohort store. Back these up first if the data matters.

What survives is the namespace, the FL kit staged on the node, and the StatefulSet volumes of the OMOP database,
XNAT database and Loki. A later deploy therefore comes back with the OMOP and XNAT databases but an empty PACS and
an empty XNAT archive, so the XNAT database points at files that no longer exist. Delete those StatefulSet volume
claims yourself for a clean slate.

Two Secrets also survive, because FLIP applies them with ``kubectl`` rather than through the release. Delete them when
the trust leaves FLIP:

- ``trust-release-flip-trust-fl-kit``, when the kit is held in a Secret (``flClient.kit.source=secret``): the FL
  kit, with the trust's FL private key.
- ``trust-release-flip-trust-secrets``, on a trust with automatic upgrades: every password of the node and its hub
  API key.

.. code-block:: shell

   kubectl delete secret -n flip-trust trust-release-flip-trust-fl-kit trust-release-flip-trust-secrets

***************
Troubleshooting
***************

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Symptom
     - Check
   * - trust-api logs ``401 "API key is missing"``
     - The API-key header name does not match the hub's. The chart default, ``Authorization``, is the platform
       default; change it only if your hub uses another header.
   * - FL client ``Pending`` with ``hostPath type check failed``
     - The FL kit is not on the node at ``flClient.kitHostPath``. Run Step 3, then deploy again.
   * - ``xnat-init`` fails with ``Container Service cannot reach its kubernetes backend (HTTP 500)``
     - The API server does not listen on 443 and ``networkPolicies.apiServer`` is not set:
       :ref:`ts-k8s-api-server-egress`.
   * - Job pods on: a project's jobs never start at this trust
     - The trust cannot build the project's NVFLARE study entry (:ref:`ts-k8s-job-pods-no-study`).
   * - Flower SuperNode logs ``Permission denied`` on ``/certs`` or ``/keys``
     - The kit was staged for the wrong backend. Re-stage from the slot's own kit directory, or pass
       ``FL_BACKEND=flower``.
   * - PVCs ``Pending``
     - No default StorageClass, or none matching ``storageClassName``.
   * - Orthanc fails with ``CreateContainerConfigError``
     - ``orthanc-registered-users`` is empty in ``values-secrets.yaml``: the kit lacks ``ORTHANC_USERNAME`` or
       ``ORTHANC_PASSWORD`` (Step 2).
   * - ``xnat-init`` fails with ``accepts XNAT_ADMIN_PASSWORD for neither account``
     - XNAT accepts the kit's ``XNAT_ADMIN_PASSWORD`` neither for ``flipAdmin`` nor for its built-in ``admin`` (see
       `XNAT's administrator`_). Correct the kit before deploying again: every attempt counts towards the lockout.
   * - Deploy refused with ``conflict with "kubectl-patch"``
     - Run ``make -C trust/deploy/helm patch-kit-secrets KIT=<CODE> HUB=<env>`` once, then deploy again. Do not use
       ``--force-conflicts``: it would overwrite the live keys.
   * - Cohort queries return no patients, every pod healthy
     - The OMOP vocabulary is not loaded (see above).
   * - Polling works, imaging pulls fail
     - Run ``status`` and ``smoke-cstore`` (Step 5).
   * - Hundreds of Pending pods that are not the release's own
     - Conversion jobs from before the dcm2niix cap: :ref:`ts-k8s-dcm2niix-jobs-cap`.

.. seealso::

   :ref:`ts-trust-node-kubernetes` for the full list.

*****************
Known limitations
*****************

- **Pod Security.** The API services and FL client run hardened, but ``xnat-web``, ``xnat-db``, ``omop-db`` and
  ``orthanc`` cannot yet run under the ``restricted`` Pod Security profile.
- **Multi-node clusters.** Volumes are ``ReadWriteOnce``. The FL client is pinned to imaging-api's node, and XNAT's
  conversion jobs must land on the ``xnat-web`` node, and the vocabulary load job on the node holding the staged
  folder (``omopDb.vocabLoad.nodeSelector``). Across several nodes, give the XNAT volume a ``ReadWriteMany``
  storage class (``xnat.web.persistence.accessMode: ReadWriteMany``, for example NFS or EFS).
- **Orthanc** runs a single replica on an embedded SQLite database.
