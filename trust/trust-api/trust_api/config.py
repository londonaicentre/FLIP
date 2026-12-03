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

from pathlib import Path
from typing import Literal

from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Common settings shared across all environments (development and production)."""

    # Environment flag
    ENV: Literal["development", "production"] = "development"

    @field_validator("ENV", mode="before")
    @classmethod
    def coerce_empty_env(cls, v: str) -> str:
        """Treat empty-string ENV (e.g. from CI environment injection) as 'development'."""
        if v is None or v == "":
            return "development"
        return v

    # Repo-root .env.development (ENV here is the class default, not the runtime value). A .parent
    # chain, not parents[3]: in the image (/app/<pkg>/config.py) the path is too shallow for the index.
    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).parent.parent.parent.parent / ".env.development"),
        env_file_encoding="utf-8",
        extra="allow",
    )

    LOG_LEVEL: str = "INFO"

    CENTRAL_HUB_API_URL: str
    # Internal trust-network URLs (docker service name + container port), fixed by
    # the compose topology — default here instead of being required kit fields.
    DATA_ACCESS_API_URL: str = "http://data-access-api:8000"
    IMAGING_API_URL: str = "http://imaging-api:8000"
    TRUST_API_KEY: str
    TRUST_API_KEY_HEADER: str
    AES_KEY_BASE64: str  # Shared key for decrypting task payloads from the hub

    # Trust-internal service auth — sent on every call to imaging-api so it can
    # distinguish authorised callers (this trust-api, fl-client) from anything
    # else on the trust Docker network. Per-trust secret; never sent to the hub.
    TRUST_INTERNAL_SERVICE_KEY: str = ""
    TRUST_INTERNAL_SERVICE_KEY_HEADER: str = "X-Trust-Internal-Service-Key"

    # Cohort-write authorisation (FLIP#857). data-access-api's snapshot create/delete routes
    # require proof of possessing AES_KEY_BASE64 in addition to the trust-internal key. trust-api
    # sends the SHA-256 of the key in this header when it forwards an approval-time snapshot
    # request; fl-client cannot (it holds no AES key), which is what keeps researcher code from
    # rewriting or deleting a project's frozen cohort. Header name must match data-access-api's
    # COHORT_ADMIN_KEY_HEADER.
    COHORT_ADMIN_KEY_HEADER: str = "X-Cohort-Admin-Key"

    # Polling configuration
    POLL_INTERVAL_SECONDS: int = 5  # How often to poll the hub for tasks (seconds)

    # Optional misconfig self-check. On first contact the hub returns the
    # ``{trust_id, trust_name}`` it resolved this host as. When ``EXPECTED_TRUST_ID``
    # is set (in the kit file) and the hub reports a different id, the trust-api
    # exits non-zero instead of silently authenticating as the wrong trust — the
    # typical cause is the operator deploying the wrong kit to the wrong host.
    # Leaving it empty disables the check, as does a kit's unfilled ``<…>`` placeholder
    # (the poller warns once); the loud "Authenticated to hub as …" log line is
    # emitted regardless.
    EXPECTED_TRUST_ID: str = ""

    # Timeout for cohort query requests to data-access-api (seconds)
    COHORT_QUERY_TIMEOUT_SECONDS: int = 300

    # Health collector (per-container status attached to the heartbeat, surfaced on
    # the hub's Connection Status page). URLs/ports are fixed by the compose topology —
    # default here instead of being required kit fields.
    HEALTH_COLLECT_INTERVAL_SECONDS: int = 30  # How often to probe the trust services (seconds)
    HEALTH_PROBE_DEGRADED_MS: int = 1000  # Successful probe slower than this reports "degraded"
    XNAT_URL: str = "http://xnat-web:8080"
    OMOP_DB_HOST: str = "omop-db"
    OMOP_DB_PORT: int = 5432
    # Where this trust's OMOP lives (FLIP#13). Only the health probe reads it here: a
    # Snowflake account is not a TCP port on the trust network, so the raw TCP probe below
    # would report a Snowflake trust's OMOP as permanently down. Empty / unset means
    # ``postgres``, so an existing kit file is unaffected.
    OMOP_BACKEND: str = "postgres"
    # The fl-client image tag this deployment configured (compose: DOCKER_FL_TAG; the K8s
    # chart: the tag flip-trust.imageTag resolves for the fl-client — its pin, else
    # global.image.tag, else flClient.image.tag). The fl-client has no health endpoint, so this is how its
    # build reaches the hub's Connection Status (FLIP#1204). Empty = not reported.
    FL_CLIENT_IMAGE_TAG: str = ""
    # How this trust runs an FL job, reported beside the fl-client's tag (so not sent when FL_CLIENT_IMAGE_TAG is
    # empty): "process" inside the fl-client's container (compose, and the chart by default), or "pods", one pod
    # per job (the chart with NVFLARE job pods). So the hub can later decide whether two jobs may share a net
    # (FLIP#1739).
    FL_CLIENT_JOB_MODE: Literal["process", "pods"] = "process"

    # FL enrolment (FLIP#1851). Off: the FL client's credential comes from the kit and nothing below is
    # read. On: trust-api makes the client's key here, sends the hub its public half and writes what the
    # hub issues to the store the fl-client reads — a directory both mount, or (Helm) one Secret.
    FL_ENROLMENT: bool = False
    FL_BACKEND: str = "nvflare"
    FL_ENROLMENT_STORE: Literal["dir", "k8s-secret"] = "dir"
    FL_ENROLMENT_DIR: str = "/fl-enrolment"
    FL_ENROLMENT_SECRET_NAME: str | None = None

    @field_validator("FL_ENROLMENT", "FL_BACKEND", "FL_ENROLMENT_STORE", "FL_ENROLMENT_DIR", mode="before")
    @classmethod
    def default_when_empty(cls, v: object, info: ValidationInfo) -> object:
        """A kit line left empty (``FL_ENROLMENT=``) means the default, not a boot failure."""
        return cls.model_fields[str(info.field_name)].default if v == "" else v


# Eager load once (for app use)
_settings = Settings()  # type: ignore


# Accessor to allow override in tests
def get_settings() -> Settings:
    """
    Get the application settings.

    Returns:
        Settings: An instance of the Settings class containing configuration values.
    """
    return _settings  # type: ignore
