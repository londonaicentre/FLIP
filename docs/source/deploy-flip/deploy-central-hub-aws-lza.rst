.. _deploy-central-hub-aws-lza:

####################################
Deploy the Central Hub on AWS (LZA)
####################################

The Central Hub deploys onto an AWS estate governed by the
`Landing Zone Accelerator <https://aws.amazon.com/solutions/implementations/landing-zone-accelerator-on-aws/>`_
(LZA). A platform team owns the network, the guardrails and a shared edge, and FLIP's workload account is not
allowed to create network resources. This is the only deployment shape FLIP's AWS Terraform supports.

This page explains **the architecture, what the estate must provide, and how to bring a workload account up**.

.. seealso::

   :ref:`deploy-central-hub` — prerequisites, IAM permissions, registering trusts, deploys and rollback, schema
   changes and email setup.

.. contents:: On this page
   :local:
   :depth: 2

************
Architecture
************

.. figure:: ../assets/deploy/central-hub-lza-overview.svg
   :align: center
   :width: 100%
   :alt: Three zones. A Trust site makes outbound connections only: its Trust API polls over HTTPS and its FL
         client connects over TLS. In the networking account, CloudFront with WAF and an edge NLB
         feed a Network Firewall and a Transit Gateway. In the workload account, with no internet gateway or NAT,
         the FLIP hub and FL server run on ECS Fargate next to Cognito, RDS PostgreSQL, S3 with KMS and an ECR
         pull-through cache.

   At a glance: three zones and two paths. Every request enters through the platform team's networking account,
   and the workload account has no internet route of its own. The generated diagrams below show every resource.

The diagrams below are drawn from FLIP's Terraform, except the networking account's edge and the Transit Gateway, which
belong to the platform team. The security controls are on :ref:`security`.

.. figure:: ../assets/generated/central-hub-aws-lza-network.png
   :align: center
   :alt: Users and Trust nodes outside AWS; in the networking account an edge CloudFront with WAF, a web
         relay NLB, an internet-facing edge NLB, and a Network Firewall in front of a Transit Gateway; in
         the workload account the accelerator-provisioned VPC with app subnets holding one internal NLB,
         four Fargate services, Cloud Map and an SSM bastion, a private hosted
         zone, the UI bucket, the SSM handoff parameters and an ECR pull-through cache reaching GHCR.

   Request and FL paths on an LZA estate.

**The front door is in the estate's networking account**, run by the platform team:

