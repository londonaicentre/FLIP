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

# trust-api

[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/downloads/)
[![FLIP Trust API CI](https://github.com/londonaicentre/FLIP/actions/workflows/test_trust_trust_api.yml/badge.svg)](https://github.com/londonaicentre/FLIP/actions/workflows/test_trust_trust_api.yml)
[![trust-api](https://ghcr-badge.egpl.dev/londonaicentre/trust-api/latest_tag?trim=major&label=trust-api)](https://github.com/londonaicentre/FLIP/pkgs/container/trust-api)
[![Coverage](https://codecov.io/gh/londonaicentre/FLIP/branch/main/graph/badge.svg?flag=trust-api)](https://codecov.io/gh/londonaicentre/FLIP)

The **trust-api** is the gateway service deployed at each participating healthcare Trust site. It polls the FLIP
Central Hub for tasks and coordinates local operations — cohort queries, model training, and imaging project
management — without exposing patient data externally.

## Role in the FLIP Platform

The trust-api acts as the local orchestrator at each Trust:

1. **Cohort queries** — polls for and executes OMOP SQL queries from the Central Hub, delegates to [data-access-api](../data-access-api/), and returns aggregated statistics
2. **Imaging projects** — creates projects in XNAT via [imaging-api](../imaging-api/) when a FLIP project is approved
3. **Service health** — a background collector probes the trust stack every `HEALTH_COLLECT_INTERVAL_SECONDS` and attaches the snapshot to the heartbeat. The hub shows it in the per-container drawer of the Connection Status page. What is probed:
   - imaging-api and data-access-api: their `/health` endpoints
   - XNAT: its anonymous `buildInfo` endpoint
   - PACS connector: indirectly, through imaging-api's `ping_pacs` DIMSE echo
   - OMOP database: a raw TCP connect

   Each PACS echo opens an association to the hospital PACS, so it runs at most every five minutes. The cycles in between report its last result, so a PACS outage can show up to five minutes late.
4. **Audit** — logs all operations locally for governance purposes

## Deployment

The trust-api is deployed as part of the Trust-side stack. In the local test environment it starts as part of:

```bash
make up-trusts   # trust services for both mock Trusts
```

or the full stack:

```bash
make up
```

API documentation (Swagger UI) is served on `TRUST_API_PORT` (default `8020`), set in this trust's
kit file `trust/.env.<CODE>.<env>`. The dev templates are `trust/.env.GSTT.development.example` and
`trust/.env.KCH.development.example`.

```text
http://localhost:<TRUST_API_PORT>/docs
```

## Configuration

Key environment variables. Per-trust values (ports, keys, expected trust id) live in this
trust's kit file (`trust/.env.<CODE>.<env>`); hub-shared values (`AES_KEY_BASE64`,
`CENTRAL_HUB_API_URL`) are synced into the kit's Hub-shared block by
`make register-trust KIT=<CODE>` (live in prod, inherited from the hub `.env.<env>` in dev):

| Variable | Description |
| --- | --- |
| `EXPECTED_TRUST_ID` | Optional self-check. If set, trust-api aborts at startup when the hub-resolved trust id does not match this value. Empty, or still the kit's `<…>` placeholder, leaves the check off |
| `DATA_ACCESS_API_URL` | Internal URL of the data-access-api |
| `IMAGING_API_URL` | Internal URL of the imaging-api |
| `CENTRAL_HUB_API_URL` | URL of the Central Hub API (for task polling) |
| `TRUST_API_KEY` | Per-trust API key for authenticating with the Central Hub. Written into the kit file by `make register-trust KIT=<CODE>` |
| `AES_KEY_BASE64` | Base64-encoded AES-256 key shared with the hub; task payloads arrive as AES-256-GCM envelopes. Must be byte-identical to the hub's key: a mismatch fails closed, reporting every task as `Invalid payload: failed authentication` |
| `POLL_INTERVAL_SECONDS` | Polling frequency in seconds (default: 5) |
| `COHORT_QUERY_TIMEOUT_SECONDS` | Timeout on trust-api's one cohort-query request, `POST /cohort` to data-access-api (default: 300). A cohort re-runs against OMOP at every later stage too, but those are other services' calls (imaging-api → `/cohort/accession-ids`, fl-client → `/cohort/dataframe`) and this setting does not reach them |
| `HEALTH_COLLECT_INTERVAL_SECONDS` | How often the health collector probes the trust services (default: 30) |
| `HEALTH_PROBE_DEGRADED_MS` | A successful probe slower than this reports `degraded` (default: 1000) |
| `XNAT_URL` | Internal URL of XNAT for the health probe (default `http://xnat-web:8080`) |
| `OMOP_DB_HOST` / `OMOP_DB_PORT` | OMOP PostgreSQL address for the TCP health probe (defaults `omop-db` / 5432) |
| `TRUST_INTERNAL_SERVICE_KEY_HEADER` | Header name for trust-internal service auth (default `X-Trust-Internal-Service-Key`) |
| `TRUST_INTERNAL_SERVICE_KEY` | Per-trust plaintext key. Forwarded outbound on every call to imaging-api and data-access-api so those services can authenticate the caller. Minted into the kit file by `make register-trust KIT=<CODE>` |
| `FL_ENROLMENT` | `true` makes trust-api enrol the FL client with the hub (default `false`: the credential comes from the kit and none of the `FL_ENROLMENT_*` settings is read). See [FL enrolment](#fl-enrolment) |
| `FL_BACKEND` | `nvflare` (default) or `flower`: which credential is enrolled |
| `FL_ENROLMENT_STORE` | Where the credential is written: `dir` (default; Compose, Snowflake) or `k8s-secret` (Helm) |
| `FL_ENROLMENT_DIR` | The `dir` store's directory, shared with the fl-client (default `/fl-enrolment`) |
| `FL_ENROLMENT_SECRET_NAME` | The `k8s-secret` store's Secret, in trust-api's own namespace |

`XNAT_URL`, `OMOP_DB_HOST`/`OMOP_DB_PORT`, `DATA_ACCESS_API_URL`, `IMAGING_API_URL` and
`TRUST_INTERNAL_SERVICE_KEY_HEADER` are internal-topology constants fixed by the compose network.
Override them through the environment only for a non-standard deployment.

- They default in `trust_api/config.py` and are deliberately **not** injected into trust-api's own
  compose `environment:` block. If they were, an empty `${VAR}` from a kit that omits the line would
  override the code default.
- `XNAT_URL` and `OMOP_DB_HOST` appear in no kit file.
- `DATA_ACCESS_API_URL`, `IMAGING_API_URL` and `TRUST_INTERNAL_SERVICE_KEY_HEADER` *are* in every kit
  file (`trust/.env.example`, the GSTT/KCH examples) and in the fl-client's compose block. The
  fl-client reads them from env, and its own code defaults are `localhost` URLs, not the
  trust-network names. The Helm chart also injects them into trust-api itself
  (`trust/deploy/helm/templates/trust-api.yaml`).
- The kit's own `OMOP_DB_PORT` is a different variable: it is the *host*-published port of the
  omop-db container. trust-api probes the container port over the trust network.

## Authentication

trust-api authenticates **outbound** in two directions:

- **To the Central Hub**: every request carries `TRUST_API_KEY` in the header named by `TRUST_API_KEY_HEADER`. The hub validates against the `api_key_hash` column on the trust's row in the `trust` table.
- **To sibling trust services** (imaging-api, data-access-api): every request carries `TRUST_INTERNAL_SERVICE_KEY` in the configured header. Receivers compare with `hmac.compare_digest` against their own copy of the same per-trust key. See the [public security model](../../docs/source/security.rst#trust-internal-service-authentication) for the threat model.

trust-api only polls the [flip-api](../../flip-api/) (Central Hub) outbound. It accepts no inbound requests from the hub or any external caller and exposes no external user interface, so it does not validate an inbound trust-internal header.

## FL enrolment

With `FL_ENROLMENT=true` the FL client's private key is made on the trust and never leaves it (FLIP#1851).
Once a minute the poll loop (`trust_api/services/fl_enrolment.py`):

1. makes the key pair when the store has none: for Flower an ECDSA P-384 SuperNode key, for NVFLARE an
   RSA-2048 key and a CSR;
2. sends the public half to the hub (`POST /trust/fl-enrolment`) and logs
   `FL enrolment requested, fingerprint SHA256:...`. The operator reads that fingerprint (also on
   `/health`, under `fl_enrolment`) to the hub admin, who approves the request by it;
3. reads the request (`GET /trust/fl-enrolment`) until it is decided. `APPROVED`: the NVFLARE certificate
   and root certificate of each net are written. `REJECTED`: nothing more is asked until the key changes
   (delete the private key from the store to enrol again with a new one);
4. NVFLARE only: from 30 days before the certificate expires, at most once a day, stages a new key and
   CSR, proves the request with a signature by the current key, and swaps key and certificates in together
   once the hub says no FL job involving this trust is running.

A root certificate already in the store (the kit's, placed by the deploy tooling, or the one written at the
first approval) is pinned: a hub reply naming a different root is refused and logged, and no certificate is
written. With no root in the store the hub's is written and a warning says so
(`FL root certificate for net-N taken from the hub: no root was pinned from the kit`). Net names in a reply
must be `net-<N>`, and the stores write only the file names listed below; anything else is refused.

Files in the store (`net-N/...` is spelt `net-N__...` in the Kubernetes Secret):

| Backend | Files |
| --- | --- |
| Flower | `supernode_key`, `supernode_key.pub` |
| NVFLARE | `client.key`, `client.csr`, per net `net-N/client.crt` and `net-N/rootCA.pem`; during a renewal `client.key.next`, `client.csr.next` |
| both | `state.json`: `{"fingerprint", "status", "expires_at"}` |

The `dir` store writes each file whole to a temporary file (`.tmp-*`) beside it and renames it, a
certificate last, so the fl-client never pairs a new certificate with an old key. File modes are `0600`
(NVFLARE) or `0640` (Flower, whose client reads the key through the directory's group); a volume that
cannot set modes is written all the same. The `k8s-secret` store sends each change as one merge patch
with trust-api's ServiceAccount token, and needs `get` and `patch` on that one Secret.

## Scaling Assumptions

The trust-api task poller is designed to run as a **single replica per trust**. The central hub's
task-claim endpoint does not use row-level database locking, so running multiple poller replicas
for the same trust would cause duplicate task execution.

If horizontal scaling is needed, the hub endpoint (`GET /tasks/pending`) must be
updated to use `SELECT ... FOR UPDATE SKIP LOCKED` to ensure each task is claimed by exactly
one replica.

## Testing

Tests are split into `tests/` (unit-level, no real backing services — `tests/routers/`, `tests/services/`, etc.) and `tests/integration/` (real OMOP database via the shared `trust/deploy/compose/compose.test.yml` stack). See [Where does my test go?](../../CONTRIBUTING.md#where-does-my-test-go) in `CONTRIBUTING.md` for the placement rule, and [`trust/README.md`](../README.md#integration-tests-cohort-query-end-to-end) for how the cohort-query end-to-end suite is wired.

```bash
make local_test         # ruff + mypy + unit suite (no Docker required)
make integration_test   # ruff + mypy + cohort-query end-to-end suite (Docker required)
```

## Further Reading

- [Full FLIP Documentation](https://londonaicentreflip.readthedocs.io/en/latest/)
- [Trust deployment overview](../README.md)
- [Contributing & Development Guide](../../CONTRIBUTING.md)
