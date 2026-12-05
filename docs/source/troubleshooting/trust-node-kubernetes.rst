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

.. _ts-trust-node-kubernetes:

#########################
Trust node on Kubernetes
#########################

Problems on a trust node deployed with the ``flip-trust`` Helm chart
(:doc:`../deploy-flip/deploy-flip-node-kubernetes`).

**Names used below.** The commands assume the chart defaults: namespace ``flip-trust`` and release
``trust-release``, so resources are named ``trust-release-flip-trust-<service>``. Substitute yours if you changed
them. ``make -C …`` commands run from the repo root on the deployment host; ``<admin-pass>`` is the password of
FLIP's XNAT administrator, ``flipAdmin`` (``xnat-admin-password`` in the chart's secrets).

.. contents:: On this page
   :local:
   :depth: 2

.. _ts-k8s-checklist:

***********************
Quick checks, in order
***********************

.. code-block:: shell

   # 1. Pods and the release
   kubectl get pods -n flip-trust
   helm list -n flip-trust

   # 2. The chart's own checks: release status, XNAT plugins, smoke tests
   make -C trust/deploy/helm status
   make -C trust/deploy/helm smoke-cstore     # a real C-STORE through the PACS into XNAT

   # 3. OMOP data is there
   kubectl exec -n flip-trust trust-release-flip-trust-omop-db-0 -- \
     psql -U omop -d omop -c "SELECT COUNT(*) FROM omop.image_occurrence;"

   # 4. XNAT's retrieval queue and log
   kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c \
     "SELECT status, COUNT(*) FROM xhbm_queued_pacs_request GROUP BY status;"
   XNAT_POD=$(kubectl get pods -n flip-trust -l app.kubernetes.io/component=xnat-web \
     -o jsonpath='{.items[0].metadata.name}')
   kubectl exec -n flip-trust "$XNAT_POD" -- tail -30 /data/xnat/home/logs/dqr.log

   # 5. FL client (if training does not start)
   FL_POD=$(kubectl get pods -n flip-trust -l app.kubernetes.io/component=fl-client \
     -o jsonpath='{.items[0].metadata.name}')
   kubectl logs -n flip-trust "$FL_POD" --tail=50

Many entries below use ``$XNAT_POD``. If you jumped straight to one, set it first:

.. code-block:: shell

   XNAT_POD=$(kubectl get pods -n flip-trust -l app.kubernetes.io/component=xnat-web \
     -o jsonpath='{.items[0].metadata.name}')

**********************
Pods and deployments
**********************

.. _ts-k8s-pending-install:

Deploy refused: ``another operation (install/upgrade/rollback) is in progress``
===============================================================================

A first install that was stopped part-way leaves the release ``pending-install``, and Helm refuses every later
``upgrade`` of it. The usual cause was an install started without ``values-secrets.yaml``: every pod waits in
``CreateContainerConfigError`` on ``secret "flip-trust-secrets" not found`` until the wait budget runs out. The
preflight now refuses that install before Helm runs.

.. code-block:: shell

   helm status trust-release -n flip-trust          # STATUS: pending-install
   make -C trust/deploy/helm undeploy               # remove the half-made release (asks first)
   python3 trust/deploy/helm/scripts/generate_values.py --env-file trust/.env.<CODE>.<hub> --output-dir trust/deploy/helm
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>

Removing a release whose pods never started (``kubectl get pods`` shows only ``CreateContainerConfigError``) loses
nothing a trust has stored: its databases were never started. A first install interrupted after its pods ran (a
lost connection, Ctrl-C during the rollout or ``xnat-init`` wait) is also ``pending-install``, and ``undeploy``
deletes the volumes it has already filled. Do not do this to a release that has run (``STATUS: deployed`` or ``failed`` after an upgrade); see
:ref:`ts-k8s-pods-not-starting` instead.

.. _ts-k8s-pods-not-starting:

A pod does not start
====================

Start with the pod's events and logs:

.. code-block:: shell

   kubectl describe pod <pod> -n flip-trust
   kubectl logs <pod> -n flip-trust                    # add -c <init-container> for an init container

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Symptom
     - Likely cause
     - Check
   * - ``Init:0/1``, ``Init:1/2``
     - An init container is still running or failed.
     - The init container's logs (``-c <name>``).
   * - ``CrashLoopBackOff``
     - The container exits at start: missing secret, wrong setting or unreachable database.
     - The container's logs.
   * - ``Pending``, with a volume event
     - A volume is not bound: no default StorageClass, or none matching ``storageClassName``.
     - ``kubectl get pvc -n flip-trust``
   * - ``Pending``, with a scheduling event
     - Not enough CPU or memory on the nodes.
     - The pod's events.
   * - FL client ``Pending`` with ``hostPath type check failed``
     - The FL participant kit is not on the node.
     - Step 3 of :doc:`../deploy-flip/deploy-flip-node-kubernetes`, then deploy again.
   * - FL client in ``Init`` after an upgrade, with ``hostPath type check failed``
     - The kit file's ``FL_KIT_DIR`` is not where the kit is staged.
     - :ref:`ts-k8s-fl-client-kit-path`
   * - ``omop-db-0`` and ``xnat-db-0`` never ready, with no logs, on Ubuntu 26.04
     - AppArmor denies signals inside containers.
     - :ref:`ts-k8s-apparmor-signals`
   * - ``xnat-web`` ``Running`` but ``0/1`` ready for several minutes
     - Its readiness check fails: ``000`` means XNAT is still starting; ``401`` or ``403`` means this XNAT version
       closed the path the check uses.
     - The command below.

.. code-block:: shell

   kubectl exec -n flip-trust deploy/trust-release-flip-trust-xnat-web -c tomcat -- \
     curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8080/xapi/siteConfig/buildInfo

.. seealso::

   The "Troubleshooting" section of the :gh:`chart README <trust/deploy/helm/README.md>` for pods stuck in
   ``Pending`` or ``CrashLoopBackOff``, a slow XNAT start and the FL client checklist.

.. _ts-k8s-apparmor-signals:

Database pods never start on an Ubuntu 26.04 node
=================================================

**Symptom.** After an install or upgrade, ``omop-db-0`` and ``xnat-db-0`` never become ready. They show
``PostStartHookError`` or stay in ``ContainerCreating``, ``kubectl logs`` prints nothing, and a deleted pod stays
``Terminating``. Inside the container, process 1 is still ``gosu postgres ...``, running as root at the pod's CPU
limit. In any container on the node, a shell that kills its own child gets ``Permission denied``.

**Cause.** Ubuntu 26.04 sets ``kernel.apparmor_restrict_unprivileged_unconfined = 1``. With it, containerd's
containers run under a stacked AppArmor label, ``cri-containerd.apparmor.d//&unconfined``, while the profile only
allows signals between processes labelled ``cri-containerd.apparmor.d``. Every signal sent inside a container is
then denied. The Postgres images drop root with ``gosu``, which must signal its own threads to do so and spins
forever. Containers that never take that step keep running, so the node can look healthy while the kernel log
fills with denials, including those of Postgres processes that are already up.

**Check.** The label of any running container, the denials, and the setting:

.. code-block:: shell

   kubectl exec -n flip-trust deploy/trust-release-flip-trust-orthanc -- cat /proc/1/attr/current
   sudo journalctl -k | grep 'apparmor="DENIED"' | grep 'operation="signal"' | tail -3
   sysctl kernel.apparmor_restrict_unprivileged_unconfined

``cri-containerd.apparmor.d//&unconfined (enforce)`` is this problem; a node without it shows
``cri-containerd.apparmor.d (enforce)`` and logs no signal denial.

**Fix.** As root on the node, change the setting and keep it across reboots:

