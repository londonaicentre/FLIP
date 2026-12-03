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

from datetime import datetime, timezone
from typing import Annotated, Optional
from uuid import UUID, uuid4

from sqlalchemy import Column, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlmodel import Field, Relationship, SQLModel

from flip_api.domain.schemas.actions import ModelAuditAction, ProjectAuditAction, TrustAuditAction
from flip_api.domain.schemas.file import FileUploadStatus
from flip_api.domain.schemas.status import (
    DecisionMaker,
    FLEnrolmentStatus,
    JobStatus,
    ModelStatus,
    NetStatus,
    ProjectStatus,
    TaskStatus,
    TaskType,
    TrustApprovalStatus,
    TrustIntersectStatus,
    XNATImageStatus,
)
from flip_api.domain.schemas.types import FLBackend
from flip_api.utils.constants import DEFAULT_X_AXIS_LABEL


# Tables
class FLNets(SQLModel, table=True):
    __tablename__ = "fl_nets"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(unique=True)
    endpoint: str = Field(unique=True)
    # FL backend ("nvflare"/"flower") this net runs. Set at seed time from FL_BACKEND
    # (seed_fl_nets) and canonical — never reconciled at runtime. A framework switch happens by
    # re-seeding (make restart-fl recreates flip-api). Non-null: every net has a declared backend
    # from creation. Mapped like the other enum columns (status, task_type, ...): SQLModel infers a
    # SQLAlchemy Enum column from FLBackend, so the DB persists the member name and reads return a
    # real FLBackend member. FLBackend is the one column whose member name (FLARE) differs from its
    # lowercase value (nvflare), so the DB stores the uppercase name while env/JSON/S3 use the value.
    fl_backend: FLBackend = Field(nullable=False)

    schedulers: list["FLScheduler"] = Relationship(back_populates="net")


class FLScheduler(SQLModel, table=True):
    __tablename__ = "fl_scheduler"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    net_id: UUID = Field(foreign_key="fl_nets.id")
    status: NetStatus = Field(default=NetStatus.AVAILABLE)
    job_id: UUID | None = Field(default=None, foreign_key="fl_job.id")

    job: Optional["FLJob"] = Relationship(back_populates="scheduler")
    net: Optional["FLNets"] = Relationship(back_populates="schedulers")


class FLJobTrust(SQLModel, table=True):
    """Many-to-many link between FLJob and Trust: the trusts selected for a training run."""

    __tablename__ = "fl_job_trust"  # type: ignore
    fl_job_id: UUID = Field(foreign_key="fl_job.id", primary_key=True)
    trust_id: UUID = Field(foreign_key="trust.id", primary_key=True)


class FLJob(SQLModel, table=True):
    __tablename__ = "fl_job"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    model_id: UUID = Field(foreign_key="model.id")
    status: JobStatus = Field(default=JobStatus.QUEUED)
    created: Annotated[datetime, Field(default_factory=datetime.utcnow)]
    started: datetime | None = Field(default=None)
    completed: datetime | None = Field(default=None)
    # FL-backend-assigned job identifier, treated as an opaque string the hub never parses (it only persists
    # and equality-matches it). Format varies by backend: a UUID-like string for FLARE, a stringified
    # integer run-id for Flower. NULL until the job is submitted to the backend (see fl_service.submit_job).
    # Distinct from `id` above, which is the hub's own UUID primary key for the job record.
    fl_backend_job_id: str | None = None
    # The researcher's GPU override for this run, per trust (FLIP#70). NULL = no override: the job's
    # meta.json resource_spec, or the fl-api default, applies.
    num_gpus: int | None = None
    # SHA-256 of the credential minted when the job is dispatched; its FL server presents the plaintext on
    # every callback about the model (auth/job_callback.py). NULL until then.
    credential_hash: str | None = None

    scheduler: Optional["FLScheduler"] = Relationship(back_populates="job")
    trusts: list["Trust"] = Relationship(link_model=FLJobTrust)


