<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# FLIP trust node on Azure

A FLIP trust node on an Azure VM, built entirely from code (FLIP#1390). The VM sets itself up
at first boot and is operated only through Azure Run Command: no inbound ports, no SSH from
outside. The node receives its kit the way a real trust does: the operator packs it and drops it in
a private container the node reads with its own identity. The same bootstrap layer and network
module also carry a one-node AKS cluster for the `flip-trust` Helm chart: see
[On AKS instead of a VM](#on-aks-instead-of-a-vm).

Each root has its own Makefile. Run the node's commands in `vm/` and the cluster's in `aks/`.
`bootstrap`, `destroy-bootstrap`, `test` and `lint` run here in `azure/`, because both roots share that layer.
An old target name run here (`make plan`, `make aks-join`) fails and prints the new command.

## What this builds

| Layer | Directory | What it creates | Lifetime |
|---|---|---|---|
| Bootstrap | `bootstrap/` | Resource group, Terraform state storage (Entra ID access only), a budget alert | Created once, kept across node rebuilds |
| Node | `vm/` (+ `modules/network/`) | VNet, subnet and NSGs, a NAT gateway with its own outbound IP (none of these on a site subnet), all inbound denied at the VM's NIC, no public IP on the VM, an Ubuntu 24.04 VM (Trusted Launch), a data disk for `/opt/flip`, a daily auto-shutdown | Created and destroyed per session |
| AKS (instead of the node) | `aks/` (+ `modules/network/`) | A one-node AKS cluster (`Standard_D4s_v5`, Free control-plane tier): Entra sign-in only, Azure RBAC, Cilium enforcing the chart's NetworkPolicies, outbound through the same network as the VM (the site's routes, or its own NAT gateway), no outbound IP of its own. Its API server admits only your IP | Created and destroyed per session, never alongside the node |
| Kit drop | `modules/kit_drop/` (on by default in `vm/`) | A storage account with shared keys off and a private `kits` container. Its firewall admits only the node's subnet and your IP; a lifecycle rule deletes every blob a day after upload, and Azure runs it daily, so within about 48 hours. The node can read the container, you can write to it | With the node |

At first boot cloud-init installs `flip-node` (`vm/templates/flip-node.sh`). It mounts the data
disk, clones FLIP at the commit you planned with, and runs `trust/deploy/ansible/azure.yml` on
the VM itself. `make selftest-kit` (in `vm/`) packs an FL kit on your machine and puts it in the kit drop;
`make selftest` has the node fetch it and bring the trust stack up with no hub, then checks it.
The node never provisions an FL kit, so it carries no provisioning tooling.

## Before you start

- `brew install azure-cli`, then `az login`.
- Know your subscription's **name** (for example `Azure subscription 1`). Every target needs it
  as `AZ_SUBSCRIPTION`; nothing here uses the CLI's default subscription, which on a work
  account is often not yours.
- An SSH public key at `~/.ssh/id_ed25519.pub` (or set `SSH_PUBLIC_KEY_FILE`). Azure requires
  one for Linux VMs; nothing listens for SSH from outside.
- The commit you deploy must be pushed to GitHub, because the VM clones it.
- `yq` and `uv` on your machine, for `make selftest-kit` (it provisions the FL dev kit here).
- `plan` looks up your public IP (api.ipify.org) for the kit drop's firewall; override it with
  `OPERATOR_IP=<ip>`. If your IP changes, `kit-upload` is refused until you plan and apply again.
  `aks/`'s `plan` does the same lookup for the API server's allowlist. Neither root's `destroy` needs it.

**Cost.** Nothing here skips Terraform's confirmation: every `bootstrap`, `apply` and `destroy`
shows the plan and asks. On a Free Trial with the spending limit on, running out of credit
stops resources rather than billing you. A running `Standard_D4s_v5` uses roughly $0.20 an
hour, and the NAT gateway with its IP roughly $0.05 an hour more, running or not.
`make stop` (in `vm/`) deallocates the VM, so only the disks and the NAT gateway cost anything.
`make destroy` at the end of a session removes the node and keeps the bootstrap layer.

## Steps

> Bootstrapped this tree when it lived in `deploy/providers/azure`? Do
> [Moving an old bootstrap](#moving-an-old-bootstrap) first, or `make bootstrap` creates a second state store.

```bash
cd trust/deploy/terraform/azure
SUB="Azure subscription 1"

make bootstrap AZ_SUBSCRIPTION="$SUB" STATE_SA=flipaztfstate<random> ALERT_EMAIL=<you>
cd vm
make init      AZ_SUBSCRIPTION="$SUB"
make plan      AZ_SUBSCRIPTION="$SUB"
make apply     AZ_SUBSCRIPTION="$SUB"
make status    AZ_SUBSCRIPTION="$SUB"      # repeat until "provisioned: <time>"
make selftest-kit AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare   # pack here, upload to the kit drop
make selftest  AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare
make logs      AZ_SUBSCRIPTION="$SUB" UNIT=flip-selftest-nvflare
make report    AZ_SUBSCRIPTION="$SUB" FL_BACKEND=nvflare
make destroy   AZ_SUBSCRIPTION="$SUB"
```

Repeat `selftest-kit` / `selftest` / `logs` / `report` with `FL_BACKEND=flower`. `make help` in each
directory lists its targets.

## On AKS instead of a VM

The `aks/` root builds a one-node cluster for the `flip-trust` Helm chart on the same bootstrap
layer. It shares the trial's 4 vCPUs with the VM, so its `apply` refuses while the node's
resource group exists: run `make -C ../vm destroy` first.

`SUBNET_ID` works as for the VM (see [Network and outbound traffic](#network-and-outbound-traffic)).
On a site subnet, AKS also needs:

- a route table sending outbound traffic to the site's firewall (AKS checks this before it creates the cluster);
- `NODE_EGRESS_IPS=<ip>[,<ip>]` on `plan`, naming that firewall's public IPs (`destroy` needs no addresses).

The API server admits your IP and the nodes' egress (the NAT gateway's IP, or those addresses).
AKS adds only a load balancer's outbound IP by itself, and a node that cannot reach its API server never joins.

```bash
cd trust/deploy/terraform/azure/aks       # after bootstrap
make init        AZ_SUBSCRIPTION="$SUB"
make plan        AZ_SUBSCRIPTION="$SUB"
make apply       AZ_SUBSCRIPTION="$SUB"   # shows the plan, asks
make credentials AZ_SUBSCRIPTION="$SUB"   # kubectl through Entra (kubelogin)
make stop        AZ_SUBSCRIPTION="$SUB"   # the node stops billing; disks and any NAT gateway stay
make start       AZ_SUBSCRIPTION="$SUB"   # starts it, then admits your current IP
make allow-ip    AZ_SUBSCRIPTION="$SUB"   # your IP changed: admit the new one (no plan, free)
make destroy     AZ_SUBSCRIPTION="$SUB"
```

The API server admits one IP, and Azure refuses to change it while the cluster is stopped, which
is why `start` does it after starting. If that step fails the cluster is still running, and
billing: retry with `allow-ip`, or `stop`.

Azure never upgrades the cluster on its own (no upgrade channel, and the node OS patches itself in
place). An upgrade is yours to run with `az aks upgrade`, and on one node it surges a second
`node_size` node first: 8 vCPUs at the default size, so raise the quota before it.

The trust goes onto the cluster from the hub admin's kit tarball (see [Joining a hub](#joining-a-hub)). In `aks/`:

```bash
make join       TARBALL=<flip-trust-kit-…tar.gz> KIT=<CODE> HUB=<env>   # MOCK_PACS=1 on a test node
make selftest
make deploy     KIT=<CODE> HUB=<env>      # redeploy from the installed kit (release upgrades: trust/deploy/helm upgrade-trust-k8s)
make clear-jobs                            # delete dcm2niix Jobs created before the conversion cap (asks first)
```

These drive [`trust/deploy/helm`](../../helm/README.md) on the cluster's kube context,
with `values-aks.yaml`, `values-small-node.yaml` and no OMOP database: the kit names the site's.

## Joining a hub

The hub admin registers the trust and packages its kit exactly as for an on-prem trust
(`new-trust`, `make -C deploy/aws register-trusts`, `sync-trust-kit`,
`package-onprem-trust-kit`; see [Deploy a FLIP node on an Azure VM](../../../../docs/source/deploy-flip/deploy-flip-node-azure.rst)), then, in `vm/`:

```bash
make kit-upload AZ_SUBSCRIPTION="$SUB" TARBALL=<flip-trust-kit-…tar.gz>
make join       AZ_SUBSCRIPTION="$SUB" NAME=<that file name> KIT=<kit name> HUB=<env>
make logs       AZ_SUBSCRIPTION="$SUB" UNIT=flip-join-<kit name>
```

A kit downloaded from the FLIP UI goes in with `make kit-upload-ui AZ_SUBSCRIPTION="$SUB" FILE=<download>
KIT=<CODE> HUB=<env>` in place of `kit-upload` (it decrypts the file here and uploads the tarball
`flip-trust-kit-<CODE>.tar.gz`), and on AKS with `make join FILE=<download> …` in place of `TARBALL=`.

`join` fetches the kit with the node's identity, installs its kit file owner-only with the
node's own settings appended, stages the FL kit for the client that reads it and runs
`up-onprem-trust`, whose checklist gates the start. The node's FL client dials the hub's FL
edge itself (outbound); nothing listens on the node.

## Moving to a new release

In `vm/`, `upgrade` moves the joined trust to a release with its data kept: the node fetches the
release tags, moves its checkout to `TAG` (without it, the release the hub runs) and runs
`upgrade-onprem-trust`, never `join`'s first install.

```bash
make upgrade AZ_SUBSCRIPTION="$SUB" KIT=<kit name> HUB=<env> [TAG=vX.Y.Z]
make logs    AZ_SUBSCRIPTION="$SUB" UNIT=flip-upgrade-<kit name>
```

The steps, and how to start on a node whose code predates the verb: [Move the node to a new release](../../../../docs/source/deploy-flip/deploy-flip-node-azure.rst).

## Choosing a region

`LOCATION` (default `uksouth`) is the node's region; the bootstrap's state storage stays in
`BOOTSTRAP_LOCATION` (default `uksouth`), so the node can move without it.

Free Trial subscriptions often cannot create 4-vCPU VMs in the busy UK
regions (`SkuNotAvailable` / `NotAvailableForSubscription`); check what yours allows with
`az vm list-skus --subscription "$SUB" --location <region> --size Standard_D4 --all -o table`,
then pass `LOCATION=<region>` to `plan`.

## Network and outbound traffic

The node only makes outbound connections, and nothing listens on it. The hub admits it by its
API key and the credentials in its FL kit, never by its source address, so no target here keeps
a fixed IP for it.

- **A site's own subnet (`SUBNET_ID=<subnet resource id>` on `plan` and `destroy`).** The node
  uses the site's routes, normally through its firewall, and this tree creates no network, no NAT
  gateway and no public IP. This is how a trust deploys. The subnet needs the `Microsoft.Storage`
  service endpoint for the kit drop, and the site's firewall must allow the hosts every trust node
  needs (the outbound table in [Deploy a trust node](../../../../docs/source/deploy-flip/deploy-trust-node.rst)) plus the VM's
  first-boot extras listed in [Deploy a FLIP node on an Azure VM](../../../../docs/source/deploy-flip/deploy-flip-node-azure.rst).
- **No `SUBNET_ID`.** For a standalone or trial node: the tree creates a VNet whose subnet
  leaves through its own NAT gateway. The gateway's IP is created and destroyed with the node.

## When something goes wrong

Apart from `bootstrap`, the targets below run in `vm/`.

- **The budget alert is rejected.** Some trial offers do not support budgets. Rerun
  `make bootstrap` without `ALERT_EMAIL` (it sets `create_budget=false`); the spending limit
  remains the guard.
- **First boot fails.** `make status` shows cloud-init's state; `make logs UNIT=cloud-final`
  shows its output; the portal's boot diagnostics show the serial console. Fix the cause in
  the repo, push, then `make reprovision REF=<new sha>`.
- **The data disk never appears.** `flip-node` waits five minutes for it and then stops
  rather than writing `/opt/flip` to the OS disk. Check the disk attachment, then
  `make reprovision`.
- **A self-test check fails.** The report names the check. Fix it in the repo and
  reprovision; do not edit the node by hand.
- **The node cannot fetch its kit.** `fetch-kit` retries for about five minutes and then
  names the status: 403 right after an apply is the node's read role still propagating (run it
  again); a 403 that persists on a site-supplied subnet (`SUBNET_ID`) means the subnet
  lacks the `Microsoft.Storage` service endpoint the kit drop's firewall needs; 404 means the blob was never uploaded or has expired (kits are deleted within about 48 hours: upload again).

## Checks without Azure

```bash
make test   # terraform test (mocked azurerm) in every root and module, plus the static guards
make lint   # terraform fmt, tflint with the azurerm ruleset, and checkov (`make checkov` runs checkov alone)
```

CI runs both in `validate_terraform_azure.yml`. Checkov runs every Azure check, at the version the AWS
lint pins; a deliberate exception is a `# checkov:skip=<ID>:<why>` inside the resource, and a
skip without a reason fails the lint. The static guards (`tests/test_static_guards.py`)
enforce the cost and safety rules: nothing skips Terraform's confirmation, every provider and `az` call names the
subscription, no real subscription IDs in tracked files, no NSG rule that allows inbound traffic, and the
VM's NIC always behind its own NSG, which denies all inbound.

## Moving an old bootstrap

If you bootstrapped before this tree moved from `deploy/providers/azure` (FLIP#1438), the bootstrap's state is a
local, gitignored file that the move left behind. Without it `init` cannot find the state storage and
`make bootstrap` would create a second one. From the repo root, move it (and any packed kits in `build/`);
the vm and aks state is remote, so each root's `init` is all they need:

```bash
SUB="Azure subscription 1"
mv deploy/providers/azure/bootstrap/terraform.tfstate* trust/deploy/terraform/azure/bootstrap/
[ -d deploy/providers/azure/build ] && mv deploy/providers/azure/build trust/deploy/terraform/azure/aks/
make -C trust/deploy/terraform/azure/vm init AZ_SUBSCRIPTION="$SUB"       # and in aks/ for the AKS root
```
