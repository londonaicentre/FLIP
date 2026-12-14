# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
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

"""Automatic upgrades of a trust: policy, lease, and the status the portal shows.

The hub owns the switch, the target release and the idle decision; the agent on the trust host owns execution
(see ``docs/source/sys-admin/admin-trust-auto-upgrade.rst``). Everything here is plain functions over a ``Session``
so the routers stay thin and the rules are testable without HTTP.
"""

import re
from datetime import datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlmodel import Session, col, select

from flip_api.config import get_settings
from flip_api.db.models.main_models import FLJob, FLJobTrust, Trust
from flip_api.db.models.user_models import UserProfile
from flip_api.domain.schemas.status import DecisionMaker, JobStatus
from flip_api.domain.schemas.trusts import (
    REPORTABLE_BLOCKERS,
    AutoUpgradeChange,
    AutoUpgradeLastAttempt,
    AutoUpgradeSettings,
    AutoUpgradeView,
    UpgradeBlocker,
    UpgradeLease,
    UpgradePolicy,
    UpgradeReportState,
    UpgradeStatusInput,
    UpgradeViewState,
    UpgradeWindow,
)
from flip_api.private_services.upgrade_notifications import notify_upgrade_finished, notify_upgrade_started
from flip_api.utils.logger import logger
from flip_api.utils.user_roles import profile_display_name
from flip_api.utils.version import build_identity

# A claim that is never finished (the host died) frees the trust after this long.
LEASE_TTL = timedelta(hours=2)
# The agent ticks hourly; two missed ticks and a bit of slack means it is not running.
AGENT_STALE_AFTER = timedelta(hours=3)

# Blocker codes shown in the portal live in the schema (UpgradeBlocker), so the wire type, the view
# and the agent's permitted set cannot drift apart.

# Only an immutable CI tag is comparable between the hub and a trust (mirrors flip-ui's isImageTag).
_IMAGE_TAG = re.compile(r"^v\d+\.\d+\.\d+([-.][0-9A-Za-z.-]+)?$")
# An unattended upgrade only ever moves to a stable release: a hub on a release candidate offers nothing.
_STABLE_RELEASE = re.compile(r"^v\d+\.\d+\.\d+$")


def _now() -> datetime:
    """Naive UTC, the convention of the ``trust`` table's timestamp columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="milliseconds") + "Z" if value else None


def target_release() -> str | None:
    """The release a trust upgrades to, or ``None`` for "none".

    ``AUTO_UPGRADE_TARGET_RELEASE`` wins when the hub operator sets it (validated at boot as a stable
    ``vX.Y.Z``, or on staging a candidate ``vX.Y.Z-dev.N``): that is how staging, whose hub runs ``sha-``
    builds, exercises the feature before production, and how a release is held back. Otherwise it is
    the release this hub runs, and only if that is a stable release tag: a ``sha-`` build or a local
    build names no release a site can
    check out, and a release candidate (``vX.Y.Z-rc.N``) is not something to move a site to unattended.
    """
    override = get_settings().AUTO_UPGRADE_TARGET_RELEASE
    if override:
        return override
    identity = build_identity()
    return identity if identity and _STABLE_RELEASE.match(identity) else None


def current_release(trust: Trust) -> str | None:
    """The release the trust runs, from the trust-api version in its last health snapshot."""
    services = trust.services_health or {}
    entry = services.get("trust-api") if isinstance(services, dict) else None
    version = entry.get("version") if isinstance(entry, dict) else None
    return version if isinstance(version, str) and _IMAGE_TAG.match(version) else None


def is_busy(trust_id: UUID, db: Session) -> bool:
    """True while a training job that involves this trust is running (queued jobs, imaging and cohorts do not count)."""
    running = db.exec(
        select(FLJob.id)
        .join(FLJobTrust, col(FLJobTrust.fl_job_id) == col(FLJob.id))
        .where(FLJobTrust.trust_id == trust_id)
        .where(FLJob.status == JobStatus.IN_PROGRESS)
        .limit(1)
    ).first()
    return running is not None


def lease_active(trust: Trust, now: datetime | None = None) -> bool:
    """True while the trust's upgrade lease is held and has not expired."""
    return trust.upgrade_lease_expires_at is not None and trust.upgrade_lease_expires_at > (now or _now())