Web and API traffic (browsers and each Trust's ``trust-api``)
   HTTPS through a **CloudFront** distribution with a WAF. It serves the UI from FLIP's bucket and forwards
   ``/api/*`` through a relay load balancer in the networking account.

FL traffic (each Trust's FL client)
   An internet-facing **edge NLB**, on TCP ports **443 and 8002 for production** and **8003 for staging** (they
   share one listener set).

A Trust on a site-to-site VPN (set up on request)
   Sends both its ``trust-api`` polling and its FL connection through the tunnel, which ends in the networking
   account. The tunnel's edge passes TCP through to the same two listeners, so this Trust's API calls do not pass
   CloudFront or the WAF; the hub's own authentication still applies. Browsers stay on the CloudFront path.
   :ref:`site-to-site-vpn` covers the Trust's side.

Every path then crosses the estate's **Transit Gateway** and central **Network Firewall** into the workload account.

**One internal NLB receives both.** The workload VPC has no internet gateway or NAT, so nothing in it can be
public. A single internal network load balancer, with a fixed IP address in each subnet (the subnet's ``.251``
address), forwards
``:443`` to ``flip-api`` and passes ``:8002`` (TLS) through untouched to the FL server. Because the
addresses never change, the edge registers them once. A private hosted zone resolves the FL server's name to the
same addresses inside the VPC.

**No internet egress.** Container images come from an in-account **ECR pull-through cache** that mirrors GHCR and ECR
Public, reached over the estate's central ECR endpoints. The platform team's interface endpoints serve Secrets Manager,
Cognito, SES, SSM and CloudWatch Logs, and on a Flower hub ECS. Operators still connect through Session Manager to the
bastion; port 22 is never open.

.. figure:: ../assets/generated/central-hub-aws-lza-data.png
   :align: center
   :alt: The four Fargate services with EFS and RDS Proxy in the app subnets and RDS PostgreSQL in the
         isolated data subnets of the accelerator-provisioned VPC; central interface endpoints in the
         networking account; six S3 buckets; and Cognito, KMS, CloudWatch Logs, SES, Parameter Store,
         Secrets Manager and an ACM certificate as regional services.

   Data and platform services on an LZA estate.

**Compute is ECS Fargate in the app subnets.** ``flip-api``, ``fl-api-net-1`` and ``fl-server-net-1``, and on a
Flower hub ``fl-serverapp-net-1``, run as Fargate tasks with no public IPs, discovered by name through a Cloud Map
private DNS namespace (``flip.local``).

**State lives in managed services.** ``flip-api`` logs in to PostgreSQL with a short-lived IAM token minted per
connection, as its own database role: the application holds no database password, does not run as the master user, and
rotating the master secret is not an outage. The database sits in the accelerator's isolated **data subnets**, which
have only local routes. The FL tasks share **EFS** access points for their workspaces, certificates and job directories;
the provisioning task copies each net's participant kits there from the kits bucket. The **S3** buckets separate the
model-file staging and scanned prefixes, FL results, bundled apps and participant kits, all encrypted with the hub's KMS
key. **Cognito** is the user pool (with TOTP MFA); **Secrets Manager** holds the ``FLIP_API`` secret (AES key and FL API
key); **Parameter Store** passes the internal load balancer's addresses and ports to the edge, and briefly holds each
new trust's kit while it is registered; **SES** sends the application's own emails. The interface endpoints are the
estate's central ones, not resources in FLIP's account.

*****************************
What the root does not create
*****************************

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - FLIP's Terraform…
     - Resources
   * - **Does not create**
     - - The VPC, subnets, internet gateway, NAT gateways and DHCP options.
       - VPC endpoints (interface endpoints are central; S3 and DynamoDB gateway endpoints come from the platform).
       - CloudFront, its WAF and the public FL NLB. The estate's edge replaces them.
       - The security-group drift monitor. The organisation baseline covers it.
   * - **Discovers**
     - The accelerator-provisioned VPC and every ``app`` and ``data`` subnet, by Name tag (``LZA_VPC_NAME``).
       Subnets the platform team adds later appear on the next plan.
   * - **Creates**
     - ECS Fargate, RDS and RDS Proxy, EFS, Cloud Map, Cognito, S3 with the hub's KMS key, Secrets Manager,
       Parameter Store and SES.

Fronting ``flip-api`` with an NLB rather than an ALB has two consequences:

- **No path filtering at the load balancer.** It does not restrict traffic to ``/api`` or answer a default 404.
  CloudFront and the WAF are the only layer-7 gate, so the workload load balancer must stay reachable only from
  the edge.
- **Idle connections time out after 350 seconds**, not 60.

***********************************
What the platform team must provide
***********************************

*Who: the platform team operating the estate.*

.. important::

   Each FLIP environment needs its **own workload account**. Resource names and handoff parameters are fixed per
   account, so two environments cannot share one.

Before the first ``plan``, provide:

- **Network:** a VPC with ``app`` and ``data`` subnets across two availability zones, a Transit Gateway attachment
  spanning both, and a route from the app subnets to the Transit Gateway.
- **Endpoints**, reachable from the app subnets: central interface endpoints for ``ecr.api`` and ``ecr.dkr``,
  Secrets Manager, Cognito, SES, SSM and CloudWatch Logs; plus S3 and DynamoDB gateway endpoints. A Flower hub
  also needs the ``ecs`` endpoint: its FL API replaces the ServerApp's task around each run.
- **Edge**, in the networking account: the CloudFront distribution with its relay, the edge NLB with a listener
  port for this environment, and firewall rules admitting the edge's address ranges to the workload load
  balancer's web and FL ports. :ref:`deploy-central-hub-aws-lza-edge` says what each path must do.
- **ECR pull-through cache rules:** ``ghcr/`` (backed by a read-only GHCR token in Secrets Manager) and
  ``ecr-public/``, created in the workload account. See :ref:`deploy-central-hub-aws-lza-account`.
- **Terraform CI bootstrap:** the state bucket, the GitHub OIDC provider and the CI plan, apply and UI-publish roles
  (the last one only when the module is given ``ui_bucket_name``), applied from FLIP's ``terraform_ci_bootstrap`` module
  pinned to a FLIP commit. FLIP's roles carry the accelerator's own permissions boundary,
  ``AICentre-WorkloadRoleBoundary``, which an SCP requires and the Makefile selects by default. The module configures
  the bucket (versioned, public access blocked, TLS only, encrypted).
- **Operator access:** an Identity Center permission set, with a matching ``prod`` or ``stag`` profile in
  the operator's ``~/.aws/config``.

This platform layer (Transit Gateway, central firewall, endpoints, NAT and edge) is a shared cost billed to the
platform team's accounts, not the workload account. :ref:`deploy-central-hub-costs` gives its rough size.

.. _deploy-central-hub-aws-lza-edge:

What the edge must provide
==========================

The web app comes from the hub's UI bucket. The API and FL paths reach the internal NLB at the fixed addresses in
the handoff parameters (``/flip/networking/fl_nlb_private_ips``), never through a DNS name. How the edge meets
these requirements is the platform team's choice.

.. list-table::
   :header-rows: 1
   :widths: 14 50 36

   * - Path
     - Must
     - Must not
   * - **Web app**
     - Serve the UI bucket through origin access control, on the hub's domain (``HUB_DOMAIN``). Answer a deep
       link, any path that is not a file, with ``/index.html``: the UI routes in the browser.
     - Turn error responses into ``index.html`` across the whole distribution. ``/api/*`` would inherit it and
       return 200 for its errors.
   * - **API** (``/api/*``)
     - Forward every method, query string and header (except ``X-Job-Credential``, below), uncached, over TLS
       1.2 or 1.3 to the web port (``/flip/networking/web_port``), with the hub's domain as the server name: the web
       listener's certificate is issued for that name. Any rate limit must allow each node's polling: by default
       ``trust-api`` sends a heartbeat and a task poll every 5 seconds, about 24 requests a minute, plus its task
       results, and a site's nodes may share one address.
     - Cache responses.
   * - **FL**
     - Pass TCP through to the FL port (``/flip/networking/fl_port``). Where the sites' addresses are known,
       admit only them. For the hub's admins to
       :ref:`admit a site themselves <deploy-central-hub-admit-trust-address>`, admit the entries of a prefix
       list in the networking account, with a role there that the hub's admins can assume and that edits only
       that list. Put both ARNs in the workload account's ``/flip/networking/fl_trust_list`` parameter, as JSON
       with the keys ``prefix_list_arn`` and ``role_arn``.
     - Terminate or inspect TLS, at the edge or at a central firewall, or put an application load balancer or a
       CDN on the path. Each node checks the FL server's certificate against its kit, and NVFLARE nodes also
       present their own.
   * - **Site-to-site VPN** (on request)
     - End the tunnel in the networking account and pass TCP through from it to both the web port and the FL
       port: a Trust on the VPN sends its API polling and its FL connection through it. Admit only the tunnel's
       address range, because nothing on this route filters paths before ``flip-api``. The range the tunnel's
       traffic reaches the internal NLB from goes in ``networking_ingress_cidrs``, which admits both ports.
     - Terminate or inspect TLS on either port. The Trust checks the hub's certificate and the FL server's against
       their usual names, as on the public paths.

We also recommend:

- **A WAF on the distribution**, with managed rule sets and a per-IP rate limit above the nodes' polling. The NLB
  filters no paths, so CloudFront and the WAF are the only layer-7 gate.
- **Dropping the** ``X-Job-Credential`` **header on** ``/api/*``. The FL server authenticates its callbacks to
  ``flip-api`` with it, and those calls stay inside the workload account (``FLIP_API_INTERNAL_URL``), so a request
  that brings it through the edge did not come from the FL server.

.. _deploy-central-hub-aws-lza-account:

****************************
Preparing a workload account
****************************

*Who: whoever administers the workload account, before its first* ``plan``.

1. **Create the GHCR credential secret first.** The account has no internet egress, so images come from in-account
   ECR mirrors. The ``ghcr/`` mirror authenticates to GHCR with a read-only GitHub token kept in the
   ``ecr-pullthroughcache/ghcr`` secret. Never echo the token; write it through a private temporary file. To copy
   the token from another account you administer:

   .. code-block:: shell

      TMP=$(mktemp) && chmod 600 "$TMP"
      aws secretsmanager get-secret-value --profile <source-profile> \
        --secret-id ecr-pullthroughcache/ghcr --query SecretString --output text > "$TMP"
      aws secretsmanager create-secret --profile <target-profile> \
        --name ecr-pullthroughcache/ghcr --secret-string "file://$TMP" --query ARN --output text
      shred -u "$TMP"

   Or mint a fresh read-only token for each account, for tighter isolation.

   .. important::

      Create this secret **before the first** ``plan``. On an account that has never held a secret, the plan
      computes cleanly and then fails with ``reading KMS Alias (alias/aws/secretsmanager): empty result``. AWS
      creates that key the first time the account uses Secrets Manager, so creating any secret fixes it.

2. **Create the two pull-through cache rules**, using the secret's ARN from step 1:

   .. code-block:: shell

      aws ecr create-pull-through-cache-rule --profile <target-profile> \
        --ecr-repository-prefix ghcr --upstream-registry-url ghcr.io --credential-arn <secret-arn>
      aws ecr create-pull-through-cache-rule --profile <target-profile> \
        --ecr-repository-prefix ecr-public --upstream-registry-url public.ecr.aws

   Nothing is pre-populated: the first pull of each image fetches it from upstream. Cached mutable tags can be up
   to about 24 hours stale, which is one reason deploys pin immutable ``sha-`` tags. The root gives the cached
   repositories a lifecycle policy: existing ones directly, new ones through repository creation templates.

3. **Add the operator profile.** Run ``aws configure sso`` against the account's Identity Center permission set and
   rename the profile ``prod`` or ``stag`` (override with ``PROD_AWS_PROFILE`` / ``STAG_AWS_PROFILE``).

The Terraform state bucket comes from the platform's CI bootstrap; there is nothing to create for it here.

The environment file
====================

Create ``.env.prod`` (or ``.env.stag``) from the shipped example env file, then set these estate-specific values:

.. code-block:: shell

   # Terraform backend and region
   FLIP_TFSTATE_BUCKET_NAME=<state bucket from the CI bootstrap>
   AWS_REGION=eu-west-2

   # Images come from the ghcr/ pull-through cache, never ghcr.io directly
   DOCKER_REGISTRY=<account-id>.dkr.ecr.<region>.amazonaws.com/ghcr/londonaicentre/
   EFS_PROVISION_IMAGE=<account-id>.dkr.ecr.<region>.amazonaws.com/ecr-public/aws-cli/aws-cli:<version>

   # Bucket names are global: give this account its own names
   FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME=<name>
   FLIP_FL_RESULTS_BUCKET_NAME=<name>
   FLIP_APP_BUNDLES_BUCKET_NAME=<name>
   AICENTRE_BUCKET_NAME=<name>
   FLIP_UI_BUCKET_NAME=<name>
   ACCESS_LOGS_BUCKET_NAME=<name>

   # DNS: false until the account has a hosted zone (see below)
   MANAGE_DNS=false
   HUB_DOMAIN=<ui name>
   NLB_SUBDOMAIN=<fl name>

   # From the networking account, passed straight to Terraform
   export TF_VAR_networking_ingress_cidrs=["<ingress-vpc-cidr>"]
   # Empty on the first apply; filled in once the edge exists (see the edge handoff)
   export TF_VAR_lza_web_edge_domain=
   export TF_VAR_lza_web_edge_distribution_arn=

   # Optional: the public demo's own bucket and host. Its distribution ARN stays empty
   # until the platform team creates the demo's distribution (see the edge handoff)
   FLIP_DEMO_BUCKET_NAME=<demo bucket name>
   DEMO_SITE_URL=https://<demo host>
   export TF_VAR_lza_web_demo_distribution_arn=

   # Optional on HUB=prod, required on HUB=stag
   LZA_VPC_NAME=<Name tag of the accelerator VPC>

   # The first admin and researcher, created in the Cognito pool with ADMIN_USER_PASSWORD
   COGNITO_ADMIN_EMAIL=<address>
   COGNITO_RESEARCHER_EMAIL=<address>

   # The hub's public API, and the sender of its emails: a mailbox somebody reads
   CENTRAL_HUB_API_URL=https://<HUB_DOMAIN>/api
   SES_VERIFIED_EMAIL=<address>

   # The date of the FL network's kits (see below). On a Flower hub, FLOWER_KIT_DATE
   FLARE_KIT_DATE=<YYYYMMDD>

   # The images the first apply starts with: stag or prod, as the hub
   DOCKER_TAG=<stag or prod>
   DOCKER_FL_TAG=<stag or prod>

   # Keep both lines, empty: "make update-env" fills them in after the first apply
   AWS_COGNITO_USER_POOL_ID=
   AWS_COGNITO_APP_CLIENT_ID=

Delete the line ``NODE_ENV=development``: it is for the local stack only.

- ``HUB_DOMAIN`` and ``NLB_SUBDOMAIN`` keep their final values even while ``MANAGE_DNS=false``; they are also
  used to name resources. ``HUB_DOMAIN`` was ``ALB_SUBDOMAIN`` before v0.18: a Terraform goal stops until an env
  file that still uses the old name is renamed, and the GitHub environment needs a ``HUB_DOMAIN`` variable.
- **Production:** the edge serves production FL traffic on 8002, and on 443 for trusts whose perimeter firewall
  resets TLS on other ports. Both listeners admit only the addresses in
  :ref:`the hub's trust list <deploy-central-hub-admit-trust-address>`. While ``FL_EDGE_PORT``
  is unset, production kits dial 8002, and a trust that needs 443 sets ``FL_EDGE_PORT_OVERRIDE=443`` in its kit
  file. Setting ``FL_EDGE_PORT=443`` in ``.env.prod`` and on the production GitHub environment makes 443 every
  kit's port. Do that only once every production trust either can reach 443 from its network or pins
  ``FL_EDGE_PORT_OVERRIDE=8002`` (a trust on a site-to-site VPN, :ref:`site-to-site-vpn`, or one whose firewall
  opens only 8002): a trust with neither loses its FL connection.
- **Staging only:** the edge serves staging FL traffic on port 8003, while the staging FL server still listens on
  8002. Keep ``FL_SERVER_PORT=8002`` and set ``FL_EDGE_PORT=8003`` in ``.env.stag``; ``sync-trust-kit`` copies
  it into each kit and refuses to run on ``HUB=stag`` without it. Set the same value as the ``FL_EDGE_PORT``
  variable on the staging GitHub environment: the hub puts it in the kits downloaded from the FLIP UI, and without it
  they carry ``FL_SERVER_PORT``. FLARE kits take the port from the staging
  provisioning file instead (``connect_to`` in ``fl-services/nvflare/provision/net-1_project_stag.yml``).
- ``COGNITO_ADMIN_EMAIL`` and ``COGNITO_RESEARCHER_EMAIL`` name the first two users, which Terraform creates. Both are
  **required** by ``make plan`` and ``make apply``; ``COGNITO_RESEARCHER_EMAIL=none`` creates no researcher. Set them
  before the first apply, because the users cannot easily be changed afterwards. On an existing hub they must be the
  addresses it already holds. The CI apply reads them from the GitHub environment's variables of the same names.
- Mint the secrets (``AES_KEY_BASE64``, ``FL_API_KEY``, ``ADMIN_USER_PASSWORD``) for the account. Do not
  reuse another account's Secrets Manager secret.

First bring-up without a hosted zone
====================================

With ``MANAGE_DNS=false``, Terraform skips the hosted-zone lookup, the DNS-validated certificate and its validation
records, so the stack applies in an account with no zone. If the zone later moves into the account, set
``MANAGE_DNS=true`` and apply again.

The internal load balancer's web listener terminates TLS either way. With ``MANAGE_DNS=true`` it uses this stack's
own certificate. Otherwise the platform team issues one for ``HUB_DOMAIN`` into the account, validated in the zone
they keep, and Terraform finds it by name, so it must be issued **before the first apply**: the plan fails without
it. The relay passes TLS through, so the edge's origin in the networking account must be HTTPS-only.

The edge checks that certificate against the host it forwards, so the API answers on ``HUB_DOMAIN`` only, never
on the distribution's default ``*.cloudfront.net`` domain. Attach the real domain (below) before building the UI or
giving trusts a URL: ``CENTRAL_HUB_API_URL`` is ``https://<HUB_DOMAIN>/api``.

Attaching the real domain
-------------------------

*Who: platform team, in the networking account.* CloudFront is never addressed by IP, so the domain is wired up in
DNS:

1. Create a public Route 53 hosted zone for the FLIP subdomain in the networking account.
2. Issue a DNS-validated ACM certificate for the names **in us-east-1** (a CloudFront requirement) and attach it to
   the edge distribution as its alternate domain names.
3. Add an alias record from the UI name to the distribution (an alias, never an IP address), and the same for the FL
   name to the edge NLB.
4. Delegate the subdomain from the parent domain to the zone's name servers.

**********************
Two-phase edge handoff
**********************

The edge is built from the workload stack's outputs, so the two are always applied in this order:

1. **Issue the web listener's certificate** (only with ``MANAGE_DNS=false``). *Who: platform team.*

   A certificate for ``HUB_DOMAIN`` in the workload account, validated in the zone they keep. The workload plan
   fails until it is issued. With ``MANAGE_DNS=true`` the stack issues its own certificate; skip this step.

2. **Apply the workload stack.** *Who: FLIP admin (or CI).*

   The first ``apply`` publishes the handoff parameters under ``/flip/networking/*``: the internal NLB's fixed IP
   addresses, the web and FL ports, and its DNS name. Leave ``TF_VAR_lza_web_edge_domain`` and
   ``TF_VAR_lza_web_edge_distribution_arn`` empty. Until they are set, the UI bucket grants no one access and the UI
   origin is a placeholder.

3. **Apply the edge.** *Who: platform team.*

   The edge stack in the networking account reads the handoff parameters.

4. **Point the workload stack at the edge.** *Who: FLIP admin (or CI).*

   Set ``TF_VAR_lza_web_edge_domain`` to ``HUB_DOMAIN``, the name the API answers on, and
   ``TF_VAR_lza_web_edge_distribution_arn`` to the edge distribution's ARN, then apply again. This grants the edge
   read access to the UI bucket and points bucket CORS and the Cognito callback URLs at the edge. Where the estate
   serves the public demo, set ``TF_VAR_lza_web_demo_distribution_arn`` to the demo's distribution in the same
   apply: it grants that distribution read access to the demo bucket.

For later changes to the workload load balancer, the order depends on the change. To **add** an address, subnet or port,
apply the workload stack first, then the edge. To **remove or replace** one, move the edge off the old value first, then
apply the workload stack.

.. _deploy-central-hub-fl-kits:

*************************
The FL network's kits
*************************

*Who: FLIP admin, once, during the first apply.*

Every FL server and client proves who it is with a certificate or key from its own **FL kit**. You make the whole
network's kits together, on your workstation, with spare ones for trusts that join later. The first ``make apply``
creates the kits bucket and then stops with ``no FLARE kit at …`` (``no Flower kit at …`` on a Flower hub), because the
bucket is still empty. That is expected. Make the kits, upload them and apply again, from the repository root:

**NVIDIA FLARE.** First replace the AI Centre's FL server name with your ``NLB_SUBDOMAIN``, everywhere in
``fl-services/nvflare/provision/net-1_project_<hub>.yml``. Then:

.. code-block:: shell

   make -C fl-services/nvflare provision-<hub>
   make -C fl-services/nvflare upload-kits-to-s3 HUB=<hub>               # shows what it would upload
   make -C fl-services/nvflare upload-kits-to-s3 HUB=<hub> DRY_RUN=0

**Flower.** The server's certificate must name your ``NLB_SUBDOMAIN``:

.. code-block:: shell

   FLOWER_EXTRA_SERVER_SANS="fl-server-net-1.flip.local,<NLB_SUBDOMAIN>" \
     make -C fl-services/flower provision NUM_SUPERNODES=<number of trusts, with spares>
   make -C fl-services/flower upload-creds-to-s3 HUB=<hub>               # shows what it would upload
   make -C fl-services/flower upload-creds-to-s3 HUB=<hub> DRY_RUN=0

Keep the folder the kits were made in, somewhere safe and backed up: it holds the network's certificate authority (CA).
More in :gh:`fl-services/nvflare/README.md` and :gh:`fl-services/flower/README.md`.

*********
Deploying
*********

**CI applies this estate** from the AI Centre's own repository, authenticated by GitHub OIDC with no long-lived AWS
keys. In your fork these workflows skip until you set the repository variable ``TF_CI_ON_FORK`` to ``true``:

- every pull request into ``main`` or ``develop`` that touches ``deploy/aws/**`` plans LZA staging;
- a push to ``develop`` applies LZA staging;
- a merge to ``main`` applies **LZA production**;
- a nightly plan reports drift.

To fill in a GitHub environment, or point it at another account, use the script that writes all its values from your env
file. It needs admin rights on the repository. Run it with ``--dry-run`` first, then without:

.. code-block:: shell

   bash deploy/aws/scripts/setup-github-environments.sh --hub <hub> --env-file .env.<hub> --dry-run

See "Repointing CI at the LZA accounts" in :gh:`deploy/aws/README.md`.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Setting
     - ``HUB=prod``
     - ``HUB=stag``
   * - Env file
     - ``.env.prod``
     - ``.env.stag``
   * - Semantics
     - Production (RDS final snapshot on)
     - Staging
   * - Deploys from
     - ``origin/main``
     - ``origin/develop``
   * - Trust kit files
     - ``trust/.env.<CODE>.prod``
     - ``trust/.env.<CODE>.stag``

Break-glass deploy from a laptop
================================

*Who: FLIP admin, only when CI is unavailable, or for the one-off account bootstrap before the first CI plan.*

.. code-block:: shell

   cd deploy/aws
   export AWS_PROFILE=stag   # or: prod
   export HUB=stag           # or: prod

   make init
   make plan
   make apply
   make update-env           # the first time: writes the two Cognito IDs to the env file
   make deploy-centralhub    # the services, then the web application

The Makefile refuses to run when ``AWS_PROFILE`` does not match ``HUB``, and needs that estate's env file locally.

.. warning::

   On an account CI applies, the next pipeline run reverts a laptop ``apply``, and the nightly drift check reports
   it until then. Apply from a laptop only when:

   - **CI is broken.** If the fault is a CI role, fix it in the platform repositories, which own the CI roles;
     an apply from here cannot lock CI out.
   - **The change must not go through CI**, such as a one-off targeted apply during account bring-up.

.. note::

   - ``make full-deploy``, ``make status`` and ``make destroy`` have not been tested on an LZA estate.
   - CI publishes the UI after each successful apply, so ``deploy-ui`` is only needed when that publish fails or
     the UI must be rolled back. It does not invalidate a CloudFront cache, because the edge distribution is in
     another account. Instead ``index.html`` is served uncached and the hashed assets as immutable.

***************
Further reading
***************

- :gh:`deploy/aws/README.md` — maintainer notes: how the stack is built, the Terraform CI pipeline and
  the design rationale.
- :ref:`security` — the "Cloud infrastructure" controls, including the estate-level ones the accelerator adds.
- The AI Centre's estate configuration (``londonaicentre/lza``) and its edge stack
  (``londonaicentre/aicentre-lza-iac``) are private repositories.
