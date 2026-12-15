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
import os
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import httpx
from sqlalchemy import Column
from sqlmodel import Session, col, select

from flip_api.auth.job_callback import hash_job_credential
from flip_api.config import get_settings
from flip_api.db.database import get_engine
from flip_api.db.models.main_models import FLJob, FLKitSlot, FLNets, FLScheduler, Model, Trust
from flip_api.domain.interfaces.fl import (
    DEFAULT_JOB_TYPE,
    IClientStatus,
    IJobMetaData,
    IJobResources,
    IServerStatus,
    IStartTrainingBody,
    JobRequiredFiles,
)
from flip_api.domain.schemas.status import FLJobStatus, JobStatus, NetStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.utils.encryption import PROJECT_ID_CONTEXT, encrypt
from flip_api.utils.exceptions import FLServerDownError, JobAbortedError, NotFoundError
from flip_api.utils.http import fl_api_error_message, http_delete, http_get, http_post
from flip_api.utils.logger import logger
from flip_api.utils.s3_client import PresignAudience, S3Client


class ResearcherFacingError(Exception):
    """An error whose message is written for the researcher, so the activity feed may show it (FLIP#1408)."""


class UnknownJobTypeError(ResearcherFacingError):
    """Custom exception for unknown job types in FL"""


class ModelFilesError(ResearcherFacingError, FileNotFoundError):
    """A problem with the researcher's own uploaded model files, which they can fix."""


# Pre-rename aliases: the Client-API templates originally lived under ``*_client_api`` names and
# took over the plain names when the legacy Executor templates were retired. Models created before
# the rename still carry the old string in their uploaded config.json, so the bundlers normalise it
# here — BEFORE manifest validation, which knows only the plain names — keeping those models
# trainable without a config edit and re-upload.
JOB_TYPE_ALIASES = {
    "standard_client_api": "standard",
    "evaluation_client_api": "evaluation",
}


def _normalise_job_type(job_type: str, fl_backend: FLBackend) -> str:
    """Resolve a pre-rename job-type alias to its plain name and validate against the manifest.

    Args:
        job_type (str): The job type as declared in the model's uploaded config.json.
        fl_backend (FLBackend): The backend whose manifest defines the valid set.

    Returns:
        str: The manifest-valid job type (alias-resolved when applicable).

    Raises:
        UnknownJobTypeError: If the (resolved) job type is not in the backend's manifest. The
            message names the valid set and the fix, since this surfaces at training start —
            long after upload, scanning and approval all succeeded.
    """
    resolved = JOB_TYPE_ALIASES.get(job_type, job_type)
    if resolved != job_type:
        logger.info(f"job_type '{job_type}' is a pre-rename alias — normalised to '{resolved}'.")
    if not JobRequiredFiles.is_valid_job_type(resolved, fl_backend):
        valid = sorted(JobRequiredFiles.get_all_job_types_with_files(fl_backend))
        raise UnknownJobTypeError(
            f"Unknown job_type in config.json: {job_type}. Valid {fl_backend} job types: "
            f"{', '.join(valid)}. Update job_type in the model's config.json and re-upload it."
        )
    return resolved


# The app directory of a base template — the only directory that is ever deployed. Everything a
# job actually needs at a trust lives under it: the FLARE ``app/config/*.json`` pair, or the
# Flower ``app/*.py`` modules named by ``[tool.flwr.app.components]``. The researcher's own files
# are added by the bundler afterwards (into ``app*/custom/`` for FLARE, or alongside for Flower)
# and never pass through this walk.
BUNDLED_APP_DIR_NAME = "app"

# Per-backend name prefixes that make a top-level directory an *additional* app folder beside
# ``app/``. A FLARE job may carry per-site variants — ``app_site1/``, ``app_site-1/``,
# ``app_server/`` — each named in ``meta.json``'s ``deploy_map`` and deployed to the sites it
# lists; ``bundle_nvflare_application`` and fl-api-base's job assembly both handle that layout.
# A Flower App Bundle has exactly one app package, so nothing but ``app/`` qualifies there.
BUNDLED_APP_DIR_PREFIXES: dict[str, tuple[str, ...]] = {
    FLBackend.NVFLARE: ("app_",),
    FLBackend.FLOWER: (),
}

# The single root file each backend needs beside the app folder(s):
#   FLARE  meta.json      — the job definition FLARE reads to deploy the app.
#   Flower   pyproject.toml — the FAB definition; ``[tool.flwr.app.components]`` resolves
#                             ``app.server_app:app`` relative to it, so it must sit at the run root.
#
# There is deliberately no slot for a lockfile, and no template commits one. Nothing installs an
# app's dependencies at run time (the FL apps run in the image's environment, see FL_APP_BASE_DIR in
# AGENTS.md), and any ``uv sync`` against a template resolves fresh, so a committed ``uv.lock``
# would be a resolution for the developer's machine rather than for the FL image — which is also why
# ``uv.lock`` is named in EXCLUDED_APP_FILE_NAMES below, to keep one out of an app folder. If
# reproducible per-run resolution ever becomes a requirement, both halves have to change together:
# add the lockfile here and stop excluding it there, and the lock then has to be resolved for the FL
# image's platform, not for whoever ran ``uv sync`` last.
BUNDLED_ROOT_FILES: dict[str, frozenset[str]] = {
    FLBackend.NVFLARE: frozenset({"meta.json"}),
    FLBackend.FLOWER: frozenset({"pyproject.toml"}),
}


def _assert_backends_have_bundling_rules() -> None:
    """Fail at import if a backend has no bundling rule, naming it and the map that lacks it.

    Both maps above are indexed directly, so a member of :class:`FLBackend` missing from either
    surfaced as a bare ``KeyError(<backend>)`` raised from inside the bundler — the one error in
    this module that did not name the rule it was enforcing. ``FLBackend``'s own docstring invites
    adding a backend "in this one place", which makes forgetting these two maps a realistic
    mistake, so the check runs at import: the drift fails in CI at collection time rather than at a
    trust, mid-bundle.

    Raises:
        RuntimeError: If any :class:`FLBackend` member is absent from either map.
    """
    for map_name, mapping in (
        ("BUNDLED_APP_DIR_PREFIXES", BUNDLED_APP_DIR_PREFIXES),
        ("BUNDLED_ROOT_FILES", BUNDLED_ROOT_FILES),
    ):
        missing = sorted(str(backend) for backend in FLBackend if backend not in mapping)
        if missing:
            raise RuntimeError(
                f"FL backend(s) {missing} have no bundling rule: add them to {map_name} in "
                f"{__name__}. Every FLBackend member needs an entry in both BUNDLED_APP_DIR_PREFIXES "
                f"(which top-level directories are app folders) and BUNDLED_ROOT_FILES (the single "
                f"root file that ships beside them)."
            )


_assert_backends_have_bundling_rules()


def is_bundled_app_dir(name: str, fl_backend: FLBackend) -> bool:
    """Whether a top-level template directory is an app folder that this backend deploys.

    One rule shared by the allowlist walk and the FLARE bundler's app-folder scan, so the two
    cannot drift: ``app/`` on every backend, plus any :data:`BUNDLED_APP_DIR_PREFIXES` match
    (``app_*`` on FLARE only). Anything else that merely starts with ``app`` — ``apps/``,
    ``application/`` — is not an app folder.

    Args:
        name (str): The directory's name (not a path).
        fl_backend (FLBackend): The backend whose layout applies.

    Returns:
        bool: True if files under ``name/`` belong in the bundle.
    """
    return name == BUNDLED_APP_DIR_NAME or name.startswith(BUNDLED_APP_DIR_PREFIXES[fl_backend])


def describe_bundled_app_dirs(fl_backend: FLBackend) -> str:
    """Human-readable form of the app-folder rule, for error messages and the debug log.

    Args:
        fl_backend (FLBackend): The backend whose layout applies.

    Returns:
        str: ``"app/"``, or ``"app/ or app_*/"`` where per-site variants are allowed.
    """
    return " or ".join([f"{BUNDLED_APP_DIR_NAME}/", *(f"{p}*/" for p in BUNDLED_APP_DIR_PREFIXES[fl_backend])])


# Artefacts that appear *inside* an app folder rather than at the template root. Positional
# allowlisting cannot exclude these — the app folder is the thing being allowed — so within it the
# rule is inverted: drop anything dot-prefixed plus the named exceptions below.
#
# Compiled Python is not the only such artefact, and treating it as the only one left the allowlist
# closed at depth 0 only. A template directory is a live uv project root, so the tools that run
# there write *into* ``app/`` too: ``.venv/``, ``.flwr/``, ``.ruff_cache/``, ``.pytest_cache/``, a
# stray ``.env``, and ``.DS_Store`` in every directory the Finder displays. The counter-evidence is
# in-tree — ``fl-tutorials/flower/image_evaluation/3d_spleen_segmentation_evaluation/app/.gitignore`` exists
# precisely to ignore ``.flwr/``, ``.venv/`` and ``uv.lock`` *inside* an ``app/`` directory. The
# dot rule catches all but ``uv.lock``, which is named because it is not dot-prefixed: it is a
# resolved lock for the developer's machine, and the Flower run-root ``pyproject.toml`` is what the
# ``uv sync`` against a template resolves from.
#
# So the two halves of the rule are not the same kind of rule, and only one of them is closed. At
# the template root the allowlist is *positional* — a directory ships because it is an app folder,
# and nothing else can qualify. Inside an app folder it is *name-based*, so an artefact carrying no
# leading dot is still kept: ``app/htmlcov/``, ``app/dist/``, ``app/node_modules/``, an
# ``app/*.egg-info/``. That stays a denylist that has to keep pace, rather than one closed by
# construction. It is unlikely to bite — those tools run from the template root, where position
# already excludes their output — and any committed instance is caught by the static guard in
# test_fl_service.py, which asserts that every committed template file either ships or is a
# recorded exclusion.
EXCLUDED_APP_DIR_NAMES = frozenset({"__pycache__"})
EXCLUDED_APP_FILE_NAMES = frozenset({"uv.lock"})
EXCLUDED_APP_FILE_SUFFIXES = (".pyc", ".pyo")


