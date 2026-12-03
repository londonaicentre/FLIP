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

# FL signer

The only component that can sign with an FL network's root key (FLIP#1851). A trust that enrols makes
its own NVFLARE key and sends the hub a certificate signing request; flip-api passes it here, and
this service returns the certificate. flip-api never holds a root key, and on a deployed hub neither
does this service: the key stays in AWS KMS and the signer can only read its public half and ask for a
signature over a digest.

Image `ghcr.io/londonaicentre/fl-signer`, HTTP on port 8080, user `app` (uid 1000). It writes nothing
to its root filesystem. It has no authentication of its own on the network level: only flip-api may
reach it (the hub's internal network on Compose, a security group on ECS), and the two routes that
take a new name need the approving admin's own token.

## Routes

| Route | Who calls it | Checks |
|-------|--------------|--------|
| `GET /health` | health checks | none |
| `GET /roots` | flip-api, the kit builder | none; replies `{"net-1": "<root PEM>"}` |
| `POST /issue` | flip-api, when a hub admin approves an enrolment | `approver_token`; `role` is `client`; `days` at most 90 |
| `POST /renew` | flip-api, when a trust renews | no token; the current certificate and a signature by its key (below) |
| `POST /issue-hub` | the operator's target that issues the FL server and FL API identities | `approver_token`; `role` is `server` or `project_admin`; `days` at most 365; optional `dns_names` |

`/issue`, `/renew` and `/issue-hub` reply `{"certificate": "<PEM>", "expires_at": "<ISO 8601>"}`.
A refusal is `{"detail": "..."}` with 400 (malformed CSR, certificate or signature; unchanged key),
401 (token), 403 (approver not listed, or none configured; renewal not proved), 404 (unknown net), 422 (a field outside
its limits, or a field the route does not take) or 503 (KMS or the identity provider unreachable).

From a CSR the signer takes the public key and nothing else, after checking the CSR's own signature.
The key must be RSA of 2048 bits or more. The subject comes from the request: `CN=<name>, O=<org>`,
plus `unstructuredName=<role>` for `project_admin`. Every certificate carries SubjectKeyIdentifier,
AuthorityKeyIdentifier, critical `CA:FALSE`, critical key usage `digitalSignature, keyEncipherment`,
extended key usage `clientAuth, serverAuth` and the SAN `DNS:<name>`. Only `/issue-hub` accepts more
SAN names (`dns_names`, up to 8), for a server's public and in-network host names.

### Renewal

`POST /renew {"net", "csr", "current_certificate", "signature"}` gives the holder of a valid client
certificate a new one for 90 days with the same subject and SAN. It is refused unless:

- the current certificate verifies against this net's root and is inside its validity;
- `signature` (base64, RSASSA-PKCS1-v1_5 with SHA-256, by the current private key) verifies over the
  UTF-8 bytes of the CSR PEM exactly as sent;
- the CSR carries a different key;
- the current certificate is a client's: subject of exactly `CN` and `O`, SAN of exactly `DNS:<CN>`.
  A `project_admin` certificate, or a server certificate with extra names, needs an approver again.

Revocation is flip-api's: it stops calling `/renew` for a trust, and the certificate lapses.

### The approver token

`approver_token` is the bearer token of the admin who approved, passed through by flip-api. The signer
verifies it itself, so a compromised flip-api cannot mint certificates without a live admin token.
The rules are flip-api's (`flip_api/auth/token_verifier.py`): RS256, exact issuer, `exp`, `sub`, then

- Cognito (the token has `token_use`): `token_use` is `access` and `client_id` is `SIGNER_OIDC_AUDIENCE`;
- Keycloak: `typ` is `Bearer` and `aud` contains `SIGNER_OIDC_AUDIENCE`.

The signing keys come from the `jwks_uri` in `<issuer>/.well-known/openid-configuration`, fetched once
and refreshed on an unknown key id. The signer does not know FLIP's roles: flip-api decides who is a
hub admin. A valid token alone is not enough, since every signed-in FLIP user holds one: the bearer's
`sub` must also be listed, in `SIGNER_APPROVER_SUBJECTS` for `/issue` and in
`SIGNER_HUB_APPROVER_SUBJECTS` for `/issue-hub`. The lists are independent, so approving trusts does
not allow issuing a server or admin identity. Outside development an empty list refuses its route
with 403 `no approver is configured` and logs a warning at start-up; `/health`, `/roots` and `/renew`
are unaffected. With `ENV=development` an empty list admits any valid token.

## Root certificates

A root certificate is a function of its key: subject `CN=<net>`, serial the first 8 bytes of SHA-256
over the public key's DER SubjectPublicKeyInfo, valid 2026-01-01 to 2046-01-01, `CA:TRUE` with path
length 0, key usage `keyCertSign, cRLSign`, RSA PKCS#1 v1.5 with SHA-256. That signature scheme is
deterministic, so `/roots` recomputes the same bytes every time and nothing is stored.

## Environment

| Variable | Meaning |
|----------|---------|
| `SIGNER_KEY_BACKEND` | `kms` or `file`. Required. |
| `SIGNER_KMS_KEY_IDS` | `kms`: JSON, net to KMS key id or ARN, e.g. `{"net-1": "arn:aws:kms:..."}`. The nets served are its keys. |
| `SIGNER_KEY_DIR` | `file`: directory holding `<net>.key` (RSA-4096, mode 0600), each made on first use. |
| `SIGNER_NETS` | `file`: JSON list of the nets served. Default `["net-1"]`. |
| `SIGNER_OIDC_ISSUER` | Exact `iss` of an approver token. Required. |
| `SIGNER_OIDC_AUDIENCE` | Cognito app client id, or Keycloak audience. Required. |
| `SIGNER_OIDC_JWKS_URL` | Optional. Fetch the keys here instead of through discovery. The dev stack needs it: Keycloak's issuer is its public URL, which a container cannot reach. |
| `SIGNER_APPROVER_SUBJECTS` | JSON list of the token `sub` values that may approve `/issue`. Empty: `/issue` answers 403 (development: any valid token). |
| `SIGNER_HUB_APPROVER_SUBJECTS` | The same for `/issue-hub`. Not implied by the list above. |
| `ENV` | Default `production`. The `file` backend starts only with `development`, which also serves `/docs`. |
| `AWS_REGION` | `kms`: read by boto3, with the task or instance role's credentials. |
| `LOG_LEVEL` | Default `INFO`. |

The `kms` backend makes two KMS calls and no others: `GetPublicKey`, and `Sign` with
`MessageType=DIGEST` and `SigningAlgorithm=RSASSA_PKCS1_V1_5_SHA_256`. Its role needs
`kms:GetPublicKey` and `kms:Sign` on the root keys (key spec `RSA_4096` or another RSA size, usage
`SIGN_VERIFY`) and nothing else.

## Log

Each certificate issued is one JSON line on stdout:

```json
{"event": "issued", "net": "net-1", "name": "Trust_3", "role": "client", "serial": "5f…", "fingerprint": "SHA256:…", "expires_at": "2027-03-03T10:00:00+00:00", "approver": "<token sub>"}
```

`approver` is `renewal` for `/renew`. `fingerprint` is of the certified public key, in the format the
hub and trust show. The CSR, the token and key material are never logged.

## Development

```bash
make local_test                                  # ruff, mypy, pytest with coverage
uv run pytest tests/test_certificates.py         # one file
```

The dev stack builds and runs it as `fl-signer` (`deploy/compose/compose.development.nvflare.yml`)
with the `file` backend and its keys in the `fl-signer-keys` volume. Removing that volume makes new
roots, so every kit and certificate issued under the old ones stops verifying.