.. code-block:: shell

   sudo sysctl -w kernel.apparmor_restrict_unprivileged_unconfined=0
   echo 'kernel.apparmor_restrict_unprivileged_unconfined=0' | sudo tee /etc/sysctl.d/90-flip-apparmor.conf

A container keeps the label it was created with, so only new pods are fixed. Remove the stuck database pods, which
will not terminate on their own, and let the StatefulSets recreate them:

.. code-block:: shell

   kubectl delete pod -n flip-trust trust-release-flip-trust-omop-db-0 trust-release-flip-trust-xnat-db-0 \
     --grace-period=0 --force

Restart the release's other pods at a quiet time, so they also run under the plain label.

**Without root on the node.** A pod whose security context sets ``appArmorProfile.type: Unconfined`` starts
normally. The chart has no value for it, so patch the two StatefulSets and force-delete the stuck pods as above.
Undo the patch once the node is fixed:

.. code-block:: shell

   for s in omop-db xnat-db; do
     kubectl patch statefulset -n flip-trust trust-release-flip-trust-$s --type merge \
       -p '{"spec":{"template":{"spec":{"securityContext":{"appArmorProfile":{"type":"Unconfined"}}}}}}'
   done

Seen on Ubuntu 26.04 with AppArmor 5.0 and k3s 1.36. An Ubuntu 24.04 node has the setting at ``0`` and is not
affected.

.. _ts-k8s-fl-client-kit-path:

The FL client stays in ``Init`` after an upgrade: ``hostPath type check failed``
================================================================================

**Symptom.** ``upgrade-trust-k8s`` reports success, but the FL client's new pod stays in ``Init:0/2`` and the trust
drops off the FL network. The pod's events carry::

   MountVolume.SetUp failed for volume "fl-client-kit" : hostPath type check failed, /opt/flip/fl-kit is not a directory

**Cause.** The kit was staged at a path other than the default, with ``KIT_DEST=<path>`` on ``stage-kit`` and on
the first deploy, and the upgrade was run without it. Before v0.16, every deploy target passed
``flClient.kitHostPath`` on the Helm command line with the default ``/opt/flip/fl-kit``, and the upgrade's rollout
wait did not cover the FL client, so the command exited 0.

From v0.16 an FL client that was ready before the upgrade must be ready again before the command exits 0. From
v0.17 the path has one home, the kit file (``fl-kit/`` under its ``FLIP_DATA_ROOT``, else its ``FL_KIT_DIR``):
``stage-kit`` copies there, every deploy mounts it, and ``KIT_DEST`` and ``FL_CLIENT_KIT_HOST_PATH`` are refused. An upgrade of a release that mounts another path
than its kit file names stops before it changes anything and prints the line to put in the kit file.

**Check.** Compare the path in the previous revision with the current one:

.. code-block:: shell

   helm history trust-release -n flip-trust | tail -3
   helm get values trust-release -n flip-trust --revision <previous> | grep kitHostPath
   helm get values trust-release -n flip-trust | grep kitHostPath

**Fix.** Set ``FL_KIT_DIR=<path the kit is staged at>`` in the kit file (or ``FLIP_DATA_ROOT`` to its parent, when
the kit is staged at ``fl-kit/`` under it) and run the upgrade again. On a checkout
older than v0.17, run it with the path on the command line instead:

.. code-block:: shell

   make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG=<tag> \
     FL_CLIENT_KIT_HOST_PATH=<path> YES=1

.. _ts-k8s-xnat-db-roles:

xnat-db crash-loops on upgrade: no ``postgres`` role
====================================================

**Symptom.** ``helm upgrade`` reports success, then ``xnat-db-0`` goes ``CrashLoopBackOff``. The pod's events
carry a ``FailedPostStartHook`` entry whose message ends in::

   psql: error: could not connect to server: FATAL:  role "postgres" does not exist

The ``postgres`` container log carries the server's own side of the same refusal, timestamped::

   FATAL:  role "postgres" does not exist

``xnat-web`` then fails its readiness check and every DICOM path stops with it.

**Cause.** The volume was first initialised by a chart that rendered ``POSTGRES_USER``. The Postgres entrypoint
honours that variable only at the first initdb, so that database's single superuser is ``xnat`` and no
``postgres`` role exists. A data volume is never initialised twice, so the layout survives every later chart
and only shows up when a release starts connecting to it.

**Check.** Ask the database which roles it holds:

.. code-block:: shell

   kubectl -n flip-trust exec trust-release-flip-trust-xnat-db-0 -c postgres -- psql -X -U xnat -d postgres \
     -tAc "select rolname, rolsuper from pg_roles where rolname in ('postgres','xnat')"

``xnat|t`` on its own is this layout. ``postgres|t`` alongside ``xnat|f`` is a current one.

**Fix.** Releases from ``v0.14.0`` probe both roles over the local socket and connect as whichever
answers, so the upgrade completes and the application role's password is re-synced either way. On an older
release, create the missing role once, after dumping the database:

.. code-block:: shell

   kubectl -n flip-trust exec trust-release-flip-trust-xnat-db-0 -c postgres -- \
     psql -X -v ON_ERROR_STOP=1 -U xnat -d postgres -c "CREATE ROLE postgres SUPERUSER LOGIN"

No password is needed: the statement runs over the container's local socket, where the image's authentication
is ``trust``.

.. note::

   On this layout the application role is also the database superuser, which a current install does not allow.
   The chart leaves the layout alone rather than rewriting roles on a live database at container start;
   converging it is an operator job (``ALTER DATABASE ... OWNER TO``, then ``REASSIGN OWNED``), tracked as
   FLIP#1666.

.. seealso::

   The upgrade path itself, including this case, is in :ref:`admin-upgrading-sites`.

.. _ts-k8s-secret-conflict:

Deploy refused: ``conflict with "kubectl-patch"``
=================================================

.. code-block:: text

   Error: UPGRADE FAILED: conflict occurred while applying object
   flip-trust/trust-release-flip-trust-secrets /v1, Kind=Secret:
   Apply failed with 3 conflicts: conflict with "kubectl-patch" using v1:
     .data.aes-key-base64
     .data.trust-api-key
     .data.trust-internal-service-key

Nothing changed in the cluster: the release stays on its previous, working revision.

**Cause.** Helm 4 applies the release server-side. The trust's three keys were written by ``patch-kit-secrets``,
and the values the chart would render from ``values-secrets.yaml`` differ from them, so Kubernetes reports the
conflict instead of overwriting the live keys.

**Fix.** Re-run the kit patch once. It realigns ``values-secrets.yaml`` with what it patched, so the next deploy
leaves those keys alone:

.. code-block:: shell

   make -C trust/deploy/helm patch-kit-secrets KIT=<CODE> HUB=<env>
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>

.. warning::

   Do not force it:

   - ``helm upgrade --force-conflicts`` or ``--take-ownership`` overwrites the live keys with whatever
     ``values-secrets.yaml`` holds. An empty slot is left out of the Secret, so the trust can lose its API key and
     poll the hub with a dead credential.
   - ``kubectl apply --server-side`` of just these keys removes every other key that manager owns, emptying the
     XNAT, OMOP and Orthanc entries in the same Secret.

Helm 3 never raises this conflict.

.. _ts-k8s-xnat-web-replicas-conflict:

Upgrade refused: conflict on xnat-web's replicas
================================================

.. code-block:: text

   Error: UPGRADE FAILED: conflict occurred while applying object
   flip-trust/trust-release-flip-trust-xnat-web apps/v1, Kind=Deployment:
   Apply failed with 1 conflict: conflict with "Python-urllib" using apps/v1: .spec.replicas

The manager it names is ``Python-urllib`` or ``flip-xnat-db-migrate``. After a dump that succeeded XNAT is down:
xnat-web is at 0 replicas, while xnat-db restores the dump on its new PostgreSQL major.

