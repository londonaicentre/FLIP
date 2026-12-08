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

# Trust Compose Stack

> **Deploys: trust only.** The trust-side container stack as Docker Compose, in [`compose/`](compose/), with
> its siblings [`helm/`](helm/README.md) (the same stack for Kubernetes), [`snowflake/`](snowflake/README.md)
> (the same stack on Snowpark Container Services, FLIP#1582), [`ansible/`](ansible/README.md)
> (prepares a site-owned host for these files), [`terraform/`](terraform/) (trust infrastructure, one root
> per target: [`azure/`](terraform/azure/README.md), [`aws/ec2/`](terraform/aws/ec2/README.md), [`aws/eks/`](terraform/aws/eks/)) and [`scripts/`](scripts/) (the trust lifecycle and node
> self-test scripts). The Central Hub stack lives in [`deploy/`](../../deploy/README.md); see
> [where things live](../../deploy/README.md#where-things-live) for the rule behind the layout.
> The operator runbook for the Snowflake shape is
> [`docs/source/deploy-flip/deploy-flip-node-snowflake.rst`](../../docs/source/deploy-flip/deploy-flip-node-snowflake.rst).

Do not run these files directly — they are driven by [`trust/Makefile`](../Makefile), which selects the right
combination for the environment, FL backend, GPU availability and kit slot. Start here instead:

```bash
make -C trust up-trust KIT=GSTT              # dev
make -C trust up-trust KIT=<CODE> HUB=prod   # against a remote hub
```

`up-trust` is the first-install verb: it seeds an empty OMOP or PACS and resets XNAT. To move a live site to a new release, run `make upgrade-onprem-trust KIT=<CODE>` from the repo root instead: it runs the readiness checklist, then the underlying `make -C trust upgrade-trust KIT=<CODE> HUB=<env>`. See [Upgrading a site](../../docs/source/sys-admin/admin-upgrading-sites.rst).

## File matrix

`trust/Makefile` builds the `docker compose` command from the files below:

- `up-trust`: base + backend overlay, plus the GPU, MONAI Label and `Trust_1` overrides when they apply (up to five files).
- `up-fl-clients-kit`: the same set without MONAI Label.
- The debug targets: base + backend + MONAI Label (when on) + the debug override. They never add the GPU or `Trust_1` overlays.
- Every one of them, and the node check's drift render, adds the site CA overlay when the kit sets `SITE_CA_BUNDLE`.
- `compose.test.yml` is never combined with any of them.

`<env>` is `development` when `HUB` is unset, and `prod` when `HUB=stag` or `HUB=prod`.

| File | Role | When applied |
| ---- | ---- | ------------ |
| `compose_trust.<env>.yml` | **Base stack** — `trust-api`, `imaging-api`, `data-access-api`, `orthanc`, `omop-db`, plus the Loki/Alloy/Grafana observability trio | Always (`COMMON_COMPOSE_FILE`) |
| `compose_trust.<env>.nvflare.yml` / `compose_trust.<env>.flower.yml` | FL client overlay for the FLARE / Flower backend | Always; `FL_BACKEND` picks one (`FL_BACKEND_COMPOSE_FILE`) |
| `compose_trust.<env>.gpu.yml` | NVIDIA device reservation for the fl-client | Only when the kit sets `NUM_AVAILABLE_GPUS > 0` (`GPU_OVERRIDE`). Never applied by `up-trust-ec2` — the EC2 test host is GPU-less |
| `compose_trust.<env>.monailabel.yml` | Optional MONAI Label server for AI-assisted annotation in the XNAT OHIF viewer | Only when the kit or the command line sets `MONAI_LABEL=true` (`MONAILABEL_OVERRIDE`) |
| `compose_trust.site-ca.yml` | Mounts the host's CA bundle read-only into `trust-api` and points `SSL_CERT_FILE` at it, for a site whose proxy re-signs HTTPS with its own CA | Only when the kit sets `SITE_CA_BUNDLE` (`SITE_CA_OVERRIDE`, part of `DOCKER_COMPOSE_CMD`). One file for development and production |
| `compose_trust-1_override.yml` | Publishes the trust APIs on host ports | Dev only, and only for the trust holding FL slot `Trust_1` (`TRUST_OVERRIDE`) — the override binds one fixed port set, so exactly one trust can claim it |
| `compose_trust.development.debug.override.yml` | debugpy ports + `DEBUG` env on the three APIs | `make -C trust debug-trust-api` / `debug-imaging-api` / `debug-data-access-api`. **Dev only**: there is no `prod` variant and the filename is hardcoded rather than `<env>`-interpolated, so these targets do not work when `HUB` is set |
| `compose.test.yml` | Integration-test stack (`omop-db-test` + `data-access-api-test`) | Testcontainers from pytest, and CI (`test_trust_{trust_api,data_access_api}.yml`). Not part of any `make up` path |

Dev pulls repo-built images from GHCR by default (`pull_policy: always`); `BUILD=true` rebuilds from the
`build:` blocks instead. Production is images-only, with no source bind-mounts.

## Location and relative paths

A compose file belongs next to the source tree whose images it builds — the same rule that puts
`fl-services/<backend>/compose.dev.yml` and `trust/xnat/docker-compose-stack.yml` where they are. They have
never lived under the repo-root `deploy/` (moved into `trust/deploy/compose/` by FLIP#1438).

**The relative paths inside them (`./trust-api`, `./observability/`, `./omop-db/volumes/`, …) resolve from
`trust/`, not from `trust/deploy/compose/` where the files sit.** That works because every caller passes `--project-directory`:

```bash
# trust/Makefile
docker compose --env-file <kit> --project-directory . -f deploy/compose/compose_trust.<env>.yml ...

# trust/<service>/Makefile
docker compose --project-directory .. -f ../deploy/compose/compose_trust.development.yml ...
```

If a build context looks off by a directory level or two, **the fix is the `--project-directory` flag on
the caller, not rewriting `./X` to `../X` in these files.** Rewriting them would break every other caller.

`compose.test.yml` is the one exception: Testcontainers runs it with the context set to `trust/deploy/compose/`, so
its paths are genuinely two levels up (`../../trust-api`, `../../data-access-api`, `../../observability`).

## Networks

**Neither the trust stack nor the hub stack creates these networks.** Both declare them `external: true`,
so both *fail* on a missing network rather than creating one. `make -C trust create-networks` creates the
hub-shared networks, and in development the two dev trusts' networks too (the repo-root `make create-networks`
forwards to it). The loaded kit's own trust network, on a deployed host or on slot 3 or above, comes from
`create-trust-network`. `up-trust` runs both first:

| Network | Created by | Carries |
| ------- | ---------- | ------- |
| `${TRUST_NETWORK_NAME}` (`flip-trust-network` deployed, `deploy_trust-network-<N>` in development) | `create-trust-network`; `create-networks-trust-1` / `-2` in development | this trust's own services and its XNAT (a bridge, on the kit's `TRUST_NETWORK_SUBNET` when set) |
| `deploy_central-hub-trust-apis-network` | `create-networks-core` | trust-api ↔ flip-api |
| `deploy_fl-net-1`, `deploy_fl-net-2` | `create-networks-core` | fl-client ↔ fl-server (FL data plane) |

One more network is the trust project's own and is created by compose, not by `create-networks`:
`<trust project>_fl-clients` (`flip-trust_fl-clients` deployed, `trust<N>_fl-clients` in development). The
fl-client sits on it **instead of** the trust network, beside imaging-api and data-access-api, the only two
trust services it calls. Training code runs in the fl-client, and on the trust network it could reach every
trust service, Orthanc's and XNAT's unauthenticated DICOM ports among them (FLIP-SR-102).
`scripts/tests/test_fl_client_network.py` holds the membership to those three.

So if you hit `network deploy_fl-net-1 declared as external, but could not be found`, the fix is
`make -C trust create-networks` — starting the hub stack cannot help, and a remote trust operator has no
hub compose on the host at all.

Every hub-shared network is named `<hub compose project>_<name>`: `deploy_…` by default, or
`<instance>-deploy_…` when `FLIP_INSTANCE` is set. Both stacks pin that exact name with `name:`, because an
external network is matched by its literal name and is never scoped to the project joining it. A trust is a
separate Compose project and cannot derive the hub's network names from its own, which is why the rule
(and the instance prefix) is spelled out on both sides.

The two axes are numbered differently and are **not** parallel: `deploy_fl-net-<N>` is numbered by FL net,
`deploy_trust-network-<N>` (development) by the trust's FL kit slot. A dev trust on slot 2 training on FL net 1 sits
on `deploy_trust-network-2` and `deploy_fl-net-1` at once; a deployed trust's network is `flip-trust-network` whatever
its slot.

Note the FL data plane carries **no hub API**: `flip-api` is deliberately absent from `deploy_fl-net-<N>`,
so an fl-client — which holds no Central Hub credential by design — has no route to it. The fl-server
reaches `flip-api` over the hub-internal network instead.
