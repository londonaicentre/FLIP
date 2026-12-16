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

# Development environment, in detail

The short version is in [`CONTRIBUTING.md`](../../CONTRIBUTING.md#setting-up-the-development-environment).

## Updating an existing checkout

These changes affect checkouts created before them. None is picked up automatically, because
`.env.development` and the trust kit files are gitignored and never rewritten for you.

| What changed | What to do |
| --- | --- |
| `NLB_SUBDOMAIN`, `AICENTRE_BUCKET_NAME` and `DEMO_*_PASSWORD` are commented out in `.env.development.example` | Nothing to do: the `scripts/check_env_vars.py` pre-commit hook no longer requires them, and a leftover line is harmless. A dev stack never reads the first two; set the demo passwords only to run `make demo-users`. |
| `FL_API_KEY` is new in `.env.development.example` | Nothing to do: the next `make up` mints it. Add an empty `FL_API_KEY=` line if `scripts/check_env_vars.py` asks for it. The FL APIs refuse every call without it, so a stack brought up by hand needs `make generate-fl-api-key` first. |
| `KEYCLOAK_ADMIN_PASSWORD` and `KEYCLOAK_ADMIN_CLIENT_SECRET` have no default any more | Nothing to do: the next `make up` mints both (it also replaces the old `admin` / `flip-dev-admin-secret` values if you had copied them in), and recreates Keycloak and flip-api with them. Like any Keycloak recreate, that drops users registered from the Admin Area. Until then, a compose command run by hand stops with `KEYCLOAK_ADMIN_PASSWORD must be set`; `make generate-keycloak-secrets` fixes it. The Keycloak admin console's password is now the value in your env file. |
| pgAdmin is on the hub network only | It reaches `flip-db` as before, but no longer a trust's OMOP database. Use the trust's loopback port from the host instead (`OMOP_DB_PORT` in the kit file, e.g. `psql -h 127.0.0.1 -p 5434`). |
| uv floor raised to **>= 0.10.0** | `uv self update` (or reinstall). Below the floor, `make lock` and the FLARE provisioning script refuse to run rather than silently re-resolving `uv.lock` without the cooldown. |
| Flower nets run each run on its own SuperLink lifetime (#2162) | Nothing to add to the env file: the next `make up` mints `FLOWER_SUPEREXEC_SECRET` and `FLOWER_SUPERVISOR_KEY`. **Re-provision the dev Flower kit** (`make -C fl-services/flower provision NET_NUMBER=<N>`, then re-register or restage the trusts' kits): the hub certificate now also names `fl-runtime-proxy-net-<N>`, which the ServerApp container verifies. Pull the new `flower-supernode` image on the trusts first, since the SuperNode now retries instead of exiting. `register-supernode-keys-net-<N>` no longer exists, and `FLOWER_SUPERLINK_NET_<N>_PORT` is no longer read. |
| `NUM_AVAILABLE_GPUS` defaults to `0` in the two shipped dev kit examples (`trust/.env.GSTT.development.example`, `trust/.env.KCH.development.example`) | Only those two pre-populated example kits were changed; the base template (`trust/.env.example`) that `make new-trust` scaffolds from still defaults to `1`, and an existing `trust/.env.<CODE>.<env>` keeps its own value regardless. On a GPU dev host, set `NUM_AVAILABLE_GPUS=1` in the kit to restore passthrough — `make up-trust` prints a warning naming the variable when it is zero, so this is not silent. |
| `MIN_CLIENTS` is removed everywhere (FLIP#1230) | Nothing to add. Delete the `MIN_CLIENTS=` line from your `.env.development` and from any `trust/.env.<CODE>.<env>` kit if you like — a leftover is ignored. The FL images no longer read it: the per-job quorum is the participating-trust count, which fl-api writes into every job (`min_clients = len(trusts)` on FLARE, `flip-min-clients` on Flower), so a hub-wide value could only ever veto a legitimate project (set to 3, a 2-trust project never starts) and never lowered anything. On stag/prod the `MIN_CLIENTS` GitHub environment variable is now unread and can be deleted. |

## Object storage and AWS in development

**Object storage needs no configuration in development** (FLIP#1291). `make up` starts `object-store`, an S3-compatible
[RustFS](https://github.com/rustfs/rustfs) container whose data directory is `./object-store/` (gitignored): a
top-level directory there is a bucket, so `make up` pre-creates one per bucket name before the store starts, the way
it pre-creates `jobs/`. flip-api and both fl-servers reach it through boto3's native `AWS_ENDPOINT_URL_S3` with
static dev keys, and the fl-apis through the presigned bundle URLs flip-api signs for it, so model uploads and
scanning, FL app bundles, training and results download run the same code as production, against a local store. `ls object-store/<bucket>/` shows the key tree
(each object in RustFS's own on-disk format); `http://localhost:9001` browses it (sign in with the two keys from
`deploy/compose/compose.development.yml`, `flip-dev` / `flip-dev-object-store` unless `OBJECT_STORE_ACCESS_KEY` /
`OBJECT_STORE_SECRET_KEY` are set); `make clean-object-store` empties it; a second stack moves `OBJECT_STORE_PORT` and
`OBJECT_STORE_CONSOLE_PORT` (and `OBJECT_STORE_DIR` if it must not share the directory). One detail is worth knowing: presigned URLs are signed for the host they will be
opened from — the browser's for `localhost:9000` (`S3_PUBLIC_ENDPOINT_URL`), the fl-api's for `object-store:9000`,
which is also the origin its bundle-fetch allow-list admits (`BUNDLE_URL_ALLOWED_ORIGINS`). The store's static keys
reach flip-api and the fl-servers as plain `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`, the only AWS credentials
the dev stack holds. Staging and production are unchanged: real S3 buckets, the task role, the regional endpoint;
the public endpoint is unset there, so every audience signs against the one endpoint.

**The dev hub mounts nothing from `~/.aws` and reaches no AWS service** — sign-in (Keycloak), email (console) and
object storage (RustFS) are all local, and so are the Trusts' XNAT plugins once the first `make up` has
downloaded them from upstream. The AWS-backed *targets* — `deploy/aws`, FL kit uploads, the optional OMOP
vocabulary fetch — read `AWS_PROFILE` as before and are guarded by `make check-aws-access`, which `make up` no longer
runs. Authorised FLIP developers can use the shared development values for those; other deployers should create their own resources with the
[Central Hub deployment guide](../source/deploy-flip/deploy-central-hub.rst).

## What still needs AWS in development

The step-by-step local-deployment walkthrough is
[`docs/source/deploy-flip/deploy-local-dev.rst`](../source/deploy-flip/deploy-local-dev.rst); this
table is the capability matrix behind it.

| Capability | Needs | Without AWS |
| --- | --- | --- |
| Hub: sign-in, email, model files, FL bundles, training, results | Nothing | Keycloak, the console email backend and RustFS are local |
| The example Trusts' XNAT plugins (first `make up`) | Nothing | `make up` downloads them from upstream, checksum-verified (`make -C trust prepare-artifacts`) |
| Building the XNAT images locally (`make -C trust/xnat build`) | Nothing | The build downloads the WAR and plugins from upstream the same way; most developers pull the published `xnat-*` images and never build |
| OMOP core vocabulary (`make -C trust/omop-db load-omop-vocab`, optional) | AI Centre developers: the `dev` AWS profile (`FLIPDeveloperAccess`, see [Setting up AWS access](#setting-up-aws-access)) | Request an export from [OHDSI Athena](https://athena.ohdsi.org/) under your own licences (UK editions via NHS TRUD) and load it as described in [`trust/omop-db/README.md`](../../trust/omop-db/README.md#the-core-vocabulary-bundle). `make up` never loads it: seeding loads the public DICOM vocabulary, so the shipped tutorials run, but cohort queries that join `omop.concept` for other vocabularies return nothing |
| Participant kits for remote or EC2 Trusts (`make -C trust/deploy/terraform/aws/ec2 stage-kit KIT=<CODE> HUB=<env>`, the `upload-kits-to-s3` / `upload-creds-to-s3` targets in `fl-services/<backend>/`) | `AICENTRE_BUCKET_NAME` | Not needed on one host: the two dev kits are provisioned in-tree |
| Testing SES or Cognito themselves | A staging environment | Not testable in development: flip-api pins `EMAIL_BACKEND=console` and `AUTH_BACKEND=keycloak` there |
| `deploy/aws` (Terraform, EC2 Trusts, hub deploys) | AWS credentials | — |

**Email needs no configuration in development** (FLIP#919). flip-api pins `EMAIL_BACKEND=console` in dev (`DevSettings` rejects `ses` at boot), which
logs the would-be message (recipient, template name, non-secret payload) instead of calling SES — so the access-request
and XNAT-credentials paths work with no SES identity, verified address or templates. Staging and production keep
`EMAIL_BACKEND=ses` and still require `AWS_SES_ADMIN_EMAIL_ADDRESS` / `AWS_SES_SENDER_EMAIL_ADDRESS`; the setting is
type-narrowed in `ProdSettings`, so the console backend cannot be selected there. Invitations are the identity
provider's own, not SES's: under the Keycloak backend (the only one dev accepts) dev has no mail server, so a user registered from the
Admin Area is given the shared dev password (`ADMIN_USER_PASSWORD`) as a temporary one (flip-api logs that it did,
never the password) — they sign in once with it, Keycloak's account console
(`http://localhost:8180/realms/flip/account`) asks for a new password (the UI links there when the sign-in answers
"Account is not fully set up"), then they sign in to FLIP. In staging and production the Cognito user pool sends
real invite and password-reset emails.

**Sign-in in development goes through Keycloak** (FLIP#919). `make up` starts a `keycloak` service that imports the
dev realm `deploy/keycloak/flip-realm.json` at every boot and keeps no volume. Sign in as any well-known dev identity
from `flip-api/src/flip_api/utils/constants.py` (e.g. `aicentreflip@gmail.com`) with `ADMIN_USER_PASSWORD`; roles are
granted by flip-api's boot seed as before. Keycloak's admin console is `http://localhost:8180/admin` (user `admin`,
password `KEYCLOAK_ADMIN_PASSWORD` from your env file; `KEYCLOAK_PORT` moves the host port). After
editing the realm run `make reset-keycloak` — the import skips a realm that already exists. Not available in-app under
Keycloak, because the browser uses the OIDC password grant, which has no equivalent: TOTP enrolment/challenge (keep
`ENFORCE_MFA=false`, which the dev compose sets — `true` only logs a warning and locks browser users out),
and forgot-password; use the Keycloak console for those. The admin "Reset password" button works (FLIP#1705): flip-api
re-sends the invitation, and with no mail server in dev sets the shared `ADMIN_USER_PASSWORD` as a temporary password. Everything else —
register, roles, enable/disable, MFA reset from the admin screen, projects, cohorts, uploads — works the same. Scripts
that sign in (`make e2e_smoke`, `make -C flip-api create_testing_projects`, `make seed-demo-projects`, `make demo-users`, `make capture-demo-project`,
the demo recorder) go through the configured provider, so they need no AWS session either. Details:
[`deploy/keycloak/README.md`](../../deploy/keycloak/README.md).

## Registering trusts

Trusts are registered on the **running hub** with `make register-trusts` (shipped dev roster) or
`make register-trust KIT=<CODE>` (one trust), which inserts each `trust` row (with its
`api_key_hash`), claims an FL kit slot, and fills that trust's kit file `trust/.env.<CODE>.<env>`
carrying `TRUST_API_KEY` and `TRUST_INTERNAL_SERVICE_KEY`. `make up` runs `register-trusts`
automatically once the hub is up.

`make rotate-trust-keys KIT=<CODE>` reissues an already-registered trust's two keys in place and
rewrites the same kit file. The trust keeps its id, its code and its FL kit slot. The new API key is
staged (FLIP#1714): the hub accepts the old and the new key until the trust first calls it with the
new one, which retires the old one, so the trust stays online until its containers are recreated
from the new kit. An unused new key stops working after `TRUST_KEY_ROTATION_GRACE_DAYS` (default
14). `REVOKE_OLD=1` is the cutover for a leaked key: the hub refuses the old key as soon as the
rotation commits, and the trust is offline until it runs on the new kit. On a Compose trust,
`make -C trust rotate-internal-service-key KIT=<CODE> HUB=<env>` rotates only the
trust-internal service key, which the hub never checks.

A trust added with **Add Trust** in the UI has no keys until its kit is first downloaded from its
card, by its Trust Admin or a hub admin (FLIP#1852). On a stag/prod Docker Compose trust host,
`make -C trust install-kit FILE=<downloaded file> [HUB=stag] [KIT=<CODE>] [DELETE=1]` decrypts the
download (it prompts for the passphrase), creates or updates `trust/.env.<CODE>.<env>` and stages
the FL files under its `FL_KIT_DIR`. flip-api finds the FL kits through `FL_KITS_URI`; the dev
compose sets it to the mounted `FL_PROVISIONED_DIR`.

For an on-prem trust, `make onboard-onprem-trust KIT=<CODE>` checks the same kit
that `up-onprem-trust` and `upgrade-onprem-trust` use: `trust/.env.<CODE>.<env>`, resolved by
`deploy/env_mode.mk`'s `kit_file`. These root wrappers default to
`HUB=prod`; pass `HUB=stag` for the staging hub.
The checklist delegates to `make -C trust onboard-onprem-trust`, which passes its
resolved `KIT_FILE` to the script. A direct script invocation can use `--kit-file PATH`.

After bring-up, `make check-onprem-trust KIT=<CODE>` checks the running stack and writes a report
under `build/checks/`; `up-onprem-trust` and `upgrade-onprem-trust` end with it (on an EC2 node, `make check-node` in
`trust/deploy/terraform/aws/ec2`, which that root's `deploy` and `upgrade` end with). It is
`make -C trust check-node`, the Compose form of the checks `make -C trust/deploy/helm selftest` runs
(`trust/deploy/scripts/node_checks.py`).

## Environment variable reference

Docker services receive these variables through each compose service's `environment:` list, whose `${VAR}`
references compose fills from the env file (exported by the root Makefile; a trust's kit file is passed as
`--env-file`) — avoid hardcoding values in Dockerfiles or compose files directly.

**Authentication environment variables:**

- `TRUST_API_KEY_HEADER` — HTTP header name for trust-to-hub authentication.
- `TRUST_KEY_ROTATION_GRACE_DAYS` — how long a staged rotated trust key may stay unused before the
  hub drops it (default 14). Read from the env file by the development compose only; a deployed hub
  has no Terraform passthrough for it and uses the default.
- `TRUST_API_KEY` — single per-trust plaintext API key. Lives only in that trust's kit file
  (`trust/.env.<CODE>.<env>`), written by `make register-trusts`; never on the hub.
- `FL_API_KEY` — the key flip-api sends to every FL API (`fl-api-net-N`) in the `FL_API_KEY_HEADER` header
  (default `X-FL-API-Key`, a code default on both sides that no compose file or ECS task passes);
  every FL API route but `/health` requires it. Minted by `make up`; on ECS a
  Secrets Manager field.
- `TRUST_INTERNAL_SERVICE_KEY_HEADER` — HTTP header name for trust-internal service auth (default
  `X-Trust-Internal-Service-Key`). Sent by every caller (trust-api, imaging-api, fl-client) on every
  call to imaging-api or data-access-api.
- `TRUST_INTERNAL_SERVICE_KEY` — single per-trust plaintext key, in that trust's kit file
  (`trust/.env.<CODE>.<env>`), minted by `register_trust`. Read by trust-api, imaging-api and data-access-api; the fl-client gets only a key
  derived from it. The hub
  mints it at registration and returns it once, and never stores it. Distinct from the per-job credential
  that protects fl-server → flip-api on the Central Hub. See the [public security model](../source/security.rst#trust-internal-service-authentication).

FL clients (trust side) intentionally do **not** receive Central Hub API credentials. Only the fl-server (on the Central
Hub) communicates with flip-api. FL clients relay metrics and exceptions to the fl-server, which forwards them.

**FL-specific environment variables:**

- `FL_PROVISIONED_DIR` — path to the FLARE or Flower provisioned workspace, derived per-backend by `deploy/fl_backend.mk` from `FL_BACKEND`. The Makefile automatically converts this to an absolute path (Docker requires absolute paths for volume mounts). This directory contains certificates, keys, `fed_client.json`, and other files generated during provisioning for each network. Both are now provisioned in-tree (gitignored): FLARE at `fl-services/nvflare/provision/workspace-dev`, Flower at `fl-services/flower/provision/creds`.
- `FL_API_PORT` — host port `fl-api-net-1` is published on (`8000` in `.env.development.example`; the composes
  set no default). The container listens on `8000` whatever it is.
- `HUB_BIND_ADDRESS` — address the hub composes publish host ports on (default `127.0.0.1`; set `0.0.0.0` to publish on every interface). Trust kits have `TRUST_BIND_ADDRESS` for the same purpose.

## Setting up AWS access

Some services (e.g. `flip-api`) interact with AWS via `boto3` in staging and production. In development none
of them does: sign-in is the local Keycloak, email the console backend and object storage the local RustFS
container, so the hub needs no AWS credentials (FLIP#919, FLIP#1291), and the example Trusts' XNAT plugins
are public upstream downloads (FLIP#1292). AWS SSO is needed only for the optional OMOP vocabulary fetch, FL kit
uploads and the `deploy/aws` targets, which `make check-aws-access` guards.

### AI Centre developers: the `dev` profile for the OMOP vocabulary

The licensed OMOP core vocabulary needs only the `dev` profile, whose `FLIPDeveloperAccess` role can read the
vocabulary bucket and nothing else. Outside the AI Centre, get the vocabulary from OHDSI Athena instead: see
["Optional: load the OMOP vocabulary"](../source/deploy-flip/deploy-local-dev.rst) in the local walkthrough.

1. Install the [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).
2. Ask a maintainer for an AWS IAM Identity Center user in the `FLIPDeveloper` group. Follow its sign-in email, and set a
   password and MFA at https://londonaicentre.awsapps.com/start.
3. Add the `dev` profile to `~/.aws/config`, with the staging account ID your maintainer gives you:

   ```ini
   [sso-session FLIP_LZA]
   sso_start_url = https://londonaicentre.awsapps.com/start
   sso_region = eu-west-2
   sso_registration_scopes = sso:account:access

   [profile dev]
   sso_session = FLIP_LZA
   sso_account_id = <staging-account-id>
   sso_role_name = FLIPDeveloperAccess
   region = eu-west-2
   ```

4. Sign in, and check you can read the bucket. Sign in again when the session expires, usually after a working day:

   ```bash
   aws sso login --sso-session FLIP_LZA
   aws s3 ls s3://flip-lza-stag-aicentre/vocab/ --profile dev
   ```

5. Load the vocabulary into each Trust. The first load downloads the bundle into `trust/omop-db/data/`; later loads
   reuse that copy:

   ```bash
   export AWS_PROFILE=dev
   make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.GSTT.development
   make -C trust/omop-db load-omop-vocab KIT_ENV_FILE=../.env.KCH.development
   docker restart trust1-data-access-api-1 trust2-data-access-api-1
   ```

   Export the profile in your shell rather than setting it in `.env.development`: `make -C trust/omop-db` does not read
   that file. The targets read the `flip-lza-stag-aicentre` bucket by default; `VOCAB_S3_BUCKET` names another.
   With `FLIP_INSTANCE` set, the container names carry its prefix (`<instance>-trust1-...`).

The containers never see your AWS credentials; only the download on the host uses them.

### Any other AWS account

Configure AWS SSO:

```bash
aws configure sso
```

For headless/SSH environments, use the device authorization flow:

```bash
aws configure sso --use-device-code
```

Log in to AWS in a new terminal session:

```bash
aws sso login --profile <your-profile-name>
```

To avoid specifying the profile name on every command:

```bash
export AWS_PROFILE=<your-profile-name>
```

## Creating test data for manual testing

To create projects in various pipeline stages (`unstaged`, `staged`, `approved`) for manual testing:

```bash
make -C flip-api create_testing_projects
```

The script signs in through the configured identity provider — in development the local Keycloak, so it needs
no AWS session.

To clean up the test data:

```bash
make -C flip-api delete_testing_projects
```

Projects approved before FLIP#857 have no frozen cohort membership, so every trust refuses their row-level data.
Freeze it for all of them from the running dev stack (`EXTRA_ARGS="--dry-run"` previews):

```bash
make -C flip-api backfill_cohort_snapshots
```

These are also available as VS Code tasks via **Terminal > Run Task** — look for `Create testing projects` and
`Delete testing projects`.

To record the MONAI Label demo video against a running trust with MONAI Label on (a spleen CT segmented in the XNAT
OHIF viewer, exported and converted to NIfTI; it doubles as an end-to-end check), run on the trust host:

```bash
make -C trust/monailabel-demo demo-video KIT=GSTT XNAT_EXPERIMENT=<CT session ID>
```

See [`trust/monailabel-demo/README.md`](../../trust/monailabel-demo/README.md) for the prerequisites.