class FLMetrics(SQLModel, table=True):
    __tablename__ = "fl_metrics"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    # The trust this metric is attributed to (its id). fl_client_name is the raw
    # FL client identity as reported by the FL server (FL kit slot for FLARE,
    # SUPERNODE_NAME for Flower), kept for traceability.
    trust: UUID = Field(foreign_key="trust.id")
    fl_client_name: str = Field()
    model_id: UUID = Field(foreign_key="model.id")
    # Provenance: the FL global round the metric was reported in — always the true round, never
    # overridden. The plot coordinate is the (x_label, x_value) pair below — see FLIP#148.
    global_round: int = Field()
    # The x-coordinate this metric is plotted at; defaults to the global round (backfilled by the
    # ingest schema when the sender omits it).
    x_value: float = Field()
    # Label naming the x-axis this metric is plotted against (e.g. "epoch"). Defaults to the FL global
    # round axis. A plot's identity is the pair (label, x_label), so the same metric logged against
    # different x-labels renders as separate plots — see FLIP#148.
    x_label: str = Field(default=DEFAULT_X_AXIS_LABEL)
    timestamp: datetime | None = Field(default_factory=datetime.utcnow)
    label: str = Field()
    result: float = Field()


class FLLogs(SQLModel, table=True):
    __tablename__ = "fl_logs"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    model_id: UUID = Field(foreign_key="model.id")
    log_date: Annotated[datetime | None, Field(default_factory=datetime.utcnow)]
    success: bool = Field()
    # Set only for logs reported by an FL client; None for model-level (hub) logs.
    trust: UUID | None = Field(default=None, foreign_key="trust.id")
    fl_client_name: str | None = Field(default=None)
    # Free display/exception text. Null for typed event rows, whose text is
    # composed at serve time by log_rendering.render_log so wording changes
    # never require an FL-image rebuild. The log-XOR-event shape is enforced at
    # the Pydantic ingest boundary only — a DB CHECK constraint was considered
    # and deliberately deferred — so internal add_log callers must supply
    # exactly one of log/event_type (an all-NULL row renders as an empty line).
    log: str | None = Field(default=None)
    # Typed events (FLLogEvent values): round progress reported by the FL layer,
    # plus hub-emitted rows (QUEUE_POSITION). Stored as plain text — not a native
    # PG enum — so extending the vocabulary never needs an ALTER TYPE migration.
    # Event-specific facts (total_rounds, size_bytes, returned/expected) live in
    # the JSONB details column; global_round is first-class so round-scoped
    # queries can filter and order on it without reaching into the JSONB. All
    # three are null on legacy free-text rows.
    event_type: str | None = Field(default=None)
    global_round: int | None = Field(default=None)
    details: dict | None = Field(default=None, sa_column=Column("details", JSONB, nullable=True))


class Model(SQLModel, table=True):
    __tablename__ = "model"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field()
    description: str = Field()
    status: ModelStatus = Field()
    deleted: bool = Field(default=False)
    project_id: UUID | None = Field(default=None, foreign_key="projects.id")
    owner_id: UUID = Field()
    creation_timestamp: Annotated[datetime, Field(default_factory=datetime.utcnow)]


class ModelTrustIntersect(SQLModel, table=True):
    __tablename__ = "model_trust_intersect"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    status: TrustIntersectStatus = Field()
    model_id: UUID | None = Field(default=None, foreign_key="model.id")
    trust_id: UUID | None = Field(default=None, foreign_key="trust.id")
    fl_client_endpoint: str | None = Field(default=None)


class ModelsAudit(SQLModel, table=True):
    # `user_id` is nullable because audit rows from background status
    # transitions (fl_scheduler) have no end-user context. Endpoint-driven
    # transitions still record the caller.
    __tablename__ = "models_audit"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    model_id: UUID | None = Field(default=None, foreign_key="model.id", index=True)
    action: ModelAuditAction = Field()
    user_id: UUID | None = Field(default=None)
    audit_date: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]


class ProjectTrustIntersect(SQLModel, table=True):
    __tablename__ = "project_trust_intersect"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    project_id: UUID | None = Field(default=None, foreign_key="projects.id", index=True)
    trust_id: UUID | None = Field(default=None, foreign_key="trust.id", index=True)
    status: TrustApprovalStatus = Field(default=TrustApprovalStatus.PENDING)
    # Who made the current decision, and when. Both NULL while PENDING. `decided_by` is also NULL on
    # approvals made before decisions were attributed (FLIP#1318): the approver was never recorded.
    decided_by: UUID | None = Field(default=None)
    decided_at: datetime | None = Field(default=None)
    # HUB when the hub admin decided (the trust had no Trust Admin), SITE when the trust's own Trust Admin did
    # (FLIP#1258). NULL while PENDING.
    decided_as: DecisionMaker | None = Field(default=None)


