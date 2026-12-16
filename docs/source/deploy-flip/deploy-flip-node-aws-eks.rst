.. _deploy-flip-node-aws-eks:

################################
Deploy a FLIP node on Amazon EKS
################################

A FLIP node on Amazon EKS runs the trust-side stack as the ``flip-trust`` Helm chart on a small EKS
cluster, built from code in ``trust/deploy/terraform/aws/eks``. It is the AWS twin of the AKS cluster on
:doc:`deploy-flip-node-azure-aks`: a cluster for the chart and nothing else. It can go in **any AWS account and
VPC**, including the site's own: it reads nothing from the hub (no remote state, no hub env file, no hub
credentials). Its only links to a hub are its **kit** and its **registration**, as for any trust. The
nodes have no public IP and accept no inbound connection; the operator reaches the cluster's API from one
admitted IP address.

For the same trust on one EC2 instance under Docker Compose see :doc:`deploy-flip-node-aws-ec2`; for the
chart itself, its values and known limits, :doc:`deploy-flip-node-kubernetes`.

.. contents:: On this page
   :local:
   :depth: 2

************
Architecture
************

The diagrams are drawn from the Terraform itself, so they show exactly what it creates. Dashed boxes exist
only when the root creates its own network. The OMOP database in Amazon RDS is the site's own: the cluster connects to
it, and no Terraform here creates it (:ref:`eks-omop-rds`).

.. figure:: ../assets/generated/trust-node-aws-eks-network.png
   :align: center
   :alt: In the site's AWS account, a VPC (one this root creates, or the site's) holds a private node subnet
         in one availability zone with the managed node group (two m7i-flex.large nodes, no public IP, IMDSv2
         with a hop limit of 1), the EBS gp3 volumes of the chart and the mount target of the EFS file system
         holding XNAT's archive, and a private control-plane subnet in a
         second zone with the cluster's private API endpoint. A public subnet with a NAT gateway and an
         internet gateway exists only in the created network. Amazon EKS runs the control plane, on standard
         support only, with a public API endpoint that admits the operator's address only. Regional services:
         the cluster, node, EBS CSI and EFS CSI roles, and CloudWatch Logs for the control plane's api, audit and
         authenticator logs. The site's Amazon RDS for PostgreSQL in the VPC holds its OMOP, reached over
         TLS on port 5432. Every arrow to the Central Hub, GHCR and Hugging Face leaves the nodes.

   The cluster in its network, the AWS services it uses, and its outbound paths.

