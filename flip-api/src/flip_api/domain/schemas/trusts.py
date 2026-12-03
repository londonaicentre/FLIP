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

import re
from datetime import datetime
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from flip_api.domain.schemas.status import DecisionMaker, FLEnrolmentStatus
from flip_api.domain.schemas.types import FLBackend, TrimStr

# ---------------------------------------------------------------------------
# Automatic upgrades (trust auto-upgrade)
# ---------------------------------------------------------------------------

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class UpgradeReportState(StrEnum):
    """What the upgrade agent reports (``POST /trust/upgrade-status``).

    ``STARTING`` claims the lease; ``SUCCEEDED``, ``FAILED`` and ``BLOCKED`` release it.
    """

    STARTING = "STARTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class UpgradeViewState(StrEnum):
    """What My Trust shows for a trust (``GET /trust/{id}/auto-upgrade``)."""

    UP_TO_DATE = "UP_TO_DATE"
    # Nothing to compare: the hub names no release (a sha- build, no override), or the trust reports none.
    NO_TARGET = "NO_TARGET"
    UNKNOWN = "UNKNOWN"
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class UpgradeBlocker(StrEnum):
    """Why an upgrade is waiting (``PENDING``) or blocked (``BLOCKED``).

    Mirrored by flip-ui's ``AutoUpgradeBlocker``.
    """

    # Computed by the hub from the policy it just assembled.
    JOBS_RUNNING = "JOBS_RUNNING"
    OUTSIDE_WINDOW = "OUTSIDE_WINDOW"
    AGENT_OFFLINE = "AGENT_OFFLINE"
    # Reported by the in-cluster agent itself.
    SITE_UNHEALTHY = "SITE_UNHEALTHY"


# The codes the agent may report: its own view of the site, never the hub's job/window findings.
REPORTABLE_BLOCKERS = frozenset({UpgradeBlocker.SITE_UNHEALTHY})


class UpdateTrustStatusSchema(BaseModel):
    fl_client_endpoint: TrimStr = Field(..., description="'fl_client_endpoint' is required")


def _check_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"'{name}' is not a known IANA time zone, e.g. Europe/London") from e
    return name


class AutoUpgradeSettings(BaseModel):
    """What a Trust Admin edits: the switch and the optional maintenance window."""

    model_config = ConfigDict(populate_by_name=True)

    enabled: bool
    window_start: str | None = Field(default=None, alias="windowStart")
    window_end: str | None = Field(default=None, alias="windowEnd")
    timezone: str | None = None

    @model_validator(mode="after")
    def _window_is_whole(self) -> "AutoUpgradeSettings":
        times = (self.window_start, self.window_end)
        if any(t is not None and not _HHMM.match(t) for t in times):
            raise ValueError("The window times must be HH:MM, 24-hour")
        if (self.window_start is None) != (self.window_end is None):
            raise ValueError("Set both the start and the end of the window, or neither")
        if self.window_start is not None and self.window_start == self.window_end:
            raise ValueError("The window must not start and end at the same time")
        if self.window_start is not None and not self.timezone:
            raise ValueError("A window needs the Trust's time zone")
        if self.timezone:
            self.timezone = _check_timezone(self.timezone)
        return self