class Projects(SQLModel, table=True):
    __tablename__ = "projects"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field()
    description: str = Field()
    owner_id: UUID = Field()
    deleted: bool = Field(default=False)
    creation_timestamp: Annotated[datetime, Field(default_factory=datetime.utcnow)]
    status: ProjectStatus = Field(default=ProjectStatus.UNSTAGED)
    dicom_to_nifti: bool = Field(default=True)
    # Creation-time and immutable, like dicom_to_nifti. False = tabular-only cohort: the hub skips the
    # imaging stage entirely (no CREATE_IMAGING fan-out, no XNAT project, no accession-ids call). FLIP#1071.
    has_imaging: bool = Field(default=True)


class ProjectsAudit(SQLModel, table=True):
    __tablename__ = "projects_audit"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    project_id: UUID | None = Field(default=None, foreign_key="projects.id", index=True)
    action: ProjectAuditAction = Field()
    user_id: UUID = Field()
    # The trust a per-trust decision (APPROVE_TRUST / DECLINE_TRUST) was made for; NULL on
    # project-wide actions. No foreign key, so the record outlives a deleted trust.
    trust_id: UUID | None = Field(default=None)
    audit_date: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]


class ProjectUserAccess(SQLModel, table=True):
    __tablename__ = "project_user_access"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    project_id: UUID | None = Field(default=None, foreign_key="projects.id")
    user_id: UUID = Field()


class Queries(SQLModel, table=True):
    __tablename__ = "queries"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field()
    query: str = Field()
    created: Annotated[datetime, Field(default_factory=datetime.utcnow)]
    # Logical FK to user_profile.user_id (not a DB-level FK). Set from the
    # authenticated caller on every cohort-query insert.
    created_by: UUID = Field(index=True)
    project_id: UUID | None = Field(default=None, foreign_key="projects.id", index=True)
    # Trust UUIDs the query was dispatched to at submit time. Canonical
    # "queried trusts" set — includes trusts that later errored or never
    # responded, so the per-trust UI can still render them (as error chips
    # or "running" respectively). Empty list until the query is submitted;
    # submit_cohort_query overwrites it with the dispatched set.
    queried_trust_ids: list[UUID] = Field(
        default_factory=list,
        sa_column=Column("queried_trust_ids", ARRAY(PG_UUID(as_uuid=True)), nullable=False),
    )


class QueryResult(SQLModel, table=True):
    __tablename__ = "query_result"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    query_id: UUID = Field(default=None, foreign_key="queries.id")
    trust_id: UUID | None = Field(default=None, foreign_key="trust.id")
    data: str = Field()


class QueryStats(SQLModel, table=True):
    __tablename__ = "query_stats"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    stats: str = Field()
    stats_received: Annotated[datetime, Field(default_factory=datetime.utcnow)]
    # One aggregate row per query. The serialization lock in _aggregate_and_save_results
    # already prevents concurrent inserts; the UNIQUE constraint is a DB-level backstop so a
    # duplicate can never be created silently (a duplicate would let the read path pick an
    # arbitrary row). Non-nullable on purpose: every aggregate belongs to a query (the only
    # writer always sets it), and Postgres treats NULLs as distinct under UNIQUE — a nullable
    # FK would let multiple NULL-query_id rows slip past the constraint, so the invariant is
    # only fully encoded when the column is NOT NULL. See issue #579.
    query_id: UUID = Field(foreign_key="queries.id", unique=True)


class SiteBanner(SQLModel, table=True):
    __tablename__ = "site_banner"  # type: ignore
    id: int = Field(default=1, primary_key=True)
    message: str
    link: str | None = None
    enabled: bool


class SiteConfig(SQLModel, table=True):
    __tablename__ = "site_config"  # type: ignore
    key: str = Field(primary_key=True, index=True)
    value: bool


