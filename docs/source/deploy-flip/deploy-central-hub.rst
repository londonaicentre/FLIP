.. _deploy-central-hub:

########################
Deploy the Central Hub
########################

The Central Hub is the cloud-hosted side of FLIP. It manages projects and users, runs the federated learning server
and serves the web UI. It runs on AWS and is provisioned with Terraform (or OpenTofu) from one root module,
``deploy/aws/``.

This page covers what every hub deployment shares; :doc:`deploy-central-hub-aws-lza` has the architecture and the
runbook. To deploy a trust, see :doc:`deploy-trust-node`.

.. contents:: On this page
   :local:
   :depth: 1

****************
Deployment shape
****************

The hub deploys onto an AWS estate governed by the `Landing Zone Accelerator
<https://aws.amazon.com/solutions/implementations/landing-zone-accelerator-on-aws/>`_, where a platform team owns the
network, the guardrails and a shared edge, and workload accounts are denied VPC-layer creation. FLIP uses the network
it is given instead of building one, and ingress arrives through the estate's own edge over a Transit Gateway, so you
must coordinate with whoever runs the estate. See :doc:`deploy-central-hub-aws-lza`.

The self-contained single-account mode, in which FLIP built its own VPC and in-account edge, was removed in
``v0.14.0``. To move a hub off it, see :ref:`deploy-central-hub-migrating`.

.. toctree::
   :maxdepth: 1
   :hidden:

   deploy-central-hub-aws-lza

.. _deploy-central-hub-costs:

*************
Running costs
*************

These are rough figures for the **Central Hub only** (one hub, one FL net). They were measured from the AI Centre's
own bills in September 2026, in ``eu-west-2``, in US dollars before VAT, at on-demand prices. For a budget, use what
Cost Explorer reports for your account.

.. list-table::
   :header-rows: 1
   :widths: 50 14 36

   * - What bills to the workload account
     - Roughly
     - Notes
   * - ECS Fargate (three tasks), RDS and RDS Proxy, EFS, the internal NLB, CloudWatch, GuardDuty and Security Hub;
       the NAT gateway, endpoints, CloudFront and WAF are the estate's
     - $400 a month
     - Plus a share of the **platform layer**: Transit Gateway attachments, the central
       Network Firewall, central endpoints and NAT, and the shared edge. For the AI
       Centre's estate that layer is of the order of $800 a month in total. It exists
       whether or not FLIP is deployed, so attribute all of it to FLIP only when FLIP is
       the estate's sole workload.

The platform layer's charges land on the platform team's accounts rather than the workload's, so agree with them how
that cost is recharged. Staging costs about the same as production: nothing in the hub scales with the number of
users.

.. note::

   **Trust hosts are not included.** A trust's cost depends on its GPU instance and how long that instance is busy,
   which depends on the projects it joins; see :doc:`deploy-flip-node-aws-ec2` for an AWS node's cost. For
   always-on versus on-demand GPUs, see *GPU Resource Management* in :doc:`deploy-flip-node-in-tre`.

*************
Prerequisites
*************

1. **AWS CLI with SSO access.** Configure it once with ``aws configure sso``, then sign in with
   ``aws sso login --profile <profile>`` whenever the session expires.
2. **Terraform >= 1.13.1** (or OpenTofu).
3. **Python 3.13** with `UV <https://docs.astral.sh/uv/guides/install-python/>`_.
4. **GitHub CLI** (``gh``), and a **GitHub Container Registry login** to pull the pre-built images. Create a GitHub
   personal access token with the ``read:packages`` scope, then:

   .. code-block:: shell

      echo <GITHUB_PAT> | docker login ghcr.io -u <GITHUB_USERNAME> --password-stdin

5. **An environment file** in the project root for your environment (see the table below).
6. **AWS profiles** in ``~/.aws/config`` named after each environment (see the table below). The Makefile refuses to
   run if the active profile does not match the chosen environment. Use short aliases that point at your SSO
   accounts, one block per environment:

   .. code-block:: ini

      [profile stag]
      sso_session = <sso-session>
      sso_account_id = <staging-account-id>
      sso_role_name = <sso-role-name>
      region = <aws-region>
      output = json

   If your profile names differ, set ``STAG_AWS_PROFILE`` or ``PROD_AWS_PROFILE`` to them, in the env file or on the
   ``make`` command line.
7. The **AWS Session Manager plugin**, for a shell on the hub's SSM bastion (``make bastion-shell``). The bastion has
   no SSH key pair. See "Remote Access via SSM Session Manager" in :gh:`deploy/aws/README.md`.

**Choose the hub with** ``HUB``, which every target in ``deploy/aws`` requires:

.. list-table::
   :header-rows: 1
   :widths: 18 30 26 26

   * - ``HUB``
     - Environment file
     - AWS profile
     - Treated as
   * - ``stag``
     - ``.env.stag``
     - ``stag``
     - staging
   * - ``prod``
     - ``.env.prod``
     - ``prod``
     - production

