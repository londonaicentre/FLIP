# Troubleshooting Guide — FLIP K8s Trust

Operator troubleshooting for the Kubernetes trust now lives in the docs:
**[Trust node on Kubernetes](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html)**, part of the
[Troubleshooting](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting.html) section. It covers pods
that do not start, deploy conflicts and timeouts, the XNAT DICOM import pipeline, dcm2niix and the NIfTI backlog,
OMOP data and seeding, heartbeats, FL client egress and the governance document.

What stays here is maintainer material: how `smoke-cstore` reaches its verdict, the debug scripts, historical
FL connection notes and fixed regressions. Headings that code, tests and other files cite by number or anchor are
kept as short pointers to their new home.

---

## 2. XNAT DICOM Import Pipeline Issues

### 2.1 PacsNotStorableException — destination AE/port mismatch

Moved to the docs: [PacsNotStorableException: null in dqr.log](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-pacs-not-storable).

### 2.2 Studies Received but Land in the Unassigned Prearchive

Moved to the docs: [Studies arrive but land in the Unassigned prearchive](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-unassigned).

### 2.3 imaging-api Gets 401 from XNAT (flipServiceAccount)

Moved to the docs: [imaging-api gets 401 from XNAT](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-xnat-401).

### 2.3a dcm2niix Never Registered (admin missing ContainerManager)

Moved to the docs: [No NIfTI is produced: the dcm2niix command was never registered](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-dcm2niix-not-registered).

### 2.3b dcm2niix Runs but Produces No NIfTI (Container Service PVC mounts)

Moved to the docs: [dcm2niix runs but fails: Unable to find any DICOM images in /input](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-dcm2niix-no-nifti).

### 2.3c dcm2niix Registered Against a Stale Image

Moved to the docs: [XNAT has 0 'dcm2niix-scan' wrappers on the pinned ...](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-dcm2niix-stale-image).

### 2.3d dcm2niix Jobs Swamp the Node, or Wait for a Slot

Moved to the docs: [dcm2niix jobs swamp the node, or wait for a slot](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-dcm2niix-jobs-cap).

### 2.3e Scans Archived Without NIfTI (Converting the Backlog)

Moved to the docs: [Some archived scans have no NIfTI](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-nifti-backlog).

### 2.4 Forcing a Re-pull (status stuck on "Processing")

Moved to the docs: [Status stays on "Processing": forcing a re-pull](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-force-repull).

### 2.6a Exposing the DICOM Receiver to an External PACS (`dicomService`)

