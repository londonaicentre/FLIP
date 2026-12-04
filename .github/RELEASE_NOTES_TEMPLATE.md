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

- **A trust node checks itself** (#2085, #2086, #2090, #2094, #2096, #2097). One check for a running node on Compose, Kubernetes and the EC2 node (run at the end of every on-prem and EC2 upgrade, and by `make check-onprem-trust` or `make -C trust/deploy/helm selftest`). Besides the node's services it has three new rows: **egress** (the node reaches what `trust/deploy/endpoints.toml` declares; anything else that answers is a warning for the site's IT and governance), **FL client isolation** (the FL client cannot reach the trust's data stores directly) and **drift** (what runs matches what was deployed). Each run writes a JSON and Markdown report naming the node, its release and what the checks do not cover. A CI job on a throwaway cluster proves the checks catch a broken node.
- **Kubernetes trusts upgrade themselves** (#1657, #2026, #2117, #2175, #2187, #2192, #2213). With `K8S_AUTO_UPGRADE=true` in the kit, an agent in the trust's cluster moves it to the release its hub runs, runs xnat-init and the xnat-db dump from the chart, and reports back. The hub shows the result on My Trust, with controls to hold or retry, and emails the trust admins. A trust whose last upgrade failed gets no jobs until an operator clears it.
- **An FL server restart no longer stops NVFLARE jobs** (#2229). Under NVFLARE 2.9.1, every job was refused after the hub's FL server restarted until each trust restarted its FL client. The FL server now gives a reconnecting client back its organisation and the FL API renews a stale session, so a hub deploy needs nothing from the sites. Deploys also wait for FL to go quiet, and quiesce it themselves (#2204, #2210).
- **Sample data without `sudo`** (#2111, #2112, #2119). A trust's OMOP and PACS are seeded only while they are empty, asked of the stores themselves, on every platform. A Helm upgrade of a seeded trust fetches and loads nothing, and the seed hook installs its tools at the site's own release.
- **Tighter XNAT access** (#2027, #2028, #2226). FLIP runs XNAT as its own administrator, `flipAdmin`, and disables the built-in `admin`. Downloads and uploads run on an account limited to one project, only site administrators create projects, and every project is private.
- **Security fixes from the 18 Nov internal review.** The FL client is kept off the trust's other services, on Compose and Kubernetes. Imaging-api reads cached studies and uploads by descriptor, never by path. The cohort query path at the trust re-emits only the checked query and returns no exact per-column counts. Job code can no longer write the FL images' import path (#2116, #2141, #2122). A Flower run's SuperLink admits only the trusts approved for it (#2176). Uploaded model files are scanned in a resource-limited process (#2103). The advisories are published once this release is out.
- **My Trust, laid out again** (#2179, #2188). Titled with the trust's name, with a summary strip, a Trust settings panel (the kit, automatic upgrades) and past decisions paged and filtered. Each FL net shows the FL client's health as that net's FL server sees it, and a trust a net cannot see shows as Degraded. A hub admin opens My Trust for any trust.
- **Access requests in one daily summary** (#2130, #2136). A repeat from an address that already has a pending request is not saved again, and the admin gets one summary a day at 08:00 UTC with the count of new requests, instead of an email per request.

## :warning: Breaking Changes

- **FL images from the same release** (#2141). The FLARE images keep their code under `/opt/flip`, and this release's Compose files, chart and Snowflake specs need FL images from {{TAG}}. A kit or values file that pins an older `FL_TAG` or Helm `flClient.image.pin` no longer starts the FL client.
- **XNAT's administrator is `flipAdmin`** (#2027). Compose, EC2 and on-prem kits change `XNAT_ADMIN_USER=admin` to `flipAdmin` before upgrading (*Site upgrade*); `make` refuses `admin` and says so. Anyone who signed in to XNAT as `admin` uses a personal account, or `flipAdmin` to create one.
- **The cohort page shows the record count and the age, sex and modality charts only.** Per-column counts and null counts are gone, also for stored results and for trusts on an older release. The trust's validator is stricter: a refused query shows its reason, and an approved project whose stored query is now refused stops training until the query is edited and approved again. A database error shows as `internal_error`.
- **A data-version bump no longer re-seeds a trust** (#2112). Nothing re-seeds a store that holds data; after a bump of `trust/.data_version`, each sample-data site runs its platform's re-seed. `onboard_onprem_trust.py --upgrade` and `snowflake_seed --if-needed` are removed. This release does not move the data version.
- **Flower: each run's SuperLink admits only its trusts** (#2176). Flower trusts take this release before their hub. On AWS (Flower estates only) the CI bootstrap must allow the new `ecs-fl-serverapp-task-role` before the apply, and each Flower SuperLink or FL API deploy stops the old task before starting the new one.
- **Two kit values take effect** (#2054). `EXPECTED_TRUST_ID` is now checked: a trust whose kit holds a stale id has trust-api exit on its first heartbeat, with a log line naming both ids (download a fresh kit). On Helm the kit's `TRUST_API_KEY_HEADER` replaces the chart's `Authorization`.
- **The FLARE FL API serves only what the platform calls** (#2154). Its unused admin routes (restart, shutdown, job errors and stats, delete and download job) are removed; the FLARE admin console still has them.
- **Makefiles export only the variables an env or kit file assigns** (#2160). A line that is not `KEY=value` (or a hub file's `export TF_VAR_…=…`) is no longer exported.
- **First-install verbs no longer wipe a deployed trust's XNAT** (#2287). On a trust with `HUB` set whose `XNAT_DATA_DIR` holds data, `up-trust`, `restart-trust` and `up-onprem-trust` stop before anything is stopped, and name `upgrade-trust`. A first install that failed part-way, or a second Azure `join` on the same node, re-runs with `RESET_XNAT=1`.
- **Helm `undeploy` asks first** (#2272). `make -C trust/deploy/helm undeploy` and the root `undeploy-trust-k8s` want a typed `yes`; a script passes `YES=1`. The Helm preflight now fails, instead of warning, when `values-secrets.yaml` is missing and the namespace holds no trust Secret.
- **Hub env files name the seeded Cognito users** (#2282, #2293). `make -C deploy/aws plan|apply` (and the other goals that run Terraform) need `COGNITO_ADMIN_EMAIL` and `COGNITO_RESEARCHER_EMAIL` in `.env.stag` / `.env.prod`, set to the addresses the pool already holds. CI's GitHub environments already set them.
- **`GET /api/model/{model_id}/training/log` is removed** (#2270). It read an Elasticsearch no deployment runs, and failed on every call.

## :arrows_counterclockwise: Site upgrade

<!-- The prompt to trust operators (FLIP#1204). Sites upgrade on their own schedule and to the
     release their hub runs; this section is how they learn what this release asks of them. -->

- **Required:** yes. The release carries the trust-side security fixes above, and its compose files, chart and specs need the FL images of the same release. A site on v0.15 or older follows the [v0.16.0 Site upgrade](https://github.com/londonaicentre/FLIP/releases/tag/v0.16.0) section as well (the XNAT database upgrade); one `upgrade-onprem-trust` to {{TAG}} does both.
- **Order:** the hub first, then each site when its operator chooses. A site on v0.16 keeps working against a hub on {{TAG}}. Flower sites are the exception: each Flower trust upgrades **before** its hub (#2176).
- **Refreshed kit needed:** no. Compose, EC2 and on-prem kits need the one edit below.
- **Before the upgrade, in the kit file** (Compose, EC2, on-prem): set `XNAT_ADMIN_USER=flipAdmin` and delete the `XNAT_ADMIN_INITIAL_PASSWORD` line and its comment. The upgrade creates `flipAdmin` with the kit's existing `XNAT_ADMIN_PASSWORD` and disables `admin`. Helm and Snowflake trusts change nothing.
- **A site with a real PACS** (#1142, #1143): XNAT's DICOM receiver is now published on the host only when `PACS_HOST` names a real PACS, and can admit only named senders. Set `PACS_STORE_SENDERS` in the kit to the AE title the PACS stores from, at the address it sends from (`AE@IP`, see `trust/.env.example`), then check a retrieval. Leave it unset on a trust that uses the mocked PACS.
- **Kubernetes trusts with automatic upgrades** (#2187, #2213): move to {{TAG}} **by hand**, once, with the command below, or turn automatic upgrades off first. The previous release's agent would apply this chart's Role changes only in part, and its stored values still name XNAT's `admin`. From {{TAG}} on, the agent moves the trust, its FL client pin included.
- **What the upgrade changes on the node:** the FL client joins its own network, which only imaging-api and data-access-api share (Compose `<project>_fl-clients`; on Kubernetes a NetworkPolicy, which needs an enforcing CNI); trust-api and data-access-api move together, as one upgrade does. Each existing XNAT project gets its project account at imaging-api's first start, and projects are made private. On Compose, a kit that sets neither `OMOP_DATA_DIR` / `ORTHANC_STORAGE_DIR` nor `FLIP_DATA_ROOT` keeps the directories it already used (#2055); no data moves.
- **Operator command**, on the trust host, from your FLIP checkout:
  ```bash
  git fetch --tags origin && git checkout {{TAG}}
  make upgrade-onprem-trust KIT=<CODE>
  ```
  It ends with the new node check and its report (`make check-onprem-trust KIT=<CODE>` runs it again). Kubernetes: `make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG={{TAG}}`, then `make -C trust/deploy/helm selftest HUB_CHECK=1`. EC2 node: `make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env> TAG={{TAG}}`, which also ends with the node check. All from a checkout at {{TAG}}.
- **NVFLARE sites after the hub's upgrade:** nothing. If a job fails at submission with `Sites [...] are unknown or do not belong to org`, restart that trust's FL client once (Compose: `docker restart <project>-fl-client-net-1-1`; Helm: `kubectl -n <ns> rollout restart deploy/<release>-flip-trust-fl-client-net-1`). The fix (#2229) was tested on staging, not on the production FL listener's port 443.
- **Hub operators:** the production apply replaces the hub's three ECS security groups once, creating the new ones first (#2093, #2172), and moves the FL server to 1 vCPU (#2202). It is FL-affecting, so it holds at *Wait for FL quiescence*: turn on Deployment Mode, wait for `GET /fl/quiesce` to show no BUSY net, then approve `fl-quiesce-prod` (#2259). Expect about 1.5 minutes without flip-api. The apply also updates the access-request email template in SES.
- **Known issues:** the Snowflake trust's NVFLARE client (#2092); Snowflake's imaging-api keeps the old XNAT service password after a kit change until it restarts (#2219); two kits on one host must not share a kit folder (#1991).

## :seedling: New Features

- One running-node check with egress, isolation and drift rows, and a report per run (#2085, #2086, #2090, #2094, #2096, #2097).
- Trust auto-upgrade on Kubernetes, with My Trust controls and an upgrade email; staging trusts follow develop through `v<next>-dev.N` staging candidates (#1657, #2026, #2117, #2175).
- `FLIP_DATA_ROOT`: one kit key puts every store of a Compose trust under one directory (#2114).
- My Trust: open to hub admins for any trust, laid out again, FL client health per net (#2179, #2188); the account menu shows a role-tinted avatar and names the UI's and the API's builds when they differ (#2194, #2196).
- Deploys wait for FL to go quiet and can quiesce it themselves (#2204, #2210).
- XNAT downloads and uploads on per-project accounts; projects private, created only by site administrators (#2028, #2226).
- FLARE kits: one provisioning builder, one start-up renderer and a least-privilege site authorization policy for new kits; optional kit setting `FL_LOG_LEVEL` (#2215).
- One AES envelope module, the same text in the hub and the three trust APIs, with a CI check for drift; an empty `AES_KEY_BASE64` is refused by name in every service (#2285).
- `make help` at the repo root and in `trust/`; `make -C trust up-trust` checks the kit before creating anything, and both `deploy-trust-k8s` spellings run the same recipe (#2272).
- A kit downloaded from the FLIP UI installs on every node type that takes one: Kubernetes (on the node or as the kit Secret), AKS, EKS, the Azure VM and the AWS EC2 node, as before on Compose. A site needs nothing from the hub's AWS account on any of them; a new chart target, `restart-fl-clients`, picks up a kit staged again on a running trust (#2302).
- Release checks: the gates check the host first (`make release-preflight`), run the FLARE tutorials two at a time while the instance's images build, keep each trust's data in one folder that teardown removes, record the tool versions and tutorial data each pass ran on, and rerun only what has not passed (`RESUME=1`) (#2299, #2303).
- Docs: one path for a trust operator from registration to a first job, a pilot on synthetic data, a node for health-record data only, and loading a trust's own OMOP data (#2237).

## :bug: Bug Fixes

- NVFLARE jobs run after an FL server restart without restarting the trusts' FL clients (#2229).
- The apply replaces the hub's security groups create-first, and CI refuses a plan that cannot (#2172); the staging check waits for the build the apply pinned (#2121, #2193); a production FL approval no longer gets skipped silently (#2260).
- The Helm trust-seed hook installs its tools at the site's release, not develop (#2119); a Helm trust in FL slot 3 or above seeds its sample data (#2245).
- Auto-upgrade never half-applies an RBAC change, moves a tracking FL client pin, and reports a failure to the hub (#2187, #2192); an upgraded trust takes the new chart's defaults (#2213).
- The OMOP vocabulary load builds each table's indexes after copying its rows (#2228).
- A Compose trust started without the Ansible playbook finds its logging config (#2247); the Flower images turn off flwr's telemetry and version check (#2252).
- Silent divergences between node shapes fixed: kit keys reach every shape, node Makefiles keep what was deployed, Helm verbs keep the release's values, Snowflake's hub-egress switch lives in the kit (#2048–#2056); Kubernetes trusts take the FL kit path from the kit file (#2045) and deploy with rights limited to their namespace (#2057).
- `TRUST_LOG_LEVEL=DEBUG` applies to the trust APIs' own loggers only, and the checklist warns about it instead of failing (#2231).
- Flower validates a run ID before stopping a job (#2203); a duplicate upload to imaging-api answers 409 (#2197); Flower's FL API and FL server stay in their zone on ECS (#2208); the UI publish clears the old `demo/` prefix (#2139); FLIP's full name is spelt the same everywhere (#2138).

## :book: Documentation

- The trust operator path, a synthetic-data pilot and loading your own OMOP data (#2237); CPU-only and no-root TRE nodes (#2128); the weekly drift sweep (#2126); the trust operator pages agree with each other and the code (#2280); the kit template says what a site operator sets (#2284); CONTRIBUTING is the guide for a person, the runbooks move to `docs/developer/` (#2290, #2291).

## :white_check_mark: Release checks

<!-- The gates that cannot run in CI: no GitHub-hosted runner has a GPU, and both the suite and the smoke test need real hardware and a full stack. Written by `make release-record` from `make release-gates` results — see *Pre-release checklist* in docs/developer/releasing.md. -->

Tutorial suite, on a GPU host:

- [x] FLARE — `make -C fl-tutorials run-all-tutorials`
- [x] Flower — `make -C fl-tutorials run-all-tutorials FL_BACKEND=flower`
- [x] Host and date recorded: NVIDIA GeForce RTX 5090 workstation, 3 December 2026

FLARE: all 11 tutorials passed in 7 min 51 s — 3d_spleen_segmentation 2 min 2 s, xray_diffusion 4 min 50 s, arkplus_fine_tuning 2 min 50 s, brain_mri_ldm_stage2_diffusion 1 min 5 s, brain_mri_ldm_stage1_autoencoder 1 min 20 s, arkplus_multimodel_classification_evaluation 52 s, xray_classification 44 s, ehr_risk_prediction 34 s, arkplus_baseline_classification_evaluation 30 s, biomarker_causal_discovery 25 s, 3d_spleen_segmentation_evaluation 27 s.
Flower: all 6 tutorials passed in 3 min 20 s — xray_classification 32 s, 3d_spleen_segmentation_evaluation 27 s, 3d_prostate_segmentation 46 s, 3d_spleen_segmentation 47 s, biomarker_causal_discovery 21 s, ehr_risk_prediction 27 s.

Full-platform smoke test, against a running deployment:

- [x] FLARE — `make e2e_smoke`
- [x] Flower — `make e2e_smoke FL_BACKEND=flower`

Run at `e462084dd` on an isolated instance (`rel0170`) built from that commit — every repo-built image at `:rel0170`, checked by `make release-verify` — started from empty state: FLARE reached RESULTS_UPLOADED in 13 min 47 s; Flower reached RESULTS_UPLOADED in 5 min 44 s.

At the same commit: `make unit_test` passed, `make integration_test` passed.

Environment: Docker 29.9.3, Compose 5.7.1, NVIDIA driver 580.196.07, uv 0.13.10, Python 3.12.3; the instance's trusts ran as the operator (`FLIP_UID`).
Tutorial data (fingerprint of each dataset's file names and sizes): ad_biomarkers present, arkplus `626254234e21`, brain_mri `0aa26210ea11`, prostate `d6e0e32b5d19`, spleen `0fc48aebe174`, synthea `ba73edd197c2`, weights `9f7039321ac1`, xrays_mini_300 `063512017121`.

## :file_folder: PRs merged in this release

<!-- auto-populated by the release workflow -->

## :star: Acknowledgements

A big thank you to the following contributors for their work on this release:

<!-- auto-populated by the release workflow -->
