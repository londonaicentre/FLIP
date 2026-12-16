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

.. _deploy-flip-node-aws-ec2:

#############################
Deploy a FLIP node on AWS EC2
#############################

A FLIP node on AWS EC2 runs the trust-side stack (trust-api, imaging-api, data-access-api, FL client,
XNAT, Orthanc) on one EC2 instance, built from code in ``trust/deploy/terraform/aws/ec2`` and
configured by ``trust/deploy/ansible/aws-ec2.yml``. It can go in **any AWS account and VPC**, including
the site's own: it reads nothing from the hub (no remote state, no hub env file, no hub credentials).
Its only links to a hub are its **kit** and its **registration**, as for any trust. The instance has no
public IP and no inbound rule; it is reached through SSM Session Manager only. In one of the hub's
Landing Zone Accelerator accounts, outbound traffic leaves through the estate's central firewall, which
drops anything it has no rule for: the node can run there only once that firewall allows the hosts in
:ref:`deploy-trust-node-network` from the node's address (see :ref:`deploy-flip-node-aws-ec2-hub-account`).

For a node on a Trust's own host see :doc:`deploy-flip-node-on-prem`; on Azure,
:doc:`deploy-flip-node-azure`; as the Helm chart on Amazon EKS, :doc:`deploy-flip-node-aws-eks`.
This node runs Docker Compose, which suits pilots and test trusts. For a production trust we recommend Kubernetes,
so use the EKS page (:ref:`why <onprem-kubernetes-recommended>`).

.. contents:: On this page
   :local:
   :depth: 2

************
Architecture
************

The diagrams are generated from the Terraform in ``trust/deploy/terraform/aws/ec2``, so they match what it deploys.
Dashed boxes are optional: the own-VPC network mode, the SSM endpoints, the stop/start schedule, and the S3 kit
read. The OMOP database in Amazon RDS is the site's own: the node connects to it, and no Terraform here creates it
(:ref:`ec2-omop-rds`).

.. figure:: ../assets/generated/trust-node-aws-ec2-network.png
   :align: center
   :alt: In the site's AWS account, a VPC (the site's, or one this root creates) holds the node subnet with the
         EC2 trust node: a host running Docker, the SSM and CloudWatch agents, trust-api and the FL client, and an
         encrypted gp3 root volume, with no public IP and no inbound rule. Optional SSM interface endpoints sit in
         the subnet; a NAT gateway with an Elastic IP and an internet gateway exist only in the own-VPC mode.
         Regional services: the node IAM role, SSM Session Manager, CloudWatch Logs and an optional EventBridge
         stop/start schedule. The site's Amazon RDS for PostgreSQL in the VPC holds its OMOP, reached over
         TLS on port 5432. An optional kit bucket and KMS key sit in the kit owner's account. Every arrow to
         the Central Hub, GHCR and Hugging Face leaves the node; the operator reaches it through SSM only.

   The node in its network, the AWS services it uses, and its outbound paths.

.. figure:: ../assets/generated/trust-node-aws-ec2-host.png
   :align: center
   :alt: On the node: the trust stack under Docker Compose (trust-api, the FL client, imaging-api,
         data-access-api and Orthanc), XNAT as its own Compose project (xnat-web and its database), and
         the observability stack (Alloy, Loki, Grafana). trust-api polls the hub over HTTPS, the FL client
         connects to the hub's FL endpoint over TLS, and the host pulls images from GHCR and the
         seed data from Hugging Face. data-access-api reads OMOP from the site's Amazon RDS for PostgreSQL:
         the node runs no OMOP database.

   The services on the host, and what each connects out to.

The kit file stays on the operator's machine: ``make deploy`` evaluates the trust compose files there
and drives the node's Docker daemon over an SSH context, so the kit never has to exist on the instance.

********************
Network and security
********************

The root has two network modes:

.. list-table::
   :header-rows: 1
   :widths: 26 34 40

   * - Mode
     - Use it for
     - Outbound traffic
   * - **Existing subnet** (default; ``SUBNET_ID=<subnet-…>``)
     - A site's own account or VPC
     - The site's estate (inspection VPC, firewall or NAT). The root creates no VPC, internet gateway, NAT
       gateway or Elastic IP.
   * - **Own VPC** (no ``SUBNET_ID``)
     - A standalone or test install in an empty account
     - A NAT gateway created with the stack; its Elastic IP is destroyed with it.

