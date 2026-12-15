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

# XNAT

XNAT is the medical imaging archive used by each FLIP trust site. It stores DICOM data imported from the trust's PACS (Orthanc) and makes it available to federated learning pipelines via the Imaging API. This directory contains the Docker configuration for running XNAT locally and on EC2, along with the plugins and setup scripts needed to integrate it with the rest of the FLIP Trust Services layer.

## Version notes (XNAT 1.10.3)

FLIP runs XNAT `1.10.3` (see `XNAT_VERSION` in `.env`), a security release on the 1.10 line. Older
XNAT lets an attacker with no account gain site administrator access, so sites on an older release
should upgrade.

### 1.10.3

- **Security release** ([release notes](https://github.com/NrgXnat/xnat/releases/tag/1.10.3), FLIP#2404).
  It fixes further routes to site administrator for an attacker with no account, and routes by which a
  logged-in user could read or change data beyond their permissions. A trust is fixed only once it runs
  an `xnat-web` image built from this pin.
- **Java runtime.** Temurin 21.0.13.1 fixes CVE-2026-114938 in the Java runtime's Base64 decoder
  (x86-64 hosts with AVX-512 VBMI only). The image's `tomcat:9.0-jdk21-temurin-noble` base follows
  every Temurin release, and CI builds with `--pull`, so any image built after the fix shipped carries it.
- **Only XNAT's own libraries change.** Every third-party jar in the WAR is the one 1.10.2.1 ships
  (DicomEdit 6.10.0 and dcm4che included), and the public Java API of XNAT's jars only gains members.
  `configured-urls.yaml` is unchanged.
- **The upgrade notes do not apply to FLIP's image.** Upstream asks sites that replace the WAR to
  clear Tomcat's compiled JSPs. FLIP's image unpacks the WAR at build time and keeps Tomcat's work
  directory in the container, so a new container starts with none. Upstream also asks sites with
  database auto-update turned off to run a SQL script; FLIP leaves auto-update on.
- **Changes that do not affect FLIP.** Writes from a browser on another site are refused with 403; the
  check passes clients that are not browsers, such as imaging-api and Container Service. Searches
  XNAT cannot run as written now answer 422, `ModifyUser` takes only POST, and the AJAX servlet runs
  only XNAT's own handlers. FLIP uses none of these, and no installed plugin ships an AJAX handler.

### 1.10.2.1, and the 1.10.1 and 1.10.2 releases it includes

- **Security hotfix** ([announcement](https://wiki.xnat.org/news/xnat-security-hotfix-releases-1-10-2-1-1-9-3-9-and-1-8-10-6),
  FLIP#1648). Earlier releases let an unauthenticated attacker who can reach the web interface obtain
  an account with privileges up to site administrator. The hotfix changes no plugin compatibility. A
  trust is fixed only once it runs an `xnat-web` image built from this pin.
- **The WAR comes from GitHub.** From 1.10.1 XNAT is built from one repository,
  [NrgXnat/xnat](https://github.com/NrgXnat/xnat/releases). The Bitbucket downloads stop at 1.10.0.
- **No platform change.** 1.10.1 and 1.10.2 keep the 1.10.0 Java, Tomcat and PostgreSQL
  requirements, and 1.10.2 makes no database schema change.
- **Container Service had to leave 3.8.1.** The 1.10.2.1 WAR ships snakeyaml 2. Container Service 3.8.1's
  Kubernetes client calls a constructor snakeyaml 2 removed, so the chart's Kubernetes backend cannot
  be reached (CS-1058). FLIP moved to 3.8.2 then and runs 3.9.0 now (FLIP#1817). See
  [Plugin compatibility](#plugin-compatibility).
- **DicomEdit 6.10.0.** `anon_script.das` gives the same output on 6.10.0 as on 6.9.0 (see
  [`tests/README.md`](tests/README.md#when-to-update)). The script uses no `alterPixels`, so the new
  pixel-redaction engine does not apply.
- **No OpenCV native library.** 1.10.2 decodes JPEG-family pixel data through a native OpenCV
  library. XNAT's own image includes it; FLIP's image is built from the WAR and does not. XNAT runs
  normally without it. JPEG-family scans get no snapshots or thumbnails, as on 1.10.0, and `alterPixels`
  on such a scan would fail its import. Add it to `xnat/Dockerfile`
  ([upstream steps](https://github.com/NrgXnat/xnat/blob/1.10.2.1/docs/installing-opencv-native.md))
  if either is ever needed.
- **Anonymous paths.** `/xapi/siteConfig/buildInfo` and `/app/template/Login.vm` are still open
  (`configured-urls.yaml` is unchanged from 1.10.0; `tests/test_anonymous_endpoints.py`).

### 1.10.0

These came with the move to 1.10 and still apply:

- **JDK 21.** 1.10.0 moves from JDK 8 to JDK 21 (for long-term support), so the image's Tomcat base
  moved to a `jdk21` variant. The release notes state no change in the Tomcat version requirement,
  which is why Tomcat stays on 9.x. PostgreSQL is another matter: XNAT's
  [prerequisites](https://wiki.xnat.org/documentation/prerequisites-for-installing-xnat) now ask for
  16 or later, and 1.10 is validated on 16 to 18 only, so `PG_VERSION` is `16-alpine` (FLIP#1812;
  16 rather than 17 or 18 because XNAT's developers reported a minor incompatibility with 17).
  Most JDK 8-compiled plugins still run — see [Plugin compatibility](#plugin-compatibility) below.
- **dcm4che2 → dcm4che5.** XNAT's core DICOM processing library was replaced. This is what forces the
  DQR plugin upgrade, and it is the change most likely to alter DICOM import behaviour, so the import
  path (Orthanc → DQR → directArchive → NIfTI conversion) deserves a full re-test on 1.10. The
  release also notes mitigations for imports of very large (>2 GB) uncompressed DICOM files.
  *Re-tested live on the dev stack (2026-07-30, both trusts): imaging-api project create → DQR 3.0.0
  query + import → C-MOVE from Orthanc → directArchive → Container Service dcm2niix → NIfTI resource,
  with `import_status_count` reporting the queued → processing → successful lifecycle correctly.*
- **`siteUrl` must be set (1.10.0 regression for headless installs).** The Restlet create paths
  (e.g. `POST /data/projects`, used by imaging-api) resolve response references through the `siteUrl`
  site preference via `URI.create()`, which throws an uncaught NPE when the preference is null — the
  entity is created but the request returns 500 (`SecureResource -
  NullPointerException ... "this.input" is null` in `restlet.log`), so imaging-api treats every
  project create as failed while orphan projects accumulate in XNAT. The UI setup wizard always sets
  `siteUrl`; FLIP's headless `configure-xnat.sh` (and the K8s init job) set it explicitly during
  activation.
- **Dynamic Data Types.** 1.10.0 adds real-time creation of data types and management of display
  fields — XSD additions without plugin development and without a Tomcat restart.

> **This does not supersede the FLIP#612 fix.** Cohort imports of chest X-rays once reported a
> permanent "0 imported" because `xnat:dxSessionData` is not in XNAT's default *secure element* set
> (`cr/ct/mr/pet/petmr`), and the project-scoped experiment listing filters on element-access rows.
> That data type already exists in the XSD — the gap was **element-security registration**, not a
> missing type — so Dynamic Data Types does not address it. imaging-api reads the unfiltered global
> listing (`GET /data/experiments?project={id}`) instead, which is modality-agnostic and needs no
> registration; keep it that way. See `imaging_api/services/projects.py::get_experiments`.

## Docker Compose and Swarm mode

Each trust's XNAT is a Docker Compose project of its own, on the trust's bridge network, which it shares with the
trust's services: `flip-xnat` on `flip-trust-network` on a deployed node, `xnat<N>` on `deploy_trust-network-<N>` in
development, where two trusts share a host (the names are in `deploy/instance.mk`). Its services have
`restart: unless-stopped`, so they come back with the Docker daemon after a reboot (FLIP#2356).

**Prerequisites:**

- Swarm mode, as a manager: `docker swarm init --advertise-addr 127.0.0.1 --listen-addr 127.0.0.1:2377` (a development
  `make up` runs it when inactive). XNAT itself does not run on the swarm, but its Container Service launches every job
  (dcm2niix, export_mask, nifti_to_seg) as a one-shot swarm service, and Swarm's memory reservation is what queues a bulk
  import's jobs instead of starting them all at once. It does so through the local Docker socket and no other host
  joins, so the swarm's ports (2377/tcp, 7946/tcp+udp) listen on loopback only; a plain `docker swarm init` opens them on
  every interface. 4789/udp, whenever open, is on every interface whatever the flags, for the host firewall to keep
  shut. Moving an existing host: "Swarm on loopback" in `docs/source/deploy-flip/deploy-flip-node-on-prem.rst`
  (FLIP#2506).
- The trust network is created by the Make targets (`create-xnat-network`, run by `up-xnat`), on the kit's
  `TRUST_NETWORK_SUBNET` when it sets one.

**How it works:**

- `make up` / `make down` run `docker compose -p xnat<N> -f docker-compose-stack.yml -f … up -d` / `docker compose
  -p xnat<N> down` under the hood
- The project uses layered compose files, selected by the `HUB` variable:

  | Environment | Files |
  | --- | --- |
  | Development (default) | `docker-compose-stack.yml` + `docker-compose-stack.development.yml` |
  | Staging / Production | `docker-compose-stack.yml` + `docker-compose-stack.prod.yml` |

  The base file defines the four services (`xnat-web`, `xnat-db`, `web-proxy`, `xnat-socket-proxy`). `web-proxy` serves the trust's web UIs over HTTPS, one listener each: XNAT on `XNAT_WEB_PORT`, Orthanc's UI on `PACS_UI_PORT` and, with `MONAI_LABEL=true` (`docker-compose-stack.monailabel.yml`), MONAI Label on `MONAI_LABEL_PORT` (FLIP#2549). The development overlay adds host bind-mounts for hot-reload and resource limits sized for dev machines. The production overlay mounts persistent data volumes under `XNAT_DATA_DIR`: `$FLIP_DATA_ROOT/xnat` when the kit sets `FLIP_DATA_ROOT`, else `/opt/flip/xnat-trust<N>`.
- Two XNAT instances are deployed as separate Compose projects (`xnat1`, `xnat2`), one per trust. Their containers
  are `xnat<N>-<service>-1`: `docker compose -p xnat<N> ps`, `docker compose -p xnat<N> logs xnat-web`
- The two jobs that call XNAT's REST API, `export_mask` (`MONAI_LABEL=true`) and `nifti_to_seg` (`NIFTI_TO_SEG=true`),
  run on the host network (`XNAT_JOB_NETWORK=host`): a swarm service can join only an overlay or the host's network,
  not a bridge. They reach xnat-web through XNAT's `processingUrl`, `http://127.0.0.1:${XNAT_LOOPBACK_PORT}`
  (`XNAT_PROCESSING_URL`, set by `configure-xnat.sh`). On the host network a job can also reach services listening
  only on the host's loopback and, on a cloud VM, the instance metadata endpoint; FLIP#2360 makes them network-free.
  dcm2niix needs no network.
- **`up-xnat` is a fresh install; `upgrade-xnat` is the in-place upgrade (FLIP#1204).** `up-xnat`
  blocks on `down-xnat` and then runs `xnat-reset`, which `rm -rf`s `XNAT_DATA_DIR` and recreates
  it wherever it may: as root, over ssh under sudo on a remote Docker context, or unprivileged when
  the invoking user is the container uid (1001, or the kit's `FLIP_UID`) and owns every directory in
  the tree. Any other non-root operator on a deployed host deletes nothing: the reset accepts the
  empty tree `make -C trust prepare-host-dirs` made and refuses one that holds files, naming the
  root `rm -rf` (FLIP#1723). In development any other developer, or a root-created directory, gets
  the `sudo` prompt; the root `make up` avoids it by writing the operator's ids into each development kit it seeds
  as `FLIP_UID`/`FLIP_GID`, unless they have passwordless sudo (FLIP#2487). Never use it to move a live site to a release: on a deployed trust whose `XNAT_DATA_DIR` holds
  files, `up-xnat` first runs `xnat-first-install-guard`, which refuses before anything is stopped unless
  `RESET_XNAT=1` (FLIP#2286). `make upgrade-xnat KIT=<CODE> HUB=<env>` (driven
  by `make -C trust upgrade-trust`) keeps the data dir. In order, it:

  1. takes a `pg_dumpall` of `xnat-db` into `$XNAT_DATA_DIR/backups/`;
  2. on a site installed before FLIP#1818, creates `xnat-data/prearchive/` as the container uid
     (`make xnat-web-dirs KIT=<CODE> HUB=<env>`, which `upgrade-trust` also runs before it pulls anything;
     it refuses a kit whose `XNAT_DATA_DIR` holds no `xnat-data/archive/`);
  3. refuses to proceed unless the `xnat-data/` tree is owned by the container uid (1001, or the kit's
     `FLIP_UID`). An archive written by a pre-hardening root `xnat-web` needs one `chown -R` first;
  4. redeploys the stack onto the kit's `XNAT_TAG` (XNAT migrates its own schema on boot; migrations are
     forward-only, hence the dump);
  5. re-runs `configure-xnat.sh`, which *converges* the configured instance. It re-applies `siteUrl`, the
     DICOM receiver, the DQR lockdown, the PACS registration and the Container Service backend. It skips
     only the first-boot admin password rotation (the service account is re-requested and an existing one
     left as-is). It recognises a configured instance by which admin password XNAT accepts, because a
     1.9→1.10 migration empties `siteUrl` and the instance re-reports itself uninitialised.
- **A PostgreSQL major upgrade rides on `upgrade-xnat` (FLIP#1812).** A newer major cannot open an
  older cluster, so `xnat-db` keeps its cluster in `pg<major>/` under the data dir (`ENV PGDATA` in
  `postgres/Dockerfile`). When the running cluster is on an older major than `PG_VERSION`:

  - **Dump.** After the backup, `upgrade-xnat` runs `xnat-db-migrate-dump`: it stops `xnat-web`, then
    `scripts/xnat_db_migrate_dump.sh` writes a `pg_dump -Fc` of the `xnat` database beside the running
    cluster as `xnat-migrate.dump`. A dump that fails starts `xnat-web` again on the old server and
    upgrades nothing.
  - **Restore.** The new image's first start creates `pg16/`, and `postgres/restore-xnat-dump.sh`
    restores the dump into it before the server listens on TCP, so `xnat-web` never sees an empty
    database. The roles come from that fresh initialisation, so passwords are SCRAM hashes and a volume
    on the old single-superuser layout (FLIP#1666) comes out with the two-role one.
  - **Rollback.** The old cluster stays where it was: rolling back is pinning `XNAT_TAG` to the previous
    release. After a rollback the way forward is `upgrade-trust` again, which takes a new dump and
    moves the `pg16/` the site rolled back from aside as `pg16.replaced-<timestamp>/`.

  `postgres/guard-xnat-db-data.sh` refuses to start next to an older cluster with no dump (it would
  start XNAT as an empty site), after a restore that did not finish, and when the older cluster has
  run again since the dump or the restore (they are out of date). A deploy that leaves `xnat-db` on
  the old major, because the kit pins an older `XNAT_TAG`, has its unused dump removed, and so has a
  deploy that fails. An upgrade that was interrupted is resumed with `upgrade-trust`, never with a
  plain deploy: the old server may have run on since the dump, which the guard cannot see unless it
  restarted. Once the site is confirmed on the new major,
  `make xnat-db-remove-old-cluster KIT=<CODE> HUB=<env>` lists the old cluster, with anything moved
  aside, and `YES=1` deletes it. The Helm chart does the same through `upgrade-trust-k8s`.

## Setup

**Prerequisite:** start Orthanc before XNAT; XNAT's configuration step needs it (see [orthanc](../orthanc/)).

### Build XNAT Docker images for local development

Build the XNAT Docker images locally (no AWS access needed; the WAR and plugins are public upstream downloads pinned in
[`artifacts.manifest`](artifacts.manifest)):

```sh
make build
```

This downloads the XNAT WAR and plugins from their upstream URLs in `artifacts.manifest` (or copies them from
`ARTIFACTS_DIR=<dir>`) and checks their SHA-256, then builds all three images (`xnat-web`, `xnat-db`, `web-proxy`) tagged as `${DOCKER_REGISTRY}<image>:${XNAT_TAG}`
(`XNAT_TAG` defaults to `DOCKER_TAG`).

`xnat-web` builds on the moving `tomcat:9.0-jdk21-temurin-noble` tag, so every build, in CI or `make build`
(both pull it), takes the current Tomcat 9 and JDK 21, including Temurin's JVM trust store, which as of Temurin 21.0.13
no longer holds the `emSign ECC Root CA - G3` anchor upstream removes
([NrgXnat/xnat 0ec100fee1](https://github.com/NrgXnat/xnat/commit/0ec100fee1), CVE-2026-91403). A published image
keeps the base of the day it was built, until the next `trust/xnat/**` change or release rebuilds it. On a host with no
registry route, `make build XNAT_BUILD_PULL=` builds on the local copy of the base.

`make up BUILD=true` (from the repo root) runs this build before deploying each trust's stack, at `XNAT_TAG=dev`. The tag
must be one the registry does not have, so a local build is never mistaken for the registry's `:stag`, built from
another commit. Tags are daemon-wide, so a
second stack on the same host (a release check) passes its own on the command line, e.g. `XNAT_TAG=rel0130`; an
`XNAT_TAG` in the kit is a pull pin and is ignored under `BUILD=true`.

**Pinning a site:** the three XNAT images share one `XNAT_TAG` pin. On `main`/`develop` all of them
(and the two Container Service tool images) are published together, after the `Trust - XNAT CI`
workflow passes for a commit, so a `sha-` tag one of them carries exists for all three. Release
tags rebuild every image; a manual dispatch builds and publishes its own image only.

The DICOM→NIfTI converter the Container Service launches is a fourth, standalone image —
`ghcr.io/londonaicentre/xnat-dcm2niix` (built from [`dcm2niix/`](dcm2niix/), published by its own
GitHub workflow). Its version tag is pinned in three places, which must be bumped together:

- the Dockerfile's `DCM2NIIX_VERSION`;
- [`xnat/config/dcm2niix_command.json`](xnat/config/dcm2niix_command.json), which both deployment
  shapes register (the chart runs `configure-dcm2niix.sh` from the xnat-web image, FLIP#1451);
- imaging-api's `Settings.DCM2NIIX_IMAGE`.

[`dcm2niix/check_image_pin_sync.sh`](dcm2niix/check_image_pin_sync.sh) enforces that the three stay in
sync — it runs as a pre-commit hook and as the `dcm2niix-pin-sync` CI job — because a half-bumped set
is otherwise silent: the old immutable tag simply keeps being pulled. (The Docker Hub
`xnat/dcm2niix:latest` this replaced was a stale 2021 build that silently dropped slices from valid
series, FLIP#980.)

That check compares files in this repository and never calls a running XNAT, so it cannot see the
*live* registration. An XNAT provisioned before a bump keeps its old command in the XNAT database and
goes on converting with the superseded image while looking perfectly healthy — both staging trusts sat
in that state. Confirm a deployment with `GET /xapi/commands` (the image imaging-api names when project creation
refuses a stale registration is the one listed there) and re-run `configure-dcm2niix.sh`, or the
`xnat-init` job on Kubernetes, if the image named there is not the current pin. Both update the
existing command in place, so its ids, and every project's trigger, survive the move (FLIP#1451).

MONAI Label trusts also run a fifth image, `ghcr.io/londonaicentre/xnat-export-mask` (built from
[`export-mask/`](export-mask/), published by `docker_build_xnat_export_mask.yml`): the `export_mask`
command that turns an OHIF DICOM-SEG assessor into NIfTI. Its version tag lives in the Dockerfile's
`EXPORT_MASK_VERSION`, and `tests/test_export_mask_image_pin.py` holds
[`xnat/config/export_mask_command.json`](xnat/config/export_mask_command.json) to it.

Trusts that set `NIFTI_TO_SEG=true` in their kit file also register `ghcr.io/londonaicentre/xnat-nifti-to-seg` (built
from [`nifti-to-seg/`](nifti-to-seg/), published by `docker_build_xnat_nifti_to_seg.yml`): the `nifti_to_seg` command
that turns the label masks an FL job stores with `flip.add_mask` into DICOM-SEG ROI collections the OHIF viewer draws
(FLIP#1945). `configure-nifti-to-seg.sh`, run by `make xnat-configure`, subscribes it site-wide to `ResourceEvent`
`UPDATED` on resources labelled `NIFTI_SEG` (flip-utils' `MASK_RESOURCE`): imaging-api adds a job's files one request at
a time, so the mask creates the resource and the `labels.json` written last updates it, and the command does nothing
until the resource holds both. It runs as the user who caused the event, not the admin who registered it, and refuses
oversized or malformed input before parsing it (`NIFTI_TO_SEG_MAX_BYTES`, `NIFTI_TO_SEG_MAX_VOXELS`, at most 1000
labels), with a memory and CPU limit on the container. A job's uploads come from the project's data account
(`flip_data_<hub project id>`, a Member of that project alone; see imaging-api's "Two XNAT identities"), so the
command holds that account's rights there. Its version tag lives in the Dockerfile's `NIFTI_TO_SEG_VERSION`, held to
[`xnat/config/nifti_to_seg_command.json`](xnat/config/nifti_to_seg_command.json) by
`tests/test_nifti_to_seg_image_pin.py`. Not yet on Kubernetes trusts: there the Container Service runs the command as a
pod, which needs its own route to XNAT's REST API checked first.

The tool images are rebuilt on every green `Trust - XNAT CI` run, but their version tag is
republished only when the image's own directory changed: the workflow tags each published build
context (`context-<git tree>`) and leaves the version tag alone while that tag still names the same
image. A change that must reach sites under an unchanged version therefore still does; an unrelated
merge never moves the tag. A manual dispatch skips that comparison and always republishes the version
tag: it is the route for a rebuild with no source change, such as a fix in the moving base image.

#### Operator action: the GHCR packages must be public

**After the first publish, and again after any delete-and-recreate of a package, set
`ghcr.io/londonaicentre/xnat-dcm2niix` (and `xnat-export-mask`, `xnat-nifti-to-seg`) to public.** New org packages default to **private**, and
`GITHUB_TOKEN` cannot change a package's visibility, so the publish workflow cannot do this for you:

> github.com/orgs/londonaicentre/packages/container/xnat-dcm2niix/settings → Danger Zone →
> Change visibility → Public

This matters because the XNAT Container Service pulls the converter **anonymously** — it holds no
GHCR credentials, and the `ghcr.io` image host registered below is deliberately credential-less. A
private package therefore registers fine at deploy time and only fails when a scan is archived at a
trust, which is exactly the deferred, silent failure this pinning is meant to remove.

The publish workflow's last step is the guard: it re-runs that anonymous manifest fetch against the
tag it just pushed and fails the run if it is not publicly readable. A red first-publish run is the
intended signal that the visibility flip is still outstanding — not a broken build.

Because the image lives on `ghcr.io` rather than Docker Hub, `configure-dcm2niix.sh` also
registers `ghcr.io` as a credential-less Container Service **image host**. This is load-bearing on
the swarm backend: Container Service (observed on 3.8.1) resolves the launch's registry auth by matching an
image-host `url` against the bare registry hostname parsed from the image string, and with no match
the null result reaches docker-java's `withAuthConfig` unguarded — every conversion then fails with
`NullPointerException: authConfig was not specified` even though the public image needs no
credentials at all. (Found live: a full platform image pull converted nothing until the host entry
existed. The Kubernetes backend is unaffected — kubelet does the pulling there.)

### Run XNAT

Run both configured development XNAT instances with:

```sh
make up
```

`make up` validates the local plugin cache first, creates the required data directories, starts each XNAT as a
Compose project, and automatically configures both XNAT instances (FLIP's administrator `flipAdmin` with XNAT's built-in `admin` disabled, service account, SCP receiver, PACS
registration, dcm2niix command). The repo-root `make up` follows the same path after registering the example Trusts.

Every configuration call is checked: a rejected XNAT API call (non-2xx) aborts the deploy with the failing request's
HTTP status and response body (see `trust/xnat/xnat/config/configure-xnat-<stack>.log` on the host that ran the
bring-up — the log is written host-side), instead of silently skipping
that step. The configuration scripts share that request handling from one file,
`xnat/config/xnat-lib.sh`, which also keeps credentials and payloads out of the log. Configuration waits up to 15 minutes for an authenticated DQR plugin endpoint, rather than treating the
earlier Tomcat login page as proof that plugins are ready. When `make` configures XNAT (the
`xnat-configure` recipe), that wait also checks XNAT loaded every plugin its jars declare
(`GET /xapi/plugins`; see `xnat/config/wait-for-xnat-plugins.sh`). Re-running against an already-configured instance is
tolerated and converges it onto the kit: the existing service account is left as-is, the DICOM SCP receiver and the
PACS registration are each updated in place if a kit-managed field drifted, and the PACS availability schedule is
brought into line with the kit (see [PACS configuration](#pacs-configuration)).

In development (when `HUB` is not set), `make up` also mounts the local `xnat/plugins` and `xnat/config` directories into the container for hot-reload. In production, these are baked into the Docker image.

> **Important — XNAT data volumes must be bind-mounted.**
> XNAT's container service plugin executes Docker commands on the host. `xnat-web` does **not** mount
> the Docker socket: it reaches Docker over `tcp://xnat-socket-proxy:2375` (set in
> `xnat/config/container-service-backend-configuration.json`), and only the `xnat-socket-proxy`
> sidecar mounts `/var/run/docker.sock:ro`, on a stack-scoped internal network no other trust service
> can reach. Either way the containers it spawns run on the *host*, so they need XNAT's data through
> host paths — the data directories (`archive`, `build`, `cache`, `prearchive`, `tomcat_logs`) must therefore be
> bind-mounted rather than using named volumes. Per-instance isolation comes from `XNAT_DATA_DIR`,
> which the kit file's Host-local profile sets and every shipped kit carries (`./xnat-data` in
> `trust/.env.example`, hence in anything `make new-trust` scaffolds; `./xnat-data-GSTT` /
> `./xnat-data-KCH` in the dev examples) — a relative value resolves against `trust/xnat/`. Only
> when the kit omits the key does `Makefile` fall back: to `<FLIP_DATA_ROOT>/xnat` when the kit sets
> `FLIP_DATA_ROOT` (FLIP#2113), else to a per-slot default derived from `TRUST_NUM` (= `FL_KIT_SLOT_NUMBER`): `/opt/flip/xnat-trust<N>` under `HUB=stag|prod`,
> `./xnat-data-trust<N>` in development. See `docker-compose-stack.development.yml` for the full
> volume configuration.

If successful, you will be able to log in to XNAT with the service account credentials (specified in the trust's kit file, `trust/.env.<CODE>.<env>`) and see the registered PACS in the DICOM Query-Retrieve plugin.

### Invite links and `aliasTokenTimeout`

FLIP never emails an XNAT password. When a project is approved, imaging-api creates each new user with a random,
undisclosed password and asks XNAT for an *alias token* on their behalf (`GET /data/services/tokens/issue/user/<name>`,
which needs the service account's `Administrator` role); the hub emails the resulting host-less set-password path. The
link's unused lifetime is XNAT's `aliasTokenTimeout` site setting (Site Administration → Security → User Logins /
Session Controls → Alias Token Timeout; 48 hours by default) — `configure-xnat.sh` leaves it at the site default. Setting
a password through the link invalidates it. Raising the timeout lengthens every invite link in flight, so treat it as a
security setting. An account whose link expired unused is re-invited on the next project approval that includes the
user (imaging-api re-issues a token for any existing account with no successful login), so no manual reset is needed.

## PACS configuration

`configure-xnat.sh` (run by `make up` / `up-xnat`, via `xnat-configure`) registers XNAT's DICOM SCP
receiver and the upstream PACS from the trust kit file (`trust/.env.<CODE>.<env>` — see the
`── Upstream PACS ──` block in `trust/.env.example`). Every variable below has a default describing
the mocked Orthanc that ships for development; a real trust agrees them with its PACS manager. The
script requires each to be non-empty once defaulted, so a kit line like `PACS_HOST=` fails loudly
rather than silently falling back.

| Variable | Default | Meaning |
| --- | --- | --- |
| `XNAT_AETITLE` | `FLIP_XNAT` | XNAT's **own** AE title. Applied in three places that must agree: the SCP receiver, the DQR calling AE, and the C-MOVE destination handed to the PACS. DQR matches that destination against a registered receiver by exact `AE:port`, so no translation is possible on that leg. |
| `XNAT_PORT` | `8104` | XNAT's **DICOM SCP receiver** port. Defaults to the Trust_1 allocation so a single-trust host need not set it. |
| `XNAT_WEB_PORT` | — (required) | The host-published **web-UI** port, HTTPS from `web-proxy` (FLIP#2524). No default of its own: it falls back to `XNAT_PORT`, which collides, so every kit must set it. |
| `XNAT_LOOPBACK_PORT` | `XNAT_WEB_PORT` + 10000 | xnat-web's plain-HTTP port, published on 127.0.0.1 only: XNAT's `processingUrl` for its Container Service jobs, and the URL for tools run on the host. |
| `WEB_TLS_CERT_FILE` / `WEB_TLS_KEY_FILE` | — | The site's certificate (the chain, leaf first) and key for the web UIs, as paths on the host. `make web-tls` copies them into `xnat-data/tls/` before every start, so a renewed certificate takes effect at the next upgrade. Without them `web-proxy` makes a self-signed certificate on first start, under a CA of the trust's own (`xnat-data/tls/ca.crt`, to install on clinicians' machines), and keeps it. Were `XNAT_TLS_*` until FLIP#2549; a kit that still sets those is refused with the new name. |
| `WEB_TLS_HOSTNAMES` | — | Comma-separated names for the self-signed certificate, beside localhost and 127.0.0.1: the host's name or address as clinicians type it. The CA is limited to these names, so changing them makes a new CA, which clinicians install again. |
| `PACS_HOST` | `orthanc` | Upstream PACS hostname — the compose/k8s service name, or a real PACS host. |
| `PACS_AETITLE` | `ORTHANC` | The PACS's AE title. |
| `PACS_QR_PORT` | `4242` | The PACS query/retrieve port XNAT dials. Must be reachable **from the XNAT container** — not a host-published port. |
| `PACS_LABEL` | `Test PACS instance` | Display label for the registration in the DQR UI, at most 100 characters (XNAT's limit). |
| `PACS_SUPPORTS_EXTENDED_NEGOTIATIONS` | `true` | Whether the PACS supports relational queries / extended negotiation. A capability of the PACS, not a preference — one that does not support it rejects the association outright. Validated as literally `true` or `false` before it reaches `jq`. |
| `PACS_STORE_SENDERS` | empty (off) | Who may C-STORE into the receiver: comma-separated `AE@IP`, IP/CIDR or AE-title entries, applied as XNAT's sender whitelist. Use `AE@IP`, with the AE title and address the PACS **stores** from; a wrong list rejects the PACS's own C-STORE and retrievals time out. A real PACS's receiver is published straight from the host, so XNAT sees the sender's real address. |
| `PACS_ADDITIONAL` | empty (none) | More PACS registered beside the one above, as a JSON list: see below. |
| `PACS_AVAILABILITY_DAYS` | all seven days | Retrieval window: which days retrieval may run. Comma-separated `MONDAY` … `SUNDAY`, in capitals. |
| `PACS_AVAILABILITY_START` / `_END` | `00:00` / `24:00` | Retrieval window start/end, `HH:MM` from `00:00` to `23:59`, or `24:00` for the end of the day. The start must come before the end, so the window cannot cross midnight (see below). |
| `XNAT_TZ` | `Europe/London` (in `.env`) | XNAT's time zone (`TZ`). DQR reads the window in it (`LocalTime.now()`), so it is UK local time, BST included. |
| `PACS_THREADS` | `1` | Concurrent retrieval threads, from 1. |
| `PACS_UTILIZATION_PERCENT` | `100` | Share of the window/threads DQR may use, from 1 to 100. |
| `DQR_MAX_PACS_REQUEST_ATTEMPTS` | `100` | Retries before DQR gives up on a request. |
| `DQR_RETRY_WAIT_SECONDS` | `300` | Wait between those retries. |

The throttle group exists because a production PACS may refuse further associations after a certain
volume, and a trust may want retrieval confined to out-of-hours.

**`XNAT_PORT` and `XNAT_WEB_PORT` are two different ports** (split in FLIP#993). The web UI is always host-published,
and the receiver too when `PACS_HOST` names a real PACS (`docker-compose-stack.real-pacs.yml`, FLIP#1142), so it can
complete the C-STORE return leg of a retrieval; the mocked Orthanc reaches it over the container network. They must
differ on every kit, so a trust can move to a real PACS without reallocating; `xnat-reset` refuses to deploy if
they collide or are non-numeric. The dev allocation is 8104/8105 (GSTT) and 8106/8107 (KCH).

Re-running also converges the DICOM SCP receiver onto the kit instead of re-creating it (FLIP#1456).
A receiver that already matches is not written at all, because XNAT's `PUT /xapi/dicomscp/{id}`
restarts the port's listener even when nothing changed, dropping the C-STORE return leg of any
retrieval in flight. A FLIP receiver whose AE title, port or flags drifted is updated in place with
that PUT and keeps its id. A receiver is created only when FLIP has none: on first boot XNAT's stock
`XNAT` receiver is deleted and FLIP's POSTed, as before. Any other receiver the script owns (a second
FLIP one left by a rename, or the stock one) is deleted first, and after any write the script reads
the receivers back and fails unless exactly one is left, at the kit's values. The PUT skips XNAT's
own checks, so `XNAT_AETITLE` is validated against XNAT's AE-title rule (1 to 16 printable ASCII
characters, no backslash, no leading or trailing space) before XNAT is contacted. A receiver an
operator registered for another DICOM source is left alone, but one on `XNAT_PORT` makes the run
refuse before anything is written.

`configure-xnat.sh` keeps one registration per declared PACS. The `PACS_*` variables above declare the
default PACS, the only one flagged as DQR's default query/retrieve PACS; `PACS_ADDITIONAL` declares any
others (FLIP#2015):

- It updates a registration in place when a kit-managed field drifts (host, query/retrieve
  port, label, extended-negotiation flag) or its DQR `defaultQueryRetrievePacs` or `queryable` flag is
  not what the kit says. A PACS registered by hand starts without the default flag, which the admin
  UI's "Default Q/R AE" switch leaves at No.
- It deletes every registration the kit does not declare. The delete is conditional: if such
  registrations exist while `PACS_AETITLE`/`PACS_HOST` are still the mocked-Orthanc defaults and
  `PACS_ADDITIONAL` is empty, the script refuses and exits 1 rather than remove a real PACS the
  operator never declared (FLIP#993).

This is why imaging-api needs no PACS id: its queries name none, so DQR uses the default, and each
import reads the default's id back from XNAT.

`PACS_ADDITIONAL` is a JSON list on one line of the kit, each entry
`{"name", "aeTitle", "host", "qrPort"}` with optional `"label"` (the name when left out),
`"supportsExtendedNegotiations"` (`true`) and `"availability"`
(`{"days", "start", "end", "threads", "utilizationPercent"}`: all week, all day, one thread, 100%):

```bash
PACS_ADDITIONAL=[{"name":"hospital","aeTitle":"HOSPITAL_PACS","host":"pacs.example.org","qrPort":104}]
```

Nothing is retrieved from an additional PACS: it is registered, scheduled and pinged. To change the
trust's source, exchange an entry's values with the `PACS_*` ones; both registrations keep their XNAT
ids and the default flag moves. A label left in place moves to the other registration: `PACS_LABEL`
labels whichever registration is the default, and an entry's label the one the entry describes. A
registration belongs to the declared PACS with its AE title, host and port, or failing that to the one
with its AE title when no other declared PACS shares that title, so a changed host or port updates the
same registration. The list is validated before XNAT is contacted: an entry that sets `default`, an
unknown key, a label over 100 characters, and a name, a label or an AE title with host and port
declared twice are refused. Labels include `PACS_LABEL` and the name of an entry without one: XNAT's
DQR keeps one PACS per label. The default PACS is written first, DQR taking the flag from the old one
as it saves the new, and undeclared registrations are removed last, so a run that fails part-way leaves
XNAT the default PACS it had or the new one. Like `PACS_STORE_SENDERS`, a change reaches the script
through xnat-web's environment, so apply it with `make -C trust/xnat upgrade-xnat`.

**The availability schedule is set from the kit.** Each configure run (`xnat-configure`,
`upgrade-xnat`, or the chart's `xnat-init` hook on `helm upgrade`) converges DQR's schedule for each
registered PACS onto the kit's one window per listed day. It updates drifted intervals in place,
creates missing days, and removes the days no longer listed and any extra interval on a listed day.
An unchanged schedule is not written. Removals run first, so a run that fails part-way leaves less
retrieval scheduled than agreed, and the schedule is read back after any write. A change made in
XNAT's DQR admin page is therefore reverted on the next run, and each overwrite is logged with what
it replaced, so put a window agreed with the PACS manager in the kit.

**A window cannot cross midnight (FLIP#1465).** DQR runs a window whose start is not before its end
inverted, during the day (`19:00`–`07:00` retrieves from 07:00 to 19:00), and it only looks at the
current weekday. So the configure step refuses `PACS_AVAILABILITY_START` ≥ `PACS_AVAILABILITY_END`,
with an end of `24:00` meaning the end of the day. For out-of-hours retrieval use `19:00`–`24:00`,
`00:00`–`07:00`, or whole days in `PACS_AVAILABILITY_DAYS`. Like every schedule value, this is checked
before XNAT is contacted.

## Plugins

The XNAT WAR and plugins are third-party, public upstream downloads that FLIP does not redistribute.
[`artifacts.manifest`](artifacts.manifest) lists each one for the `XNAT_VERSION` in `.env`: its kind
(`war` or `plugin`), its SHA-256 and its upstream URL. That one file serves every path that needs them:

- **Development** bind-mounts the gitignored `xnat/plugins/` directory over the image's plugins, so a dev trust needs
  that cache filled before its first start. `make up` fills it, and again after a pull that changes the manifest;
  by hand:

  ```bash
  make -C trust prepare-artifacts                          # downloads from the upstream URLs
  make -C trust prepare-artifacts ARTIFACTS_DIR=/path/to/dir   # no internet route: copy from a directory
  ```

  Neither needs AWS access, a bucket or the `aws` CLI. `make up` only **checks** the cache (`xnat-plugins-check`),
  before it stops any running XNAT. A cold cache, a jar with the wrong checksum or a jar the manifest does not list
  fails there, naming the prep step, and leaves the running stack untouched.
- **Image builds** (`make build` and the CI workflow `docker_build_xnat_web.yml`) download the WAR and plugins the
  same way and bake them into the image.
- **Deployed trusts** (Compose on stag, prod, EC2 or on-prem, and Helm) run the plugins baked into the image, so
  `make up` neither needs nor checks the host cache there.

[`scripts/xnat_artifacts.sh`](scripts/xnat_artifacts.sh) does the work. `fetch` keeps every file whose checksum
already matches, downloads the rest to a temporary name, verifies the checksum and only then moves the file into
place. A changed or truncated upstream file therefore fails the fetch instead of landing in the cache or an image.
For plugins it also removes any jar the manifest does not list: XNAT loads every jar in the directory, so a stale
version beside the new one would load both. `check` verifies the same rules and never downloads.

### Other Make targets

| Target | What it does |
| --- | --- |
| `xnat-shell KIT=<CODE>` | `docker exec -it` a bash shell in that trust's running `xnat-web` container. |
| `xnat-configure KIT=<CODE> XNAT_PROJECT=xnat<N>` | Re-run `configure-xnat.sh` + `configure-dcm2niix.sh`, and the export_mask and nifti_to_seg registrations the kit turns on, against a **live** instance, without resetting its data. On a deployed trust: `KIT=<CODE> HUB=<env> XNAT_PROJECT=flip-xnat`. |
| `create-xnat-network KIT=<CODE>` | Ensure this trust's bridge network exists, on the kit's `TRUST_NETWORK_SUBNET` when set (run for you by `up-xnat`). Refuses a bridge on another range, and a swarm overlay from before FLIP#2356, which `upgrade-trust` replaces. |
| `xnat-stack-down STACK=<project>` | `docker compose -p <project> down` (and `docker stack rm` of a swarm stack of that name, from before FLIP#2356) and **block** until its containers are gone — `docker stack rm` is asynchronous, and `xnat-reset` must not delete bind-mount sources still held by a running container. Times out at 120s. |
| `xnat-war-download` / `xnat-plugins-download` | Fill the build-context WAR / dev plugin cache from the manifest's upstream URLs (or `ARTIFACTS_DIR=<dir>`), verifying checksums (see above). |
| `xnat-plugins-check` | Verify the dev plugin cache against the manifest without downloading; run by `up-xnat` in development. |
| `test` / `unit_test` / `local_test` | The anonymization-script test pack in [`tests/`](./tests/) — pure Python, no XNAT or Docker. |

### Plugin compatibility

Pin only plugin versions compatible with `XNAT_VERSION`. Each plugin publishes a compatibility matrix (for example, the [DQR Plugin Compatibility Matrix](https://wiki.xnat.org/xnat-tools/dqr-plugin-compatibility-matrix)).

**A JDK 8-compiled plugin is not automatically broken on 1.10.** Per the XNAT 1.10.0 release
announcement, 1.10.0 runs most JDK 8-era plugins as-is; only plugins that depend on components XNAT
itself updated (notably the `dcm4che2` → `dcm4che5` DICOM library swap) need a new build. The move to
1.10.0 therefore changed two FLIP plugins and added one:

- **DQR** 2.2.0 → 3.0.0, forced by `dcm4che5` (rebuilt on JDK 21, with a thread-leakage fix).
- **Container Service** 3.7.3 → 3.8.1: the
  [CS compatibility matrix](https://wiki.xnat.org/container-service/container-service-compatibility-matrix)
  ticks **only 3.8.x** for XNAT 1.10.0 — 3.7.x support stops at 1.9.3.x, even though 3.7.3 happened to
  pass a basic conversion smoke on 1.10.0.
- **OHIF viewer** added.

The following table lists the plugin versions for the XNAT version `1.10.3` used in this environment.
The compatibility matrices stop at 1.10.0, so each plugin was also checked against the 1.10.2.1 WAR
(FLIP#1648). Apart from Container Service 3.8.1's Kubernetes client, no plugin uses a class, method or
field of XNAT's libraries that 1.10.0 has and 1.10.2.1 lacks. 1.10.3 removes nothing from that API
(FLIP#2404). An `xnat-web` image built from this manifest loads all four, and imports a study from
Orthanc through DQR with the site anonymisation applied.

| Plugin                          | Version for XNAT 1.10.3     | Installed | Last change |
| ------------------------------- | --------------------------- | --------- | ------------------- |
| DICOM Query-Retrieve Plugin     | 3.1.0                       | Yes       | Upgraded from 3.0.0 (FLIP#1816) — 3.1.0 requires XNAT 1.10.1 or newer, and marks a C-MOVE that leaves nothing in the prearchive `FAILED` instead of leaving it `ISSUED`. On FLIP's direct-archive receiver that is every C-MOVE: see the note below |
| Container Service Plugin        | 3.9.0 (JDK 21 build)        | Yes       | Upgraded from 3.8.2 (FLIP#1817); needs XNAT 1.10.1 or newer. Docker Swarm status polling loads the database less, and on Kubernetes an XNAT restart no longer marks finished containers failed. FLIP turns on its daily build-directory cleanup (see [DICOM to NIfTI Conversion](#dicom-to-nifti-conversion)) |
| Batch Launch Plugin             | 0.9.0 (JDK 8 build)         | Yes       | None — the matrix keeps BLP 0.9.0 for 1.10, and there is no later release |
| OHIF Viewer Plugin              | 3.8.0 (`-fat` build)        | Yes       | None — 3.8.0 is the plugin's XNAT 1.10 release, and there is no later release; the optional MONAI Label server registers through it — see [MONAI Label](../README.md#monai-label-optional) |

Not applicable to FLIP, but released alongside 1.10.0: **Distributed Events 2.0.0** (only needed for
load-balanced multi-node XNAT — each FLIP trust runs a single node) and **MFA 1.6.0** (FLIP does not
use XNAT-side MFA; hub auth is Cognito and imaging-api authenticates as a service account).

> **imaging-api reads DQR's import queue and history, so check every DQR major bump against it.**
> It reads them through DQR's REST API (`GET /xapi/dqr/import/queue` and `/import/history`, in
> `imaging_api/services/import_requests.py`), not DQR's tables, and `services/retrieval.py` compares
> against the literal status `"FAILED"`. A major bump carrying a `dcm4che5` rewrite could change the
> status vocabulary or the fields imaging-api reads (`id`, `xnatProject`, `accessionNumber`,
> `status` and the request times), which would silently misreport in-flight and failed imports.
> **Verified compatible (2026-07-30):** the released 3.0.0 JAR keeps
> `PacsRequest.FAILED_STATUS_TEXT == "FAILED"` (full vocabulary
> QUEUED/PROCESSING/ISSUED/RECEIVED/FAILED). On 2026-10-14 the REST reads returned the same rows as
> the table reads they replaced, for every project on a live 3.0.0 instance (FLIP#1456).
>
> **DQR 3.1.0 marks every FLIP import `FAILED` when its C-MOVE ends.** It now fails a request that
> left nothing in the prearchive (PLUGINS-323), and FLIP's SCP receiver archives directly, so the request
> ends `FAILED` with `Received zero files for study <uid> in project <project>` even when the study
> arrived. imaging-api therefore counts an executed `FAILED` as a failure only when no direct-archive
> session is receiving the study (FLIP#1816). DQR's own import history shows every import as failed.
> Verified against 3.1.0 and Orthanc (2026-11-09): the status vocabulary and the REST answers are
> unchanged, apart from two optional request fields (`subjectLabel`, `experimentLabel`) FLIP leaves unset.
>
> The DQR thread-leakage fix is also worth attention: it is plausibly related to the bulk-import
> wedging investigated in FLIP#662. What holds that wedge at bay is the directArchive JMS
> build-concurrency cap baked in by `make-xnat-config.sh` plus the raised heap in `.env`; both stay
> in place on 1.10. Re-test a large cohort pull (thousands of studies) on 1.10 + DQR 3.x before
> assuming either is no longer needed.

**Staying on 1.9 instead?** The 1.9 line's security hotfix is **XNAT 1.9.3.9**; earlier 1.9
releases carry the vulnerability 1.10.2.1 fixes. The 1.10.3 release notes name no 1.9 release with
their fixes. **DQR 2.3.2** is the thread-leak fix alone (JDK 8).

The 1.10.3 artifact set (WAR + DQR 3.1.0 + Container Service 3.9.0 + Batch Launch 0.9.0 + OHIF viewer
3.8.0) is pinned in [`artifacts.manifest`](artifacts.manifest). Every file is a public download that needs no
account. The DQR Bitbucket repository also carries `2.3.2`/`2.4.0` for the JDK 8 fallback.

### Adding or updating a plugin

One change covers every platform: the manifest, then a new `xnat-web` image.

1. Replace the plugin's line in [`artifacts.manifest`](artifacts.manifest) with the new upstream URL and its
   SHA-256 (`sha256sum <file>` on the downloaded jar). Bumping XNAT itself is the same edit on the `war` line,
   plus `XNAT_VERSION` in `.env`.
2. For a new plugin, add its id (the `id=` in the jar's `META-INF/xnat/*-plugin.properties`) to `XNAT_PLUGIN_IDS` in
   `trust/deploy/helm/check_status.py`; its test fails until you do.
3. Update the plugin compatibility table above.
4. Run `make -C trust prepare-artifacts` to refresh your dev cache. Merging rebuilds the image in CI.

## Importing data

Use the Imaging API to import data from Orthanc to XNAT.

This can also be done manually from XNAT:

- At the top of the homepage, select the **Browse > All Projects** tab.
- Open your project.
- Click on **Import from PACS** on the right-hand sidebar.
- Select **Orthanc** as your **Source PACS** (the selected SCP Receiver should default to **FLIP_XNAT:8104**, the kit's `XNAT_AETITLE`:`XNAT_PORT`).
- [Query PACS](https://wiki.xnat.org/xnat-tools/using-dqr-searching-the-pacs-and-importing-data#UsingDQR:SearchingthePACSandImportingData-Querying/SearchingforImageSessions).

## DICOM Anonymization

XNAT includes a built-in anonymization engine that processes incoming DICOM data to remove Protected Health Information (PHI) from DICOM headers. FLIP replaces the default XNAT anonymization script with a site-wide script (`anon_script.das`) built from DICOM PS3.15 Table E.1-1: it removes every attribute the Basic Profile acts on wherever it occurs (dates, times, age, sex, size and weight included, since OMOP holds them), removes every vendor private tag, replaces Patient Name and ID with the XNAT subject label, and hashes the top-level UIDs. `configure-xnat.sh` also sets the archive's file-name template, because XNAT's default names every file after its original Study Instance UID. It is not a conformant PS3.15 profile; its limits are listed in the [XNAT component docs](../../docs/source/components/component-xnat.rst) (FLIP#1513).

The anonymization script is configured automatically during XNAT initialization via `configure-xnat.sh`. It is applied to all incoming DICOM data when the SCP receiver has `anonymizationEnabled` set to `true`.

The script is covered by an automated test pack in [`tests/`](./tests/) which parses `anon_script.das`, applies the rules to a synthetic DICOM study populated with PHI in every targeted tag, and asserts the resulting dataset is clean. Run with `make unit_test` from this directory or `make -C tests unit_test`. Update `PHI_TAGS_REQUIRED` in `tests/test_anon_script_static.py` whenever you change the script's PHI coverage.

## DICOM to NIfTI Conversion

XNAT uses two mechanisms for dcm2niix conversion:

- **Command** (Container Service): The dcm2niix command is registered and enabled **site-wide** during initial XNAT setup (`configure-dcm2niix.sh`). This makes it available for manual use from the XNAT UI in any project.
- **Event Subscription** (Event Service): Per-project event subscriptions auto-trigger dcm2niix when DICOM scans are uploaded. These are created by the **Imaging API** during FLIP project creation, controlled by the `dicom_to_nifti` project setting.

The setup script (`configure-dcm2niix.sh`) intentionally does **not** create a site-wide event subscription. This ensures dcm2niix only auto-triggers for projects that have opted in via the `dicom_to_nifti` flag.

### Re-running the setup keeps every project's trigger (FLIP#1451)

A project's trigger names the dcm2niix **wrapper** by id: its action key is
`org.nrg.containers.services.CommandActionProvider:<wrapper id>`, which imaging-api takes from
XNAT's own action listing (`GET /xapi/events/allactions`). So the id must survive a redeploy.

`configure-dcm2niix.sh`, which the chart's xnat-init Job also runs (from the xnat-web image, with
`XNAT_CS_BACKEND=kubernetes`), **updates** an existing dcm2niix command in place with
`POST /xapi/commands/{id}`. That keeps the command id and the `dcm2niix-scan` wrapper's id (XNAT
matches wrappers by name) while taking every field from `dcm2niix_command.json`, the image included;
on Kubernetes without the resource keys, so conversion pods stay BestEffort (FLIP#1448). A command is
registered only when none exists, and the step refuses to choose between two.

The Container Service backend is sent again only when a field FLIP sets has drifted, and then as the
server XNAT holds with only FLIP's fields changed. `POST /xapi/docker/server` resets every setting it
leaves out, so a site's own settings, such as the retention periods below, survive a re-run (FLIP#1817).
When XNAT cannot return the server (it pings the backend inside the GET, so an unreachable backend fails
it, as does a first install), the step sends FLIP's config alone and prints a warning: that resets them.

FLIP turns on the build-directory cleanup Container Service 3.9.0 adds (`build-dir-cleanup-enabled`).
Each conversion writes its output to a directory under XNAT's build path (`${XNAT_DATA_DIR}/xnat-data/build`
on Compose, the `build` subPath of xnat-web's data volume on Helm), XNAT copies it into the scan's
`NIFTI` resource, and before 3.9.0 nothing deleted the first copy. The daily job (02:00 UTC) deletes a
build directory once every container of its launch has finished and its retention has passed: 7 days
after a completed run, 14 after a failed one, 1 after a killed one. A site can change the time and the
retention periods in XNAT; the switch itself is FLIP's, and a re-run turns it back on. Container logs are
kept in the archive, and imaging-api reads NIfTI from the archive only.

### Converting scans archived without NIfTI

A trigger fires on new scans only. `make -C trust reconvert-nifti KIT=<CODE> [PROJECT="<id> ..."]
[LAUNCH=1]` converts the archived scans that have DICOM and no NIfTI, by Container Service bulk launch
(report only without `LAUNCH=1`). What it selects, what it leaves alone and
its exit codes: [`trust/deploy/helm/TROUBLESHOOTING.md` §2.3e](../deploy/helm/TROUBLESHOOTING.md#23e-scans-archived-without-nifti-converting-the-backlog).

## Resource limits

XNAT's container service plugin can launch many containers simultaneously (e.g. multiple dcm2niix conversions during a large import). Without limits, this can exhaust host CPU and memory, causing XNAT itself to hang. Two things prevent it. Each job is a one-shot swarm service with a memory reservation (`reserve-memory` in its command), so Swarm queues the jobs that do not fit instead of starting them all at once (FLIP#2356). And the XNAT services' own `deploy.resources` cap what each can consume: Compose applies the CPU and memory `limits`, and a memory `reservation` as a soft reservation.

The development overlay (`docker-compose-stack.development.yml`) sets these constraints for `xnat-web` and `xnat-db`. EC2 deployments should also set limits, but the current instance type may be too small for the development values — adjust them to match the available resources on your target instance.

## Troubleshooting

- **`The XNAT plugin cache ... is not ready` before startup** — run `make -C trust prepare-artifacts` from the
  repository root (add `ARTIFACTS_DIR=<dir>` on a host with no internet route), then `make up` again. The message lists
  each file that is missing, has the wrong checksum or is not in the manifest.

- **`Download failed` or a checksum mismatch from `xnat_artifacts.sh`** — the WAR and plugins come straight from
  their upstream hosts (api.bitbucket.org, xnat.org, GitHub), with no FLIP mirror in between, so an upstream outage or a
  re-published file stops `prepare-artifacts`, the local image build and the CI `xnat-web` build alike. Open the URL from
  the message: if the host is down, retry later (in CI, re-run the workflow). Locally, a copy of the files from another
  machine works now: `make -C trust prepare-artifacts ARTIFACTS_DIR=<dir>`, still checked against the manifest. A
  checksum mismatch means the upstream file changed; do not edit the manifest to match until the new file is
  confirmed to be the intended release.

- **XNAT serves its login page but configuration reports plugin-route 404s** — inspect
  `trust/xnat/xnat/config/configure-xnat-<stack>.log` on the host that ran the bring-up. Once the plugin cache is
  repaired, rerun the individual Trust with
  `make -C trust/xnat up-xnat KIT=<CODE>`. This target intentionally resets that development XNAT's data. If the
  running instance already has the correct plugins and only configuration needs retrying, use
  `make -C trust/xnat xnat-configure XNAT_PROJECT=xnat<N>` instead.

- **"Error: Cannot import" when importing studies from PACS** — the DICOM SCP Receiver lacks the `dqrObjectIdentifier` identifier. `make up` sets it; on an instance configured by hand, set the identifier to `dqrObjectIdentifier` and enable custom processing under **Administer > Site Administration > DICOM SCP Receivers > FLIP_XNAT** (the kit's `XNAT_AETITLE`).

- **`DockerRequestException` on container launch** — Container Service 3.4.3 is incompatible with Docker 25+ ([known issue](https://groups.google.com/g/xnat_discussion/c/2kh3J-p_8bE), [3.5.0 release notes](https://bitbucket.org/xnatdev/container-service/src/master/CHANGELOG.md)); 3.6.2+ fixes it. FLIP pins a later release (see [Plugin compatibility](#plugin-compatibility)), so you should only see this with an older plugin jar loaded.

- **Container can't find data** — Path translation between the XNAT container and host was not configured. Now set automatically during `make up`.

## Attribution

This directory contains Docker configuration derived from the XNAT docker-compose
project maintained by Washington University School of Medicine.

Original source: <https://github.com/NrgXnat/xnat-docker-compose>

Modifications were made to integrate with the FLIP Trust Services layer.