**Cause.** An upgrade that moves xnat-db to a newer PostgreSQL major (v0.15.x or earlier to v0.17.0) runs a
pre-upgrade hook that scales xnat-web to 0 to dump the database. Kubernetes makes whoever writes a field its owner,
and Helm 4 applies the chart server-side and refuses a field another manager owns (Helm 3 never raises this
conflict). v0.17.0's hook names no manager, so the owner is recorded as ``Python-urllib``, the name of the HTTP
library it uses; a failed dump leaves the same claim, through the scale that starts xnat-web again. Later releases
write as ``flip-xnat-db-migrate`` and remove their own claim, on every upgrade, so they only show this error when
that removal failed. They do not remove a ``Python-urllib`` entry left by v0.17.0: that one stays until removed as
below.

**Fix.** Let xnat-db finish its restore (``kubectl -n flip-trust get pod trust-release-flip-trust-xnat-db-0``
shows ``1/1``), then remove the entry of the manager the error names and upgrade again at the same tag:

.. code-block:: shell

   D=trust-release-flip-trust-xnat-web
   M=Python-urllib  # or flip-xnat-db-migrate: the manager the error names
   i=$(kubectl -n flip-trust get deploy $D --show-managed-fields -o json \
     | python3 -c 'import json,sys; m=json.load(sys.stdin)["metadata"]["managedFields"]; print(next((n for n,e in enumerate(m) if e["manager"]==sys.argv[1]), ""))' "$M")
   [ -n "$i" ] || echo "no $M entry on $D: nothing to remove"
   kubectl -n flip-trust patch deploy $D --type=json -p "[{\"op\":\"test\",\"path\":\"/metadata/managedFields/$i/manager\",\"value\":\"$M\"},{\"op\":\"remove\",\"path\":\"/metadata/managedFields/$i\"}]"
   make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG=<tag>

The ``test`` operation makes the patch refuse to remove anything but that entry. The upgrade needs no ``FORCE=1``
(that only allows a downgrade), and it ends with ``xnat-init``. Do not use ``--force-conflicts``, for the reason in
:ref:`ts-k8s-secret-conflict`.

.. _ts-k8s-stored-defaults:

A release upgraded by hand keeps old chart defaults
===================================================

``helm get values trust-release -n flip-trust`` prints hundreds of lines, and after an upgrade the trust still runs
settings the new chart has changed: images from another registry or without a digest, or a refused render such as
``xnat.web.adminUser: admin``.

**Cause.** The release was deployed with a full copy of the chart's ``values.yaml``, or upgraded with
``--reuse-values``. Helm then stores every default of that day as if the site had set it, and each later upgrade
keeps it. ``make`` deploys have stored only the site's own values since FLIP#2212; a release driven with plain
``helm upgrade`` is not covered by that fix.

**Fix.** The supported route is ``make -C trust/deploy/helm upgrade-trust-k8s`` with the trust's kit file, which stores
only the site's values, syncs the Secret and runs the preflight. A release that has no kit yet is recovered once, by
hand, from a file that holds only what the site set, and then moved onto that route:

#. Save the stored values, and fetch the defaults of the chart version the release runs now (not the target's):

   .. code-block:: shell

      umask 077
      helm get values trust-release -n flip-trust -o yaml > stored.yaml
      curl -sSfL https://raw.githubusercontent.com/londonaicentre/FLIP/<running tag>/trust/deploy/helm/values.yaml -o defaults.yaml

#. Keep the leaves that differ from those defaults. A key the stored values lack is a default added later, not a
   site setting, so it is left out:

   .. code-block:: python

      import sys, yaml
      stored, defaults = (yaml.safe_load(open(f)) for f in sys.argv[1:3])
      site = {}
      def walk(x, y, path):
          if isinstance(x, dict) and isinstance(y, dict):
              for k in sorted(set(x) | set(y)):
                  walk(x.get(k), y.get(k), path + [k])
          elif x != y and x is not None:
              d = site
              for k in path[:-1]:
                  d = d.setdefault(k, {})
              d[path[-1]] = x
      walk(stored, defaults, [])
      yaml.safe_dump(site, open(sys.argv[3], "w"), default_flow_style=False)

#. Read the result and remove what is not a site choice: ``global.image.tag`` (the published chart carries its
   release's tag), and image repositories or digests that only differ because the stored copy is older than the
   defaults it was compared with. What remains is short: the PACS, network policy rules, host aliases, node
   affinities, the names of existing Secrets, switches such as the seed and the vocabulary load.
#. Render and dry-run against the cluster, then upgrade with that file alone, without ``--reuse-values``:

   .. code-block:: shell

      CHART=oci://ghcr.io/londonaicentre/charts/flip-trust
      helm upgrade trust-release $CHART --version <X.Y.Z> -n flip-trust -f site.yaml --dry-run=server > /dev/null
      helm upgrade trust-release $CHART --version <X.Y.Z> -n flip-trust -f site.yaml --timeout 45m

#. Afterwards, give the trust a kit file and make the recovered file its platform overlay (``K8S_PLATFORM_VALUES``
   in the kit), so the next upgrade is ``make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env>`` and not
   a hand-written ``helm upgrade``.

The stored values can hold addresses and, on an old release, passwords: keep both files private and off the hub's
repository. This route reads no kit, so the trust's Secret must already exist and be named in the file
(``secrets.existingName``); the chart's hooks (the xnat-db dump, ``xnat-init``) run as on any Helm upgrade.

.. _ts-k8s-recreate-forbidden:

Upgrade refused: ``rollingUpdate: Forbidden`` on a ``Recreate`` Deployment
==========================================================================

.. code-block:: text

   Error: UPGRADE FAILED: server-side apply failed for object flip-trust/trust-release-flip-trust-data-access-api
   apps/v1, Kind=Deployment: Deployment.apps "trust-release-flip-trust-data-access-api" is invalid:
   spec.strategy.rollingUpdate: Forbidden: may not be specified when strategy `type` is 'Recreate'

The release stays on its previous revision.

**Cause.** The chart now renders as ``Recreate`` a Deployment the cluster created as ``RollingUpdate``. It does this
to data-access-api when its cohort snapshot store is ReadWriteOnce. The API server filled in ``rollingUpdate``
defaults when the Deployment was created, and no field manager owns them, so Helm 4's server-side apply keeps them
beside the new ``type: Recreate`` and the object is invalid.

**Fix.** The chart's ``make deploy`` (and so ``deploy-trust-k8s`` and ``upgrade-trust-k8s``) switches such
Deployments before the upgrade, with ``scripts/migrate-strategy.sh``. A plain ``helm upgrade`` does not; patch the named Deployment once, then upgrade:

.. code-block:: shell

   kubectl -n flip-trust patch deploy trust-release-flip-trust-data-access-api --type=json \
     -p '[{"op":"remove","path":"/spec/strategy/rollingUpdate"},{"op":"replace","path":"/spec/strategy/type","value":"Recreate"}]'

Setting ``rollingUpdate: null`` in the chart does not help. Helm 3 applies client-side and never raises this.

.. _ts-k8s-xnat-init-timeout:

Deploy reports ``xnat-init did not complete``
=============================================

**Symptom.** ``make deploy`` (or ``deploy-trust-k8s`` / ``upgrade-trust-k8s``) prints ``the release is live and
rolled out, but xnat-init did not complete`` after ``❌  XNAT init failed — check logs:``. A plain ``helm install``
or ``helm upgrade`` of the chart, which still runs ``xnat-init`` as a hook, reports the same thing as
``resource Job/flip-trust/trust-release-flip-trust-xnat-init not ready``.

**Cause.** The ``xnat-init`` job, which configures XNAT after each install or upgrade, ran longer than the wait
budget, or failed. The release is already applied and rolled out by then; only XNAT's configuration step is
unfinished. A job that fails ends the wait at once and its log follows the message; see the next entry for the most
common failure on a cluster you run yourself.