The hub identifies a trust by its API key and the credentials in its FL kit, not by its address. Its FL edge
does, however, admit only declared trust addresses: give the FLIP team the address the node's traffic leaves
from before going live, and again whenever it changes (:ref:`deploy-trust-node-network`). In own-VPC mode that is
the NAT gateway's Elastic IP, which a rebuild of the stack replaces. In the hub's own account (below), the estate's
firewall also allows the node by address.

**Does the node expose an IP address?** No. The instance has no public IP and its security group no
inbound rule; even Session Manager is a connection the node's own agent opens. The one public address in
own-VPC mode is the NAT gateway's Elastic IP, which AWS requires for a public NAT gateway: it is the
*source* address of the node's outbound connections, accepts no unsolicited inbound traffic, and is
destroyed with the stack. In existing-subnet mode there is none: the node leaves through the site's own
egress, typically a central firewall or inspection VPC that holds the site's public addresses and
allowlists the destinations below.

**Egress the site must allow**: everything in :ref:`deploy-trust-node-network`, plus the AWS services
below. The node's security group allows only 443, 80, the FL port, the VPC DNS resolver and, inside the VPC
alone, the OMOP database's port; a site firewall narrows that to these names.

.. list-table::
   :header-rows: 1
   :widths: 40 12 48

   * - Destination
     - Port
     - For
   * - ``awscli.amazonaws.com``
     - 443
     - the AWS CLI, installed once at provisioning
   * - AWS: SSM (``ssm``, ``ssmmessages``, ``ec2messages``), CloudWatch, and S3 in the node's region
     - 443
     - access, logs and metrics; the CloudWatch agent package at provisioning; the kit
       when it comes from a bucket

On a subnet with no internet route to SSM, set ``SSM_ENDPOINTS=true`` to create interface endpoints
(~$24/month per AZ). They cover Session Manager only: CloudWatch, S3 and every other destination above still
need the site's own route.

Both rows were measured behind a firewall in November 2026, on a node in the hub's own account (below).

**What the instance role may do**: open Session Manager sessions (no ``ssm:GetParameter``, so it cannot
read parameters in its account), ship logs and metrics to CloudWatch, and, only when ``KIT_BUCKET`` is
given, read **its own slot's** FL kit. IMDS takes v2 tokens with a hop limit of
1, so a container on the host, the FL client among them, cannot reach the role's credentials. Where
the account requires a permissions boundary on new roles, pass it as ``BOUNDARY_ARN``.

.. _deploy-flip-node-aws-ec2-hub-account:

************************
In the hub's own account
************************

A mock trust can run in the hub's own account on the Landing Zone Accelerator estate. That account has
no internet egress: the estate's central firewall drops every connection it has no rule for. The platform
team allows the hosts in :ref:`deploy-trust-node-network` from the node's address, and from nothing else in
the VPC, so the hub keeps no internet access. Agree the address with them before ``plan``. The node's FL
traffic leaves the estate by its egress NAT gateway, so the hub's FL endpoint must also admit that
gateway's address, which is not the node's. Otherwise the node differs from one in its own account in
four ways:

- **An existing subnet and a fixed address.** The estate denies ``ec2:CreateVpc``, so ``SUBNET_ID`` is one
  of the hub VPC's ``app`` subnets, and ``PRIVATE_IP`` is the address the firewall allows. Pick a high
  host in that subnet's range: AWS reserves the first four and the last, the hub's FL load balancer
  holds host 251 and its test harness host 250, and the hub's tasks take free addresses as they start.
  Changing ``PRIVATE_IP`` later replaces the node, and its data with it.
- **A permissions boundary.** Pass the estate's as ``BOUNDARY_ARN``; the hub's own roles carry it too.
- **No** ``SSM_ENDPOINTS``. The estate's central endpoints already serve SSM and CloudWatch, and the
  VPC's gateway endpoint serves S3.