.. figure:: ../assets/generated/trust-node-aws-eks-workload.png
   :align: center
   :alt: On the managed node group: the EKS add-ons in kube-system (the VPC CNI with NetworkPolicy
         enforcement on, kube-proxy, CoreDNS, the Pod Identity agent, and the EBS and EFS CSI drivers, each with
         its own role through Pod Identity, provisioning the gp3 volumes and XNAT's archive on EFS), and the flip-trust chart in namespace
         flip-trust: trust-api, the FL client, imaging-api, data-access-api, Orthanc, XNAT
         (xnat-web and its database), the observability stack, the seed job, the FL kit Secret, the
         ReadWriteOnce volume claims and the NetworkPolicies. trust-api polls the hub over HTTPS, the FL client
         connects to the hub's FL endpoint over TLS, the nodes pull images from GHCR and the seed
         job fetches the seed data from Hugging Face. data-access-api reads OMOP from the site's Amazon
         RDS for PostgreSQL: the cluster runs no OMOP database.

   The ``flip-trust`` chart on the cluster, and what each part connects out to.

********************
Network and security
********************

- **Nothing inbound.** The nodes sit in a private subnet with no public IP. Without ``SUBNET_IDS`` the
  root creates a VPC that leaves through its own NAT gateway, whose Elastic IP is destroyed with the
  stack. With ``SUBNET_IDS`` (two or more, in different zones) the cluster uses the site's subnets and
  routes, and the root creates no network. The hub identifies a trust by its API key and the
  credentials in its FL kit, but its FL edge admits only declared trust addresses: give the FLIP team
  the address the cluster's traffic leaves from, and again whenever it changes
  (:ref:`deploy-trust-node-network`). Without ``SUBNET_IDS`` that is the NAT gateway's Elastic IP, which a
  rebuild replaces.
- **The API endpoint admits the operator only.** The public endpoint takes the address ``make plan``
  looks up (``OPERATOR_IP=`` overrides it), as a ``/32``; the root refuses any range wider than a
  ``/24``, IPv6 and non-canonical ranges such as ``10.0.0.1/8``; the nodes reach the API server
  through the private endpoint. After your IP changes, plan and apply again.
- **Nodes in one availability zone.** EKS needs its control-plane interfaces in two zones, so a second
  private subnet holds them, but the node group stays in the first: the chart's volumes are
  ``ReadWriteOnce`` EBS volumes, which cannot follow a pod to another zone.
- **IMDSv2 with a hop limit of 1.** A pod on the pod network, the FL client running researcher code among
  them, cannot reach the node role's credentials.
- **NetworkPolicies are enforced.** The chart's policies are its isolation between services; the VPC CNI
  add-on is installed with NetworkPolicy enforcement turned on.
- **The EBS CSI driver has its own role**, through EKS Pod Identity, rather than borrowing the node role.
  Its gp3 storage class is the cluster default, since the chart's claims name none.
- **XNAT's archive is on EFS.** XNAT's Container Service runs each DICOM-to-NIfTI conversion as its own
  pod with xnat-web's volume mounted, on whichever node it lands, so that one volume must be mountable
  from every node. ``join`` creates the ``xnat-efs`` storage class (it runs ``make storage-class``), with one
  access point per claim, owned by XNAT's uid 1001. The file system is encrypted, and only the cluster
  security group reaches it, over NFS. imaging-api and the FL client also share a volume; they are kept on
  one node instead.
- **Standard support only.** The cluster's upgrade policy is ``STANDARD``, so it never moves into extended
  support, which costs six times as much per hour and would otherwise go unnoticed.
- **Control-plane logs** (``api``, ``audit``, ``authenticator``) go to CloudWatch Logs.
- **Egress** is the list in :ref:`deploy-trust-node-network` (hub, FL endpoint exempt from TLS inspection,
  GHCR, Hugging Face, PyPI), plus the chart's own (*Extra network egress* on
  :doc:`deploy-flip-node-kubernetes`), plus the AWS endpoints EKS nodes need (EKS, ECR for the add-on
  images, STS, EC2).

Where the account requires a permissions boundary on new roles, pass it as ``BOUNDARY_ARN``.

****
Cost
****

eu-west-2 on-demand list prices, approximate:

.. list-table::
   :header-rows: 1
   :widths: 60 40

   * - Item
     - per month
   * - EKS control plane, standard support ($0.10 an hour)
     - ~$73
   * - Two ``m7i-flex.large`` nodes (the defaults ``INSTANCE_TYPE`` and ``NODE_COUNT``)
     - ~$165
   * - Node root volumes, 2 × 60 GB gp3, and the chart's volumes
     - ~$10 + the volumes' size
   * - EFS for XNAT's archive ($0.33/GB)
     - a few cents for a test trust
   * - NAT gateway and its IP, created network only
     - ~$40 + $0.05/GB

The cluster costs about $0.40 an hour while it exists; it has no stop schedule, so destroy a test cluster
when it is not in use.

*************
Prerequisites
*************

- The trust registered on the hub and its kit tarball from the hub admin (:doc:`onboarding-a-trust`).
- An AWS account with internet egress. The hub's own Landing Zone Accelerator accounts have none by
  design, so the node cannot run there.
- AWS credentials for that account (``AWS_PROFILE``) and an S3 bucket for the cluster's Terraform state.
- Terraform >= 1.13, the AWS CLI, ``kubectl``, Helm 3.16 or newer, ``python3`` and ``uv``.