With ``HUB=prod``, deleting the database instance takes a final snapshot first; staging does not.

************************
Required IAM permissions
************************

The operator role that provisions the infrastructure needs these managed policies, or custom permissions covering
the same ground:

.. list-table::
   :header-rows: 1
   :widths: 22 46 32

   * - Service
     - Needed for
     - Managed policy
   * - EC2
     - Instances and security groups, and reads of the platform's VPC and subnets
     - ``AmazonEC2FullAccess``
   * - ECS and Fargate
     - The cluster, task definitions and services. Task images come through the account's ECR pull-through cache
     - ``AmazonECS_FullAccess``
   * - RDS
     - The database, its subnet group and parameter group
     - ``AmazonRDSFullAccess``
   * - EFS
     - The shared FL workspace volumes
     - ``AmazonElasticFileSystemFullAccess``
   * - CloudWatch Logs
     - ECS task logs
     - ``CloudWatchLogsFullAccess``
   * - Secrets Manager
     - Database credentials and API secrets
     - ``SecretsManagerReadWrite``
   * - IAM
     - Roles for the EC2 hosts and the ECS tasks
     - ``IAMFullAccess``
   * - Load balancing
     - The internal network load balancer, carrying both the ``/api/*`` web leg and FL traffic
     - ``ElasticLoadBalancingFullAccess``
   * - CloudFront
     - The origin access control, function and policies this stack declares (the distribution and its WAF are the
       networking account's)
     - ``CloudFrontFullAccess``
   * - Certificate Manager
     - The ``eu-west-2`` certificate for the internal load balancer's web listener: this stack's own when
       ``MANAGE_DNS=true``, otherwise the platform's, read by name
     - ``AWSCertificateManagerFullAccess``
   * - Route 53
     - The private hosted zone for the FL server's name, and the certificate's validation records once
       ``MANAGE_DNS=true``
     - ``AmazonRoute53FullAccess``
   * - Cloud Map
     - The private DNS namespace the ECS tasks use to find each other
     - ``AWSCloudMapFullAccess``
   * - Systems Manager
     - AMI lookups and the Parameter Store entries the ECS tasks read
     - ``AmazonSSMFullAccess``
   * - SES (optional)
     - Email templates
     - ``AmazonSESFullAccess``

The deployed hosts and services do not get these broad permissions; each runs with a scoped role:

- **Central Hub bastion:** Session Manager access only. It cannot read FLIP secrets or buckets.
- **ECS tasks:** each service has its own task role with the application permissions it needs.

The workload account's Identity Center permission set replaces this list, bounded by the estate's service control
policies. Creating network resources is denied there by design.

***********************
Service authentication
***********************

The hub uses two kinds of key and a per-job credential. See :doc:`/sys-admin` for full details.

.. list-table::
   :header-rows: 1
   :widths: 22 40 38

   * - Key
     - What it protects
     - How it is created
   * - **Trust API key**
     - Each trust's calls to the hub. One key per trust.
     - Minted when you register the trust and written once into its kit file
       (``trust/.env.<CODE>.<hub>``). The hub keeps only a hash.
   * - **Job credential**
     - Calls from the FL server to the hub API about one model. One per FL job.
     - Minted by the hub when it dispatches the job. Nothing to configure.
   * - **Trust-internal service key**
     - Calls between services inside one trust. One key per trust; the hub mints it and never stores it.
     - Minted alongside the trust API key and written into the trust's kit file.

The two per-trust keys are minted when you register the trust from the command line (see
:ref:`deploy-central-hub-register-trusts`), or, for a trust added in the UI, when its kit is first downloaded.

.. _deploy-central-hub-register-trusts:

******************
Registering trusts
******************

*Who: FLIP admin, with AWS access to the hub's account.* The hub must already be deployed: registration runs as a
one-off task inside it.

A trust's **kit file**, ``trust/.env.<CODE>.<hub>``, is its identity and its configuration: ``HUB=prod`` reads
``trust/.env.<CODE>.prod``, ``HUB=stag`` ``trust/.env.<CODE>.stag``.

This section is the command-line route. A site can instead be added with **Add Trust** on the Connection Status
page and download its own kit from the FLIP UI, with no kit file on your workstation:
:ref:`onboarding-kit-from-ui`. Use the command line for nodes the hub team runs.

1. **Create the kit file.** From the repository root:

   .. code-block:: shell

      make new-trust TRUST_CODE=<CODE> TRUST_NAME="<trust name>" HUB=<hub>

   The trust's name, code and region are read from this file, never from environment variables.

2. **Register the trust on the hub.**

   .. code-block:: shell

      make -C deploy/aws register-trusts KIT=<CODE> HUB=<hub>

   Leave out ``KIT`` to register every kit file present for the environment. This writes the trust's
   **credentials** (API key, trust-internal service key and FL kit slot) into the kit file, and mints the trust's
   XNAT passwords, trust-side runtime secrets that are not part of the hub's kit. It then fills the
   **hub-shared settings** (encryption key, hub URL, kit date, image tags, FL ports) from your local ``.env.<hub>``,
   as ``make sync-trust-kit KIT=<CODE> HUB=<hub>`` does. If any of them is missing there, the target fails and
   names it; set it in ``.env.<hub>`` and run it again.

Registration works the same for both FL backends: the kit takes ``FL_BACKEND`` from the hub, and the slot it claims
maps onto the matching FLARE participant kit or Flower SuperNode key.

**Registration is idempotent.** Running it again for a trust that is already registered issues no new credentials,
because the hub keeps only hashes of them; it logs *already registered* and refreshes the hub-shared settings.
Credentials are written into the kit file on first registration only, and any host-specific edits you made to the
file are kept.

.. _deploy-central-hub-admit-trust-address:

**Admit the trust's address at the FL endpoint.** Where the hub's edge admits FL connections only from listed
addresses, as on the AI Centre's hubs, a trust that reaches the hub over the internet cannot train until the address
its traffic leaves from is listed. The trust operator sends that address (the onboarding checklist prints it). Then:

.. code-block:: shell

   make -C deploy/aws admit-trust-address CIDR=<address> SITE=<CODE> HUB=<hub>

``SITE`` is the trust's code, or one label for a site whose trusts share an address. The address is admitted within
seconds, on every FL port of that hub, with no pull request and no Terraform apply.
``make -C deploy/aws trust-addresses HUB=<hub>`` lists what is admitted, and
``make -C deploy/aws remove-trust-address CIDR=<address> HUB=<hub>`` withdraws an address. The command takes a public
IPv4 address or a range no wider than /24, and refuses anything else. A trust on a site-to-site VPN needs no entry.

The addresses are the entries of a prefix list in the platform's networking account, one per hub, which the platform
team creates and names in the edge's security group (:ref:`deploy-central-hub-aws-lza-edge`). The three commands
need ``FLIPAdminAccess`` in the hub's own account: that access, and no other, can assume the role that edits the
hub's list.

**Getting the kit to the trust host** is a separate, explicit step; nothing copies the kit file anywhere.

- For a node from ``trust/deploy/terraform/aws/ec2``, that root's ``make deploy KIT=<CODE> HUB=<hub>`` reads the kit
  locally and passes its values to the containers on the host (:doc:`deploy-flip-node-aws-ec2`).
- For an on-prem trust, package the kit file, ``.env.<CODE>.<hub>``, with the trust's share of the FL kit for its
  ``FL_KIT_SLOT``, then hand the package to the operator as in step 4 of :doc:`onboarding-a-trust`:

  .. code-block:: shell

     make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=<hub>

If registration fails
=====================

- **The error is printed for you.** The command prints the last lines of the task's log before cleaning up. That
  is where the remedy is, for example that the FL kit slots have run out.
- **A run over several kits tries every kit** and exits non-zero if any failed, so one bad kit never blocks the
  rest and a partial failure never looks like success.
- **"No trust/.env.<CODE>.<hub> kits found"** means no kit file exists for this environment (``.example`` templates
  do not count). Run ``make new-trust`` first. This is only a warning, so a ``full-deploy`` carries on past it.

.. _deploy-central-hub-kit-slots:

Running out of FL kit slots
===========================

Registration fails with ``NoFreeKitSlotError`` ("No FL kit slots available…") when the hub has no claimable FL kit
slot left. (If it says instead that the kit-slot source could not be read, the hub could not list its kits: there is
nothing to add, so try again and check the hub's log.) One command adds more, on either FL backend:

.. code-block:: shell

   make -C deploy/aws add-fl-kits N=2 HUB=<stag|prod>

``N`` is the number of new kits to make. Existing kits are never touched and no CA is rotated.

- On a **FLARE** hub the command restores and verifies each net's CA workspace, which needs the FLARE provisioning
  tools, then makes and uploads the kits.
- On a **Flower** hub it makes new SuperNode key pairs, uploads the public keys, copies them to the hub with a
  one-off ECS task, starts a new deployment of the FL API (which resets the SuperLink to idle with every key
  registered), and uploads the private keys last. The SuperLink is not restarted and a running job is not
  disturbed.

It pauses for you to confirm the plan it prints (``YES=1`` skips the prompt). The hub reads its slots straight from
the kits in S3 at every registration, so the next ``register-trusts`` can claim one: no Terraform apply and no
restart. Every complete kit in S3 can be claimed, so delete a kit there rather than keep one that should not be
handed out; a trust that already holds that slot keeps it. On Flower, delete only the private key: the public key
keeps the number from being used again, and the hub's log then lists that slot as not claimable.

Deleting a trust (``make -C deploy/aws delete-trust``) retires its slot. The slot's FL kit was issued to that trust,
which may still hold a copy, so the hub never gives the slot to another trust and each deletion uses one up. A trust
in a queued or running job is not deleted: stop the training of the models ``delete-trust`` names, or let it finish,
first. Slots freed before the hub retired them are retired when its database is upgraded: every free slot below the
highest one a trust holds, and one more above it for each trust ever deleted, so a few spare kits may be retired
with them.

On NVFLARE the hub also tells the FL server to refuse the retired name, and ``delete-trust`` warns when it could not;
the hub repeats it before each job. An FL server whose kit's policy does not grant ``disable_client`` yet refuses
that command, so every deletion warns until the server kit is updated, as :gh:`fl-services/nvflare/README.md` ("Site
authorization policy") describes; the trusts' kits do not need it. The FL server refuses the name until it is
replaced, so after restoring the hub database to a point before a deletion, start a new deployment of the FL server.

On Flower nothing refuses a retired slot: its SuperNode key can still connect to an idle SuperLink. Each run's
SuperLink admits only the keys of the trusts taking part, so that SuperNode is never sent a run.

.. warning::

   If a run stops part-way, it prints what it uploaded. A kit that is not complete on every net is never
   claimed, and the hub's log names it with the files it lacks. Re-run ``add-fl-kits`` with the number of kits still
   needed: it numbers past every kit in S3 and every name it has already issued, so a name is never used twice and
   the numbering can skip one. Delete the incomplete kit from S3 (on Flower, the public keys the run names), or the
   hub keeps warning about it.

.. warning::

   On a hub that has been switched between NVFLARE and Flower, the first kits a run makes can carry names that
   trusts registered under the other backend already hold, so they add no free slot. Ask for enough kits to pass
   the highest slot the hub has assigned.

.. note::

   A Flower SuperLink holds its registered SuperNodes in memory. Its supervisor starts it idle, admitting every
   Trust, and the FL API resets it to every Trust when the FL API starts and when a run ends, and to only a run's
   Trusts when the run starts. After a Terraform apply, ``deploy-centralhub``, a rollback, staging power-on or a
   crash, the SuperLink therefore comes back admitting every Trust; a run admits only its own, and Trusts that are
   not in it keep retrying until it ends. :gh:`fl-services/flower/README.md` has
   the detail.

.. seealso::

   :gh:`fl-services/nvflare/README.md` — minting kits by hand, and onboarding a new client onto an existing network.

   :gh:`fl-services/flower/README.md` — how a Flower hub adds SuperNode keys, and what the order of its steps
   protects.

.. _deploy-central-hub-rotate-trust-keys:

*************
Rotating keys
*************

*Who: FLIP admin, with AWS access to the hub's account.* For a site on a Docker Compose host or Kubernetes, the
trust's Trust Admin or a FLIP admin can do this from **Trust settings** on its My Trust page instead, with **Issue new
keys** ("Later — issue new keys" on :doc:`onboarding-a-trust`). That route is always an immediate cutover, like ``REVOKE_OLD=1`` below, and also drops
any key a command-line rotation had staged; the points under "Two more things to plan for" apply to both routes. From the command line, a trust's API key and
trust-internal service key are reissued in place, without re-registering it:

.. code-block:: shell

   make -C deploy/aws rotate-trust-keys KIT=<CODE> HUB=<env>

``KIT`` is required, and exactly one trust rotates per run. The trust keeps its id, its code and its FL kit slot,
and the change is recorded as a ``ROTATED`` entry in the trust audit log. The new credentials are written into
``trust/.env.<CODE>.<suffix>``.

**By default the new key is staged, and the site stays online.** The hub accepts both the old and the new key until
the trust first calls it with the new one, which happens as soon as its containers are recreated from the new kit.
That call promotes the new key: the old one is refused from then on, and the audit log records ``KEY_PROMOTED``.
If the new key is never used within ``TRUST_KEY_ROTATION_GRACE_DAYS`` (14 by default), the hub stops accepting it
at the deadline, later clears it and records ``KEY_EXPIRED``. A site that never switched carries on with its old key.
A site that installs the new kit *after* the deadline is refused, because the key in that kit was dropped: rotate
again and deliver the newer kit. A kit lost in transit is recovered the same way: the new pending key replaces the
lost one, and the site never stopped working.

``TRUST_KEY_ROTATION_GRACE_DAYS`` is a flip-api setting with no Terraform passthrough, so a deployed hub always uses
the 14-day default; only a local development hub reads it from ``.env.development``. The same holds for the other
flip-api settings the env example lists as commented lines (upload size caps, presigned-URL lifetime, allowed file
types, scan timings): a deployed hub runs the code defaults, except ``MAX_MODEL_FILE_BYTES``, which the ECS task
definition fixes at 5,000,000,000 bytes. ``LOG_LEVEL``, ``NET_ENDPOINTS`` and ``DB_PORT`` in ``.env.<hub>`` are not
read by a deployed hub either: it logs at ``INFO``, and Terraform sets the other two.

**For a key known to be leaked, cut it off at once** with ``REVOKE_OLD=1``:

.. code-block:: shell

   make -C deploy/aws rotate-trust-keys KIT=<CODE> HUB=<env> REVOKE_OLD=1

The hub then refuses the old key the moment the rotation commits, and the trust is offline until its containers are
recreated from the new kit. Plan that as a short outage for the site.

**Check that the old key is refused.** Once a staged rotation is promoted, or straight after ``REVOKE_OLD=1``, a call
with the old key must get ``401``. Do not test with the *new* key while a rotation is staged: any authenticated call
with it promotes it, and the site, still on the old key, is refused from then on.

.. code-block:: shell

   curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: <old TRUST_API_KEY>" \
     https://<hub>/api/trust/heartbeat

Two more things to plan for:

- **The trust-internal service key rotates with it**, so every trust-internal container has to restart together, not
  only ``trust-api``. Deliver the kit and recreate them in one step:

  - AWS EC2 node: ``make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env>``.
  - On-prem: package the rotated kit and have the operator run their upgrade command:

    .. code-block:: shell

       make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=<env>

  Do **not** use that root's ``deploy``: it is a first-install command that resets XNAT.

  The hub never checks the trust-internal service key, so a site on a Docker Compose host can also rotate it on its
  own, without the hub and without touching its API key:
  ``make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>``, then recreate every container the same way.
  This is for Compose only. A Helm, AKS or Snowflake site runs from a copy synced from the kit, and the hub
  operator's copy of the kit still holds the old key, so the next kit delivered from it puts the old key back.
  There, rotate both keys from the hub with ``rotate-trust-keys`` and re-sync the kit.
- **XNAT credentials do not rotate with it.** Their passwords live in the same kit, but changing them has its own
  caveat: Postgres applies ``XNAT_DATASOURCE_*`` only at the first initdb of the ``xnat-db`` volume, so a rotated value
  must also be applied to the live database. See ``make generate-xnat-credentials FORCE=1`` and the
  ``ALTER ROLE`` commands it prints.
- **The FL kit does not rotate with it.** The trust keeps its slot, and with it the same NVFLARE client key or Flower
  SuperNode key, which stays valid. If that key was exposed too, the only way to give the trust a new one today is
  to delete the trust and register it again: the deletion retires the slot and the new registration takes one that
  has never been issued. On Flower the old key can still connect to an idle SuperLink, though it is never sent a run. That also deletes the trust's records on the hub (:ref:`admin-backup-and-restore`), so
  do it only for an FL key known to be exposed.

Rotating a trust that has no FL kit slot fails rather than minting keys the trust could not use: reclaiming a slot
is a separate operation.

.. _deploy-central-hub-deploys:

**********************************
Deploying and rolling back the hub
**********************************

*Who: FLIP admin.* This redeploys the hub's services (``flip-api``, ``fl-api-net-1``, ``fl-server-net-1``, and on a
Flower hub ``fl-serverapp-net-1``) and publishes the UI. Every deploy pins an immutable image tag.

1. **Pause FL activity.** Replacing the FL server kills any training run in progress and leaves its model stuck at
   ``RUNNING``. Enable Deployment Mode (*Admin → Deployments*): queued jobs hold, and only a running job
   needs to finish. Wait until ``GET /fl/quiesce`` reports ``deployment_mode: true`` and ``fl_quiesced: true``.

2. **Deploy.** From a clean checkout of the branch you are deploying:

   .. code-block:: shell

      make -C deploy/aws deploy-centralhub HUB=<hub>

   This deploys the build of the tip of ``origin/main`` (``HUB=prod``) or ``origin/develop`` (``HUB=stag``), tagged
   ``sha-<short7>``. On a hub that pulls straight from GHCR, it first checks that every service has an image at that
   tag with an ARM64 build (the hub's services run on ARM64), so a missing image deploys nothing. **On an LZA
   estate**, which pulls through the account's ECR cache, nothing is checked first: a missing or x86-only image shows
   up as ``Services did not stabilise``. Roll back (below), publish the image and deploy again.
   With ``HUB=prod`` it asks you to confirm first. It finishes by building the UI from your working tree and
   publishing it.

3. **Resume.** Disable Deployment Mode.

**Merging also deploys.** CI applies Terraform on every push to ``develop`` (staging) and ``main`` (production). An
apply that changes a service's task definition puts that service on the commit's own image. When the plan would
disrupt FL, the run waits for approval on the ``fl-quiesce-stag`` or ``fl-quiesce-prod`` GitHub environment, and
approving it says FL is quiet: turn on Deployment Mode and wait for ``GET /fl/quiesce`` as in step 1 before you
approve, and turn it off once the apply is done. Where the repository variable ``FL_QUIESCE_AUTO_STAG`` or
``FL_QUIESCE_AUTO_PROD`` is ``true``, the apply does that itself: staging then asks no one, and production's
approval is consent only. See :gh:`deploy/aws/README.md <deploy/aws/README.md#terraform-ci-plan-on-pr-apply-on-merge>`.

To deploy a specific build, pass ``TAG=sha-<short7>`` or a release tag, ``TAG=v<X.Y.Z>``. A tag built before the
hub moved to ARM64 has no ARM64 image and will not start. To deploy a feature
branch, first build its images with ``gh workflow run <workflow>.yml --ref <branch>``, wait for the run to pass,
then deploy its ``sha-`` tag.

**If the deploy stops on a missing image** (a GHCR registry only), the build for that commit has not been published. The image builds only
run for the services a merge touched, and the ``flip-api`` build waits for its tests, so right after a merge an image
may be missing or still building. The message names the workflow: run it with ``gh workflow run`` as above, then
deploy again. If the message reports a registry error rather than a missing image (an outage, or an authentication
failure), do not trigger rebuilds.

Rolling back
============

.. code-block:: shell

   make -C deploy/aws rollback-centralhub HUB=<hub>

This points each service back at its previous revision in seconds, with no rebuild, and retires the revision it
rolled away from so a later Terraform apply cannot bring it back.

- **The UI does not move.** Re-run ``make -C deploy/aws deploy-ui HUB=<hub>`` from the matching commit if
  it must.
- **On a FLARE hub** it first resets the FL server's local state on EFS and re-syncs the kit, which takes a
  minute or two. If that step fails, nothing is rolled back. ``SKIP_FL_LOCAL_RESET=1`` skips it.

.. warning::

   Do not roll back after a **partial** deploy (some services moved before a failure). A rollback moves every
   service down one revision, including the ones the failed deploy never touched. Publish the missing build and
   deploy again instead.

.. note::

   **Laptop Terraform applies and deploys interact.** Terraform owns the task-definition skeleton, but a routine
   apply leaves the deployed image in place. Two exceptions:

   - If an apply registers a new task definition, it goes live with the bootstrap image tags from the env file
     (``DOCKER_TAG``, ``DOCKER_FL_TAG``). Run ``deploy-centralhub`` again afterwards.
   - ``make apply`` applies the saved plan. A plan made **before** a ``deploy-centralhub`` rolls the image back, so
     run ``make plan`` again after every deploy.

**********************************************
Upgrading across the payload-encryption change
**********************************************

Task payloads between the hub and its trusts are encrypted with AES-256-GCM. Releases before ``v0.7.0`` used
AES-CBC, and the two formats are **not compatible**. A hub and every trust registered to it must upgrade together, in
one maintenance window.

*Who: FLIP admin (hub) and every trust operator*

1. **Pause FL activity** as in step 1 of :ref:`deploy-central-hub-deploys`: enable Deployment Mode and wait until
   ``GET /fl/quiesce`` reports ``deployment_mode: true`` and ``fl_quiesced: true``.
2. **Redeploy the hub and every trust** in the same window: ``deploy-centralhub`` for the hub (see
   :ref:`deploy-central-hub-deploys`), and the upgrade command for each trust's platform (``upgrade-onprem-trust``,
   ``upgrade-trust-k8s``, or an EC2 node's ``make upgrade``; see :ref:`admin-upgrading-sites`). Do not use a
   first-install command (``up-onprem-trust``, an EC2 node's ``make deploy``) here: it resets XNAT.
3. **Resume.** Disable Deployment Mode.

.. warning::

   Anything still encrypted in the old format when you upgrade fails afterwards. Step 1 prevents this. If it happens:

   - A task a trust collected before it upgraded stays ``IN_PROGRESS``. Reset it to ``PENDING``.
   - A running FL job fails at the trust's imaging service once that trust upgrades.

.. important::

   ``AES_KEY_BASE64`` must be identical on the hub and on every trust, and decode to exactly 32 bytes. On staging and
   production, the hub's value is the one CI wrote into Secrets Manager, which may differ from your checked-out
   ``.env.<hub>``. Recover the deployed value with ``deploy/aws/scripts/reconcile_ci_env.py`` before you
   create or refresh trust kits.

   A mismatched key fails closed: the trust reports every task as ``Invalid payload: failed authentication``, and
   the trust's imaging and data-access services answer the FL client with a 400. A 500 from either is a different
   fault (the key could not be loaded, for example), not a mismatch.

***********************
Applying schema changes
***********************

Database migrations apply **automatically**. Every time a ``flip-api`` container starts, it brings the hub database
up to date before serving traffic. If a migration fails, the container refuses to start rather than run against a
schema it does not expect.

- **Development**: ``make restart`` recreates the ``flip-api`` container (``deploy-flip-api-1``), which migrates on
  boot.
- **Staging and production**: a normal redeploy (:ref:`deploy-central-hub-deploys`) migrates before the new task
  serves traffic.

Migrations alter the existing tables in place, so your data is preserved. There is **no** drop-and-recreate step for
the hub database in routine operation.

.. note::

   For developers: every change to the hub's database models must ship an Alembic revision in the same PR, and CI
   fails otherwise. How to author and review one is in :gh:`flip-api/README.md`.

**********************************
FL image compatibility on upgrade
**********************************

The hub now **requires** FL clients to identify themselves when they report training metrics and logs. FL images built
before this change do not, so the hub and the FL images (``flare-fl-base`` for FLARE, ``flower-fl-base`` for Flower)
must be upgraded together.

.. warning::

   With an old FL image, training appears to complete but the metrics chart and logs stay empty: the hub rejects the
   reports and the client ignores the rejection. Deploy the hub and bump the trust-side FL image tag in the same
   maintenance window, and do not run training in between.

The same release of the ``flip-utils`` package adds the trust-internal service key to the ``flip`` client calls (see
:ref:`trust-internal-service-authentication`).

************
Email setup
************

FLIP sends its own emails through Amazon SES. Before the first deploy:

1. **Verify the sender identity.** Terraform creates the SES identity; click the link in the verification email sent
   to that address.
2. **Check the status.** The identity should show **Verified** in the SES console.

If SES is still in its sandbox, request production access from the SES console. Until then you can only send to
verified addresses.

**If the verification link has expired**, delete the FLIP identity in the SES console (*Configuration → Identities*),
then run ``make -C deploy/aws plan apply HUB=<hub>`` to create it again and send a new link.

Sending from your own domain
============================

Mail sent from an address on a domain you do not control (a webmail address, say) fails the receiving server's DMARC
check and is often junked or dropped. So FLIP also creates an SES identity for the hub's own domain
(``HUB_DOMAIN``), and you move the sender onto it in steps. Until you do, nothing changes: FLIP sends from
``SES_VERIFIED_EMAIL``, and access-request notifications go to that same address.

1. **Publish the DNS records** in the zone that serves ``HUB_DOMAIN``. The three DKIM tokens are the
   ``SesDkimTokens`` Terraform output, available after the first apply:

   .. list-table::
      :header-rows: 1
      :widths: 45 10 45

      * - Name
        - Type
        - Value
      * - ``<token>._domainkey.<HUB_DOMAIN>`` (one per token)
        - CNAME
        - ``<token>.dkim.amazonses.com``
      * - ``mail.<HUB_DOMAIN>``
        - MX
        - ``10 feedback-smtp.<region>.amazonses.com``
      * - ``mail.<HUB_DOMAIN>``
        - TXT
        - ``v=spf1 include:amazonses.com ~all``
      * - ``_dmarc.<HUB_DOMAIN>``
        - TXT
        - ``v=DMARC1; p=quarantine``

2. **Wait for the domain identity to show Verified** in the SES console. It usually does within minutes of the records
   resolving. SES looks for the DKIM and MAIL FROM records for only 72 hours after the identity is created, then marks
   both **Failed** and stops looking, so a DNS change that takes longer, through another team's zone say, needs one
   more step: once the records resolve, open the domain identity in the SES console and choose **Retry DKIM
   verification**, then **Retry configuring MAIL FROM domain**. Both keep the same tokens, so the published records
   stay valid.
3. **Set** ``SES_SENDER_EMAIL=no-reply@<HUB_DOMAIN>`` in the hub env file and apply. FLIP's own emails now come from
   that address. ``SES_VERIFIED_EMAIL`` stays the address access-request notifications are sent to, so keep it a
   mailbox somebody reads.
4. **Request SES production access** for the account, if it is still in the sandbox.
5. **Set** ``COGNITO_EMAIL_VIA_SES=true`` and apply, so invitations and password-reset codes come from the same
   address through SES.

.. warning::

   Keep the order. A sender address set before the domain is verified stops FLIP's own emails. Cognito switched to SES
   while the account is in the sandbox delivers only to verified addresses, so users stop receiving invitations and
   reset codes that Cognito's built-in sender delivers today.

**To check email works end to end**, send each email once and open it in a real mail client. While the account is in
the sandbox, verify each recipient address in the SES console first (*Configuration → Identities → Create identity →
Email address*).

- **Invitation:** register a new user in FLIP. This one comes from Cognito, so it checks Cognito's sender, not SES.
- **Access request:** submit the *Request Access* form on the sign-in page. It is covered by the next daily summary,
  sent at 08:00 UTC to ``SES_VERIFIED_EMAIL``.
- **XNAT invite:** create a project with that new user in it, then stage and approve it at a trust. When the trust has
  created the project in its XNAT, each project user without an XNAT account there gets an invite with a set-password
  link.
- **Added to a project:** approve a second project at the same trust with the same user. The trust sends this notice
  only to users who have signed in to its XNAT before (opening the set-password link counts); anyone else gets the
  invite again.

In the mail client's view of the original message (*Show original* in Gmail), SPF, DKIM and DMARC should all show
**PASS**, with DKIM signed for ``HUB_DOMAIN``.

.. note::

   SES carries only the emails FLIP itself sends: access-request summaries, XNAT credential emails and Trust upgrade
   notices.
   **Cognito sends user invitations and password-reset codes itself**, not through SES, unless
   ``COGNITO_EMAIL_VIA_SES=true`` (above). So with the default, a broken or sandboxed SES identity does not stop
   invitations or password resets, and fixing SES does not fix them. Cognito's built-in sender has its own delivery
   limits.

.. note::

   Development uses neither service. Emails are written to the ``flip-api`` log instead of being sent, and a local
   Keycloak replaces Cognito for sign-in. The dev Keycloak has no mail server, so a new user gets the shared dev
   password (``ADMIN_USER_PASSWORD``) as a temporary password instead of an invitation. See :doc:`deploy-local-dev`.

.. _deploy-central-hub-mfa-recovery:

*******************************************
Recovering an administrator's lost MFA
*******************************************

Every hub user must sign in with a TOTP authenticator. To reset another user's MFA, use *Reset MFA* in the Admin
area (see :doc:`/sys-admin/admin-project-and-user-management`). That needs a signed-in session, so an administrator
who has lost their **own** authenticator cannot use it.

*Who: another operator with AWS credentials for the hub's account, and permission for*
``cognito-idp:AdminSetUserMFAPreference`` *and* ``cognito-idp:AdminUserGlobalSignOut``.

1. **Find the user pool ID.** It is ``AWS_COGNITO_USER_POOL_ID`` in the environment file (written by
   ``make update-env``), or:

   .. code-block:: shell

      cd deploy/aws
      USER_POOL_ID=$(terraform output -raw CognitoUserPoolId)

2. **Clear the administrator's TOTP setting.**

   .. code-block:: shell

      aws cognito-idp admin-set-user-mfa-preference \
        --user-pool-id "$USER_POOL_ID" \
        --username <admin email> \
        --software-token-mfa-settings Enabled=false,PreferredMfa=false

3. **Sign out every existing session**, so no session from before the reset keeps working.

   .. code-block:: shell

      aws cognito-idp admin-user-global-sign-out \
        --user-pool-id "$USER_POOL_ID" \
        --username <admin email>

4. **The administrator signs in with their existing password.** FLIP sends them to the MFA enrolment page to
   register a new authenticator. Their password does not change.

.. warning::

   These commands have the same effect as *Reset MFA* in the Admin area, but they bypass FLIP, so the reset is
   **not recorded in FLIP's logs**. Use them only for an administrator locked out of FLIP; for anyone else, use the
   Admin area.

On a local development stack, sign-in uses Keycloak instead: clear the user's OTP credential in the Keycloak admin
console (``http://localhost:8180/admin``).

.. _deploy-central-hub-migrating:

*************************************************
Migrating from a single-account deployment
*************************************************

Up to release ``v0.13.2`` the hub could also run self-contained, in one AWS account that built its own VPC, internet
gateway, NAT, CloudFront and WAF, and a public FL load balancer. On the Landing Zone Accelerator the FLIP stack is the
same, but the platform team owns the edge and the network, and the hub's workload account has no internet route.

.. figure:: ../assets/deploy/central-hub-self-contained-vs-lza.svg
   :align: center
   :width: 100%
   :alt: Left, a standalone AWS account holding its own CloudFront and WAF, a public FL NLB, and a VPC with an
         internet gateway and NAT around the FLIP hub, FL server, RDS, S3 and VPC endpoints. Right, on the Landing
         Zone Accelerator: a networking account owned by the platform team with CloudFront and WAF, an edge NLB,
         a Network Firewall and a Transit Gateway, and a workload account with no internet gateway or NAT holding
         the FLIP hub, FL server, ECR pull-through cache, isolated RDS, S3 with KMS and Session Manager access.

   Before, one account owned its own edge and outbound route. After, the platform team owns and inspects the edge,
   and the hub account has no internet route.

There is no in-place migration. The Terraform no longer describes the single-account network, so a plan against an
old state would destroy it. Move the hub instead:

1. **Archive the old hub's files.** Move the old hub env file and every kit file for it out of the checkout. Do not
   rename them in place: the old staging names (``.env.stag``, ``trust/.env.<CODE>.stag``) are already the new ones,
   and ``make`` prompts you to rename the old production names. Either way, the retired hub's AES key and URLs would
   end up in the new hub's files.
2. **Stand up the new hub** in an LZA workload account, with a fresh ``.env.prod`` or ``.env.stag``. Agree the
   network, the edge and the hub's public URL and domain with the platform team first: see
   :ref:`deploy-central-hub-aws-lza-account`.
3. **Decide what to keep.** :ref:`admin-backup-and-restore` lists what the hub holds; FLIP has no tool that copies it
   to another account. Unrestored, the new hub starts with no projects, models or audit records. Its Cognito pool is
   new either way, so invite every user again and re-grant their roles.
4. **Re-onboard each trust** against the new hub from Step 1 of :ref:`onboarding-a-trust`. The hub URL, AES key and
   FL kit all change. On a trust host that is already running, install the new kit and FL kit and upgrade the trust;
   do not use the first-install commands, which reset XNAT.
5. **Destroy the old account's stack** once no trust points at it, from a checkout of a release that still has that mode
   (``v0.13.2`` or earlier) with its ``PROD=`` setting and the old account's AWS profile. ``make destroy`` keeps
   the Cognito pool, the ``FLIP_API`` secret and the S3 buckets: delete them by hand, or close the account.
