# AGENTS.md — trust-api (Trust Gateway)

## Service Overview

FastAPI gateway running on each trust. Polls the Central Hub for tasks (cohort queries, imaging requests), dispatches to imaging-api or data-access-api, encrypts results with AES_KEY_BASE64, posts back to hub. FL training is orchestrated hub-side by fl-server / fl-api — trust-api does not poll for or handle FL tasks; the trust-side FL participant is fl-client.

## Key Patterns

- Outbound-only communication: trust-api initiates all connections to the Central Hub via `CENTRAL_HUB_API_URL`
- Polling loop checks hub for pending tasks at regular intervals
- Encrypts payloads with `AES_KEY_BASE64` before sending to hub
- Communicates with sibling services (imaging-api, data-access-api) on the trust Docker network
- FL enrolment (FLIP#1851, `FL_ENROLMENT=true`, off by default): `services/fl_enrolment.py` `tick()` runs from the poll loop once a minute and never raises into it. It makes the FL client's key on the trust, sends the hub only the public half (`POST`/`GET /trust/fl-enrolment`), and writes the result to the store the fl-client reads (`FL_ENROLMENT_STORE=dir` under `FL_ENROLMENT_DIR`, or `k8s-secret` named by `FL_ENROLMENT_SECRET_NAME`). The store is the only state, re-read every tick. Never log or send a private key; keep the `dir` store's order (every file complete before the first rename, `client.crt` last) — the fl-client restarts on a changed certificate. `/health` reports `fl_enrolment: {status, fingerprint, expires_at}`. File list and flow: `README.md` ("FL enrolment")

## Commands

```bash
make test        # ruff + mypy + pytest (unit only; integration runs via make integration_test)
make unit_test   # Unit tests only (alias for local_test)
make up/down     # Docker compose start/stop
```