class AutoUpgradeLastAttempt(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    state: str
    release: str
    at: str
    detail: str | None = None


class AutoUpgradeChange(BaseModel):
    """Who last changed the settings or cleared a failure, as the trust's admin (SITE) or hub support (HUB)."""

    model_config = ConfigDict(populate_by_name=True)

    by: str
    at: str
    acted_as: DecisionMaker = Field(alias="actedAs")


class AutoUpgradeView(BaseModel):
    """A trust's auto-upgrade settings and status as its Trust Admin sees them (``GET /trust/{id}/auto-upgrade``)."""

    model_config = ConfigDict(populate_by_name=True)

    enabled: bool
    target_release: str | None = Field(default=None, alias="targetRelease")
    current_release: str | None = Field(default=None, alias="currentRelease")
    window_start: str | None = Field(default=None, alias="windowStart")
    window_end: str | None = Field(default=None, alias="windowEnd")
    timezone: str | None = None
    state: UpgradeViewState
    blockers: list[UpgradeBlocker] = Field(default_factory=list)
    # The agent's prose for the current blocker, when it sent any: a code like SITE_UNHEALTHY
    # tells an admin a check failed but not which one.
    blocker_detail: str | None = Field(default=None, alias="blockerDetail")
    pending_since: str | None = Field(default=None, alias="pendingSince")
    last_attempt: AutoUpgradeLastAttempt | None = Field(default=None, alias="lastAttempt")
    last_change: AutoUpgradeChange | None = Field(default=None, alias="lastChange")


class AutoUpgradeFleetRow(BaseModel):
    """One row of the Connection page's upgrade column: a trust, and where it stands.

    The same view its Trust Admin sees, plus the identity the fleet table is keyed by — so the column and
    the My Trust card can never disagree about what a state means.
    """

    # snake_case, like the trust list this column sits in (``project_count``, ``last_heartbeat``)
    trust_id: UUID
    name: str
    code: str | None = None
    view: AutoUpgradeView


class UpgradeWindow(BaseModel):
    start: str
    end: str


class UpgradeLease(BaseModel):
    """The lease the upgrade agent holds while it upgrades; absent when none is held."""

    release: str
    expires_at: str


class UpgradePolicy(BaseModel):
    """What the upgrade agent is told on each tick (``GET /trust/upgrade-policy``). snake_case: it is machine-read."""

    enabled: bool
    target_release: str | None
    maintenance_window: UpgradeWindow | None
    timezone: str | None
    is_busy: bool
    lease: UpgradeLease | None
    # A release whose last attempt FAILED and has not been cleared by an operator: never retried.
    failed_release: str | None


class UpgradeStatusInput(BaseModel):
    """What the upgrade agent reports (``POST /trust/upgrade-status``)."""

    state: UpgradeReportState
    release: str = Field(min_length=1, max_length=64)
    # A captured log tail on FAILED, or the human-readable reason on BLOCKED.
    detail: str | None = Field(default=None, max_length=8000)
    # The machine-readable blocker code on BLOCKED (see REPORTABLE_BLOCKERS). Separate from
    # `detail` because the UI keys its wording off the code while `detail` carries the specifics
    # (which health check failed, and why) that no fixed string can express.
    blocker: str | None = Field(default=None, max_length=64)


# ---------------------------------------------------------------------------
# FL enrolment (FLIP#1851). snake_case throughout: trust-api reads the same shapes.
# ---------------------------------------------------------------------------


class FLEnrolmentRenewal(BaseModel):
    """Proof that an NVFLARE renewal comes from the holder of the trust's current key."""

    # The trust's current certificate on each net, ``{"net-1": "<PEM>"}``.
    certificates: dict[str, str]
    # RSASSA-PKCS1-v1_5 SHA-256 by the current private key over the new CSR's PEM bytes, base64.
    signature: str = Field(min_length=1, max_length=4096)


class FLEnrolmentRequest(BaseModel):
    """What a trust posts to enrol an FL key it made itself (``POST /trust/fl-enrolment``)."""

    fl_backend: FLBackend
    # Flower: one OpenSSH public key line. NVFLARE: a certificate signing request, PEM.
    public_material: str = Field(min_length=1, max_length=16384)
    renewal: FLEnrolmentRenewal | None = None


class FLEnrolmentForTrust(BaseModel):
    """A trust's own enrolment, as trust-api reads it."""

    id: UUID
    status: FLEnrolmentStatus
    fl_backend: FLBackend
    fl_name: str
    fingerprint: str
    # NVFLARE, once APPROVED: the certificate issued on each net, and each net's root to compare with the kit's.
    certificates: dict[str, str] | None = None
    root_certificates: dict[str, str] | None = None
    expires_at: datetime | None = None
    # An FL job involving this trust is running: a renewed credential is swapped in only when false.
    busy: bool


class FLEnrolmentView(BaseModel):
    """One enrolment request as an admin sees it: no key material, only its fingerprint."""

    id: UUID
    status: FLEnrolmentStatus
    fl_backend: FLBackend
    fl_name: str
    # None on a PENDING request for every viewer but the trust's own Trust Admin: the hub admin who approves
    # it must type the fingerprint the trust's operator reads out, not copy it from here.
    fingerprint: str | None
    requested_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None  # the approving admin's email; None for a renewal or a deleted user
    expires_at: datetime | None = None


class FLEnrolmentState(BaseModel):
    """A trust's enrolment for its card: the key in use, and a request awaiting a decision."""

    current: FLEnrolmentView | None = None
    pending: FLEnrolmentView | None = None


class FLEnrolmentApproval(BaseModel):
    """Body of the approve route: the fingerprint the admin read from the trust's operator."""

    fingerprint: str