def is_excluded_app_entry(name: str) -> bool:
    """Whether a name inside an app folder is a development artefact rather than deployable content.

    Applies at every depth under the app folder, to both files and directories: anything
    dot-prefixed, plus the explicitly named exceptions that carry no leading dot.

    Args:
        name (str): The entry's name (not a path).

    Returns:
        bool: True if the entry must be excluded from the bundle.
    """
    return (
        name.startswith(".")
        or name in EXCLUDED_APP_DIR_NAMES
        or name in EXCLUDED_APP_FILE_NAMES
        or name.endswith(EXCLUDED_APP_FILE_SUFFIXES)
    )


def list_local_base_files(base_dir: Path, fl_backend: FLBackend) -> list[str]:
    """List the files of a local base-application template that belong in a deployed bundle.

    The base FL application templates live in the repo's ``fl-apps/`` tree, baked into the
    flip-api image and read from ``FL_APP_BASE_DIR`` (FLIP#724). This walks
    ``base_dir`` and returns each kept file's path relative to it, so the bundler can mirror them
    into the destination bucket.

    Selection is a positive allowlist, not a denylist of known junk (FLIP#1008): everything under
    the backend's app folder(s) plus its single root file, and nothing else. The app folders are
    ``app/`` on both backends, plus FLARE's per-site ``app_*/`` variants (see
    :func:`is_bundled_app_dir`). A template directory is also a live uv project root — it is where
    ``pyproject.toml`` sits — so it is exactly where ``uv sync``, ``ruff``, ``pytest`` and friends
    write their caches. In dev that tree is bind-mounted into flip-api, so a denylist would have to
    keep pace with every tool a developer might run, and a single miss ships the artefact to every
    trust. Allowlisting is closed by construction: a ``.venv`` is excluded because it is not an app
    folder, not because it was enumerated. That property is positional, so it holds at the template
    root; *inside* an app folder the rule is name-based instead (:func:`is_excluded_app_entry`).

    It also drops files that are real but have no business at a trust — ``recipe.py`` (a developer
    driver that regenerates the committed configs), ``README.md``, and the per-template
    ``required_files.json`` (the source for the backend-level manifest flip-api actually reads, one
    directory up). A denylist could never exclude those, since they are not artefacts.

    Args:
        base_dir (Path): Root directory of a backend/job-type base application
            (``<FL_APP_BASE_DIR>/<backend>/<job_type>``).
        fl_backend (FLBackend): The backend whose layout applies — selects the app-folder rule
            (:data:`BUNDLED_APP_DIR_PREFIXES`) and the root file (:data:`BUNDLED_ROOT_FILES`).

    Returns:
        list[str]: Sorted relative POSIX paths of every kept file under ``base_dir``. Empty if
        ``base_dir`` does not exist or contains nothing that qualifies.

    Note:
        Symlinks are ignored — both symlinked files and symlinked directories (``followlinks=False``).
        The default baked-in ``fl-apps/`` tree contains none, but ``FL_APP_BASE_DIR`` may point at an
        operator-provided tree; skipping symlinks keeps the walk inside the template tree so a stray
        link can't pull files from elsewhere on the host into the uploaded bundle.

        For that same operator-provided case the allowlist fails *closed*: an unrecognised file is
        dropped rather than shipped. Every skipped path is logged at debug level so the omission is
        diagnosable from the bundling logs rather than surfacing as a missing file at a trust.
    """
    if not base_dir.is_dir():
        return []

    allowed_root_files = BUNDLED_ROOT_FILES[fl_backend]
    rel_paths: list[str] = []
    skipped: list[str] = []

    for entry in sorted(base_dir.iterdir()):
        if entry.is_symlink():
            skipped.append(entry.name)
            continue
        if entry.is_dir():
            if not is_bundled_app_dir(entry.name, fl_backend):
                skipped.append(f"{entry.name}/")
                continue
            rel_paths.extend(_walk_app_dir(entry, base_dir, skipped))
        elif entry.is_file():
            if entry.name in allowed_root_files:
                rel_paths.append(entry.name)
            else:
                skipped.append(entry.name)

    if skipped:
        logger.debug(
            f"Excluded from the {base_dir.name} bundle (not under {describe_bundled_app_dirs(fl_backend)}, "
            f"nor one of {sorted(allowed_root_files)}): {sorted(skipped)}"
        )
    return sorted(rel_paths)


def _walk_app_dir(app_dir: Path, base_dir: Path, skipped: list[str]) -> list[str]:
    """Collect deployable files under one of a template's app directories.

    Args:
        app_dir (Path): The app directory (``app/`` or a FLARE ``app_*/`` variant).
        base_dir (Path): Template root, so returned paths stay relative to it.
        skipped (list[str]): Accumulator for excluded paths, for the caller's debug log.

    Returns:
        list[str]: Relative POSIX paths of the files to bundle.
    """
    kept: list[str] = []
    for dirpath, dirnames, filenames in os.walk(app_dir, followlinks=False):
        here = Path(dirpath)
        # In place, so os.walk does not descend (os.walk contract for topdown=True). A symlinked
        # directory is listed in dirnames but never entered under followlinks=False, so it is
        # pruned here too — otherwise it would vanish without being recorded as skipped.
        pruned = [d for d in dirnames if is_excluded_app_entry(d) or (here / d).is_symlink()]
        dirnames[:] = [d for d in dirnames if d not in pruned]
        skipped.extend(f"{here.relative_to(base_dir).as_posix()}/{d}/" for d in pruned)

        for name in filenames:
            path = here / name
            rel = path.relative_to(base_dir).as_posix()
            if path.is_symlink() or is_excluded_app_entry(name):
                skipped.append(rel)
                continue
            kept.append(rel)
    return kept


def _check_base_template(base_dir: Path, base_rel_paths: list[str], fl_backend: FLBackend) -> set[str]:
    """Reject a malformed base template before anything is written, naming what it must carry.

    Three shapes of malformed template, one wording. Each would otherwise bundle cleanly and only
    fail at the FL server, far from the cause — FLARE has no ``meta.json`` job definition to
    deploy, fl-api-flower cannot build a FAB without the run-root ``pyproject.toml``, and neither
    can run a job with no app package. The debug log from the walk lists exactly what was excluded,
    so a visibly non-empty template directory reporting "missing" stays diagnosable.

    Args:
        base_dir (Path): The template root, for the error message.
        base_rel_paths (list[str]): What :func:`list_local_base_files` kept from it.
        fl_backend (FLBackend): The backend whose layout applies.

    Returns:
        set[str]: The app folders the walk kept — ``app`` plus FLARE's ``app_*`` variants — which
        is where the researcher's files are mirrored to.

    Raises:
        FileNotFoundError: Nothing deployable at all, the backend's root file missing, or no app
            folder (a root file alone).
    """
    allowed_root_files = BUNDLED_ROOT_FILES[fl_backend]
    where = f"in the local base directory: {base_dir}"
    needs = f"(a bundle needs {describe_bundled_app_dirs(fl_backend)} and one of {sorted(allowed_root_files)})"
    if not base_rel_paths:
        raise FileNotFoundError(f"Base application files missing {where} {needs}")
    if not allowed_root_files.intersection(base_rel_paths):
        raise FileNotFoundError(f"Base application root file missing {where} {needs}")
    # Same predicate as the walk, so this scan cannot drift from what was actually bundled.
    app_folders = {
        top
        for top, sep, _ in (rel.partition("/") for rel in base_rel_paths)
        if sep and is_bundled_app_dir(top, fl_backend)
    }
    if not app_folders:
        raise FileNotFoundError(f"Base application app folder missing {where} {needs}")
    logger.debug(f"App folders found: {sorted(app_folders)}")
    return app_folders


def _study_params(*studies: str | None) -> list[tuple[str, str]]:
    """The FL API's ``?study=`` query, once per study (FLIP#1678); empty when there is none.

    An NVFLARE job lives in its project's study, and the FL API sees a job only through that study's session.
    """
    return [("study", study) for study in studies if study]


# How long the hub waits for the two FL API calls that start a job. Together they must end inside the job
# watchdog's prepare limit (watch_jobs.job_timeouts), after which it fails a job that has not reached its
# FL server.
UPLOAD_APP_TIMEOUT_SECONDS = 900
NVFLARE_SUBMIT_JOB_TIMEOUT_SECONDS = 30
# Flower's submit is the longer one (#2162), and grows with the run's N trusts: fl-api gives a reset 180 s + 30 s per
# key it registers. Its worst case on fl-api's defaults, with one ServerApp task on ECS (an ECS call takes at most
# 30 s), counting the idle resets at N keys too:
#   flwr list 60 + reset to the run's trusts (180 + 30N) + ECS stop when none is recorded 60 (list + stop)
#   + wait for a fresh ServerApp task 180 + one ECS look in flight at its deadline 120 (two lists, describe, stop)
#   + lifetime check 10 + flwr run 180 + lifetime check 10
#   + on failure flwr stop 60 + reset back to idle (180 + 30N) + ECS stop 60 = 1100 + 60N s,
# plus the longest the submit can queue behind for the lifetime lock: the watcher ending a run on an idle lifetime
# (flwr list 60 + reset 180 + 30N + flwr stop 60 + ECS stop 60) = 1460 + 90N s; 1640 + 90N leaves 180 s of margin.
# The margin holds for a net whose idle SuperLink holds about as many keys as the run has trusts; with more keys an
# idle reset takes longer, and a submit that then cannot answer in time is refused by the deadline below (504), never
# started late. fl-api-flower's tests/test_submit_run.py checks the sum and the margin.
SUBMIT_JOB_TIMEOUT_BASE_SECONDS = 1640
SUBMIT_JOB_TIMEOUT_PER_TRUST_SECONDS = 90
# A Flower submit carries a deadline, `deadline_seconds`: the hub's wait less this much for the answer to arrive.
# fl-api counts it from the request's arrival and starts no `flwr run` that could end after it, so a run the hub has
# stopped waiting for is never started; the sum above only keeps a submit from being refused for it.
SUBMIT_JOB_ANSWER_MARGIN_SECONDS = 30