def in_window(now: datetime, start: str | None, end: str | None, tz_name: str | None) -> bool:
    """Whether ``now`` (naive UTC) falls inside the trust-local window; no window means always.

    ``start > end`` is an overnight window (22:00-04:00). Evaluated in the trust's own zone so it follows
    daylight saving time.
    """
    if not (start and end and tz_name):
        return True
    local = now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz_name)).time().replace(second=0, microsecond=0)
    s, e = time.fromisoformat(start), time.fromisoformat(end)
    return s <= local < e if s < e else (local >= s or local < e)


def _is_stale(moment: datetime | None, now: datetime) -> bool:
    return moment is None or now - moment > AGENT_STALE_AFTER


def failed_release(trust: Trust) -> str | None:
    """The release whose last attempt FAILED and has not been cleared by an operator."""
    return trust.last_upgrade_release if trust.last_upgrade_state == UpgradeReportState.FAILED else None


def note_agent_tick(trust: Trust, db: Session) -> None:
    """Record that the agent asked for its policy, and when the trust first fell behind the hub."""
    now = _now()
    trust.upgrade_agent_seen_at = now
    target, current = target_release(), current_release(trust)
    if target and current and current != target:
        trust.upgrade_pending_since = trust.upgrade_pending_since or now
    else:
        trust.upgrade_pending_since = None
    db.add(trust)
    db.commit()


def policy_for_agent(trust: Trust, db: Session) -> UpgradePolicy:
    """What the upgrade agent is told on each tick."""
    window = (
        UpgradeWindow(start=trust.auto_upgrade_window_start, end=trust.auto_upgrade_window_end)
        if trust.auto_upgrade_window_start and trust.auto_upgrade_window_end
        else None
    )
    now = _now()
    lease = (
        UpgradeLease(release=trust.upgrade_lease_release or "", expires_at=_iso(trust.upgrade_lease_expires_at) or "")
        if lease_active(trust, now)
        else None
    )
    return UpgradePolicy(
        enabled=trust.auto_upgrade_enabled,
        target_release=target_release(),
        maintenance_window=window,
        timezone=trust.auto_upgrade_timezone,
        is_busy=is_busy(trust.id, db),
        lease=lease,
        failed_release=failed_release(trust),
    )


def fleet(db: Session) -> list[tuple[Trust, AutoUpgradeView]]:
    """Every trust with its upgrade view, ordered by name — one row of the Connection page's column each.

    Deliberately the same ``view_for_admin`` the My Trust card calls rather than a cheaper projection: the
    two are shown side by side by the same people, and a second way of deciding what "failed" means would
    drift from the first. The cost is a few small queries per trust, on a page that already polls.
    """
    trusts = list(db.exec(select(Trust).order_by(col(Trust.name))).all())
    names = changer_names(trusts, db)
    return [(trust, view_for_admin(trust, db, names)) for trust in trusts]


