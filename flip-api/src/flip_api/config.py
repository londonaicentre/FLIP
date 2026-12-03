# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

import json
import logging
import os
import re
from typing import Annotated, Literal

from pydantic import EmailStr, Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from flip_api.domain.schemas.types import FLBackend


class Settings(BaseSettings):
    """Common settings shared across all environments (development and production)."""

    # Environment flag
    ENV: Literal["development", "production"] = "development"

    # Application log level. Defaults to INFO so any unknown environment
    # (prod, stag, any new deploy) emits at INFO and avoids leaking the
    # contents of debug-only diagnostics. Dev compose may override to DEBUG
    # for local development.
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Constant on purpose: model_config is built once, here, and inherited by DevSettings and
    # ProdSettings, so it cannot follow ENV. Deployed hubs read the process environment instead.
    model_config = SettingsConfigDict(
        env_file="../.env.development",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Per-trust API key header name (for authenticating requests from trusts to the FLIP API)
    TRUST_API_KEY_HEADER: str

    # Staged key rotation (FLIP#1714): how long a rotated trust key stays pending next to the live
    # one. A site that never installs its new kit within this window keeps its old key, and the
    # unused new key is dropped (audited as KEY_EXPIRED). Long enough to post a kit to a site.
    TRUST_KEY_ROTATION_GRACE_DAYS: int = Field(default=14, ge=1)

    # FL API auth (flip-api → fl-api-net-N): sent on every FL API call, required by every FL API
    # route but /health. Dedicated to that hop. Dev: minted into the
    # env file by `make up`; prod: a `secrets` entry of the ECS task (FLIP_API secret, `fl_api_key`).
    FL_API_KEY_HEADER: str = "X-FL-API-Key"
    FL_API_KEY: str

    # AWS settings
    AWS_PROFILE: str | None = None
    AWS_REGION: str
    AWS_SECRET_NAME: str

    # Which identity provider verifies user tokens and holds the user directory
    # (FLIP#919). "cognito" is AWS Cognito; "keycloak" is the Keycloak container
    # in deploy/compose/compose.development.yml, which needs no AWS account. The value
    # selects both halves of the auth seam — the claim rules the generic OIDC
    # verifier applies (auth/token_verifier.py) and the IdentityProvider that
    # lists, creates and disables users (auth/identity/) — so a new provider
    # (another cloud's IdP, an on-prem Keycloak) is a new module plus a
    # deliberate widening of ProdSettings, never a branch in a router. The
    # base selects none (so a bare Settings(), built to read ENV, demands no
    # provider's coordinates); each subclass pins exactly one — DevSettings
    # Literal["keycloak"], ProdSettings Literal["cognito"] — so the other is
    # a boot-time ValidationError there: development reaches no AWS service,
    # production never runs the local substitute.
    AUTH_BACKEND: Literal["cognito", "keycloak"] | None = None

    # Cognito coordinates, required when AUTH_BACKEND=cognito (production) and
    # never read in development.
    AWS_COGNITO_USER_POOL_ID: str | None = None
    AWS_COGNITO_APP_CLIENT_ID: str | None = None

    # Keycloak coordinates, read only when AUTH_BACKEND=keycloak. Two URLs
    # because the browser and flip-api reach the same server by different
    # routes: KEYCLOAK_PUBLIC_URL is what the UI signs in through and is
    # therefore the `iss` every token carries (pinned by KC_HOSTNAME in the
    # compose), while KEYCLOAK_URL is the docker-network address flip-api
    # uses for the JWKS and the admin REST API. The admin client is a
    # confidential service-account client with the realm-management roles
    # the provider needs (see deploy/keycloak/flip-realm.json).
    KEYCLOAK_URL: str | None = None
    KEYCLOAK_PUBLIC_URL: str | None = None
    KEYCLOAK_REALM: str = "flip"
    KEYCLOAK_CLIENT_ID: str = "flip-ui"
    KEYCLOAK_AUDIENCE: str = "flip-api"
    KEYCLOAK_ADMIN_CLIENT_ID: str = "flip-api-admin"
    KEYCLOAK_ADMIN_CLIENT_SECRET: SecretStr | None = None

    # S3 bucket settings
    UPLOADED_MODEL_FILES_BUCKET: str
    SCANNED_MODEL_FILES_BUCKET: str
    UPLOADED_FEDERATED_DATA_BUCKET: str
    FL_APP_DESTINATION_BUCKET: str

    # Where the pre-provisioned FL participant kits live, for building a trust's downloadable kit
    # (FLIP#1852): the directory or ``s3://bucket/prefix`` that holds ``net-N/``. Unset, no kit can
    # be downloaded from the UI.
    FL_KITS_URI: str | None = None

    # FL enrolment (FLIP#1851). The hub always accepts a trust enrolling an FL key it made itself.
    # FL_ENROLMENT_REQUIRED switches the kits to keyless: a kit then ships no FL private key and the
    # slot pool stops requiring one per slot. FL_SIGNER_URL is the fl-signer that issues NVFLARE
    # client certificates; unset, an NVFLARE enrolment cannot be approved (503) and stays PENDING.
    FL_ENROLMENT_REQUIRED: bool = False
    FL_SIGNER_URL: str | None = None

    # FL kit slot names. Development's slot pool, and a deployed Flower hub's once
    # FL_ENROLMENT_REQUIRED is set, when no per-slot key is left in the kit source to derive the
    # names from. Every other deployed hub ignores it and reads the kits themselves — see
    # db/seed/fl_kit_slots.resolve_fl_kit_slot_names.
    FL_KIT_SLOT_NAMES: list[str] = []

    # The dev object store (FLIP#1291): development runs an S3-compatible
    # RustFS container in the dev compose instead of AWS S3, reached through
    # boto3's native AWS_ENDPOINT_URL_S3 and AWS_ACCESS_KEY_ID env like any
    # endpoint. One thing is dev-only and therefore a setting: the public
    # endpoint, the host-published address browser- and host-bound presigned
    # URLs are signed for — SigV4 signs the host, so a URL the browser opens
    # cannot be signed for the docker service name the fl-api fetches bundles
    # from. The base declares it None — one endpoint for every audience, which
    # is production's shape — and DevSettings carries the compose default.
    S3_PUBLIC_ENDPOINT_URL: str | None = None

    # Local directory holding the base FL application templates (the repo's fl-apps/ tree),
    # baked into the flip-api image and bind-mounted in dev. The bundler walks
    # <FL_APP_BASE_DIR>/<backend>/<job_type>/ and uploads into
    # FL_APP_DESTINATION_BUCKET/<model_id>; the per-backend required_files.json manifest is
    # read from <FL_APP_BASE_DIR>/<backend>/required_files.json. Defaults to the baked-in
    # image path; override to mount operator-provided templates. Replaces the former
    # FL_APP_BASE_BUCKET S3 dependency (FLIP#724).
    #
    # That walk is an allowlist, not a mirror (FLIP#1008): the bundle is the backend's app
    # folder(s) plus its single root file, and everything else in the template directory is
    # excluded and listed at debug level. An operator pointing this at their own template tree
    # should know it fails closed — an unrecognised file is dropped, not shipped.
    FL_APP_BASE_DIR: str = "/app/fl-apps"

    # Hard cap on model-file uploads. Bound on the presigned POST policy so
    # S3 rejects oversized payloads at the edge — the hub never sees them.
    # Raised to 5 GiB so large evaluation checkpoints (e.g. the ~759 MiB Ark+
    # weights, ~1.5 GiB for the multimodel variant) can be uploaded; the FL API
    # stages such checkpoints server-side rather than bundling them into the app.
    MAX_MODEL_FILE_BYTES: int = 5 * 1024 * 1024 * 1024
    # Hard cap on the results zip an FL job uploads (private_services/results_upload.py). The upper bound is
    # what S3 takes in the 64 MiB parts the hub signs: 10,000 of them.
    MAX_RESULTS_FILE_BYTES: int = Field(default=50 * 1024 * 1024 * 1024, gt=0, le=10_000 * 64 * 1024 * 1024)
    # Default equals the MAX_PRESIGNED_URL_TTL_SECONDS security ceiling in
    # utils/s3_client.py: anything higher would be silently clamped anyway,
    # with a per-call warning — so a default-configured deployment would log
    # that warning on every presigned upload/download. Operators may set a
    # lower value; higher values are clamped (with the warning as audit trail).
    PRE_SIGNED_URL_EXPIRATION_SECONDS: int = 1800

    # Extension whitelist for model-file uploads, enforced before minting the
    # presigned POST policy so disallowed types never reach S3. Suffixes are
    # matched case-insensitively against the end of the filename. Env format:
    # JSON list or comma-separated string (NoDecode defers parsing to the
    # validator below). Opaque archives (.zip/.tar) are deliberately excluded —
    # their contents can't be gated by the scan pipeline.
    ALLOWED_MODEL_FILE_EXTENSIONS: Annotated[list[str], NoDecode] = [
        ".py",
        ".json",
        # Flower's per-app run config. `config.toml` sits beside the app code in
        # every Flower template and tutorial; fl-api-flower feeds it to
        # `flwr run --run-config` to override the bundle pyproject's
        # [tool.flwr.app.config]. Omitting it would reject every Flower upload.
        ".toml",
        ".pt",
        ".pth",
        ".pkl",
        ".txt",
        ".yaml",
        ".yml",
        ".safetensors",
    ]
    # Suffixes given a structural picklescan before promotion to the scanned
    # bucket: pickle-bearing formats where deserialisation is code execution
    # by design. Subset of ALLOWED_MODEL_FILE_EXTENSIONS in practice, kept
    # separate so widening the upload whitelist never silently skips scanning.
    PICKLESCAN_FILE_SUFFIXES: Annotated[list[str], NoDecode] = [".pt", ".pth", ".pkl", ".pickle"]
    # Hard wall-clock cap on a single picklescan run. A timeout is treated as
    # a scan failure (fail-closed -> ERROR), never as clean.
    PICKLESCAN_TIMEOUT_SECONDS: int = 120

    # Hard wall-clock cap on a single Bandit run over a .py upload (#877).
    # Unlike PICKLESCAN_TIMEOUT_SECONDS, a timeout here just means no findings
    # are recorded (fail-open) — Bandit is an advisory signal, not a gate.
    BANDIT_TIMEOUT_SECONDS: int = 60

    # Reimport imaging project studies
    PROJECT_REIMPORT_RATE: int = 60  # How often to reimport studies for a given project (in minutes)
    MAX_REIMPORT_COUNT: int = 5

    # Scheduler settings
    SCHEDULE_RUN_JOBS_EXECUTION: bool = True
    SCHEDULER_RUN_JOBS_RATE: int = 1  # in minutes
    SCHEDULER_FL_JOB_WATCHDOG_RATE: int = 1  # in minutes
    # Consecutive watchdog checks a job must look dead (ended or lost on its backend) before its model is set to ERROR.
    FL_JOB_WATCHDOG_STRIKES: int = 3
    # A picked-up job with no backend id after this long never reached the FL server. upload_app alone allows 15.
    # A Flower submit's wait grows with the run's trusts, so a Flower job is given longer, on the defaults always
    # (about 47 minutes plus 1.5 per trust), and its start limit below as much longer (watch_jobs.job_timeouts).
    FL_JOB_PREPARE_TIMEOUT_MINUTES: int = 30
    # A job its FL server still holds unstarted this long after pickup is failed. Longer than FLARE's own tries
    # (about 41 minutes), which never start while no client at all is connected to the server (FLIP#1133).
    FL_JOB_START_TIMEOUT_MINUTES: int = 60
    SCHEDULER_KEEP_FL_API_SESSION_ALIVE_RATE: int = 2  # in minutes
    SCHEDULER_REIMPORT_IMAGING_PROJECT_STUDIES_RATE: int = (
        30  # How often to check for projects with unimported studies (in minutes)
    )
    SCHEDULER_MALWARE_SCAN_RECONCILE_RATE: int = 1  # How often to reconcile stuck SCANNING uploads (in minutes)

    # Database settings
    DB_PORT: int
    DB_HOST: str = "localhost"
    POSTGRES_USER: str
    POSTGRES_DB: str

    # Variables used during database seeding
    NET_ENDPOINTS: dict[str, str]

    # FL backend written onto the FLNets.fl_backend column at seed time (seed_fl_nets). This is
    # canonical: flip-api reads it only at seeding, and the seeded value is never reconciled at
    # runtime. To switch frameworks, `make restart-fl FL_BACKEND=...` recreates flip-api so this
    # seeding re-runs and overwrites the backend on every net. Also used at the deploy layer
    # (compose/Makefile) to pick which fl-* images to run. See fl_scheduler_service.resolve_backend.
    FL_BACKEND: FLBackend = FLBackend.NVFLARE

    # MFA enforcement gate. Defaults to True so every unknown environment
    # (prod, stag, any new deploy) requires TOTP enrolment. Dev compose
    # overrides to False so local developers aren't forced through the
    # enrolment flow on a burner authenticator app just to click around.
    # Not tied to ENV — kept as a dedicated flag so a developer can flip
    # it on locally to verify MFA end-to-end without pretending to be prod.
    ENFORCE_MFA: bool = True

    # The release trusts with automatic upgrades switched on are moved to (FLIP#1644). Unset is the
    # normal case: the target is the release this hub itself runs. Set it to hold a release back, to
    # offer one to a few trusts first, or on staging, whose hub runs `sha-` builds and so names no
    # release by itself. A stable `vX.Y.Z`, or a staging candidate `vX.Y.Z-dev.N` (FLIP#2173: Terraform
    # allows it on staging only, and a trust takes one only on the staging channel); empty means unset.
    AUTO_UPGRADE_TARGET_RELEASE: str | None = None

    # Which email backend send_templated_email (utils/email_sender.py) uses.
    # "ses" sends through AWS SESv2; "console" logs the would-be email
    # instead, so development needs no SES identity, templates or verified
    # addresses (FLIP#919). Each subclass pins one value (DevSettings
    # "console", ProdSettings Literal["ses"], so console is rejected at boot
    # there), so no environment chooses. This base default is seen only by the
    # ENV probe below and by Settings() in tests. Unlike ENFORCE_MFA it is NOT
    # a fallback for a misconfigured deploy: an unset ENV coerces to
    # "development", which selects DevSettings and so "console". Such a deploy
    # should then fail on DevSettings' required POSTGRES_PASSWORD /
    # AES_KEY_BASE64, but do not rely on that. It is a dedicated flag rather
    # than an ENV branch (as with ENFORCE_MFA) so integration tests can select
    # SES on the base class without flipping ENV, which also drives DB auth,
    # encryption and docs.
    EMAIL_BACKEND: Literal["ses", "console"] = "ses"

    @field_validator("ENV", mode="before")
    @classmethod
    def coerce_empty_env(cls, v: str) -> str:
        """Treat empty-string ENV (e.g. from CI environment injection) as 'development'."""
        if v is None or v == "":
            return "development"
        return v

    @field_validator("AUTO_UPGRADE_TARGET_RELEASE", mode="before")
    @classmethod
    def parse_auto_upgrade_target(cls, v: str | None) -> str | None:
        """Empty is unset (CI injects empty strings); otherwise ``vX.Y.Z`` or a candidate ``vX.Y.Z-dev.N``.

        A malformed value fails the boot rather than being ignored: falling back to the hub's own
        release would silently move every opted-in trust somewhere the operator did not choose.
        """
        normalised = "" if v is None else str(v).strip()
        if not normalised:
            return None
        if not re.fullmatch(r"v\d+\.\d+\.\d+(-dev\.\d+)?", normalised):
            raise ValueError(f"AUTO_UPGRADE_TARGET_RELEASE={v!r} is not a release (vX.Y.Z) or candidate (vX.Y.Z-dev.N)")
        return normalised

    @field_validator("ENFORCE_MFA", mode="before")
    @classmethod
    def parse_enforce_mfa(cls, v: str | bool | int | None) -> bool:
        """Parse ENFORCE_MFA so that only an explicit "off" disables the MFA gate.

        Unset, empty or whitespace keeps the default (True) — CI environment
        injection hands over empty strings. The usual spellings are recognised
        after trimming, in any case: true/1/yes/on and false/0/no/off. Anything
        else also keeps MFA on, with a warning naming the value: a typo must fail
        closed, never be what silently switches the gate off.
        """
        if isinstance(v, bool):
            return v
        normalised = "" if v is None else str(v).strip().lower()
        if normalised in ("", "true", "1", "yes", "on"):
            return True
        if normalised in ("false", "0", "no", "off"):
            return False
        # flip_api.utils.logger imports get_settings(), so it cannot be imported
        # here without a cycle — use the same underlying logger.
        logging.getLogger("uvicorn").warning(f"ENFORCE_MFA={v!r} is not a recognised boolean; keeping MFA enforced")
        return True

    @field_validator("EMAIL_BACKEND", mode="before")
    @classmethod
    def coerce_empty_email_backend(cls, v: object, info: ValidationInfo) -> object:
        """Treat empty-string EMAIL_BACKEND as the per-class field default.

        Same rationale as ``coerce_empty_scan_int``: an env file line with no
        value (``EMAIL_BACKEND=``) arrives as an empty string. Resolving via
        ``model_fields`` keeps the coercion right per class: "ses" on the
        base/ProdSettings, "console" on DevSettings.
        """
        if v is None or v == "":
            return cls.model_fields[info.field_name].default  # type: ignore[index]
        return v

    @field_validator(
        "AUTH_BACKEND",
        "AWS_COGNITO_USER_POOL_ID",
        "AWS_COGNITO_APP_CLIENT_ID",
        "KEYCLOAK_URL",
        "KEYCLOAK_PUBLIC_URL",
        "KEYCLOAK_REALM",
        "KEYCLOAK_CLIENT_ID",
        "KEYCLOAK_AUDIENCE",
        "KEYCLOAK_ADMIN_CLIENT_ID",
        "KEYCLOAK_ADMIN_CLIENT_SECRET",
        "S3_PUBLIC_ENDPOINT_URL",
        mode="before",
    )
    @classmethod
    def coerce_empty_auth_setting(cls, v: object, info: ValidationInfo) -> object:
        """Treat an empty-string auth or object-store setting as the per-class field default.

        Same env-file trap as ``coerce_empty_email_backend``: a name assigned
        no value arrives as an empty string. Resolving via ``model_fields`` keeps the
        dev defaults on DevSettings and the base values elsewhere.
        """
        if v is None or v == "":
            return cls.model_fields[info.field_name].get_default(call_default_factory=True)  # type: ignore[index]
        return v

    @model_validator(mode="after")
    def check_auth_backend_fields(self) -> "Settings":
        """Require the coordinates of the selected identity provider, naming every missing one."""
        required: tuple[str, ...]
        if self.AUTH_BACKEND is None:
            return self
        if self.AUTH_BACKEND == "cognito":
            required = ("AWS_COGNITO_USER_POOL_ID", "AWS_COGNITO_APP_CLIENT_ID")
        else:
            required = ("KEYCLOAK_URL", "KEYCLOAK_PUBLIC_URL", "KEYCLOAK_ADMIN_CLIENT_SECRET")
        missing = [name for name in required if getattr(self, name) is None]
        if missing:
            raise ValueError(f"AUTH_BACKEND={self.AUTH_BACKEND} requires {', '.join(missing)} to be set")
        if self.AUTH_BACKEND == "keycloak" and self.ENFORCE_MFA:
            # The hub-side gate works (Keycloak reports OTP credentials), but the
            # UI's password-grant sign-in cannot enrol or answer a TOTP challenge,
            # so every browser user is locked out until ENFORCE_MFA is false.
            logging.getLogger("uvicorn").warning(
                "AUTH_BACKEND=keycloak with ENFORCE_MFA=true: the UI cannot complete TOTP over the "
                "password grant; set ENFORCE_MFA=false for the local Keycloak backend"
            )
        return self

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def coerce_log_level(cls, v: object) -> object:
        """Treat empty-string or None LOG_LEVEL as the default INFO; uppercase string input.

        Non-string, non-empty input is returned unchanged so the downstream
        Literal validator rejects it loudly, instead of ``.upper()`` raising
        ``AttributeError`` mid-validation on e.g. ``Settings(LOG_LEVEL=10)``.
        """
        if v is None or v == "":
            return "INFO"
        if isinstance(v, str):
            return v.upper()
        return v

    @field_validator("MAX_MODEL_FILE_BYTES", "MAX_RESULTS_FILE_BYTES", mode="before")
    @classmethod
    def coerce_empty_max_model_file_bytes(cls, v: object, info: ValidationInfo) -> object:
        """Treat an empty-string size cap as the field's default.

        GitHub Actions environments inject empty-string env vars for every
        var that isn't explicitly set in the environment scope; Pydantic
        treats that as a real override and rejects it against ``int``.
        Same shape as ``coerce_empty_env``.
        """
        if v is None or v == "":
            return cls.model_fields[str(info.field_name)].default
        return v

    @field_validator("PRE_SIGNED_URL_EXPIRATION_SECONDS", mode="before")
    @classmethod
    def coerce_empty_pre_signed_url_expiration(cls, v: object) -> object:
        """Treat empty-string PRE_SIGNED_URL_EXPIRATION_SECONDS as the default 1800s.

        Same rationale as ``coerce_empty_max_model_file_bytes``. Must stay in
        sync with the field default above (== the presigned-URL TTL ceiling).
        """
        if v is None or v == "":
            return 1800
        return v

    @field_validator(
        "PICKLESCAN_TIMEOUT_SECONDS",
        "BANDIT_TIMEOUT_SECONDS",
        "SCHEDULER_MALWARE_SCAN_RECONCILE_RATE",
        "TRUST_KEY_ROTATION_GRACE_DAYS",
        mode="before",
    )
    @classmethod
    def coerce_empty_scan_int(cls, v: object, info: ValidationInfo) -> object:
        """Treat an empty-string scan-timing or rotation-grace setting as the field default.

        Same rationale as ``coerce_empty_max_model_file_bytes``: CI injection
        or an env file line with no value (``KEY=``) hands these over as empty
        strings. Pydantic treats that as a real override and rejects it
        against ``int``.
        """
        if v is None or v == "":
            return cls.model_fields[info.field_name].default  # type: ignore[index]
        return v

    @field_validator("ALLOWED_MODEL_FILE_EXTENSIONS", "PICKLESCAN_FILE_SUFFIXES", mode="before")
    @classmethod
    def parse_suffix_list(cls, v: object, info: ValidationInfo) -> object:
        """Parse the suffix-list env vars and normalise every entry.

        The fields carry ``NoDecode``, so env input arrives here as the raw
        string: a JSON list (``[".py", ".pt"]``) or a comma-separated string
        (``.py,.pt``) are both accepted, and empty/unset falls back to the
        field default. Entries are lowercased and given a leading dot so
        matching stays purely suffix-based regardless of how the operator
        wrote them.

        A value that contains only separators or whitespace (``",,,"``,
        ``" , "``) normalises to nothing, and is treated exactly like the
        empty case — it falls back to the default rather than yielding an
        empty list. An empty list would fail *open* in the worst way for
        ``PICKLESCAN_FILE_SUFFIXES``: no suffix would ever match, so every
        upload would skip scanning silently. Never let a malformed value
        disable the gate.
        """
        if v is None or v == "" or v == []:
            v = cls.model_fields[info.field_name].default  # type: ignore[index]
        if isinstance(v, str):
            stripped = v.strip()
            v = json.loads(stripped) if stripped.startswith("[") else stripped.split(",")
        if isinstance(v, list):
            normalised = [
                entry if entry.startswith(".") else f".{entry}"
                for entry in (str(raw).strip().lower() for raw in v)
                if entry
            ]
            if not normalised:
                default = cls.model_fields[info.field_name].default  # type: ignore[index]
                # flip_api.utils.logger imports get_settings(), so it cannot be
                # imported here without a cycle — use the same underlying logger.
                logging.getLogger("uvicorn").warning(
                    f"{info.field_name} resolved to an empty list from {v!r}; falling back to the default {default}"
                )
                return default
            return normalised
        return v

    # Trust task queue settings
    HEARTBEAT_TIMEOUT_SECONDS: int = 30  # How long since last heartbeat before a trust is considered offline
    TASK_STALE_TIMEOUT_MINUTES: int = 30  # Tasks older than this in IN_PROGRESS are considered stale
    TASK_MAX_RETRIES: int = 3  # Max times a stale task can be retried before being marked FAILED
    SCHEDULER_STALE_TASK_RECOVERY_RATE: int = 10  # How often to check for stale tasks (in minutes)
    # How often to clear staged trust keys past their deadline (in minutes, FLIP#1714). Cleanup only:
    # an expired staged key stops authenticating at its deadline whether or not this has run.
    SCHEDULER_TRUST_KEY_EXPIRY_RATE: int = 15
    MAX_TASK_RESULT_LENGTH: int = 10_000_000  # Max size (in characters) for task result payloads

    # Variables only used in testing
    FLIP_API_URL: str = "http://localhost:8080/api"  # this is currently only used in tests (TODO review)
    ADMIN_USER_PASSWORD: SecretStr | None = None  # only used in integration tests to make actual logins


class DevSettings(Settings):
    """Settings specific to local or development environment."""

    ENV: Literal["development"] = "development"
    POSTGRES_PASSWORD: str  # in dev, get DB password from env variable

    # Local development authenticates against the Keycloak container, and
    # nothing else (FLIP#919): the Literal pins it the way ProdSettings pins
    # cognito, so a dev env file selecting the AWS provider is a boot-time
    # ValidationError. The dev stack reaches no AWS service; the Cognito
    # provider is exercised by its tests and on stag.
    AUTH_BACKEND: Literal["keycloak"] = "keycloak"

    # Keycloak defaults that match the `keycloak` service in
    # deploy/compose/compose.development.yml, so a dev env file needs no KEYCLOAK_*
    # coordinates. The admin-client secret has no default: `make up` mints it into
    # the env file (make generate-keycloak-secrets), the realm import and flip-api
    # share it, and a hub booted without it fails at startup (check_auth_backend_fields).
    KEYCLOAK_URL: str | None = "http://keycloak:8080"
    # The public URL follows KEYCLOAK_PORT exactly as the compose does, so the host-side e2e smoke of a
    # second instance signs in at that instance's Keycloak, not the default one (FLIP#1604).
    KEYCLOAK_PUBLIC_URL: str | None = Field(
        default_factory=lambda: f"http://localhost:{os.environ.get('KEYCLOAK_PORT') or 8180}"
    )

    # The dev object store's published host port, matching the `object-store`
    # service in deploy/compose/compose.development.yml (FLIP#1291): what browser-bound
    # presigned URLs are signed for.
    S3_PUBLIC_ENDPOINT_URL: str | None = "http://localhost:9000"

    # Development sends no real email, ever: the console backend logs the
    # would-be message instead (FLIP#919) and the Literal pins it, so no SES
    # identity, verified address or AWS session is needed to boot and none can
    # be wired in. Both address fields keep syntactically-valid defaults so
    # neither is required in dev: the admin address is still read on the dev
    # path (it is the recipient the console backend logs), while the sender
    # address is read only by _send_via_ses, so its default exists purely to
    # keep the field non-required. Both tolerate empty-string env values, so a
    # stale .env.development still carrying empty AWS_SES_* lines can't fail
    # EmailStr validation.
    EMAIL_BACKEND: Literal["console"] = "console"
    AWS_SES_ADMIN_EMAIL_ADDRESS: EmailStr = "flip-admin@example.com"
    AWS_SES_SENDER_EMAIL_ADDRESS: EmailStr = "flip-no-reply@example.com"

    AES_KEY_BASE64: str  # in dev, get AES key from env variable

    @field_validator("AWS_SES_ADMIN_EMAIL_ADDRESS", "AWS_SES_SENDER_EMAIL_ADDRESS", mode="before")
    @classmethod
    def coerce_empty_ses_address(cls, v: object, info: ValidationInfo) -> object:
        """Treat an empty-string SES address as the dev default (same shape as ``coerce_empty_scan_int``)."""
        if v is None or v == "":
            return cls.model_fields[info.field_name].default  # type: ignore[index]
        return v


class ProdSettings(Settings):
    """Settings specific to production environment.

    Production authenticates to Postgres via RDS Proxy with per-connection IAM
    tokens (see db/database.py), so there is no static DB password setting here.
    """

    ENV: Literal["production"] = "production"

    # Production authenticates with Cognito only. The Literal narrowing makes
    # AUTH_BACKEND=keycloak a boot-time ValidationError (same pattern as
    # EMAIL_BACKEND below), so the local identity provider cannot be enabled
    # in production by accident (FLIP#919). A deployment on another cloud
    # widens this deliberately, together with its own provider module.
    AUTH_BACKEND: Literal["cognito"] = "cognito"

    # Production email always goes through SES. The Literal narrowing makes
    # EMAIL_BACKEND=console a boot-time ValidationError (same pattern as ENV
    # above), so the dev console backend cannot be enabled in production by
    # accident (FLIP#919). The addresses are required with no defaults —
    # prod/stag keep failing fast at boot when the env vars are missing.
    EMAIL_BACKEND: Literal["ses"] = "ses"
    AWS_SES_ADMIN_EMAIL_ADDRESS: EmailStr  # e.g. admin@example.com
    AWS_SES_SENDER_EMAIL_ADDRESS: EmailStr  # e.g. no-reply@example.com, but can be same as admin email

    # NVFLARE only: s3://<bucket>/fl-flare-participant-kits/<FLARE_KIT_DATE>. The kit-slot
    # pool is every slot whose kit is complete on every net under it (FLIP#1720).
    FLARE_KITS_S3_URI: str = ""

    # Flower only: s3://<bucket>/fl-flower-participant-kits/<FLOWER_KIT_DATE>. The kit-slot
    # pool is every slot whose SuperNode key pair is complete on every net under it (FLIP#1942).
    FLOWER_KITS_S3_URI: str = ""


# Eager load once (for app use)
_settings = DevSettings() if Settings().ENV == "development" else ProdSettings()  # type: ignore


# Accessor to allow override in tests
def get_settings() -> DevSettings | ProdSettings:
    """
    Get the application settings.

    Returns:
        DevSettings | ProdSettings: An instance of Settings containing configuration values.
    """
    return _settings