**Fix.** Time one run of the job, then deploy with a larger budget (the default is ``45m``):

.. code-block:: shell

   kubectl get job -n flip-trust -w
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> HELM_TIMEOUT=45m

If the job is wedged rather than slow, run ``make -C trust/deploy/helm xnat-init`` on its own, where its logs are
easy to read; the release does not need deploying again. "The wait budget" under Step 4
of :doc:`../deploy-flip/deploy-flip-node-kubernetes` explains the setting.

.. _ts-k8s-api-server-egress:

``xnat-init`` fails: ``Container Service cannot reach its kubernetes backend (HTTP 500)``
==========================================================================================

**Symptom.** The ``xnat-init`` job log ends with ``Pinging the kubernetes backend...`` and then this error, and the
job retries until its ``backoffLimit``. On a trust with NVFLARE job pods, no job pod is ever created either.

**Cause.** XNAT's Container Service starts its conversion jobs through the Kubernetes API, from ``xnat-web``, and
NetworkPolicy matches the API server's real endpoint, not the ``kubernetes`` Service's 443. On k3s (which enforces
NetworkPolicy out of the box) and kind the API server listens on 6443, minikube on 8443, which the chart's egress
does not allow.

**Fix.** Name the endpoint in ``networkPolicies.apiServer`` and deploy again:

.. code-block:: shell

   kubectl get endpointslices -n default -l kubernetes.io/service-name=kubernetes \
     -o jsonpath='{.items[0].endpoints[*].addresses[0]} {.items[0].ports[0].port}'

.. code-block:: yaml

   networkPolicies:
     apiServer:
       cidrs: ["<address>/32"]   # one per address, on a cluster with several control-plane nodes
       port: <port>

.. _ts-k8s-namespaced-account:

Deploying with an account limited to one namespace
==================================================

**Symptom.** With a kubeconfig that holds the built-in ``admin`` role in the trust's namespace only, the
preflight fails with::

   ✖  RBAC: cannot create ResourceQuota in '<namespace>' — the deploy would stop part-way

On a checkout older than v0.17 the same account sees two other things instead: ``make preflight`` fails with
``Cluster unreachable`` although ``kubectl get pods`` works in the namespace, and the deploy fails with
``resourcequotas "trust-release-flip-trust-xnat-container-jobs" is forbidden`` after most of the release has been
applied.

**Cause.** The chart creates a ResourceQuota for XNAT's conversion jobs, and ``admin`` may read quotas but not
write them. Before v0.17 the preflight also tested reachability with ``kubectl cluster-info``, which lists Services
in ``kube-system``, and the deploy applied the namespace itself, which needs ``patch`` on it.

**Fix.** Have a cluster administrator create the namespace and grant the account this right beside ``admin``:

.. code-block:: yaml

   apiVersion: rbac.authorization.k8s.io/v1
   kind: Role
   metadata: {name: flip-operator-quota, namespace: <namespace>}
   rules:
     - apiGroups: [""]
       resources: [resourcequotas]
       verbs: [get, list, watch, create, update, patch, delete]

Bind it to the account with a RoleBinding. If a deploy already failed on the quota, run it again: nothing needs
removing.

Two cluster-wide rights are optional. Without them the preflight warns that it could not check for a default
StorageClass, and ``stage-kit`` and ``stage-vocab`` cannot pick the node, so the administrator stages the kit:

.. code-block:: yaml

   apiVersion: rbac.authorization.k8s.io/v1
   kind: ClusterRole
   metadata: {name: flip-operator-cluster-read}
   rules:
     - apiGroups: [""]
       resources: [nodes]
       verbs: [get, list]
     - apiGroups: [storage.k8s.io]
       resources: [storageclasses]
       verbs: [get, list]

A checkout older than v0.17 also needs ``get`` and ``list`` on Services in ``kube-system``, and ``get`` and
``patch`` on its own Namespace.

.. _ts-k8s-second-release:

A second release on a cluster that already runs one
===================================================

Two trusts can share a cluster, each in its own namespace, for example a staging trust beside a production one.
The targets do not know about the other release, so guard against these:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Risk
     - What to do
   * - Every target defaults to namespace ``flip-trust`` and release ``trust-release``. A command for the second
       trust that omits ``NAMESPACE=`` acts on the first: an upgrade would point it at the other trust's hub.
     - Run the second trust only through a wrapper that always passes ``KIT``, ``HUB``, ``NAMESPACE`` and
       ``KUBE_CONTEXT``, with a kubeconfig that has no rights in the first namespace
       (:ref:`ts-k8s-namespaced-account`). A slip is then refused by the cluster.
   * - Both releases mount the FL kit from ``/opt/flip/fl-kit`` on the node by default.
     - Give the second its own ``FL_KIT_DIR`` in its kit file, or deliver its kit as a Secret (``flClient.kit.source: secret``,
       ``make kit-secret``), which puts no file on the node.
   * - Each release's log collector is a DaemonSet that reads every pod's logs on the node, so each trust's log
       store would hold the other's logs.
     - Set ``observability.enabled: false`` on the release that must not hold the other's logs.
   * - With ``flClient.gpu.allocation: runtime``, each FL client takes the node's GPU 0 without a reservation.
     - Enable the GPU on one release only, or accept that two jobs running at once share its memory.

Put those values in a file named by the kit's ``K8S_PLATFORM_VALUES``, so every deploy and upgrade keeps them.

****************************
DICOM import into XNAT
****************************

.. _ts-k8s-cstore-aborts:

C-ECHO passes, C-STORE aborts (``AbstractMethodError`` in ``dicom.log``)
========================================================================

``echoscu`` reaches the XNAT receiver, the release is ``deployed`` and XNAT's web UI answers, but every real
transfer ends with *Peer aborted Association* and nothing reaches the prearchive. XNAT's log shows the importer
crashing:

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     grep -E 'AbstractMethodError|unable to read DICOM object null' /data/xnat/home/logs/dicom.log

**Cause.** The image the pod runs pairs a plugin with the wrong XNAT core. A C-ECHO never reaches XNAT's importer, so
it cannot detect this. Three reasons are common:

#. **The pod runs an outdated image**: one pinned in your overrides or kit file, or a tag such as
   ``stag`` that was rebuilt after the pod pulled it. A redeploy does not replace the pod while its tag is
   unchanged; restart it to pull the rebuilt image:
   ``kubectl -n flip-trust rollout restart deployment/trust-release-flip-trust-xnat-web``.
#. **The new pod never replaced the old one.** Releases deployed before the chart switched ``xnat-web`` to the
   ``Recreate`` strategy start the new pod beside the old one; it never gets the volume and the old pod keeps
   serving. Two ReplicaSets with a stuck pod in
   ``kubectl -n flip-trust get rs,pods -l app.kubernetes.io/component=xnat-web`` show this. A deploy whose
   ``xnat-init`` job outran the wait stops short the same way: :ref:`ts-k8s-xnat-init-timeout`.
#. **The plugin list FLIP builds the image from pairs them wrongly**, so every image built from it does. Report it to
   the FLIP team: the fix is a new image.

**Check.**

.. code-block:: shell

   kubectl -n flip-trust get pod "$XNAT_POD" -o jsonpath='{.status.containerStatuses[0].imageID}'   # the digest it runs
   kubectl exec -n flip-trust "$XNAT_POD" -- ls -la /data/xnat/home/plugins   # the jars the pod carries

**Fix.** Get one deploy to complete, from a current checkout, with a wait budget above the init job's real
duration:

.. code-block:: shell

   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> HELM_TIMEOUT=45m