def flower_submit_timeout_seconds(trusts: int) -> int:
    """How long the hub waits for the Flower FL API to start a run on ``trusts`` trusts."""
    return SUBMIT_JOB_TIMEOUT_BASE_SECONDS + SUBMIT_JOB_TIMEOUT_PER_TRUST_SECONDS * trusts


def upload_app(model_id: UUID, training_details: IStartTrainingBody, endpoint: str) -> Any:
    """
    Upload the application to the FL server.

    It sends a POST request to the FL API service with the model ID and payload containing the project ID, cohort query,
    local rounds, global rounds, trusts, ignore result error, aggregator, and aggregation weights.

    Args:
        model_id (UUID): The ID of the model to upload.
        training_details (IStartTrainingBody): The payload containing the training details.
        endpoint (str): The endpoint of the net (FL API service).

    Returns:
        Any: The response from the server after uploading the application.

    Raises:
        httpx.HTTPStatusError: If the FL API returns an error response.
    """
    url = f"{endpoint}/upload_app/{model_id}"
    # Stopgap timeout: staging a large evaluation checkpoint (S3 download -> shared volume on
    # flip-fl-api) can take far longer than httpx's 5s default. Match fl-api-base's staging
    # timeout so this blocking call doesn't abandon an in-progress upload.
    # FIXME: this is a synchronous, blocking call on the run_jobs scheduler path — holding a
    # request open for a multi-hundred-MB (up to 5 GB) transfer is fragile by design. The proper
    # fix is to make upload_app async (flip-fl-api returns 202 + a staging-status endpoint that
    # run_jobs polls, then submit_job once staged) rather than bumping the timeout. Tracked separately.
    response = http_post(url=url, data=training_details.model_dump(), timeout=UPLOAD_APP_TIMEOUT_SECONDS)
    logger.info(f"upload_app response: {response}")
    # TODO There should be some response validation here, and the return type should not be Any
    return response


def get_submitted_job(model_id: UUID, session: Session) -> tuple[UUID, str]:
    """
    Get the model's newest job and the FL backend job ID it was submitted under.

    A re-queued model (STOPPED → INITIATED, #787) keeps its earlier DELETED job rows, so the
    lookup reads only the newest job by ``created`` — the current training attempt (mirrors
    ``update_fl_scheduler``). Deliberately no status filter: a Stop retried after its abort request
    failed finds the current job already DELETED, and that job's backend id is exactly the one to
    abort.

    Args:
        model_id (UUID): The ID of the model
        session (Session): SQLModel session object

    Returns:
        tuple[UUID, str]: The newest job's id and its FL backend job ID.

    Raises:
        ValueError: If the model has no job, or its newest job was never submitted to the FL
            backend (``fl_backend_job_id`` still NULL).
    """
    statement = (
        select(FLJob.id, FLJob.fl_backend_job_id)
        .where(FLJob.model_id == model_id)
        .order_by(cast(Column, FLJob.created).desc())
        .limit(1)
    )
    job = session.exec(statement).first()

    if job is None or job[1] is None:
        raise ValueError(f"No backend job ID found for model_id {model_id}")

    return job[0], job[1]


def add_fl_backend_job_id(fl_job_id: UUID, fl_backend_job_id: str, session: Session) -> None:
    """
    Add the FL backend job ID to the FLJob entry in the database

    Args:
        fl_job_id (UUID): The ID of the FLJob entry
        fl_backend_job_id (str): The FL backend job ID to add. Needs to be a string as backend job IDs are strings.
        session (Session): SQLModel session object

    Raises:
        ValueError: If the FLJob entry is not found
    """
    fl_job = session.get(FLJob, fl_job_id)
    if fl_job is None:
        raise ValueError(f"FLJob with id {fl_job_id} not found")

    # FL backend job IDs are strings
    fl_job.fl_backend_job_id = fl_backend_job_id
    session.commit()


def submit_job(
    fl_job_id: UUID,
    endpoint: str,
    model_id: UUID,
    session: Session,
    study: str,
    trusts: list[str],
    fl_backend: FLBackend,
) -> None:
    """
    Submits a job to the FL API that is going to kick off training

    Args:
        fl_job_id (UUID): The ID of the FL job to add the backend job id given successful job submission
        endpoint (str): The endpoint of the FL API service.
        model_id (UUID): The ID of the model to start submit the job for.
        session (Session): An instance of the database connection.
        study (str): The model's project id, the NVFLARE study the job runs in.
        trusts (list[str]): The kit slot names of the trusts selected for the run (Flower admits only these).
        fl_backend (FLBackend): The net's backend, which sets the wait and what is sent.

    Raises:
        ValueError: If the backend job ID is not returned in the response.
    """
    url = f"{endpoint}/submit_job/{model_id}"
    if fl_backend == FLBackend.FLOWER:
        # Flower's submit restarts the SuperLink for the run, and on ECS waits for a fresh ServerApp task, before it
        # starts the run: see SUBMIT_JOB_TIMEOUT_BASE_SECONDS.
        timeout = flower_submit_timeout_seconds(len(trusts))
        fl_backend_job_id = http_post(
            url,
            timeout=timeout,
            params=[
                *_study_params(study),
                *(("trusts", slot) for slot in trusts),
                ("deadline_seconds", str(timeout - SUBMIT_JOB_ANSWER_MARGIN_SECONDS)),
            ],
        )
    else:
        fl_backend_job_id = http_post(url, timeout=NVFLARE_SUBMIT_JOB_TIMEOUT_SECONDS, params=_study_params(study))
    # Validate that the fl_backend_job_id is returned and is a string
    if not fl_backend_job_id or not isinstance(fl_backend_job_id, str):
        raise ValueError("No backend job id returned or invalid format")
    try:
        add_fl_backend_job_id(fl_job_id, fl_backend_job_id, session)
    except Exception:
        # The id is known only here, so nothing later could abort the run.
        try:
            abort_job(endpoint, fl_backend_job_id, study=study)
        except Exception:
            logger.exception(f"Run {fl_backend_job_id} on {endpoint} could be neither recorded nor aborted")
        raise


def _get_fl_status(endpoint: str, subject: str, noun: str) -> Any | None:
    """GET the FL API's ``check_<subject>_status`` route; ``None`` when unreachable, an error status or no answer."""
    url = f"{endpoint}/check_{subject}_status"
    logger.debug(f"Checking {subject} status at '{url}'")
    # NOTE the Flower FL API queries the SuperLink on each call (ControlServicer.ShowFederation for the
    # clients), which can take ~9s — past httpx's 5s default — so a single check would time out and fail
    # the whole run (run_jobs marks the model ERROR). Use the same generous timeout as Flower submit.
    try:
        response = http_get(url, timeout=30)
    except httpx.HTTPError as e:
        # HTTPError covers an unreachable FL API (RequestError) and an FL API that answers 4xx/5xx
        # (HTTPStatusError), e.g. FLARE's FL API returning 500 while the fl-server behind it is down.
        # Either way there is no status to report, so the caller shows the net offline. http_get has
        # already logged a RequestError, so only an error response is logged here.
        if isinstance(e, httpx.HTTPStatusError):
            logger.error(f"HTTP GET failed for {url}: {e}")
        return None
    logger.debug(f"{subject.capitalize()} status response: {response}")
    if response is None:
        logger.error(f"No response from FL API for {noun} at endpoint {endpoint}")
        return None
    return response


def check_server_status(endpoint: str) -> IServerStatus | None:
    """
    Fetch the status of the server from the FL API.

    Args:
        endpoint (str): The endpoint of the server to check the status from.

    Returns:
        IServerStatus | None: The server status, or ``None`` when the FL API cannot be reached or
            answers with an error status.
    """
    response = _get_fl_status(endpoint, "server", "server")
    return IServerStatus.model_validate(response) if response else None


def check_client_status(endpoint: str) -> list[IClientStatus] | None:
    """
    Fetch the status of all clients from the FL API.

    Args:
        endpoint (str): The endpoint of the server to check the status from.

    Returns:
        list[IClientStatus] | None: A list of client statuses, empty when no client is connected, or
            ``None`` when the FL API cannot be reached, answers with an error status or sends nothing.
    """
    # An empty list is an answer (no client connected), so only no answer at all maps to None.
    response = _get_fl_status(endpoint, "client", "clients")
    return None if response is None else [IClientStatus.model_validate(c) for c in response]


def fetch_server_status(endpoint: str) -> IServerStatus | None:
    """
    Fetch the status of the server from the FL API.

    Args:
        endpoint (str): The endpoint of the server to fetch the status from.

    Returns:
        IServerStatus | None: The server status if available, otherwise None.
    """
    server_status = check_server_status(endpoint)
    if not server_status:
        logger.error(f"No response from FL API for server at endpoint {endpoint}")
        return None
    return server_status


def fetch_client_status(endpoint: str) -> list[IClientStatus] | None:
    """
    Fetch the status of the clients from the FL API.

    Args:
        endpoint (str): The endpoint of the server to fetch the status from.

    Returns:
        list[IClientStatus] | None: A list of client statuses if available, otherwise None.
    """
    client_statuses = check_client_status(endpoint)
    if not client_statuses:
        logger.error(f"No response from FL API for clients at endpoint {endpoint}")
        return None
    return client_statuses


def is_client_available(client_name: str, client_statuses: list[IClientStatus]) -> bool:
    """
    Check if a specific client is available based on its status.

    Args:
        client_name (str): The name of the client to check.
        client_statuses (list[IClientStatus]): A list of client statuses to check against.

    Returns:
        bool: True if the client is available, False otherwise.
    """
    logger.debug(f"Checking availability of client '{client_name}' against statuses: {client_statuses}")
    for client in client_statuses:
        if client.name == client_name:
            return client.online
    # If the client is not found in the statuses, we consider it unavailable
    logger.warning(f"Client {client_name} not found in client statuses")
    return False