def view_for_admin(trust: Trust, db: Session, names: dict[UUID, str] | None = None) -> AutoUpgradeView:
    """The settings and status the My Trust card shows."""
    now = _now()
    target, current = target_release(), current_release(trust)
    behind = bool(target and current and current != target)
    failed = failed_release(trust)

    blockers: list[UpgradeBlocker] = []
    blocker_detail: str | None = None
    if lease_active(trust, now):
        state = UpgradeViewState.IN_PROGRESS
    elif failed is not None:
        state = UpgradeViewState.FAILED
    elif target is None:
        state = UpgradeViewState.NO_TARGET
    elif current is None:
        state = UpgradeViewState.UNKNOWN
    elif behind:
        state = UpgradeViewState.PENDING
        if trust.auto_upgrade_enabled:
            if is_busy(trust.id, db):
                blockers.append(UpgradeBlocker.JOBS_RUNNING)
            if not in_window(
                now, trust.auto_upgrade_window_start, trust.auto_upgrade_window_end, trust.auto_upgrade_timezone
            ):
                blockers.append(UpgradeBlocker.OUTSIDE_WINDOW)
            # The agent's own finding (SITE_UNHEALTHY), recorded by record_status.
            if trust.upgrade_blocker and not _is_stale(trust.upgrade_blocker_at, now):
                # The column is a plain string; only a code the UI knows can be rendered.
                if trust.upgrade_blocker in REPORTABLE_BLOCKERS:
                    blockers.append(UpgradeBlocker(trust.upgrade_blocker))
                    blocker_detail = trust.upgrade_blocker_detail
            if _is_stale(trust.upgrade_agent_seen_at, now):
                blockers.append(UpgradeBlocker.AGENT_OFFLINE)
    elif trust.last_upgrade_state == UpgradeReportState.SUCCEEDED and trust.last_upgrade_release == current:
        state = UpgradeViewState.SUCCEEDED
    else:
        state = UpgradeViewState.UP_TO_DATE

    last = (
        AutoUpgradeLastAttempt(
            state=trust.last_upgrade_state,
            release=trust.last_upgrade_release or "",
            at=_iso(trust.last_upgrade_at) or "",
            detail=trust.last_upgrade_detail if trust.last_upgrade_state == UpgradeReportState.FAILED else None,
        )
        if (
            trust.last_upgrade_state in (UpgradeReportState.SUCCEEDED, UpgradeReportState.FAILED)
            and trust.last_upgrade_at
        )
        else None
    )
    return AutoUpgradeView(
        enabled=trust.auto_upgrade_enabled,
        agent_seen=trust.upgrade_agent_seen_at is not None,
        target_release=target,
        current_release=current,
        window_start=trust.auto_upgrade_window_start,
        window_end=trust.auto_upgrade_window_end,
        timezone=trust.auto_upgrade_timezone,
        state=state,
        blockers=blockers,
        blocker_detail=blocker_detail,
        pending_since=_iso(trust.upgrade_pending_since) if behind else None,
        last_attempt=last,
        last_change=_last_change(trust, changer_names([trust], db) if names is None else names),
    )  # type: ignore[call-arg]


def changer_names(trusts: list[Trust], db: Session) -> dict[UUID, str]:
    """The names history shows for whoever last changed these trusts' settings (a deleted user stays named)."""
    ids = {t.auto_upgrade_changed_by for t in trusts if t.auto_upgrade_changed_by is not None}
    if not ids:
        return {}
    rows = db.exec(select(UserProfile.user_id, profile_display_name()).where(col(UserProfile.user_id).in_(ids))).all()
    return {user_id: name for user_id, name in rows if name}


def _last_change(trust: Trust, names: dict[UUID, str]) -> AutoUpgradeChange | None:
    if trust.auto_upgrade_changed_by is None or trust.auto_upgrade_changed_at is None:
        return None
    return AutoUpgradeChange(
        by=names.get(trust.auto_upgrade_changed_by, "Unknown user"),
        at=_iso(trust.auto_upgrade_changed_at) or "",
        acted_as=trust.auto_upgrade_changed_as or DecisionMaker.SITE,
    )  # type: ignore[call-arg]


def _record_change(trust: Trust, changed_by: UUID, acted_as: DecisionMaker) -> None:
    trust.auto_upgrade_changed_by = changed_by
    trust.auto_upgrade_changed_at = _now()
    trust.auto_upgrade_changed_as = acted_as


def apply_settings(
    trust: Trust, settings: AutoUpgradeSettings, db: Session, *, changed_by: UUID, acted_as: DecisionMaker
) -> None:
    """Store the switch and window, and who set them. An upgrade already running is untouched: it finishes."""
    trust.auto_upgrade_enabled = settings.enabled
    trust.auto_upgrade_window_start = settings.window_start
    trust.auto_upgrade_window_end = settings.window_end
    trust.auto_upgrade_timezone = settings.timezone
    _record_change(trust, changed_by, acted_as)
    db.add(trust)
    db.commit()


def clear_failure(trust: Trust, db: Session, *, changed_by: UUID, acted_as: DecisionMaker) -> None:
    """An operator has looked at a failed upgrade: allow the release to be tried again."""
    if trust.last_upgrade_state != UpgradeReportState.FAILED:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="There is no failed upgrade to clear.")
    trust.last_upgrade_state = None
    _record_change(trust, changed_by, acted_as)
    db.add(trust)
    db.commit()