If a stalled pod from reason 2 is still stuck, delete it (``kubectl -n flip-trust delete pod <pod>``) so the new one
can take the volume. Then confirm the pod was replaced and send a test study:

.. code-block:: shell

   kubectl -n flip-trust get pods -l app.kubernetes.io/component=xnat-web       # a new pod
   make -C trust/deploy/helm smoke-cstore

If ``smoke-cstore`` finds no receipt line and no new prearchive object, the study went to something other than
this XNAT: check the receiver first (:ref:`ts-k8s-pacs-not-storable`).

.. seealso::

   How ``smoke-cstore`` judges a run, and its exit codes and settings, are in
   :gh:`trust/deploy/helm/TROUBLESHOOTING.md` (section 2.7).

.. _ts-k8s-dicom-receiver-disabled:

C-STORE is refused: ``Unable to access DICOM SCP port 8104``
============================================================

**Symptom.** ``smoke-cstore`` and the self-test's ``xnat c-store`` check fail with ``the C-STORE association
failed outright``. Orthanc's log carries::

   DicomAssociation - connecting to AET "FLIP_XNAT": TCP Initialization Error: Connection refused

and XNAT's ``/data/xnat/home/logs/dicom.log``::

   Unable to access DICOM SCP port 8104. The port may be already in use ... Starting with the DICOM receiver disabled.

**Cause.** XNAT could not open its receiver port when ``xnat-init`` configured the receiver, and left it
disabled. Why the port was busy is not established. It was seen once, on a first install where XNAT had waited
half an hour for its database.

**Fix.** Restart ``xnat-web``, which opens the receiver from its saved configuration, then run the check again:

.. code-block:: shell

   kubectl rollout restart -n flip-trust deploy/trust-release-flip-trust-xnat-web
   kubectl rollout status  -n flip-trust deploy/trust-release-flip-trust-xnat-web --timeout=15m
   make -C trust/deploy/helm smoke-cstore

.. _ts-k8s-pacs-not-storable:

``PacsNotStorableException: null`` in ``dqr.log``
=================================================

Every retrieval cycle, a few minutes apart, logs this exception, and the PACS sees no incoming connection.

**Cause.** The name is misleading: it is not about the PACS. Each queued retrieval names XNAT's receiver as
``<AE title>:<port>``, and XNAT stores it only if a registered DICOM receiver matches that string exactly. The AE
title and port come from ``xnat.web.dicomAet`` and ``xnat.web.dicomPort`` (defaults ``FLIP_XNAT`` and ``8104``).
Releases before the DICOM and web ports were split could send ``XNAT:8080``, the web port, which matches nothing.

**Check.** Compare the destination the requests carry with the receivers XNAT has:

.. code-block:: shell

   kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c \
     "SELECT DISTINCT destination_ae_title FROM xhbm_queued_pacs_request;"
   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -u flipAdmin:<admin-pass> http://localhost:8080/xapi/dicomscp/

**Fix.**

#. Make ``xnat.web.dicomAet`` and ``xnat.web.dicomPort`` match the receiver, and deploy.
#. Requests already queued keep their old destination. Correct them in place; XNAT retries failed requests by
   itself:

   .. code-block:: shell

      kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c \
        "UPDATE xhbm_queued_pacs_request SET destination_ae_title = 'FLIP_XNAT:8104'
         WHERE destination_ae_title = 'XNAT:8080';"

.. _ts-k8s-unassigned:

Studies arrive but land in the Unassigned prearchive
====================================================

Retrieval works (the PACS sends), but no sessions appear in the project, and ``/data/xnat/prearchive/`` fills
with top-level timestamp folders instead of ``<project>/<timestamp>/``. A ``FAILED`` request status and the
``Received zero files ...`` warning in ``dqr.log`` do not identify this fault; they are normal (see the note below).

**Cause.** XNAT's DICOM receiver is the stock one. Routing studies to the requesting project, and relabelling them
the way the FL client looks them up, needs the retrieval plugin's identifier on the receiver.

**Fix.** The chart's ``xnat-init`` job configures the right receiver and the site anonymisation script on every
install and upgrade, so redeploy (or run ``make -C trust/deploy/helm xnat-init``). To set it by hand, delete the
stock receiver and create this one:

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -X DELETE -u flipAdmin:<admin-pass> http://localhost:8080/xapi/dicomscp/<id>
   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -X POST -u flipAdmin:<admin-pass> -H "Content-Type: application/json" \
     http://localhost:8080/xapi/dicomscp -d '{
       "aeTitle": "FLIP_XNAT", "port": 8104, "enabled": true,
       "customProcessing": true, "directArchive": true,
       "identifier": "dqrObjectIdentifier", "anonymizationEnabled": true,
       "whitelistEnabled": false, "routingExpressionsEnabled": false
     }'

Studies already stranded in the Unassigned prearchive were stored without the relabelling. Do not archive them by
hand: delete the top-level timestamp folders and re-pull them (:ref:`ts-k8s-force-repull`).

.. note::

   With direct archiving on, DQR marks every request ``FAILED`` and logs the
   ``Received zero files for study ... in project ...`` warning on every pull. Both are harmless: sessions skip the
   prearchive, the only place DQR looks. Count the project's sessions with
   ``ls /data/xnat/archive/<imaging-project-id>/arc001 | wc -l`` in the pod.

.. _ts-k8s-xnat-401:

imaging-api gets 401 from XNAT
==============================

Project creation fails at once. trust-api logs
``External API error 401 for POST http://imaging-api:8000/projects/create-project-from-central-hub-project``. It does
not log the response body: XNAT's *Your login attempt failed* page is in imaging-api's log.

**Cause.** XNAT's service account (``flipServiceAccount``) does not accept the password imaging-api sends. Older
charts created the account directly in XNAT's database with a fixed password. On XNAT 1.10 and later an account
created that way can never sign in, because it lacks XNAT's authentication record. Repeated failures also lock the
account for an hour.

**Check** whether the account has its authentication record:

.. code-block:: shell

   kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c \
     "select xdat_username, auth_method from xhbm_xdat_user_auth;"

**Fix, when** ``flipServiceAccount`` **is listed:** set its password to the chart Secret's
``xnat-service-password`` through XNAT's API. The ``xnat-init`` job does the same on every deploy.

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -X PUT -u flipAdmin:<admin-pass> -H "Content-Type: application/json" \
     http://localhost:8080/xapi/users/flipServiceAccount \
     -d '{"password": "<xnat-service-password from the chart Secret>"}'

**Fix, when it is not listed:** no password change can repair it. Delete the account and deploy again; the
``xnat-init`` job recreates it properly:

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -X DELETE -u flipAdmin:<admin-pass> \
     "http://localhost:8080/xapi/users/flipServiceAccount?permanently=true"
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>

.. _ts-k8s-dcm2niix-not-registered:

No NIfTI is produced: the dcm2niix command was never registered
================================================================

Studies import and archive, but conversion never runs. ``GET /xapi/commands?name=dcm2niix`` returns ``[]``, while
the ``xnat-init`` job reported success. Current charts fail the job instead, with
``does not hold the ContainerManager role``.

**Cause.** XNAT's container service needs the admin account to hold the ``ContainerManager`` role before it will
register the command. Older charts did not grant it and hid the failure.

**Fix.** Deploy the current chart, which grants the role and registers the command. On a cluster set up by an older
chart, grant the role by hand and deploy again. Those charts configured XNAT as its built-in ``admin``, with the
same password:

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -X PUT -u admin:<admin-pass> -H "accept: application/json" \
     http://localhost:8080/xapi/users/admin/roles/ContainerManager

Then ``/xapi/users/admin/roles/`` must include ``ContainerManager``, and ``/xapi/commands?name=dcm2niix`` must list
a command with a ``dcm2niix-scan`` wrapper.

.. _ts-k8s-dcm2niix-no-nifti:

