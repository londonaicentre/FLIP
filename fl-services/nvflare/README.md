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

# FLARE Federated Learning Services

This folder contains the code to build and provision NVIDIA FLARE federated learning networks, each with a server, a set of clients and an API. See [Anatomy of a network](#anatomy-of-a-network) for what each image does.

## Layout

```text
fl-services/nvflare/
├── fl-base/          # base image for the server + clients      (flare-fl-base)
├── fl-server/        # FLARE server image                       (flare-fl-server)
├── fl-client/        # FLARE client image                       (flare-fl-client)
├── fl-api-base/      # FastAPI admin-API image — see its README (flare-fl-api)
├── provision/        # project YAMLs, FLIP's kit builder + authorization policy, scripts/, and the gitignored workspace-{dev,stag,prod}/ output
├── compose.dev.yml   # build + standalone-run definitions for the four FL images
├── Makefile          # this backend's build / provision / up / down / submit
└── README.md
```

## Anatomy of a network

A provisioned **network** (`net-N`) is a self-contained FLARE deployment. Each net runs:

- **`fl-server`** (image `flare-fl-server`) — the single FLARE server that coordinates rounds and aggregates client updates.
- **`fl-api`** (image `flare-fl-api`) — a FastAPI service wrapping the FLARE admin `Session`. The Central Hub drives the net **only** through this API (submit/abort jobs, poll server/client status). See [`fl-api-base/README.md`](./fl-api-base/README.md).
- **`fl-client-1 … fl-client-N`** (image `flare-fl-client`) — one client per participating trust, each holding that trust's signed startup kit.

`fl-base` and `fl-api-base` are the **base build contexts** the provisioning step layers on top of: `fl-base` backs the server and clients, `fl-api-base` backs the API. `fl-base` alone runs as a single container for local app testing, but is not a working FL network.

Provisioning mints, per participant, a signed **startup kit** under `provision/workspace-dev/net-N/services/<participant>/` — a `startup/` folder (`root_CA.pem`, `signature.json`, `fed_*.json`, `*.crt`/`*.key`, `start.sh`/`sub_start.sh`/`stop_fl.sh`) and a `local/` folder. The shared root CA that signs these kits is what binds a net together — see [Step-by-step provisioning](#step-by-step-provisioning) below.

## Images: built in CI, or locally as `:dev`

The four FL images — `flare-fl-base`, `flare-fl-server`, `flare-fl-client`, `flare-fl-api` — are built
in CI by [`fl-docker-build-nvflare.yml`](../../.github/workflows/fl-docker-build-nvflare.yml) whenever
`fl-services/nvflare/**` or `flip-utils/**` change, and published to GHCR as `:<sha>`, `:stag` (on `develop`)
and `:prod` (on `main`).
Deployments pull them via `DOCKER_FL_TAG`, so a change to fl-api code or the `flip` package flows into the
next deployment on that tag.

To iterate locally **before pushing**, build them tagged `:dev` from the repo root:

```bash
make build-fl                  # builds flare-fl-{base,server,client,api}:dev (base first, then derived)
make build-fl LOCAL_DEV=true   # include dev-only deps (e.g. plotting for the diffusion app)
make build-fl DOCKER_FL_TAG=rc # tag the whole chain :rc instead — on a shared host :dev is daemon-wide
```

Then run the stack on those local images instead of GHCR:

```bash
make up DOCKER_FL_REGISTRY= DOCKER_FL_TAG=dev
```

`DOCKER_FL_REGISTRY=` empties the registry so Docker resolves the local `flare-fl-*:dev` images (see
[`deploy/fl_backend.mk`](../../deploy/fl_backend.mk)). Note `make build` does **not** build these — the deploy
compose pulls FL images by tag, so their build definitions live only in [`compose.dev.yml`](./compose.dev.yml).

### Containers run as a non-root user (GHSA-8465)

`fl-server`, `fl-client`, and `fl-base` run as a non-root user, `flip` (uid 1000, gid 1000), baked into the image. That identity
is **fixed**, not taken from the building developer's environment. Build-time identity and runtime identity
are two different things. When the uid came from the builder, the published images crash-looped for anyone
not on uid 1000 (FLIP#1171):

- **Build time** — every image, whether built by CI as `:stag` or locally as `:dev`, contains the same
  `flip` user. This is what lets the composes name `/home/flip` literally, and it means a local build is a
  faithful stand-in for the published image. `1000` also matches the `ubuntu` uid that EC2/on-prem trust
  hosts stage kits as.
- **Run time** — the dev composes pass `user: "${UID:-1000}:1000"`, so the process runs as
  the **host** user with the image's gid. The host uid is what has to match the bind mounts: the
  provisioned kit is written by whoever ran `make provision` (no dev compose mounts `~/.aws` any more,
  FLIP#1291). The gid stays the image's because `/app` and `/home/flip` are
  group-writable (see `fl-base/Dockerfile`), which is what keeps FLARE's job workspace and torch's cache
  writable for a foreign uid. Production sets no `user:` and runs as `flip` unchanged.

Anywhere one of these containers bind-mounts a host path, that path must still be owned by the uid the
container runs as, or the container fails (loudly: `fl-client-init`, which renders the client's generated
config, exits non-zero when it can't write it, and the client refuses to start without it). Letting Docker auto-create the bind source leaves it root-owned and
silently breaks the container. See the [trust troubleshooting page](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-compose.html#ts-compose-images-permission) for the failure mode and
`trust/deploy/ansible/aws-ec2-host.yml` / `trust/deploy/ansible/onprem.yml` for how the provisioning
Ansible pre-creates these paths with the right owner.

**Upgrading an existing environment:** hosts that already ran the previous (root) images may have
root-owned files under the kit's `local/` directory (e.g. `resources.json`, `log_config.json`), written by
the old containers. The non-root `fl-client-init` step (which does every write into the kit's `local/` and `startup/`, which
the client mounts read-only, FLIP#1570; `transfer/` stays writable, as NVFLARE stages job payloads through
it) can't overwrite those in place — a one-time `chown -R` of the
provisioned kit directories to the new container uid is needed before the first non-root run.

### Container capability hardening

The trust-deployment `fl-client-net-*` services (`trust/deploy/compose/compose_trust.{prod,development}.nvflare.yml`)
also set `security_opt: [no-new-privileges:true]` and `cap_drop: [ALL]`, matching every other trust-side
service. Development adds nothing back: the image is non-root, and Docker makes a `cap_add` effective only
for root, so a grant there would sit unused in the bounding set (`CapEff` stays `0`). A `provision/workspace-dev/`
kit whose ownership doesn't match is not fixed by a capability either — it is fixed by the `user:` override
above, which runs the container as the host user that already owns the kit. Production adds nothing back
either: the provisioning Ansible pre-chowns its kit directory to the container's uid (see
[`deploy/README.md`](../../deploy/README.md#linux-capability-restrictions)). In the
standalone `fl-services/nvflare/compose.dev.yml` dev harness (`make -C fl-services/nvflare up`) only
`fl-client-init` carries these settings (plus `read_only` and no network); the rest of the harness remains
unhardened — it runs the same non-root image and kit dirs, so it can be hardened the same way whenever someone
picks it up.

## Step-by-step provisioning

### Project yml file

The per-environment project files under [`provision/`](./provision/)
(`net-1_project_dev.yml`, `net-2_project_dev.yml`, `net-1_project_stag.yml`, `net-1_project_prod.yml`)
define the services available within a network. Modify the relevant one if you want to:

- Incorporate further services (e.g. >2 clients)
- Modify GPU resources for the services
- Modify default ports

### Provisioning one net

To create network `net-<N>`:

```sh
make -C fl-services/nvflare provision NET_NUMBER=<N>
```

This instantiates the services defined in `net-<N>_project_dev.yml`, using `net-<N>` in their names. Pass `FL_PORT` to override the default port, which is otherwise the same for every net.

### Provisioning command

`make -C fl-services/nvflare provision` wraps the `nvflare provision` CLI. It runs from the
`fl-services/nvflare/fl-api-base` uv project (which declares `nvflare`), so it resolves even though
the repo-root `flip` project has no dependencies. End to end, the target:

1. **Generates the kits.** `nvflare provision` reads the net-specific yml and writes each
   participant's startup kit under `provision/workspace-dev/net-${NET_NUMBER}/prod_XX/`, with default
   names. Each kit has a `local/` and a `startup/` folder; `startup/` holds the start/stop scripts
   (`start.sh`, `sub_start.sh`, `stop_fl.sh`), per-service config (`fed_[service_name].json`), and the
   signature + certificate files. Those certs link the participants together and make the kits
   **non-reusable** across nets.
   The project file's last content builder is FLIP's own, [`provision/flip_kit_builder.py`](./provision/flip_kit_builder.py)
   (the scripts put `provision/` on `PYTHONPATH`). It is the one place that sets what a FLIP kit holds
   beyond NVFLARE's: the site authorization policy and a `start.sh` that keeps FLARE in the foreground.
   A deployment's own values (GPU count, log level, server port) are not in the kit: the container sets
   them at start, from the kit's `*.json.default` files (`python -m flip.nvflare.site_config`).
2. **Moves them into place.** The make target relocates every service into
   `provision/workspace-dev/net-${NET_NUMBER}/services/`.
3. **Adds the runtime code.** Files the `nvflare provision` CLI doesn't emit but the services still
   need (e.g. the Admin API's Python files) are copied in from `fl-base` (server + clients) and
   `fl-api-base` (API).

Once your network is provisioned, test it by bringing it up standalone (no hub/trusts) on the local `:dev` images. Build them first with `make build-fl` (see [Images](#images-built-in-ci-or-locally-as-dev)), then follow [Standalone targets](#standalone-targets).

### Site authorization policy

Every server and client kit carries [`provision/authorization.json`](./provision/authorization.json) as its
`local/authorization.json.default`, in place of NVFLARE's default, which gives `project_admin` every right.
FLIP's hub is the only `project_admin`, and its fl-api sends only `submit_job` (with custom code),
`list_jobs`, `get_job_meta`, `check_status` and `abort_job`, so the policy grants those and refuses the rest:

| Right | NVFLARE's default | FLIP's default |
|---|---|---|
| `submit_job`, `byoc`, `abort_job`, view (`list_jobs`, `get_job_meta`, `check_status`, …) | allowed | allowed |
| shell commands: `ls`, `cat`, `pwd`, `grep`, `head`, `tail` | allowed | refused |
| `download_job`, `clone_job`, `delete_job` and the rest of `manage_job` | allowed | refused |
| operate: `shutdown`, `restart`, `remove_client`, `sys_info`, … | allowed | refused |
| any other role | per NVFLARE's default | nothing |

Study commands are unaffected: NVFLARE checks them against the certificate's role, not this policy. Each site
checks the commands addressed to it against its own file (a client authorizes a shell command the server
forwards), and reads it once, at start. The FLARE admin console with the hub's admin kit is held to the same
rights. A site receives the policy with its kit.

A network provisioned before the policy existed (or before a later change to it) gets it without new
certificates, so no trust is re-enrolled:

```sh
make -C fl-services/nvflare apply-kit-defaults NET_NUMBER=<N> [HUB=stag|prod]   # the kits already in the workspace
```

It rewrites only `local/authorization.json.default` (and a `start.sh` that still backgrounds FLARE) in the
server kit and every client kit; nothing in a kit is signed. In development, restart the FL server and
clients. On a deployed hub the workspace must hold the current kits (the ones under the hub's `FLARE_KIT_DATE`),
then:

1. `make -C fl-services/nvflare upload-kits-to-s3 HUB=<env>` (a dry run until `DRYRUN=`).
2. The FL server: re-sync its kit to EFS (`deploy/aws/scripts/reset-fl-server-local.sh`) and restart it.
3. Each trust: its normal kit update (`install-kit` with an update kit, the EC2 root's `stage-kit`, or the
   Helm `stage-kit` / `kit-secret`), then a client restart. Until then that trust keeps the policy it had.
`fl-api-base/tests/provision/` evaluates the policy with NVFLARE's own authorizer.

### Keyless provisioning (FL enrolment)

With [FL enrolment](https://londonaicentreflip.readthedocs.io/en/latest/sys-admin/admin-fl-enrolment.html)
(FLIP#1851) no participant key is made centrally: each trust makes its own and the hub's `fl-signer` issues
its certificate from a root key held in KMS. `KEYLESS=1` provisions for that, from the same project files:

```sh
make -C fl-services/nvflare provision KEYLESS=1 NET_NUMBER=<N>     # also provision-stag / provision-prod
make -C fl-services/nvflare provision-add-client KEYLESS=1 NET_NUMBER=<N> CLIENT_NAME=Trust_3   # and -stag / -prod
```

`provision-network.sh` provisions from a temporary copy of the project file without NVFLARE's `CertBuilder`
and `SignatureBuilder` (the second raises without the first). The kits are otherwise the same, FLIP's
defaults included, but hold no key, certificate, `rootCA.pem` or `signature.json`, and the workspace has no
`state/`. A client kit is then the template under another name, so `provision-add-client KEYLESS=1` needs no
CA state, and `upload-kits-to-s3` uploads no CA state. Without `KEYLESS` everything above is unchanged.

A client's three missing files come from its trust's enrolment. The hub's own two identities, the FL server
and the fl-api's admin, come from the signer:

```sh
make -C fl-services/nvflare issue-hub-certs NET_NUMBER=<N> SIGNER_URL=<fl-signer URL> [HUB=stag|prod]
```

[`provision/scripts/issue-hub-fl-certs.py`](./provision/scripts/issue-hub-fl-certs.py) makes both key pairs in
the workspace (RSA-2048, owner-only; in development the admin key gets the same group rule as `provision`
gives it), asks the signer for `server.crt` and `client.crt` (`POST /issue-hub`) and the net's `rootCA.pem`
(`GET /roots`), and writes them where `fed_server.json` and `fed_admin.json` expect them. The subjects are
the ones NVFLARE's provisioning would have written: the server's name with the project file's `host_names`
as extra DNS names, and `admin@nvidia.com` with the role `project_admin`. It refuses a workspace that has
its own CA, and a certificate that is not for the key it made or not under the root the signer serves. An
existing key is kept, so running it again renews the certificates (they last 365 days).

The signer checks the caller's sign-in token, a hub admin's. The script reads it from `FL_SIGNER_TOKEN`, or
from stdin when that is unset, never from the command line. `SIGNER_URL` defaults to the env file's
`FL_SIGNER_URL`, which resolves only inside the hub's network, so from a workstation pass the address of a
tunnel to the signer.

An NVFLARE server trusts one root, so an existing network moves to keyless kits in one cut-over:
[Switching an FL network to Trust-made keys](https://londonaicentreflip.readthedocs.io/en/latest/sys-admin/admin-fl-key-switch.html).

### Onboarding a new client onto an existing network

The **default** is over-provisioning: stag/prod networks are minted up front with spare
client slots. `make -C fl-services/nvflare provision-stag` / `provision-prod` mint
`Trust_1 .. Trust_N` (default 50 / 500 — see
[FLIP#626](https://github.com/londonaicentre/FLIP/issues/626)). Onboarding a new trust
then just **claims the next unclaimed `Trust_N` kit** via `register_trust` on the hub —
no provisioning step at all, provided the slot name is already in the hub's pool (see
[Activating the new slot on the hub](#activating-the-new-slot-on-the-hub)).

Don't assume the spare pool exists — nets provisioned before FLIP#626 carry **no** spare slots
(prod net-1 was one when this was written). Check what is actually in S3 first:

```sh
aws s3 ls s3://${AICENTRE_BUCKET_NAME}/fl-flare-participant-kits/${FLARE_KIT_DATE}/net-<N>/services/
```

When the spare pool runs dry (or never existed) — or for an ad-hoc dev add — add a
single client **without disrupting the running federation** using the official
`nvflare provision --add_client` flag:

```sh
make -C fl-services/nvflare provision-add-client      NET_NUMBER=1 CLIENT_NAME=Trust_3    # dev
make -C fl-services/nvflare provision-add-client-stag NET_NUMBER=1 CLIENT_NAME=Trust_51   # stag workspace
make -C fl-services/nvflare provision-add-client-prod NET_NUMBER=1 CLIENT_NAME=Trust_501  # prod workspace
```

This reuses the network's existing root CA (loaded from the preserved
`workspace-<env>/net-N/state/`) to sign **only** the new client's kit, and leaves every
already-onboarded participant's kit byte-identical — no re-provision, no CA rotation, no
fleet-wide redeploy. The new kit lands in `workspace-<env>/net-N/services/<CLIENT_NAME>/`.

**One-command path (stag/prod).** `make -C deploy/aws add-fl-kits N=<n>
HUB=stag|prod` runs this whole section end to end: it discovers the deployment's nets from
S3, restores + fingerprint-verifies each net's CA workspace, mints the next `Trust_<n>`
names on **every** net (slot names are global across nets — see the hub section below)
and uploads only the new kits additively. The slots are claimable at the next trust
registration — no Terraform, no restart. The manual steps below are what it automates —
use them for unusual cases (custom slot names, a single net).

**What makes a kit claimable.** The hub claims a slot once its kit is complete on
**every** net: `startup/{client.crt,client.key,rootCA.pem,fed_client.json,sub_start.sh}`
all present (FLIP#1720). Those five files are uploaded last, so a half-uploaded kit never
counts. Every complete kit under the kit date is claimable, so delete a kit from S3 rather
than leave one there that should not be handed out.

**CA-state custody.** The preserved `state/` is the hard prerequisite: it holds the root
CA that signs the new kit. The workspace is gitignored, so it exists only in the checkout
that provisioned (or last added to) the net. `upload-kits-to-s3` mirrors it to S3 under
its own prefix, `fl-flare-ca-state/<FLARE_KIT_DATE>/net-<N>/`, never among the kits: it
holds the root CA's private key, and no ECS task role can read that prefix (operators use
their own credentials). To add a client from a fresh checkout, restore the CA state and
the server kit (the two things `add-client.sh` checks for) first:

```sh
aws s3 cp s3://${AICENTRE_BUCKET_NAME}/fl-flare-ca-state/${FLARE_KIT_DATE}/net-<N>/ \
  provision/workspace-<env>/net-<N>/state/ --recursive
aws s3 cp s3://${AICENTRE_BUCKET_NAME}/fl-flare-participant-kits/${FLARE_KIT_DATE}/net-<N>/services/fl-server-net-<N>/ \
  provision/workspace-<env>/net-<N>/services/fl-server-net-<N>/ --recursive
```

An estate uploaded before the CA state had its own prefix still holds it at
`fl-flare-participant-kits/<FLARE_KIT_DATE>/net-<N>/state/`. `add-fl-kits` reads it from
there, with a notice, while the new prefix is empty. Move it once per net, then remove the
old copy and its earlier versions (the bucket is versioned, so `aws s3 mv` alone leaves
them behind):

```sh
aws s3 mv s3://${AICENTRE_BUCKET_NAME}/fl-flare-participant-kits/${FLARE_KIT_DATE}/net-<N>/state/ \
  s3://${AICENTRE_BUCKET_NAME}/fl-flare-ca-state/${FLARE_KIT_DATE}/net-<N>/ --recursive
```

**Pushing the new kit to S3 (stag/prod).** Upload **additively** — only the new kit, plus
a refresh of the mirrored `cert.json` so the CA registry records the new identity for
the next add-from-a-fresh-checkout:

```sh
KIT=provision/workspace-<env>/net-<N>/services/<CLIENT_NAME>/
DEST=s3://${AICENTRE_BUCKET_NAME}/fl-flare-participant-kits/${FLARE_KIT_DATE}/net-<N>/services/<CLIENT_NAME>/
REQUIRED="client.crt client.key rootCA.pem fed_client.json sub_start.sh"
# Everything but the five required startup files, then those five, so the hub never
# counts a half-uploaded kit.
aws s3 cp "$KIT" "$DEST" --recursive $(for f in $REQUIRED; do printf -- '--exclude startup/%s ' "$f"; done)
aws s3 cp "$KIT" "$DEST" --recursive --exclude '*' $(for f in $REQUIRED; do printf -- '--include startup/%s ' "$f"; done)
aws s3 cp provision/workspace-<env>/net-<N>/state/cert.json \
  s3://${AICENTRE_BUCKET_NAME}/fl-flare-ca-state/${FLARE_KIT_DATE}/net-<N>/cert.json
```

> ⚠️ Do **not** push a single added kit with `upload-kits-to-s3`. That target runs
> `aws s3 sync --delete` over the **whole** `net-<N>/` prefix, so unless your local
> workspace is a complete, byte-identical copy of everything in S3 (a fresh checkout
> is not), it will **delete or overwrite the live kits of already-onboarded trusts**.
> Reserve it for full (re-)provisions in a maintenance window.

> ⚠️ Do **not** add a client by appending it to the project YAML and re-running
> `make provision*`. Those targets `rm -rf` the workspace first (including `state/`), so
> FLARE mints a fresh root CA and regenerates **every** participant's certs — forcing a
> redeploy of every already-onboarded trust. `provision-add-client` preserves `state/`
> and avoids that.
>
> To **grow the pool** itself you have two routes. **No disruption (preferred):** loop
> `provision-add-client*` — each add reuses the existing root CA, so no already-onboarded
> trust is touched; only the new slots are minted. **Bulk, but disruptive:** bump
> `STAG_NUM_CLIENTS` / `PROD_NUM_CLIENTS` and re-provision out of band — one command, but it
> wipes `state/`, rotates the root CA, and so **forces a redeploy of every already-onboarded
> trust** (the same fleet-wide churn called out above). Only take this route in a maintenance
> window where redeploying the whole fleet is acceptable, then re-upload:
> `make -C fl-services/nvflare provision-prod PROD_NUM_CLIENTS=1000 && make -C fl-services/nvflare upload-kits-to-s3 HUB=prod DRYRUN=`
> (without `DRYRUN=` the upload is a dry run).

### Activating the new slot on the hub

`register_trust` claims rows from the hub's `fl_kit_slot` DB pool
(`flip_api/db/seed/fl_kit_slots.py` — additive; it never deletes or re-assigns rows, so
existing trust↔slot bindings are safe). One pool row covers **all** nets — every net
carries a kit per slot name, which is why the minting steps above run per net. The pool
is seeded at flip-api boot and **read again at every registration**: flip-api inserts
any new names and claims the lowest free slot among those its source names at that
moment, so a slot withdrawn from the source is no longer handed out. If none is free it
fails with `NoFreeKitSlotError: "No FL kit slots available…"`; a source that could not be
read fails with `KitSlotSourceUnreadableError` instead (a 503 in the UI). The slot list has a
single source per environment (`resolve_fl_kit_slot_names`):

- **Dev**: the `FL_KIT_SLOT_NAMES` env var (a `DevSettings`-only field). Add the name to
  `.env.development` and restart flip-api (settings load once per process).
- **Stag/prod NVFLARE (ECS)**: the kits themselves — every slot complete on every net under
  `s3://<AICENTRE_BUCKET_NAME>/fl-flare-participant-kits/<FLARE_KIT_DATE>/` (flip-api's
  `FLARE_KITS_S3_URI`). There is deliberately no fallback: if the listing fails no slot
  can be claimed, loudly, and a kit left out as incomplete is named in a warning with the
  files it lacks. **No restart, no Terraform**: the next registration reads the kits
  from S3.
- **Stag/prod Flower (ECS)**: the same, for SuperNode key pairs under
  `fl-flower-participant-kits/<FLOWER_KIT_DATE>/` — see
  [the Flower README](../flower/README.md#adding-supernode-keys-to-a-deployed-hub).

Then `make register-trust KIT=<CODE>` (see
[Joining as a new trust](../../trust/README.md#joining-as-a-new-trust-dev-hub)) claims the slot — registration writes
the claimed `FL_KIT_SLOT` / `FL_KIT_SLOT_NUMBER` into the trust's kit file, and the
trust-host deploy pulls that kit from the S3 path above.

> Flower caveat: on the compose stacks the SuperNode keys are registered at net startup, so a
> slot added at runtime isn't usable on a running Flower net until its containers are recreated. A stag/prod hub on ECS has the dynamic path:
> `add-fl-kits` registers the new keys with the running SuperLink.

## Standalone targets

This backend's [`Makefile`](./Makefile) owns its own `build`/`provision`/`up`/`down`/`submit`. To run
**one provisioned net** on its own — no Central Hub, no trusts — on the local `:dev` images:

```sh
make -C fl-services/nvflare up NET_NUMBER=<N>     # fl-server + fl-api + 2 clients
make -C fl-services/nvflare down                  # tear it down
```

`make -C fl-services/nvflare submit` is **intentionally not wired** for FLARE: job submission goes
through the provisioned FLARE admin API, not a simple HTTP POST (unlike Flower's `submit`). To run a
job standalone, use the simulator harness instead:

```sh
make -C fl-tutorials run-tutorial TUTORIAL=<name>
```
