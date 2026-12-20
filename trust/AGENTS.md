# AGENTS.md — Trust Services

## Architecture

Trust services run at each healthcare institution (cloud EC2 or on-prem). All trust communication is outbound — trusts poll the Central Hub; no inbound ports needed.

| Service | Port | Purpose |
| --------- | ------ | --------- |
| trust-api | 8020 | API gateway, polls hub for tasks, orchestrates trust |
| imaging-api | 8001 | DICOM image retrieval from PACS |
| data-access-api | 8010 | OMOP database queries for cohort analysis |
| fl-client | — | FL participant (connects outbound to FL server via NLB) |
| omop-db | 5432 | Mocked OMOP patient database (PostgreSQL); dir also holds the image build source + populate tooling (#834, see `omop-db/AGENTS.md`) and the `seed-omop` loader (#1100) |
| orthanc | 8042 | Mocked DICOM PACS server (UI/REST behind HTTP basic auth — kit file's `ORTHANC_USERNAME`/`ORTHANC_PASSWORD`; DICOM port 4242 is internal to the trust network and not bound to the host). Its UI is HTTPS through `web-proxy` on `PACS_UI_PORT`; its own HTTP only on the host's loopback, `PACS_LOOPBACK_PORT` (FLIP#2549) |
| xnat | 8104/8105 | Mocked neuroimaging platform. `XNAT_PORT` (8104) is the **DICOM SCP receiver** port; `XNAT_WEB_PORT` (8105) is the web UI, HTTPS from `web-proxy` (FLIP#2524, #2549: the site's certificate from the kit's `WEB_TLS_CERT_FILE`/`WEB_TLS_KEY_FILE`, else a self-signed one under the trust's own CA, `xnat-data/tls/ca.crt`); xnat-web's plain HTTP is only on the host's loopback, `XNAT_LOOPBACK_PORT` (web port + 10000), for XNAT's jobs and local tools. The web UI is host-published; the receiver only when `PACS_HOST` names a real PACS, so it can C-STORE back in (`docker-compose-stack.real-pacs.yml`, FLIP#1142). The two must differ on every kit; the deploy refuses a collision (FLIP#993) |
| observability | 3000/3100 | Grafana + Loki monitoring stack |

## Kit file structure

Each `trust/.env.<CODE>.<env>` carries the trust's host-local profile,
trust-local credentials, and kit credentials. **Hub-shared vars have one source
per environment** — there is no copy to drift:

- **Dev:** the kit's Hub-shared block is **commented out** (inert). The values
  are inherited from the hub's `.env.development` (the single source) —
  `trust/Makefile` `-include`s it (dev only) and the root `make up` also exports
  it. So you edit a hub-shared var (e.g. `DOCKER_FL_TAG`, `AES_KEY_BASE64`) in
  `.env.development` and `make up`; no re-register, no stale kit copy.
- **Prod:** the kit carries the Hub-shared block **live** — a remote operator
  has no hub `.env`, so the kit is their only source. `trust/Makefile` stays
  kit-only in prod (no hub `.env` include); a stale/missing value fails loud.

Four sections, in order (the dev `.env.<CODE>.development.example` templates show
the commented dev form):

| Section | Owner | Touched by |
|---------|-------|-----------|
| Host-local profile | Operator | hand-edit (ports, bind dirs, optional `FLIP_UID`/`FLIP_GID` to run the containers as the operator, optional `FL_SITE_PRIVACY_*` site privacy policy) |
| Trust-local credentials | Operator | hand-edit (passwords, service URLs) |
| Hub-shared (managed) | Hub admin | `register-trust KIT=<CODE>` (live in prod, commented in dev; on a deployed hub `register-trusts` fills it from `.env.<hub>`) / `sync-trust-kit KIT=<CODE>` (prod refresh) / `install-kit` (a kit downloaded from the UI) |
| Kit credentials (managed) | Hub | `register-trust` — write-once; `rotate-trust-keys` or `install-kit` with a full kit replaces them; hub keeps only the hash |

The Hub-shared block is delimited by a sentinel comment
(`# ── Hub-shared (managed by register-trust / sync-trust-kits — do not edit) ──`)
that `trust/deploy/scripts/trust_kit_lib.py` defines once (`SENTINEL`); `distribute_trust_kits.py` and
`sync_trust_kit.py` both write through its `write_kit`. The exact key set is the `HUB_SHARED_ENV_KEYS` tuple in
`flip-api/src/flip_api/scripts/register_trust.py` (`AES_KEY_BASE64`,
`CENTRAL_HUB_API_URL`, `TRUST_API_KEY_HEADER`, `FL_BACKEND`,
`FLOWER_KIT_DATE`, `FLARE_KIT_DATE`, `DOCKER_TAG`, `DOCKER_FL_TAG`,
`NLB_SUBDOMAIN`, `FL_SERVER_PORT`, `FL_EDGE_PORT`). The site-local `FL_EDGE_PORT_OVERRIDE` (never written by hub
tooling) beats `FL_EDGE_PORT` for the port the trust dials (FLIP#2051). No registry: a deployed trust pulls from
`ghcr.io/londonaicentre/` whatever an older kit says, as an LZA hub's registry is an ECR cache no site can log in to (FLIP#1480).
`UPLOADED_FEDERATED_DATA_BUCKET` is hub-only (flip-api's; no FL image reads
it); `DOCKER_FL_CLIENT_NAME` is derived from `FL_BACKEND` by
`deploy/fl_backend.mk` (trust/Makefile includes it).

`make sync-trust-kit KIT=<CODE> HUB=<env>` refreshes the Hub-shared block in
`trust/.env.<CODE>.<env>` from the admin's local `$(MAIN_ENV_FILE)` without
rotating credentials. Implemented by `trust/deploy/scripts/sync_trust_kit.py` (uv
PEP 723 script — stdlib only, no docker/jq/ECS round-trip). Works
identically across dev/stag/prod — the root Makefile's `include
$(MAIN_ENV_FILE)` + `export` populates os.environ before the script
runs, so `HUB=prod` simply selects which env file to read. Run after
rotating `AES_KEY_BASE64`, bumping `DOCKER_TAG`, switching `FL_BACKEND`,
etc., then re-transmit the refreshed kit file to the remote operator
(out-of-band, same as initial distribution — SCP-via-SSM for EC2;
encrypted channel for on-prem).

For the on-prem flow, the admin scaffolds and fills the kit on their
workstation (prod AWS creds required):

1. `make new-trust TRUST_CODE=<CODE> TRUST_NAME="..." HUB=prod`
   — scaffolds `trust/.env.<CODE>.prod` from the base template
   (`trust/.env.example`).
2. `make -C deploy/aws register-trusts KIT=<CODE> HUB=prod` — registers
   on the prod hub, fills the Kit credentials and fills the Hub-shared block from
   `.env.prod`. `make sync-trust-kit KIT=<CODE> HUB=prod` is only for a later refresh,
   or to finish a run whose sync step failed after registering.

Then `make -C deploy/aws package-onprem-trust-kit KIT=<CODE> HUB=prod`
tarballs the populated kit file as-is, as `.env.<CODE>.prod`, + the operator's
slice of the FL participant kit S3 bucket (its `FL_KIT_SLOT`'s) into
`deploy/aws/build/trust-kits/flip-trust-kit-<slot>-<date>.tar.gz`.
The packager does NOT edit the kit file.

The operator extracts, copies `.env.<CODE>.prod` into their checkout,
edits only the Host-local profile (sets `FL_KIT_DIR`, ports/dirs) and rotates
the Trust-local passwords, runs `make onboard-onprem-trust KIT=<CODE>`
for the readiness checklist (kit present, swarm active — the swarm check queries
the docker daemon, and warns when 2377/7946 listen beyond loopback, read from
/proc/net (FLIP#2506); Hub-shared + Kit credentials populated; the hub API, the
FL endpoint and the image registries reachable from the host (FLIP#1726: probed before
anything starts, FAIL / FAIL / WARN, wording is "reachable from this host" only); FL_KIT_DIR
exists + has the expected files), then `make up-onprem-trust KIT=<CODE>` (both default to `HUB=prod`).
Both need only Docker socket access plus bind-mount dirs owned by the container uids (the
on-prem guide's "Access the operator needs", FLIP#1723); nothing in the Makefiles calls sudo. A
host provisioned by the on-prem playbook deliberately leaves the login user out of the docker
group (root-equivalent), so there the operator prefixes `sudo -E`; the checklist then prints the same prefix for
the next step (`SUDO_USER` set). Setting a bind mount's owner to a container's uid needs root,
so bring-up only checks it: a non-root operator needs `make -C trust prepare-host-dirs KIT=<CODE>`
run once, as root, by whoever prepares the host (it creates every mount source with its owner and
deletes nothing), and `xnat-reset` then deletes nothing either, refusing a tree that holds files.
Only development keeps a throwaway-container fallback, on the developer's own machine; a remote
DOCKER_CONTEXT (EC2) still prepares the membership store through the remote daemon. A kit that sets
`FLIP_UID`/`FLIP_GID` to the operator's own ids needs neither step (FLIP#1731): every bind-mount
writer runs as them (prod compose `user: "${FLIP_UID:-<image uid>}:${FLIP_GID:-<image gid>}"`,
the same defaults as `deploy/portable.mk`'s `API_UID`/`ORTHANC_UID`/`XNAT_CONTAINER_UID`, which
the ownership guards read), so the operator's own `mkdir` is enough and `xnat-reset` provisions the
XNAT tree itself, as in development. The root `register-trust` writes the operator's ids into every
development kit it seeds, unless they have passwordless sudo, so the dev XNAT reset that every
`make up` runs needs no password (FLIP#2487). xnat-db alone keeps its
root entrypoint (every existing site's database is uid 70's, the image's `postgres`, and it re-owns its data dir to it), so
`xnat-prepare-dirs` creates but never re-owns `xnat-db-data` (on a live site `xnat-web-dirs`, run by
`upgrade-trust` and `upgrade-xnat`, creates the xnat-web mount sources an older install lacks), and XNAT's Container Service jobs run as
`FLIP_UID` too (`XNAT_CS_CONTAINER_USER`, written into the Docker backend by `configure-dcm2niix.sh`), or
dcm2niix could not read the 640 files xnat-web archives. `FLIP_UID` is a first-install choice:
`_upgrade-trust-apply` refuses a kit whose `FLIP_UID` differs from the owner of the data dirs (unset, the Orthanc dir's 999, so clearing it is caught too). A second
install on the same tree needs one root `rm -rf` of `XNAT_DATA_DIR` (xnat-db's data is uid 70's). The images' runtime-written paths are
world-writable with the sticky bit for that uid (`scripts/tests/test_container_identity.py`
pins both the defaults and those lines).

## Key Files

| File | Purpose |
|------|---------|
| `Makefile` | Trust stack orchestration (parameterized `up-trust KIT=<name>`) |
| `deploy/README.md` | Compose file matrix, the `--project-directory` rule these files depend on, and the external networks they join |
| `deploy/helm/` | The same trust stack as Helm chart `flip-trust` for Kubernetes (chart, Makefile, `sync_k8s_kit.py`, tests) |
| `deploy/ansible/onprem.yml` | Ansible play that provisions a site-owned Ubuntu host for the compose stack by composing `deploy/ansible/roles/` (the same roles `deploy/ansible/aws-ec2-host.yml` composes for an EC2 node: packages, Docker with no docker-group grant, `/opt/flip` dirs with the uid rules, pre-created FL kit tree, observability config; no data play — the stores are seeded at `up-trust`). Driven by `make -C deploy/aws provision-local-trust KIT=<CODE> HUB=<hub>`, which needs the hub env file the AWS Makefile parses at load — the known exception to "providers = Terraform only" |
| `deploy/ansible/roles/` | The trust-host roles themselves, one per concern, with a README of what each varies by host type. `flip_fl_kit/tasks/s3.yml` carries the FLIP#965 kit-staging guards that `deploy/ansible/tests/test_fl_kit_s3_staging.py` pins |
| `deploy/compose/compose_trust.development.yml` | Dev Docker Compose (pulls repo-built services from GHCR by default via `pull_policy: always`; `BUILD=true` rebuilds from the `build:` block instead; `trust/xnat` then builds the XNAT images and deploys them at `:dev`, or a command-line `XNAT_TAG`) |
| `deploy/compose/compose_trust.prod.yml` | Prod Docker Compose (GHCR images; declares the `trust-local-{loki,grafana}-data` named volumes as defaults) |
| `deploy/mirror-images.manifest` | The third-party images a trust runs (Grafana, Loki, Alloy, XNAT's socket proxy, the chart's uv and busybox helpers) and their digests; `scripts/mirror_images.sh` copies them into `ghcr.io/londonaicentre/mirror/` and the compose files, the chart and the Ansible roles pin them from it (FLIP#1721) |
| `deploy/compose/compose_trust.{env}.{flower\|nvflare}.yml` | FL backend variants |
| `deploy/compose/compose_trust.{env}.gpu.yml` | GPU passthrough overlay — added by `up-trust` / `up-fl-clients-kit` via `GPU_OVERRIDE` only when the kit's `NUM_AVAILABLE_GPUS > 0`; reserves host NVIDIA GPU(s) for the fl-client. `up-trust-ec2` never applies it (the EC2 t3.xlarge is GPU-less, so the fl-client is CPU-only there regardless of the kit) |
| `deploy/compose/compose_trust.{env}.monailabel.yml` | Optional MONAI Label server (AI-assisted annotation in the XNAT OHIF viewer) — added by `up-trust` / `build` via `MONAILABEL_OVERRIDE` only when the kit (or CLI) sets `MONAI_LABEL=true`. Requires `NUM_AVAILABLE_GPUS > 0`; `up-trust` refuses otherwise. Dev builds from `trust/monailabel/`; production pulls `ghcr.io/londonaicentre/monailabel:${DOCKER_TAG}` (published by `docker_build_monailabel.yml`) (the OHIF viewer plugin it registers through ships by default in every mode). Bind-mounts the trust's XNAT archive read-only at the path `MONAI_LABEL_XNAT_ARCHIVE_DIR` resolves to — anchored at `xnat/` because the kit's `XNAT_DATA_DIR` is written relative to `trust/xnat/`. Publishes no port of its own: `web-proxy` serves it over HTTPS on `MONAI_LABEL_PORT` (`xnat/docker-compose-stack.monailabel.yml`, FLIP#2549), on `MONAI_LABEL_BIND_HOST` (default `127.0.0.1`) — the API is unauthenticated and holds the XNAT service account, so it is loopback-only until an operator sets that to a firewalled interface. `MONAI_LABEL=true` **also** gates `configure-export-mask.sh` in `xnat/Makefile`'s `xnat-configure` (the DICOM-SEG → NIfTI converter command + its site-wide subscription); enabling MONAI Label on an already-running trust needs an `xnat-configure` re-run: `make -C trust/xnat xnat-configure KIT=<CODE> HUB=<env> XNAT_PROJECT=flip-xnat` on a deployed trust (without `HUB=` its kit is not read, so `MONAI_LABEL` stays false and export_mask is skipped; `upgrade-trust` re-runs it too), `KIT=<CODE> XNAT_PROJECT=xnat<N>` in development (`<N>` the FL kit slot number). `up-trust-ec2` refuses `MONAI_LABEL=true` outright (no GPU on the t3.xlarge). See [README.md](README.md#monai-label-optional) |
| `deploy/compose/compose_trust.site-ca.yml` | Site CA overlay: the kit's `SITE_CA_BUNDLE` (the host's CA bundle, for a proxy that re-signs HTTPS) mounted read-only into trust-api, the one container that calls the hub. Added by `SITE_CA_OVERRIDE` inside `DOCKER_COMPOSE_CMD`, so every verb and `check-node`'s drift render carry it. Compose only (FLIP#2316) |
| `deploy/compose/compose_trust.snowflake-omop.yml` | Snowflake OMOP overlay (FLIP#2355): for a kit with `OMOP_BACKEND=snowflake` it gives data-access-api the `SNOWFLAKE_*` settings and the kit's `SNOWFLAKE_PRIVATE_KEY_FILE` or `SNOWFLAKE_PAT_FILE` as a read-only mount, tells trust-api to probe `/health/omop`, and puts omop-db behind a profile nothing enables. Added by `OMOP_OVERRIDE` inside `DOCKER_COMPOSE_CMD`; `LOCAL_OMOP` is empty on such a trust, and the targets that work on omop-db (`wait-omop-db`, `omop-db-roles`, `seed-omop`, `unseed-omop`, `remove-stray-studies`) refuse by it |
| `deploy/compose/compose_trust.external-omop.yml` | External OMOP overlay (FLIP#2604): for a kit with `OMOP_EXTERNAL_HOST` (Azure Database for PostgreSQL, Amazon RDS, a server of the site's own) it points data-access-api there with `sslmode` `OMOP_EXTERNAL_SSLMODE` (default `verify-full`), tells trust-api to probe `/health/omop`, and puts omop-db behind a profile nothing enables. Added by `OMOP_OVERRIDE`, as the Snowflake one is; a kit that sets both is refused. The bring-up verbs then end with `check-omop`. A test trust's empty database is filled first by `make prepare-omop`, with an admin login the kit never holds (`OMOP_ADMIN_ENV_FILE`); refused with `TRUST_DATA_SEED=false` |
| `deploy/compose/compose_trust-1_override.yml` | Dev trust-1 host-port bindings |
| `.env.<CODE>.<env>` | Per-trust kit file, e.g. `.env.GSTT.development`, `.env.<CODE>.prod` (TRUST_API_KEY, TRUST_INTERNAL_SERVICE_KEY, FL_KIT_SLOT, FL_KIT_SLOT_NUMBER, EXPECTED_TRUST_ID, host-local ports/dirs, **FL_KIT_DIR** — root of the FL participant kit, default `/opt/flip/fl-kit` matching the Ansible-staged EC2 path; **FLIP_DATA_ROOT** — one absolute directory per trust (`deploy/data_root.mk`, FLIP#2113) under which each store the kit leaves unset defaults: `omop`, `orthanc`, `xnat`, `images`, `cohort-snapshots` on Compose, `omop-vocab` on Helm; in development a kit that names no root gets `trust/data/<CODE>` in the checkout; on Helm `fl-kit` under the root wins even over a set `FL_KIT_DIR` (both read only with `KIT=`); it moves no data, the checklist's *Data root* row fails a store it would leave behind or a root two kits share, and the EC2 root refuses it); gitignored. Templates: per-trust dev examples `.env.GSTT.development.example` / `.env.KCH.development.example`; the generic scaffold base `.env.example`, consumed by `make new-trust`. Same kit-file schema everywhere — `make -C trust up-trust KIT=<CODE> HUB=<env>` is the only dispatch |

On Kubernetes the trust's per-trust keys reach the cluster twice: `patch-kit-secrets`
patches them into the chart Secret (field manager `kubectl-patch`) and the chart templates
the same keys from the generated `values-secrets.yaml`. Helm 4 applies server-side, so the
two must agree or `helm upgrade` is refused with `conflict with "kubectl-patch"`, a
refusal that protects the live credentials. `sync_k8s_kit.align_values_secrets` keeps them
in step; never pass `--force-conflicts` or `--take-ownership` to work around it, and never
server-side-apply a subset of that Secret (it prunes the keys it does not list).
The kit-file token is `HUB` itself (`prod` / `stag`, unset = `development`). The chart Makefile
resolves the kit file through `deploy/env_mode.mk`'s `kit_file` and passes it to the preflight script (`KIT_FILE`) and `sync_k8s_kit.py` (`--kit-file`).

## Commands (from `trust/`)

```bash
make help                      # A site operator's verbs: install, run, data, XNAT upgrade, governance (FLIP#2320)
make up                        # Start the shipped dev trust stacks (GSTT + KCH)
make down                      # Stop all trusts
make up-trust KIT=GSTT         # Start one trust stack (also brings up its XNAT)
make down-trust KIT=GSTT       # Stop one trust stack
make reset-data               # Dev only, run by the root `make reset`: stop every trust with its volumes and delete its OMOP, PACS, XNAT, image and snapshot dirs, without sudo (remove_trees in deploy/portable.mk; kits kept)
make onboard-onprem-trust KIT=<CODE> HUB=<env>  # Read-only readiness check using this Makefile's resolved KIT_FILE; root on-prem wrappers default HUB=prod
make install-kit FILE=<path> [HUB=stag] [KIT=<CODE>] [DELETE=1]  # Install a kit downloaded from the FLIP UI: creates or updates trust/.env.<CODE>.<hub> (CODE from the kit, checked against KIT when given; HUB defaults to prod) and stages the FL files in its FL_KIT_DIR; prompts for the passphrase. FL_KIT_OUT=<dir> writes the FL files there instead, for a platform that stages them itself (FLIP#2300)
make restart-trust KIT=GSTT    # Restart one trust stack (down + up-trust — first-install semantics, resets XNAT; on a deployed trust whose XNAT holds data it refuses unless RESET_XNAT=1, FLIP#2286)
make upgrade-trust KIT=<CODE> HUB=<env> [TAG=vX.Y.Z] [FORCE=1] [YES=1]  # Move a LIVE trust to a release, data intact (FLIP#1204): resolver pins the kit, pull, recreate what changed, upgrade-xnat in place; a node still on a swarm overlay trust network moves to a bridge (trust-network-to-bridge, FLIP#2356). Never up-trust/restart-trust for this
make up-trust-ec2 KIT=GSTT     # Start one trust stack on a cloud EC2 host
make up-trust KIT=<CODE> HUB=prod  # Start a trust pointing at a remote hub (needs Docker socket access; playbook-provisioned hosts: prefix sudo -E)
make tests                     # Run tests on all 3 API services
make build                     # Build all trust Docker images
make create-networks           # Create the Docker networks (all bridges; the trust networks too, FLIP#2356)
make ensure-seeded KIT=GSTT [PROJECTS="…"]  # What up-trust runs after compose up: seed each store that is still empty (#1187, #2111), unless the kit says TRUST_DATA_SEED=false
make seed KIT=GSTT PROJECTS="cxr_project"  # Seed a RUNNING trust unconditionally: OMOP rows + DICOMs by source_trust (#1100), from the published tag
make seed-trusts PROJECTS="…"  # Both dev trusts; seed-omop / seed-orthanc for one half; CLEAR=1, DRY_RUN=1 on the PACS half
make seed-omop KIT=GSTT PROJECTS=brain_mri_project CANONICAL_DIR=/abs/canonical   # local tables instead of the tag (#1221); CLEAN=all = wipe every project first
make seed-orthanc KIT=GSTT PROJECTS=brain_mri_project DICOM_SOURCE=/abs/dicom TABLES_DIR=/abs/canonical  # a regenerated DICOM tree (spleen, brain_mri: never published)
                               # …both wrapped by `make -C fl-tutorials seed-spleen|seed-brain-mri KIT=<CODE>`
make unseed KIT=GSTT PROJECTS=spleen_project HF_TRUST_DATA_REVISION=20260911  # take a project OUT (rows by its person ids, studies by its accessions, as those tables name them) — the move off a re-cut project; other projects untouched
make unseed KIT=GSTT PROJECTS=… DRY_RUN=1  # counts the PACS half and skips the OMOP half, which has no dry run
make seed KIT=GSTT SOURCE_TRUST=1  # Override the OMOP partition; defaults to the FL kit slot wrapped round the two partitions (slot 3 gets 1), which is a convention, not an invariant (see README "Which partition a trust is seeded with")
make publish-trust-data VERSION=<tag> [OMOP_CSV=… DICOM=… CARD=… DELETE=…]  # ONE commit on londonaicentre/trust-data + ONE tag; then bump trust/.data_version (the single pin, OMOP + Orthanc) and commit the trust/.data_manifest.json it writes. DELETE= retires a file from main (earlier tags keep it)
make test-trust-data-tools  # publisher + Makefile pytest (tests/, ensure-seeded among them) + ruff, and shellcheck over seed_trust.sh
make check-governance KIT=GSTT   # Validate the trust's governance document — both halves, on the host's Python (no project sync), starts nothing
make omop-db-roles KIT=GSTT      # Re-apply the OMOP read-only role's grants in the RUNNING omop-db from the script its image ships; upgrade-trust runs it after the recreate (the postgres entrypoint only runs it at first initdb)
make reload-governance KIT=GSTT  # Re-apply an edited governance document to a LIVE trust: recreates data-access-api (+ on FLARE fl-governance-init, fl-client-init and the fl-clients), then checks the service logs the document's digest; touches no data
make reconvert-nifti KIT=GSTT [PROJECT="<id> ..."] [LAUNCH=1] [WAIT=<min>] [MAX_ATTEMPTS=<n>] [RELAUNCH_UNFINISHED=1]  # Convert archived scans with DICOM and no NIfTI by Container Service bulk launch, in imaging-api's container; report only without LAUNCH (deploy/helm/TROUBLESHOOTING.md §2.3e)
```

## Trust registration and key setup

```bash
make new-trust TRUST_CODE=<CODE> TRUST_NAME="..."  # Scaffold trust/.env.<CODE>.<env>
make register-trusts                  # Register the shipped dev roster (trust/.env.*.development.example)
make register-trust KIT=<CODE>        # Register one trust + fill its kit (creds + hub-shared block)
make rotate-trust-keys KIT=<CODE>     # Reissue one trust's api + internal-service keys; staged (old key works until first use of the new one), REVOKE_OLD=1 cuts it off at once
make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>  # Compose site only: rotate TRUST_INTERNAL_SERVICE_KEY alone (the hub never checks it)
make sync-trust-kit KIT=<CODE> HUB=<env>   # Rotation only: refresh hub-shared values in trust/.env.<CODE>.<env>
make sync-trust-kits                  # Refresh every locally-present kit file
```

Per-trust lifecycle, run from `trust/` (KIT handling differs per target: `down-fl-clients` loops over every registered kit; `down-fl-clients-kit` and `down-trust-ec2` require `KIT=<CODE>`):

```bash
make -C trust prepare-artifacts        # Download the dev XNAT plugins from upstream, checksum-pinned in trust/xnat/artifacts.manifest (no AWS; ARTIFACTS_DIR=<dir> offline). a development `make up` runs it, keeping every file that already matches (#1292, #2492)
make -C trust install-kit FILE=<downloaded kit> [HUB=stag] [KIT=<CODE>] [DELETE=1]  # Install a kit downloaded from the FLIP UI on a Compose trust host (FLIP#1852): prompts for the passphrase, creates or updates trust/.env.<CODE>.<hub> (HUB defaults to prod), stages the FL files in its FL_KIT_DIR. An update kit never touches the trust's keys, site-local lines or DOCKER_TAG/DOCKER_FL_TAG
make -C trust/deploy/helm install-kit FILE=<downloaded kit> KIT=<CODE> HUB=<env> KUBE_CONTEXT=<ctx> [KIT_SOURCE=secret]  # The same on a Kubernetes trust (FLIP#2300): the kit file, then the FL files onto the node (stage-kit) or into the kit Secret (kit-secret); on a running trust follow it with `restart-fl-clients`, since a running client's mounts of a re-staged kit are empty. AKS/EKS: `make join FILE=…` in the cluster's root; Azure VM: `make kit-upload-ui FILE=…`, then `join`; EC2 root: `make install-kit FILE=…` before `plan` (kit file with no store path and no FLIP_DATA_ROOT, so compose's defaults apply), then `make stage-kit FILE=…`
make -C trust prepare-host-dirs KIT=<CODE> HUB=prod  # As ROOT, once, by whoever prepares an on-prem host: every bind-mount source with its container uid, and the unpacked FL kit to its client's uid, owner-only (#1964), deletes nothing; bring-up only checks ownership (#1723). A kit whose FLIP_UID/FLIP_GID are the operator's ids needs neither: its containers run as them (#1731)
make -C trust down-fl-clients          # Stop + remove FL client containers for every registered kit, rest of the stack stays up
make -C trust down-fl-clients-kit KIT=<CODE>  # Same, one kit
make -C trust down-trust-ec2 KIT=<CODE>       # Stop trust services + XNAT on an EC2-hosted trust
make -C trust check-governance KIT=<CODE>   # Validate the trust's governance document (FLIP#1259) — both halves, host Python, starts nothing
make -C trust omop-db-roles KIT=<CODE>      # Re-apply the OMOP read-only role's grants in a RUNNING omop-db from the script its image ships (upgrade-trust runs it; the chart's postStart hook is the Kubernetes equivalent)
make -C trust reload-governance KIT=<CODE>  # Apply an edited document to a LIVE trust: data-access-api (+ FLARE clients), checks the logged digest
make -C trust reconvert-nifti KIT=<CODE> [PROJECT="<id> ..."] [LAUNCH=1] [WAIT=<min>] [MAX_ATTEMPTS=<n>] [RELAUNCH_UNFINISHED=1]  # Convert archived scans with DICOM and no NIfTI by Container Service bulk launch; report only without LAUNCH (trust/deploy/helm/TROUBLESHOOTING.md §2.3e)
make -C trust/deploy/helm sync-project-studies [PROJECTS="<id> ..."] [FL_NET=net-1]  # Not needed since v0.16: NVFLARE job pods build each project's study entry at launch; writes only the operator's study file (FLIP#1678)
make -C trust/deploy/helm upgrade-agent-tick [DRY_RUN=1]  # Auto-upgrade trusts: one agent tick now, from the trust's own CronJob; DRY_RUN=1 prints the decision only (FLIP#2173)
```

## Environment

- In production all runtime config comes from the kit file (`trust/.env.<CODE>.<env>`): neither `trust/Makefile` nor `trust/xnat/Makefile` includes a hub `.env.*`. In dev, `trust/Makefile` also `-include`s `../$(MAIN_ENV_FILE)` for the Hub-shared values (see *Kit file structure*). `HUB` also selects the compose-file suffix (`development` / `prod`: `stag` and `prod` both run the prod compose).
- Trust identity: `TRUST_API_KEY` (per-trust, from the kit file `trust/.env.<CODE>.<env>`); optional `EXPECTED_TRUST_ID` self-check. The hub identifies the trust by API key alone.
- Encryption: `AES_KEY_BASE64` for trust-to-hub payload encryption (hub-shared; synced into the kit file).
- `TRUST_BIND_ADDRESS` (kit file, optional): the address the trust composes publish their host ports on — Grafana, omop-db and the three trust APIs. Orthanc's own HTTP is always on loopback (`PACS_LOOPBACK_PORT`), and its UI is web-proxy's, on `PACS_UI_BIND_HOST`. Default `127.0.0.1`: a trust host promises no inbound, so operators reach these over an SSH tunnel. Loki's port ignores it and is always on loopback, since Loki has no authentication. `make new-trust` mints every Trust-local password (`TRUST_LOCAL_PASSWORD_KEYS`, one list in `trust_kit_lib.py`) and the readiness checklist refuses a deployed kit (`HUB=stag|prod`, whatever the file is called) that still carries a template value.
- `XNAT_ADMIN_PASSWORD` / `XNAT_SERVICE_PASSWORD` (FLIP#1413): every kit carries its own, like the XNAT stack passwords. The templates hold the `<run-make-generate-xnat-credentials>` placeholder; `make register-trust` / `generate-xnat-credentials` mint them in a dev kit (also over the `admin`/`flip` the templates shipped before), `make new-trust` and `install-kit` in a deployed one, and `selftest_kit.py` in the self-test kit. `FORCE=1` never rotates these two, because the administrator's password must change in XNAT first. `require_xnat_passwords` (`trust/xnat/Makefile`) refuses the placeholder and the old values, and so does the readiness checklist's *Trust-local passwords* row on a deployed kit (`FORMER_TEMPLATE_PASSWORDS` in `onboard_onprem_trust.py`, since the old values no longer match the template). An XNAT still on the old admin password is moved onto the kit's by `configure-xnat.sh`, once, after the kit's password is refused for both accounts. The dev demo scripts read each XNAT's admin password from the dev kit whose `XNAT_WEB_PORT` it publishes (`kit_admin_password` in `flip-api/tests/xnat_seg_upload.py`).
- `TRUST_NETWORK_SUBNET` (kit file, optional, Compose only): the address range of the trust's own bridge network, which its services and its XNAT share (`flip-trust-network`, Compose projects `flip-trust` and `flip-xnat`, on a deployed host; `deploy_trust-network-<N>`, `trust<N>` and `xnat<N>` in development, where two trusts share a host; all named in `deploy/instance.mk`), e.g. `172.31.0.0/16`, for a host whose firewall passes container traffic only from ranges it names. Unset, Docker picks one. `ensure_trust_network` (`deploy/instance.mk`) creates the network with it, refuses an existing bridge on another range (remove the network and start again) and refuses a swarm overlay from before FLIP#2356, which `upgrade-trust` replaces (`trust-network-to-bridge`). The host is still a swarm manager: XNAT's Container Service runs its jobs as one-shot swarm services on the host network, reaching xnat-web through XNAT's `processingUrl` (`XNAT_PROCESSING_URL`, `http://127.0.0.1:${XNAT_LOOPBACK_PORT}`, xnat-web's plain HTTP on the host's loopback).
- Site-enforced FL privacy policy (FLARE only, FLIP#851): `FL_SITE_PRIVACY_POLICY=percentile` (+ optional `FL_SITE_PRIVACY_*` params, see `trust/.env.example`) in the kit's Host-local profile. Rendered into the fl-client's FLARE `local/privacy.json` by `python -m flip.nvflare.site_policy` in the one-shot `fl-client-init` step (Compose service / Helm init container, FLIP#1570), which does every write into the kit but the governance extract below: the client mounts `local/` and `startup/` read-only and checks the render with `--assert-rendered` — composes on top of (runs before) any app-level filter, a job's configuration can't opt out or pick a weaker scope, invalid values fail the fl-client closed. Job code is not isolated from it: every FLARE template runs `"execution_mode": "in_process"`, so job code shares the client process with the filter (FLIP#1572 tracks the fix). Unset = no site policy. Apply with `make -C trust up-fl-clients-kit KIT=<CODE>`.
- Trust governance document (FLIP#1259): one optional TOML file per trust (`trust/governance.<CODE>.toml`, gitignored; worked example `trust/governance.example.toml`), named by `ACCESS_POLICY_FILE` in the kit as a **host** path relative to `trust/` (the bind-mount source; there is no inline form). `[disclosure]`/`[access]` are data-access-api's: `min_cohort_size` may raise `COHORT_QUERY_THRESHOLD`, never lower it; rules are decided order-independently (any matching deny denies, else the strictest matching permit, else — for an action the document mentions — deny); project ids must be UUIDs and `effect` is required. `cohort.dataframe` is the FL client's own training fetch, so denying it stops FL for that project. `[fl_privacy.nvflare]` is the FLARE site policy above as an **alternative** to `FL_SITE_PRIVACY_*` — both set is a FATAL; `[fl_privacy.flower]` is refused (nothing enforces it, FLIP#852) and `check-governance` fails a site privacy section on a Flower trust. The fl-client never mounts the document: the one-shot `fl-governance-init` service (Compose; `governance-extract` init container on Helm) runs `site_policy --extract` into the client's kit `local/` dir, and every `--no-deps` start of the clients must name it and then `fl-client-init`, which renders `privacy.json` from that extract (the client only checks the render, so without it the client refuses to start). data-access-api logs one `[governance] … sha256=…` line at startup, which `reload-governance` checks. Validate and apply to a live trust with `make -C trust check-governance` then `make -C trust reload-governance` — **never** `up-trust`/`restart-trust`, which are first-install verbs that wipe XNAT (refused on a deployed trust whose XNAT holds data, unless `RESET_XNAT=1`, FLIP#2286) and seed any empty data store. Remotely driven trusts (DOCKER_HOST / DOCKER_CONTEXT at ssh:// or tcp://, i.e. EC2) refuse a document. On Kubernetes `sync-kit` validates and embeds it as `governance.document` (`trust/deploy/helm/README.md`).
- The two shipped dev trusts (GSTT, KCH) have separate ports, networks, and data dirs. Their FL kit *slots* are still named `Trust_1` / `Trust_2` — those are the pre-provisioned FL participant-kit identities (cert CN for FLARE, supernode number for Flower), assigned to a trust by the hub at registration. A trust (GSTT) claims a slot (Trust_1); they are different things.

### Keys and the trust roster

- `AES_KEY_BASE64` — the platform-wide key for the hub↔trust payload envelope: AES-256-GCM (base64 of `{"v":1,"kid":"shared","iv","ct"}`; version, kid and a caller-supplied *context* — `task:<task_type>`, `project_id`, `xnat_setup_path` — bound into the tag, so every `encrypt`/`decrypt` call site passes the same `context=` and a payload sealed for one purpose does not open for another). A site older than v0.7.0 still speaks the incompatible AES-CBC format and upgrades together with its hub, by the procedure in `docs/source/deploy-flip/deploy-central-hub.rst`. Must be byte-identical on the hub and every trust container that decrypts (trust-api, imaging-api, data-access-api) and decode to exactly 32 bytes — every `get_aes_key()` refuses a 16- or 24-byte key rather than silently running AES-128/192; a mismatch fails closed as `Invalid payload: failed authentication` on every task (imaging-api / data-access-api answer the FL client with a 400). The envelope is one `utils/encryption.py`, copied to each of the four services and held identical by `scripts/check_encryption_sync.sh`; only `utils/aes_key_source.py` (where the key is read from) differs per service. On stag/prod the hub's copy is what the CI Terraform apply wrote into Secrets Manager from the GitHub environment — reconcile the operator env file from deployed state (`deploy/aws/scripts/reconcile_ci_env.py`), never the other way round. Per-trust keys are the FLIP#845 follow-up.
- A remote trust operator only needs their kit file (`trust/.env.<KIT>`) — no hub `.env.<env>` needed on trust hosts.
  See `trust/README.md` for the standalone-operator quick-start.
- `TRUST_API_KEY` — single per-trust plaintext API key, lives only in that trust's kit file (`trust/.env.<CODE>.<env>`), never on the hub. Minted by `register_trust` on the command-line route, or by the first kit download from the UI (`POST /trust/{trust_id}/kit`, FLIP#1852) for a trust added with Add Trust, which has no keys (`api_key_hash` NULL) until then
- `TRUST_INTERNAL_SERVICE_KEY_HEADER` — HTTP header name for trust-internal service auth, sent by every caller (trust-api, imaging-api, fl-client) on every call to imaging-api or data-access-api. Default `X-Trust-Internal-Service-Key`.
- `TRUST_INTERNAL_SERVICE_KEY` — per-trust plaintext key carried in the trust's kit file (`trust/.env.<CODE>.<env>`), minted with `TRUST_API_KEY` (by `register_trust`, or by the first kit download from the UI). Read by trust-api, imaging-api and data-access-api to authenticate one another inside the trust. The fl-client never holds it: it gets `TRUST_FL_CLIENT_KEY`, a one-way derivative that opens only its job's routes. Each trust uses a distinct key — see the **Trust-internal Service Authentication** section below for the threat model. Per-trust scope: the hub mints it and returns it once, and never stores it.
- Trusts are NOT enumerated in the hub env file. The kit files (`trust/.env.<CODE>.<env>`) ARE the roster: `make new-trust TRUST_CODE=<CODE> TRUST_NAME="..."` scaffolds one, `make register-trust KIT=<CODE>` registers it. A site on a Compose host can instead take its kit from the UI (FLIP#1852): Add Trust, then its Trust Admin (`CAN_MANAGE_TRUST_KIT`) or a hub admin downloads it from the trust card and the host runs `make -C trust install-kit`; the hub stores no kit, passphrase or plaintext key. Every other node type installs the same download (FLIP#2300, commands above), so a site needs nothing from the hub's AWS account.

## XNAT and PACS Environment Variables

- XNAT data accounts (FLIP#2011) — not env vars: imaging-api's download and upload routes sign their XNAT requests as
  `flip_data_<hub project id>`, an account with no site role that is a Member of that one project, never as
  `XNAT_SERVICE_USER` (a site administrator, which serves provisioning). imaging-api creates and converges the accounts
  itself (project creation, and every FLIP project at each start) and derives each password from
  `XNAT_SERVICE_PASSWORD`, so the kit, the deploy targets and the upgrade verbs carry nothing for them. A new data
  route takes its headers from `data_account.data_headers(<hub project id>)`, never from `get_xnat_auth_headers`. See
  `imaging-api/README.md` ("Two XNAT identities").
- `WEB_TLS_CERT_FILE` / `WEB_TLS_KEY_FILE` / `WEB_TLS_HOSTNAMES` / `XNAT_LOOPBACK_PORT` (kit file,
  optional, Compose only; FLIP#2524, renamed from `XNAT_TLS_*` in #2549, which `trust/xnat/Makefile`
  refuses): the web UIs' certificate chain and key, paths on the host that
  `make -C trust/xnat web-tls` copies into `xnat-data/tls/` before every start; without them
  `web-proxy` makes a self-signed certificate under a CA of the trust's own on first start, for
  localhost, 127.0.0.1 and `WEB_TLS_HOSTNAMES`, and keeps both. `XNAT_LOOPBACK_PORT` is xnat-web's
  plain-HTTP port on 127.0.0.1 (default `XNAT_WEB_PORT` + 10000), XNAT's `processingUrl`. On Helm
  the same come from `webProxy.tls` in the site's values file.
- `PACS_LOOPBACK_PORT` / `PACS_UI_BIND_HOST` (kit file, optional, Compose; FLIP#2549): Orthanc's
  own plain HTTP on 127.0.0.1 (default `PACS_UI_PORT` + 10000), which seeding, `wait-pacs` and the
  host's tools use, and the address web-proxy's Orthanc listener (`PACS_UI_PORT`) binds, loopback
  unless a site names the interface clinicians browse from. A browser reaches every trust web UI
  only through `web-proxy`; on Helm the apps' Services must stay ClusterIP.
- `XNAT_PORT` / `XNAT_WEB_PORT` / `XNAT_AETITLE` — XNAT's DICOM SCP receiver port, its host-published
  HTTPS web-UI port, and its AE title. `XNAT_PORT` was historically one variable doing both jobs, which is
  why host 8104 served Tomcat while the DICOM receiver's 8104 was an unpublished container port
  (FLIP#993). `XNAT_AETITLE` is applied to the SCP receiver, `dqrCallingAe`, and the C-MOVE
  destination in `ImportStudyRequest` — DQR matches that destination against a registered receiver by
  exact `AE:port`, so all three must agree and no translation is possible on that leg. The web UI is
  host-published, and the receiver too when `PACS_HOST` is anything but `orthanc`, so a real PACS can
  complete the C-STORE return leg of a retrieval (the `docker-compose-stack.real-pacs.yml` overlay,
  FLIP#1142; the mocked Orthanc reaches it over the container network). They must differ on every kit,
  so a trust can move to a real PACS without reallocating; `xnat-check-ports` refuses a collision before
  a first install (`xnat-reset`) or an upgrade (`upgrade-trust`, `upgrade-xnat`) changes anything. Dev allocation: 8104/8105 (GSTT), 8106/8107 (KCH).
- `PACS_HOST` / `PACS_AETITLE` / `PACS_QR_PORT` / `PACS_LABEL` — the upstream PACS, defaulting to the
  mocked Orthanc (`orthanc` / `ORTHANC` / `4242`). `PACS_QR_PORT` must be reachable *from the XNAT
  container*, not a host-published port — conflating the two is what the retired `PACS_DICOM_PORT`
  did (FLIP#822/#862). `configure-xnat.sh` updates an existing registration in place when the host or
  port drift, keeps one registration per declared PACS and flags this one alone `defaultQueryRetrievePacs` (a re-run
  restores that flag, and `queryable`, on a registration that lacks them). imaging-api has
  no PACS id setting: its C-FINDs send no `pacsId`, so DQR queries that default PACS itself, and each
  import — DQR's import does not default — reads the default PACS's id from
  `GET /xapi/pacs?queryable=true`, failing (rather than guessing an id) when none or more than one is
  flagged.
- `PACS_SUPPORTS_EXTENDED_NEGOTIATIONS` — whether the PACS supports relational queries / extended
  negotiation (default `true`). A capability of the PACS rather than a preference: one that does not
  support it rejects the association outright. Validated as literally `true` or `false` before it
  reaches jq, so a `yes` or a bare `1` fails naming the variable instead of registering the number 1.
- `PACS_ADDITIONAL` — more PACS registered beside the default one (FLIP#2015): a JSON list on one kit line, each
  `{"name", "aeTitle", "host", "qrPort"}` plus optional `label`, `supportsExtendedNegotiations` and `availability`
  (Helm: `pacs.additional`, rendered to the same JSON by `xnat-init-job.yaml`). `PACS_*` stay the default PACS and
  every retrieval uses it; an additional one is registered, scheduled and pinged (imaging-api's id-less `ping_pacs`
  lists each under `registered` without pinging it, trust-api pings it by id and reports it to the hub as
  `dicom-<XNAT id>`, so a PACS that does not answer never delays `dicom`), never retrieved from. Changing
  source means exchanging the two sets of values: registrations match by AE title + host + port (then by an AE title
  no other declared PACS shares), so both keep their ids. An entry may not set `default`, no two labels may match
  (`PACS_LABEL`, then each entry's label or name) and none may pass 100 characters: DQR has unique constraints on the
  label and on AE title + host + port, and `@Size(max = 100)` on the label. The default is written first (DQR clears
  the old one's flag as it saves it) and undeclared registrations are removed last, so a failed run leaves the old
  default or the new one. A registration holding a label that a PACS written before its turn takes (any declared label,
  for one being removed) is first PUT back as listed under a temporary `<label> (id N)`, cut to 100 characters. The
  mock-default refusal applies only while the list is empty. Per-project choice is FLIP#2343.
  Reaches the script as `PACS_STORE_SENDERS` does (`upgrade-xnat` on Compose).
- `PACS_STORE_SENDERS` — who may C-STORE into XNAT's receiver (FLIP#1143): comma-separated XNAT whitelist
  entries, `AE@IP` (the one that restricts), IP/CIDR, or an AE title alone (the sender chooses it). Empty,
  the default, leaves the whitelist off; set, `configure-xnat.sh` turns it on with the entries trimmed,
  de-duplicated and sorted, and compares XNAT's list sorted (XNAT keeps a set). XNAT applies a change without a
  restart, but on Compose the value reaches configure-xnat.sh only through xnat-web's environment, so a changed kit
  needs `make -C trust/xnat upgrade-xnat` (a redeploy), not `xnat-configure` alone; Helm's init job gets it on
  `helm upgrade`. While it is set, the checks that C-STORE from the trust's own Orthanc into the deployed XNAT
  (Helm `smoke-cstore` / `selftest`, Snowflake `smoke-cstore`) skip it, saying why: the whitelist refuses it.
  `selftest-node` is unaffected (it runs on its own hubless mock kit). For a real PACS, `xnat-check-ports` also
  refuses a deploy when another process already holds `XNAT_PORT` on the node: xnat-web could not bind it and
  would not start. A real PACS's receiver is an ordinary published Compose port
  (`docker-compose-stack.real-pacs.yml`), so XNAT sees each sender's real address and an `AE@IP` entry can match it. The
  onboarding checklist WARNs on a real-PACS kit that leaves it unset or lists a bare AE title. Helm:
  `pacs.storeSenders`.
- `PACS_AVAILABILITY_DAYS` / `_START` / `_END` / `PACS_THREADS` / `PACS_UTILIZATION_PERCENT` /
  `DQR_MAX_PACS_REQUEST_ATTEMPTS` / `DQR_RETRY_WAIT_SECONDS` — the retrieval throttle. A production
  PACS may refuse further associations after a certain volume, so the window and thread count are
  agreed with the trust's PACS manager. Defaults are all week, all day, one thread. DQR reads the
  window in XNAT's local time, `XNAT_TZ` (`trust/xnat/.env`, default `Europe/London`; Helm
  `xnat.web.env.XNAT_TZ`), so it follows BST (FLIP#1880). The kit owns
  the schedule: `configure-xnat.sh` converges DQR's onto it on every run, so a change made in XNAT's
  UI is reverted (FLIP#1455), and a window that crosses midnight is refused (FLIP#1465). Detail in
  [`trust/xnat/README.md`](xnat/README.md#pacs-configuration).

## Trust-internal Service Authentication

**Threat.** Imaging-api proxies privileged XNAT operations using a service account; data-access-api executes arbitrary SQL against OMOP using a service account. Without caller authentication on these APIs, any container on the trust Docker network — or any operator with SSM port-forward access — can drive XNAT-admin operations and run unrestricted OMOP queries. Both surfaces sit behind no inbound firewall on the trust host (everything is internal to the Docker network) and neither used to validate the caller's identity.

**Mitigation.** Every trust-internal call carries a shared-secret header, `TRUST_INTERNAL_SERVICE_KEY_HEADER` (default `X-Trust-Internal-Service-Key`), compared with `hmac.compare_digest`. `/health` stays unauthenticated so liveness probes keep working, as do FastAPI's `/docs`, `/redoc` and `/openapi.json` outside `ENV=production` (the route map, no data). The value depends on the caller, because the fl-client runs researcher code and anything in its process can read its environment:

- **trust-api and imaging-api** send the per-trust `TRUST_INTERNAL_SERVICE_KEY` from the kit file. It opens every control route: imaging-api's projects, users, PACS and retrieval routers; data-access-api's `/cohort` statistics, `/cohort/accession-ids` (imaging-api's call) and the snapshot routes that define and destroy a project's frozen cohort (FLIP#857).
- **The fl-client** gets `TRUST_FL_CLIENT_KEY`, the hex SHA-256 of `flip-fl-client:<TRUST_INTERNAL_SERVICE_KEY>`, never the key itself. It opens only the job's routes: `/cohort/dataframe`, `/download/images/{net}`, `/upload/images/{net}` and `GET /download/project/{hub project id}`. Each route accepts exactly one of the two keys, and a refusal's log line says when the caller sent the other kind (a caller and a service started from different releases). Under Kubernetes job pods (FLIP#1428) the job pods and the fl-client parent that launches them both get the derived key: the launcher's one question of imaging-api, whether this trust holds a project's XNAT project and has archived a session in it (`flip.nvflare.project_studies`), is that last route, answered as the project's data account.

The derivation is one-way, so no new secret is minted or distributed: `trust/Makefile` derives the value from the kit line as compose reads it (quotes, trailing blanks and a CR dropped) and the fl-client compose services receive it as `TRUST_INTERNAL_SERVICE_KEY=${TRUST_FL_CLIENT_KEY?…}` (the `flip` package's variable name is unchanged; the `?` makes a `docker compose` run without the Makefile refuse rather than start a client with an empty key); the Helm chart renders it as the Secret's `trust-fl-client-key` (a Secret kept outside the release, an operator's `secrets.existingName` or an auto-upgrade trust's, must carry it before the first upgrade to a chart that reads it: `make -C trust/deploy/helm apply-trust-secret`, or the chart's `fl-client-key-check` pre-upgrade hook refuses the upgrade and the trust stays on its release) and `sync_k8s_kit` patches it alongside a rotated key; on Snowflake, `sync-kit` stores it as the `TRUST_FL_CLIENT_KEY` secret, the only one the FL role reads (it revokes the role's READ on every other secret, which a trust synced earlier held on the trust-internal key); imaging-api and data-access-api derive it from their own copy (`fl_client_key()`). Rotating the trust-internal key rotates both.

**Per-trust scope.** Each trust gets a distinct key. A leak in Trust_1 cannot drive operations on Trust_2's APIs. The hub mints each key at registration (`register_trust`) or at the first kit download from the UI and returns it once, but never stores it — it lives only in trust-side env: `register_trust` or `make install-kit` writes `TRUST_INTERNAL_SERVICE_KEY` into the trust's kit file (`trust/.env.<CODE>.<env>`), which `trust/Makefile` hands compose as `--env-file`.

**Generating keys.** The key is minted by `register_trust` (`make register-trusts`), which writes `TRUST_INTERNAL_SERVICE_KEY` into the trust's kit file; for a trust added in the UI it is minted by the first kit download and written by `make install-kit` (FLIP#1852). `make rotate-trust-keys KIT=<CODE>` (repo root) reissues it with the trust's API key; the API key is staged, so the hub accepts the old and the new key until the trust first uses the new one (FLIP#1714), and `REVOKE_OLD=1` cuts the old one off at once. **Issue new keys** on the trust card rotates both and cuts the old API key off at once. The hub never checks the internal key, so a Compose site can also rotate it alone with `make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>`; every trust container must then be recreated together from the kit.

**Per-service code.** `utils/internal_auth.py` in imaging-api and data-access-api holds `authenticate_internal_service` (the control routes), `authenticate_fl_client` (the job routes) and `fl_client_key()`. Senders: `trust-api/trust_api/services/task_handlers.py::trust_internal_headers()`, `imaging-api/imaging_api/services_external/data_access.py` (the `/cohort/accession-ids` call), and the `flip` package ([`flip-utils/flip/`](../flip-utils/flip/)), which reads `TRUST_INTERNAL_SERVICE_KEY` from `os.environ` in the fl-client — there the derived key — and forwards it. **User-uploaded training code (`client_app.py`, `server_app.py`, anything under `fl-tutorials/`) does not deal with the header directly** — it calls `flip.*` and the package handles transport-level auth.

## Log stack isolation

- **Loki, Alloy and Grafana keep to themselves and hold only this trust's logs** (FLIP#2397): on Compose they sit on `<trust project>_logging`, which no other service joins; Alloy asks the Docker daemon for two Compose projects by label (the trust's and its XNAT's, `TRUST_PROJECT` / `XNAT_PROJECT`, the second handed to compose as `XNAT_PROJECT_NAME` by `TRUST_VARS`), so nothing else on the host is collected; Alloy's HTTP API listens on loopback inside its container; Loki's delete API is off (`scripts/tests/test_logging_network.py`). On Helm, Alloy tails `/var/log/pods/<release namespace>_*` with only `/var/log/pods` mounted and has no Service, and a NetworkPolicy admits only Alloy and Grafana to Loki (`tests/templates/test_log_stack_render.py`). Loki has no authentication: a service that needs the logs reads them through Grafana, and nothing else joins that network or that policy.

## FL client isolation

- **The fl-client is on its own network, not the trust network** (FLIP-SR-102): on Compose, `<trust project>_fl-clients`, which only imaging-api and data-access-api join beside the trust network (`scripts/tests/test_fl_client_network.py`); in development it also joins its hub `fl-net-<N>`. On Helm, pods that run training code (the fl-client and NVFLARE job pods) carry `flip/fl-workload: "true"`, the intra-namespace ingress rule excludes them, one rule gives them imaging-api and data-access-api, and with job pods a job pod reaches only its own net's parent on the `fl-parent` port (`tests/templates/test_fl_workload_network_render.py` evaluates the rendered policies); NetworkPolicy needs an enforcing CNI. Training code runs in the fl-client, and on the trust network it reached Orthanc's DICOM port, where calling itself `FLIP_XNAT` read the whole PACS mirror, and XNAT's receiver. A new trust service the fl-client must call joins `fl-clients` and is added to that test; anything else stays off it.
- Each fl-client mounts only its own net's slice of the images tree (`<BASE_IMAGES_DOWNLOAD_DIR>/net-N`, at the unchanged container path `/app/data/images/net-N`) so training code cannot read another net's cached studies; imaging-api keeps the whole-tree mount. The slice is what bounds what a client can read of the imaging-api download cache: cached studies now survive across rounds (and, on Flower, across jobs — it has no `CleanupImages`), so a whole-tree mount would hand every client a durable copy of every other net's cohort rather than a within-job one. The `net-N` mount sources must be pre-created writable by imaging-api's uid and the client (which also writes: `flip.add_resource` staging, FLARE `CleanupImages`): trust `Makefile` `$(ensure_net_dirs)` (ownership-aware: a root bring-up sets the owner, a non-root one checks what `prepare-host-dirs` or the kit's `FLIP_UID` arranged), the `flip_trust_dirs` role (`aws-ec2.yml`, the on-prem `onprem.yml`, `azure.yml`), K8s `images-init`. A Docker/kubelet/sudo-created root-owned mount source breaks those writes (downloads 500 → `num_samples=0`). Ownership is **backend-aware**: FLARE's client shares imaging-api's uid so owner write suffices (`0755`), but Flower's is built on upstream `flwr/base` and runs as `app` (uid/gid 49999), so its `net-N` dirs are group-writable — group `49999` + `0775` on the prod/on-prem/K8s paths, the host GID + `0775` in dev (where the compose already `group_add`s it); with the kit's `FLIP_UID` set, both backends get `FLIP_UID:FLIP_GID` + `0755`, since the client then runs as imaging-api's user (FLIP#1731). All four pre-creation paths fail loudly rather than warn when they cannot apply this.

## Trust data: seeding and versioning

```bash
make -C trust seed-trusts PROJECTS="cxr_project"   # Seed the RUNNING dev trusts with a published DICOM set (#1100)
make -C trust seed KIT=GSTT PROJECTS="…"   # one trust; seed-omop / seed-orthanc for one half
make -C trust remove-stray-studies KIT=BDMS PROJECTS=arkplus_project DRY_RUN=1  # before seeding Ark+ on a trust the pre-#2084 loader filled (AICP, BDMS)
```

**Trust data has one path — seeding (FLIP#1101/#1187).** `make up` starts each trust's omop-db and
Orthanc on empty volumes and then seeds them from the published canonical tables at the version
pinned in `trust/.data_version` — the one pin for OMOP and Orthanc together, a data version being a
git tag on `londonaicentre/trust-data`. Only an empty store is seeded, so a pin bump is an explicit
re-seed (the release checklist names it).

**Trust data has one path: seeding (FLIP#1101/#1187).** `make up` starts each trust's omop-db and
Orthanc on empty, pre-created volumes and then runs `make -C trust ensure-seeded`, which loads
`PROJECTS` (default `cxr_project`: one list drives both halves, so it holds only projects the
dataset publishes a DICOM set for as well as tables — spleen and brain_mri regenerate theirs
locally) from the published canonical tables at the pinned
`trust/.data_version`: OMOP rows via `omop_db_tools.import_tables` (the DICOM vocabulary first,
skipped if present) and DICOMs via `trust/orthanc/seed_orthanc.py`, both selected by the same
`source_trust` column, so a trust's OMOP rows and the studies in its PACS agree by construction.
`ensure-seeded` seeds a store only while it is empty — OMOP with no `image_occurrence` row (persons
alone may be Synthea's), Orthanc with no study — and asks the stores themselves, so it keeps no
record on the host and needs no `sudo` (FLIP#2111; the `.seeded` marker files it used to write are
gone, and any left on a host are ignored). A later `up` therefore fetches and uploads nothing, and
neither a `.data_version` bump nor a changed `PROJECTS` reaches a seeded trust from there: move one
with `make -C trust seed KIT=<CODE> PROJECTS="…" CLEAR=1` (rows replaced, studies cleared and
re-uploaded), or `seed-trusts … CLEAR=1` for the dev pair. A seed that failed part-way leaves a store
that is not empty, so re-run the seed itself rather than `up`. There is no snapshot: the pre-#1187 `trust<N>_pgdata.tar` / `trust<N>_orthanc_data.tar` volume
tarballs, `update-*-data` scripts and `export-pgdata` are gone. The first bring-up on a fresh host
posts ~2 GB of DICOM per trust through Orthanc's REST API (minutes); the OMOP half is seconds. The
omop-db image's init scripts need `DATA_ACCESS_POSTGRES_PASSWORD` in the container env (compose
passes it) to create the read-only role on that first start. Adding a dataset means publishing its
`omop-csv/<project>/` tables and `dicom/<project>.tar.gz` (`trust/orthanc/publish_dicom.py` verifies
both agree before packaging). `prostate_project` (PI-CAI fold 0, 300 bpMRI studies, one center per
`source_trust` — ZGT → 1, PCNN → 2, RUMC → 3, which a third trust takes only with
`SOURCE_TRUST=3 NUM_TRUSTS=3`, since the default wraps slot 3 round two partitions to ZGT — in
`fl-tutorials/datasets/prostate/`) publishes both halves but is not in the default `PROJECTS`: seed it
with `make -C trust seed-trusts PROJECTS=prostate_project`. `arkplus_project` (FLIP#2084, the Ark+
tutorials' synthetic chest X-rays, `fl-tutorials/datasets/arkplus/`) is opt-in the same way, its
`source_trust` the dataset's own site — `site1` → 1, `site2` → 2, two cohorts from different generators;
`Chest X-ray` / `Chest X-ray (holdout)` in `procedure_source_value` separate training from evaluation rows. A trust the
pre-#2084 loader filled (AICP, BDMS) first runs `make -C trust remove-stray-studies KIT=<CODE> PROJECTS=arkplus_project`
(`DRY_RUN=1` counts): those rows carry other person ids, so the seed's clean never finds them. Prostate's masks reach a project via
`upload_prostate_labels_to_xnat.py` (`make -C fl-tutorials upload-prostate-labels`), and
`make -C flip-api e2e_smoke_prostate FL_BACKEND=flower` drives cohort → pull → enrichment → training of the
`flower/image_segmentation/3d_prostate_segmentation` app (`EXTRA_ARGS="--stop-after-enrichment"` checks the data path alone). The FL simulator (`make -C fl-tutorials run-tutorial`) is a separate
path: LOCAL_DEV reads `fl-tutorials/data/` straight from disk and touches no trust service.

**A real trust turns seeding off (FLIP#1687).** `TRUST_DATA_SEED=false` in the kit (unset = `true`) makes
`ensure-seeded`, so `up-trust`, `up-onprem-trust` and `restart-trust`, ask, fetch and load nothing whatever the
stores hold (no Hugging Face or PyPI request either), and the EC2 root's `seed` (so its `deploy`) skips
its sample-data play, loading only the vocabulary from `KIT_BUCKET`. Any other value is refused, since read as true it would seed a real
OMOP, and `up-trust` checks it before starting a container. `sync-kit` maps it onto `trustData.seed.enabled:
false`, and every Helm Makefile render or deploy that names the `KIT` passes it as `--set` too, so a
missing or stale override cannot seed. The onboarding checklist's data-dir hints and the
node self-test (`SELFTEST_TRUST_DATA_SEED=false`: the seeded checks are skipped with the reason) follow it, as
does the Kubernetes self-test (`selftest_k8s.py`, from the release's `trustData.seed` values, so the chart default
`seed.orthanc: false` counts too). Both skip the C-STORE (and, on Kubernetes, `orthanc seeded` and the dcm2niix
conversion) only while Orthanc also reports no instance: an Orthanc holding studies is stored into XNAT whatever
the setting says. The
explicit `seed*` / `unseed*` verbs refuse such a trust unless `FORCE_SEED=1`, and refuse a missing kit file or a
mistyped value outright. The DICOM vocabulary
then loads on its own (`make -C trust/omop-db load-dicom-vocab` with the kit's `OMOP_*` values); no trust
service needs it at run time (data-access-api's modality chart LEFT JOINs `omop.concept`), only OMOP rows that
reference DICOM attribute concepts.

**One copy of every artefact; a data version is a git tag.** `londonaicentre/trust-data` holds each
file once, at an unversioned path on `main` (`omop-csv/<project>/`, `dicom/<project>.tar.gz`). A data
version is a tag on that dataset, and `trust/.data_version` is the ONE pin, for OMOP and Orthanc
together: every consumer (`omop_db_tools.dataset`, `seed_orthanc.py`, the
spleen uploader, Ansible, the Helm chart) fetches `resolve/<tag>/<path>`, so old versions stay
reachable at their tags forever and are never duplicated. `HF_TRUST_DATA_REVISION` overrides the
tag (`main` to work against content that is not tagged yet). Publishing a version is
`make -C trust publish-trust-data VERSION=<tag> …` — one commit on the dataset plus one tag —
then a bump of `trust/.data_version` with the `trust/.data_manifest.json` it writes (the tag's commit and
every fetched file's sha256, which the seeders fetch at and check; `make -C trust/orthanc test` fails a bump
without it), then a re-seed of the trusts that hold sample data: nothing
re-seeds them on its own. The dev trusts get `make -C trust seed-trusts PROJECTS="…" CLEAR=1` once the
bump merges; the staging pool and the production sample-data sites follow at the release, whose
`make release-main-check` checklist names the step whenever the pin moved (Kubernetes:
`make -C trust/deploy/helm reseed`, its hook filling only empty stores; EC2: `make seed RESEED=1` for Orthanc and `make prepare-omop RESEED=true` for a test database's OMOP). Never add a versioned
filename or directory to the dataset.

## MONAI Label demo recorder

`make -C trust/monailabel-demo demo-video KIT=<CODE> XNAT_EXPERIMENT=<session>` records the MONAI Label
walkthrough on a live trust (Playwright on the trust host: spleen CT segmented in the XNAT OHIF viewer,
exported, converted by `export_mask`); it fails unless the NIfTI appears. See
[`trust/monailabel-demo/README.md`](monailabel-demo/README.md).