FL_API_PROBE_TIMEOUT_SECONDS = 10.0


def fl_api_is_serving(endpoint: str, fl_backend: FLBackend) -> bool:
    """
    Whether the net's FL API can take a job now (FLIP#1962).

    NVFLARE's FL API only opens its listener once its startup has connected to the FL server, so any answer from its
    unauthenticated ``/health/`` means it is serving. Flower's listens at once and its ``/health`` looks no further than
    itself, so for Flower the probe asks the FL API for its SuperLink's status and takes ``STOPPED`` as not serving.

    Only a connection that fails or no answer in time means not serving. Anything else (an error status, a malformed
    endpoint) counts as serving, so a job handed to the net fails on it as before rather than waiting.

    Args:
        endpoint (str): The endpoint of the FL API service.
        fl_backend (FLBackend): The net's backend.

    Returns:
        bool: False when the FL API (or, on Flower, its SuperLink) is not answering; True otherwise.
    """
    try:
        if fl_backend == FLBackend.FLOWER:
            reply = http_get(f"{endpoint}/check_server_status", timeout=FL_API_PROBE_TIMEOUT_SECONDS)
            if isinstance(reply, dict) and reply.get("status") == "STOPPED":
                logger.warning(f"The FL API at {endpoint} answers, but its SuperLink is not running")
                return False
        else:
            httpx.get(f"{endpoint}/health/", timeout=FL_API_PROBE_TIMEOUT_SECONDS, follow_redirects=False)
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.warning(f"The FL API at {endpoint} is not answering: {e!r}")
        return False
    except (httpx.HTTPError, httpx.InvalidURL):
        return True
    return True


def unavailable_clients(clients: list[str], endpoint: str) -> list[str]:
    """
    List the clients that are not connected to the net's FL server.

    Neither backend needs them connected at submission, so this informs and never stops a submission (#1133):
    FLARE's scheduler holds the job until every mandatory client connects, and Flower's strategy waits until as
    many nodes are connected as trusts were selected.

    Args:
        clients (list[str]): The client names to check.
        endpoint (str): The endpoint of the FL API service.

    Returns:
        list[str]: The clients that are not connected, in the order given; all of them when none is. Empty when
            the FL API cannot say, since then nothing is known.
    """
    client_statuses = check_client_status(endpoint)
    if client_statuses is None:
        logger.warning(f"No client status response from FL API at {endpoint}")
        return []
    logger.info(f"Client status: {client_statuses}")
    return [client for client in clients if not is_client_available(client, client_statuses)]


def disable_retired_clients(session: Session, endpoint: str | None = None) -> list[str]:
    """Have the NVFLARE FL servers refuse the FL kit slots of deleted trusts (FLIP#2550).

    A retired slot already resolves to no trust on the hub, so this only stops its kit from connecting, and a
    failure is logged and never raised. The FL server forgets the names when it is replaced, which is why this
    runs before each submission as well as at each deletion. Flower has no equivalent: a retired slot's
    SuperNode can still connect to an idle SuperLink, but a run's SuperLink is given only the keys of the
    slots taking part.

    Args:
        session (Session): The database session.
        endpoint (str | None): The FL API of one NVFLARE net, or None for every NVFLARE net.

    Returns:
        list[str]: The FL API endpoints that did not accept every retired name.
    """
    names = session.exec(select(FLKitSlot.slot_name).where(col(FLKitSlot.retired_at).is_not(None))).all()
    if not names:
        return []
    endpoints = (
        [endpoint]
        if endpoint
        else session.exec(select(FLNets.endpoint).where(col(FLNets.fl_backend) == FLBackend.NVFLARE)).all()
    )
    failed: list[str] = []
    for net_endpoint in endpoints:
        try:
            for name in names:
                try:
                    http_post(f"{net_endpoint}/disable_client/{name}")
                except httpx.HTTPStatusError as e:
                    # This name was refused; the others may still be accepted.
                    logger.error(f"Could not disable retired FL client {name} at {net_endpoint}: {e}")
                    if net_endpoint not in failed:
                        failed.append(net_endpoint)
        except httpx.RequestError as e:
            # The FL API cannot be reached, so the remaining names would fail the same way.
            logger.error(f"Could not disable retired FL clients at {net_endpoint}: {e}")
            failed.append(net_endpoint)
    return failed


def model_study(model_id: UUID, session: Session) -> str | None:
    """The NVFLARE study a model's jobs run in: its project id. None when it has no project."""
    model = session.get(Model, model_id)
    return str(model.project_id) if model is not None and model.project_id is not None else None


def abort_job(endpoint: str, job_id: str, study: str | None = None) -> dict:
    """
    Aborts a job on the FL server.

    Args:
        endpoint (str): The endpoint of the FL API service.
        job_id (str): The ID of the job to abort.
        study (str | None): The NVFLARE study the job runs in (its project id).

    Returns:
        dict: The response from the server after aborting the job.
    """
    url = f"{endpoint}/abort_job/{job_id}"
    # The same generous timeout as the FL status checks: Flower's abort stops the run on the SuperLink.
    response = http_delete(url, timeout=30, params=_study_params(study))
    return response


def _raise_if_job_aborted(fl_job_id: UUID, session: Session) -> None:
    """
    Abort gate for the prepare and submit window: raise if the FL job is no longer IN_PROGRESS.

    A concurrent abort DELETEs the job; the job watchdog (#727) COMPLETEs a job still being prepared past its
    prepare limit (``watch_jobs.job_timeouts``), and has by then freed its net. Either way the job must not reach the
    fl-server, and a run already submitted must not be left on it (``start_training`` aborts it).

    Selects the status column (not the entity) so the check bypasses the session identity map and sees the latest
    committed value (READ COMMITTED).

    Args:
        fl_job_id (UUID): The ID of the FL job to check.
        session (Session): SQLModel session.

    Raises:
        JobAbortedError: If the job no longer exists or is no longer IN_PROGRESS.
    """
    job_status = session.exec(select(col(FLJob.status)).where(FLJob.id == fl_job_id)).one_or_none()
    if job_status != JobStatus.IN_PROGRESS:
        raise JobAbortedError(f"FL job {fl_job_id} is no longer in progress (aborted or timed out)")


def _job_gpu_override(fl_job_id: UUID, session: Session) -> IJobResources | None:
    """The GPU override stored with the run at submission, if any (FLIP#70).

    Args:
        fl_job_id (UUID): The FL job.
        session (Session): SQLModel session.

    Returns:
        IJobResources | None: the override, or None when the researcher set none.
    """
    job = session.get(FLJob, fl_job_id)
    if job is None or job.num_gpus is None:
        return None
    return IJobResources(num_gpus=job.num_gpus)


def _mint_job_credential(fl_job_id: UUID, session: Session) -> str:
    """Mint the credential the job's FL server presents on its callbacks, keeping only its hash.

    Args:
        fl_job_id (UUID): The FL job.
        session (Session): SQLModel session.

    Returns:
        str: the plaintext, which goes to the FL API with the app and nowhere else.
    """
    credential = secrets.token_urlsafe(32)
    job = session.exec(select(FLJob).where(FLJob.id == fl_job_id)).one()
    job.credential_hash = hash_job_credential(credential)
    session.commit()
    return credential


_RESOURCE_SOURCES = {
    "submission": "set for this run",
    "meta.json": "from the job's meta.json",
    "default": "the platform default",
}


def _log_applied_gpu_request(
    model_id: UUID, override: IJobResources | None, upload_reply: Any, session: Session
) -> None:
    """Tell the researcher which GPU request the FL API applied, from its upload reply (FLIP#70).

    The FLARE fl-api reports the request it wrote into the job and where it came from; the Flower
    fl-api reports it recorded but did not enforce it, and reports nothing when no override was sent.
    An fl-api older than per-job requests reports nothing either, which only matters when an override
    was sent and silently dropped.

    Args:
        model_id (UUID): The model being trained.
        override (IJobResources | None): what was sent as the run's override.
        upload_reply (Any): the FL API's reply to upload_app.
        session (Session): SQLModel session.
    """
    from flip_api.model_services.services.model_service import add_log

    reported = upload_reply.get("resources") if isinstance(upload_reply, dict) else None
    if reported is None:
        if override is not None:
            add_log(
                model_id,
                f"The FL API did not report applying the GPU request set for this run ({override.describe()}); "
                "it may predate per-job GPU requests.",
                session,
                success=False,
            )
        return
    try:
        described = IJobResources.model_validate(reported).describe()
    except ValueError:
        logger.warning(f"Unreadable GPU request in the FL API's upload reply for model {model_id}: {reported}")
        return
    if upload_reply.get("resources_enforced") is False:
        if reported.get("num_gpus"):
            add_log(
                model_id,
                f"GPU request per trust: {described}, recorded but not enforced: Flower does not schedule jobs by GPU",
                session,
                success=False,
            )
        return
    source = _RESOURCE_SOURCES.get(str(upload_reply.get("resources_source")))
    add_log(model_id, f"GPU request per trust: {described}" + (f" ({source})" if source else ""), session)


