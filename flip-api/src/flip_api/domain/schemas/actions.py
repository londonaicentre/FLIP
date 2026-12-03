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

from enum import StrEnum


class ProjectAuditAction(StrEnum):
    DELETE = "DELETE"
    EDIT = "EDIT"
    APPROVE = "APPROVE"
    STAGE = "STAGE"
    UNSTAGE = "UNSTAGE"
    # Per-trust decisions on a staged project; the audit row's trust_id names the trust.
    APPROVE_TRUST = "APPROVE_TRUST"
    DECLINE_TRUST = "DECLINE_TRUST"


class ModelAuditAction(StrEnum):
    DELETE = "DELETE"
    EDIT = "EDIT"
    # Status-transition audits keyed by the new ModelStatus value. Recorded in
    # update_model_status so the model lifecycle UI can render real dates for
    # "Prepared / Running / Results uploaded" instead of static "done"
    # labels. Only stages surfaced in the lifecycle bar are tracked.
    PREPARED = "PREPARED"
    RUNNING = "RUNNING"
    RESULTS_UPLOADED = "RESULTS_UPLOADED"


class TrustAuditAction(StrEnum):
    """Lifecycle events for the trust registry.

    Captured by `trusts_services.utils.audit_helper.audit_trust_action`:
    `register_trust` writes REGISTERED, `delete_trust` writes DELETED. The
    audit row is stored in `trusts_audit` with no FK to `trust.id`, so it
    persists past a hard delete.

    ADMIN_ADDED / ADMIN_REMOVED record a user becoming, or ceasing to be, the trust's
    Trust Admin (FLIP#1258); the row's ``subject_user_id`` names that user. They live in
    this registry rather than the user audit because the question an operator asks later —
    "who could decide for this trust, and since when" — is a question about the trust.

    ROTATED is written by ``rotate_trust_keys`` when a trust's api and internal-service
    keys are reissued in place (FLIP#1569). The trust row, its id and its FL kit slot
    assignment are unchanged, so the audit row is the only record that the credentials
    changed and when.

    KEY_PROMOTED and KEY_EXPIRED close a staged rotation (FLIP#1714). ROTATED then means a new key
    was issued; KEY_PROMOTED that the trust first authenticated with it, so the old key stopped
    working; KEY_EXPIRED that the deadline passed with the new key unused, so it was dropped and the
    old key carries on.
    """

    REGISTERED = "REGISTERED"
    DELETED = "DELETED"
    ADMIN_ADDED = "ADMIN_ADDED"
    ADMIN_REMOVED = "ADMIN_REMOVED"
    # In migration order: Postgres appends ADD VALUE to the end, and the migration test compares order.
    ROTATED = "ROTATED"
    # FLIP#1852, a user took the trust's kit from the UI. KEYS_ISSUED is written when the trust's first
    # keys are minted; KIT_DOWNLOADED is written on every download, with what it carried in ``detail``.
    KEYS_ISSUED = "KEYS_ISSUED"
    KIT_DOWNLOADED = "KIT_DOWNLOADED"
    # FLIP#1714, staged key rotation: the trust's first call with the staged key, or its deadline passing.
    KEY_PROMOTED = "KEY_PROMOTED"
    KEY_EXPIRED = "KEY_EXPIRED"
    # FLIP#1851, a trust enrolling an FL key it made itself. ``detail`` names the backend and the key's fingerprint.
    FL_ENROLMENT_REQUESTED = "FL_ENROLMENT_REQUESTED"
    FL_ENROLMENT_APPROVED = "FL_ENROLMENT_APPROVED"
    FL_ENROLMENT_REJECTED = "FL_ENROLMENT_REJECTED"
    FL_ENROLMENT_RENEWED = "FL_ENROLMENT_RENEWED"
    FL_ENROLMENT_REVOKED = "FL_ENROLMENT_REVOKED"
