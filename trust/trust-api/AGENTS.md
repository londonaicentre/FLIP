# AGENTS.md — trust-api (Trust Gateway)

## Service Overview

FastAPI gateway running on each trust. Polls the Central Hub for tasks (cohort queries, imaging requests), dispatches to imaging-api or data-access-api, encrypts results with AES_KEY_BASE64, posts back to hub. FL training is orchestrated hub-side by fl-server / fl-api — trust-api does not poll for or handle FL tasks; the trust-side FL participant is fl-client.

## Key Patterns

- Outbound-only communication: trust-api initiates all connections to the Central Hub via `CENTRAL_HUB_API_URL`
- Polling loop checks hub for pending tasks at regular intervals
- Encrypts payloads with `AES_KEY_BASE64` before sending to hub
- Communicates with sibling services (imaging-api, data-access-api) on the trust Docker network
- An upstream error is its status code plus one fixed detail (`UPSTREAM_ERROR_DETAIL` in `utils/http.py::make_request`): the body is neither forwarded to the hub nor logged, because a sibling's error detail can quote its database. The hub tells failures apart by the status code (FLIP#1022); do not start relaying or logging response bodies again. One exception, opt-in per call (`relay_refusals`): a response data-access-api marked with the `X-FLIP-Refusal: invalid_query` header is its validator refusing the query for its shape, and `handle_cohort_query` relays that detail to the hub as `error: invalid_query` + `error_detail`. Recognise it by the header, never by matching the body

## Commands

```bash
make test        # ruff + mypy + pytest (unit only; integration runs via make integration_test)
make unit_test   # Unit tests only (alias for local_test)
make up/down     # Docker compose start/stop
```