def start_training(
    model_id: UUID,
    fl_job_id: UUID,
    clients: list[str],
    endpoint: str,
    bundle_urls: list[str],
    session: Session,
    fl_backend: FLBackend,
) -> None:
    """
    Upload the app to the net's FL API and submit the job, checking before each step and after the
    submit that the job is still IN_PROGRESS.

    Args:
        model_id (UUID): The ID of the model to start training for.
        fl_job_id (UUID): The ID of the FL job to add the backend job id given successful job submission.
        clients (list[str]): A list of client names to start training on.
        endpoint (str): The endpoint of the FL API service.
        bundle_urls (list[str]): A list of URLs for the application bundle.
        session (Session): An instance of the database connection.
        fl_backend (FLBackend): The net's backend.

    Raises:
        ValueError: If the backend job ID is not returned in the response.
        JobAbortedError: If the job was aborted, or completed by the watchdog, before or during
            the upload or the submit. A run the submit created is left to the caller to abort.
    """
    from flip_api.fl_services.services import fl_scheduler_service

    required_info = fl_scheduler_service.get_required_training_details(model_id, session)
    encrypted_project_id = encrypt(required_info.project_id, context=PROJECT_ID_CONTEXT)

    training_details = IStartTrainingBody(
        project_id=encrypted_project_id,
        cohort_query=required_info.cohort_query,
        trusts=clients,
        bundle_urls=bundle_urls,
        resources=_job_gpu_override(fl_job_id, session),
        job_credential=_mint_job_credential(fl_job_id, session),
    )

    # Gate before the (up to 900s) app transfer, and again right before submission: submit_job
    # is the side effect that creates the backend run, so a job aborted mid-prepare (#787) must
    # never reach it.
    _raise_if_job_aborted(fl_job_id, session)
    upload_reply = upload_app(model_id, training_details, endpoint)
    _log_applied_gpu_request(model_id, training_details.resources, upload_reply, session)
    _raise_if_job_aborted(fl_job_id, session)
    logger.info(f"Submitting job for training for model {model_id} with FL job ID {fl_job_id}")
    submit_job(
        fl_job_id, endpoint, model_id, session, study=required_info.project_id, trusts=clients, fl_backend=fl_backend
    )
    # A Stop that landed during the submit request found no backend job id, so it aborted nothing
    # and released the net (#2553); the watchdog can likewise complete the job meanwhile.
    # prepare_and_start_training aborts the run.
    _raise_if_job_aborted(fl_job_id, session)


def bundle_nvflare_application(model_id: UUID, job_type: str = DEFAULT_JOB_TYPE) -> str:
    """
    Creates the app folder from the base application files and the uploaded files.

    It uploads the local base application templates and copies the model files to the destination
    bucket. It checks if the destination bucket has any files, and if it does, it deletes them.

    After copying, path-level verification ensures the destination contains exactly the expected files.

    Example:

    Base application files on the local FL_APP_BASE_DIR tree (baked into the image, FLIP#724):

        <FL_APP_BASE_DIR>/nvflare/standard/
        ├── app_site1/
        │   ├── config/
        │   │   └── config_fed_client.json
        │   │   └── config_fed_server.json
        │   └── custom/
        │       └── flip.py [and other files]
        ├── app_site2/
        │   ├── config/
        │   │   └── config_fed_server.json
        │   │   └── config_fed_client.json
        │   └── custom/
        │       └── flip.py [and other files]

    Model files in the model files bucket:

        s3://model-bucket/<model_id>/
        ├── trainer.py
        ├── validator.py
        ├── config.json
        └── [other user uploaded files]

    Final structure in the destination bucket:

        s3://dest-bucket/<model_id>/
        ├── app_site1/
        │   ├── config/
        │   │   └── config_fed_client.json
        │   │   └── config_fed_server.json
        │   ├── custom/
        │   │   ├── [base application files files]
        │   │   ├── trainer.py             ← copied from model files
        │   │   ├── validator.py           ← copied from model files
        │   │   └── config.json            ← copied from model files
        │   │   └── [other user uploaded files]
        ├── app_site2/
        │   ├── config/
        │   │   └── config_fed_server.json
        │   │   └── config_fed_client.json
        │   ├── custom/
        │   │   ├── [base application files]
        │   │   ├── trainer.py             ← copied from model files
        │   │   ├── validator.py           ← copied from model files
        │   │   └── config.json            ← copied from model files
        │   │   └── [other user uploaded files]
        └── meta.json                      ← copied only once (not per app)

    Args:
        model_id (UUID): model ID, which will give the name to the app folder.
        job_type (str, optional): type of job (e.g. 'standard', 'evaluation', etc.). This will cause
        a specific base application to be selected. Defaults to 'standard'.

    Raises:
        ValueError: If config.json cannot be read from S3 or is not valid JSON.
        UnknownJobTypeError: If config.json's job_type has no base template on this backend.
        FileNotFoundError: If the base files are missing.
        ModelFilesError: If the model files are missing.
        ModelFilesError: If no config.json is among the scanned model files — it is required for
            every job type, and declares the job_type that selects the base application.
        ModelFilesError: If required files for the job type are missing.
        RuntimeError: If the required-files manifest lookup returns no files for the job type,
            i.e. the manifest under FL_APP_BASE_DIR is missing or malformed, or if the completed
            bundle has missing or unexpected files.

    Returns:
        str: The destination bucket S3 path where the bundled application is located.
    """
    s3 = S3Client()

    # Construct S3 paths for base, model, and destination buckets
    model_bucket_s3_path = f"{get_settings().SCANNED_MODEL_FILES_BUCKET}/{model_id}"
    dest_bucket_s3_path = f"{get_settings().FL_APP_DESTINATION_BUCKET}/{model_id}"

    logger.debug(f"Model bucket: {model_bucket_s3_path}")
    logger.debug(f"Destination bucket: {dest_bucket_s3_path}")

    # TODO Validate that the buckets are valid S3 paths
    #

    # List objects in the model bucket
    model_files = s3.list_objects(model_bucket_s3_path)
    if not model_files:
        raise ModelFilesError("Model files missing on the S3 bucket")

    # Determine job_type from config.json. The file itself is non-negotiable — every nvflare job
    # type requires it — so refuse here rather than logging a doomed job_type=standard guess that
    # the required-files check below would reject anyway (FLIP#1053).
    input_config: dict = {}
    config_file = next((k for k in model_files if k.endswith("/config.json")), None)
    if not config_file:
        raise ModelFilesError(
            "No config.json found in the scanned model files. config.json is a required file for every "
            "nvflare job type — it declares the job_type that selects the base application. Upload it "
            "and let the scan complete, then start training again."
        )
    # We download the file
    try:
        s3_config_object = s3.get_object(config_file)
        config_object = s3_config_object["Body"].read()
        input_config = json.loads(config_object) if config_object else {}
    except Exception as e:
        logger.error(f"Error reading config.json from S3: {str(e)}.")
        raise ValueError("Error reading config.json from S3") from e

    jt = input_config.get("job_type")
    if not jt:
        logger.info("No 'job_type' found in config.json. Using job_type=standard.")
    else:
        job_type = _normalise_job_type(jt, FLBackend.NVFLARE)
        logger.info(f"job_type in config.json: {job_type}. Using it to select base application.")

    # Locate the base application for this job_type on the local FL_APP_BASE_DIR tree. This
    # bundler is the nvflare-specific path, so the backend segment is fixed:
    # <FL_APP_BASE_DIR>/nvflare/<job_type>. The templates are baked into the flip-api image
    # (FLIP#724) — there is no S3 base bucket.
    base_dir = Path(get_settings().FL_APP_BASE_DIR) / FLBackend.NVFLARE / job_type
    logger.debug(f"Base application dir: {base_dir}")
    base_rel_paths = list_local_base_files(base_dir, FLBackend.NVFLARE)
    # Rejects a malformed template (nothing deployable, no meta.json, or no app folder) before the
    # destination is touched; app/ plus any per-site app_* variant is what the model files go into.
    app_folders = _check_base_template(base_dir, base_rel_paths, FLBackend.NVFLARE)

    # Clear destination if files already exist there (e.g. from a previous training run)
    dest_files = s3.list_objects(dest_bucket_s3_path)
    if dest_files:
        s3.delete_objects(dest_files)

    # Validate required model files exist for the job type before uploading anything, so a bad
    # submission fails fast without leaving a partial bundle in the destination bucket.
    required_files = JobRequiredFiles.get_required_files(job_type, FLBackend.NVFLARE)
    if not required_files:
        # No real job type has an empty file list, so [] means the manifest lookup itself failed —
        # without this guard the bundle would sail through with zero required-file validation.
        raise RuntimeError(
            f"Required-files manifest for nvflare defines no files for job type '{job_type}' — the "
            "manifest under FL_APP_BASE_DIR is missing or malformed. This is a deployment "
            "misconfiguration, not a problem with the uploaded model files."
        )
    model_rel = {
        k.replace(f"{model_bucket_s3_path}/", "", 1) for k in model_files
    }  # relative paths of model files (i.e. without the bucket prefix)
    missing_files = [f for f in required_files if f not in model_rel]
    if len(missing_files) > 0:
        raise ModelFilesError(f"Missing required files for job type {job_type}: {', '.join(missing_files)}. ")

    # Upload the base application tree into the destination bucket (1:1 paths under base_dir)
    for rel in base_rel_paths:
        src_path = base_dir / rel
        dest_file_path = f"{dest_bucket_s3_path}/{rel}"
        logger.debug(f"Uploading base {src_path} -> {dest_file_path}")
        s3.upload_file(str(src_path), dest_file_path)

    # Copy meta.json file from model files (if it exists) to the destination bucket
    if f"{model_bucket_s3_path}/meta.json" in model_files:
        src_meta_path = f"{model_bucket_s3_path}/meta.json"
        dest_meta_path = f"{dest_bucket_s3_path}/meta.json"
        logger.debug(f"Copying meta.json {src_meta_path} -> {dest_meta_path}")
        s3.copy_object(src_meta_path, dest_meta_path)

    # Some jobs load a large model checkpoint SERVER-SIDE and don't need it on the clients:
    #   - evaluation and inference jobs: the models[*].checkpoint files, loaded by
    #     EvaluationModelLocator (an entry with no checkpoint names a model the trust already holds);
    #   - training jobs: a pretrained backbone declared via top-level SERVER_CHECKPOINT (str or
    #     list), loaded by InitialCheckpointPTModelPersistor and broadcast as the round-0 model.
    # Divert those to a server-only `server_checkpoints/` prefix so they are staged for the
    # fl-server (via the shared checkpoint volume) instead of being bundled into every
    # app*/custom/ and shipped to every client by FLARE's deploy_map (a large bundled file
    # collapses app-deploy). Mirrors the Flower backend, which keeps the checkpoint server-side.
    server_checkpoints: set[str] = set()
    # job_type is already alias-normalised (_normalise_job_type), so the plain name is exhaustive.
    if job_type in ("evaluation", "inference"):
        server_checkpoints = {
            m["checkpoint"]
            for m in input_config.get("models", {}).values()
            if isinstance(m, dict) and m.get("checkpoint")
        }
    else:
        declared = input_config.get("SERVER_CHECKPOINT")
        if isinstance(declared, str) and declared:
            server_checkpoints = {declared}
        elif isinstance(declared, list):
            server_checkpoints = {c for c in declared if isinstance(c, str) and c}
    if server_checkpoints:
        logger.info(f"Diverting server-side checkpoints out of the app bundle: {server_checkpoints}")

    # Copy model files, skipping meta.json. Server-side checkpoints go once to the server-only
    # `server_checkpoints/` prefix; every other model file is mirrored into each app*/custom/.
    for src_key in model_files:
        rel = src_key.replace(f"{model_bucket_s3_path}/", "", 1)

        # Skip meta.json as it is already copied
        if rel == "meta.json":
            continue

        if rel in server_checkpoints:
            # Copied once to a non-app prefix; never placed in app*/custom/, so FLARE's
            # deploy_map never ships it to clients. The fl-server reads it off the shared volume.
            dst_key = f"{dest_bucket_s3_path}/server_checkpoints/{rel}"
            logger.debug(f"Copying server-side checkpoint {src_key} -> {dst_key}")
            s3.copy_object(src_key, dst_key)
            continue

        for app in app_folders:
            dst_key = f"{dest_bucket_s3_path}/{app}/custom/{rel}"
            # Check if destination key exists
            if s3.object_exists(dst_key):
                logger.warning(
                    f"The file name {rel} is reserved for this base application, which contains a file with the same "
                    f"name. The researcher can't overwrite it. Skipping upload from model files."
                )
                continue
            logger.debug(f"Copying model file {src_key} -> {dst_key}")
            s3.copy_object(src_key, dst_key)

    # Verify that the destination contains exactly the files this bundler wrote.
    verify_bundle_paths(
        s3=s3,
        fl_backend=FLBackend.NVFLARE,
        base_rel_paths=base_rel_paths,
        model_files=model_files,
        app_folders=app_folders,
        model_bucket_s3_path=model_bucket_s3_path,
        dest_bucket_s3_path=dest_bucket_s3_path,
        server_checkpoints=server_checkpoints,
    )

    return dest_bucket_s3_path


