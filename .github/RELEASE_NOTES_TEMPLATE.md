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

# :package: {{PROJECT}} {{VERSION}} Release Notes

## :sparkles: Highlights

- **The trust's web pages over HTTPS, through one proxy** (#2541, #2554, #2616). XNAT (with its viewer), Orthanc's UI and MONAI Label are now reached only through `web-proxy`, over TLS with post-quantum key exchange, on Compose and Kubernetes alike. A Kubernetes site can now give clinicians an address for XNAT, so its invite links work without a tunnel. A site that names no certificate of its own gets a CA made for the trust. A renewed certificate is served within minutes, without a restart.
- **Post-quantum TLS on the FL links** (#2522, #2527). Every FLIP Python image moves to Debian trixie, whose OpenSSL 3.5 offers the hybrid `X25519MLKEM768` key exchange, so traffic recorded today cannot be decrypted later by a quantum computer. Both ends of an NVFLARE link use it once both are on {{TAG}}; until then they fall back to classical key exchange. A test keeps the hub's TLS policy post-quantum.
- **OMOP where the site keeps it** (#2357, #2600, #2611, #2605). A Compose or Kubernetes trust can read its OMOP from the site's Snowflake, signing in with a key pair or a programmatic access token. EC2, EKS, Azure VM and AKS nodes use the site's own managed PostgreSQL, over verified TLS, and no longer run an OMOP container.
- **A cohort is queried once at approval, not every round** (#2595). A trust saves the approved cohort's rows next to its frozen membership and serves every model and round from them. It queries OMOP again only when training asks and the rows are more than `COHORT_REFRESH_DAYS` old (10 by default). On Snowflake this means much less warehouse time. The rows stay on the node for up to 10 days, so information governance should agree before a site upgrades (*Site upgrade*).
- **Cohorts that say what they count** (#2583, #2584, #2585, #2578, #2602, #2607). Every count names its unit: one row per study for imaging, and patients and records for health records. The imaging card now reaches 100%. Five new charts show ethnicity, condition, body site, study year and studies per patient, each one thresholded. A **Next: stage project** button appears on the query page as soon as one trust is ready. Age now comes from `year_of_birth`, so a trust without the optional `birth_datetime` still answers. Large person ids stay exact.
- **A sound health-records tutorial** (#2526, #2542, #2591, #2514, #2499, #2498). The type 2 diabetes tutorial predicts from a landmark cohort on a 29,028-person Synthea dataset, with the downloads checked against the manifest and the conversion scripts in the repository. The docs now give a health-records model a path from the simulator to the UI, and the readiness checklist says what a trust with no imaging needs.
- **The hub: no RDS Proxy master login, and FL addresses by command** (#2459, #2471, #2540, #2551). flip-api connects to the database directly with IAM, as its own role, and can no longer connect as the master user. A hub admin admits a trust's egress address at the FL endpoint with `make -C deploy/aws admit-trust-address`. Deleting a trust retires its FL kit slot, so its kit is never issued to another trust.
- **Stop and delete you can rely on** (#2555, #2484, #2483). A Stop that arrives while a job is being submitted, or that cannot reach the FL server, no longer leaves a run training on a net the hub thinks is free. Deleting a model whose run has ended no longer needs the FL server.
- **Admin pages** (#2576, #2609, #2516, #2570, #2537). Admin Users has a read-only view of each user with their projects, an Edit User drawer, and a way to remove a user from a staged or approved project. My Trust offers automatic upgrades only to a trust that has an upgrade agent. Trusts are listed in a fixed order, and the projects list names each project's type in words.
- **Security fixes** (#2509, #2533, #2510, #2511, #2548, #2566). Project Viewers can no longer download a model's results through the API, and nobody can download the results of a deleted model. A trust host's Docker Swarm listens on loopback only. 11 imaging-api routes that nothing called, and that ran with the admin XNAT session, are removed. Evaluation apps load `.safetensors` checkpoints. `upload-kits-to-s3` refuses a sync that would delete kits.
- **A first `make up` that just works** (#2512, #2497, #2513, #2500, #2598). The first run does the one-off setup: secrets, XNAT plugins, the swarm and the FL kits. Development trusts run as you, so no sudo password is needed. `make reset` returns the stack to a fresh clone, and a development trust keeps its data in one folder.

## :warning: Breaking Changes

- **Cohort queries return `person_id`, and an imaging cohort has one row per study** (#2583). A query that returns no `person_id`, including one that returns `accession_id` alone, is refused. An imaging query that repeats an accession is refused once it clears the threshold, and the message says how to collapse the series rows. Saved queries of either shape must be rewritten. Choosing a series by returning only that series' row is no longer possible. A health-records query may still return several rows per patient. Projects already approved keep their frozen membership.
- **The trust's web pages are HTTPS only** (#2541, #2554). The XNAT UI keeps its port and moves to `https://`, and old `http://` bookmarks are redirected. Orthanc's UI is HTTPS on `PACS_UI_PORT`, bound to `PACS_UI_BIND_HOST` (loopback by default, not `TRUST_BIND_ADDRESS`). MONAI Label publishes no port of its own and must be `https://`.
  - **Compose:** the kit keys `XNAT_TLS_*` are now `WEB_TLS_*`, and a kit that still sets an old key is refused. xnat-web's plain HTTP moves to `127.0.0.1:XNAT_LOOPBACK_PORT` and Orthanc's to `127.0.0.1:PACS_LOOPBACK_PORT`, each its UI port + 10000 by default, and both must be free on the host.
  - **Helm:** `xnat.nginx` is now `webProxy`. MONAI Label's NodePort keys are gone: expose `webProxy.listeners.monailabel` instead. An xnat-web, Orthanc or MONAI Label Service that is not `ClusterIP` is refused. Nothing is exposed until the site sets a listener, so the chart's defaults change nothing.
- **Cloud trust nodes need a database of their own** (#2605). EC2, EKS, Azure VM and AKS nodes no longer run an omop-db. A kit that names no `OMOP_EXTERNAL_HOST`, and does not use the Snowflake backend, is refused. An EC2 node no longer loads the core vocabulary from the kit bucket. Helm's `omopDb.external` connects with `sslmode: verify-full`, so a database whose certificate is not publicly trusted needs `omopDb.external.sslmode` set (Amazon RDS's CAs are included).
- **Helm chart and data-access-api image on the same release** (#2357). The container reads `POSTGRES_*` instead of `OMOP_DB_*` / `DATA_ACCESS_POSTGRES_*`. Kit files do not change. `omopDb.external.port` is now honoured; it always dialled 5432 before.
- **Project Viewers cannot download model results** (#2509). `GET /files/model/{id}/fl/results` answers 403 to a Viewer, as the UI already implied. Admins, the project owner and Researcher members are not affected.
- **Hub API routes removed** (#2511). Five routes that no client called are gone: `PUT /trust/{trust_id}/model/{model_id}/status/{trust_status}`, `GET /model/{model_id}/trusts`, `GET /files/{file_ids}`, `POST /files` and `GET /projects/{project_id}/trusts/approved`. The model file list no longer carries `created` and `modified`, which were always null. imaging-api loses 11 trust-internal routes under `/projects/`, `/imaging/` and `/users`.
- **flip-utils** (#2511, #2504). Removed: `flip.nvflare.components.InitialPTModelLocator` (use `PTModelLocator`), `flip.utils.get_model_weights_diff` (send `FLModel(params=diff, params_type="DIFF")`), `FlipTasks.CLEANUP`, `FlipTasks.POST_TASK`, `FlipEvents.LOG_EXCEPTION`, `FlipMetricsLabel` and `FLIP_PARTICIPATING_CLIENTS_KEY`. `FLIP()` now takes only `job_type`. `flip.monai.build_datalist` skips only a study that imaging-api answers 404 for, and raises on any other fetch error instead of training on what is left.
- **Deleting a trust uses up its FL kit slot** (#2551). A trust in a queued or running job cannot be deleted, and the hub names the models it is in. The upgrade also retires the free slots that a deleted trust may still hold a kit for.
- **Hub Terraform drops its pre-v0.17 state migrations** (#2511). A fork whose state still uses addresses from before v0.17 must apply v0.18.x first. Applied directly, this release plans replacements, among them the Cognito user pool.
- **Developers.** The development UI moves to host port 44350 (#2500); an existing `.env.development` keeps its port. A new development kit keeps its trust's data under `trust/data/<CODE>/` (#2598). `make up` refuses an env file that still holds a `<placeholder>` (#2512). The omop-db build-and-populate stack (`up-build`, `populate`, …) is removed (#2592). A local copy of the health-records tutorial data predates #2526's cohort and fails `ehr_risk_prediction` with missing columns: fetch it again with `make -C fl-tutorials download-synthea-data`.

## :arrows_counterclockwise: Site upgrade

<!-- The prompt to trust operators (FLIP#1204). Sites upgrade on their own schedule and to the
     release their hub runs; this section is how they learn what this release asks of them. -->

- **Required:** yes. {{TAG}} moves the trust's web pages to HTTPS and its TLS to post-quantum key exchange, and carries the trust-side security fixes above.
- **Before the upgrade, information governance:** the trust now keeps the approved cohort's rows on the node, for up to 10 days (#2595). They are readable by data-access-api's user only and are not encrypted by FLIP, so the node's disk should be. Once a patient opts out and leaves OMOP, the change reaches an already approved project's training within that interval, where before it reached the next fetch. A site can shorten the interval with `COHORT_REFRESH_DAYS` (1 day at least), but cannot turn the saved rows off. Agree both with your IG function before you upgrade (*docs → Governance and compliance*).
- **Order:** the hub first, then each site when its operator chooses. NVIDIA FLARE and Flower do not move in this release, so neither backend needs a Deployment-Mode window. Until every trust in a health-records project is upgraded, its cohort total reads "M records" in place of patients.
- **Refreshed kit needed:** no. Compose kits need the local edits below.
- **Before the upgrade, Compose trusts:**
  - Rename any `XNAT_TLS_CERT_FILE`, `XNAT_TLS_KEY_FILE` and `XNAT_TLS_HOSTNAMES` to `WEB_TLS_*`. To use the site's own certificate, name it there. Otherwise set `WEB_TLS_HOSTNAMES` to the name clinicians type: the generated CA is limited to localhost, 127.0.0.1 and those names, and changing them later makes a new CA.
  - Check that `XNAT_WEB_PORT` + 10000 and `PACS_UI_PORT` + 10000 are free on the host, or set `XNAT_LOOPBACK_PORT` and `PACS_LOOPBACK_PORT`.
  - With `MONAI_LABEL=true`, change `MONAI_LABEL_PUBLIC_URL` to `https://`.
  - Remove an `XNAT_TAG` pin older than {{TAG}}. The upgrade refuses one, because the web proxy image has a new name.
- **After the upgrade, Compose trusts:** unless the kit names the site's own certificate, browsers warn until the trust's CA, `tls/ca.crt` in the XNAT data folder, is installed on clinicians' machines. Host scripts that called `http://127.0.0.1:<XNAT_WEB_PORT>` move to `XNAT_LOOPBACK_PORT`. Rolling back to v0.18 first needs `docker rm -f <stack>-web-proxy-1`.
- **Kubernetes trusts:** rename `xnat.nginx` to `webProxy` in any values file. To let clinicians reach XNAT, Orthanc or MONAI Label, expose its `webProxy.listeners.<name>` as a NodePort or LoadBalancer with `allowedCIDRs`. The chart README's *Opening the trust web UIs* gives the command that fetches the CA. A Kubernetes trust that installs the upgrade agent is offered automatic upgrades after the agent's first hourly check (#2516).
- **EC2, EKS, Azure VM and AKS nodes:** before the upgrade, move any OMOP data the node holds into a database of the site's own and add `OMOP_EXTERNAL_HOST` to the kit (#2605). We know of no node running its own omop-db. An Azure VM node now upgrades with `make -C trust/deploy/terraform/azure/vm upgrade KIT=<CODE> HUB=<env>` (#2508). A node whose code predates the verb moves its code once with `make reprovision REF={{TAG}}`, with no job running, then upgrades (*docs → Azure VM node*).
- **Sites with sample data:** the trust-data pin moves from `20261125` to `20261215`. `cxr_project` (healthy chest X-rays stored as normal lungs, #2544) and `prostate_project` (persons get their DICOM birth date, #2578) change, and person ids do not. Nothing re-seeds a trust that holds data, so after the upgrade re-seed those projects: `make -C trust seed KIT=<CODE> PROJECTS="cxr_project prostate_project" CLEAR=1` on Compose, `make -C trust/deploy/helm reseed KIT=<CODE>` on Kubernetes, `make seed RESEED=1` from an EC2 node's root. A trust that loaded the Synthea health-records cohort runs `make -C trust load-synthea-ehr KIT=<CODE>` again for the new cohort and its ethnicity data (#2526, #2591).
- **Compose hosts (on-prem, EC2, Azure VM), once:** move Docker Swarm onto loopback (#2510). Do it after the upgrade, with no XNAT job running, by following *Move a host that is already in a swarm* in the on-premises guide. Until then the swarm's ports listen on every interface.
- **A project approved before {{TAG}}, at a trust whose person ids exceed 2^53, with a NULL `person_id` in the cohort** (#2607): its frozen ids were rounded and stop matching. Approving the project again does not repair it: delete the trust's cohort snapshot and freeze the cohort again, or make a new project.
- **If an FL connection stops at the TLS handshake after the upgrade:** the post-quantum ClientHello is about 1.2 KB larger, and some older middleboxes drop one that is split across two TCP segments (#2522). Tell the FLIP team, and ask the network team whether a proxy or firewall inspects the connection.
- **Operator command**, on the trust host, from your FLIP checkout:
  ```bash
  git fetch --tags origin && git checkout {{TAG}}
  make upgrade-onprem-trust KIT=<CODE>
  ```
  Kubernetes: `make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG={{TAG}}`, or let automatic upgrades move it, then `make -C trust/deploy/helm selftest HUB_CHECK=1`. EC2 node: `make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env> TAG={{TAG}}`. Azure VM: `make -C trust/deploy/terraform/azure/vm upgrade KIT=<CODE> HUB=<env> TAG={{TAG}}`. Run each from a checkout at {{TAG}}; each ends with the node check.
- **Hub operators:**
  - **Release apply:** it moves flip-api off RDS Proxy onto IAM authentication against the instance, as the `flip_api` role (#2459, #2471). It creates `ecs-db-app-role-execution-role` and runs the role setup task in the same apply. The proxy itself goes in a later release. The apply also re-runs the EFS kit sync (#2504) and moves the FL server to the trixie image, so it holds at *Wait for FL quiescence*. Approve `fl-quiesce-prod`: with `FL_QUIESCE_AUTO_PROD=true` the apply turns Deployment Mode on, waits for no BUSY net and turns it off after; without it, do those steps by hand first (`GET /fl/quiesce`). NVFLARE clients on v0.17.0 or later reconnect by themselves.
  - **NVFLARE server kit:** to give the FL server `disable_client` (#2551), update the server kit's `authorization.json.default` in S3, then run `deploy/aws/scripts/reset-fl-server-local.sh` before the apply restarts the server (`fl-services/nvflare/README.md`, *Site authorization policy*). Trust kits do not change. Until then, deleting a trust still retires its slot on the hub, and the hub logs an error before each NVFLARE submission.
  - **New commands:** `make -C deploy/aws admit-trust-address CIDR=<address> SITE=<CODE> HUB=<env>`, `trust-addresses` and `remove-trust-address` manage the FL endpoint's allowed addresses (#2540). `upload-kits-to-s3` and `upload-creds-to-s3` refuse a sync that would delete kits (`ALLOW_S3_DELETE=1` overrides, #2566).

## :seedling: New Features

- The trust web proxy for XNAT, Orthanc and MONAI Label, on Compose and Kubernetes, with certificate reload (#2541, #2554, #2616).
- Python images on Debian trixie with post-quantum key exchange (#2522); the hub's TLS policy kept post-quantum (#2527).
- OMOP from the site's Snowflake on Compose and Helm, by key pair or programmatic access token (#2357, #2600); cloud nodes on the site's own PostgreSQL, with `make prepare-omop` for test databases (#2605).
- Saved approved-cohort rows and `COHORT_REFRESH_DAYS` (#2595).
- Ethnicity, condition, body-site, study-year and studies-per-patient cohort charts (#2584); cohort counts with their unit (#2583); **Next: stage project** on the cohort query page (#2585); age and sex charts for the prostate cohort (#2578).
- The type 2 diabetes tutorial on a 29,028-person Synthea cohort, with checked downloads and the conversion scripts (#2526, #2542, #2591); "Data ready" in place of "Dataset enriched" for a project with no imaging (#2514).
- flip-api on the database as its own IAM role (#2459, #2471); `admit-trust-address` for the FL endpoint (#2540); FL kit slots retired with their trust (#2551).
- Admin Users: a read-only user view, an Edit User drawer, and removal from a project (#2576); Imaging / Tabular in the projects list (#2537).
- Azure VM node upgrades (#2508).
- `.safetensors` checkpoints for evaluation apps and the tutorials (#2548).
- Development: a first `make up` that does the one-off setup, development trusts that run as you, `make reset`, one data folder per development trust (#2512, #2497, #2513, #2598).
- The demo recorder: a prostate MRI profile, a 16:9 MacBook-sized frame, and staging through **Next** (#2568, #2580, #2588).

## :bug: Bug Fixes

- A Stop during job submission, or one whose abort cannot reach the FL server, no longer leaves a run going on a net the hub thinks is free; deleting a finished model no longer needs the FL server, nor logs an error and a false "aborted" line (#2555, #2484, #2483).
- Twelve places where a failure was hidden or a fallback gave a wrong answer, across flip-utils, the FL APIs, the Ark+ tutorials, kit parsing, the EFS task and the destroy script (#2504).
- Deleted models' results can no longer be downloaded (#2533); **Download all** is hidden from Viewers (#2535); the Admin Users page no longer shows the previous user's projects (#2609).
- My Trust offers automatic upgrades only where an agent exists (#2516); trusts are listed in a fixed order (#2570).
- Docker Swarm on loopback for every init FLIP runs or documents (#2510).
- The cohort age chart works without `birth_datetime` (#2602); exact large person ids with a NULL in the column (#2607); healthy chest X-rays stored as normal lungs: Yes (#2544).
- Snowflake follow-ups: SPCS's schema, no driver text in logs, the full column list, the key Secret (#2611).
- Dead routes, code and settings removed, and comments that described history rewritten (#2511).
- `upload-kits-to-s3` refuses a sync that would delete kits (#2566).
- Development: a remote-host UI port that works from a Mac (#2500); the CI large-file limit raised for lock files (#2534); the release preflight no longer needs a tutorial's output folder (#2478); one VS Code recommendation fewer (#2593).
- Dependencies: css-what 8.1.0 (GHSA-4x64-245j-54h4) (#2562), and flip-ui's in-range releases and dev-tooling majors (#2564).

## :book: Documentation

- The Deploy FLIP pages rewritten for a first-time deployer, with Kubernetes recommended for production (#2615); 25 statements the code contradicted fixed (#2496); the weekly sweep (#2558).
- A health-records path from the simulator to the UI (#2499), the readiness checklist for a trust with health records alone (#2498), and what the T2DM score comes from (#2518).
- What a site sets up so its PACS can be reached (#2560); node sizing for GPU tiers and Kubernetes (#2525); the quickstart without a GHCR login (#2495).
- FLIP-themed SVG figures in place of Mermaid, with a guard (#2521); README figures for the spleen and x-ray tutorials (#2420); the create-project GIF shows adding a user (#2573).
- FLIP's Hugging Face repos moved to the `londonaicentre` organisation, and the docs GIFs published by trusted publishing (#2545); the server-only NVFLARE policy update (#2561).

## :white_check_mark: Release checks

<!-- The gates that cannot run in CI: no GitHub-hosted runner has a GPU, and both the suite and the smoke test need real hardware and a full stack. Written by `make release-record` from `make release-gates` results — see *Pre-release checklist* in docs/developer/releasing.md. -->

Tutorial suite, on a GPU host:

- [x] FLARE — `make -C fl-tutorials run-all-tutorials`
- [x] Flower — `make -C fl-tutorials run-all-tutorials FL_BACKEND=flower`
- [x] Host and date recorded: NVIDIA GeForce RTX 5090 workstation, 16 December 2026

FLARE: all 12 tutorials passed in 9 min 6 s — totalsegmentator_inference 2 min 21 s, xray_diffusion 4 min 35 s, arkplus_fine_tuning 2 min 34 s, arkplus_multimodel_classification_evaluation 1 min 5 s, 3d_spleen_segmentation 2 min 8 s, brain_mri_ldm_stage1_autoencoder 1 min 17 s, brain_mri_ldm_stage2_diffusion 54 s, xray_classification 42 s, arkplus_baseline_classification_evaluation 29 s, 3d_spleen_segmentation_evaluation 28 s, biomarker_causal_discovery 28 s, ehr_risk_prediction 39 s.
Flower: all 6 tutorials passed in 3 min 24 s — xray_classification 31 s, 3d_spleen_segmentation_evaluation 27 s, 3d_prostate_segmentation 44 s, 3d_spleen_segmentation 49 s, biomarker_causal_discovery 21 s, ehr_risk_prediction 32 s.

Full-platform smoke test, against a running deployment:

- [x] FLARE — `make e2e_smoke`
- [x] Flower — `make e2e_smoke FL_BACKEND=flower`

Run at `d7e5dcfe8` on an isolated instance (`rel0190`) built from that commit — every repo-built image at `:rel0190`, checked by `make release-verify` — started from empty state: FLARE reached RESULTS_UPLOADED in 9 min 30 s; Flower reached RESULTS_UPLOADED in 5 min 29 s.

At the same commit: `make unit_test` passed, `make integration_test` passed.

Environment: Docker 29.9.3, Compose 5.7.1, NVIDIA driver 580.196.07, Python 3.12.3; the instance's trusts ran as the operator (`FLIP_UID`).
Tutorial data (fingerprint of each dataset's file names and sizes): ad_biomarkers present, arkplus `626254234e21`, brain_mri `0aa26210ea11`, prostate `d6e0e32b5d19`, spleen `0fc48aebe174`, synthea `1d9268096229`, totalsegmentator `5b903c6d52fc`, weights `9f7039321ac1`, xrays_mini_300 `063512017121`.

## :file_folder: PRs merged in this release

<!-- auto-populated by the release workflow -->

## :star: Acknowledgements

A big thank you to the following contributors for their work on this release:

<!-- auto-populated by the release workflow -->
