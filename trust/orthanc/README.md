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

# Orthanc (mock PACS)

FLIP uses Orthanc, an open-source, lightweight DICOM server with a REST API, as a mock PACS that stores and serves DICOM files for testing. See the [Orthanc website](https://www.orthanc-server.com/).

## Authentication (FLIP-PT-091)

HTTP basic auth is always enforced, so the container can never boot as an unauthenticated PACS. Without this, Orthanc would fall back to the well-known `orthanc`/`orthanc` default user. The image sets `ORTHANC__AUTHENTICATION_ENABLED=true`, and its `flip-entrypoint.sh` refuses to start if any of these hold:

- `ORTHANC__AUTHENTICATION_ENABLED` is overridden to anything other than `true`;
- `ORTHANC__REGISTERED_USERS` is missing, empty, or a userless `{}`;
- any username or password in that map is empty or whitespace-only.

Orthanc username and password are set by `ORTHANC_USERNAME` and `ORTHANC_PASSWORD` in the per-trust kit file `trust/.env.<CODE>.<env>` — see the **Trust-local credentials** section of [.env.GSTT.development.example](../.env.GSTT.development.example). These are trust-local secrets; the hub never sees them. The dev templates default to `admin`/`admin` — acceptable for this mock PACS serving public test data, but change them in the kit for any shared deployment. On Kubernetes the user map comes from the `orthanc-registered-users` secret key instead (see [`trust/deploy/helm/README.md`](../deploy/helm/README.md)).

Only humans and the trust's own seeding consume these credentials: people reach the Orthanc Explorer UI over HTTPS through `web-proxy` on `PACS_UI_PORT`, which passes the browser's `Authorization` header through, and seeding uses Orthanc's own plain HTTP on the host's loopback, `PACS_LOOPBACK_PORT` (`PACS_UI_PORT` + 10000 unless the kit sets it; FLIP#2549). The platform's data path is plain DICOM (DIMSE) on port 4242 — XNAT's DQR plugin does C-FIND/C-MOVE by AE title, which involves no HTTP credentials. The DICOM-Web plugin is not enabled: nothing in FLIP issues QIDO/WADO/STOW requests.

## Getting data into Orthanc

To test FLIP locally, Orthanc needs DICOM files. The mock DICOM comes from the per-project sets on the public Hugging Face dataset
[`londonaicentre/trust-data`](https://huggingface.co/datasets/londonaicentre/trust-data)
(`dicom/<project>.tar.gz`). They are fetched anonymously over HTTPS, so no AWS CLI or credentials are required. The data version is `trust/.data_version`, a git tag on that dataset.

Bringing a trust up (`make up-trusts` from the repository root, or `make -C trust up-trust KIT=GSTT`
for one) starts Orthanc on an empty storage dir owned by uid 999 (Orthanc's). It then seeds this trust's slice of the default projects into it (see Seeding, below). The storage persists, so a later `up` uploads nothing.

## Make targets in this directory

| Target | What it does |
| --- | --- |
| `make build` | Build the `orthanc` image from this directory's Dockerfile. |
| `make up-trust-1` | Run Trust_1's Orthanc in the foreground on `deploy_trust-network-1`, using the ports and credentials from `../.env.GSTT.development.example`. |
| `make down` | Stop and remove that container (`--remove-orphans`). |
| `make shell` | Throwaway `/bin/bash` in the Orthanc image (`run --rm`) — for poking at the image, not at a running server. |
| `make test` | Pytest for `seed_orthanc.py` and `publish_dicom.py` plus `ruff check`/`format --check`. Pure Python, no Orthanc needed. |

These read defaults from the tracked kit example `../.env.GSTT.development.example`, so they always
address the **Trust_1** slot; drive any other trust through `make -C trust up-trust KIT=<CODE>`.

## Seeding a running Orthanc with datasets (FLIP#1100)

Seeding is how Orthanc gets its studies. Bring-up runs it automatically, and you can run it yourself to load chosen projects into a **running** trust's PACS. `seed-orthanc` is the PACS half of `make -C trust seed KIT=<CODE>`:

```sh
make -C trust seed-orthanc KIT=GSTT PROJECTS="cxr_project"
make -C trust seed-orthanc KIT=KCH  PROJECTS="cxr_project" CLEAR=1        # replace existing studies first
make -C trust seed-orthanc KIT=GSTT PROJECTS="cxr_project" DRY_RUN=1      # resolve and count only
make -C fl-tutorials seed-spleen KIT=GSTT                                 # spleen / brain_mri: from a regenerated local tree (below)
```

`seed_orthanc.py` is the DICOM twin of `omop_db_tools.import_tables`. For each project it:

1. reads the published `omop-csv/<project>/image_occurrence.csv` at the pinned data version (the tag in `trust/.data_version`, fetched at the commit `trust/.data_manifest.json` names for it; override with `--revision` / `HF_TRUST_DATA_REVISION`: another revision is fetched unchecked, and only with `TRUST_DATA_UNPINNED=1`, which this Makefile sets when `HF_TRUST_DATA_REVISION` is overridden);
2. keeps the accession numbers whose `source_trust` is this trust's partition: `SOURCE_TRUST` where the kit or the command line names one, else the slot number wrapped round the dataset's partitions (slot 3 of two gets 1);
3. streams the project's DICOM set (`dicom/<project>.tar.gz` at that commit — one archive per project, one copy, `<accession>/*.dcm` inside) into `volumes/dicom/<revision>/`, once, refusing it if its sha256 is not the manifest's;
4. POSTs each matching instance to `/instances` on `PACS_LOOPBACK_PORT` (Orthanc's own HTTP on the host's loopback; `PACS_UI_PORT` is `web-proxy`'s HTTPS).

The studies that land are therefore exactly the ones the trust's OMOP rows point at. If any accession in the OMOP slice has no directory in the archive, it uploads nothing. Orthanc dedupes on `SOPInstanceUID` and never overwrites, so a re-run is a no-op (`AlreadyStored`); to replace instances, use `CLEAR=1`.

`make -C trust ensure-seeded` runs this only while Orthanc holds no study, and keeps no record of
it (FLIP#2111): after a `.data_version` bump, re-run it with `CLEAR=1` for the listed projects.

### Publishing a project's DICOM set

`publish_dicom.py` turns a generator's output (a `.zip` or a directory of
`*.dcm`, any layout — instances are grouped by their `AccessionNumber` tag) into
the archive the seeder expects, and refuses to produce one the seeder could not
later resolve completely: every accession must equal the published
`image_occurrence.csv` set both ways, every `StudyInstanceUID` and `PatientID`
must be published, and the per-trust split is reported.

```sh
uv run trust/orthanc/publish_dicom.py --project spleen_project --revision 20260729 \
    --source dicom_output.zip --fill-empty-numbers --out trust/orthanc/dist/dicom/spleen_project.tar.gz
make -C trust publish-trust-data VERSION=20261001 DICOM=orthanc/dist/dicom/spleen_project.tar.gz
```

`--revision` names the dataset revision whose `omop-csv/<project>` tables the
source is checked against: an existing tag, or `main` right after uploading new
tables and before tagging them together with the archive. The archive name
carries no version — `publish-trust-data` puts it on the dataset in one commit
and tags that commit, and `trust/.data_version` is then bumped to the tag, with the `trust/.data_manifest.json` it
writes.

`--fill-empty-numbers` sets a present-but-empty `AcquisitionNumber` /
`SeriesNumber` to 1. Absent tags stay absent; populated ones are untouched.
The flag exists because the old (plastimatch-era) spleen generator left both tags empty on every
CT instance, and MONAI Deploy's loader drops such a series (see
[`wrap-model-for-deployment.rst`](../../docs/source/working-with-flip-apps/wrap-model-for-deployment.rst)).
The shared writer that replaced that generator stamps both tags.

#### Published DICOM sets (`dicom/`)

| Project | Contents | On the dataset |
| --- | --- | --- |
| `cxr_project` | 8,332 studies | every tag from `20260729` |
| `prostate_project` | 300 bpMRI studies, three series each, 19,768 instances (see [`fl-tutorials/datasets/prostate/`](../../fl-tutorials/datasets/prostate/)) | from `20260902` |
| `spleen_project` | 41 studies, 3,650 instances, filled | tags up to the FLIP#1221 cut only |

All published sets are the original generator outputs, verified against the published OMOP. From the
FLIP#1221 cut, `spleen_project` (like `brain_mri_project`) regenerates its DICOMs locally from the
public MSD archive and publishes only its tables, so there is nothing to package.

Every trust (dev, on-prem, EC2 or Kubernetes) seeds its Orthanc from the dataset at bring-up
(FLIP#1187). So the default `PROJECTS` (`cxr_project`) is a published set, and a locally
regenerated project is seeded explicitly (below).

### Seeding a project whose DICOMs are not on the dataset

`seed_orthanc.py --source <dicom tree> --tables-dir <canonical tables>` (both
together; `make seed-orthanc … DICOM_SOURCE= TABLES_DIR=`) reads a regenerated tree
in any layout — instances are grouped by their `AccessionNumber` tag, as
`publish_dicom.py` reads them — and selects this trust's slice from the local
`image_occurrence.csv` by the same `source_trust` column, with the same
zero-mismatch guard. `make -C fl-tutorials seed-spleen KIT=<CODE>` and `seed-brain-mri`
wrap this together with the OMOP half (`seed-omop … CANONICAL_DIR=`), so a project
can be proven on a running trust before its data version is tagged.

`make -C trust unseed-orthanc KIT=<CODE> PROJECTS="…"` (`seed_orthanc.py --remove-only`)
is the reverse: it deletes this trust's studies for the projects as the tables at
`HF_TRUST_DATA_REVISION` (or `TABLES_DIR=`) name them and uploads nothing — the PACS
half of moving off a re-cut project (see "Unseeding" in [`trust/README.md`](../README.md)).