*****************
Build the cluster
*****************

If the hub admin has not yet registered the trust and packaged its kit (see :doc:`onboarding-a-trust`),
they run, as for any on-prem trust:

.. code-block:: bash

   make -C deploy/aws register-trusts KIT=<CODE> HUB=<env>
   make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=<env>

Then, on the site's side:

.. code-block:: bash

   cd trust/deploy/terraform/aws/eks
   KIT=<CODE>; HUB=<stag|prod>; REGION=eu-west-2

   make init        KIT=$KIT HUB=$HUB REGION=$REGION STATE_BUCKET=<your state bucket>
   make plan        KIT=$KIT HUB=$HUB REGION=$REGION   # SUBNET_IDS=<subnet-a>,<subnet-b> for the site's network
   make apply       KIT=$KIT HUB=$HUB REGION=$REGION   # shows the plan and the account, asks for yes
   make credentials KIT=$KIT HUB=$HUB REGION=$REGION   # kube context flip-<env>-<code>

************
Join the hub
************

.. important::

   ``join`` deploys straight away, so the kit must already name the trust's OMOP database as ``OMOP_EXTERNAL_HOST``: the
   cluster runs none, and a kit without the line is refused. A test trust sets one up first (:ref:`eks-omop-rds`). For a
   trust with its own data, the kit also says ``TRUST_DATA_SEED=false``, or a mock PACS is filled with sample studies. Ask
   the hub admin to add both lines before packaging the tarball, or install a kit downloaded from the UI and add them
   before ``join``.

.. code-block:: bash

   make join     TARBALL=flip-trust-kit-<slot>-<date>.tar.gz KIT=$KIT HUB=$HUB   # MOCK_PACS=1 on a test node
   make selftest KIT=$KIT HUB=$HUB
   make status   KIT=$KIT HUB=$HUB

With a kit downloaded from the FLIP UI instead (:ref:`onboarding-kit-from-ui`), pass ``FILE=<downloaded file>`` in
place of ``TARBALL=``: ``join`` asks for its passphrase, and nothing is unpacked under ``build/kits/``.

``join``:

#. unpacks the tarball under ``build/kits/``;
#. installs the kit file as ``trust/.env.<CODE>.<env>``;
#. puts the FL kit in a Secret, since a managed node can be replaced at any time (a Flower Secret holds
   only ``ca.crt`` and the slot's own credential);
#. deploys the chart with ``values-eks.yaml`` and ``values-small-node.yaml``, and records them in the kit
   file as ``K8S_PLATFORM_VALUES``.

The first install takes up to half an hour, most of it XNAT's first start.
``MOCK_PACS=1`` seeds the published mock studies into the chart's Orthanc, which a test node needs for an
imaging pull and for the self-test.

``selftest`` writes its report under ``build/selftest/`` and needs no hub. The trust has joined when the
hub's *Trusts* page shows it online, or when its heartbeat is answered:

.. code-block:: bash

   kubectl --context flip-<env>-<code> -n flip-trust logs deploy/trust-release-flip-trust-trust-api | grep heartbeat   # 200 OK

To redeploy from the installed kit:

.. code-block:: bash

   make deploy KIT=$KIT HUB=$HUB

To move the trust to a release, check out its tag and run ``make -C trust/deploy/helm upgrade-trust-k8s KIT=$KIT
HUB=$HUB KUBE_CONTEXT=flip-<env>-<code>`` from the repo root (:doc:`/sys-admin/admin-upgrading-sites`). The overlays
the kit file records still apply.

.. _eks-omop-rds:

******************
OMOP in Amazon RDS
******************

The cluster runs no OMOP database. It connects to the one the site already has, in Amazon RDS for PostgreSQL or any
PostgreSQL the VPC reaches: :ref:`omop-managed-postgres` has the kit lines and the read-only login. The database's own
security group must admit the cluster's (``clusterSecurityGroupId`` below).