def bundle_flower_application(model_id: UUID, job_type: str = DEFAULT_JOB_TYPE) -> str:
    """
    Creates the app folder from the base application files and the uploaded files.

    It uploads the local base application templates and copies the model files to the destination
    bucket. It checks if the destination bucket has any files, and if it does, it deletes them.
    After copying, it verifies that the destination contains exactly the expected files.

    Example:

    Base application files on the local FL_APP_BASE_DIR tree (baked into the image, FLIP#724):

        <FL_APP_BASE_DIR>/flower/standard/
        ├── app/
        │   └── server_app.py
        └── pyproject.toml

    Model files in the model files bucket:

        s3://model-bucket/<model_id>/
        ├── client_app.py
        ├── models.py
        ├── config.json
        └── [other user uploaded files]

    Final structure in the destination bucket:

        s3://dest-bucket/<model_id>/
        ├── app/
        │   ├── server_app.py
        │   ├── client_app.py                 ← copied from model files
        │   ├── models.py                     ← copied from model files
        │   ├── config.json                   ← copied from model files
        │   └── [other user uploaded files]
        └── pyproject.toml                    ← copied from base application (not overwritten by model files)

    Args:
        model_id (UUID): model ID, which will give the name to the app folder.
        job_type (str, optional): type of job (e.g. 'standard', 'evaluation', etc.). This will cause
        a specific base application to be selected. Defaults to 'standard'.

    Raises:
        ValueError: If config.json cannot be read from S3 or is not valid JSON.
        UnknownJobTypeError: If config.json's job_type has no base template on this backend.
        FileNotFoundError: If the base files are missing.
        ModelFilesError: If the model files are missing.
        ModelFilesError: If no config.json is among the scanned model files — it is required for
            every job type, and declares the job_type that selects the base application.
        ModelFilesError: If required files for the job type are missing.
        RuntimeError: If the required-files manifest lookup returns no files for the job type,
            i.e. the manifest under FL_APP_BASE_DIR is missing or malformed, if the base template
            yields other than exactly one app package, or if the completed bundle has missing or
            unexpected files.

    Returns:
        str: The destination bucket S3 path where the bundled application is located.
    """
    s3 = S3Client()

    # Construct S3 paths for base, model, and destination buckets
    model_bucket_s3_path = f"{get_settings().SCANNED_MODEL_FILES_BUCKET}/{model_id}"
    dest_bucket_s3_path = f"{get_settings().FL_APP_DESTINATION_BUCKET}/{model_id}"

    logger.debug(f"Model bucket: {model_bucket_s3_path}")
    logger.debug(f"Destination bucket: {dest_bucket_s3_path}")

    # TODO Validate that the buckets are valid S3 paths
    #

    # List objects in the model bucket
    model_files = s3.list_objects(model_bucket_s3_path)
    if not model_files:
        raise ModelFilesError("Model files missing on the S3 bucket")

    # Determine job_type from config.json. The file itself is non-negotiable — every flower job
    # type requires it — so refuse here rather than logging a doomed job_type=standard guess that
    # the required-files check below would reject anyway (FLIP#1053).
    config_file = next((k for k in model_files if k.endswith("/config.json")), None)
    if not config_file:
        raise ModelFilesError(
            "No config.json found in the scanned model files. config.json is a required file for every "
            "flower job type — it declares the job_type that selects the base application. Upload it "
            "and let the scan complete, then start training again."
        )
    # We download the file
    try:
        s3_config_object = s3.get_object(config_file)
        config_object = s3_config_object["Body"].read()
        input_config = json.loads(config_object) if config_object else {}
    except Exception as e:
        logger.error(f"Error reading config.json from S3: {str(e)}.")
        raise ValueError("Error reading config.json from S3") from e

    jt = input_config.get("job_type")
    if not jt:
        logger.info("No 'job_type' found in config.json. Using job_type=standard.")
    else:
        job_type = _normalise_job_type(jt, FLBackend.FLOWER)
        logger.info(f"job_type in config.json: {job_type}. Using it to select base application.")

    # Locate the base application for this job_type on the local FL_APP_BASE_DIR tree. This
    # bundler is the flower-specific path, so the backend segment is fixed:
    # <FL_APP_BASE_DIR>/flower/<job_type>. The templates are baked into the flip-api image
    # (FLIP#724) — there is no S3 base bucket.
    base_dir = Path(get_settings().FL_APP_BASE_DIR) / FLBackend.FLOWER / job_type
    logger.debug(f"Base application dir: {base_dir}")
    base_rel_paths = list_local_base_files(base_dir, FLBackend.FLOWER)
    # Rejects a malformed template (nothing deployable, no pyproject.toml, or no app/) before the
    # destination is touched. A FAB has one app package, so the returned set is exactly {app}; take
    # the destination folder from it rather than restating the name at the copy loop below, which
    # is the drift the shared is_bundled_app_dir predicate exists to prevent.
    flower_app_dirs = sorted(_check_base_template(base_dir, base_rel_paths, FLBackend.FLOWER))
    # Load-bearing: the single-element unpack below is the invariant, not a convenience. Giving
    # FLOWER a BUNDLED_APP_DIR_PREFIXES entry would make it fail as a bare "too many values to
    # unpack" from inside the bundler — the unnamed error _assert_backends_have_bundling_rules was
    # added to eliminate — so the rule is named here instead.
    if len(flower_app_dirs) != 1:
        raise RuntimeError(
            f"A Flower App Bundle has exactly one app package, but the base template at {base_dir} "
            f"yielded {flower_app_dirs}. Flower has no per-site app folders: keep "
            f"BUNDLED_APP_DIR_PREFIXES[FLBackend.FLOWER] empty, or teach this bundler and "
            f"fl-api-flower how to lay out more than one."
        )
    (flower_app_dir,) = flower_app_dirs

    # Clear destination if files already exist there (e.g. from a previous training run)
    dest_files = s3.list_objects(dest_bucket_s3_path)
    if dest_files:
        s3.delete_objects(dest_files)

    # Validate required model files exist for the job type before uploading anything, so a bad
    # submission fails fast without leaving a partial bundle in the destination bucket.
    required_files = JobRequiredFiles.get_required_files(job_type, FLBackend.FLOWER)
    if not required_files:
        # No real job type has an empty file list, so [] means the manifest lookup itself failed —
        # without this guard the bundle would sail through with zero required-file validation.
        raise RuntimeError(
            f"Required-files manifest for flower defines no files for job type '{job_type}' — the "
            "manifest under FL_APP_BASE_DIR is missing or malformed. This is a deployment "
            "misconfiguration, not a problem with the uploaded model files."
        )
    model_rel = {
        k.replace(f"{model_bucket_s3_path}/", "", 1) for k in model_files
    }  # relative paths of model files (i.e. without the bucket prefix)
    missing_files = [f for f in required_files if f not in model_rel]
    if len(missing_files) > 0:
        raise ModelFilesError(f"Missing required files for job type {job_type}: {', '.join(missing_files)}. ")

    # Upload the base application tree into the destination bucket (1:1 paths under base_dir)
    for rel in base_rel_paths:
        src_path = base_dir / rel
        dest_file_path = f"{dest_bucket_s3_path}/{rel}"
        logger.debug(f"Uploading base {src_path} -> {dest_file_path}")
        s3.upload_file(str(src_path), dest_file_path)

    # Copy model files into the template's app folder
    for src_key in model_files:
        rel = src_key.replace(f"{model_bucket_s3_path}/", "", 1)

        dst_key = f"{dest_bucket_s3_path}/{flower_app_dir}/{rel}"
        # Check if destination key exists
        if s3.object_exists(dst_key):
            logger.warning(
                f"The file name {rel} is reserved for this base application, which contains a file with the same "
                f"name. The researcher can't overwrite it. Skipping upload from model files."
            )
            continue
        logger.debug(f"Copying model file {src_key} -> {dst_key}")
        s3.copy_object(src_key, dst_key)

    verify_bundle_paths(
        s3=s3,
        fl_backend=FLBackend.FLOWER,
        base_rel_paths=base_rel_paths,
        model_files=model_files,
        app_folders={flower_app_dir},
        model_bucket_s3_path=model_bucket_s3_path,
        dest_bucket_s3_path=dest_bucket_s3_path,
    )

    return dest_bucket_s3_path