dcm2niix runs but fails: ``Unable to find any DICOM images in /input``
======================================================================

``GET /xapi/containers`` shows conversion containers with status ``Failed``; their log reads
``Error: Unable to find any DICOM images in /input (or subfolders 5 deep)``.

**Cause.** XNAT's container service was not told which volume holds the archive, so it mounted the scan folder
from the node's own disk, where it is empty.

**Fix.** The chart registers the container-service backend with the release's XNAT volume. If you configure the
backend by hand, set:

.. code-block:: json

   "combined-pvc-name": "<release>-flip-trust-xnat-web",
   "combined-path-translation": "/data/xnat/"

**Keep the trailing slash** on the path: without it Kubernetes rejects every conversion job, and only
``logs/containers.log`` shows the error. Restart ``xnat-web`` after changing the backend.

.. note::

   The conversion job mounts the same volume as ``xnat-web``. With the default ``ReadWriteOnce`` volume that only
   works when the job runs on the node running ``xnat-web``. On a multi-node cluster, give the XNAT data volume a
   ``ReadWriteMany`` storage class (``xnat.web.persistence.accessMode`` and ``storageClassName``).

.. _ts-k8s-dcm2niix-stale-image:

``XNAT has 0 'dcm2niix-scan' wrappers on the pinned ...``
=========================================================

Creating a project fails with imaging-api naming both images, for example:

.. code-block:: text

   XNAT has 0 'dcm2niix-scan' wrappers on the pinned
   'ghcr.io/londonaicentre/xnat-dcm2niix:v1.0.20260724' (registered images:
   xnat/dcm2niix:latest), not one, so project ... gets no DICOM->NIfTI trigger. ...

**Cause.** XNAT keeps the conversion command in its own database, bound to the image it was first configured with.
An XNAT set up before the image was pinned keeps converting with the old one, and looks healthy.

**Check** which image each command uses:

.. code-block:: shell

   kubectl exec -n flip-trust "$XNAT_POD" -- \
     curl -s -u flipAdmin:<admin-pass> http://localhost:8080/xapi/commands | jq -r '.[] | "\(.name) -> \(.image)"'

**Fix.** Deploy again (or run ``make -C trust/deploy/helm xnat-init``). The init job moves the existing command to
the pinned image in place, so every project's conversion trigger keeps working. On Compose, see
:ref:`ts-compose-dcm2niix`.

.. _ts-k8s-dcm2niix-jobs-cap:

dcm2niix jobs swamp the node, or wait for a slot
================================================

**Symptom (no conversion cap, or a backlog from before it):** during a cohort pull the namespace fills with Pending pods
that are not the release's own, one per archived scan, each requesting a whole CPU. The node sits near 100% of its CPU
requests and nothing else schedules: a restarted trust pod stays Pending, and on AKS ``az aks command invoke`` fails
because its own pod cannot start.

**Cause.** Each conversion job requested a whole CPU, and they all started at once. The chart now caps them
(``xnat.containerService.maxConcurrentJobs``, see "Container Service jobs (dcm2niix)" in the
:gh:`chart README <trust/deploy/helm/README.md#container-service-jobs-dcm2niix>`). The cap applies only to jobs
created after the ``helm upgrade`` that re-registered dcm2niix: a job keeps the pod spec it was created with, so a
backlog from before the upgrade still requests a CPU per pod.

**With the cap (expected, not a fault):** jobs with no pod yet, whose events read
``FailedCreate ... exceeded quota: <release>-flip-trust-xnat-container-jobs``. They start as running conversions
finish; the job controller retries each at most a minute apart.

**Check:**

.. code-block:: shell

   # Conversions running against the cap
   kubectl describe resourcequota -n flip-trust -l app.kubernetes.io/component=xnat-container-jobs
   # The registration carries no resource settings (both print null)
   kubectl exec -n flip-trust "$XNAT_POD" -c tomcat -- sh -c \
     'curl -s -u "$XNAT_SERVICE_USER:$XNAT_SERVICE_PASSWORD" "http://localhost:8080/xapi/commands?name=dcm2niix"' \
     | jq '.[0] | ."reserve-memory", ."limit-cpu"'
   # Container Service jobs created before the upgrade. Every one carries XNAT_* labels; an old one has a CPU
   # *limit* in its pod template (the 1-CPU request is added to the pod, not the job), so select on the limit.
   kubectl get jobs -n flip-trust -l XNAT_PROJECT -o json | jq -r '.items[]
     | select(.spec.template.spec.containers[0].resources.limits.cpu != null) | .metadata.name'

**Fix.** If the registration still shows ``1000`` / ``1``, run ``helm upgrade`` (it re-runs the ``xnat-init`` hook).
Then delete the jobs the last command lists (``... | xargs kubectl delete job -n flip-trust``). The scans they were
for stay unconverted, so relaunch dcm2niix on them (:ref:`ts-k8s-nifti-backlog`); the cap paces them.
``make -C trust/deploy/helm selftest`` checks that a conversion completes.

.. _ts-k8s-nifti-backlog:

Some archived scans have no NIfTI
=================================

A project's sessions hold DICOM, but some scans have no NIfTI, so training sees fewer samples than the cohort has.
New scans convert normally.

**Cause.** Conversion runs once, when a scan is archived. Scans archived while the trigger was missing or broken,
or whose conversion was lost, are never converted afterwards.

**Fix.** ``reconvert_nifti`` in the imaging-api pod lists every archived scan with DICOM and no NIfTI, and with
``--launch`` converts them through XNAT's bulk launcher. Run it on an idle trust (empty retrieval queue); it skips
sessions archived in the last 10 minutes.

.. code-block:: shell

   # Report only: each FLIP project's scans without NIfTI, and what would be launched
   kubectl exec -n flip-trust deploy/trust-release-flip-trust-imaging-api -- \
     python -m imaging_api.scripts.reconvert_nifti
   # Convert one project (hub project id or XNAT project ID) and follow the conversions
   kubectl exec -n flip-trust deploy/trust-release-flip-trust-imaging-api -- \
     python -m imaging_api.scripts.reconvert_nifti --project <id> --launch

How it behaves:

- **Which projects.** Without ``--project``, ``--launch`` converts only projects whose trigger is active, meaning
  the hub's *DICOM to NIfTI* setting is on. A named project is converted whatever its trigger says.
- **No double conversions.** It never launches on a scan whose conversion has not finished. A conversion that will
  never finish holds its scan back until you pass ``--relaunch-unfinished``.
- **Followed to the result** for ``--wait`` minutes (default 30; ``0`` returns at once). Each scan is reported as
  converted, converting, without a container yet, or ended without NIfTI.
- **Retries are re-runs.** Run ``--launch`` again to retry the failures. A scan is left alone after
  ``--max-attempts`` (default 3) of its conversions have ended.
- **One failure does not stop the rest.** A project XNAT will not list is reported ``NOT READ`` and the others
  continue.

.. list-table:: Exit codes
   :header-rows: 1
   :widths: 10 90

   * - Code
     - Meaning
   * - 0
     - Every launch converted, or nothing was needed.
   * - 1
     - A project was not read, a launch failed, or a conversion ended without NIfTI.
   * - 2
     - Unknown project id. Nothing was launched.
   * - 3
     - The wait ended first. Large backlogs queue behind the cluster's capacity; run the report again later.

On Compose the same tool is ``make -C trust reconvert-nifti`` (:ref:`ts-compose-nifti-backlog`). The XNAT UI can
launch the same conversion by hand from the project's *Run Containers* bulk launcher.

.. _ts-k8s-force-repull:

Status stays on "Processing": forcing a re-pull
===============================================

The project page shows the Trust on "Processing" indefinitely, and the re-import logs
``No studies to retry import for project ...``.

