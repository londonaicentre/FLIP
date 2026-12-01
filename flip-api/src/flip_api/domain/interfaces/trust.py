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

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from flip_api.domain.schemas.private import ServiceHealthEntry
from flip_api.domain.schemas.status import DecisionMaker, ProjectStatus, TrustApprovalStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.domain.schemas.users import CognitoUser

# Interfaces


class ITrustStatus(BaseModel):
    """Trust list item with connection status, readable by any authenticated user.

    Backs ``GET /trust`` — the single list-of-trusts endpoint — powering both the
    trust pickers (project staging, cohort query, charts) and the Connection
    Status page (trust table + topology). Every field is benign trust metadata —
    no secrets — so the endpoint is intentionally not admin-gated. Creating a
    trust (``POST /admin/trusts``) stays admin-only.
    """

    id: UUID
    name: str
    code: str | None = None
    region: str | None = None
    # last_heartbeat is surfaced as a string with an explicit UTC marker (Z) so
    # the browser doesn't reinterpret a naive datetime as local time and skew the
    # staleness calc. The DB column is `timestamp without time zone` but the
    # values are written via datetime.now(timezone.utc), so they're already UTC —
    # we just need to tag it on the wire.
    last_heartbeat: str | None = None
    # Projects staged on this trust. It counts every project, so only a caller with CAN_MANAGE_PROJECTS gets it:
    # None for every other caller of this list.
    project_count: int | None = None
    # FL jobs this trust takes part in that are waiting or running (FLIP#1739). They count every
    # project's jobs, so only a hub admin gets them: None for every other caller of this list.
    jobs_queued: int | None = None
    jobs_in_progress: int | None = None
    # Latest per-service health snapshot from the trust's health collector (issue
    # #901). None for trusts on pre-collector trust-api builds. The entries reuse
    # the same ServiceHealthEntry model the heartbeat validated them with on the
    # way in, so the {status, version, response_ms} contract is published in
    # OpenAPI rather than being an opaque JSON blob to generated clients. The
    # roster keys stay free-form `str` — the hub is deliberately roster-agnostic,
    # so a trust can report a new service without a hub deploy.
    # services_updated_at is the hub-stamped receipt time (Z-tagged like
    # last_heartbeat); the UI treats snapshots older than its staleness window as
    # "no data".
    services: dict[str, ServiceHealthEntry] | None = None
    services_updated_at: str | None = None


class ICreateTrust(BaseModel):
    name: str
    code: str = Field(min_length=1, description="Short trust code, e.g. GSTT. Required.")
    region: str | None = None


class ICreatedTrust(BaseModel):
    """Response for POST /admin/trusts.

    Carries no keys: they are minted when the trust's kit is first downloaded (FLIP#1852).

    `fl_kit_slot` is the pre-provisioned FL participant identity assigned to this
    trust from the shared pool. The operator's containers mount the matching
    ``workspace/net-N/services/<fl_kit_slot>/`` provisioned kit dirs; this is the
    name the FL server sees on registration (independent of `name`).
    """

    id: UUID
    name: str
    code: str | None = None
    region: str | None = None
    created_at: datetime | None = None
    fl_kit_slot: str
    fl_kit_slot_number: int


class ITrustKitLastDownload(BaseModel):
    """The most recent download of a trust's kit from the UI."""

    at: datetime
    kind: Literal["full", "update"]
    by: str | None = None  # the downloader's profile name, when they have one


class ITrustKitStatus(BaseModel):
    """Response for GET /trust/{trust_id}/kit: the state of a trust's kit, with no secrets."""

    keys_issued: bool  # False: the next download mints the trust's keys and carries them
    fl_backend: FLBackend
    fl_kit_slot: str | None = None
    download_count: int
    last_download: ITrustKitLastDownload | None = None
    update_available: bool  # the hub-shared values or FL kits moved since the last download


class IRotateTrustKit(BaseModel):
    """Body of POST /trust/{trust_id}/kit/rotate: the trust's code, typed back to confirm."""

    confirm_code: str


class ITrustKitDownload(BaseModel):
    """An encrypted kit and the one copy of its passphrase. Neither is stored on the hub."""

    file_name: str
    kind: Literal["full", "update"]
    passphrase: str
    content_base64: str