def verify_bundle_paths(
    *,
    s3: S3Client,
    fl_backend: FLBackend,
    base_rel_paths: list[str],
    model_files: list[str],
    app_folders: set[str],
    model_bucket_s3_path: str,
    dest_bucket_s3_path: str,
    server_checkpoints: set[str] | None = None,
) -> None:
    """
    Verifies that the destination contains exactly the expected bundle keys.

    Args:
        s3 (S3Client): S3 client used to list destination objects.
        fl_backend (FLBackend): Backend defining where uploaded model files belong.
        base_rel_paths (list[str]): Relative paths of the base application files (relative to the
            local base directory), each mirrored 1:1 into the destination bundle.
        model_files (list[str]): Keys of the user-uploaded model files in the source bucket.
        app_folders (set[str]): Application subfolder names that model files get mirrored into.
        model_bucket_s3_path (str): Root S3 path of the user model bucket.
        dest_bucket_s3_path (str): Root S3 path of the destination bundle bucket.
        server_checkpoints (set[str] | None): Model-file names diverted to the server-only
            ``server_checkpoints/`` prefix (NVFLARE evaluation or training jobs); expected there instead of in
            each ``app*/custom/``.

    Raises:
        RuntimeError: If any expected destination key is missing or any unexpected key is present.
    """

    # Relative paths of model files
    model_rel = {k.replace(f"{model_bucket_s3_path}/", "", 1) for k in model_files}

    # Construct the set of expected destination keys based on the base files, model files, and app folders
    expected: set[str] = set()

    # Base files (mirrored exactly)
    for rel in base_rel_paths:
        expected.add(f"{dest_bucket_s3_path}/{rel}")

    # NVFLARE copies meta.json once at the root; Flower treats it like any other model file.
    if fl_backend == FLBackend.NVFLARE and "meta.json" in model_rel:
        expected.add(f"{dest_bucket_s3_path}/meta.json")

    # NVFLARE model files go into app*/custom/; Flower model files go directly into app/.
    server_checkpoints = server_checkpoints or set()
    for rel in model_rel:
        if fl_backend == FLBackend.NVFLARE and rel == "meta.json":
            continue
        if rel in server_checkpoints:
            expected.add(f"{dest_bucket_s3_path}/server_checkpoints/{rel}")
            continue
        for app in app_folders:
            model_dir = f"{app}/custom" if fl_backend == FLBackend.NVFLARE else app
            expected.add(f"{dest_bucket_s3_path}/{model_dir}/{rel}")

    # List actual destination keys
    actual = set(s3.list_objects(dest_bucket_s3_path))

    missing = expected - actual
    unexpected = actual - expected
    if missing or unexpected:
        raise RuntimeError(
            "Bundle verification failed: the destination must contain exactly the expected files. "
            f"{len(missing)} missing files. Examples: {sorted(missing)[:10]}. "
            f"{len(unexpected)} unexpected files. Examples: {sorted(unexpected)[:10]}"
        )

    logger.info(f"Bundle verification succeeded: {len(expected)} files present.")


def get_bundle_urls(s3_path: str) -> list[str]:
    """
    Creates pre-signed URLs for the bundle files in S3 (containing the application files and model files) that the FL
    API will use for training.

    Args:
        s3_path (str): The S3 path of the bundle to get the URLs for.

    Returns:
        list[str]: A list of pre-signed URLs for the bundle files.

    Raises:
        RuntimeError: If listing the objects or generating the pre-signed URLs fails.
    """
    logger.info(f"Getting bundle URLs from {s3_path}")

    s3 = S3Client()

    try:
        # List objects in the destination S3 bucket
        files = s3.list_objects(s3_path)
    except Exception as e:
        error_msg = f"Failed to list objects in S3 bucket {s3_path}: {e}"
        logger.error(error_msg)
        raise RuntimeError(error_msg)

    # Generate presigned URLs for each object to be downloaded. The fl-api fetches them over the
    # docker network, so they are signed for the internal endpoint, not the browser-facing one.
    try:
        urls = [s3.get_presigned_url(f, audience=PresignAudience.INTERNAL) for f in files]
        return urls
    except Exception as e:
        error_msg = f"Failed to generate presigned URLs: {e}"
        logger.error(error_msg)
        raise RuntimeError(error_msg)


def list_backend_jobs(net_endpoint: str, studies: Sequence[str] = ()) -> list[IJobMetaData] | None:
    """List every job one net's FL API knows about, whatever its status.

    Unlike ``extract_current_job_data`` (the abort path, which fails loudly), this answers ``None`` when the FL API
    cannot be reached or replies with something that is not a job list. The job watchdog reads ``None`` as "unknown"
    and acts on nothing, so a briefly unavailable FL API never fails a model.

    Args:
        net_endpoint (str): The net's FL API base URL.
        studies (Sequence[str]): The NVFLARE studies to list besides the default one.

    Returns:
        list[IJobMetaData] | None: The jobs, or ``None`` if the FL API could not say.
    """
    url = f"{net_endpoint}/list_jobs"
    try:
        # Same timeout as the other FL status calls: the Flower FL API lists runs through the flwr CLI.
        response = http_get(url, timeout=30, params=_study_params(*studies))
        if not isinstance(response, list):
            raise ValueError(f"expected a list of jobs, got {type(response).__name__}")
        # pydantic's ValidationError is a ValueError, so an unknown status lands in the except below.
        return [IJobMetaData.model_validate(job) for job in response]
    except (httpx.HTTPError, ValueError) as e:
        logger.warning(f"Could not list the jobs on {url}: {e}")
        return None


def extract_current_job_data(
    net_endpoint: str, fl_backend_job_id: str, study: str | None = None
) -> IJobMetaData | None:
    """
    Extract the FL job matching ``fl_backend_job_id`` while it is running or still waiting to start.

    A waiting job counts: the backend can hold a submitted job for a long time (FLARE retries it while a
    trust lacks the resources it asks for), and an abort that left it queued would let it start later, or
    report to a model the user has since queued again (FLIP#1390).

    Args:
        net_endpoint (str): The endpoint of the FL API service.
        fl_backend_job_id (str): The FL job ID to look for.
        study (str | None): The NVFLARE study the job runs in (its project id).

    Returns:
        IJobMetaData | None: The job's metadata, or ``None`` if no running or waiting job
            matches ``fl_backend_job_id`` (the job has already ended).

    Raises:
        ValueError: If the FL server response is not a list, or more than one running
            job shares the same ID.
        pydantic.ValidationError: If a returned item does not conform to ``IJobMetaData``
            (e.g. an unknown status from a non-conforming FL-API adapter) — failing loudly
            here is intentional.
    """
    url = f"{net_endpoint}/list_jobs"
    # Same generous timeout as the other FL status checks: the Flower FL API lists runs from the
    # SuperLink and can exceed httpx's 5s default; this is polled during a run, so a 5s timeout
    # would risk flipping a healthy in-flight model to ERROR.
    current_job_data = http_get(url, timeout=30, params=_study_params(study))
    logger.debug(f"Current job data: {current_job_data}")

    # Validate the response format
    if not isinstance(current_job_data, list):
        error_msg = f"Unexpected response format from {url}: {current_job_data}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    current_job_data = [IJobMetaData.model_validate(j) for j in current_job_data]

    # Get the jobs that have not ended: running, or still waiting to start
    current_job_data = [j for j in current_job_data if j.status in (FLJobStatus.RUNNING, FLJobStatus.PENDING)]
    logger.debug(f"Running or waiting jobs: {current_job_data}")

    # Filter the fl_backend_job_id
    current_job_data = [j for j in current_job_data if j.job_id == fl_backend_job_id]
    logger.debug(f"Current job data for job ID {fl_backend_job_id}: {current_job_data}")

    if not current_job_data:
        logger.info(
            f"No running or waiting job with ID {fl_backend_job_id} on FL server {net_endpoint}; it has already ended."
        )
        return None

    # assert that there is only 1 running job with the fl_backend_job_id
    # this should not happen, but just in case
    if len(current_job_data) > 1:
        error_msg = f"Multiple running jobs found on FL server for job ID {fl_backend_job_id}. Cannot abort."
        logger.error(error_msg)
        raise ValueError(error_msg)

    return current_job_data[0]


def record_fl_api_failure(model_id: UUID, error: httpx.HTTPStatusError, session: Session) -> None:
    """Log an FL API failure and add its researcher-facing message to the activity feed."""
    from flip_api.model_services.services.model_service import add_log

    logger.exception("FL API request failed: %s", error)
    add_log(model_id, fl_api_error_message(error), session, success=False)


