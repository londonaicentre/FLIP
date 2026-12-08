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

"""
FLIP Constants and Configuration.

This module provides:
    - Environment-aware settings (DevSettings, ProdSettings)
    - Enumerations for resource types, model statuses, tasks, and events
"""

from enum import StrEnum
from typing import Literal

from pydantic import HttpUrl
from pydantic_settings import BaseSettings

# Where a job pod in IMAGES_TRANSPORT=archive finds its project's directory of XNAT's archive (FLIP#1857). Fixed, not
# a setting: the fl-client mounts it here when it builds the study entry, and the job pod reads it here.
XNAT_ARCHIVE_DIR = "/app/data/xnat-archive"


class _Common(BaseSettings):
    """Base settings shared by both development and production environments."""

    LOCAL_DEV: bool = True  # Defaults to dev mode


class DevSettings(_Common):
    """Development environment configuration.

    Used when LOCAL_DEV=true. Requires local paths for test data.
    """

    LOCAL_DEV: bool = True

    DEV_DATAFRAME: str = ""
    DEV_IMAGES_DIR: str = ""
    # Where a local run keeps the masks flip.add_mask is given; empty keeps none.
    DEV_MASKS_DIR: str = ""


class ProdSettings(_Common):
    """Production environment configuration.

    Used when LOCAL_DEV=false. Settings are grouped by which FL role uses them:

    - **Server-only** (fl-server on Central Hub): FLIP_API_INTERNAL_URL, JOB_CREDENTIAL_DIR
    - **Client-only** (fl-client on trust side): DATA_ACCESS_API_URL, IMAGING_API_URL,
      TRUST_INTERNAL_SERVICE_KEY*
    - **Shared**: IMAGES_DIR, NET_ID
    """

    LOCAL_DEV: bool = False

    # -- Server-only: fl-server on Central Hub calls flip-api using these.
    # FLIP_API_INTERNAL_URL must point at flip-api over the shared Docker network
    # (e.g. http://flip-api:8000/api), never at the public CloudFront URL: these
    # callbacks stay on the hub's own network, and on a platform-managed estate the
    # FL server has no route to the public edge.
    FLIP_API_INTERNAL_URL: HttpUrl = "http://localhost:8000"  # type: ignore[assignment]

    # Hub-local shared volume where the FL API stages a de-bundled evaluation
    # checkpoint (keyed by <model_id>/<checkpoint>) for the fl-server to read from
    # disk. Mirrors the Flower backend's /app/src shared mount: the checkpoint is
    # never bundled into the FLARE app, so it is never deployed to clients. The
    # fl-server mounts this path; clients do not.
    SERVER_CHECKPOINT_ROOT: str = "/app/server-checkpoints"

    # Where the FL API leaves each job's hub credential, one file named after the model id: a directory
    # on the hub-local volume it shares with the fl-server, so it never reaches a client. Every hub call
    # about a model presents that model's credential (flip.core.standard._hub_internal_headers).
    JOB_CREDENTIAL_DIR: str = ""

    # -- Client-only: fl-client on trust side calls local APIs using these --
    DATA_ACCESS_API_URL: HttpUrl = "http://localhost:8001"  # type: ignore[assignment]
    IMAGING_API_URL: HttpUrl = "http://localhost:8002"  # type: ignore[assignment]
    # Trust-internal service auth — protects imaging-api and data-access-api on the
    # trust Docker network from unauthenticated callers. The fl-client container is
    # injected with the per-trust plaintext key in TRUST_INTERNAL_SERVICE_KEY by the
    # trust compose stack (see trust/deploy/compose/compose_trust.*.flower.yml / *.nvflare.yml in
    # the FLIP repo). The flip package forwards it on every call to imaging-api or
    # data-access-api; user training code does not deal with the header directly.
    TRUST_INTERNAL_SERVICE_KEY_HEADER: str = "X-Trust-Internal-Service-Key"
    TRUST_INTERNAL_SERVICE_KEY: str = ""

    # -- Shared --
    IMAGES_DIR: str = ""
    # How a study reaches the job: "mount", a path on the net's images folder shared with imaging-api;
    # "project", the same path where only the project's own folder is mounted, read-only (an NVFLARE
    # study mount, FLIP#1678), so uploads travel in the request; "stream", a tar from imaging-api
    # extracted into this process's own directory, for a job pod that mounts no images volume
    # (FLIP#1049); or "archive", links into the project's own directory of XNAT's archive, mounted
    # read-only at XNAT_ARCHIVE_DIR by the same study mount (FLIP#1857), so nothing is copied.
    IMAGES_TRANSPORT: Literal["mount", "project", "stream", "archive"] = "mount"
    NET_ID: str = "default"


_flip_constants_instance: DevSettings | ProdSettings | None = None


def get_flip_constants() -> DevSettings | ProdSettings:
    """Get FlipConstants singleton instance.

    Lazy initialization ensures environment variables are only required
    when the instance is actually used, not at import time.
    """
    global _flip_constants_instance
    if _flip_constants_instance is None:
        _flip_constants_instance = (
            DevSettings() if _Common().LOCAL_DEV else ProdSettings()  # type: ignore[call-arg]
        )
    return _flip_constants_instance