class Trust(SQLModel, table=True):
    __tablename__ = "trust"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field()
    last_heartbeat: datetime | None = Field(default=None)
    # Added for issue #506 — the `trust` table is the sole trust registry.
    # `code` is the short display label (e.g. "GSTT"); `region` is the NHS
    # region/geography (e.g. "London"). Both stay nullable because they are
    # optional inputs to register_trust. `api_key_hash` is the SHA-256 of the
    # trust's API key. It is NULL for a trust added from the UI until its kit is
    # first downloaded, which is when the keys are minted (FLIP#1852); until then
    # the trust cannot authenticate. The deploy CLI mints at registration.
    #
    # `created_at` is always set (register_trust stamps it).
    code: str | None = Field(default=None)
    region: str | None = Field(default=None)
    api_key_hash: str | None = Field(default=None)
    # Staged key rotation (FLIP#1714). `rotate_trust_keys` stores the new key's hash here and the
    # hub accepts either hash, so a site keeps working while its new kit is delivered. The first
    # request authenticated with the pending key promotes it into `api_key_hash` (the old key is
    # refused from then on); past `pending_api_key_expires_at` an unused pending key is dropped and
    # the live key carries on. Both NULL when no rotation is in flight.
    pending_api_key_hash: str | None = Field(default=None)
    pending_api_key_expires_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Latest per-service health snapshot reported by the trust's health collector on
    # the heartbeat (issue #901). Validated at the API boundary (TrustHeartbeatInput)
    # and stored verbatim; `services_health_at` is stamped server-side on receipt —
    # the payload's own collected_at is never trusted for staleness. Both stay NULL
    # for trusts running pre-collector trust-api builds.
    services_health: dict | None = Field(default=None, sa_column=Column("services_health", JSONB, nullable=True))
    services_health_at: datetime | None = Field(default=None)
    # Automatic upgrades (trust auto-upgrade). `auto_upgrade_enabled` is the Trust Admin's switch and defaults OFF:
    # existing trusts are grandfathered, the install step turns it on. The window is trust-local wall-clock time
    # ("HH:MM", both set or both NULL) in an IANA `auto_upgrade_timezone`; start > end is an overnight window.
    auto_upgrade_enabled: bool = Field(default=False, sa_column_kwargs={"server_default": text("false")})
    auto_upgrade_window_start: str | None = Field(default=None)
    auto_upgrade_window_end: str | None = Field(default=None)
    auto_upgrade_timezone: str | None = Field(default=None)
    # Who last changed those settings or cleared a failure, when, and as whom: the trust's own admin (SITE) or hub
    # support (HUB) (FLIP#2177). My Trust names them, so a trust sees what support changed.
    auto_upgrade_changed_by: UUID | None = Field(default=None)
    auto_upgrade_changed_at: datetime | None = Field(default=None)
    auto_upgrade_changed_as: DecisionMaker | None = Field(default=None)
    # The lease the upgrade agent claims before it recreates anything: while `upgrade_lease_expires_at` is in the
    # future the scheduler assigns no job to this trust. It expires by itself so a dead agent cannot wedge a trust.
    upgrade_lease_expires_at: datetime | None = Field(default=None)
    upgrade_lease_release: str | None = Field(default=None)
    # The last attempt. A FAILED one stays until an operator clears it, and blocks a retry of that release.
    last_upgrade_state: str | None = Field(default=None)
    last_upgrade_release: str | None = Field(default=None)
    last_upgrade_at: datetime | None = Field(default=None)
    last_upgrade_detail: str | None = Field(default=None, sa_column=Column("last_upgrade_detail", Text, nullable=True))
    # Last time the upgrade agent asked for its policy, and the reason it last reported for not acting (e.g. an
    # unhealthy site). Both are advisory and age out: the hub only shows them while fresh.
    upgrade_agent_seen_at: datetime | None = Field(default=None)
    upgrade_blocker: str | None = Field(default=None)
    # Why, in the agent's words (which AES key, which dead task): the code alone cannot say.
    upgrade_blocker_detail: str | None = Field(
        default=None, sa_column=Column("upgrade_blocker_detail", Text, nullable=True)
    )
    upgrade_blocker_at: datetime | None = Field(default=None)
    # When the agent first saw this trust behind the hub's release; cleared once it has caught up.
    upgrade_pending_since: datetime | None = Field(default=None)