def _run_may_be_live(model_id: UUID, session: Session) -> bool:
    """
    Whether the FL server may still be running the model's newest job.

    A COMPLETED job has ended, though a run can outlive it (``reporting_jobs``). A DELETED job has ended too,
    unless its net is still BUSY with it (the abort of its run failed) or it was completed where a run can outlive
    its job (``run_may_outlive_job``).

    Args:
        model_id (UUID): The ID of the model.
        session (Session): The database session.

    Returns:
        bool: False when the newest job has ended and no run of the model may still report.
    """
    # Imported locally: auth.job_callback is a route dependency, not otherwise needed by this module.
    from flip_api.auth.job_callback import reporting_jobs, run_may_outlive_job

    newest = session.exec(
        select(FLJob.id, col(FLJob.status), FLJob.completed)
        .where(FLJob.model_id == model_id)
        .order_by(col(FLJob.created).desc())
        .limit(1)
    ).first()
    if newest is None:
        return True
    job_id, job_status, completed = newest
    if job_status == JobStatus.DELETED:
        held = session.exec(
            select(FLScheduler.id).where(FLScheduler.job_id == job_id, FLScheduler.status == NetStatus.BUSY)
        ).first()
        ended = not held and not run_may_outlive_job(model_id, completed, session)
    else:
        ended = job_status == JobStatus.COMPLETED
    return not ended or bool(reporting_jobs(model_id, session))


def _lock_newest_job(model_id: UUID, session: Session) -> tuple[UUID, str | None] | None:
    """
    Lock the model's newest job and re-read whether it was submitted.

    The lock is held until the caller's dequeue commits, so a submit that returns in between
    waits to write its backend job id, and its gate in ``start_training`` then sees the job DELETED.

    Args:
        model_id (UUID): The ID of the model.
        session (Session): The database session.

    Returns:
        tuple[UUID, str | None] | None: The job's id and its backend job id, or None if the model has no job.
    """
    statement = (
        select(FLJob.id, FLJob.fl_backend_job_id)
        .where(FLJob.model_id == model_id)
        .order_by(col(FLJob.created).desc())
        .limit(1)
        .with_for_update()
    )
    return session.exec(statement).first()


def abort_model_training(model_id: UUID, session: Session) -> None:
    """
    Check if the model is currently running training, and if it is, send an abort request to the FL server.

    Args:
        model_id (UUID): The ID of the model to abort
        session (Session): SQLModel session object

    Raises:
        ValueError: If the FL server is not running, or if its job list is malformed or shows
            the job more than once. The job is then left as it was. A server that gives no status
            is not an error for a job whose run has ended (``_run_may_be_live``); a malformed or
            ambiguous job list always is.
        DatabaseError: If the dequeue or a scheduler lookup fails at the DB layer — surfaced
            rather than swallowed, so a failed abort is never reported as a success.
        httpx.HTTPStatusError: If an FL API job-list or abort request fails. The error
            is recorded in the model activity feed before it is re-raised. A failed job-list
            request leaves the job as it was, and is not raised for a job whose run has ended.
        httpx.RequestError: If the job-list request fails in transit while the run may be live,
            or the abort request does.
    """
    logger.debug(f"Checking if model {model_id} is currently running...")

    # Imported locally to avoid the fl_service -> model_service -> fl_scheduler_service cycle.
    from flip_api.fl_services.services import fl_scheduler_service
    from flip_api.model_services.services.model_service import add_log

    try:
        # Both from the model's newest job, so the net asked is the one that job was submitted to.
        fl_job_id, fl_backend_job_id = get_submitted_job(model_id, session)
        net_details = fl_scheduler_service.get_net_by_job_id(fl_job_id, session)
        net_endpoint = net_details.endpoint
        net_name = net_details.name

        logger.info(f"Net info for model {model_id}: endpoint={net_endpoint}, name={net_name}")

    except (NotFoundError, ValueError) as e:
        # No backend job id (ValueError: not submitted, or the submit request is in flight) or no
        # net pinned to the newest job (NotFoundError: not picked up yet, or the net was released
        # or took another job). There is no FL server this call can ask; a run the in-flight
        # submit creates is aborted by start_training's gate (#2553).
        newest = _lock_newest_job(model_id, session)
        if isinstance(e, ValueError) and newest is not None and newest[1] is not None:
            # The submit returned between the lookup and the lock, so its gate may have passed
            # already: abort as for any submitted job.
            session.rollback()
            return abort_model_training(model_id, session)
        # The net may be BUSY with the job's pickup (#787): release it now rather than leave it
        # to the stale-BUSY watchdog. Deliberately narrow: a DatabaseError here means the
        # dequeue or lookup itself failed, and must surface as an error — not as a successful
        # abort.
        removed = fl_scheduler_service.remove_job_from_queue(model_id, session)
        released = newest is not None and fl_scheduler_service.release_net_for_job(newest[0], session)
        logger.info(
            f"Model {model_id} not currently running training; removed from queue (net released: {released}). "
            f"Reason: {e}"
        )
        # A finished or failed model (as when its project is deleted) had nothing queued to abort.
        if any(status in (JobStatus.QUEUED, JobStatus.IN_PROGRESS) for status in removed):
            add_log(model_id, "Training job aborted before start; training slot released.", session)
        return

    # The job runs in its project's NVFLARE study, and the FL API sees it only through that study's session.
    study = model_study(model_id, session)

    # The FL server is asked what it is running before anything is dequeued. If it cannot say, the
    # job stays as it was, so a retried Stop finds it and its net again.
    try:
        server_status = fetch_server_status(net_endpoint)
        logger.debug(f"Server status: {server_status}")
        if not server_status:
            raise FLServerDownError(f"FL Server not running for {model_id=}. Server status: {server_status}")
        current_job = extract_current_job_data(net_endpoint, fl_backend_job_id, study=study)
    except (FLServerDownError, httpx.HTTPError) as error:
        # Excused, for an ended job only: the FL API gives no server status, or no job list (it cannot
        # be reached, times out or answers an error status). A job list that is malformed or ambiguous
        # is not caught here, and raises for any job.
        if _run_may_be_live(model_id, session):
            if isinstance(error, httpx.HTTPStatusError):
                record_fl_api_failure(model_id, error, session)
            raise
        # The job has ended and its run with it; the net is free, though still pinned to the job.
        # There is nothing the server could be asked to abort, so not reaching it fails nothing.
        logger.warning(f"Could not ask the FL server on {net_name} about the finished job of model {model_id}: {error}")
        current_job = None

    # Removed before the abort request, so that the run's last reports are refused.
    fl_scheduler_service.remove_job_from_queue(model_id, session)

    # If the model's job is neither running nor waiting to start, it has already ended — abort is an
    # idempotent no-op. Free the net promptly instead of leaving it to the stale-BUSY watchdog.
    if current_job is None:
        fl_scheduler_service.release_net_for_job(fl_job_id, session)
        logger.info(
            f"No running or waiting FL job for model {model_id} (job ID {fl_backend_job_id}); already ended — "
            "nothing to abort."
        )
        return

    logger.debug(f"Attempting abort request for model ID: {model_id} on {net_name} (job ID: {fl_backend_job_id})")

    try:
        response = abort_job(net_endpoint, fl_backend_job_id, study=study)
    except httpx.HTTPStatusError as error:
        record_fl_api_failure(model_id, error, session)
        raise

    logger.info(f"Abort job response: {response}")

    # The dequeue above DELETEd the model's jobs, so update_fl_scheduler (which only considers
    # non-DELETED jobs) can no longer free the net — release it here now the abort is delivered.
    released = fl_scheduler_service.release_net_for_job(fl_job_id, session)
    logger.info(f"Net of model {model_id} released after abort: {released}")


def add_fl_job(model_id: UUID, trusts: list[Trust], session: Session, resources: IJobResources | None = None) -> None:
    """
    Insert a new FL job into the database with its trust participants.

    Args:
        model_id (UUID): The ID of the model for which the FL job is being created.
        trusts (list[Trust]): Trust rows participating in this job. Stored via the
            `fl_job_trust` link table — the relationship gives `job.trusts` direct
            access to full Trust ORM rows without a manual id-to-name lookup.
        session (Session): The SQLModel session to use for the database operation.
        resources (IJobResources | None): the researcher's GPU override for this run (FLIP#70), sent to
            the FL API when the job is dispatched. None keeps the job's own request or the default.

    Raises:
        Exception: If there is an error during the database operation.
    """
    logger.debug(f"Adding FL job for model ID: {model_id}")

    job = FLJob(
        model_id=model_id,
        trusts=trusts,
        num_gpus=resources.num_gpus if resources else None,
    )

    try:
        session.add(job)
        session.commit()
        session.refresh(job)  # Pull back generated fields like created timestamp
    except Exception as e:
        session.rollback()
        logger.error(f"Failed to insert FL job for model ID {model_id}: {e}")
        raise

    logger.info(f"FL job {job.id} added for model ID: {model_id}")


def has_active_fl_job(model_id: UUID, session: Session) -> bool:
    """
    Whether a model already has an FL job queued or running.

    Args:
        model_id (UUID): The ID of the model.
        session (Session): The database session.

    Returns:
        bool: True if a QUEUED or IN_PROGRESS job exists for the model.
    """
    statement = (
        select(FLJob.id)
        .where(FLJob.model_id == model_id, col(FLJob.status).in_((JobStatus.QUEUED, JobStatus.IN_PROGRESS)))
        .limit(1)
    )
    return session.exec(statement).first() is not None


def keep_fl_api_session_alive() -> None:
    """
    A periodic function to keep the FL API session alive by making a simple request.
    This is useful to prevent the session from going idle or being shut down by the server.

    TODO It is built around the FLARE backend's admin session and may need revisiting for the Flower backend.
    See https://github.com/NVIDIA/NVFlare/discussions/3526#discussioncomment-13574644
    """
    from flip_api.fl_services.get_status import fetch_server_status
    from flip_api.fl_services.services import fl_scheduler_service

    logger.info("🛟 Keeping FL API session alive ...")

    # Call every FL net's check_server_status endpoint, so each net's FL API session stays alive.
    with Session(get_engine()) as db:
        nets = fl_scheduler_service.get_nets(db)

        for net in nets:
            try:
                fetch_server_status(net.endpoint)
            except Exception as e:
                logger.error(f"Failed to send check request: {e}")