class _FlipConstantsProxy:
    """Proxy to provide lazy loading via attribute access.

    The annotations below declare, for the type checker, every setting the proxy forwards — the
    union of the ``DevSettings`` and ``ProdSettings`` fields — so ``FlipConstants.<NAME>`` carries
    the field's type instead of ``object``. At runtime only the active environment's fields
    resolve (``getattr`` raises ``AttributeError`` for the other environment's), which is why
    call sites keep environment-specific settings behind a ``LOCAL_DEV`` check. The unit tests
    pin these annotations to the settings fields so the two cannot drift apart.
    """

    # _Common
    LOCAL_DEV: bool
    # DevSettings
    DEV_DATAFRAME: str
    DEV_IMAGES_DIR: str
    DEV_MASKS_DIR: str
    # ProdSettings
    FLIP_API_INTERNAL_URL: HttpUrl
    SERVER_CHECKPOINT_ROOT: str
    JOB_CREDENTIAL_DIR: str
    DATA_ACCESS_API_URL: HttpUrl
    IMAGING_API_URL: HttpUrl
    TRUST_INTERNAL_SERVICE_KEY_HEADER: str
    TRUST_INTERNAL_SERVICE_KEY: str
    IMAGES_DIR: str
    IMAGES_TRANSPORT: Literal["mount", "project", "stream", "archive"]
    NET_ID: str

    def __getattribute__(self, name: str) -> object:
        if name.startswith("_"):
            return object.__getattribute__(self, name)
        return getattr(get_flip_constants(), name)


FlipConstants = _FlipConstantsProxy()


# The scan resource flip.add_mask stores label masks in. A trust that enables XNAT's nifti_to_seg command
# (trust/xnat/nifti-to-seg/) turns what lands here into a DICOM-SEG the OHIF viewer draws (FLIP#1945).
MASK_RESOURCE = "NIFTI_SEG"


class ResourceType(StrEnum):
    """Types of imaging resources available in XNAT."""

    DICOM = "DICOM"
    NIFTI = "NIFTI"
    SEGMENTATION = "SEG"
    ALL = "ALL"


class FlipTasks(StrEnum):
    """Task names used in FLIP workflows."""

    # Common tasks (all job types)
    INIT_TRAINING = "init_training"
    POST_VALIDATION = "post_validation"
    CLEANUP = "cleanup"

    # Evaluation-specific tasks
    INIT_TASK = "init_task"
    POST_TASK = "post_task"


class FlipEvents:
    """Event names used in FLIP workflows.

    Note: This is a class with class attributes rather than an Enum
    because FLARE events are string constants.
    """

    # Common events (all job types)
    TRAINING_INITIATED = "_training_initiated"
    RESULTS_UPLOAD_STARTED = "_results_upload_started"
    RESULTS_UPLOAD_COMPLETED = "_results_upload_completed"
    SEND_RESULT = "_send_result"
    LOG_EXCEPTION = "_log_exception"
    ABORTED = "_aborted"

    # Evaluation-specific events
    TASK_INITIATED = "_task_initiated"


class FlipProps:
    """fl_ctx property names FLIP components use to share round telemetry.

    Set (sticky, so they survive across FLARE contexts) by the FLIP
    ScatterAndGather controller as client results are accepted; read by
    ServerEventHandler when relaying ROUND_DONE to the hub as a
    ROUND_AGGREGATED event.
    """

    ROUND_RETURNED = "_flip_round_returned"
    ROUND_EXPECTED = "_flip_round_expected"


class ModelStatus(StrEnum):
    """Model job status values."""

    PENDING = "PENDING"
    INITIATED = "INITIATED"
    PREPARED = "PREPARED"
    # Job-type-neutral "the FL job is executing" status (renamed from
    # TRAINING_STARTED, #782) — evaluation jobs report it too.
    RUNNING = "RUNNING"
    RESULTS_UPLOADED = "RESULTS_UPLOADED"
    ERROR = "ERROR"
    STOPPED = "STOPPED"
    # Appended last to mirror the native Postgres enum on the hub, which grows via
    # `ALTER TYPE ... ADD VALUE` (appends to the end). Keep new members at the end.
    RESULTS_UPLOAD_FAILED = "RESULTS_UPLOAD_FAILED"


class FlipMetricsLabel(StrEnum):
    """Standard metric labels for FLIP metrics reporting."""

    LOSS_FUNCTION = "LOSS_FUNCTION"
    DL_RESULT = "DL_RESULT"
    AVERAGE_SCORE = "AVERAGE_SCORE"


class FlipMetaKey(StrEnum):
    """Metadata keys FLIP components attach to DXO meta."""

    # Name of the config.json['models'] entry an evaluation broadcast carries. Stamped by
    # EvaluationModelLocator so Client-API evaluators can attribute each validate task's weights —
    # the stock MODEL_OWNER header does not survive the Client-API FLModel conversion.
    EVAL_MODEL_NAME = "flip_eval_model_name"
    # Results an evaluator returns for evaluation_results.json only, beside the FLModel.metrics the hub
    # plots: EvaluationJsonGenerator merges them back into the reply's entry (FLIP#1526).
    SUPPLEMENTARY_RESULTS = "flip_supplementary_results"
