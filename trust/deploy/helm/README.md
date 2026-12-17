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

# FLIP Trust — Kubernetes Helm Chart

> **Deploys: trust only.** No Central Hub component is defined by this chart. The hub is still involved —
> the trust must be registered on it to get its kit file (see [Quickstart](#quickstart)). The same stack
> as Docker Compose is [`../`](../README.md); the cluster itself is provisioned outside this repo. See
> [where things live](../../../deploy/README.md#where-things-live) for the layout rule.

This Helm chart deploys the FLIP trust-side services on Kubernetes. It follows
the same **zero inbound trust** architecture as the Docker Compose deployment:
trust services only make outbound connections to the Central Hub and the FL
server; no inbound ports are exposed from the K8s cluster.

> **Deployment status.** The chart is validated on single-node k3s, AKS and Amazon EKS, and includes
> kit staging, default-deny ingress, audited egress rules, least-privilege
> service accounts, and stateless-workload hardening. Review the
> [known limitations](#known-limitations), particularly storage and Pod Security
> constraints, before selecting it for a production Trust.

> **Deploying a trust?** The operator guide — prerequisites, staging the FL kit, deploying,
> the `HELM_TIMEOUT` wait budget, verifying, upgrading and uninstalling — is
> [Deploy on an existing Kubernetes cluster](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-flip-node-kubernetes.html).
> This README is the chart's reference: values, secrets, internals and development notes.

## Quickstart

The full walkthrough, with who runs each step, is in the
[operator guide](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-flip-node-kubernetes.html).
The commands, from the repo root:

```bash
# Hub side, once (FLIP admin) — produces trust/.env.<CODE>.<env>
make new-trust TRUST_CODE=<CODE> TRUST_NAME="<Human Name>" HUB=<env>
make -C deploy/aws register-trusts KIT=<CODE> HUB=<env>
make sync-trust-kit KIT=<CODE> HUB=<env>

# Cluster side (trust operator)
python3 trust/deploy/helm/scripts/generate_values.py \
  --env-file trust/.env.<CODE>.<env> --output-dir build --secrets-file trust/deploy/helm/values-secrets.yaml
make -C trust/deploy/helm stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<slot kit dir> KUBE_CONTEXT=<ctx>
make -C trust/deploy/helm stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<vocabulary folder> KUBE_CONTEXT=<ctx>  # "OMOP core vocabulary"
make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>
make -C trust/deploy/helm status && make -C trust/deploy/helm smoke-cstore
```

Equivalent raw Helm for the install step:

```bash
helm upgrade --install trust-release ./trust/deploy/helm/ \
  --namespace flip-trust --create-namespace \
  -f trust/deploy/helm/values.yaml \
  -f trust/deploy/helm/values-secrets.yaml \
  -f trust/deploy/helm/k8s-trust-<CODE>.yaml
```

## The published chart

Every platform release publishes this chart to GHCR as an OCI artifact, versioned with the
release (FLIP#1646):

```bash
helm pull oci://ghcr.io/londonaicentre/charts/flip-trust --version 0.13.0
```

The chart version, `appVersion` and `global.image.tag` all carry that same release, so
`flip-trust:0.13.0` deploys v0.13.0's images and nothing else. In-tree the chart is deliberately
*un*versioned — `version: 0.0.0-dev` with a floating image tag — because a development checkout
should deploy what you built, not the last release. `scripts/package_chart.py` publishes it: the
chart version and `appVersion` go to `helm package --version/--app-version`, and only
`global.image.tag` is stamped into `values.yaml`, since helm has no flag for a default value. It is
runnable by hand for a dry run:

```bash
python3 trust/deploy/helm/scripts/package_chart.py --version v0.13.0 --no-push
```

Pushing requires `helm registry login ghcr.io`. The release workflow publishes the chart after the
image builds go green and before the production apply, so a published chart always references
images that exist.

## How the Make targets work

- **`sync-kit`** reads `trust/.env.<CODE>.<env>`, patches the per-trust keys (`trust-api-key`,
  `trust-internal-service-key[-header]`, `aes-key-base64`) into the chart's Secret
  (`trust-release-flip-trust-secrets`) over kubectl's TLS channel — never to disk — and writes the
  secret-free override `k8s-trust-<CODE>.yaml` (hub URL, FL backend, AWS region, `flClient.kitHostPath`
  from `fl-kit/` under the kit's `FLIP_DATA_ROOT`, else its `FL_KIT_DIR`). It stamps a newly created Secret with Helm ownership metadata so the
  first install can adopt it, and regenerates the FL-server egress port (and `flClient.nvflare.serverPort` or,
  for Flower, `flClient.flower.superlink`) on every run so upgrades never lose them. The port is the kit's
  `FL_EDGE_PORT_OVERRIDE`, else `FL_EDGE_PORT`, else `FL_SERVER_PORT`. `sync-kit-override` writes only
  the override; `patch-kit-secrets` only patches the Secret and restarts what reads it: the API
  deployments the release has (trust-api, data-access-api, imaging-api) every time, and an FL client only when
  the Secret's trust-internal service key or header name is no longer what that client was last restarted with
  (it says which), so a routine redeploy leaves a running FL job alone. It tells by a sha256 of the two entries
  kept in the annotation `flip/internal-service-key-sha256` on the client's Deployment, so a key that `sync-kit`
  patched earlier still restarts the client here; a client with nothing recorded yet is restarted only if this
  run changed the Secret. An FL client that was not ready, awaiting its kit or a free GPU, is restarted but not
  waited on. A Secret that cannot be read stops the target before anything is restarted.
- **`deploy-trust-k8s KIT=`** runs `sync-kit-override`, then `deploy-release` and `xnat-init` with that
  override, then `patch-kit-secrets` — even when a step failed, so trust-api never polls with a stale key
  (#595) — and fails if any of the three did, naming which one. Without `KIT=` it is plain `deploy`, which is also all the repo-root
  `make deploy-trust-k8s` forwards to.
- **`deploy`** is `deploy-release` then `xnat-init`. **`deploy-release`** depends on `preflight` (`scripts/preflight.sh`: tools and versions, cluster reachability,
  the chart files, the kit when `KIT=` is given, `helm lint`) and passes `--timeout $(HELM_TIMEOUT)` but
  **not** `--wait`: the rollout is waited for afterwards by `scripts/rollout_wait.py`, scoped to the core
  workloads, because `--wait` is all-or-nothing and one permanently-Pending optional pod (an idle GPU
  `fl-client`) would fail every upgrade — see
  [Why the rollout wait is scoped](#why-the-rollout-wait-is-scoped-and-not-helm---wait).
- **`HELM_TIMEOUT`** (default `45m`) is the deploy's wait budget. On the Makefile path it bounds, each
  separately: helm's remaining hooks (`omop-vocab-load`, `trust-seed`), the rollout wait (ONE budget
  shared by all the core workloads, not one each), and the `xnat-init` step's delete of the previous Job
  and its `kubectl wait`. It bounds the waits, not the Jobs — they have no `activeDeadlineSeconds`, so
  a Job keeps running after its wait expires. Raising one of the init job's internal budgets
  (`templates/xnat-init-job.yaml`) without this changes nothing. A plain `helm install` (the chart's
  default, xnat-init as a post-upgrade hook) still waits on that hook under helm's own timeout; set too
  low it reports `resource Job/... not ready` after the new pod spec is already applied, which is how a
  corrected plugin roster sat undeployed across five upgrades in FLIP#1228 — see
  [TROUBLESHOOTING §2.7](TROUBLESHOOTING.md#27-c-echo-passes-c-store-aborts-abstractmethoderror-in-dicomlog).
- **`HUB`** takes the platform's three values — unset (development), `stag`, `prod` — and is itself the
  kit-file token (`trust/.env.<CODE>.<hub>`). The Makefile resolves the kit file through
  `deploy/env_mode.mk`'s `kit_file` and passes it to `scripts/preflight.sh` as `KIT_FILE` and to
  `sync_k8s_kit.py` as `--kit-file`, so the checklist reads the kit the site actually has.
- **`stage-kit`** detects the backend from the kit's shape (FLARE `startup/`, Flower `certificates/` +
  `keys/`), chowns to that image's uid (1000 / 49999), empties the kit path (`fl-kit/` under the kit file's `FLIP_DATA_ROOT`, else its `FL_KIT_DIR`) before the copy so a
  re-stage leaves no stale credentials, and pre-creates the subPath directories the chart mounts. On a
  kind node it copies with `docker cp`; on any other node (k3s, a VM) through a short-lived root pod pinned
  to the node with that path as a hostPath, and `kubectl cp` (`scripts/stage-to-node.sh`, FLIP#1958).
  That needs RBAC to read nodes and to create and exec into the pod, as good as root on the node. A cluster that
  will not run the pod (the image out of reach, an admission policy) gets the same steps printed as one command
  to run as root on the node (FLIP#1477). Under Pod Security `baseline` the chart's own hostPath mounts are refused
  too, so use the kit Secret there. `stage-vocab` goes the same way.
- **`undeploy`** (aliases `down`, `undeploy-trust-k8s`) refuses a release recorded in both Helm stores, asks for a typed `yes` (`YES=1` skips it), then is `helm uninstall`. Every standalone PVC in the
  chart has no `helm.sh/resource-policy: keep`, so uninstall deletes them (orthanc, xnat-web,
  data-access-api's cohort snapshots, grafana, shared images, MONAI Label's models); only StatefulSet `volumeClaimTemplates`
  (`omop-db`, `xnat-db`, `loki`) survive.

### Secret field ownership under Helm 4 (server-side apply)

Helm 4 applies the release **server-side**, so the API server tracks which manager owns
each field. `patch-kit-secrets` writes the kit's three per-trust keys
(`aes-key-base64`, `trust-api-key`, `trust-internal-service-key`) into the chart's Secret
with `kubectl patch`, i.e. under field manager `kubectl-patch`, while the chart itself
templates those same keys from `values-secrets.yaml`. When the two **disagree**, the next
`make deploy` is refused:

```
Error: UPGRADE FAILED: conflict occurred while applying object flip-trust/trust-release-flip-trust-secrets
/v1, Kind=Secret: Apply failed with 3 conflicts: conflict with "kubectl-patch" using v1: .data.trust-api-key
```

That refusal is a **safety property, not a defect** — the release stays on its last working
revision instead of overwriting live trust credentials — so the chart tooling removes the
disagreement rather than silencing it: `sync-kit` and `patch-kit-secrets` realign the
matching `values-secrets.yaml` slots with exactly what they patched, which makes helm's
apply a no-op on those fields. Nothing else in the file is touched (the hand-filled XNAT /
Orthanc slots and the comments survive), a file it rewrites is left `0600` whatever its mode
was, and the kit remains the single source of truth for the per-trust keys.

The realign is **verified by parsing, not by matching lines**: after the in-place edit the
result is `yaml.safe_load`ed and compared with the values just patched, and a key that
parses as more than one entry under `secrets.data` — however it is quoted or spaced — is
refused with nothing written. A slot whose value continues on the line(s) below it (a block
scalar in any form, or a scalar wrapped across lines) is refused for the same reason: a
single-line rewrite would orphan the continuation. A refusal always reports that the cluster
Secret **was** patched and only the file was left behind; fix the file and re-run, the
command is idempotent.

Three fixes that look right and are not:

| Approach | Why not |
|---|---|
| `helm upgrade --force-conflicts` / `--take-ownership` | Hands ownership back by **overwriting the live keys with whatever `values-secrets.yaml` holds** — a stale value, or none at all, since `templates/secrets.yaml` omits an empty slot. A routine redeploy would silently revert the trust's API key and the trust would poll the hub with a dead credential. |
| `kubectl patch --field-manager=helm` | Does not help: a patch is an *Update* operation, a different `managedFields` entry from helm's *Apply*, so the same conflict is simply re-reported as `conflict with "helm"` (verified on Helm 4.3 / Kubernetes 1.37). |
| `kubectl apply --server-side --field-manager=helm` of the three keys | Worse: a **partial** apply prunes every key that manager owns and did not list, emptying the XNAT / OMOP / Orthanc slots out of the same Secret (verified). |

If you hit the conflict on a deployment that predates this change, re-run
`make -C trust/deploy/helm patch-kit-secrets KIT=<CODE> HUB=<env>` once — it realigns the
values file with the live keys — then redeploy. Helm 3 never applies server-side and is
unaffected either way; the chart needs no version switch.

### Verify the DICOM ingest path

How `make status` and `make smoke-cstore` decide. Polling green does not mean imaging works: the two
share no code, so the operator guide has operators run both.

`status` asks XNAT in every running `xnat-web` pod, as the service account (the credential on
curl's stdin), which plugins it lists (`GET /xapi/plugins`) and whether its DQR route answers
(`GET /xapi/dqr/settings`). It fails on:

- a plugin in `XNAT_PLUGIN_IDS` (`check_status.py`) that XNAT does not list;
- a DQR route that answers 404 (XNAT lists a plugin whose configuration failed to load);
- an XNAT that answers wrongly (not 200, or not a JSON object).

For any of these, see the `tomcat` container's startup log. XNAT lists plugins by id, not by file name (`container-service` is
`containers`), hence the map; a test keeps it in step with the manifest the image is built from.
A pod nothing answers on is a warning, which does not fail `status`. A pass names each plugin's
version as XNAT reports it. A plugin can load and still abort every C-STORE in the importer (a
manifest that pairs it with the wrong XNAT core), which is why `smoke-cstore` stores a real
object through the PACS rather than trusting `status` or a C-ECHO: C-ECHO never reaches the
importer and passes throughout.

`smoke-cstore` passes when Orthanc reports 0 failed instances **and** XNAT shows receiver-side
evidence that the object landed. It polls for that evidence, strongest first:

1. a new prearchive object carrying the UID just sent (`SOPInstanceUID`, else `StudyInstanceUID`);
2. a new line in XNAT's `received.log` since the mark taken before the store;
3. last resort, reported as such: a new prearchive object by arrival time alone. This counts as a pass only where `received.log` does not exist on the receiver.

When that last reading is the only evidence and `received.log` exists but gained no line, the run exits **2 — inconclusive**. `make smoke-cstore` surfaces that as a loud warning rather than a Make failure; exit 1 stays a real failure. The `received.log` line is the normal path here: the
FLIP receiver runs with `anonymizationEnabled: true` and `anon_script.das` hashes the
Study/Series/SOP UIDs, so the stored object does not carry the UIDs Orthanc holds and the UID
match cannot fire. That line means *a new receipt during the window, preferring lines from
`SENDER_AE` when they are distinguishable* — it does not identify the object, and a concurrent
import from the same PACS cannot be told apart (proper matching of the stored object is a
follow-up). It does **not** require `dicom.log` to grow — that is the receiver's *error*
log, not its receipt log, and this deployment never writes it at all; its growth is reported as
context and is never a success route. The importer-crash signatures still fail the run, read
from `dicom.log` and the container log alike. See
[TROUBLESHOOTING §2.7](TROUBLESHOOTING.md#27-c-echo-passes-c-store-aborts-abstractmethoderror-in-dicomlog).

## Configuration Reference

### Global Settings

| Parameter | Default | Description |
| ----------- | --------- | ------------- |
| `trustName` | `Trust_1` | Name of this trust institution |
| `trustNumber` | `1` | Numeric identifier for this trust |
| `environment` | `production` | Deployment environment (production, stag, dev) |
| `logLevel` | `INFO` | Log level for all services |
| `flBackend` | `nvflare` | FL backend: `nvflare` or `flower` |
| `governance.document` | `""` | The trust's governance policy document — the TOML itself, not a path (FLIP#1259). Empty = no document: the platform defaults apply and nothing is mounted. See [Trust governance policy](#trust-governance-policy-flip1259) |
| `awsRegion` | `eu-west-2` | AWS region for S3 access |
| `imagePullSecrets` | `[]` | Registry credentials for private images |
| `namespace.create` | `false` | Whether the chart creates the namespace (with the `podSecurity.*` labels). `make deploy` creates it with kubectl instead, without those labels |
| `namespace.name` | `""` | Namespace name (defaults to release namespace) |
| `trustData.version` | `20261215` | Mock trust-data version — a git tag on the Hugging Face dataset the trust-seed hook fetches at. One value for both stores |
| `trustData.hfRepo` | `londonaicentre/trust-data` | The dataset the seed fetches from |
| `trustData.seed.enabled` | `true` | Run the `trust-seed` post-install/post-upgrade hook (FLIP#1187): this trust's slice of `projects` into omop-db and, with `orthanc` on, Orthanc — each only while it is empty (no imaging row, no study; FLIP#2111), so an upgrade of a seeded trust loads nothing. `sync-kit` sets it `false` from the kit's `TRUST_DATA_SEED=false`, for a trust with real data (FLIP#1687), and any Makefile render or deploy naming that `KIT` passes `--set trustData.seed.enabled=false` |
| `trustData.seed.reseed` | `false` | Seed a store that already holds data, Orthanc clearing the listed projects first. Leave it off: `make reseed KIT=<CODE> HUB=<env>` sets it for one run of the seed Job, how a seeded trust moves to a new `trustData.version` |
| `trustData.seed.omop` / `.orthanc` | `true` / `false` | Which stores to seed. Orthanc is off by default: ~2 GB of DICOM per trust, posted over REST (minutes, once) |
| `trustData.seed.projects` | `cxr_project` | Published projects to load (`omop-csv/<project>/` + `dicom/<project>.tar.gz`). One list for both halves, so only projects the dataset carries both for; spleen and brain_mri publish tables only since FLIP#1221 and regenerate their DICOMs locally, which no in-cluster hook can do |
| `trustData.seed.sourceTrust` | `""` (= `trustNumber`, wrapped round `numTrusts`) | The dataset partition (`source_trust`) this trust receives |
| `trustData.seed.sourceRef` | `""` (= the release's ref) | FLIP git ref the seed tools are installed from at run time. Empty takes it from the tag trust-api runs (FLIP#2118): `vX.Y.Z` (pre-releases too) as it is, `sha-<sha>` its commit, `prod`/`main` `main`, `stag`/`develop` `develop`. With seeding on, any other tag fails the render until this is set |
| `trustData.seed.dicomVocabBundle` | `vocab_dicom_paulnagy_20260109` | The Apache-licensed DICOM vocabulary bundle loaded before the rows |
| `trustData.seed.forceDicomVocab` | `false` | Recovery only: reload the DICOM vocabulary over one that reports itself present. The load skips on a single concept committed before the bulk load, so a Job killed between them leaves a half-loaded vocabulary every later upgrade skips. Set for one upgrade, then put it back |
| `trustData.seed.image.*` | `ghcr.io/londonaicentre/mirror/astral-sh/uv@sha256:…` | The uv image the hook runs in: FLIP's mirror, pinned by digest (`trust/deploy/mirror-images.manifest`) |
| `trustData.seed.workDirSize` | `8Gi` | Scratch emptyDir for the fetched tables, vocabulary zip and DICOM sets |

#### Upgrading: xnat-db moves from PostgreSQL 12 to 16 (FLIP#1812)

PostgreSQL 16 cannot open a PostgreSQL 12 cluster, so this upgrade has to dump and restore XNAT's
database. The chart does it: a **pre-upgrade hook** (`xnat.db.migrateDump`,
`templates/xnat-db-migrate-job.yaml`) reads the volume, and when the release's xnat-db image is on a
newer major it scales `xnat-web` to zero and writes a dump of the `xnat` database beside the running
cluster on the `xnat-db` volume. The new image keeps its cluster in `pg16/` below the mount, restores
the dump there on its first start before it accepts connections, and leaves the PostgreSQL 12 cluster
in place for a rollback. `make xnat-db-remove-old-cluster` shows it, and `YES=1` deletes it once the
site is confirmed.

Being a hook, it is taken by every Helm path — `make upgrade-trust-k8s`, a plain `helm upgrade` of the
published chart, and the auto-upgrade agent — and needs no `pods/exec`. If the dump fails, the hook
scales `xnat-web` back to where it was and fails, so the `helm upgrade` stops and the trust keeps
serving on the old release; if it succeeds, `xnat-web` stays at zero and the upgrade itself brings it
back onto the restored database. The hook does nothing when the volume is already on the image's
major — so an ordinary release upgrade, and an upgrade with `xnat.image.pin` set to an older release,
passes straight through it.

**Helm has to wait longer than the hook can take**, or it stops waiting on a dump that is still
running and leaves `xnat-web` at zero on an upgrade that has already failed. The hook's own ceiling is
`xnat.db.migrateDump.timeoutSeconds` (1800 s) plus the Job's 300 s and a pull margin, so
`HELM_TIMEOUT` defaults to 45m here and `preflight` refuses a shorter one
(`scripts/check_helm_timeout.py`); the auto-upgrade agent derives its `--timeout` from the release's
values the same way. A plain `helm upgrade` needs `--timeout` above that ceiling too — with the
defaults, 40m or more.

`xnat.db.persistence.pgdataSubdir` keeps its value: it now names the part of the volume xnat-db
mounts (`subPath`) rather than setting `PGDATA`, so `pgdata` on AKS and EKS still finds the old
cluster where it was. With the hook switched off (`xnat.db.migrateDump.enabled=false`) no dump is
taken, and the new xnat-db then refuses to start beside the old cluster rather than start XNAT
empty. To recover:

1. Roll back with `xnat.image.pin` (or `XNAT_TAG` in the kit) and redeploy.
2. Delete the `xnat-db` pod. The StatefulSet is `OrderedReady`, so Kubernetes does not replace a crash-looping pod with the pinned image on its own.
3. Once xnat-db is up on the old release, remove the pin and upgrade again. With the pin left in, the upgrade keeps xnat-db on 12.

After a rollback the old cluster has run again, so the earlier dump and `pg16/` are out of date and
xnat-db refuses them; the next upgrade's hook takes a fresh dump and moves that `pg16/` aside as
`pg16.replaced-<timestamp>/` for `xnat-db-remove-old-cluster` to delete. The first start's restore
runs inside the postStart hook's wait, which is now an hour.

#### Upgrading: `trustData.version` replaces the two per-store pins (FLIP#1100)

**This is a breaking change to the chart's values interface.** `omopDb.initJob.dataVersion` and
`orthanc.initJob.dataVersion` are gone, replaced by the single `trustData.version` — the data
version is now one git tag covering OMOP *and* Orthanc, so two independently pinned values could
no longer describe a coherent state.

Helm ignores unknown keys silently, so a values file still pinning the old keys keeps installing —
it simply stops taking effect, and the deployment follows the new default for both stores. Since
FLIP#2111 the seed hook fills only an empty store, so a seeded trust keeps its data until `make reseed
KIT=<CODE> HUB=<env>`, but a fresh install (or an emptied store) gets the new default. That is a silent change of
the data version it seeds, not an error, so **check your values file before
upgrading**:

| Before | After |
| ------ | ----- |
| `omopDb.initJob.dataVersion: "<v>"` | `trustData.version: "<v>"` |
| `orthanc.initJob.dataVersion: "<v>"` | `trustData.version: "<v>"` (same value — one pin covers both) |

Pinning a version that predates the single-copy dataset layout is not supported: from `20260729`
onwards every artefact is fetched at an unversioned path resolved at the tag.

The templates read the pin through Helm's `required`, so an empty `trustData.version` fails at
template time instead of 404-ing inside the seed hook.

#### Upgrading: the volume snapshots are gone (FLIP#1187)

`omopDb.initJob.*` and `orthanc.initJob.*` — the Jobs and initContainers that untarred a
`trust<N>_pgdata.tar` / `trust<N>_orthanc_data.tar` volume snapshot into each PVC, from S3 or
Hugging Face — no longer exist. Both stores now start on empty PVCs (omop-db initialises its
schema and roles on first start; Orthanc its index, on a PVC `fsGroup` 999 hands it) and the
`trust-seed` hook fills them from the canonical per-project tables and DICOM sets, so the same
loader serves dev, EC2 and Kubernetes. Helm ignores the retired keys silently — an old values
file still installs, with the seed's defaults in force — so move any override across:

| Before | After |
| ------ | ----- |
| `omopDb.initJob.enabled: false` (pre-seeded PVC) | `trustData.seed.omop: false` |
| `orthanc.initJob.enabled: true` | `trustData.seed.orthanc: true` |
| `omopDb.initJob.s3Bucket` / `archiveName` (S3 snapshot) | no equivalent — the mock data is fetched anonymously from Hugging Face; an air-gapped cluster pre-seeds the PVCs by hand |
| `omopDb.initJob.awsProfile` / `.hostAwsMount` | none — they only ever served the vocab-load hook, which reads a staged folder since FLIP#923 |

An existing PVC restored from a snapshot keeps working: the hook's OMOP half replaces only the
listed projects' rows and its Orthanc half dedupes on `SOPInstanceUID`, so the first upgrade
onto this chart re-loads the same data over what the snapshot held.

The hook needs egress to `huggingface.co` (the dataset), `github.com` / `raw.githubusercontent.com`
(the tools, at the release's own ref or `trustData.seed.sourceRef`) and PyPI (their dependencies), plus the in-cluster
`omop-db` and `orthanc` services. It runs after the vocab-load hook (weight 6 after 5); on a
cluster that never loads the licensed vocabulary the rows still land — the DICOM vocabulary is
loaded first so their imaging concepts resolve.

#### Upgrading: the chart no longer fetches the FL kit

The chart holds no AWS credentials and never fetches the FL participant kit; it is staged onto the
node out-of-band (`make stage-kit`, see the operator guide). A values file written for the S3-fetch
version fails to render. Delete the removed values from your overrides:

| Removed | Replacement |
| ------- | ----------- |
| `flClient.kitFromS3`, `flClient.nvflare.kitFromS3.*`, `flClient.flower.kitFromS3.*` | `flClient.kitHostPath` (now **required** when `flClient.enabled`) |
| `flClient.hostAwsMount.enabled` / `.readOnly` | none — the fl-client mounts no AWS credentials |
| `flClient.s3EndpointOverride` | none |
| the `s3-access-key-id` / `s3-secret-access-key` / `aws-session-token` secret keys | none — drop them from your generated `values-secrets.yaml` and from any existing Secret |
| `make patch-aws-creds` | `make stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<kit dir> KUBE_CONTEXT=<ctx>` |

The failure mode if you miss one is loud rather than silent: an unknown value is ignored by
Helm, but a missing `flClient.kitHostPath` fails the render by name, and a kit that never
reached the node leaves the pod `Pending` on a `hostPath type check failed` event.

#### Upgrading: the chart no longer downloads XNAT plugins

`xnat.web.plugins` (`enabled`, `image`, `urls`) is gone with the `download-plugins` init container
and the `emptyDir` it filled. XNAT runs the plugins built into the `xnat-web` image, from the same
manifest the chart's list matched, so the upgrade replaces the pod once and changes no plugin
version. A release that pins an older `xnat-web` image (`xnat.image.pin`) now runs that image's
own plugins, which match its core. Helm ignores the retired keys, so delete them
from your overrides; a plugin version now changes only with the image (`trust/xnat/README.md`,
"Adding or updating a plugin").

### Secrets

| Parameter | Default | Description |
| ----------- | --------- | ------------- |
| `secrets.create` | `false` | Whether the chart creates a Secret resource |
| `secrets.existingName` | `flip-trust-secrets` | Name of existing Secret |
| `secrets.data.*` | `""` | Secret key-value pairs, as plain text (`templates/secrets.yaml` base64-encodes them) |

### Trust governance policy (FLIP#1259)

A trust can state its whole runtime access policy in one optional TOML document instead of in the
individual settings above. Three sections, each read by the service that enforces it:

| Section | Read by | Effect |
| ------- | ------- | ------ |
| `[disclosure]` | data-access-api | `min_cohort_size` — may RAISE the kit's `COHORT_QUERY_THRESHOLD`, never lower it |
| `[access]` | data-access-api | permit/deny rules over project + operation (`cohort.statistics`, `cohort.dataframe`, `cohort.accession_ids`), decided the same way whatever their order |
| `[fl_privacy.nvflare]` | fl-client (FLARE only) | the site update-privacy filter — an alternative to `FL_SITE_PRIVACY_*`, never both |

The document is **optional and additive**. Left empty — the default — the platform defaults apply
exactly as before: no ConfigMap, no volume, no mount, no env var, and a default install's pod specs
are the ones they were before this value existed. [`../../governance.example.toml`](../../governance.example.toml)
is a worked example of every section; [`trust/README.md`](../../README.md#trust-governance-policy-optional)
explains how rules are decided.

**How it reaches the pods.** The value is the document *itself*, not a path — a path on the deploy
host means nothing inside a pod. The chart renders it into a ConfigMap
(`<release>-flip-trust-governance`). `data-access-api` mounts it **read-only** at `/app/governance.toml`,
with `ACCESS_POLICY_FILE` pointing there. The FLARE fl-client never mounts it — researcher code runs
in that container — but its `governance-extract` init container, in the same image, writes the
`[fl_privacy]` table alone to an emptyDir the client reads read-only; an invalid document fails the
init container and the client does not start. The Flower client gets none of it. The file is
operator-owned, and the hub can neither set nor read it.

Pods roll on what they read: `data-access-api` carries a `checksum/governance` of the whole ConfigMap;
the fl-client carries `governance.flPrivacyChecksum`, which sync-kit sets to the digest of its section
alone, so an `[access]`-only edit leaves a running FL job alone. An edit to `[fl_privacy.nvflare]`
does roll the fl-client and interrupts its job: apply one between runs.

**To deploy one** — through the kit, not by hand:

```sh
# 1. Point ACCESS_POLICY_FILE at the document in trust/.env.<CODE>.<env> (a path resolved against
#    trust/, as Compose resolves it), then validate: both halves, through the loaders the services
#    themselves run, including a site privacy section on a Flower trust and a filter in both places.
make -C trust check-governance KIT=<CODE> HUB=<env>

# 2. Deploy. Both targets regenerate k8s-trust-<CODE>.yaml from the kit first: sync-kit embeds the
#    document as governance.document, validates it again, writes flPrivacyChecksum, and carries the
#    kit's COHORT_QUERY_THRESHOLD and FL_SITE_PRIVACY_* to the chart.
make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env>    # or upgrade-trust-k8s
```

Do not set the document with `helm upgrade --set-file governance.document=…`. The next
`deploy-trust-k8s` or `upgrade-trust-k8s` passes the `-f` files without `--reuse-values`, and a policy
set that way silently disappears from the release. A document the sync cannot read, or one the
services would refuse, fails the sync by name, so nothing is deployed.

Only a tighter policy is accepted: an unknown section or key, a misspelt action, a project id that is
not a UUID, a rule without an `effect`, an empty document, or a `min_cohort_size` below the kit's
floor stops the service at startup rather than being ignored. On a running trust that reads as a
`data-access-api` pod that will not come back up, or a `governance-extract` init container whose log
carries `[site-privacy] FATAL: ...` — see
[TROUBLESHOOTING §8](TROUBLESHOOTING.md#8-trust-governance-policy-flip1259).

### Service-Specific Settings

Each service has a configuration block with the following common structure:

```yaml
serviceName:
  enabled: true               # Deploy this service
  image:
    repository: ghcr.io/...   # Container image repository
    tag: stag                 # Image tag
    pullPolicy: Always        # Image pull policy
  replicas: 1                 # Number of pod replicas
  service:
    port: 8000                # Service port
    type: ClusterIP           # Service type (ClusterIP, NodePort, LoadBalancer)
  resources:
    requests:
      memory: "512Mi"
      cpu: "250m"
    limits:
      memory: "1Gi"
      cpu: "500m"
```

Available services:

| Service Block | Description | Stateful? |
| --------------- | ------------- | ----------- |
| `trustApi` | API gateway, polls Central Hub | No |
| `imagingApi` | DICOM image retrieval | No |
| `dataAccessApi` | OMOP database queries | Yes (the approved-cohort store) |
| `flClient` | FL participant | No |
| `omopDb` | OMOP PostgreSQL database | Yes |
| `orthanc` | DICOM PACS server | Yes |
| `xnat.web` | XNAT Tomcat web application | Yes |
| `xnat.db` | XNAT PostgreSQL database | Yes |
| `webProxy` | HTTPS proxy for the web UIs: XNAT, Orthanc, MONAI Label | Yes (the generated CA) |
| `observability.loki` | Log aggregation | Yes |
| `observability.alloy` | Log collection agent | No (DaemonSet) |
| `observability.grafana` | Metrics dashboard | Yes |
| `monailabel` | Optional AI-assisted annotation in the XNAT OHIF viewer (off by default) | Yes |

### MONAI Label (optional)

Off by default — needs an NVIDIA GPU node and a ~10.4 GB image. Enable with:

```yaml
monailabel:
  enabled: true
  publicUrl: "https://<node-ip>:30445"  # REQUIRED: web-proxy's address for it, as the clinician's
                                        # BROWSER reaches it; XNAT stores it and never proxies it
webProxy:
  tls:
    hostnames: ["<node-ip>"]            # the certificate must name the address in publicUrl
  listeners:
    monailabel:
      service: {type: NodePort, nodePort: 30445}
      allowedCIDRs: ["10.0.0.0/8"]      # who may reach it
```

Chart-specific notes (the full operational guide, including the stock-viewer quirks, is
[trust/README.md#monai-label-optional](../../README.md#monai-label-optional)):

- Reads DICOM straight off xnat-web's archive PVC (read-only `archive` subPath). With the
  default `ReadWriteOnce` storage the pod is pinned to xnat-web's node
  (`coScheduleWithXnat: true`); only set it `false` on an RWX storage class.
- Its Service stays `ClusterIP`: browsers reach it only through web-proxy's `monailabel` listener,
  over HTTPS (see [Opening the trust web UIs](#opening-the-trust-web-uis)). The OHIF viewer is served
  over HTTPS, so a plain-`http://` `publicUrl` is blocked by the browser as mixed content.
- The API is unauthenticated (`monailabel.authEnable` is upstream's own switch and needs an OAuth
  realm FLIP does not run) and holds the XNAT service-account credentials, so the listener's
  `allowedCIDRs` is required once it is exposed: list the subnets your clinicians browse from.
- Pretrained weights (incl. the ~900 MB SAM checkpoint) persist in the
  `<release>-flip-trust-monailabel-models` PVC; first start on a cold volume takes minutes (the startup
  probe allows 30).
- The chart's XNAT image already carries the `ohif-viewer` plugin, as every FLIP XNAT does, so
  there is no extra plugin step.
- **Saved masks become NIfTI.** With `monailabel.enabled`, the `xnat-init` Job also registers XNAT's
  `export_mask` command (`trust/xnat/xnat/config/configure-export-mask.sh`, as `xnat-configure` does on
  Compose), which adds to each DICOM-SEG saved in the viewer the NIfTI that FL training reads. The next
  deploy registers it on a trust that is already up. Setting `monailabel.enabled` back to `false` leaves the
  command and its subscription in XNAT: delete them there to stop the conversions.

### FL job masks in the OHIF viewer (optional)

`xnat.niftiToSeg.enabled: true` (the kit's `NIFTI_TO_SEG` on Compose, which the chart does not read) makes
`xnat-init` register XNAT's `nifti_to_seg` command: the NIfTI masks an FL job stores with `flip.add_mask` become
DICOM-SEG ROI collections the viewer draws ([trust/xnat/README.md](../../xnat/README.md)). Off by default. Turning
it off again leaves the command and its subscription in XNAT, as above.

Both converters run as Container Service jobs, under the cap described in
[Container Service jobs](#container-service-jobs-dcm2niix). Unlike dcm2niix they call XNAT's REST API, at
`http://xnat-web:8080`: the chart's network policies admit them, as they do every pod in the namespace that does not
run training code.

### External Service Override

The stateful services `omopDb` and `orthanc` support external overrides (`xnat` has no `external` block). With
`enabled: false`, the chart creates an `ExternalName` Service pointing to the external host instead of deploying the
service itself.

For OMOP, set `OMOP_EXTERNAL_HOST` in the kit file rather than values. `sync-kit` then writes:

```yaml
omopDb:
  enabled: false
  external:
    host: "<name>.<id>.eu-west-2.rds.amazonaws.com"
    port: 5432
    sslmode: verify-full   # any libpq sslmode; `disable` for a server without TLS
```

data-access-api connects to that host by its own name, so its certificate can be checked, and a NetworkPolicy opens the
port to data-access-api alone. `values-aks.yaml` and `values-eks.yaml` turn omop-db off, so a kit for either must name a
host. A test trust's empty database is filled before the first deploy, from a Job in the cluster:

```bash
make prepare-omop KIT=<CODE> HUB=<env> KUBE_CONTEXT=<ctx> OMOP_ADMIN_ENV_FILE=<file>   # RESEED=true loads the rows again
```

The file holds the database admin's `OMOP_POSTGRES_USER=` and `OMOP_POSTGRES_PASSWORD=`, unquoted. It is a Secret for as
long as the Job runs, and is in no kit, values file or release. `make deploy-release` ends with `make check-omop`, which
fails when data-access-api cannot read the database. The whole procedure is in
`docs/source/components/component-omop-database.rst` ("OMOP in a managed PostgreSQL").

### More than one PACS

`pacs.host`, `pacs.aeTitle`, `pacs.qrPort` and the rest of `pacs.*` describe the trust's **default** PACS, the
one every retrieval uses. A trust with one PACS sets nothing else. `pacs.additional` registers more PACS in XNAT
beside it (FLIP#2015), for a trust with two image sources: for example the hospital PACS, and an in-cluster
Orthanc that receives a vendor's anonymised export.

```yaml
pacs:
  host: orthanc              # the default PACS
  aeTitle: ORTHANC
  qrPort: 4242
  additional:
    - name: hospital         # required, unique
      aeTitle: HOSPITAL_PACS # required
      host: pacs.example.org # required
      qrPort: 104            # required
      label: Hospital PACS   # optional, the name when left out
      supportsExtendedNegotiations: true
      availability:          # optional: all week, all day, 1 thread, 100% when left out
        days: MONDAY,TUESDAY,WEDNESDAY,THURSDAY,FRIDAY
        start: "19:00"
        end: "24:00"
        threads: 1
        utilizationPercent: 100
```

On every `helm upgrade` the `xnat-init` job creates or updates each listed PACS in place, gives it its own
availability schedule, flags only the default one as DQR's default, and removes a registration that is neither.
Nothing is retrieved from an additional PACS; trust-api pings it and reports it in the trust's health snapshot as
`dicom-<XNAT id>`. To change the trust's source, exchange an entry's values with the `pacs.*` ones: both
registrations keep their XNAT ids and the default flag moves. A label left in place moves to the other registration:
`pacs.label` labels whichever registration is the default, and an entry's label the one the entry describes. An entry
cannot set `default`, and a repeated name, label, or AE title with host and port, or a label over 100 characters,
fails the job before XNAT is changed. XNAT keeps one PACS per label, so labels must also differ from `pacs.label`; an
entry without one is labelled with its name.

Each additional PACS outside the cluster needs its query/retrieve port in
`networkPolicies.allowedEgressCIDRsWithPorts`. The render-time checks (egress rule, DICOM Service, ingress CIDR)
look at the default PACS only. Background and the Compose form:
[PACS](https://londonaicentreflip.readthedocs.io/en/latest/components/component-pacs.html).

### OMOP in the site's Snowflake (FLIP#2355)

A kit with `OMOP_BACKEND=snowflake` makes `sync-kit` write this block into the trust's override, from the
kit's `SNOWFLAKE_*` lines:

| Parameter | Default | Description |
| ----------- | --------- | ------------- |
| `dataAccessApi.omop.backend` | `postgres` | `snowflake`: cohort queries run in the site's own Snowflake account |
| `dataAccessApi.omop.snowflake.account`, `.warehouse`, `.database`, `.role`, `.user` | `""` | Required on that backend; the render fails naming the one that is empty |
| `dataAccessApi.omop.snowflake.schema` | `OMOP` | The schema the OMOP views are in (kit: `SNOWFLAKE_SCHEMA`). Cohort SQL calls it `omop` either way |
| `dataAccessApi.omop.snowflake.auth` | `key-pair` | `pat`: sign in with a programmatic access token. `sync-kit` sets it when the kit names `SNOWFLAKE_PAT_FILE` |
| `dataAccessApi.omop.snowflake.patSecretName` | `<release>-flip-trust-snowflake-pat` | With `auth: pat`, the Secret holding the token under `token` |
| `dataAccessApi.omop.snowflake.keySecretName` | `<release>-flip-trust-snowflake-key` | Secret holding the unencrypted PKCS#8 PEM key under `private-key` |

On that backend the chart renders no `omop-db` (StatefulSet, Service or `omopDb.external` alias), no
`omop-vocab-load` Job and no OMOP half of the seed, whatever `omopDb.enabled` says; trust-api is told to probe
data-access-api's `/health/omop`.

The private key is not a chart value. `make deploy` and `make deploy-release` run
`make snowflake-key-secret KIT=<CODE>` first, which reads the file the kit's `SNOWFLAKE_PRIVATE_KEY_FILE`
names on this machine and applies it as the Secret above; data-access-api mounts it read-only at
`/run/secrets/snowflake/private-key`. Run the target alone after rotating the key, then restart
data-access-api.

A kit that names `SNOWFLAKE_PAT_FILE` instead goes through `make snowflake-pat-secret KIT=<CODE>` the same way, and
the token is mounted at `/run/secrets/snowflake/token`. After renewing the token, run the target alone; no restart is
needed.

### OMOP core vocabulary

The `omop-db` image and the database the `trust-seed` hook fills are both
**vocab-free** (FLIP#842/843). The licensed core vocabulary — SNOMED CT, LOINC,
Read v2, dm+d — is loaded by the `omop-vocab-load` post-install/post-upgrade
hook, from a folder the operator stages onto the node (FLIP#923). The chart
fetches nothing and needs no cloud credentials or egress for it, so the same
route works for every site, including one with no AWS access.

That bundle cannot be publicly mirrored, so there is **no anonymous fallback**.
The hook runs only when `omopDb.vocabLoad.hostPath` names the staged folder; the
chart default is empty, so a default install succeeds with **no vocabulary
loaded** (`helm install` prints a warning).

> **Cohort queries that join `omop.concept` return nothing until the vocabulary
> is loaded.** The stack passes every health check in this state — the only
> symptom is empty cohorts.

1. **Get the bundle as a folder of Athena CSVs** (`CONCEPT.csv`, `CONCEPT_ANCESTOR.csv`, …).
   With read access to the AI Centre bucket, download it on your own machine with your
   AWS CLI profile (nothing runs in the cluster):

   ```sh
   make -C trust/deploy/helm download-vocab        # → trust/omop-db/data/vocab_aicentre_core_20240916/
   ```

   `VOCAB_S3_BUCKET=<bucket>` names another environment's bucket. Without that access,
   export the vocabularies from [OHDSI Athena](https://athena.ohdsi.org/) (plus
   [NHS TRUD](https://isd.digital.nhs.uk/) for the UK ones) and unzip the export into a
   folder — `trust/omop-db/README.md`, "The core vocabulary bundle".
2. **Stage it onto the node** at `omop-vocab/` under the kit's `FLIP_DATA_ROOT`, else
   `/opt/flip/omop-vocab` (`VOCAB_DEST=` to change it):

   ```sh
   make -C trust/deploy/helm stage-vocab KIT=<CODE> HUB=<env> VOCAB_DIR=<folder> KUBE_CONTEXT=<ctx>
   ```

   On kind it copies with `docker cp`, on any other node through a short-lived pod (as `stage-kit`).
   With more than one node, `NODE=<name>` names the node; `stage-kit` and `stage-vocab` refuse to
   guess. For the kit that is the FL client's node (imaging-api's unless `flClient.affinity` says
   otherwise). `stage-vocab` empties the destination first, so a re-stage leaves no file of the previous
   bundle behind.
3. **Point the chart at it**: `OMOP_VOCAB_DIR=<the path stage-vocab printed>` in the kit file
   (`sync-kit` writes `omopDb.vocabLoad.hostPath` from it), or
   `--set omopDb.vocabLoad.hostPath=<that path>`, then deploy as usual.

`hostPath` resolves on whichever node runs the Job: with more than one node, pin the Job to the
node holding the folder with `omopDb.vocabLoad.nodeSelector` (e.g. `kubernetes.io/hostname: <node>`).
The folder is needed only for the first load. The Job first asks the database whether the vocabulary
is already there and, if so, reads nothing from the folder, so upgrades pass once it is removed or the
node is rebuilt. The volume is `DirectoryOrCreate` for that reason: the kubelet mounts volumes before
any container runs, so with `Directory` a missing folder would hold the pod in `ContainerCreating`
until `HELM_TIMEOUT`; instead it leaves an empty folder at the path. With the vocabulary not yet
loaded and no `CONCEPT.csv` there, the Job fails with that message.
`values-aks.yaml` and `values-eks.yaml` turn the load off (a managed node pool keeps nothing
staged on a node), as does `NO_VOCAB_LOAD=1` on `sync-kit`; load the vocabulary by hand there
(below), or run the trust without it.

#### Upgrading: the chart no longer fetches the vocabulary from S3

`omopDb.vocabLoad.s3Bucket`, `bundleName`, `awsProfile`, `hostAwsMount`, `fetchResources` and
`workDirSize` are gone (FLIP#923). A values file that still sets any of them — even to an empty value —
**fails to render** with an error naming the new route, rather than installing without a
vocabulary. To move a trust across:

1. Delete those keys from your overrides. A `sync-kit` override regenerates without them; the
   kit's `AICENTRE_BUCKET_NAME` no longer feeds the chart.
2. Do steps 1–3 above (`download-vocab` or Athena, `stage-vocab`, `OMOP_VOCAB_DIR`).
3. Upgrade. A trust whose database already holds the vocabulary loads nothing: the Job finds it
   present, reads nothing from the staged folder and only re-applies the constraints.

**Or load it by hand and leave the hook off.** Keep `omopDb.vocabLoad.hostPath`
empty (the Job is then not rendered at all) and run the loader the hook would
have run over a port-forward, from the same folder. Needs `psql` on the host.

```sh
kubectl -n <ns> port-forward svc/omop-db 5999:5432 &
PW=$(kubectl -n <ns> get secret <secret> \
       -o jsonpath='{.data.omop-postgres-password}' | base64 -d)
cd trust/omop-db
OMOP_DB_HOST=127.0.0.1 OMOP_DB_PORT=5999 OMOP_POSTGRES_USER=postgres \
  OMOP_POSTGRES_PASSWORD="$PW" OMOP_POSTGRES_DB=trustomopdb \
  ./files/load_core_vocab.sh <folder> \
    files/OMOPCDM_postgresql_5.4_constraints.sql
```

`<secret>` is `secrets.existingName`, or `<release>-flip-trust-secrets` when the
chart creates it; the database is `dataAccessApi.env.OMOP_POSTGRES_DB` (default
`trustomopdb`) and the user `omopDb.credentials.user` (`postgres`). The load is
idempotent and takes ~25 min for the full bundle; afterwards
`./files/load_core_vocab.sh --check` with the same environment exits 0. Restart
`data-access-api` if any cohort query ran before the load — it caches results,
so the empty answer would otherwise be replayed. Later `helm upgrade`s do not
undo the loaded vocabulary.

**The same route loads the Synthea EHR slice** that the EHR risk-prediction
tutorial needs (`trust/omop-db/README.md`, "Tutorial cohorts: Synthea EHR and ADNI"). The
tutorial READMEs give only the compose form, `OMOP_DB_PORT=<host port>`, which
assumes a published port a cluster trust does not have. The loader reads the
same `OMOP_DB_HOST` / `OMOP_POSTGRES_*` settings as above, but pass them as
`make` variables rather than exporting them: `trust/omop-db/Makefile` includes
the example kit file, and a makefile assignment beats the environment, so an
exported password is silently replaced by the example one. `TRUST_INDEX` is this
trust's share of the dataset: a number from 1 to `NUM_TRUSTS`, different at each trust
and agreed with the FLIP team. It is not the FL slot number: two trusts given the same
index load the same patients.

```sh
kubectl -n <ns> port-forward svc/omop-db 5999:5432 &
PW=$(kubectl -n <ns> get secret <secret> \
       -o jsonpath='{.data.omop-postgres-password}' | base64 -d)
make -C trust/omop-db load-synthea-ehr TRUST_INDEX=2 NUM_TRUSTS=2 \
  OMOP_DB_HOST=127.0.0.1 OMOP_DB_PORT=5999 OMOP_POSTGRES_USER=postgres \
  OMOP_POSTGRES_PASSWORD="$PW" OMOP_POSTGRES_DB=trustomopdb
kubectl -n <ns> rollout restart deployment/<release>-flip-trust-data-access-api
```

`TRUST_INDEX` must be between 1 and `NUM_TRUSTS` (default 2): a trust on FL slot 4 of four
passes `TRUST_INDEX=4 NUM_TRUSTS=4`.

The restart is not optional here either: the tutorial's `query.sql` is a fixed
text, so an empty answer cached from a cohort submitted before the load would be
replayed to every later project that submits it.

The hook is on the critical path of *every* `helm upgrade`, and a failed hook fails
the whole release. A routine upgrade costs two queries per vocabulary table (the
probe's and the loader's guards) plus a pass over the constraint catalogue, and reads
nothing from the staged folder; on a first load the loader streams the CSVs from the
read-only mount, so the Job needs no scratch volume.

An external OMOP database (`omopDb.enabled: false`) already skips this Job. Set
`omopDb.vocabLoad.enabled: false` only to keep an in-cluster `omop-db` while
loading the vocabulary by hand.

### FL Backend Configuration

Switch between FLARE and Flower:

```bash
# FLARE (default)
helm install trust-release ./ --set flBackend=nvflare

# Flower
helm install trust-release ./ --set flBackend=flower
```

### GPU Configuration

```yaml
flClient:
  gpu:
    enabled: true
    count: 1
    allocation: devicePlugin   # or runtime, see below
    memoryPerGpuInGiB: 7
```

Requires the [NVIDIA GPU Operator](https://github.com/NVIDIA/gpu-operator) to be
installed in the cluster, with an NVIDIA driver of **580 or newer** on the GPU nodes: the FL
images ship PyTorch built for CUDA 13. The operator installs the driver itself, so pin its
`driver.version` to a 580+ release (or, with `driver.enabled=false`, pre-install one on the
node).

`flClient.gpu.allocation` says how the pod gets its GPU (FLIP#1766):

- `devicePlugin` (default): the fl-client container requests `nvidia.com/gpu: 1`, merged into
  `flClient.resources.limits`. The device plugin reserves a GPU, Kubernetes places the pod on a node with a free
  one, and the plugin sets `NVIDIA_VISIBLE_DEVICES` to the device it allocated. Use it on any cluster whose nodes
  list `nvidia.com/gpu` in their allocatable.
- `runtime`: no request. The pod gets `NVIDIA_VISIBLE_DEVICES=0` and relies on the node's default container
  runtime being `nvidia` (k3s: `default-runtime: nvidia`), so it takes that node's GPU 0 and nothing reserves it.
  Only for a single node with no device plugin; on a shared cluster it can run on a GPU another workload holds.

`flClient.gpu.memoryPerGpuInGiB` defaults to 7 GiB and controls the memory offered per GPU to the NVFLARE
scheduler. Set it to the memory available for jobs on the site's GPU.

On NVFLARE, `flClient.gpu.count` is also the number of GPUs the client offers its scheduler: 0 or 1, since the pod
sees GPU 0 only. When `flClient.gpu.enabled` is true, the count must be 1; the chart refuses other counts.
Use `flClient.gpu.enabled: false` for CPU-only mode. A job that requires more resources than the available clients
can offer is retried according to the FL server's scheduler configuration. If it remains unschedulable until the
retry limit is reached, it ends as `FINISHED:CAN_NOT_SCHEDULE`; the elapsed time depends on that configuration.
With a count of 1, the client stops at start unless
`nvidia-smi` in the pod sees a GPU (see [Pods in CrashLoopBackOff](#pods-in-crashloopbackoff)).

The NVFLARE client's `log_config.json` is the kit's `log_config.json.default` with the root logger at
`logLevel` (default `INFO`). A missing or unwritable log configuration, or a `logLevel` that is not a
logging level, stops the client with an explicit error.

### NVFLARE job pods: a GPU only while a job runs (FLIP#1428)

By default the fl-client runs every job inside its own pod, so a GPU trust holds its GPU around the clock.
With job pods the fl-client becomes a small parent that keeps the site registered, and NVFLARE's
`ClientK8sJobLauncher` starts **one pod per job**. The job pod asks Kubernetes for the GPUs in the job's
`resource_spec` (`nvidia.com/gpu`), so with the job pods on a GPU node pool that scales from zero, a GPU
node exists only while a job needs it.

```yaml
flClient:
  gpu:
    enabled: false          # the parent holds no GPU; the chart refuses both
  nvflare:
    jobPods:
      enabled: true
      maxGpus: 1            # GPUs lent to jobs at once; NVFLARE queues beyond it and the hub says why
      images: project       # how a job pod gets its studies: project or archive (study mounts), or stream
      ephemeralStorage: 10Gi  # local disk per job pod; with images: stream, size it to the largest cohort
      pendingTimeout: 900   # seconds a job pod may wait for its node; size it to a cold scale-up
      tolerations:          # the GPU pool's taint
        - {key: sku, operator: Equal, value: gpu, effect: NoSchedule}
```

What the chart adds: a Role and RoleBinding for the launcher (job pods, their events, and the Secrets it
mounts into them), a `<release>-flip-trust-fl-client-<net>-parent` Service that job pods connect back through, and the
job pod template (ConfigMap `<release>-flip-trust-fl-job-pod-<net>`): the client's env and its derived fl-client key,
`/dev/shm` and the FL server's host aliases, since a job pod talks to the FL server itself. At start the
client runs `python -m flip.nvflare.k8s_job_mode`, which switches the kit's launcher and declares the GPU
pool. Each job runs in the fl-client image.

Each FLIP project is an NVFLARE study (FLIP#1678), and NVFLARE takes a study's job image and pod template
from its entry. The fl-client's launcher (`flip.nvflare.project_launcher`) builds a project's entry when the
project's job starts: the template above, the kit's job image and, with `images: project`, a read-only mount of the
project's own folder, or with `images: archive` of its directory of XNAT's archive once XNAT has archived one of its
sessions (until then its jobs stream). Nothing is synced after an approval, an upgrade or a change of
`jobPods.images`: every job gets the entry its project needs at that moment. The trust keeps its own gate: the
entry, with its mount, is built only for a project whose XNAT project imaging-api created when this trust approved
it. Any other project's job, and any job while imaging-api cannot answer, mounts nothing and streams, through
download routes that serve only the approved cohort. The template itself mounts no images,
so a job from a hub that predates studies, which lands in the default study, streams its studies.

`make sync-project-studies` still writes the operator's study file (the ConfigMap `<release>-flip-trust-fl-studies-<net>`,
which the chart mounts but never creates), but a project's job does not use it.

Prerequisites and trade-offs:

- **GPU nodes** carry the NVIDIA device plugin (or the GPU Operator), with a 580+ driver as above.
- **Prefer a toleration to a `nodeSelector`.** NVFLARE waits only while Kubernetes reports the pod
  `Insufficient` CPU, memory or GPU (what an autoscaler adding a node looks like). A pod no node could ever
  take is `Unschedulable` and fails at once, which is what a `nodeSelector` aimed at a pool at zero reports.
- **A job pod holds only its own project's studies**, by `jobPods.images`. In every mode imaging-api keeps the
  whole cache, bounded by `IMAGE_CACHE_RETENTION_HOURS`, and `flip.add_resource`'s files are sent in the
  request: training code writes them under `<IMAGES_DIR>/<NET_ID>/upload`, in a scratch `emptyDir` of the job
  pod's own, mounted at the net's folder.
  - `project` (the default) is NVFLARE's own way to give a job pod its data, a mount set by its study: the
    project's entry mounts `<net>/<project>`, the project's folder of imaging-api's cache, read-only, at
    the path imaging-api returns. Nothing is copied into the pod, and the job cannot change or delete what
    is cached: `CleanupImages` wipes only where a job mounts the net's whole folder, so a project's studies
    stay cached between its jobs until the retention sweep removes them. It needs `sharedImagesPvc` (the
    chart refuses without it), and the job pods attach it: on a ReadWriteOnce volume they follow the
    fl-client's node, and a separate GPU pool needs a ReadWriteMany class.
  - `archive` uses the same study mount for the project's own directory of XNAT's archive
    (`archive/<XNAT project>` of XNAT's volume), read-only, so a job reads its studies in place with no copy
    in imaging-api's cache or in the pod (FLIP#1857). imaging-api's `/layout` route names each file's place in
    the archive and in the layout a download has, and `flip.get_by_accession_number` builds that layout as
    links into the mount. It needs this chart's XNAT on a persistent volume (the chart refuses otherwise). The
    base template carries nothing of XNAT's: the chart renders an archive patch beside it
    (`pod_specs/job-pod-archive.yaml`: XNAT's volume, XNAT's group 1001, and on a ReadWriteOnce XNAT volume a
    place on xnat-web's node), and the sync applies it only to a project whose archive directory it mounts. Such
    a project's job pods therefore need xnat-web scheduled, and a separate GPU pool needs a ReadWriteMany class;
    every other job, a tabular project's or one that streams, runs on any node, xnat-web up or not. A project
    with nothing archived yet, and any assessor resource, is streamed. **The mount shows every session XNAT holds for the project.** imaging-api
    refuses `/layout` for a patient who has left the approved cohort, but their files stay readable in the
    mount until imaging-api removes the session from XNAT: after `COHORT_REMOVAL_GRACE_HOURS` (24 h by
    default, counted again from an imaging-api restart), and not while data-access-api cannot return the
    cohort (FLIP#1860). The chart refuses `archive` with `COHORT_RECONCILE_MINUTES` at 0, which turns the
    removal off.
  - `stream` mounts no images volume: a job streams each study from imaging-api into its own run directory
    (`IMAGES_TRANSPORT=stream`, FLIP#1049). Job pods then run on any node and ignore `flClient.affinity`, so
    a separate GPU pool needs no ReadWriteMany class.
- **With `images: stream`, size `ephemeralStorage` to the cohort.** The streamed studies sit on the job
  pod's own disk, and Kubernetes evicts a pod that writes past `jobPods.ephemeralStorage`, which fails the
  job. It is the pod's request as well as its limit, so the node must have that much free. For scale: 21
  spleen CT studies as NIfTI took 435 MB, and 300 chest X-rays about 80 MB.
- **API server egress.** The launcher calls the Kubernetes API from the parent. The default egress allows
  port 443, which covers AKS and EKS. NetworkPolicy matches the API server's real endpoint, so where it
  listens elsewhere (k3s and kind 6443, minikube 8443) set `networkPolicies.apiServer.cidrs` and `.port`,
  or the first launch hangs and no job pod appears. That one setting also lets `xnat-web` reach the API,
  which XNAT's Container Service needs on the same clusters (FLIP#1958). Of the FL pods only the parent
  gets the rule; job pods never do. `flClient.nvflare.jobPods.apiServer` still works and wins for the parent.
- **Cold start.** The first job waits for a node to boot and pull the FL image, and an idle GPU node lingers
  for the autoscaler's scale-down delay (around 10 minutes on AKS by default). The FL server's 20-second
  wait for a client to start a job does not sink a late pod: tested with a job pod held 3.5 minutes for its
  GPU, which then joined and completed. The server logs `Started run … for clients:` without a late site, which
  is expected. If a late pod crashes, the server notices through its dead-client check, not at once: about a
  minute later (67 s in a test) the run ends as `FINISHED:EXECUTION_EXCEPTION`. Never set NVFLARE's
  `strict_start_job_reply_check` on a server with job-pod sites: with FLIP's `min_clients` (every selected
  Trust), it fails each job whose pod starts late.
- **Finished job pods** are not deleted by NVFLARE: its launcher deletes a job pod only on abort or timeout, and a
  retention policy is listed as future work in its job-launcher design ("Unified cleanup"). Until NVFLARE ships one,
  a `job-pod-pruner` container beside the parent deletes this net's finished job pods once they are
  `keepFinishedHours` old (default 24), so a day of their logs stays. A job pod still Pending after that long goes
  too: an upgrade restarts the parent, and a pod that was waiting for its node then has nobody left to time it out.
- **Each job pod reserves `jobPods.requests`** (default 250m CPU, 512Mi). NVFLARE 2.9 replaces the job container's
  resources with the job's own `launcher_spec`, which FLIP refuses, so the request sits on a no-op `reserve` init
  container; Kubernetes reserves the larger of a pod's init containers and containers. It also keeps job pods out of
  BestEffort, where the XNAT conversion quota would count them and could refuse a job while conversions run.
- **NVFLARE only.** Flower has no equivalent wired into this chart.
- **EKS:** the VPC CNI enforces NetworkPolicy only with `enableNetworkPolicy` set, and GPU scale-from-zero
  needs Karpenter or the cluster autoscaler's node-template tags.

The fl-client Deployment uses `strategy: Recreate` whatever the mode: a trust is one FL identity, and under
RollingUpdate the old and new pods evict each other's connection to the server until the old one exits.
`make deploy` moves a release installed before this change across once (`scripts/migrate-strategy.sh`, FLIP#1524).

### Container Service jobs (dcm2niix)

```yaml
xnat:
  containerService:
    maxConcurrentJobs: 4   # null removes the cap
```

XNAT's Container Service converts DICOM to NIfTI by starting one Kubernetes Job per archived
scan, so a cohort pull of a few hundred studies starts a few hundred Jobs within minutes. The
plugin has no concurrency setting of its own on this backend, so the chart bounds them
(FLIP#1448):

- **Each dcm2niix pod is BestEffort.** The `xnat-init` Job registers dcm2niix without the
  command file's `reserve-memory` and `limit-cpu`. On this backend the Container Service turns
  `limit-cpu` into a CPU limit with no request (container-service 3.8.1 has no `reserve-cpu`), so
  Kubernetes set the request to the limit: every pod reserved a whole CPU and 1000 MiB. On a
  4-vCPU AKS node about 300 of them filled the node's requests, and nothing else could schedule
  (FLIP#1448). A BestEffort pod reserves nothing, so it never stops another pod from scheduling,
  and it runs at the lowest CPU weight on the node, so it yields to the trust's services. The
  Compose deployment registers the same file unchanged, where those keys are Docker limits.
- **At most `maxConcurrentJobs` of them run at once.** A ResourceQuota
  (`<release>-flip-trust-xnat-container-jobs`) admits that many BestEffort pods in the
  namespace. A Job over the cap gets no pod yet: its events say `FailedCreate ... exceeded quota`,
  which is expected, and the Job controller retries it at most a minute apart until a slot frees.
  A creation the quota refuses is not a pod failure, so it never counts against the Job's
  `backoffLimit`: a conversion over the cap waits, it is not dropped.
  The backlog drains with no Pending pods.

Watch a pull convert with `kubectl describe resourcequota -n <ns>` (pods used against the cap)
and `kubectl get jobs -n <ns>`. One conversion takes seconds plus a pod start, so the default of 4
converts a 300-study cohort in tens of minutes on one node. Raise the cap on a larger node pool to
convert faster.

The optional mask converters, `export_mask` (with `monailabel.enabled`) and `nifti_to_seg` (with
`xnat.niftiToSeg.enabled`), are registered the same way, without resource settings, and share the cap. So
`nifti_to_seg` has no memory limit here, unlike on Compose: it refuses oversized masks itself, and a BestEffort pod
is the first the node kills when memory runs out.

The quota counts *every* BestEffort pod in the namespace. No pod of this chart is one
(`tests/templates/test_container_jobs_quota.py` renders them all), but a pod someone starts here
with no resources at all (a bare `kubectl run`) takes a slot too. Jobs the Container Service
created before this change keep their old 1-CPU request and are outside the quota: see
[TROUBLESHOOTING §2.3d](TROUBLESHOOTING.md#23d-dcm2niix-jobs-swamp-the-node-or-wait-for-a-slot).

### Autoscaling

```yaml
autoscaling:
  enabled: true
  minReplicas: 1
  maxReplicas: 5
  targetCPUUtilizationPercentage: 80
  targetMemoryUtilizationPercentage: 80
```

### Pod Disruption Budget

```yaml
podDisruptionBudget:
  enabled: true
  minAvailable: 1
```

### Network Policies

Network policies are enabled by default and implement the zero-inbound-trust
model:

- Deny all ingress from outside the namespace
- Allow intra-namespace communication, except from the pods that run training code (the FL client and NVFLARE
  job pods, labelled `flip/fl-workload`): those reach only imaging-api and data-access-api, and a job pod also its
  own net's parent on the `fl-parent` port. The rule filters by source, so other trust pods can still reach them
- Allow egress to DNS (port 53), HTTP (port 80) and HTTPS (port 443) (`networkPolicies.allowedEgressPorts`)
- Allow custom egress CIDRs via `networkPolicies.allowedEgressCIDRs`

```yaml
networkPolicies:
  enabled: true
  allowedEgressCIDRs:
    - "10.0.0.0/8"
    - "172.16.0.0/12"
```

For the full audit of what egress is allowed and why, the residual risk (notably
443-to-anywhere), and a hardening guide, see
[NETWORK-POLICY.md](NETWORK-POLICY.md).

## Secrets Reference

The following keys must be present in the Secret (either created by the chart
with `secrets.create=true` or pre-created externally).

`scripts/generate_values.py` writes them from the kit into `values-secrets.yaml` (mode `0600`,
`secrets.create: true`; gitignored — the tracked `values-secrets.yaml.example` is a field
reference with every slot empty). It builds `orthanc-registered-users` from the kit's `ORTHANC_USERNAME` and
`ORTHANC_PASSWORD`, as Compose does.
An empty slot is omitted from the Secret by `templates/secrets.yaml`, so the pod that mounts it
fails with `CreateContainerConfigError` — deliberate, and why copying the example into place does
not deploy. `sync-kit` patches the per-trust keys on top without touching the others.

| Secret Key | Used By | Description |
| ----------- | --------- | ------------- |
| `aes-key-base64` | trust-api, imaging-api, data-access-api | AES-256 encryption key (base64) |
| `trust-api-key` | trust-api, upgrade-agent | API key for hub authentication |
| `trust-internal-service-key-header` | trust-api, imaging-api, data-access-api, fl-client (and NVFLARE job pods) | Header name for trust-internal auth |
| `trust-internal-service-key` | trust-api, imaging-api, data-access-api | Secret key for trust-internal auth |
| `trust-fl-client-key` | fl-client (and NVFLARE job pods) | Not set by hand: the chart renders it as the hex SHA-256 of `flip-fl-client:<trust-internal-service-key>`, and `sync-kit` patches it with a rotated key. The fl-client runs researcher code, so this is its only trust-internal credential and opens only the job's routes. A Secret kept outside the release (an operator's `secrets.existingName`, or an `AUTO_UPGRADE` trust's) must carry it **before** the first upgrade to a chart that reads it. The chart checks such a Secret in a pre-install and pre-upgrade hook (`fl-client-key-check`) and refuses the release when the entry is missing or not derived from the current key, so the trust stays on what it runs; the hook Job's log names the fix: run `make apply-trust-secret KIT=<CODE> HUB=<env>` from the new checkout first (an older chart ignores the extra entry), or add the entry to your own Secret |
| `omop-postgres-password` | omop-db | PostgreSQL password |
| `data-access-postgres-password` | data-access-api, omop-db | Data reader DB password |
| `orthanc-registered-users` | orthanc, trust-seed | Orthanc registered users, JSON user map e.g. `{"admin": "<password>"}`. Required when `orthanc.enabled` — the env ref is non-optional (asserted on every chart render by the `Helm Template` CI job) and the image refuses to start without users (FLIP-PT-091). Populated by `scripts/generate_values.py` from `ORTHANC_REGISTERED_USERS`, else from the kit's `ORTHANC_USERNAME` / `ORTHANC_PASSWORD` |
| `xnat-admin-password` | xnat-web, xnat-init | The password of FLIP's XNAT administrator, from the kit's `XNAT_ADMIN_PASSWORD` (see [XNAT administrator](#xnat-administrator)) |
| `xnat-service-user` | xnat-web, xnat-init, imaging-api, monailabel | XNAT service account username |
| `xnat-service-password` | xnat-web, xnat-init, imaging-api, monailabel | XNAT service account password |
| `xnat-datasource-password` | xnat-web, xnat-db | Password of the `xnat` **application role** — mint via `make generate-xnat-credentials KIT=<CODE>` and fill from the kit with `scripts/generate_values.py`; xnat-web and xnat-db refuse to start on the shipped placeholder or weak values (FLIP-PT-056). imaging-api does not hold it: it reads import status through XNAT's REST API (FLIP#1456) |
| `xnat-datasource-admin-password` | xnat-db | Password of the Postgres **superuser** (`POSTGRES_PASSWORD`). Minted by the same command, from the kit's `XNAT_DATASOURCE_ADMIN_PASSWORD`. Must differ from `xnat-datasource-password` — xnat-db's entrypoint refuses to start when the two match (FLIP-PT-056) |
| `grafana-admin-password` | grafana | Grafana admin password |

For production, use [External Secrets Operator](https://external-secrets.io/) to
sync secrets from AWS Secrets Manager or HashiCorp Vault.

### XNAT administrator

FLIP configures XNAT as its own administrator, `xnat.web.adminUser` (default `flipAdmin`, never `admin`),
with `xnat-admin-password`, and disables XNAT's built-in `admin` (FLIP#1569). On a new database xnat-web
seeds `admin` with `xnat-admin-password` (XNAT's `[system] defaultAdminPassword` in `prefs-init.ini`), so XNAT
never runs on `admin` / `admin`. The `xnat-init` hook signs in as `flipAdmin`, or, until that exists, as
`admin`. As `admin` it creates `flipAdmin` (roles `Administrator` and `non_expiring`), then disables `admin`
and clears the plain-text seed XNAT keeps in its preferences. A trust installed before FLIP#1569 is migrated
the same way by its next deploy.

- **People** use personal XNAT accounts, never `flipAdmin`.
- **Changing the password later:** change `flipAdmin`'s password in XNAT first, then put the same value in
  the kit, rerun `scripts/generate_values.py` and deploy. A kit-only change fails the hook and counts towards
  XNAT's lockout.
- **The service account's password** is set from `xnat-service-password` on every deploy. imaging-api,
  MONAI Label and xnat-web carry a `checksum/xnat-credentials` annotation, so they restart when one of the
  XNAT credentials changes. With `AUTO_UPGRADE` the Secret is outside the release, and the deploy passes
  the hash as `secrets.xnatCredentialsChecksum`.

### Opening the trust web UIs

Browsers reach XNAT, Orthanc's UI and MONAI Label only through web-proxy (FLIP#2549): one HTTPS listener per UI,
each behind a Service of its own (`web-proxy-xnat`, `web-proxy-orthanc`, `web-proxy-monailabel`). The apps' own
Services stay `ClusterIP`, and the chart refuses to render otherwise: their ports are plain HTTP, and MONAI
Label's API is also unauthenticated. Plain `http://` to a listener is redirected to `https://`, keeping the path
and query, so XNAT's emailed links work either way.

**The certificate.** Unless the site gives its own, the proxy makes one under a CA of its own on first start, for
`localhost`, `127.0.0.1` and `webProxy.tls.hostnames`, and keeps both on the `<release>-flip-trust-web-proxy-tls`
PVC. The CA is name-constrained to those names. It changes when they do, or when the PVC is lost, and the
server certificate is re-issued under it at a restart within 30 days of expiry. Install it on the clinicians'
machines:

```bash
pod=$(kubectl -n <ns> get pod -l app.kubernetes.io/component=web-proxy -o name)
kubectl -n <ns> exec "$pod" -- cat /etc/nginx/tls/ca.crt > flip-trust-web-ca.crt
```

The PVC is kept on `helm rollback` and `helm uninstall` (`helm.sh/resource-policy: keep`), so the CA clinicians
installed survives both. A site with its own certificate puts it in a `kubernetes.io/tls` Secret and sets
`webProxy.tls.existingSecret` to its name. To renew it, update the Secret: the proxy serves the new certificate
within a few minutes (the kubelet's Secret sync, then the proxy's own check), without a restart. A pair nginx
refuses, such as a key that does not match, is an `ERROR` in the pod's log, and the old certificate stays served.

**For an operator's check**, nothing needs exposing. On the host that has the kubeconfig:

```bash
kubectl -n <ns> port-forward svc/web-proxy-xnat 18443:443
```

and open `https://localhost:18443/` (Orthanc: `svc/web-proxy-orthanc 18444:8444`). If the browser runs on
another machine, such as a workstation that reaches the cluster only through an admin host, add an SSH local
forward from it, with the same port number at both ends:

```bash
ssh -L 18443:127.0.0.1:18443 <user>@<admin-host>
```

A graphical SSH client's "local port forwarding" takes the same four values. Sign in with a personal XNAT
account, not `flipAdmin`.

**For clinicians**, expose a listener on a fixed node port, admitted from their ranges only:

```yaml
webProxy:
  tls:
    hostnames: ["<node name or address clinicians type>"]
  listeners:
    xnat:
      service: {type: NodePort, nodePort: 30443}
      allowedCIDRs: ["<clinicians' range>"]
    orthanc:
      service: {type: NodePort, nodePort: 30444}
      allowedCIDRs: ["<clinicians' range>"]
```

Each exposed listener gets a NetworkPolicy admitting `allowedCIDRs` on that listener's port alone, and its
Service keeps the browser's address (`externalTrafficPolicy: Local`), so only the proxy's node answers. The proxy
runs beside xnat-web (`webProxy.coScheduleWithXnat`), so every UI and the DICOM receiver share that node's
address. The render fails when an exposed listener has no `allowedCIDRs`, lists the literal `0.0.0.0/0`, or is a
`NodePort` without a fixed `nodePort`, or when `networkPolicies.enabled` is false, since the policy is what
enforces `allowedCIDRs`. Keep `allowedCIDRs` off the cluster's pod range: some network plugins match an
`ipBlock` against pod addresses too, which would let the FL client's pods past their isolation. `LoadBalancer` works too, with `service.annotations` choosing the load
balancer (an internal one on AKS).

The trust's own firewall must also let those ranges reach the node on that port. The rules a site requests inside
its network, the PACS's included, are listed in
[Rules inside the trust's network](https://londonaicentreflip.readthedocs.io/en/latest/deploy-flip/deploy-trust-node.html#deploy-trust-node-internal-rules).

### xnat-db roles and credential rotation

xnat-db runs two Postgres roles, mirroring the Compose deployment: the `postgres`
superuser (`xnat-datasource-admin-password`) and the non-superuser `xnat`
application role (`xnat-datasource-password`) that xnat-web authenticates with. The `xnat` role is created by the
image's baked `XNAT.sql`, which runs from `/docker-entrypoint-initdb.d`.

> **Do not mount a ConfigMap over `/docker-entrypoint-initdb.d`.** A directory
> mount replaces the directory, hiding `XNAT.sql`, and the two roles silently
> collapse into one. Per-file mounts need an explicit `subPath`.

**Both passwords apply only at the first initdb of an empty PVC** — the
superuser's via initdb's own `--pwfile`, the `xnat` role's via the image's
baked `XNAT.sql` — and a StatefulSet PVC survives `helm upgrade` and `helm
uninstall`, so a rotated secret would otherwise leave the database on the old
credential while the pods start using the new one, and authentication fails.
(A PVC snapshot or `pg_dumpall` restore has the same effect: it brings back
the old hash.) The two roles are handled differently from here:

| Role | Secret key | Rotation |
| ---- | ---------- | -------- |
| `xnat` application role | `xnat-datasource-password` | **Automatic.** A `postStart` hook on the xnat-db container re-applies it to the live role on every pod start, so rotating the secret and restarting the pod is enough. |
| `postgres` superuser | `xnat-datasource-admin-password` | **Manual.** Still first-initdb only — rotate it by hand as below. |

Rotating the `xnat` role needs the secret updated and **both** consumers
restarted, in that order — `xnat-web` also holds `xnat-datasource-password` as
a plain `secretKeyRef` env var, which resolves once at pod start with no
`checksum/secret` annotation to force a restart, so stopping after `xnat-db`
leaves it authenticating with the old password:

```bash
kubectl rollout restart statefulset/<release>-flip-trust-xnat-db
kubectl rollout status statefulset/<release>-flip-trust-xnat-db
kubectl rollout restart deployment/<release>-flip-trust-xnat-web
```

`make patch-kit-secrets` restarts `imaging-api`, `trust-api`,
`data-access-api` (and an FL client whose trust-internal service key or header name changed) but neither `xnat-db` nor `xnat-web`, so running it alone
during a rotation still leaves those two on the old password — restart
`xnat-db` and `xnat-web` yourself, in that order, around it.

The hook connects over the local socket as `postgres` when that role exists,
and otherwise as the app role — a volume first initialised with
`POSTGRES_USER=xnat` has its superuser under that name and no `postgres` role.
If neither connects, the hook fails. PG12 does not redact
`ALTER ROLE ... PASSWORD` on a server-side error, so before the `ALTER` the
hook pins `log_statement=none`, `log_min_error_statement=panic`,
`log_min_duration_statement=-1` and `log_transaction_sample_rate=0` for its
session, which closes every route by which the new password could reach the
log (FLIP#1658). All four are superuser-only, so if the hook ever falls back
to an app role that is not a superuser, it fails at the first `SET` and the
`ALTER` never runs. On a current layout it connects as `postgres` and the
rotation succeeds. It reports its
outcome through the Postgres server log — the container's own log stream —
because `postStart` stdout is not surfaced anywhere on success:

```bash
kubectl logs <xnat-db-pod> | grep 'postStart'
# WARNING:  xnat-db postStart: xnat role password synced
```

If the `xnat` role does not exist (a PVC restored without globals, since the
entrypoint skips `/docker-entrypoint-initdb.d` on an already-populated volume),
the hook fails loudly and the kubelet reports a `FailedPostStartHook` event
rather than letting the pod go Ready on a stale credential. Note that
`pg_isready` does not authenticate, so a readiness probe alone would not catch
this.

The superuser still needs the manual runbook:

```bash
kubectl exec -it <xnat-db-pod> -- \
  psql -U postgres -c "ALTER ROLE postgres WITH PASSWORD '<xnat-datasource-admin-password>'"
```

**Upgrading an install created before the roles were split** (chart before commit `985563d8`):
those deployments set `POSTGRES_USER=xnat`, so their single role is a superuser
named `xnat` and there is no `postgres` role to authenticate as. Applying this
chart over such a PVC fails the hook on every start (`FATAL: role "postgres"
does not exist`), the kubelet kills the container, and the `xnat-db` Service
loses its endpoint — XNAT is down, not merely mis-authenticating. Because the
container lives only ~2 s per restart cycle, `kubectl exec` is not a reliable
entry point.

The reason is easy to miss: the `FailedPostStartHook` event carries only the
fixed text `PostStartHook failed`, `kubectl describe` shows `CrashLoopBackOff`
except for the instant the hook error itself is being reported, and the hook's
own stderr reaches only the kubelet journal. What is always there is Postgres's
side of the refused connection, in the container log:

```bash
kubectl logs <release>-flip-trust-xnat-db-0 --previous | grep FATAL
# FATAL:  role "postgres" does not exist
```

Recovery (the names are the ones the chart renders, the same as in the
rotation commands above — the StatefulSet is `<release>-flip-trust-xnat-db`
and its volume `data-<release>-flip-trust-xnat-db-0`):

1. Scale the StatefulSet to 0:
   `kubectl scale statefulset/<release>-flip-trust-xnat-db --replicas=0`
2. Start a debug Pod (or single-replica StatefulSet) on the same PVC with **no
   `lifecycle` block**: copy the xnat-db container spec — same image *and* the
   same two password env vars, because the image's entrypoint guard refuses to
   start without them — and mount `data-<release>-flip-trust-xnat-db-0` as a
   plain `persistentVolumeClaim` volume at `/var/lib/postgresql/data` (with the
   same `subPath` when `xnat.db.persistence.pgdataSubdir` is set). A stock
   `postgres:<major>-alpine` with only `PGDATA=/var/lib/postgresql/data/pg<major>`
   works on the volume too (`postgres:12-alpine` and no env on a volume not yet
   moved to PostgreSQL 16, FLIP#1812).
3. Inside the debug pod, create the superuser role:
   `psql -U xnat -d postgres -c "CREATE ROLE postgres WITH SUPERUSER LOGIN;"`
   (on a pre-split volume `xnat` is the superuser, so this works without a
   password under the trusted local socket).
4. Delete the debug pod, then scale `xnat-db` back to 1. The `postStart` hook
   can now connect as `postgres` and will sync the password normally.

If a scale-to-0 is not possible (e.g. no scheduling room), the fallback is to
temporarily strip the `lifecycle.postStart` block from the StatefulSet pod
template (`kubectl edit statefulset/<release>-flip-trust-xnat-db`) **and then
delete the pod by hand**:

```bash
kubectl delete pod <release>-flip-trust-xnat-db-0
```

The edit alone changes nothing: with the default `OrderedReady` policy the
StatefulSet controller will not roll a pod that is not Running and Ready, so
the crash-looping pod stays on the old template indefinitely and only picks up
the new one once it is deleted. Let the container start unguarded, run the
`CREATE ROLE` fix from inside it, then re-add the block (or re-run `helm
upgrade`) — with the pod now healthy, that update rolls on its own.

Alternatively, keep the old install on the previous chart version and plan a
full migration (export the XNAT database, re-initialise the PVC, re-import).

### omop-db roles: the same grants as Compose

data-access-api connects to omop-db as `data_analyst_reader`
(`data-access-postgres-password`). On **both** deployment paths that role is
provisioned by one file, `trust/omop-db/files/create_readonly_users.sql`, which
the `omop-db` image ships at `/flip/omop/create_readonly_users.sql`: membership
of `omop_readonly_base` — `CONNECT`, `USAGE` on the `omop` schema, `SELECT` on
its tables and sequences (present and future), `INSERT`/`UPDATE`/`DELETE`/
`TRUNCATE`/`CREATE` explicitly revoked — plus a five-connection limit, a
300-second `statement_timeout` and read-only transactions by default. The file
also revokes from `PUBLIC`, in this database, `TEMPORARY` and `EXECUTE` on the
built-in functions a reader has no use for (`query_to_xml*`, `lo_*`,
`set_config`, `pg_sleep*`, advisory locks, `pg_notify`, `pg_cancel_backend`,
`pg_terminate_backend`), and `CONNECT` and `TEMPORARY` on the cluster's other
databases (`postgres`, `template1`). Nothing wider: everything the trust reads lives
in `omop`, and the schema pin inside data-access-api's `validate_query` is a
second layer over that grant, not the only one.

The two paths differ only in *when* the file runs. Compose runs it once, from
`/docker-entrypoint-initdb.d` at first initdb. The chart runs it from a
`postStart` hook on the omop-db container on **every** pod start, because a
PVC that already holds a database carries `PG_VERSION` — so the entrypoint
skips `initdb.d` and the roles are whatever that database holds. The file is
idempotent and converges an existing role on the same membership and limits.
The hook then adds only what the file cannot know: it re-applies the password
from the Secret unconditionally (the database carries the hash it was initialised
with, and a rotated secret would otherwise never reach the live role), and sets
the database `search_path` so unqualified table references resolve to `omop`.
Rotation is therefore the same as for the `xnat` role above — update the secret,
restart `omop-db`, then restart `data-access-api`.

**Upgrading over a PVC provisioned by a chart older than FLIP#904:** those
releases carried an inline copy of the role instead, granting
`pg_read_all_data` — `SELECT` on every table in every schema — with no base-role
membership, connection limit or timeout. The shared file `REVOKE`s that
membership and grants the `omop`-scoped one in the same run, so the first pod
start on the new chart narrows the live role; nothing has to be done by hand.
The hook reports through the Postgres log (postStart stdout is surfaced nowhere
on success), and the revoke, when it happens, appears as a `NOTICE` just above:

```bash
kubectl logs <release>-flip-trust-omop-db-0 | grep -E 'postStart|pg_read_all_data'
# NOTICE:  Revoked pg_read_all_data from data_analyst_reader        (first start after the upgrade only)
# WARNING:  omop-db postStart: data_analyst_reader provisioned from /flip/omop/create_readonly_users.sql (omop-scoped), password synced
```

To confirm the scope directly:

```bash
kubectl exec <release>-flip-trust-omop-db-0 -- psql -U postgres -d trustomopdb -c \
  "SELECT r.rolname, r.rolconnlimit, array_agg(g.rolname) AS member_of
   FROM pg_roles r LEFT JOIN pg_auth_members m ON m.member = r.oid LEFT JOIN pg_roles g ON g.oid = m.roleid
   WHERE r.rolname = 'data_analyst_reader' GROUP BY 1, 2;"
#      rolname         | rolconnlimit |      member_of
# data_analyst_reader  |            5 | {omop_readonly_base}
```

The grants themselves come from the *image's* copy of the file, so an
`omopDb.image.tag` built before FLIP#904 runs the hook cleanly and leaves the
role as wide as it was. The hook checks for that and says so in the same log
line — `data_analyst_reader STILL holds pg_read_all_data ... point
omopDb.image.tag at an omop-db image built from a newer trust/omop-db` — as a
warning rather than a failure, since the schema pin in data-access-api's
`validate_query` still holds and failing the hook would take the trust down.
`:stag`/`:prod` are rebuilt on merge and pulled with `pullPolicy: Always`, so a
pod restart after the publish is enough.

If the hook fails — `FailedPostStartHook`, the container killed and restarted —
the same rule as for xnat-db applies: the reason is in the container log
(`kubectl logs ... --previous`), and `/flip/omop/create_readonly_users.sql: No
such file` means the image predates FLIP#834, which first shipped the file
there; the omop-db image CI asserts every published image carries it.

## Automatic upgrades

The chart can carry the auto-upgrade agent (#1644) as a CronJob in this namespace. Automatic upgrades
are for Kubernetes trusts only; a Docker Compose trust keeps `make upgrade-onprem-trust`. "Current
release" comes from the Helm record and "upgrade" is `helm pull` + `helm upgrade`. The policy, the
lease, the report, the maintenance window and the failed-release latch are the hub's.

```bash
make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> AUTO_UPGRADE=1
# or K8S_AUTO_UPGRADE=true in the kit file, so every later deploy and upgrade keeps it
```

`AUTO_UPGRADE=1` changes three things together, because the agent needs all three:

- **The release is recorded in ConfigMaps** (`HELM_DRIVER=configmap`), where an identity with no `secrets`
  verbs can find it.
- **The trust Secret moves out of the release.** `apply-trust-secret` renders the chart's own Secret from
  `values-secrets.yaml` and applies it with `kubectl`, and the chart gets `secrets.create=false` with
  `secrets.existingName` pointing at it. With `secrets.create` the AES key and the OMOP, XNAT and Orthanc
  passwords would be values of the release, stored in a record the agent reads (`helm get values` returns
  them), and the agent could not patch the chart's Secret anyway. The chart refuses `autoUpgrade.enabled`
  together with `secrets.create`.
- **`autoUpgrade.enabled=true`.**

A trust that runs XNAT needs nothing extra: the agent passes `--set xnat.initJob.enabled=true`, so
`xnat-init` runs on every upgrade, and the `xnat-db` dump a PostgreSQL major change needs is a
pre-upgrade hook of the chart (below), not a step of the Makefile.

`preflight` refuses a deploy whose driver cannot see the live release (`release_driver.py
--deploy-driver`): `helm upgrade --install` would otherwise put a second release on top of the running one.
That holds both ways — an existing Secret-recorded trust cannot be deployed with `AUTO_UPGRADE=1` until its
record is moved (below), and a trust that is on cannot be deployed without it.

The verbs that read the live release name no driver, so they ask the cluster which store holds it and
use that one: `selftest`, `status`, `list`, `failing-hooks`, `smoke-cstore`, and `xnat-init` (which reads
the release's values when given no override file). `undeploy` and its aliases do the same, and stop on a
release recorded in both stores (an unfinished migration), or when the stores cannot be read, until
`HELM_DRIVER=secret` or `HELM_DRIVER=configmap` names the record to uninstall through. `AUTO_UPGRADE=1`, a
kit with `K8S_AUTO_UPGRADE=true`, or a `HELM_DRIVER` on the command line or in the environment is used as
given. A store the operator cannot list (no `secrets` verb, say) is skipped with a message.

**Off by default.** Enabling it hands a ServiceAccount the ability to rewrite every workload in the
namespace, so it is an opt-in with a written-down blast radius rather than something a chart update
turns on.

### What the identity can and cannot do

| | |
|---|---|
| Cannot read Secrets | The Role grants no `secrets` verb at all. The trust's API key reaches the pod as a projected volume with an `items:` list — one key, mounted by the kubelet without consulting the ServiceAccount. The pod never holds the OMOP, XNAT or Grafana passwords. |
| Namespace-scoped only | One Role and one RoleBinding in the trust's namespace. No ClusterRole, no cluster-scoped resource. |
| Enumerated kinds, not `*` | The Role lists the kinds this chart renders. `tests/test_upgrade_agent_rbac.py` re-renders the chart across its value variants and fails when a template renders a kind the Role does not cover, so the list cannot silently rot. |
| Cannot rewrite RBAC it does not hold | Kubernetes refuses a Role or RoleBinding write unless the writer holds its rules. The chart keeps versions out of their labels so upgrades leave them alone, and the agent stops before `helm upgrade` when a release would write one (FLIP#2185). |
| Writes its own release records | `HELM_DRIVER=configmap`. Helm's Secret driver finds a release by *listing* Secrets with a label selector, and RBAC cannot narrow a list to a name — a list returns contents. ConfigMap records cost this identity configmap write, which is the smaller exposure. |

That last point is a real trade, not a free win: an identity that can write ConfigMaps can rewrite
the rendered governance document. It is still strictly smaller than read-every-credential, and it is
the reason the driver is pinned in `values.yaml`, asserted in the chart tests, and repeated here.

The trade is **checked**, not just documented. Before the agent reports an upgrade as done it compares
the live governance ConfigMap with the `governance.document` in the release's own values (a 4-space
indentation difference does not count, content does). If they differ — a rewrite by anything holding
that access, including the agent itself — the tick reports FAILED naming both digests instead of
SUCCEEDED, so the change cannot pass unnoticed as a healthy upgrade. It deliberately does *not* roll
back: the document is not something the upgrade changed, and reverting it would discard whatever the
site meant to say. Set no `governance.document` and there is nothing to compare, and no extra read.

### The deploy side has to agree on the driver

The agent runs `helm upgrade` with `HELM_DRIVER=configmap`, so it can only see a release *recorded*
that way. A release still recorded as Secrets is invisible to it: the agent's `helm upgrade` has no
`--install`, so it fails the tick and reports FAILED rather than installing a second copy underneath
the running one. Moving an existing trust across therefore needs a one-off driver migration, which is
a deliberate flag day, not something this chart does to a live site on a `helm upgrade`.

Before pointing an agent at a trust, ask which store that trust's release is in — read-only, nothing
to install:

```bash
python3 trust/deploy/helm/scripts/release_driver.py --release trust-release --namespace flip-trust
```

It reads both stores and answers `configmap` (the agent can upgrade this trust), `secret` (it cannot;
the migration has to run first, and the agent would report Failed until it does), `none`, or — for a
migration that was started and not finished — both, with both revision numbers, which is the case
worth stopping on rather than guessing about. Exit code 1 means "this trust needs the migration".

To move a trust across, run the migration. It is a plan unless `CONFIRM=1`:

```bash
make -C trust/deploy/helm migrate-release-driver KUBE_CONTEXT=<ctx>              # what it would do
make -C trust/deploy/helm migrate-release-driver KUBE_CONTEXT=<ctx> CONFIRM=1    # do it
make -C trust/deploy/helm deploy-trust-k8s KIT=<CODE> HUB=<env> KUBE_CONTEXT=<ctx> AUTO_UPGRADE=1
```

(`scripts/migrate_release_driver.py` is the script behind the target.) It rewrites the release *record*
and nothing else: no workload, Service, PVC or StatefulSet is created, changed or deleted, so no pod
restarts. Every revision moves, so `helm history` and `helm rollback` keep working. Each is cleaned on the
way, because a Secret-driver release kept the trust's passwords where the agent must not read them:

- **The values** lose `secrets.data`. `secrets` becomes `create: false` with `existingName` set to the live
  trust Secret (`<release>-flip-trust-secrets`, the name the AUTO_UPGRADE deploy expects). A revision made
  with `helm upgrade --reuse-values` also holds a copy in the stored chart's defaults (`chart.values`); that
  is emptied too.
- **The stored manifest** loses the chart's own Secret (`templates/secrets.yaml`). Helm then no longer
  counts that Secret as part of the release, so the first `secrets.create=false` deploy leaves it alone
  instead of deleting it. The live Secret is also marked `helm.sh/resource-policy: keep` as a second guard.
- **The packaged chart** loses `values-secrets.yaml`, which every revision packaged before `.helmignore`
  excluded that file carries in `chart.files` — the whole kit, base64, including the AES key. A revision
  packaged from a current checkout does not have it.

Before writing anything, and again before the Secret records go, it reads the live trust Secret and
searches every new record for each of its values (plain, JSON-escaped and base64, 8 characters or longer),
decoding each packaged file first so a value inside one is found rather than missed. One hit anywhere
stops it, so a copy Helm kept somewhere this list does not name is caught rather than published.
The Secret records are deleted only after that, and after `helm history` reads the same revisions through
both drivers. It refuses a release with a Helm operation in flight
(`pending-*`), and ConfigMap records it did not write itself. A second run reports "nothing to do".

A run that stopped part-way is finished on the next run, whichever step it stopped in: `kubectl create`
failing on revision k of N leaves the ConfigMaps a subset of the Secrets, `kubectl delete` failing partway
leaves the Secrets a subset of the ConfigMaps. In both cases the records it did write must match a fresh
clean copy exactly, the missing ones are written, and the Secret records still present are removed. A
revision in both stores with any other content is refused, naming the revisions and telling the operator
to find out which record carries the live release before changing either.

`trust/deploy/e2e/upgrade-agent/run.sh migrate` rehearses this on kind. It installs a trust the old way
(Secret driver, chart-made Secret, two revisions), migrates it, checks that history is unchanged, that no
pod, PVC or workload was recreated and that no password is in any ConfigMap, switches it to AUTO_UPGRADE,
and lets one tick upgrade it.

### Staging trusts: the `staging` channel

`autoUpgrade.channel` is `stable` by default: the agent moves the trust to releases (`vX.Y.Z`) only. A staging
trust sets `staging` (in its `K8S_PLATFORM_VALUES` overlay, so every deploy keeps it) to also take the staging
candidates `staging_candidate.yml` cuts from develop (`vX.Y.Z-dev.N`, FLIP#2173), which the staging hub offers
with `AUTO_UPGRADE_TARGET_RELEASE=latest-candidate`. The agent never moves a trust whose running build is not a
release or candidate (a `sha-` build from `upgrade-trust-k8s TAG=sha-…`), so put such a trust on a candidate by
hand once, from a checkout at the candidate's tag:
`make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=stag TAG=vX.Y.Z-dev.N FL_TAG=vX.Y.Z-dev.N`.

### Running a tick by hand

`make upgrade-agent-tick [KUBE_CONTEXT=…] [NAMESPACE=…] [DRY_RUN=1]` runs one tick now, as a Job created from
the trust's own upgrade-agent CronJob (`scripts/upgrade-agent-tick.sh`), and follows its log. Same image,
ServiceAccount and arguments as the hourly tick; `DRY_RUN=1` adds the agent's `--dry-run`, which prints the
decision and changes nothing. It exits with the Job's outcome.

### What a tick does

The CronJob fires hourly (`autoUpgrade.schedule`), one Job per tick, `concurrencyPolicy: Forbid`, no
retries (`backoffLimit: 0`) and a deadline under the hub's two-hour lease (`activeDeadlineSeconds`). The agent
runs on its own clock five minutes inside that deadline (`--budget-seconds`): its helm calls and its health wait
get only what is left, so it reports FAILED before the Job is stopped instead of dying holding the lease, and a
SIGTERM on the deadline itself is turned into the same report. It asks the hub whether to
move; when it does, it claims the lease, pulls the chart at the target release, upgrades with
`--reset-then-reuse-values` so the new chart's defaults apply, the live per-trust values are kept on top,
and `global.image.tag` moves, then waits
for `trust-api /health` to report the new release before telling the hub it succeeded. The FL client's
pin moves with it when it equals the release being left (`make upgrade-trust-k8s` pins it that way); a
pin to another build, and the `omopDb`, `orthanc` and `xnat` pins, are kit holds and stay. Before
`helm upgrade` the agent runs the same upgrade as a dry run and stops, changing nothing, if Helm would
write a Role or RoleBinding (FLIP#2185).

The stored values are only what the site set: `make` passes no copy of the chart's `values.yaml`
(`VALUES_FILE` is empty unless a site names its own file). A release deployed before FLIP#2212 stored
every default and so kept the old ones on each agent upgrade; one `make upgrade-trust-k8s` from a release
with the fix resets it.

## Architecture

### Service Dependencies

```
                    ┌─────────────┐
                    │   Hub API   │
                    │  (external) │
                    └──────┬──────┘
                           │ polls
                    ┌──────▼──────┐
                    │  trust-api  │
                    └──┬───┬───┬──┘
                       │   │   │
              ┌────────┘   │   └────────┐
              ▼            ▼            ▼
      ┌────────────┐ ┌─────────┐ ┌──────────────┐
      │imaging-api │ │data-    │ │ fl-client     │
      │            │ │access-  │ │(connects to   │
      │            │ │api      │ │ FL server     │
      └──┬───┬─────┘ └──┬──────┘ │ externally)   │
         │   │          │        └──────────────┘
    ┌────┘   └───┐      │
    ▼            ▼      ▼
┌────────┐ ┌────────┐ ┌────────┐
│orthanc │ │xnat-web│ │omop-db │
│(PACS)  │ │(XNAT)  │ │(OMOP)  │
└────────┘ └───┬────┘ └────────┘
               │
          ┌────┴────┐
          │xnat-db  │
          │(PG)     │
          └─────────┘
```

### Security Model

- **NetworkPolicies**: Default-deny-ingress, allow-intra-namespace, and egress limited to the rules in
  [Network Policies](#network-policies) (audit and threat model: [NETWORK-POLICY.md](NETWORK-POLICY.md))
- **No LoadBalancer or NodePort** for application services (all ClusterIP), with opt-in
  exceptions, each its own Service and off (`ClusterIP`) by default: the DICOM SCP
  (`xnat-web-dicom`, separate from the web console's `xnat-web`), which `xnat.web.dicomService.type:
  NodePort` (with `xnat.web.dicomNodePort`) or `LoadBalancer` exposes so a trust PACS can complete the
  C-STORE leg of a retrieval; Orthanc's DICOM port (`orthanc.dicomService`, an `orthanc-dicom` Service rendered
  only when exposed); and web-proxy's HTTPS
  listeners (`webProxy.listeners.<xnat|orthanc|monailabel>.service`, admitted from their
  `allowedCIDRs` only), the one way a browser reaches XNAT, Orthanc's UI and MONAI Label (see
  [Opening the trust web UIs](#opening-the-trust-web-uis)). The apps' own Services
  (`xnat.web.service.type`, `orthanc.service.type`, `monailabel.service.type`) carry plain HTTP and
  stay ClusterIP: the chart refuses to render any other value on every install (FLIP#2549).
- **Secrets**: Separate from ConfigMaps; recommend External Secrets Operator
- **FL clients**: No Central Hub credentials; connect outbound to FL server only
- **ServiceAccounts**: each stateless service runs under its own ServiceAccount
  with no RBAC role bindings (none of them calls the Kubernetes API — least
  privilege by default; xnat-web and the NVFLARE job-pod parent do, with their own RBAC).
- **Pod Security & container hardening**: the chart-created namespace
  carries Pod Security Standards labels (`enforce=baseline`, `warn`/`audit=restricted`
  by default — tune via `podSecurity.*`; `baseline` does not admit `hostPath` volumes, which
  `flClient.kitHostPath` and `omopDb.vocabLoad.hostPath` both use, so with either set
  `podSecurity.enforce: privileged`), and the stateless services
  (trust-api, imaging-api, data-access-api, fl-client) plus `monailabel`
  apply a container `securityContext` (`allowPrivilegeEscalation: false`, drop
  `ALL` capabilities, `seccompProfile: RuntimeDefault`) from `.Values.securityContext`.
  `runAsNonRoot` / `readOnlyRootFilesystem` are left opt-in (image-dependent), except on NVFLARE job
  pods, which run researcher code: their pod sets `runAsNonRoot` and the FL image's user (uid 1000),
  which a container-level `securityContext` value can still override.
  **Remaining for full `restricted` enforcement:** the images that own a
  PersistentVolume (`xnat-web`, `xnat-db`, `omop-db`, `orthanc`, and `monailabel`
  — whose weights PVC the server writes at model-load time) need `fsGroup`/chown
  init containers before they can run non-root, and the fl-client pod's
  `images-init` init container (pre-creates the pod's per-net slice of the shared
  images volume with the ownership imaging-api and the client need) runs as root
  by design: it declares an explicit `securityContext` scoped to
  `CHOWN`/`DAC_OVERRIDE`/`FOWNER` with everything else dropped, but root init
  containers are still rejected under `enforce=restricted`.

## Development

### Chart Testing

```bash
# Lint the chart
make -C trust/deploy/helm lint

# Render templates
make -C trust/deploy/helm template

# Test all FL backends
make -C trust/deploy/helm template-all-backends

# Render the egress NetworkPolicy in its three shapes: default, CIDR-scoped
# (networkPolicies.allowedEgressCIDRs*), and networkPolicies.enabled=false (#516)
make -C trust/deploy/helm template-egress-variants

# Render with --debug — the dry-run equivalent, prints the computed values too
make -C trust/deploy/helm dry-run

# helm dependency update (refresh the chart's subchart lock)
make -C trust/deploy/helm update-deps

# Full validation: lint + template + kubeconform schema validation
make -C trust/deploy/helm test
```

### What a failed `make deploy` means

`helm upgrade` exiting non-zero used to be ambiguous: it was usually the `xnat-init`
post-upgrade hook timing out on a release that had deployed perfectly well, but it
could equally be a genuine failure where nothing reached the cluster. Telling the two apart
meant reading the output. Since FLIP#1645 the ambiguity is removed at the source rather than
classified after the fact: `xnat-init` is the one hook that produces it, so `make deploy`
takes it out of helm's path (`--set xnat.initJob.enabled=false`) and runs the existing
`xnat-init` target as a separate step afterwards. Rollout is then waited for explicitly.

The two steps are two targets, `deploy-release` and `xnat-init`, and `deploy` runs them in turn.
Which one failed is the signal, not an exit code: GNU make exits 2 for any failed recipe whatever
code the recipe returned, so no code can carry a distinction through make. An unattended caller
(the auto-upgrade agent, FLIP#1640) runs the two targets itself; `deploy-trust-k8s` and
`upgrade-trust-k8s` already do.

| Step that failed | Meaning | What to do |
|------|---------|------------|
| none | The upgrade landed: applied, every core workload rolled out, every hook succeeded and `xnat-init` completed. | Nothing. |
| `deploy-release` | Helm failed, or a core workload did not roll out within `HELM_TIMEOUT`, or a hook (`omop-vocab-load`, `trust-seed`) failed. | Read the helm error; the failing hook is named for you. If helm rejected the apply the trust is on its previous release; after a rollout timeout or a failed hook the new spec is already live, so look at which workloads or hooks are short. |
| `xnat-init` | The release is live and every core workload rolled out, but `xnat-init` did not complete (or the chart could not be rendered for it). | The trust is on the new release; re-run `make -C trust/deploy/helm xnat-init` as the message prints it (no values: see [Running the XNAT init job by hand](#running-the-xnat-init-job-by-hand)), raising `HELM_TIMEOUT` if the job simply needed longer. |

#### Why the rollout wait is scoped, and not `helm --wait`

Waiting matters because FLIP#1228 was a correct chart that never reached the running pod across
five upgrades while the old pods stayed `Ready` throughout: an un-waited `helm upgrade` exits 0
for exactly that.

Helm's own `--wait` does that waiting correctly but is **all-or-nothing** — Helm 3 has no
per-resource exclusion, and one unschedulable pod fails the entire upgrade. Verified against a
live cluster: a single `Pending` pod alongside otherwise healthy workloads gives `UPGRADE
FAILED: context deadline exceeded`, exit 1, and leaves the release in `failed` state. Two
supported trust configurations sit in that state by design — an `flClient` on a scale-from-zero
GPU node pool (`values-aks.yaml`, where Pending between FL jobs is the point of not billing an
idle GPU), and one deployed before its kit is staged. Under `--wait` either turns *every*
scheduled run of the auto-upgrade agent into a failed upgrade needing a human, inverting the
agent's purpose.

So `scripts/rollout_wait.py` waits on the workloads whose readiness means "the trust is
serving", using `kubectl rollout status` — the same readiness semantics Helm applies
(`observedGeneration` vs `generation`, the new ReplicaSet for a Deployment,
`currentRevision == updateRevision` for a StatefulSet), so `Ready` old pods do not satisfy it
either. The scope is a **deny list**: anything not named optional is waited on, because
forgetting to exclude an optional workload is a loud timeout while forgetting to include a core
one would silently stop checking it. Optional workloads that are unready are still **reported**,
they just cannot change the exit code.

| Not waited on | Why unready is a legitimate steady state |
|---------------|------------------------------------------|
| `fl-client` | Idle on a scale-from-zero GPU pool, or awaiting its kit. Waited on after all when it was ready before the upgrade |
| `monailabel` | Optional annotation service, off by default |
| `grafana`, `loki`, `alloy` | Observability; the trust serves while dashboards are down |

On the failure path `scripts/failing_hooks.py` reads `helm status -o json` and names the hooks
that did not succeed; it is diagnostics only and cannot change the exit code. All of this is
tested without a cluster in `tests/test_deploy_split.py` and `tests/test_rollout_wait.py`.

The hook annotation itself is unchanged, so a plain `helm install` of the chart still runs
`xnat-init`; only the Makefile path opts out of it.

### Running the XNAT init job by hand

XNAT's post-install init job normally runs as part of the chart. When it is
disabled (`xnat.initJob.enabled=false`, e.g. because XNAT web was not ready in
time), or a deploy reported that `xnat-init` did not complete, run it once XNAT is up:

```bash
make -C trust/deploy/helm xnat-init
```

It re-renders only the `xnat-init` job from the chart (`--set
xnat.initJob.enabled=true`, applied with the
`app.kubernetes.io/component=xnat-init` selector), waits up to `HELM_TIMEOUT` (default
`45m`) for it to complete or fail, and on failure tails the job's logs before exiting non-zero.

Run without `OVERRIDES_FILE` (like that, or with `KIT=<CODE> HUB=<env>`, which names no override
file), the job is rendered from the values the release was deployed with (`helm get values`), so
XNAT is configured for the same PACS, schedule and image tag as the deploy that preceded it.
Anything else you pass is applied over the release's values and wins: a `VALUES_FILE`,
`PLATFORM_VALUES` (with `KIT`, the kit's `K8S_PLATFORM_VALUES`), then `TAG`. Add `KUBE_CONTEXT`,
`NAMESPACE` or `RELEASE_NAME` if the deploy named them; the failure messages print the command with
them. If the release's values cannot be read, or there is no such release, the target stops rather
than render from the chart defaults, which would point XNAT at the mocked PACS. With `OVERRIDES_FILE` (as `deploy-trust-k8s` and `upgrade-trust-k8s` call it) the
release is not read and the job is rendered from that file and the rest of what was passed.

Two things worth knowing now that `make deploy` calls this target itself:

- **It runs on every deploy**, including on a trust that set `xnat.initJob.enabled=false`
  deliberately. That is intended: the setting controls whether *helm* runs the hook, and the
  Makefile path keeps the init out of helm's hands so a failed `deploy-release` stays unambiguous. There is no
  way to opt out of the post-deploy step short of deploying with `helm` directly.
- **On a trust with `xnat.enabled=false` it is a no-op.** The chart renders no init job at all
  in that case, and an `apply` with no matching objects fails ("no objects passed to apply") —
  which used to fail a perfectly good deploy of an XNAT-less trust. The target
  now renders first (and fails outright if the chart cannot be rendered), checks for the job's `app.kubernetes.io/component: xnat-init` label, and
  prints `nothing to initialise` instead of applying.

### CI Validation

The chart is validated in CI via:

1. `helm lint` — static chart validation
2. `helm template` — template rendering for all backends
3. `helm template` with all services disabled — verifies empty rendering
4. kind-based e2e — deploys the chart to a kind cluster and verifies pods start

`kubeconform` schema validation (against Kubernetes 1.28) runs only locally, in `make validate` / `make test`,
when it is installed.

## Troubleshooting

Chart-level quick checks. The full runbook is [TROUBLESHOOTING.md](TROUBLESHOOTING.md); the operator-facing
page is [Trust node on Kubernetes](../../../docs/source/troubleshooting/trust-node-kubernetes.rst).

### Pods stuck in Pending

| Cause | Check | Fix |
| ------- | ------- | ----- |
| **PVC binding** | `kubectl describe pod <name> -n <ns>` — look for `FailedBinding` events | Ensure a default StorageClass exists or set `persistence.storageClassName` per service. For ReadWriteMany volumes (shared-images), verify the cluster has a RWX-capable provisioner (e.g., EFS, Longhorn, NFS). |
| **Resource limits** | Pod requests may exceed node capacity | Check node resources: `kubectl describe nodes`. Reduce `resources.requests` or add worker nodes. |
| **dcm2niix backlog** | Hundreds of Pending pods that are not the release's own (`<release>-flip-trust-*`) | Container Service Jobs from before the conversion cap: [TROUBLESHOOTING §2.3d](TROUBLESHOOTING.md#23d-dcm2niix-jobs-swamp-the-node-or-wait-for-a-slot). |
| **GPU unschedulable** | `kubectl describe pod <fl-client>` shows `nvidia.com/gpu` in `Status` | Verify NVIDIA GPU Operator is installed. Check node labels: `kubectl get nodes -o json \| jq '.items[].metadata.labels' \| grep nvidia` |
| **Image pull** | Pod event shows `ErrImagePull` or `ImagePullBackOff` | Verify GHCR credentials. Check `imagePullSecrets` config. For private repos ensure `image.tag` exists. |

### Pods in CrashLoopBackOff

| Cause | Check | Fix |
| ------- | ------- | ----- |
| **Missing secrets** | `kubectl logs <pod> -n <ns>` shows auth/connection errors | Verify the Secret exists: `kubectl get secret -n <ns>`. Compare keys against the [Secrets Reference](#secrets-reference). |
| **Bad env vars** | `kubectl exec <pod> -n <ns> -- env` shows empty/wrong URLs | Check ConfigMap values. For trust-api, verify `CENTRAL_HUB_API_URL` is reachable. |
| **DB unreachable** | data-access-api logs show DB connection errors | If using external DB: verify `external.host:port` is correct and firewall allows. For in-cluster DB: check the StatefulSet pod is running. |
| **NVFLARE GPU count** | fl-client log shows `num_of_gpus specified (1) exceeds available GPUs: 0` | The pod does not see the GPU `flClient.gpu.count` promises. Check `kubectl exec <fl-client> -n <ns> -- nvidia-smi -L`; fix the node's NVIDIA runtime, or set `flClient.gpu.enabled: false`. |
| **NVFLARE kit not writable** | the `fl-client-init` init container fails writing `/app/local/resources.json` | `fl-client-init` renders `resources.json` into the kit's `local/` before the client starts (the client mounts it read-only). `chown` the staged kit's `local/` to uid 1000 on the node. |
| **Init container failed** | `kubectl logs <pod> -c <init-container> -n <ns>` | For fl-client (`images-init`): the shared images volume must be writable by the init's root user — check the PVC is bound. |

### FL client won't connect

1. **Kit not on the node**: The pod stays `Pending` with a `hostPath type check failed` event naming `flClient.kitHostPath`. Stage the kit first — `make stage-kit KIT=<CODE> HUB=<env> KIT_SRC=<local kit dir> KUBE_CONTEXT=<context>` — then re-deploy. It goes to `fl-kit/` under the kit file's `FLIP_DATA_ROOT`, else its `FL_KIT_DIR`, the path a deploy of that kit mounts. The chart holds no AWS credentials and cannot fetch it.
   A kit that IS on the node but was staged with the wrong owner (a Flower SuperNode logging `Permission denied` on `/certs` or `/keys`) means `stage-kit` chowned it for the other backend — it reads the backend off the kit's shape, so re-stage from the slot's own kit directory (or pass `FL_BACKEND=flower` explicitly).
2. **Kit path mismatch**: Verify `flClient.kitHostPath` points at the directory ON THE NODE holding this trust's provisioned kit, and that it contains the slot's contents (FLARE: `local/`, `startup/`, `transfer/`; Flower: `certificates/` and `keys/` with this slot's credential). The chart never fetches the kit — it is delivered out-of-band and placed on the node before the workload starts. A missing path fails scheduling with the path named.
3. **Network policy blocking**: Check egress CIDRs allow reaching the Central Hub and FL server. Temporarily disable policies with `--set networkPolicies.enabled=false` to isolate. A site with an exposed web-proxy listener or `orthanc.dicomService` must set them back to `ClusterIP` for that test: the chart refuses to expose them without the policies.
4. **GPU not visible**: Check the fl-client container requests `nvidia.com/gpu` (`flClient.gpu.allocation: devicePlugin`) and the node lists it in its allocatable, or, with `allocation: runtime`, that `NVIDIA_VISIBLE_DEVICES=0` is set and the node's default runtime is `nvidia`. `CUDA_VISIBLE_DEVICES=0` is set in both modes by `flClient.gpu.enabled: true`.
5. **Jobs never start ("waiting for resources")**: the FL server logs `sites without the requested resources: {'<slot>': {'num_of_gpus': 1}}`. The trust offers fewer GPUs than the job asks for: `grep num_of_gpus` in the client's `local/resources.json` shows 0 while `flClient.gpu.enabled` is false. Enable the GPU, or use job pods (`flClient.nvflare.jobPods`) on a GPU pool.
6. **Flower superlink**: For Flower backend, verify `flClient.flower.superlink` is a reachable endpoint and root certificates are in the kit.
7. **Staged kit unreadable**: Verify the node directory at `flClient.kitHostPath` is readable by the client's runtime uid (FLARE 1000, Flower 49999). On FLARE its `local/` must also be writable.

### Network policy blocking intra-service traffic

Symptoms: trust-api can't reach imaging-api or data-access-api (connection timeout).

1. Check namespace labels: the intra-namespace rule of the `egress` policy uses `namespaceSelector` matching `kubernetes.io/metadata.name: <namespace>`. Verify the label exists.
2. Check if `allowKubeSystemIngress` needs to be enabled for your CNI (e.g., Cilium, Calico with strict policies).
3. Temporarily disable network policies to isolate: `helm upgrade trust-release . --set networkPolicies.enabled=false` (with any exposed web-proxy listener or `orthanc.dicomService` set back to `ClusterIP`, or the chart refuses)
4. Re-enable with `networkPolicies.enabled=true` and add specific `allowedEgressCIDRs` for the Central Hub and FL server.

### XNAT takes very long to start

| Cause | Check | Fix |
| ------- | ------- | ----- |
| **Heap too small** | `kubectl logs <xnat-web-pod> -n <ns>` shows GC/OutOfMemoryError | Increase `xnat.web.env.XNAT_MAX_HEAP` (default `3072m`). For large datasets, set to `4096m` or higher. |
| **DB init** | Postgres init on first deploy loads schema | First start can take 2-5 minutes. Check `xnat-db` pod for `pg_isready` success. |
| **Plugin loading** | XNAT loads plugins at startup | No workaround — plugins are image-baked. Each plugin adds ~30s startup time. |
| **PVC speed** | Slow storage class delays archive/DB I/O | Use SSD-backed storage classes (e.g., `gp3` on EKS, `Premium` on AKS). |

### Orthanc / trust-seed job fails

**Orthanc**:

- Check `orthanc-registered-users` secret — must be valid JSON. Test with `echo '<value>' | python3 -m json.tool`.
- Orthanc uses SQLite embedded DB — `replicas` must stay at 1. The PVC is `ReadWriteOnce`.

**Mock-data seed** (`trust-seed`, FLIP#1187):

- A Helm `post-install,post-upgrade` hook that seeds only an empty store, deleted on success and kept on
  failure (`make reseed` runs the same Job once with `trustData.seed.reseed=true`, after a version bump):
  `kubectl logs -n <ns> job/<release>-flip-trust-trust-seed` after a failed release. It fetches the canonical tables (and, with `trustData.seed.orthanc`, the DICOM sets) from
  Hugging Face at `trustData.version`, installs the loaders from FLIP at the release's ref (or `trustData.seed.sourceRef`),
  and loads this trust's `source_trust` slice. No AWS credentials are involved.
- `omop-db:5432 not reachable after 10 minutes` → the database never started; check the
  `omop-db` pod. A first start on an empty PVC runs the schema scripts and needs
  `data-access-postgres-password` in the secret (the read-only role), or the init aborts.
- `uv` failing to resolve `omop-db-tools @ git+…` / the seeder URL 404-ing → the cluster has no
  egress to github.com, or the seed ref (`sourceRef`, or the one the image tag maps to) does not
  exist, e.g. a release candidate whose tag was deleted.
- `Required table CSV not found` → `trustData.version` predates a project in `projects`, or
  `hfRepo` is wrong.
- Re-running `helm upgrade` is safe: the OMOP half replaces only the listed projects' rows,
  the DICOM vocabulary load skips itself when present, and Orthanc reports `AlreadyStored`
  for instances it holds. `--set trustData.seed.enabled=false` skips the hook entirely.

**OMOP vocabulary load** (`omop-vocab-load`):

- Cohorts come back empty but every pod is healthy → the vocabulary was never loaded.
  Check with `kubectl get job -n <ns> -l app.kubernetes.io/component=omop-vocab-load`.
  **No Job at all** means `omopDb.vocabLoad.hostPath` is empty and the hook was skipped
  by design — see "OMOP core vocabulary" above.
- Render fails with `omopDb.vocabLoad.<key> was removed` → a values file still sets one of
  the S3 keys; see "Upgrading: the chart no longer fetches the vocabulary from S3".
- `Core vocabulary not loaded and the staged folder … holds no CONCEPT.csv` → nothing is staged
  at `hostPath` on the node the Job landed on. `make stage-vocab` (with several nodes, pin the
  Job with `omopDb.vocabLoad.nodeSelector`), then re-run the upgrade.
- `… CONCEPT.csv missing — is this a complete vocabulary bundle?` in `load-vocab` → the
  folder is staged but is not the unpacked bundle (a zip, or one level too high or low).
- `/flip/omop/load_core_vocab.sh: No such file or directory` → the `omopDb.image.tag`
  in use predates FLIP#842; repull a CI-published tag.
- Re-running `helm upgrade` is safe *and* cheap, and needs no staged folder once the vocabulary
  is loaded: the loader skips every table that already holds it and still re-applies the FK
  constraints, so a previous run that died
  between the load and the constraints heals here.
- `omop-db not reachable after 60 attempts` → the database never became ready within five
  minutes. This is a hard failure: the Pod fails, and after `backoffLimit` so does the
  release. Check the `omop-db` pod.
- The Job reaches no host: it reads the staged folder and talks to the in-cluster `omop-db`.

### Getting help

If the above doesn't resolve your issue, please open a GitHub issue at:
<https://github.com/londonaicentre/FLIP/issues/new>

Include:

- `helm version` and `kubectl version` output
- `kubectl describe pod -n <ns>` for the affected pod(s)
- `kubectl logs -n <ns> <pod-name>` output (redact secrets)
- Your `values.yaml` overrides (redact sensitive keys)

## Known Limitations

1. **Pod Security for stateful services**: when the chart creates the namespace
   (`namespace.create: true`) it enforces the Baseline profile and audits/warns
   against Restricted; `make deploy` creates the namespace with kubectl, without
   those labels. Full `restricted` enforcement is blocked by the volume-owning
   images and the fl-client's root `images-init` init container — see
   [Security Model](#security-model).

2. **XNAT Container Service — single-node by default**: DICOM-to-NIfTI
   conversion runs end-to-end on Kubernetes (FLIP#565). The Container Service
   spawns each `dcm2niix` Job with the `xnat-web` data PVC mounted, configured by
   `combined-pvc-name` + `combined-path-translation` in the Kubernetes backend
   entry the xnat-init Job registers (`configure-dcm2niix.sh` with
   `XNAT_CS_BACKEND=kubernetes`). Because the Job mounts the *same* PVC
   as `xnat-web`, the chart default `ReadWriteOnce` only works when the Job is
   scheduled onto the node running `xnat-web` — true for a single-node cluster.
   For multi-node, give the XNAT data volume a `ReadWriteMany` storage class
   (`xnat.web.persistence.accessMode: ReadWriteMany`, e.g. NFS/EFS). See
   [TROUBLESHOOTING.md §2.3b](TROUBLESHOOTING.md) for the failure modes,
   including the trailing slash that `combined-path-translation` must keep.
   How many of those Jobs run at once is capped: see
   [Container Service jobs](#container-service-jobs-dcm2niix).

3. **Orthanc SQLite**: Orthanc uses an embedded SQLite database that cannot be
   shared across multiple pod replicas. The chart configures Orthanc with
   `replicas: 1` and a `ReadWriteOnce` PVC.

4. **Alloy log collection**: In the K8s deployment, Alloy runs as a DaemonSet
   reading pod log files from the host filesystem, replacing the Docker socket
   approach used in the compose deployment.
