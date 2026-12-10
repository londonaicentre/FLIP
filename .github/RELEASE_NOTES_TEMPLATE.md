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

- **Compose trusts come back after a Docker restart** (#2370, #2379). On a Compose trust, XNAT is now a Compose project and the trust network a bridge, in place of a swarm stack on an overlay network. A daemon restart or a reboot no longer leaves the trust without XNAT or its network. The first upgrade to {{TAG}} makes the move (*Site upgrade*).
- **XNAT 1.10.3, and XNAT passwords of each kit's own** (#2405, #2402, #2393, #2410). 1.10.3 is an upstream security release, which XNAT asks every site to take as soon as possible. The kit templates no longer carry XNAT passwords that anyone reading this repository knows: each kit gets its own, and `admin` or `flip` is refused on a deployed kit. XNAT names archived DICOM files from hashes only, never from header text.
- **TotalSegmentator at a trust, through a new `inference` job type** (#1946, #2366). FLARE only. A model runs at each trust with no training, labels or checkpoint, and stores what it produces in the trust's XNAT. The new tutorial segments 11 structures on every CT of a cohort and saves each mask on its scan.
- **Fewer dead ends for researchers** (#2350, #2351, #2352). A trust whose cohort query failed shows as failed, not as running, and the charts wait for the trusts still running. A query whose SELECT list names neither `person_id` nor `accession_id` is refused with a message naming the column, instead of reading as a privacy refusal. A training run skips a study its trust does not hold, stops if fewer than `MIN_FETCHED_FRACTION` of the studies could be fetched (0.5 unless the app's `config.json` sets it), and the model page shows each site's studies fetched and skipped and its training samples.
- **Flower 1.45, and a Flower run that trained nothing ends in ERROR** (#2328, #2335, #2371). Local differential privacy is Flower's own `LocalDpMod`, and integer buffers such as BatchNorm's counters stay on the site. An update a site refuses reaches the hub as a client error, and a run in which no round aggregated a model ends in ERROR instead of uploading the untrained initial model.
- **More than one PACS per trust** (#2344, #2369). `PACS_ADDITIONAL` in a Compose kit, or `pacs.additional` in Helm values, registers further PACS beside the default one, and switching the default no longer fails on a shared or moved label.
- **The Central Hub runs on Graviton (ARM64)** (#2416, #2417, #2461). Every hub image is now built for amd64 and arm64, and the hub's ECS tasks and its database run on ARM64, about 20% cheaper than x86. The trusts stay on x86 and need do nothing.
- **Grafana views for the trust operator** (#2413, #2401). A node overview and an activity view, built from the node's own data. The trust's log stack collects only the trust's own containers, on a network of its own.
- **Security fixes from the internal review** (#2330, #2338, #2398, #2400, #2415). The FL client holds a key of its own, derived from the trust's internal service key: it opens only the routes a job uses (the cohort's data frame, and image download and upload), and the trust's other routes refuse it. Uploaded model files are scanned by loading them with an allowlist, not by picklescan's denylist, and TorchScript files are refused. NVFLARE job pods never run as root and take their image from the site. Sample data is checked against the release's checksums. Reading a model checks access first, and its answer no longer tells whether a model exists. Imaging emails go only to the project members the hub listed. The hub's bastion has no SSH key. The hub's Cognito app client allows only the sign-in flows the UI uses (#2426), the UI encodes every id it puts in an API path (#2439, #2449), and federated results always download as files (#2446). The advisories are published once this release is out.

## :warning: Breaking Changes

- **Hub env files: `ALB_SUBDOMAIN` is now `HUB_DOMAIN`** (#2386). Rename the key in `.env.stag` and `.env.prod`. A Terraform goal (`make -C deploy/aws plan`, `apply` and the others) stops until you do, and its message names the old key. CI's GitHub environments already set `HUB_DOMAIN`. The Terraform variable `ALB_HTTPS_PORT` is now `WEB_LISTENER_PORT`; nothing set it, so its default of 443 still applies.
- **The hub's bastion has no SSH key** (#2415, #2418, #2422). Reach it with Session Manager: `make -C deploy/aws bastion-shell`. `ssh flip`, `make ssh-config`, `make ansible-init` and `provision-bastion` are removed, `~/.ssh/host-aws` is no longer needed for the hub, and the bastion, now on Amazon Linux 2023, configures itself at first boot. The production bastion is replaced at the release apply. The AWS EC2 trust node keeps its key pair.
- **Hub API paths** (#2457, #2458, #2468). The four former step workflows take their resource's path, with no aliases: `POST /step/model/{id}` is now `GET /model/{id}`, `POST /step/cohort` is `POST /cohort`, `POST /step/users` is `POST /users`, and `POST /step/project/{id}/approve` is `POST /projects/{id}/approve`. The half-step routes `POST /cohort/save` and `POST /cohort/submit` are gone, and so is `GET /fl/{net_name}/status` (`GET /fl/status` returns the same fields for every net). Trusts call none of them. A script that called the old paths needs the new ones, and a browser tab left open across the hub's deploy needs a reload.
- **After the hub's release apply, `make deploy-centralhub TAG=` refuses v0.17.1 and older** (#2417). Those images are amd64 only and the hub's tasks now run on ARM64. `make rollback-centralhub` still works: the previous task definition carries its own architecture.
- **Email addresses in UI forms follow the browser's rule** (#2447). An address with non-ASCII characters (`josé@…`) or a quoted local part is refused in the sign-in, access-request and user forms.
- **Hub deployers: `window.js` needs `CENTRAL_HUB_API_URL`** (#2437, #2426). `generate-window-js.sh` stops when it is unset, where it used to fall back to `http://localhost:8080/api`; every in-repo caller already sets it. `window.AWS_REGION` is gone: the UI reads the region from the user pool id.
- **Flower: the hub and its sites on the same release** (#2371). Run no Flower job while the hub and a participating site are on different releases (*Site upgrade*). A custom strategy built on `FlipFedAvg` must call `super()` in any `configure_train` or `aggregate_train` it overrides, or every run ends in ERROR. The shipped Flower tutorials import `flip.flower.model_state`, which a v0.17 site lacks. A Flower app written for v0.17 keeps working on a v0.18 site if its only integer buffers are BatchNorm's counters; any other persistent integer buffer needs `flip.flower.model_state.exchange_arrays` / `load_exchange_arrays`.
- **Model-file uploads** (#2330, #2398). A TorchScript file, or a checkpoint that holds NumPy objects or whole modules, is refused at upload. Upload a `state_dict` of tensors.
- **A training run stops when most studies cannot be fetched** (#2352). Before, it trained on whatever was left. A study the trust answers 404 for is skipped; any other fetch error stops the run.
- **XNAT 1.10.3 refuses writes from a browser on another site** (#2405), with 403. FLIP's own calls to XNAT are not affected.
- **A kit that pins a data version other than the release's cannot seed** (#2330). With `TRUST_DATA_VERSION` set to another version, the seed stops and names it.
- **Compose trusts' deployed names** (#2370). A deployed Compose trust runs as the projects `flip-trust` and `flip-xnat` on the network `flip-trust-network` (prefixed by `FLIP_INSTANCE` when set). A script that named the swarm stack or the overlay network needs the new names.
- **Developers: the Cognito integration tests need `cognito-idp:AdminInitiateAuth`** (#2426), and the flip-ui `VITE_LOCAL` mock mode is removed (#2436).
- **Developers: debug mode is removed** (#2364). `make debug`, `debug-off`, `debug-all`, `debug-off-all`, the trust `debug-<svc>` targets and the debugpy ports are gone; delete any `DEBUG=true` from your env file. `make test`, `lint` and `mypy` run from the service's venv on the host, so run `uv sync` in the service directory first. A branch cut before #2364 fails local lint until it merges develop; CI is not affected.

## :arrows_counterclockwise: Site upgrade

<!-- The prompt to trust operators (FLIP#1204). Sites upgrade on their own schedule and to the
     release their hub runs; this section is how they learn what this release asks of them. -->

- **Required:** yes. XNAT 1.10.3 is a security release, and {{TAG}} carries the trust-side fixes above. A site on v0.16 or older also follows the [v0.17.0 Site upgrade](https://github.com/londonaicentre/FLIP/releases/tag/v0.17.0) section; one upgrade to {{TAG}} does both.
- **Order, NVFLARE:** the hub first, then each site when its operator chooses. An `inference` job needs the sites it runs at on {{TAG}}.
- **Order, Flower:** run no Flower job while the hub and a participating site are on different releases. Upgrade the hub and its Flower sites in one Deployment-Mode window, or keep the Flower nets quiesced from the first upgrade, hub or site, until the hub and every participating trust are on {{TAG}}. Neither order is safe on its own: a v0.17 site cannot load the shipped v0.18 apps, and a v0.18 site refuses a v0.17 hub's integer counters with DP on, which a v0.17 hub then uploads as an untrained `RESULTS_UPLOADED` model.
- **Refreshed kit needed:** no.
- **Before the upgrade, Compose trusts:**
  - A site whose firewall passes container traffic only from named address ranges sets `TRUST_NETWORK_SUBNET` in the kit, and opens that range, first. It can instead have the host's Docker allocate new networks from an allowed range (`default-address-pools` in `daemon.json`).
  - A host near Docker's address-pool limit needs room for two networks: the trust's bridge and its log stack's own network (#2401).
- **Sites with sample data** (#2330): seeding now fetches the release's checksum manifest from `raw.githubusercontent.com`, which the Kubernetes seed hook already reaches. A sample-data download cached before this release is fetched once more (about 1–4 GB per project), because its marker holds no checksum. The data version does not move in this release.
- **Kubernetes trusts whose Secret is kept outside the release** (automatic upgrades, or `secrets.existingName`): the FL client now reads `trust-fl-client-key` from that Secret. Before the upgrade, run `make -C trust/deploy/helm apply-trust-secret KIT=<CODE> HUB=<env>` from a checkout at {{TAG}}. Without it, the upgrade stops at a pre-upgrade check before anything changes, and an automatic upgrade reports the failure on My Trust. A chart that renders its own Secret, and Compose, EC2 and on-prem trusts, derive the key themselves. Snowflake: run `make -C trust/deploy/snowflake sync-kit` from the release checkout before deploying the new specs.
- **The trust's clock** (#2470): a Flower hub refuses a trust whose clock runs more than 5 seconds ahead of the hub's, and the trust only logs that its SuperNode stopped. The node check has a new `clock matches hub` row; keep the host's clock synchronised (`timedatectl`). NVFLARE is not affected.
- **A Kubernetes trust with NVFLARE job pods that switches to Flower** (#2469) sets `flClient.nvflare.jobPods.enabled: false`, `flClient.gpu.enabled: true` and `flClient.gpu.count: 1` in its platform values first. The preflight now shows Helm's own error when the chart does not render.
- **After the hub's release apply** (#2417): the apply restarts the hub's FL server. NVFLARE clients on v0.17.0 or later reconnect by themselves; a site on an older release restarts its FL client.
- **A kit or values file that pins XNAT** (`XNAT_TAG`, or Helm's `xnat.image.pin`) stays on its older XNAT. Remove the pin to take 1.10.3.
- **A Kubernetes trust whose kit still holds `XNAT_ADMIN_PASSWORD=admin`** moves to its own by putting a new value in the kit, generating the secrets file again and deploying; the same for `XNAT_SERVICE_PASSWORD=flip` (*docs → Deploy on an existing Kubernetes cluster*). A Compose kit needs nothing: the readiness checklist already refused that value on a deployed kit.
- **What the first upgrade changes on a Compose node** (#2370): it stops the trust and XNAT, moves XNAT from its swarm stack to a Compose project and the trust network from an overlay to a bridge, and starts them again. Data stays where it is; the Loki and Grafana volumes are copied and the old ones kept. If the move stops after XNAT is down, rerun the same upgrade with `XNAT_PREPARED=1`. On a host that ran more than one stack, Loki keeps what it collected before the upgrade for up to 30 days; `trust/observability/README.md` says how to drop it. Kubernetes and Snowflake trusts are not affected.
- **Operator command**, on the trust host, from your FLIP checkout:
  ```bash
  git fetch --tags origin && git checkout {{TAG}}
  make upgrade-onprem-trust KIT=<CODE>
  ```
  Kubernetes: `make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG={{TAG}}` (or let automatic upgrades move it), then `make -C trust/deploy/helm selftest HUB_CHECK=1`. EC2 node: `make -C trust/deploy/terraform/aws/ec2 upgrade KIT=<CODE> HUB=<env> TAG={{TAG}}`. All from a checkout at {{TAG}}; each ends with the node check.
- **Hub operators:** rename `ALB_SUBDOMAIN` to `HUB_DOMAIN` in `.env.prod` before your next local Terraform goal. The release apply replaces the bastion and moves every hub task onto ARM64, the FL server included, so it holds at *Wait for FL quiescence*. Turn on Deployment Mode, wait for `GET /fl/quiesce` to show no BUSY net, then approve `fl-quiesce-prod`. The same apply moves the hub database to `db.t4g.micro` on gp3 (#2461): it restarts for a few minutes, and flip-api's requests fail until it is back. Its first lifecycle run deletes the non-current object versions older than 30 days in the app-bundle, demo, UI and AI Centre buckets, which cannot be undone; the FL results bucket keeps every version. The Cognito app client loses the sign-in flows the UI never used (#2426); users sign in as before.

## :seedling: New Features

- The `inference` job type (FLARE), its `fl-apps` template and the TotalSegmentator tutorial (#1946).
- More than one PACS per trust XNAT (#2344).
- Grafana node overview and activity views for the trust operator (#2413).
- A Compose trust behind a TLS-inspecting proxy takes the site's CA bundle from the kit (#2318).
- The node check flags an NVIDIA driver/library mismatch before it takes down the FL client (#2310), and a trust clock more than 5 seconds ahead of the hub's, which a Flower hub refuses (#2470).
- Hub images for amd64 and arm64, and the hub's tasks and database on Graviton (#2416, #2417, #2461).
- Per-site studies fetched, studies skipped and training samples on the model page; `MIN_FETCHED_FRACTION` (#2352).
- A cohort query with no `person_id` or `accession_id` column says so (#2351).
- Smaller API images: the hub, trust and FL API images ship without their dev dependencies (#2364).
- `make help` for researchers in `fl-tutorials`, for the trust and hub deploy verbs and in every service Makefile; long recipes moved into scripts (#2325, #2327, #2331, #2332, #2333, #2336).
- XNAT shows the FLIP logo with black lettering (#2349).
- The release notes' Acknowledgements name the release's PR authors (#2308).

## :bug: Bug Fixes

- A Flower update refused under DP reaches the hub as an error, and a run that trained nothing ends in ERROR (#2371).
- A cohort query shows a trust that failed as failed, and the charts wait for running trusts (#2350, #2366).
- TotalSegmentator inference stops on a fetch error and predicts each study once (#2366).
- Switching a trust's default PACS no longer fails on a shared or moved label, or leaves XNAT without a default PACS (#2369).
- XNAT archives DICOM files under names made from hashes only (#2393); the user listing tolerates an unreadable XNAT profile, and the job credential directory is opened without following links (#2409, #2410).
- Model-file scan by allowlist load (#2398); reading a model checks access first (#2338); imaging emails go only to listed members (#2400).
- Sign-out says so when Cognito could not end the session, and "Back to log in" during MFA revokes it (#2437); the hub's CSP takes the Cognito origins from the deployed region (#2445); a malformed project or model id in a URL shows the 404 page (#2439).
- Connection Status: a trust left out of a Flower run no longer shows Degraded, the FL nets card drops its platform-wide Healthy/Unhealthy headline, and the trust table's columns are spread evenly (#2468, #2465).
- Helm: the self-test and the other verbs run without a kit find an auto-upgrade trust's release (#2476).
- `make destroy` takes the production hub database's final snapshot (#2373).
- The Flower spleen, prostate and x-ray tutorials give each patient its train, validation or test split from the cohort before anything is fetched, so a study skipped in one round no longer moves a test case into training (#2227). Splits are now by patient, so metrics are not comparable case for case with earlier runs.
- The sign-in form no longer checks password strength (#2256).
- The arkplus lock gets the dependency cooldown, Trust_1 host ports are development-only, and Helm FL pods no longer get the hub's results bucket (#2377); the Compose trust layout: dry runs stop nothing, one name per network (#2379).
- Test and CI fixes: trust/xnat tests no longer read local kit files (#2361), the trust data-tools CI reads its keys reliably (#2391), staging catch-up pins only images a develop push run built (#2412), a develop apply restores staging after the nightly stop (#2452), and `make -C deploy/aws test` runs the hub deploy tests (#2463).
- flip-ui tidy-up for developers: Amplify's auth packages in place of the `aws-amplify` umbrella (#2426), yup 1.x (#2447), unused dependencies and config removed (#2436, #2440), the import guards fixed (#2430, #2450), behaviour tests in place of duplicate specs and empty snapshots (#2433), and comments that state the rule (#2431, #2453, #2455).
- Shipped in v0.17.1 and listed below again: the Helm 4 replicas conflict and the self-test's DX false failure (#2314), and Helm host aliases for a VPN trust (#2311).

## :book: Documentation

- The December drift audit (#2363) and the weekly sweep (#2342); a Kubernetes trust's XNAT console through a port-forward (#2346); a VPN trust sends both API polling and FL through the tunnel (#2389); the retired load balancer gone from docs and messages, what the networking account's edge must provide for a hub, and the production FL listener on 443 in the diagrams (#2380, #2382, #2385).

## :white_check_mark: Release checks

<!-- The gates that cannot run in CI: no GitHub-hosted runner has a GPU, and both the suite and the smoke test need real hardware and a full stack. Written by `make release-record` from `make release-gates` results — see *Pre-release checklist* in docs/developer/releasing.md. -->

Tutorial suite, on a GPU host:

- [x] FLARE — `make -C fl-tutorials run-all-tutorials`
- [x] Flower — `make -C fl-tutorials run-all-tutorials FL_BACKEND=flower`
- [x] Host and date recorded: NVIDIA GeForce RTX 5090 workstation, 10 December 2026

FLARE: all 12 tutorials passed in 8 min 37 s — xray_classification 53 s, 3d_spleen_segmentation_evaluation 38 s, arkplus_fine_tuning 2 min 0 s, arkplus_baseline_classification_evaluation 35 s, arkplus_multimodel_classification_evaluation 58 s, brain_mri_ldm_stage1_autoencoder 1 min 24 s, brain_mri_ldm_stage2_diffusion 53 s, totalsegmentator_inference 2 min 18 s, xray_diffusion 4 min 4 s, biomarker_causal_discovery 30 s, 3d_spleen_segmentation 2 min 5 s, ehr_risk_prediction 34 s.
Flower: all 6 tutorials passed in 3 min 24 s — xray_classification 34 s, 3d_spleen_segmentation_evaluation 27 s, 3d_prostate_segmentation 45 s, 3d_spleen_segmentation 49 s, biomarker_causal_discovery 21 s, ehr_risk_prediction 27 s.

Full-platform smoke test, against a running deployment:

- [x] FLARE — `make e2e_smoke`
- [x] Flower — `make e2e_smoke FL_BACKEND=flower`

Run at `d4a77d42f` on an isolated instance (`rel0180`) built from that commit — every repo-built image at `:rel0180`, checked by `make release-verify` — started from empty state: FLARE reached RESULTS_UPLOADED in 8 min 35 s; Flower reached RESULTS_UPLOADED in 5 min 39 s.

At the same commit: `make unit_test` passed, `make integration_test` passed.

Environment: Docker 29.9.3, Compose 5.7.1, NVIDIA driver 580.196.07, uv 0.13.10, Python 3.12.3; the instance's trusts ran as the operator (`FLIP_UID`).
Tutorial data (fingerprint of each dataset's file names and sizes): ad_biomarkers present, arkplus `626254234e21`, brain_mri `0aa26210ea11`, prostate `d6e0e32b5d19`, spleen `0fc48aebe174`, synthea `ba73edd197c2`, totalsegmentator `94a2d3194544`, weights `9f7039321ac1`, xrays_mini_300 `063512017121`.

## :file_folder: PRs merged in this release

<!-- auto-populated by the release workflow -->

## :star: Acknowledgements

A big thank you to the following contributors for their work on this release:

<!-- auto-populated by the release workflow -->