def record_status(trust_id: UUID, report: UpgradeStatusInput, db: Session) -> UpgradeLease | None:
    """Apply the agent's report. STARTING claims the lease; the other states release it.

    The claim takes a row lock on the trust, and the scheduler takes the same lock before it assigns a job, so
    "idle now" and "a job is assigned a second later" cannot both be true.

    Args:
        trust_id (UUID): The authenticated trust.
        report (UpgradeStatusInput): The agent's report.
        db (Session): Database session.

    Returns:
        UpgradeLease | None: The lease granted for STARTING, else ``None``.

    Raises:
        HTTPException: 409 if a claim is refused (switch off, a job running, the release failed before and was not
            cleared, or a different release holds the lease).
    """
    # populate_existing: authenticate_trust has already put this Trust in the session, so without
    # it the locked SELECT returns the cached attributes and a concurrent switch-off is not seen.
    trust = db.exec(
        select(Trust).where(Trust.id == trust_id).with_for_update().execution_options(populate_existing=True)
    ).one()
    now = _now()

    if report.state == UpgradeReportState.STARTING:
        if not trust.auto_upgrade_enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, "Automatic upgrades are switched off for this trust.")
        if failed_release(trust) == report.release:
            raise HTTPException(status.HTTP_409_CONFLICT, "This release failed before and has not been cleared.")
        if lease_active(trust, now) and trust.upgrade_lease_release != report.release:
            raise HTTPException(status.HTTP_409_CONFLICT, "Another upgrade holds the lease.")
        if is_busy(trust.id, db):
            raise HTTPException(status.HTTP_409_CONFLICT, "A training job that uses this trust is running.")
        # The agent re-posts STARTING every LEASE_RENEW_EVERY_S to extend its lease; only the first
        # claim for a release is news to anyone.
        renewal = lease_active(trust, now) and trust.upgrade_lease_release == report.release
        trust.upgrade_lease_release = report.release
        trust.upgrade_lease_expires_at = now + LEASE_TTL
        trust.upgrade_blocker = None
        db.add(trust)
        db.commit()
        if renewal:
            logger.info(f"Trust {trust.name}: upgrade lease for {report.release} renewed")
        else:
            logger.info(f"Trust {trust.name}: upgrade to {report.release} claimed")
            # After the commit, deliberately: the lease is the fact, the email is a
            # courtesy, and notify_* swallows its own failures either way.
            notify_upgrade_started(trust, report.release, db)
        return UpgradeLease(release=report.release, expires_at=_iso(trust.upgrade_lease_expires_at) or "")

    if report.state == UpgradeReportState.BLOCKED:
        # Keyed off `blocker` (the code), never `detail` (prose): a code the UI does not know is
        # dropped rather than shown raw, and logged so that is distinguishable from "no blocker".
        if report.blocker in REPORTABLE_BLOCKERS:
            trust.upgrade_blocker = report.blocker
        else:
            logger.info(f"Trust {trust.name}: unknown blocker code {report.blocker!r} dropped")
            trust.upgrade_blocker = None
        trust.upgrade_blocker_detail = report.detail
        trust.upgrade_blocker_at = now
        db.add(trust)
        db.commit()
        return None

    # SUCCEEDED / FAILED: record the attempt, and release the lease only if it is this release's.
    # A stale agent reporting late (its own lease expired, another upgrade now holds one) must not
    # free that other one — the outcome it reports is still the truth about its own attempt.
    if trust.upgrade_lease_release is None or trust.upgrade_lease_release == report.release:
        trust.upgrade_lease_expires_at = None
        trust.upgrade_lease_release = None
    trust.last_upgrade_state = report.state
    trust.last_upgrade_release = report.release
    trust.last_upgrade_at = now
    trust.last_upgrade_detail = report.detail if report.state == UpgradeReportState.FAILED else None
    trust.upgrade_blocker = None
    db.add(trust)
    db.commit()
    logger.info(f"Trust {trust.name}: upgrade to {report.release} {report.state}")
    notify_upgrade_finished(trust, report.release, report.state, report.detail, db)
    return None