class TrustsAudit(SQLModel, table=True):
    """Audit log for trust-registry mutations (register / delete).

    Captures lifecycle events on `trust`: admin-UI `POST /admin/trusts`,
    deploy-CLI `register_trust.py`, and deploy-CLI `delete_trust.py`. Rows
    survive a hard delete of the underlying trust — `trust_id` is a bare
    UUID with NO foreign key, so the audit row remains queryable after the
    `trust` row is gone (delete_trust.py hard-deletes; an FK would either
    block that delete or null this column out).

    `modified_by_user_id` is nullable because the deploy-CLI path runs on
    a bastion under operator IAM, not an authenticated FLIP user: both
    `register_trust.py` and `delete_trust.py` write NULL. The UI path
    (`admin_create_trust`) stamps the Cognito sub of the authenticated
    admin.

    `trust_name` is denormalised here on purpose: it lets audit queries
    show a human-readable name long after the trust row was hard-deleted.
    """

    __tablename__ = "trusts_audit"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    trust_id: UUID = Field(index=True)
    trust_name: str = Field()
    action: TrustAuditAction = Field()
    modified_by_user_id: UUID | None = Field(default=None)
    # The user an ADMIN_ADDED / ADMIN_REMOVED row is about (the new or former Trust Admin); NULL on registry
    # events. modified_by_user_id stays the admin who made the change.
    subject_user_id: UUID | None = Field(default=None)
    # What a KIT_DOWNLOADED row handed over (FLIP#1852): its kind and a digest of the hub-shared values, never
    # a secret. NULL on every other action.
    detail: dict | None = Field(default=None, sa_column=Column("detail", JSONB, nullable=True))
    audit_date: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]


class FLKitSlot(SQLModel, table=True):
    """Pool of pre-provisioned FL participant kits the hub assigns to joining trusts.

    Decouples the hub-side trust identity (``Trust.name``, arbitrary admin-chosen) from
    the FL participant identity (the CN baked into the kit's cert at provisioning time).
    Operators get matching ``services/<slot_name>/`` dirs on every net's workspace —
    one global slot row covers all nets, so the assignment doesn't need a net_id column.

    Lifecycle: rows are seeded at boot from the resolved slot names (one per
    pre-provisioned FL kit slot; ``resolve_fl_kit_slot_names`` — the complete kits (NVFLARE)
    or SuperNode key pairs (Flower) in S3 in production,
    the ``FL_KIT_SLOT_NAMES`` env var in dev) and added to, never deleted, from the same source
    at every registration. ``POST /admin/trusts`` claims the next ``assigned_to_trust_id IS NULL``
    row the source still names, in the same transaction as the trust insert.
    """

    __tablename__ = "fl_kit_slot"  # type: ignore
    slot_name: str = Field(primary_key=True)
    slot_number: int = Field()
    assigned_to_trust_id: UUID | None = Field(default=None, foreign_key="trust.id", index=True)
    assigned_at: datetime | None = Field(default=None)


class FLEnrolment(SQLModel, table=True):
    """A trust's request to enrol an FL key it made itself, and what the hub decided (FLIP#1851).

    The hub only ever holds the public half: a SuperNode public key (Flower) or a certificate signing
    request (NVFLARE). A hub admin approves a first enrolment against ``fingerprint``; an NVFLARE renewal,
    proven with the trust's current certificate, is approved with ``decided_by_user_id`` NULL.
    """

    __tablename__ = "fl_enrolment"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    trust_id: UUID = Field(foreign_key="trust.id", index=True)
    fl_backend: FLBackend = Field()
    public_material: str = Field(sa_column=Column("public_material", Text, nullable=False))
    # SHA-256 of the public key (DER SubjectPublicKeyInfo), base64: what the admin compares with the operator.
    fingerprint: str = Field(index=True)
    status: FLEnrolmentStatus = Field(default=FLEnrolmentStatus.PENDING)
    requested_at: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]
    decided_by_user_id: UUID | None = Field(default=None)
    decided_at: datetime | None = Field(default=None)
    # NVFLARE only: the certificate issued on each FL net, ``{"net-1": "<PEM>"}``, and when they expire.
    certificates: dict | None = Field(default=None, sa_column=Column("certificates", JSONB, nullable=True))
    expires_at: datetime | None = Field(default=None)