- **The kit from the hub's bucket.** ``KIT_BUCKET`` and ``KIT_KMS_KEY_ARN`` are the hub's kit bucket and its key. The
  node reads its slot's kit itself, so ``stage-kit`` needs no ``KIT_SRC``. Both are given once, to the first ``plan``:
  later plans and the steps that configure the host read them back from the node's Terraform state (the
  ``kit_bucket_name`` and ``kit_kms_key_arn`` outputs), and take the kit date from the kit file (``FLARE_KIT_DATE`` or
  ``FLOWER_KIT_DATE``, by its FL backend). ``KIT_BUCKET=``, ``KIT_KMS_KEY_ARN=`` or ``FL_KIT_DATE=`` on the command line
  still overrides each; a typed ``KIT_BUCKET`` reads neither from the state, so pass the key with it. An empty
  ``KIT_BUCKET=`` to ``plan`` is how the node's kit read is removed. The state also records the node's name: with more
  than one node in a checkout, a step run for one node while the root is initialised for another stops and names the
  ``make init`` to run. A node applied before the state recorded these stops ``plan`` and those steps until
  ``KIT_BUCKET`` is typed once, to a ``plan`` that is then applied.

The steps are those in *Build the node and join* below, with these flags:

.. code-block:: bash

   make plan      KIT=$KIT HUB=stag SUBNET_ID=<hub app subnet> PRIVATE_IP=<allowed address> \
     BOUNDARY_ARN=<estate boundary ARN> KIT_BUCKET=<hub kit bucket> KIT_KMS_KEY_ARN=<bucket key ARN>
   make provision KIT=$KIT HUB=stag
   make stage-kit KIT=$KIT HUB=stag
   make deploy    KIT=$KIT HUB=stag

****
Cost
****

eu-west-2 on-demand list prices, 730 hours a month, approximate:

.. list-table::
   :header-rows: 1
   :widths: 60 40

   * - Item
     - per month
   * - ``t3.xlarge`` (the default ``INSTANCE_TYPE``)
     - ~$138
   * - ``t3.large`` / ``t3.medium``, for a mock trust whose workload fits
     - ~$69 / ~$34
   * - gp3 root volume, 100 GB
     - ~$9
   * - NAT gateway and its IP, own-VPC mode only
     - ~$40 + $0.05/GB
   * - A test trust's OMOP in Amazon RDS (``db.t4g.micro``, 20 GB)
     - ~$16
   * - SSM interface endpoints, only with ``SSM_ENDPOINTS=true``
     - ~$24 per AZ

A node on an existing subnet costs about $147 a month, one in its own VPC about $187. The instance
dominates. For mock and test trusts only, ``SCHEDULE=true`` stops the node outside working hours
(by default 08:00–18:00 Europe/London, weekdays): the hub shows the trust offline outside the window,
and no FL job may be scheduled then.

*************
Prerequisites
*************

- The trust registered on the hub, and its kit file ``trust/.env.<CODE>.<env>`` from the hub admin
  (:doc:`onboarding-a-trust`). The node's slot and FL port come from it.
- AWS credentials for the node's account (``AWS_PROFILE``), an S3 bucket for the node's Terraform state,
  Terraform >= 1.13, the AWS CLI with the Session Manager plugin, ``uv`` and Docker.
- An SSH key pair, ``~/.ssh/host-aws`` by default (``SSH_KEY`` / ``PUBLIC_KEY_FILE``). It is used only
  through SSM.

*************************
Build the node and join
*************************

.. code-block:: bash

   cd trust/deploy/terraform/aws/ec2
   KIT=<CODE>; HUB=<stag|prod>

   make init      KIT=$KIT HUB=$HUB STATE_BUCKET=<your state bucket>
   make plan      KIT=$KIT HUB=$HUB SUBNET_ID=<subnet-…>   # leave SUBNET_ID out for its own VPC
   make apply     KIT=$KIT HUB=$HUB                        # shows the plan and the account, asks for yes
   make ssh-config KIT=$KIT HUB=$HUB                       # ~/.ssh/config entry, Host flip-<env>-<code>
   make provision KIT=$KIT HUB=$HUB                        # aws-ec2.yml: packages, Docker, dirs, agent
   make stage-kit KIT=$KIT HUB=$HUB KIT_SRC=<slot kit dir> # copy the FL kit from the hub admin onto the node
   make deploy    KIT=$KIT HUB=$HUB                        # networks, seed Orthanc with the stack down, start

``deploy`` needs the trust's OMOP database, named in the kit as ``OMOP_EXTERNAL_HOST``: the node runs none, and a kit
without the line is refused. A test trust sets one up first (:ref:`ec2-omop-rds`).