Moved to the docs: the values and network rules are in
[PACS — exposing the DICOM receiver](https://londonaicentreflip.readthedocs.io/en/latest/components/component-pacs.html),
and the render failures and the clean-up of a hand-made Service in
[The chart refuses to render with a real PACS](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-pacs-render).

### 2.7 C-ECHO Passes, C-STORE Aborts (`AbstractMethodError` in dicom.log)

The symptom, the three reasons an `xnat-web` pod keeps an old image, and the fix are in the docs:
[C-ECHO passes, C-STORE aborts](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-cstore-aborts). The deploy timeout behind reason 3 is
[Deploy fails with resource Job/…/xnat-init not ready](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-xnat-init-timeout).

**What `smoke-cstore` judges.** Success is Orthanc reporting `0` failed instances **and**
receiver-side evidence that the object landed, polled for up to `PREARCHIVE_TIMEOUT` seconds,
strongest first:

1. a new DICOM object in XNAT's prearchive (`/data/xnat/prearchive`) carrying the
   `SOPInstanceUID`, else the `StudyInstanceUID`, that was sent — matched against the
   *receiver's own* clock;
2. a new line in `/data/xnat/home/logs/received.log` since the line-count mark taken before the
   store — that is, *a new receipt during the window, preferring lines from `SENDER_AE`
   (default `ORTHANC`) when they are distinguishable*. It does not identify the object: a DQR /
   C-MOVE retrieval reaches XNAT from the same Orthanc under the same calling AE, so **a
   concurrent import from the same PACS cannot be told apart**. Matching the stored object
   properly — by a value `anon_script.das` leaves intact, or by the hashed SOP UID in the stored
   file name — is a follow-up. The importer-crash signatures below are unaffected: they fail the
   run whichever import hits them;
3. a new prearchive object by arrival time alone — a genuine last resort, reported as such,
   since a concurrent DQR/C-MOVE import looks identical.

**Exit codes: 0 pass, 1 failure, 2 inconclusive.** (3) on its own is only honest evidence where
`received.log` does not exist on the receiver; there it stays a pass (exit 0) with its warning.
Where `received.log` *does* exist and gained no line for this store, the receiver's own success
logger stayed silent through a transfer it records every receipt of — so arrival time alone is
neither a pass nor a demonstrated failure, and the run exits **2**. The script probes that
existence explicitly when it takes the pre-store mark: `wc -l` reports `0` for a missing file and
an empty one alike, which cannot tell the two apart. `make -C trust/deploy/helm smoke-cstore`
maps 2 to a loud warning and still exits 0, so an inconclusive run does not break a deploy — but
anything reading `$?` from the script directly sees a status that is not "passed".

(2) is the normal path on a FLIP trust. `configure-xnat.sh` sets `anonymizationEnabled: true` on
the SCP receiver and `anon_script.das` rewrites `(0020,000D)`, `(0020,000E)` and `(0008,0018)`
through `hashUID`, so the object XNAT stores does **not** carry the UIDs Orthanc holds and (1)
cannot match. `received.log` is written after that rewrite.

It used to require `dicom.log` to gain lines instead. That is the wrong file twice over: XNAT
records successful receipts in `received.log` and keeps `dicom.log` for *errors*, and this
deployment never writes `dicom.log` at all (0 bytes while every store imports correctly), so a
healthy path failed with "dicom.log gained no lines". Its growth is now reported as context and
can never pass a run on its own. The importer signatures (`AbstractMethodError`,
`NoSuchMethodError`, `unable to read DICOM object null`) still fail the run outright, read from
both `dicom.log` and the `xnat-web` container log — whose window starts at the store (`kubectl
logs --since-time`), not at the moment the log is read, so a crash in the first seconds after
the association is not missed on a run that polls to the deadline.

Knobs: `INSTANCE_ID=<orthanc id>` (send a known instance), `PREARCHIVE_DIR`,
`PREARCHIVE_TIMEOUT` (default 90s), `PREARCHIVE_INTERVAL`, `SETTLE_SECONDS`, `DICOM_LOG`,
`RECEIVED_LOG`, `SENDER_AE`, `KUBE_CONTEXT`. The verdict itself is `scripts/cstore_verdict.py`,
unit-tested in `tests/test_cstore_verdict.py` with no cluster — including the evidence builder,
so the shell script holds no parsing of its own.

A failing run that names *no received.log line and no new prearchive object* means the
association went somewhere that is not this XNAT — check the SCP receiver Orthanc dialled
(§2.1) before suspecting the plugins.

### 2.8 xnat-db Crash-Loops on Upgrade (no `postgres` role)

Moved to the docs: [xnat-db crash-loops on upgrade: no postgres role](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-xnat-db-roles).

The postStart hook connects as `postgres` or, on a volume first initialised by a chart that rendered
`POSTGRES_USER`, as the application role itself (FLIP#1658). The behaviour is pinned by
`tests/test_xnat_db_poststart_roles.py`, which runs the rendered hook body against stubbed psql clients for
both layouts.

---

## 6. Debug Scripts

A collection of diagnostic scripts is available in `/tmp/` on the development
machine and in the chart: `sync_k8s_kit.py` and `check_status.py` at `trust/deploy/helm/`,
the rest in `trust/deploy/helm/scripts/`. Key scripts:

| Script | Purpose |
|--------|---------|
| `sync_k8s_kit.py` | Sync a registered trust kit into the cluster (Secret + override) |
| `smoke-cstore.sh` | Drive a real C-STORE through the PACS and verify XNAT received it (§2.7) |
| `cstore_verdict.py` | The smoke's verdict logic, unit-tested without a cluster (§2.7) |
| `check_status.py` | Full deployment smoke, including XNAT's plugins and DQR route |

### Available Tools on DCMTK Pod

| Tool | Command | Purpose |
|------|---------|---------|
| DCMTK | `echoscu`, `findscu`, `movescu`, `storescu` | DICOM networking |
| Python | `python3` with `pydicom`, `pynetdicom` | DICOM processing |
| pip | `pip install` | Install additional tools |

---

## 7. FL Client / FL Server Connection Issues

### 7.1 Network Policy Blocking Egress to Port 8002

Moved to the docs: [The FL client gets Connection refused [Errno 111]](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-fl-port-blocked).

---

## 8. Trust Governance Policy (FLIP#1259)

Moved to the docs: [A service will not start after a governance edit](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-governance) and
[The governance document is right, but the pods behave as if it were absent](https://londonaicentreflip.readthedocs.io/en/latest/troubleshooting/trust-node-kubernetes.html#ts-k8s-governance-ignored).

---

## 10. Preflight Looks for the Wrong Kit File

Pass the hub the site joins (`HUB=prod` or `HUB=stag`): the kit file is `trust/.env.<CODE>.<hub>`, and without
`HUB` the chart reads the development kit; a kit under its pre-FLIP#1479 name gets a one-line rename hint.
