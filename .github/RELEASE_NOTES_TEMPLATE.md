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

A patch release for Kubernetes trusts. It changes the trust Helm chart and the node self-test only; the hub and the FL images are those of v0.17.0, rebuilt.

- **A trust on a site-to-site VPN sends all its hub traffic through the tunnel** (#2216, #2311). New chart value `trustApi.hostAliases` pins the hub's name to an address the tunnel reaches, for trust-api and the upgrade agent, beside `flClient.hostAliases` for FL. Empty by default, so nothing changes for a trust that does not set it.
- **The XNAT database upgrade no longer stops on Helm 4** (#2312, #2314). Moving a trust from v0.15 or older to v0.17.0 with Helm 4 could fail after the database dump with `conflict with "Python-urllib" … .spec.replicas`, leaving XNAT down. The dump hook now gives the replicas field back to Helm.

## :arrows_counterclockwise: Site upgrade

<!-- The prompt to trust operators (FLIP#1204). Sites upgrade on their own schedule and to the
     release their hub runs; this section is how they learn what this release asks of them. -->

- **Required:** no, for a site already on v0.17.0. A site on v0.16 or older upgrades straight to {{TAG}}, following the [v0.17.0 Site upgrade](https://github.com/londonaicentre/FLIP/releases/tag/v0.17.0) section; it applies unchanged. A Kubernetes trust still on v0.15 or older (xnat-db on PostgreSQL 12) should skip v0.17.0 and take {{TAG}}.
- **Refreshed kit needed:** no.
- **A Kubernetes trust that already hit the conflict on v0.17.0:** {{TAG}} does not remove the `Python-urllib` entry v0.17.0 left. Remove it once, as *docs → Troubleshooting → Kubernetes trust node → Upgrade refused: conflict on xnat-web's replicas* says, then upgrade.
- **A trust on a site-to-site VPN** (optional): set `trustApi.hostAliases` in its values to the hub's name and the tunnel-side address, beside `flClient.hostAliases`. On this route the trust's API calls do not pass the hub's CloudFront and WAF.
- **Operator command**, Kubernetes, from a checkout at {{TAG}}: `make -C trust/deploy/helm upgrade-trust-k8s KIT=<CODE> HUB=<env> TAG={{TAG}}`. Compose, EC2 and on-prem sites gain only the self-test fix below.
- **Hub operators:** nothing to do; no hub code or infrastructure changes.

## :bug: Bug Fixes

- The xnat-db dump hook writes as its own field manager and removes its claim on xnat-web's replicas on every run, so Helm 4 applies the chart after it (#2314).
- The node self-test converts a series of a type XNAT registers by default (CR, CT, MR, PT), and skips the conversion row on a trust whose PACS holds only DX, instead of failing it (#2313, #2314).

## :white_check_mark: Release checks

<!-- The gates that cannot run in CI: no GitHub-hosted runner has a GPU, and both the suite and the smoke test need real hardware and a full stack. Written by `make release-record` from `make release-gates` results — see *Pre-release checklist* in docs/developer/releasing.md. -->

A hotfix from `main` at v0.17.0 with two cherry-picks (#2314, #2311). Checks that exercise the fix, run on the hotfix branch on 5 December 2026:

- [x] Chart suite — `pytest tests/ --ignore=tests/templates`: 909 passed, 2 skipped
- [x] Chart render suite — `pytest tests/templates`: 264 passed
- [x] `helm lint trust/deploy/helm` clean (Helm 4.2.4)
- [x] Node-check suites — `test_check_node.py`, `test_selftest_node.py`, `test_trust_checks.py`: all passed

Not rerun: the tutorial suite and the full-platform smoke. No hub, FL or training code differs from v0.17.0, whose checks are in [its notes](https://github.com/londonaicentre/FLIP/releases/tag/v0.17.0).

## :file_folder: PRs merged in this release

<!-- auto-populated by the release workflow -->

## :star: Acknowledgements

A big thank you to the following contributors for their work on this release:

<!-- auto-populated by the release workflow -->