With a kit downloaded from the FLIP UI (:ref:`onboarding-kit-from-ui`) there is no kit file or kit folder to be sent:
``make install-kit FILE=<downloaded file> KIT=$KIT HUB=$HUB`` creates the kit file before ``plan``, with the stores left
at the paths this node prepares, and ``make stage-kit FILE=<downloaded file> KIT=$KIT HUB=$HUB`` replaces the
``stage-kit`` line above. Both ask for the file's passphrase, and the decrypted FL files exist only for the length of
``stage-kit``. For a later update kit, run both again and then ``make upgrade``.

Otherwise the FL kit arrives out of band with the kit file. ``KIT_SRC`` is the slot's own kit, as the Kubernetes
chart takes it: ``local/``, ``startup/`` and ``transfer/`` for FLARE, ``certificates/`` and ``keys/`` for
Flower. ``stage-kit`` refuses a FLARE kit that names another slot.

To check the node has joined:

1. On the hub's *Trusts* page, the trust shows as online.
2. On the node, the trust-api health check reports ``hub_key_match: true``. Open a shell with ``make shell``, then
   run ``curl -s localhost:<TRUST_API_PORT>/health`` in it.

Before ``deploy``:

- **Host paths in the kit must be the ones this install fills.** A kit made by v0.18.0 or earlier carries relative
  ones (``ORTHANC_STORAGE_DIR=./orthanc/…``, ``BASE_IMAGES_DOWNLOAD_DIR``, ``XNAT_DATA_DIR``); over the ssh docker
  context they would resolve to your checkout, so ``deploy`` and ``upgrade`` refuse them. Comment them out: each
  defaults under ``/opt/flip``. ``FL_KIT_DIR`` has no default and must be set, to an absolute path: ``provision`` and
  ``stage-kit`` put the FL kit there. On a first install the play and the seed prepare and fill fixed directories
  whatever the kit says, so ``deploy`` refuses a kit that names another place for one of them (the stack would start on
  directories nothing filled): ``BASE_IMAGES_DOWNLOAD_DIR`` (``/opt/flip/data/trust-<slot>``) and, unless the kit sets
  ``TRUST_DATA_SEED=false``, ``ORTHANC_STORAGE_DIR`` (``/opt/flip/orthanc/orthanc-storage``). ``XNAT_DATA_DIR`` and
  ``COHORT_SNAPSHOT_STORAGE_DIR`` take any absolute path. ``upgrade`` fills nothing, so a live node keeps whatever
  absolute paths its kit names.
- **A trust on slot 3 or above** shares a partition of the mock dataset, which has two: the seed takes the slot wrapped
  round them (slot 3 gets partition 1, slot 4 partition 2). ``SOURCE_TRUST=1`` (or 2) picks one, on the ``make`` command
  line or as a line in the kit file, which ``seed``, ``deploy`` and ``prepare-omop`` read when the command line names
  none. Put it in the kit: OMOP and the PACS are seeded apart, and must get the same partition.
- **A trust with its own data** sets ``TRUST_DATA_SEED=false`` in the kit: ``deploy`` and ``seed`` then load
  none of the sample data into its Orthanc, and ``prepare-omop`` is refused. Any other
  value than ``true`` or ``false`` stops them before the stack is touched.
- **Credentials from** ``aws login`` are not read by Terraform. A ``credential_process`` profile hands
  them over and refreshes them itself, as on the :doc:`EKS page <deploy-flip-node-aws-eks>`:
  ``credential_process = aws configure export-credentials --profile <your aws login profile> --format process``.
- **An AWS Free plan account** launches only Free-Tier-eligible instance types: ``t3.xlarge`` fails at
  ``apply``, after the network is created. ``INSTANCE_TYPE=m7i-flex.large`` (2 vCPU, 8 GiB) runs the x-ray
  tutorial end to end (checked on 21 Oct 2026, cohort to results, no memory pressure).

.. _ec2-omop-rds:

******************
OMOP in Amazon RDS
******************

The node runs no OMOP database. It connects to the one the site already has, in Amazon RDS for PostgreSQL or any
PostgreSQL the VPC reaches: :ref:`omop-managed-postgres` has the kit lines and the read-only login. The node's security
group opens the database's port (``OMOP_EXTERNAL_PORT``, 5432 unless the kit says otherwise) inside the VPC only, so the
database's own security group is what to change: admit the node's address (``terraform output -raw private_ip``).

Setting up a test database
==========================