**Cause.** imaging-api counts a study as *Processing* whenever XNAT holds an executed request for it, whatever that
request's status, and re-imports only studies counted as *Failed* or *QueueFailed*.

**Fix.** Delete the executed requests for the imaging project (child table first), then re-import:

.. code-block:: shell

   kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c "
   DELETE FROM xhbm_executed_pacs_request_series_ids WHERE executed_pacs_request IN
     (SELECT id FROM xhbm_executed_pacs_request WHERE xnat_project='<imaging-project-id>');
   DELETE FROM xhbm_executed_pacs_request WHERE xnat_project='<imaging-project-id>';"

Then trigger the re-import from the project page. imaging-api logs ``All studies queued successfully`` and sessions
are archived a few minutes later.

.. _ts-k8s-pacs-render:

The chart refuses to render with a real PACS
============================================

With ``pacs.host`` set to the Trust's PACS, ``helm`` stops with a message starting ``pacs.host is <host> but …``.
Each message names its fix:

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Message says
     - Fix
   * - ``xnat.web.dicomService.type is ClusterIP``
     - Expose the DICOM receiver: ``NodePort`` with ``xnat.web.dicomNodePort`` (equal to ``xnat.web.dicomPort``), or
       ``LoadBalancer``.
   * - ``xnat.web.service.type is NodePort`` (or ``LoadBalancer``)
     - That Service is now the web console only. Move the value to ``xnat.web.dicomService.type`` and set
       ``xnat.web.service.type`` back to ``ClusterIP``. Reach the console with ``kubectl port-forward``.
   * - ``xnat.web.dicomNodePort is unset``
     - Set it, equal to ``xnat.web.dicomPort``, widening the API server's node-port range if needed.
   * - ``allowedIngressCIDRsWithPorts contains 0.0.0.0/0``
     - Scope the rule to the PACS's own address. Never open the DICOM port to every address.
   * - ``no egress rule reaches its query/retrieve port``
     - Add the PACS to ``networkPolicies.allowedEgressCIDRsWithPorts``.

A trust that worked around the old single Service with its own hand-made Service and NetworkPolicy must delete them
once the chart manages DICOM exposure. Helm does not own them, so it neither adopts nor removes them:

.. code-block:: shell

   kubectl delete svc xnat-web-dicom-external -n flip-trust --ignore-not-found
   kubectl delete networkpolicy <release>-allow-ingress-cidrs -n flip-trust --ignore-not-found
   kubectl get svc,networkpolicy -n flip-trust -o name | grep -iE 'dicom|ingress'   # only the chart's are left

.. seealso::

   "Connect a real PACS" on :doc:`../deploy-flip/deploy-flip-node-kubernetes`, and
   :doc:`../components/component-pacs` for the values and network rules.

**************
OMOP data
**************

.. _ts-k8s-cohort-empty:

Cohort queries return no patients and every pod is healthy
==========================================================

**Cause.** The OMOP vocabulary was never loaded, or only partly.

**Fix.** Check whether the vocabulary load ran: see "Load the OMOP core vocabulary" on
:doc:`../deploy-flip/deploy-flip-node-kubernetes`. If a seed job was killed part-way through the DICOM vocabulary
(out of memory, evicted, a cancelled upgrade), the database can report the vocabulary as loaded while it is not, and
every later upgrade skips it. Force one reload: set ``trustData.seed.forceDicomVocab: true`` in your values file
(``VALUES_FILE``, see "Key values" on :doc:`../deploy-flip/deploy-flip-node-kubernetes`) and deploy:

.. code-block:: shell

   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> VALUES_FILE=<your values file>

.. important::

   Set it back to ``false`` afterwards and deploy again. It reloads on every upgrade, and each reload duplicates rows in
   ``concept_relationship``.

.. _ts-k8s-query-failed:

Every cohort query fails with ``query_failed``
==============================================

data-access-api answers ``500 {"detail": "query_failed"}`` and logs ``Database error (OperationalError)``. It logs
the error's class, never the database's message: that is in the omop-db pod's log, as
``FATAL: password authentication failed for user "data_analyst_reader"``. Unqualified table names may also fail
with ``The table 'person' does not exist.``

**Cause.** The OMOP data was restored from a backup that already held the read-only role with a different
password, and lacked the database's ``search_path``. Current charts reset both at every omop-db start (look for
``postStart`` in the omop-db pod's log).

**Fix on a live cluster,** without restarting omop-db:

.. code-block:: shell

   kubectl exec -n flip-trust trust-release-flip-trust-omop-db-0 -- \
     psql -U postgres -d trustomopdb -c \
     "ALTER ROLE data_analyst_reader WITH PASSWORD '<data-access-postgres-password from the Secret>';
      ALTER DATABASE trustomopdb SET search_path = omop, public;"
   kubectl rollout restart deployment/trust-release-flip-trust-data-access-api -n flip-trust

data-access-api keeps pooled connections, so it needs the restart to see the new ``search_path``.

.. _ts-k8s-trust-seed:

The ``trust-seed`` job fails
============================

The job that loads the mock data is kept when it fails, so its log is readable:

.. code-block:: shell

   kubectl logs -n flip-trust job/trust-release-flip-trust-trust-seed

- **No egress.** The job needs ``huggingface.co``, ``github.com`` / ``raw.githubusercontent.com`` and PyPI (see
  :gh:`trust/deploy/helm/NETWORK-POLICY.md`).
- **The seed tools do not fit the chart.** ``does not satisfy Python>=3.13`` means a chart from v0.15.0 or earlier
  (a Python 3.12 hook image) installed ``develop``'s seed tools, which need Python 3.13: those charts default
  ``trustData.seed.sourceRef`` to ``develop``. ``ModuleNotFoundError: No module named 'psycopg'`` means the ref is
  older than v0.10.0. The rest of the release has been applied; only the hook failed. Set ``sourceRef`` to the
  site's release tag (v0.10.0 or later) in your values file and deploy again with
  ``VALUES_FILE=<your values file>``, or move the site to v0.16.0 or later. Remove the override once the site runs a chart that derives the
  ref from its release, or it keeps seeding with the old tools.

Re-running the deploy is safe: it replaces only the listed projects' rows.

*********************
Hub connection and FL
*********************

.. _ts-k8s-heartbeat-401:

trust-api heartbeats fail with 401
==================================

.. code-block:: shell

   kubectl logs -n flip-trust deploy/trust-release-flip-trust-trust-api --tail=20

- ``Not authenticated: API key is missing.``: the API-key **header name** is wrong, not the key.
  ``TRUST_API_KEY_HEADER`` must match the hub's. ``sync-kit`` writes the kit's value into the override; a kit
  without the line leaves the chart on the platform default, ``Authorization``. Re-sync the kit as below.
- **Key rejected:** the Secret holds a key other than the registered one. Re-sync the kit:

  .. code-block:: shell

     make -C trust/deploy/helm sync-kit KIT=<CODE> HUB=<env>

- **No heartbeat at all:** check that ``CENTRAL_HUB_API_URL`` is right and that the egress policy lets trust-api
  reach it on 443.

.. _ts-k8s-fl-port-blocked:

The FL client gets ``Connection refused [Errno 111]`` connecting to the FL server
=================================================================================

Other pods in the namespace can reach the FL server address.

**Cause.** The egress policy does not open the FL server's port. By default it allows only DNS, HTTP and HTTPS;
``sync-kit`` adds the kit's FL port (``FL_EDGE_PORT_OVERRIDE``, else ``FL_EDGE_PORT``, else ``FL_SERVER_PORT``) to
``networkPolicies.allowedEgressPorts``.

**Check:**

.. code-block:: shell

   kubectl get networkpolicy -n flip-trust trust-release-flip-trust-egress -o yaml | grep -n port

**Fix.** Regenerate the override from the kit and deploy:

