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

A patch release for Kubernetes trusts, with two fixes. It changes the trust Helm chart and the scripts that set up XNAT's converters. Hub, trust API and FL code is that of v0.19.0, rebuilt.

- **Kubernetes trusts running inference jobs should upgrade: their masks were lost** (#2642). On a trust whose NVFLARE jobs run in their own pods (`flClient.nvflare.jobPods.enabled`) with `jobPods.images: project`, the default, no job could save a mask or any other file to XNAT. `flip.add_mask` and `flip.add_resource` failed with `Permission denied`, and the job still showed **Completed**, with `masks_saved` 0.
- **Masks convert between NIfTI and DICOM-SEG on Kubernetes, as on Compose** (#2638). The chart can now register XNAT's two mask converters: `export_mask` makes the NIfTI that FL training reads from a mask saved in the OHIF viewer, and `nifti_to_seg` makes a DICOM-SEG the viewer draws from a mask an FL job saved.

## :arrows_counterclockwise: Site upgrade

<!-- The prompt to trust operators (FLIP#1204). Sites upgrade on their own schedule and to the
     release their hub runs; this section is how they learn what this release asks of them. -->

- **Required:** yes, for a Kubernetes trust that runs inference jobs, or any job that saves files to XNAT, in NVFLARE job pods with `jobPods.images: project`. Optional for other Kubernetes trusts. **Compose trusts are not affected** (on-premises, EC2, Azure VM) and gain nothing from {{TAG}}.
- **Masks already lost are not recovered.** They never reached XNAT. After the upgrade, run those jobs again.
- **From v0.18 or older:** upgrade straight to {{TAG}}, following the [v0.19.0 Site upgrade](https://github.com/londonaicentre/FLIP/releases/tag/v0.19.0) section, which applies unchanged.
- **Order:** the hub first, then each site when its operator chooses. NVIDIA FLARE and Flower do not move.
- **Refreshed kit needed:** no.
- **The upgrade restarts the fl-client.** Run it when the trust has no job running.
- **A trust with `monailabel.enabled: true`** registers `export_mask` at this upgrade, with nothing to set. Masks saved in the viewer from then on get their NIfTI.
- **A trust that pins `xnat.image.pin`** (`XNAT_TAG` in the kit) to an older release, and has MONAI Label or `xnat.niftiToSeg.enabled` on, must move the pin to {{TAG}} or remove it before the upgrade. The converter scripts come from the pinned image, and the older ones stop the `xnat-init` Job on Kubernetes.
- **To see FL job masks in the OHIF viewer (optional, off by default):** put this in the site's own values file and pass the file to the upgrade, and to every later `make` deploy or upgrade, with `VALUES_FILE=<your values file>`. The kit's `NIFTI_TO_SEG` is for Compose only; the chart does not read it.
  ```yaml
  xnat:
    niftiToSeg:
      enabled: true
  ```
  Only masks saved after it is on are converted.
- **Operator command**, Kubernetes, from your FLIP checkout:
  ```bash
  git fetch --tags origin && git checkout {{TAG}}
  make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG={{TAG}}
  ```
  Or let automatic upgrades move it. Then `make -C trust/deploy/helm selftest HUB_CHECK=1`.
- **Hub operators:** no hub code or infrastructure changes. The release apply still moves the hub's images to {{TAG}}, which restarts the FL server, so it can hold at *Wait for FL quiescence*: approve `fl-quiesce-prod` as for any release.

## :seedling: New Features

- Helm chart: `xnat.niftiToSeg.enabled` registers `nifti_to_seg` (off by default), and `monailabel.enabled` now also registers `export_mask` (#2638). Their pods count against `xnat.containerService.maxConcurrentJobs` and, unlike on Compose, have no memory limit. Turning either value off later leaves its command and subscription in XNAT, to be deleted there.

## :bug: Bug Fixes

- NVFLARE job pods can write to `<IMAGES_DIR>/<NET_ID>/upload` with a project's images mounted, so `flip.add_mask` and `flip.add_resource` reach XNAT (#2642). The scratch volume is mounted at the net's folder rather than at `IMAGES_DIR`, so a job can no longer write directly in `IMAGES_DIR`; `upload` stays the place to write files.

## :white_check_mark: Release checks

<!-- The gates that cannot run in CI: no GitHub-hosted runner has a GPU, and both the suite and the smoke test need real hardware and a full stack. Written by `make release-record` from `make release-gates` results — see *Pre-release checklist* in docs/developer/releasing.md. -->

A hotfix from `main` at v0.19.0 with the commits of two PRs (#2642, #2638). Checks that exercise the fixes, run on the hotfix branch on 17 December 2026:

- [x] Chart suite — `pytest tests/ --ignore=tests/templates`: 1021 passed, 2 skipped
- [x] Chart render suite — `pytest tests/templates`: 357 passed
- [x] `make -C trust/deploy/helm lint template`: 1 chart linted, 0 failed (Helm 4.2.4)
- [x] XNAT suite — `make -C trust/xnat/tests test`: 695 passed, 27 skipped (the skipped tests need Docker)
- [x] Script, kit and workflow suites (`scripts/tests`, `trust/deploy/scripts/tests`, `tests`, `.github/tests`): all 62 files passed
- [x] Both fixes together on a Kubernetes staging trust upgraded from v0.19.0 to `v0.19.1-rc.1`: `e2e_smoke_totalsegmentator_inference` on NVIDIA FLARE, the tutorial app unchanged, on a GPU. 21 of 21 public CTs segmented, `masks_saved` 21, and all 21 masks became DICOM-SEG in XNAT

Each fix was also tried alone, from its own PR's branch, on a throwaway kind cluster, not a full FLIP stack: what ran is in #2642 and #2638.

Not rerun: the tutorial suite and the full-platform smoke. No hub, trust API, FL or training code differs from v0.19.0, whose checks are in [its notes](https://github.com/londonaicentre/FLIP/releases/tag/v0.19.0).

## :file_folder: PRs merged in this release

<!-- auto-populated by the release workflow -->

## :star: Acknowledgements

A big thank you to the following contributors for their work on this release:

<!-- auto-populated by the release workflow -->