A test trust has no OMOP of its own, so create one after ``apply`` and fill it after ``provision``
(:ref:`omop-test-database`).

RDS wants subnets in two availability zones, and the VPC this root creates has one. In that VPC, first add a second
private subnet, which needs no route out. A site's own VPC usually has one already:

.. code-block:: bash

   SUBNET=$(terraform output -raw subnet_id)
   VPC=$(aws ec2 describe-subnets --subnet-ids $SUBNET --query 'Subnets[0].VpcId' --output text)
   SECOND=$(aws ec2 create-subnet --vpc-id $VPC --cidr-block 10.60.2.0/24 --availability-zone <another zone> \
     --query Subnet.SubnetId --output text)

Then create the database, reachable from the node alone:

.. code-block:: bash

   aws rds create-db-subnet-group --db-subnet-group-name <name> --db-subnet-group-description "FLIP OMOP" \
     --subnet-ids $SUBNET $SECOND
   DB_SG=$(aws ec2 create-security-group --vpc-id $VPC --group-name <name> --description "FLIP OMOP" \
     --query GroupId --output text)
   aws ec2 authorize-security-group-ingress --group-id $DB_SG --protocol tcp --port 5432 \
     --cidr $(terraform output -raw private_ip)/32
   aws rds create-db-instance --db-instance-identifier <name> --engine postgres --engine-version 17 \
     --db-instance-class db.t4g.micro --allocated-storage 20 --storage-encrypted --no-publicly-accessible \
     --db-name trustomopdb --master-username omopadmin --master-user-password '<password>' \
     --db-subnet-group-name <name> --vpc-security-group-ids $DB_SG
   aws rds describe-db-instances --db-instance-identifier <name> --query 'DBInstances[0].Endpoint.Address' --output text

Put the address the last command prints in the kit file as ``OMOP_EXTERNAL_HOST``. Between ``provision`` and ``deploy``:

.. code-block:: bash

   make prepare-omop KIT=$KIT HUB=$HUB OMOP_ADMIN_ENV_FILE=omop-admin.env

The admin's file is read on your machine and not copied to the node. To load your copy of the licensed vocabulary as
well, reach the database through the node: ``ssh -L 15432:<database address>:5432 flip-<env>-<code>``.

Delete the database, its subnet group, its security group and the second subnet before ``destroy``: they keep the VPC
from being deleted.

******************
Operate and remove
******************

- ``make check-node KIT=… HUB=…`` checks the running stack from your machine, over the same docker context. It runs the
  checks of an on-prem node and writes the same report, under ``build/checks/`` in the checkout
  (:ref:`what it checks <onprem-node-check>`). ``make deploy`` and ``make upgrade`` end with it; a check that does not
  pass is a warning and never fails either verb. This node's security group allows 80 and 443 to any address, so expect
  the ⚠️ row about destinations outside FLIP's list.
- ``make upgrade KIT=… HUB=… TAG=vX.Y.Z`` moves the node to a release with its data in place (see
  :doc:`/sys-admin/admin-upgrading-sites`). ``make deploy`` is the first-install verb: never use it on a
  live node. On a node whose XNAT holds data it stops before touching anything; ``RESET_XNAT=1`` is the deliberate
  wipe.
- ``make stage-kit`` re-stages the FL kit after a re-registration; ``make seed RESEED=1`` re-seeds after a data version
  bump (the stack must be stopped), and ``make prepare-omop RESEED=true`` re-seeds a test database. Without ``RESEED=1``
  the seed fills only an empty store.
- To remove the node, first deregister the trust on the hub, then run ``make destroy KIT=… HUB=…``. It
  removes the node with its root volume, and so its PACS and XNAT data, and in own-VPC mode its network. The OMOP
  database stays. It names
  the target account and asks for a typed yes first.

*****************
Not yet supported
*****************

- **The node self-test before join** (``selftest_node.sh`` over SSM, as the Azure node runs it through Run
  Command) is not yet available for EC2 nodes. The running-stack check after join is ``make check-node``.
- **GPU hosts**: provisioning installs no NVIDIA driver. On an image that ships one (a GPU AMI) it holds
  the driver and kernel through the package upgrade, registers the NVIDIA runtime with Docker and checks a
  container can see the GPU (the ``flip_gpu_host`` role; it does nothing on a host without ``nvidia-smi``).
  ``make deploy`` still starts the FL client CPU-only. GPU instances have not been tested.