class ITrustHealth(BaseModel):
    trust_id: UUID = Field(..., alias="trustId")
    trust_name: str = Field(..., alias="trustName")
    online: bool

    model_config = ConfigDict(
        populate_by_name=True,
    )


class ITrust(BaseModel):
    id: UUID
    name: str
    code: str | None = Field(default=None, description="Short trust code, e.g. GSTT")
    fl_client_endpoint: str | None = Field(default=None, description="FL Client Endpoint URL")


class ICreateImagingProject(BaseModel):
    """Represents a project on the central hub from which an imaging project is created on XNAT."""

    project_id: UUID  # This is the central hub project ID
    trust_id: UUID
    project_name: str  # This is the name of the project on the central hub
    query: str | None = None
    users: list[CognitoUser] = []
    dicom_to_nifti: bool = True


class IPersistCohort(BaseModel):
    """Payload of the approval-time PERSIST_COHORT task (FLIP#857).

    Carries everything the trust needs to freeze the approved cohort: the query of record
    and the hub project id both in the clear (for the trust's own logging/keying) and
    encrypted (what the trust forwards to data-access-api, whose routes take the encrypted
    form — mirroring the cohort-query task).
    """

    project_id: UUID  # This is the central hub project ID
    trust_id: UUID
    encrypted_project_id: str
    query: str
    query_id: UUID | None = None


class ICreatedImagingUser(BaseModel):
    """Represents a user created on XNAT. Used to be called IImageUser in the old repo.

    Carries the AES-encrypted, host-less setup path (an XNAT alias-token link) the new user follows
    to set their own password — never a password. See FLIP-PT-079.
    """

    username: str
    encrypted_setup_path: str
    email: EmailStr


class IAddedImagingUser(BaseModel):
    """Represents an existing XNAT user who was added to an imaging project (no new credentials)."""

    username: str
    email: EmailStr


class ICreatedImagingProject(BaseModel):
    """Represents a project created on XNAT. Used to be called IImageId in the old repo.

    ``created_users`` are the users to invite: accounts the trust created this run, plus existing
    accounts that have never logged in (a lost or expired first invite), which the trust re-invites
    with a fresh set-password path. ``added_users`` are existing accounts that have logged in
    before and only need the added-to-project notice. A user is in exactly one of the two.
    """

    imaging_project_id: UUID
    name: str
    created_users: list[ICreatedImagingUser]
    added_users: list[IAddedImagingUser] = []


class ISesTemplateData(BaseModel):
    """Template data for the XNAT invite email: a host-less setup link, never a password (FLIP-PT-079)."""

    trust_name: str
    project_name: str
    project_id: UUID
    username: str
    setup_path: str


class ISesProjectAccessTemplateData(BaseModel):
    """Template data for notifying existing users they've been added to a project (no password)."""

    trust_name: str
    project_name: str
    project_id: UUID
    username: str


class ITrustCohortCount(BaseModel):
    """A trust's latest cohort-query answer for a project, as its Trust Admin sees it (FLIP#1258)."""

    record_count: int | None = Field(default=None, alias="recordCount")
    # True when the trust withheld a below-threshold count (reported as 0).
    suppressed: bool = False
    error: str | None = None

    model_config = ConfigDict(populate_by_name=True)


class ITrustDecision(BaseModel):
    """A project staged at a trust, with that trust's decision on it — one row of the My Trust page (FLIP#1258)."""

    project_id: UUID = Field(alias="projectId")
    project_name: str = Field(alias="projectName")
    description: str
    owner_name: str | None = Field(default=None, alias="ownerName")
    project_status: ProjectStatus = Field(alias="projectStatus")
    has_imaging: bool = Field(alias="hasImaging")
    staged_at: str | None = Field(default=None, alias="stagedAt")
    query: str | None = None
    # None when the trust never answered the latest cohort query (or the project has none).
    cohort: ITrustCohortCount | None = None
    status: TrustApprovalStatus
    decided_by_name: str | None = Field(default=None, alias="decidedByName")
    decided_at: str | None = Field(default=None, alias="decidedAt")
    decided_as: DecisionMaker | None = Field(default=None, alias="decidedAs")
    # Whether the caller may decide it: the trust's own admin, or a hub admin when the trust has none (FLIP#2177).
    can_decide: bool = Field(default=False, alias="canDecide")

    model_config = ConfigDict(populate_by_name=True)