class TrustTask(SQLModel, table=True):
    __tablename__ = "trust_task"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    trust_id: UUID = Field(foreign_key="trust.id", index=True)
    task_type: TaskType = Field()
    payload: str = Field()  # JSON-serialized task data
    # The query this task belongs to, when the task type is COHORT_QUERY.
    # Lets the cohort-results UI distinguish "task still queued, trust hasn't
    # polled yet" (PENDING) from "trust is processing" (IN_PROGRESS) without
    # JSON-searching the payload. Nullable + no FK — other task types don't
    # belong to a query, and tasks created before this column existed have NULL.
    query_id: UUID | None = Field(default=None, index=True)
    status: TaskStatus = Field(default=TaskStatus.PENDING)
    result: str | None = Field(default=None)  # JSON-serialized result data
    needs_post_processing: bool = Field(default=False)
    retry_count: int = Field(default=0)  # Number of times this task has been retried via stale recovery
    created_at: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]
    updated_at: datetime | None = Field(default=None)


class UploadedFiles(SQLModel, table=True):
    __tablename__ = "uploaded_files"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field()
    status: FileUploadStatus = Field()
    size: float = Field()
    type: str = Field()
    tag: str | None = Field(default=None)
    model_id: UUID | None = Field(default=None, foreign_key="model.id")
    # Last status/metadata write. The malware-scan sweep uses this to pick out
    # SCANNING rows old enough to be orphans (app restart mid-reconcile) while
    # leaving fresh in-flight reconciles alone. Nullable — rows predate the column.
    updated_at: datetime | None = Field(default=None)
    # Advisory Bandit findings for .py uploads (#877, GHSA-8465) — a list of
    # {test_id, issue_text, severity, confidence, line_number} dicts. Written
    # unconditionally on every Bandit run, so `[]` ("scanned, nothing found")
    # stays distinguishable from `NULL` ("never scanned" — not Python, or a
    # row that predates this column). Never gates promotion: unlike the
    # picklescan verdict above, this never turns into an INFECTED/ERROR
    # status. Purely a signal for whoever next opens the model's file list.
    bandit_findings: list[dict] | None = Field(default=None, sa_column=Column("bandit_findings", JSONB, nullable=True))


class XNATProjectStatus(SQLModel, table=True):
    __tablename__ = "xnat_project_status"  # type: ignore
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    xnat_project_id: UUID = Field()
    project_id: UUID | None = Field(default=None, foreign_key="projects.id")
    trust_id: UUID | None = Field(default=None, foreign_key="trust.id")
    retrieve_image_status: XNATImageStatus = Field()
    query_at_creation: UUID | None = Field(default=None)
    last_reimport: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]
    reimport_count: int = Field(default=0)


# One audit row per (project, trust); the snapshot upsert conflicts on it.
COHORT_SNAPSHOT_STATUS_UNIQUE = "uq_cohort_snapshot_status_project_trust"


class CohortSnapshotStatus(SQLModel, table=True):
    """The hub's per-trust record of the cohort membership frozen at approval (FLIP#857).

    Aggregates only — the hub never sees a row of the cohort. Written by the PERSIST_COHORT
    task's post-processing from the trust's snapshot response; one row per (project, trust),
    enforced by a unique constraint and updated in place when the snapshot is re-queued. The row holds the
    approval-time facts: the frozen membership bounds who the project trains on at that trust
    (it can shrink as patients opt out, never grow), but their records are read live, so
    ``row_count`` is not the live count and can be exceeded. ``approved_record_count`` is the
    count the project was staged/approved on (from the aggregated cohort statistics); a
    mismatch with ``row_count`` means the live cohort drifted between submission and approval,
    and is logged as a warning when the row is written — surfaced, never silently adopted.
    """

    __tablename__ = "cohort_snapshot_status"  # type: ignore
    __table_args__ = (UniqueConstraint("project_id", "trust_id", name=COHORT_SNAPSHOT_STATUS_UNIQUE),)
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    project_id: UUID = Field(foreign_key="projects.id")
    trust_id: UUID = Field(foreign_key="trust.id")
    # Which Queries row was frozen — the missing link #857 calls out.
    query_id: UUID | None = Field(default=None)
    row_count: int = Field()
    approved_record_count: int | None = Field(default=None)
    # False = the frozen cohort holds no accession id (no accession_id column, or NULL on every row):
    # there is no imaging to pull.
    has_accessions: bool = Field(default=False)
    query_hash: str | None = Field(default=None)
    snapshot_at: datetime = Field()
    created_at: Annotated[datetime, Field(default_factory=lambda: datetime.now(timezone.utc))]