.. code-block:: shell

   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>

If you manage the values by hand, add the port to ``networkPolicies.allowedEgressPorts``.

.. seealso::

   "FL client won't connect" in the :gh:`chart README <trust/deploy/helm/README.md>` for the kit path, kit owner
   and GPU checks.

.. _ts-k8s-job-pods-no-study:

Job pods on: a project's jobs never start at this trust
=======================================================

**Symptom.** With ``flClient.nvflare.jobPods.enabled``, a project's training fails at the start and the hub's FL server
log names this site with ``K8sJobLauncher is configured for site … but no job image was specified``, or
``cannot build the study entry of project …``.

**Cause.** NVFLARE takes a job's image and pod template from the project's study entry, which the FL client's
launcher builds when the job starts, from the kit's default study. A trust older than v0.16 has no entry for a
project's study at all: it must upgrade before its hub. On v0.16 or later the error means the default study is
missing from the kit: ``fl-client-init`` did not switch it.

**Fix.** Upgrade the trust. On v0.16 or later, read ``kubectl logs <fl-client pod> -c fl-client-init`` and redeploy
so it runs again.

.. _ts-k8s-fl-reset:

The FL client's connection to the FL server is reset after the TLS hello
========================================================================

A TCP connection to the FL server succeeds and the egress policy allows the port, but the connection drops with
nothing read back once the TLS handshake starts.

**Cause.** An application-aware firewall at the site's perimeter rejecting TLS on a non-default port. Nothing in the
cluster changes it. Confirm with the ``openssl`` check on :ref:`deploy-trust-node-network`, from a pod or the admin
host.

**Fix.** Dial 443, the production default: the kit's hub-shared block must carry ``FL_EDGE_PORT=443`` (ask the FLIP
team to refresh an older kit) and no ``FL_EDGE_PORT_OVERRIDE``. Then redeploy with
``make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>``. A trust that must dial another port needs the
network team to allow the ``ssl`` application to the FL endpoint on it.

**********
Governance
**********

.. _ts-k8s-governance:

A service will not start after a governance edit
================================================

data-access-api crash-loops, or the NVIDIA FLARE FL client sits in ``Init:Error`` / ``Init:CrashLoopBackOff`` on its
``governance-extract`` init container. Both refuse an invalid document, and the reason is in the container log:

.. code-block:: shell

   kubectl logs -n flip-trust deploy/trust-release-flip-trust-data-access-api --tail=20
   kubectl logs -n flip-trust deploy/trust-release-flip-trust-fl-client-<net> -c governance-extract --tail=20
   # the FL client prints: [site-privacy] FATAL: <what is wrong, and where>

**Usual causes:** a key or section the format does not define, a misspelt action, a project id that is not a UUID,
a rule without an ``effect``, a ``min_cohort_size`` below the kit's floor, ``gamma <= 0`` or ``percentile`` outside
``[0, 100]``, or the site privacy filter set both in ``[fl_privacy.nvflare]`` and in ``FL_SITE_PRIVACY_*``. A
silently dropped rule would be worse than none, because the operator would believe it in force.

**Fix.** Validate the document, then deploy (``sync-kit`` also refuses an invalid one):

.. code-block:: shell

   make -C trust check-governance KIT=<CODE> HUB=<env>
   make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>

.. _ts-k8s-governance-ignored:

The governance document is right, but the pods behave as if it were absent
==========================================================================

Look at what the pods actually hold:

.. code-block:: shell

   kubectl logs -n flip-trust deploy/trust-release-flip-trust-data-access-api | grep '\[governance\]'
   kubectl exec -n flip-trust deploy/trust-release-flip-trust-data-access-api -- cat /app/governance.toml | head -5

The file in the pod is the policy actually enforced.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - What you see
     - Cause and fix
   * - ``[governance]`` line says ``no policy configured``
     - The release has no document. One set with ``--set-file`` is dropped by the next ``deploy-trust-k8s`` or
       ``upgrade-trust-k8s``: set ``ACCESS_POLICY_FILE`` in the kit and deploy through those targets.
       ``helm get values trust-release -n flip-trust`` shows what the release holds.
   * - No ``[governance]`` line at all
     - The image predates governance support and ignores the document. Move the trust to a release that has it.
   * - The line's ``sha256=`` differs from the ConfigMap's
     - The pod runs an older document. Compare against the ConfigMap, not the file on the deploy host (embedding can
       change trailing newlines): pipe
       ``kubectl get configmap trust-release-flip-trust-governance -n flip-trust -o jsonpath='{.data.governance\.toml}'``
       into ``sha256sum``. Editing the ConfigMap by hand restarts nothing; deploy with ``deploy-trust-k8s KIT=``.
   * - The FL client ignores ``[fl_privacy.nvflare]``
     - On Flower nothing reads that section. On NVIDIA FLARE the client reads only its extract:
       ``/app/governance/governance.fl_privacy.toml`` in the FL client pod.

.. seealso::

   The "Trust governance policy" section of the :gh:`chart README <trust/deploy/helm/README.md>`.

*******************
Diagnostic tools
*******************

.. _ts-k8s-dicom-ports:

DICOM addresses
===============

Defaults for the mocked Orthanc; a real PACS overrides them through the values named.

.. list-table::
   :header-rows: 1
   :widths: 22 22 26 12 18

   * - Service
     - AE title
     - Host
     - Port
     - Role
   * - XNAT receiver
     - ``FLIP_XNAT`` (``xnat.web.dicomAet``)
     - ``xnat-web-dicom``
     - 8104 (``xnat.web.dicomPort``)
     - Receives the studies the PACS sends after a C-MOVE
   * - PACS
     - ``ORTHANC`` (``pacs.aeTitle``)
     - ``orthanc`` (``pacs.host``)
     - 4242 (``pacs.qrPort``)
     - Answers C-FIND and C-MOVE

XNAT queries the PACS under the receiver's own AE title, so there is no separate AE for imaging-api. The receiver's
expected settings in XNAT's database are ``ae_title=XNAT, port=8104, direct_archive=t, custom_processing=t,
identifier=dqrObjectIdentifier``:

.. code-block:: shell

   kubectl exec -n flip-trust trust-release-flip-trust-xnat-db-0 -- psql -U xnat -d xnat -c \
     "SELECT id, ae_title, port, direct_archive, custom_processing, identifier FROM xhbm_dicomscpinstance;"

Fix a wrong receiver through XNAT's API (:ref:`ts-k8s-unassigned`), not with SQL: XNAT caches the receiver, so a
database-only change needs a restart.

.. _ts-k8s-manual-dicom:

Manual DICOM tests
==================

The chart ships no DICOM test pod. Start a throwaway pod from any image with DCMTK, then:

.. code-block:: shell

   kubectl exec -n flip-trust <dcmtk-pod> -- echoscu orthanc 4242           # PACS
   kubectl exec -n flip-trust <dcmtk-pod> -- echoscu xnat-web-dicom 8104    # XNAT receiver
   # Find studies on Orthanc
   kubectl exec -n flip-trust <dcmtk-pod> -- findscu -aet DCMTK -aec ORTHANC orthanc 4242 \
     -k "QueryRetrieveLevel=STUDY" -k "StudyInstanceUID=" -k "AccessionNumber="
   # Send one study to XNAT
   kubectl exec -n flip-trust <dcmtk-pod> -- movescu -aet DCMTK -aec ORTHANC -aem XNAT orthanc 4242 \
     -k "QueryRetrieveLevel=STUDY" -k "StudyInstanceUID=<uid>"

Aim C-ECHO at ``xnat-web-dicom``, not ``xnat-web``, which serves the web console only. A passing C-ECHO does not
prove imports work (:ref:`ts-k8s-cstore-aborts`); ``make -C trust/deploy/helm smoke-cstore`` does.
