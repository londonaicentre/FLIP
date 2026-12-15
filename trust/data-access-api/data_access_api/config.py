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

from pydantic import Field, PositiveInt, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from data_access_api.policy import Policy, load_policy

# The shipped disclosure floor. Referenced by both the field default and the empty-string
# coercion validator below, so the two cannot drift apart.
DEFAULT_COHORT_QUERY_THRESHOLD = 10
DEFAULT_COHORT_REFRESH_DAYS = 10
DEFAULT_SNAPSHOT_MAX_BYTES = 536_870_912  # 512 MiB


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

    # Repo-root .env.development; fixed at class definition, not chosen by ENV. A .parent chain, not
    # parents[3]: in the image (/app/<pkg>/config.py) the path is too shallow for the index.
    model_config = SettingsConfigDict(
        env_file=[str(Path(__file__).parent.parent.parent.parent / ".env.development")],
        env_file_encoding="utf-8",
        extra="allow",
    )

    #
    LOG_LEVEL: str = "INFO"

    #
    # Minimum cohort size below which no row-level data or statistics are released. The
    # trust's own disclosure floor: operators may raise it in their kit file, and both
    # row-level routes (/cohort/dataframe, /cohort/accession-ids) enforce it alongside the
    # statistics suppression on /cohort. Raise only: a value below the shipped 10 is rejected
    # and the service refuses to boot (FLIP#870), since 0 would disable every one of those
    # checks and 1 would release a cohort of one patient.
    COHORT_QUERY_THRESHOLD: int = Field(default=DEFAULT_COHORT_QUERY_THRESHOLD, ge=DEFAULT_COHORT_QUERY_THRESHOLD)

    @field_validator("COHORT_QUERY_THRESHOLD", mode="before")
    @classmethod
    def coerce_empty_cohort_query_threshold(cls, v: object) -> object:
        """Treat an empty-string threshold as the default.

        A kit line the operator has left without a value arrives as
        ``COHORT_QUERY_THRESHOLD=""``. pydantic treats a present but
        empty env var as a real override and rejects it against ``int``, which would fail at
        import and take the whole service (and its test collection) down. Same shape as
        ``coerce_empty_env``.
        """
        if v is None or v == "":
            return DEFAULT_COHORT_QUERY_THRESHOLD
        return v

    # Trust governance policy (FLIP#1259). The trust states its runtime access rules in a
    # TOML document instead of having them compiled into this service. Unset means the
    # platform defaults apply, which is today's behaviour byte for byte.
    #
    # Operator-owned (Host-local profile in the kit file), never hub-set: a hub admin able
    # to write a trust's policy would defeat the purpose of having one.
    ACCESS_POLICY_FILE: str = ""

    CACHE_TTL_DAYS: int = 60  # Number of days before cached query results expire
    CACHE_MAX_RESULT_ROWS: PositiveInt = 50_000  # Max rows per cached result; larger results skip caching
    CACHE_MAX_ENTRIES: PositiveInt = 64  # Max number of cached query results

    # Approved-cohort membership store (FLIP#857). Directory where the membership frozen at
    # project approval is persisted, one sub-directory per hub project id — a dedicated bind
    # mount in the compose files. The row-level routes serve ONLY these approved cohorts (a
    # project with no record is refused), so an unset/unwritable directory means no row-level data
    # can be released until the store is fixed — deliberately fail-closed.
    COHORT_SNAPSHOT_DIR: str = ""

    # How old a project's saved cohort rows may be (FLIP#2594, services/cohort_rows.py). Training is served
    # the saved rows until then; the next read queries OMOP again, so a patient who has left OMOP reaches
    # training within this many days. 0 saves nothing: every read queries OMOP.
    COHORT_REFRESH_DAYS: int = Field(default=DEFAULT_COHORT_REFRESH_DAYS, ge=0)

    @field_validator("COHORT_REFRESH_DAYS", mode="before")
    @classmethod
    def coerce_empty_cohort_refresh_days(cls, v: object) -> object:
        """Treat an empty-string interval as the default (same kit-file gotcha as the threshold)."""
        return DEFAULT_COHORT_REFRESH_DAYS if v is None or v == "" else v

    # Hard cap on one serialized membership record, and on one file of the saved copy. A membership over
    # the cap is REFUSED, never truncated — a partial one would silently drop patients from training. A
    # copy over it is not saved, and is served from OMOP.
    SNAPSHOT_MAX_BYTES: PositiveInt = DEFAULT_SNAPSHOT_MAX_BYTES

    @field_validator("SNAPSHOT_MAX_BYTES", mode="before")
    @classmethod
    def coerce_empty_snapshot_max_bytes(cls, v: object) -> object:
        """Treat an empty-string cap as the default (same kit-file gotcha as the threshold)."""
        if v is None or v == "":
            return DEFAULT_SNAPSHOT_MAX_BYTES
        return v

    # Which OMOP backend this trust's data-access-api reads (FLIP#13). Unset or empty means
    # ``postgres``, so a kit carrying only the ``*POSTGRES*`` variables keeps its local omop-db.
    # Each backend reads its own connection settings (db/backend.py). Only the trust sets this:
    # where its OMOP lives is a trust-local fact the hub never sees.
    OMOP_BACKEND: Literal["postgres", "snowflake"] = "postgres"

    @field_validator("OMOP_BACKEND", mode="before")
    @classmethod
    def coerce_empty_omop_backend(cls, v: object) -> object:
        """Treat an empty ``OMOP_BACKEND=`` kit line as the Postgres default."""
        return v or "postgres"

    #
    AES_KEY_BASE64: str

    # Trust-internal service auth — protects the /cohort router from unauthenticated
    # callers on the trust Docker network or via SSM port-forward. trust-api and imaging-api
    # send this key in TRUST_INTERNAL_SERVICE_KEY_HEADER; the fl-client sends a key derived
    # from it, which opens /cohort/dataframe only (utils/internal_auth.py).
    TRUST_INTERNAL_SERVICE_KEY_HEADER: str = "X-Trust-Internal-Service-Key"
    TRUST_INTERNAL_SERVICE_KEY: str = ""


# Eager load once (for app use)
_settings = Settings()  # type: ignore


# Accessor to allow override in tests
def get_settings() -> Settings:
    """
    Get the application settings.

    Returns:
        Settings: An instance of the Settings class containing configuration values.
    """
    return _settings


# Eager load the governance policy once, at import, so an invalid document stops the
# service at startup rather than at the first cohort query (FLIP#1259). Same
# fail-closed stance as the fl-client's site-policy renderer (#851): a policy that
# cannot be understood must not leave the service running under the weaker built-in
# defaults, because the operator believes their rules are in force.
#
# Not wrapped in try/except on purpose. AccessPolicyError propagating out of import is
# exactly the desired behaviour — uvicorn exits non-zero and the container restarts and
# fails again, loudly, instead of serving data under a policy nobody validated.
_policy = load_policy(path=_settings.ACCESS_POLICY_FILE, floor=_settings.COHORT_QUERY_THRESHOLD)


def get_policy() -> Policy | None:
    """
    Get the loaded trust governance policy.

    Returns:
        Policy | None: The validated policy, or ``None`` when the trust has configured
        none — in which case the platform defaults apply and behaviour is unchanged.
    """
    return _policy