Setting up a test database
==========================

A test trust has no OMOP of its own, so create one after ``credentials`` and fill it before ``join``
(:ref:`omop-test-database`).

Create the database in the cluster's two private subnets, reachable from its nodes alone:

.. code-block:: bash

   CLUSTER=$(terraform output -raw cluster_name)
   vpc() { aws eks describe-cluster --name $CLUSTER --query "cluster.resourcesVpcConfig.$1" --output text; }

   aws rds create-db-subnet-group --db-subnet-group-name <name> --db-subnet-group-description "FLIP OMOP" \
     --subnet-ids $(vpc 'subnetIds[]')
   DB_SG=$(aws ec2 create-security-group --vpc-id $(vpc vpcId) --group-name <name> --description "FLIP OMOP" \
     --query GroupId --output text)
   aws ec2 authorize-security-group-ingress --group-id $DB_SG --protocol tcp --port 5432 \
     --source-group $(vpc clusterSecurityGroupId)
   aws rds create-db-instance --db-instance-identifier <name> --engine postgres --engine-version 17 \
     --db-instance-class db.t4g.micro --allocated-storage 20 --storage-encrypted --no-publicly-accessible \
     --db-name trustomopdb --master-username omopadmin --master-user-password '<password>' \
     --db-subnet-group-name <name> --vpc-security-group-ids $DB_SG
   aws rds describe-db-instances --db-instance-identifier <name> --query 'DBInstances[0].Endpoint.Address' --output text

Put the address the last command prints in the kit file as ``OMOP_EXTERNAL_HOST``. From the repo root:

.. code-block:: bash

   # the kit file, trust/.env.<CODE>.<env>: from the hub admin's tarball, or from a kit downloaded from the FLIP UI
   tar -xzf flip-trust-kit-<slot>-<date>.tar.gz -C trust .env.<CODE>.<env>
   make -C trust install-kit FILE=<downloaded file> HUB=$HUB KIT=$KIT FL_KIT_OUT="$(mktemp -d)"   # then add the line

   make -C trust/deploy/helm prepare-omop KIT=$KIT HUB=$HUB KUBE_CONTEXT=flip-<env>-<code> OMOP_ADMIN_ENV_FILE="$PWD/omop-admin.env"

Then ``join`` as above. The admin's login is in the cluster only while ``prepare-omop`` runs.

Delete the database, its subnet group and its security group before ``destroy``: they keep the VPC from being deleted.

******
Remove
******

.. code-block:: bash

   make undeploy KIT=$KIT HUB=$HUB                  # the release, its namespace and its volumes (asks first)
   make destroy  KIT=$KIT HUB=$HUB REGION=$REGION   # cluster, roles, EFS and the created network

The chart's volumes are made by the EBS CSI driver, not by Terraform, so they would outlive the cluster
and keep billing: ``undeploy`` deletes the namespace and with it their claims, and ``destroy`` refuses
while any remain. Then deregister the trust on the hub.

****
Tips
****

- **Credentials from** ``aws login`` reach Terraform through a ``credential_process`` profile, which
  refreshes them itself:

  .. code-block:: ini

     [profile flip-eks]
     credential_process = aws configure export-credentials --profile <your aws login profile> --format process
     region = eu-west-2

  then ``AWS_PROFILE=flip-eks make plan …``.
- **A trust on slot 3 or above.** The mock dataset has only two seed partitions, so the trust shares one: the
  seed takes the slot wrapped round them (slot 3 gets partition 1, slot 4 partition 2). To pick one, write an
  overlay that sets ``trustData.seed.sourceTrust: "1"`` and append its path to ``EKS_VALUES`` before running
  ``join``.
- **An AWS Free plan account** launches only Free-Tier-eligible instance types. ``m7i-flex.large``, the
  default, is the largest of them; two hold the trust stack with ``values-small-node.yaml``.
