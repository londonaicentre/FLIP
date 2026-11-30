# Copyright (c) 2026 Flower Labs GmbH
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

import json
import logging
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, status
from tomlkit import TOMLDocument, document, dumps, parse

from fl_api.schemas import (
    ClientInfoModel,
    FlowerSubmitRunCommandResponse,
    HealthResponse,
    JobMetadata,
    JobStatus,
    ServerInfoModel,
    UploadAppRequest,
    normalize_status,
)
from fl_api.utils.auth import require_fl_api_key, warn_if_fl_api_key_missing
from fl_api.utils.job_credential import JOB_CREDENTIAL_DIR_ENV
from fl_api.utils.refusals import ResearcherRefusal, researcher_refusal_handler
from fl_api.utils.serverapp_recycle import (
    FRESH_TIMEOUT_DEFAULT,
    FRESH_TIMEOUT_ENV,
    recycle_enabled,
    stop_serverapp_tasks,
    wait_for_fresh_serverapp,
)
from fl_api.utils.supervisor import (
    require_supervisor_or_opt_out,
    reset_superlink,
    supervisor_enabled,
    warn_if_supervision_off,
)
from fl_api.utils.upload import upload_application
from fl_api.utils.validation import safe_join, validate_tutorial_folder_name, warn_if_bundle_url_allow_list_empty
from fl_api.utils.version import build_identity

logger = logging.getLogger("uvicorn")

# The route map (Swagger UI, ReDoc, the OpenAPI spec) answers without the FL API key, so it is served only where
# ENV says development; any other value, or none, turns it off.
_docs_enabled = os.getenv("ENV") == "development"

app = FastAPI(
    title="FLIP FL API (Flower)",
    description="FL API for Flower deployment runtime.",
    version=build_identity() or "unknown",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)
app.add_exception_handler(ResearcherRefusal, researcher_refusal_handler)

# Every route but /health requires the hub's FL API key (fl_api/utils/auth.py); included at the end of the module.
router = APIRouter(dependencies=[Depends(require_fl_api_key)])


@app.on_event("startup")
def on_startup() -> None:
    """Report what an operator must know from the boot log, then learn which lifetime a supervised SuperLink is in."""
    warn_if_bundle_url_allow_list_empty()
    warn_if_fl_api_key_missing()
    warn_if_supervision_off()
    if supervisor_enabled():
        _run_in_background(_settle_lifetime_at_startup)
        _start_run_watcher()


_state_lock = threading.Lock()
_submission_in_progress = False

_node_mapping_lock = threading.Lock()
_node_trust_mapping: dict[str, str] = {}  # Flower node_id → trust name

# The supervised SuperLink's lifetime (#2162), under _node_mapping_lock. "idle": every trust's key is registered and
# no run is held. "run": only the selected trusts' keys (`_run_slots`), and at most one run, `_current_run_id` once
# known. A run lifetime with no known run (fl-api started during one, or a reset failed) ends when no run is active.
_lifetime: Literal["idle", "run"] = "idle"
_run_slots: set[str] = set()
_idle_slots: set[str] = set()
_current_run_id: str | None = None
# The run → model mapping: the platform run of this lifetime and the model whose job folder it runs from. In memory
# only; after a restart the next submit's cleanup removes what it named.
_run_models: dict[str, str] = {}
# On ECS, when the latest stop of the ServerApp's tasks began (upload, end of run, failed submit): a run starts only
# once the service runs tasks started after it alone. None when the last stop failed, or none since fl-api started:
# the next submit then stops them first.
_serverapp_fresh_after: datetime | None = None
# Bumped by every lifetime change, so a `flwr list` taken before one is never read as describing what followed it.
_lifetime_generation = 0
# The generation whose return to idle is under way, so many looks at one ended run start one return, not one each.
_idle_return_generation: int | None = None
# Held across every reset and the step it belongs to (a submit's list, reset, cleanup and `flwr run`), and across an
# upload, so that the end of a lifetime never deletes a job folder while it is being written.
_lifetime_lock = threading.Lock()
_run_watcher: threading.Thread | None = None
_ACTIVE_STATUSES = (JobStatus.PENDING, JobStatus.RUNNING)
# `flwr` commands are bounded by FLOWER_CLI_TIMEOUT_SECONDS, except `flwr run`, which builds and uploads the whole app
# and has FLOWER_RUN_TIMEOUT_SECONDS. flip-api's submit timeout is set from the worst case of a submit that uses them.
FLOWER_CLI_TIMEOUT_DEFAULT = 60.0
FLOWER_RUN_TIMEOUT_DEFAULT = 180.0
_SUPERVISED_NEEDS_TRUSTS = (
    "This net's SuperLink is supervised, so every run names the trusts it admits: tutorials, which name none, run "
    "only on a net with FLOWER_SUPERVISOR_DISABLED=1 (the standalone Flower composes)."
)


def _get_src_root() -> Path:
    return Path(os.getenv("FLOWER_SRC_ROOT", "/app/src"))


def _get_superlink_health_url() -> str:
    """The SuperLink's own /health route, on the one HTTP listener that serves every API (flwr>=1.40).

    Same address and trust anchor as the `flwr` CLI connection the entrypoint configures: TLS when
    SUPERLINK_ROOT_CERTIFICATES is set, plain HTTP otherwise (the standalone insecure dev stack).
    """
    address = os.getenv("SUPERLINK_ADDRESS", "").strip()
    if not address:
        return ""
    scheme = "https" if os.getenv("SUPERLINK_ROOT_CERTIFICATES", "").strip() else "http"
    return f"{scheme}://{address}/health"


def _get_healthcheck_timeout_seconds() -> float:
    raw_value = os.getenv("FLOWER_HEALTHCHECK_TIMEOUT_SECONDS", "1.0").strip()
    try:
        timeout = float(raw_value)
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        return timeout
    except ValueError:
        logger.warning(
            "Invalid FLOWER_HEALTHCHECK_TIMEOUT_SECONDS='%s'. Falling back to 1.0 seconds.",
            raw_value,
        )
        return 1.0


def _get_seconds(name: str, default: float) -> float:
    """A positive number of seconds from the environment, or ``default`` (with a warning) when it is not one."""
    raw_value = os.getenv(name, "").strip()
    if not raw_value:
        return default
    try:
        seconds = float(raw_value)
    except ValueError:
        seconds = 0.0
    if seconds > 0:
        return seconds
    logger.warning("Invalid %s='%s'. Falling back to %g seconds.", name, raw_value, default)
    return default


def _check_health(url: str, timeout: float) -> bool:
    try:
        context = None
        if url.startswith("https://"):
            context = ssl.create_default_context(cafile=os.environ["SUPERLINK_ROOT_CERTIFICATES"].strip())
        with urllib.request.urlopen(url, timeout=timeout, context=context) as response:
            return bool(response.status == status.HTTP_200_OK)
    except (urllib.error.URLError, OSError) as err:
        logger.info("Health check failed for %s: %s", url, err)
        return False


def _extract_json_from_stdout(stdout: str) -> dict[str, Any]:
    cleaned = stdout.strip()
    if not cleaned:
        raise ValueError("No output from Flower command.")

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end < 0 or end <= start:
            raise ValueError(f"Output does not contain a JSON object: {cleaned}") from None
        parsed = json.loads(cleaned[start : end + 1])

    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got: {type(parsed).__name__}")

    return parsed


def _run_flwr_command(
    command: list[str], cwd: Path, action_name: str, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    # The flwr CLI is this service's own baked venv binary (flwr is a direct dependency),
    # deliberately NOT `uvx flwr`: uvx resolves its tool environment from PyPI at call
    # time, which the egress-less LZA account cannot reach (FLIP#749). Bounded, so that a SuperLink that stops
    # answering cannot hold a request, the run watcher or the lifetime lock.
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout or _get_seconds("FLOWER_CLI_TIMEOUT_SECONDS", FLOWER_CLI_TIMEOUT_DEFAULT),
        )
    except Exception as err:
        logger.exception("Failed to run Flower %s command", action_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to {action_name} jobs: {err}",
        ) from err


def _parse_flwr_payload(result: subprocess.CompletedProcess[str], action_name: str) -> dict[str, Any]:
    if result.returncode != 0:
        stderr = result.stderr.strip()
        stdout = result.stdout.strip()
        logger.error("Flower %s failed: %s", action_name, stderr)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Flower {action_name} command failed with code {result.returncode}. stderr: {stderr} stdout: {stdout}"
            ),
        )

    try:
        return _extract_json_from_stdout(result.stdout)
    except Exception as err:
        logger.exception("Failed to parse Flower %s JSON output", action_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to parse Flower {action_name} JSON output: {err}",
        ) from err


def _resolve_job_dir(folder: str) -> Path:
    # Resolve <src_root>/<folder> with traversal containment and confirm it exists. The name
    # itself is validated by the caller (a UUID for production submit, a charset-guarded
    # folder name for tutorials) before we get here.
    job_dir = safe_join(_get_src_root(), folder)
    if not job_dir.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Job folder path does not exist: {job_dir}",
        )
    return job_dir


def _validate_tutorial_folder(tutorial_name: str) -> Path:
    # Tutorial submit: pre-baked tutorial folders (e.g. "xray_classification") are
    # submitted by name, not a UUID, so they get a charset/traversal guard instead.
    validate_tutorial_folder_name(tutorial_name)
    return _resolve_tutorial_dir(tutorial_name)


def _resolve_tutorial_dir(tutorial_name: str) -> Path:
    """Resolve a bare tutorial name to its ``<src_root>/<category>/<name>`` folder (FLIP#1500).

    The mounted tree is ``fl-tutorials/flower/<category>/<name>/`` while the submit contract stays the
    bare name, which ``validate_tutorial_folder_name`` has already confined to one safe path component,
    so the glob cannot escape ``src_root`` (a missing root globs empty). Exactly one match is required:
    none is a 400, and so is more than one — a name in two categories is a tree problem, not a choice.
    A flat ``<src_root>/<name>`` is deliberately not consulted: after a pull without ``git clean -fdX``
    the old flat folder survives as ignored caches, and it is not a tutorial.
    """
    src_root = _get_src_root()
    matches = sorted(p for p in src_root.glob(f"*/{tutorial_name}") if p.is_dir())
    if len(matches) != 1:
        found = ", ".join(str(p.relative_to(src_root)) for p in matches) or "none"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Tutorial '{tutorial_name}' must exist exactly once under {src_root}/<category>/ (found: {found})",
        )
    return matches[0]


def _get_federation_nodes(src_root: Path) -> list[dict[str, Any]]:
    """Query the SuperLink Control API for connected SuperNode statuses."""
    command = ["flwr", "federation", "list", "--federation", "@none/default", "local", "--format", "json"]
    result = _run_flwr_command(command, src_root, "federation list")
    payload = _parse_flwr_payload(result, "federation list")

    federation = payload.get("federation", {})
    nodes = federation.get("nodes", [])
    if not isinstance(nodes, list):
        logger.warning("Federation list response does not contain a valid 'nodes' list.")
        return []
    return nodes


def _parse_runs_payload(payload: dict[str, Any]) -> list[JobMetadata]:
    runs = payload.get("runs")
    if not isinstance(runs, list):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Flower list response does not contain a valid 'runs' list.",
        )

    jobs: list[JobMetadata] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        try:
            jobs.append(
                JobMetadata(
                    job_id=str(run["run-id"]),
                    status=normalize_status(run["status"]),
                )
            )
        except KeyError as err:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Flower list response contains a run missing the {err} field.",
            ) from err
    return jobs


def _list_jobs() -> list[JobMetadata]:
    result = _run_flwr_command(["flwr", "list", "local", "--format", "json"], _get_src_root(), "list")
    return _parse_runs_payload(_parse_flwr_payload(result, "list"))


# ── SuperLink lifetimes (#2162) ───────────────────────────────────────────────


def _lifetime_snapshot() -> int:
    with _node_mapping_lock:
        return _lifetime_generation


def _forget_lifetime() -> None:
    """Record a SuperLink in an unknown lifetime: a run lifetime with no known run, ended by the next look at runs."""
    global _lifetime, _run_slots, _current_run_id, _lifetime_generation
    with _node_mapping_lock:
        _node_trust_mapping.clear()
        _lifetime, _run_slots, _current_run_id = "run", set(), None
        _run_models.clear()
        _lifetime_generation += 1


def _reset(slots: list[str] | None) -> None:
    """Reset the SuperLink to the given slots' keys and record the lifetime it begins.

    Args:
        slots: The slots whose SuperNodes the new lifetime admits, a run lifetime; or None for every key, idle.

    Raises:
        HTTPException: From ``reset_superlink``. After a 502 the SuperLink admits no SuperNode and holds no run,
            which is recorded as an unknown lifetime; a 400 restarted nothing and changes nothing here.
    """
    global _lifetime, _run_slots, _idle_slots, _current_run_id, _lifetime_generation
    try:
        nodes = reset_superlink(slots)
    except HTTPException as err:
        if err.status_code != status.HTTP_400_BAD_REQUEST:
            _forget_lifetime()
        raise
    begun: Literal["idle", "run"] = "idle" if slots is None else "run"
    with _node_mapping_lock:
        _node_trust_mapping.clear()
        _node_trust_mapping.update({node_id: slot for slot, node_id in nodes.items()})
        _lifetime = begun
        if begun == "idle":
            _idle_slots, _run_slots = set(nodes), set()
        else:
            _run_slots = set(nodes)
        _current_run_id = None
        _run_models.clear()
        _lifetime_generation += 1
    logger.info("SuperLink reset to a %s lifetime admitting %s.", begun, ", ".join(sorted(nodes)) or "no trust")


def _run_in_background(target: Callable[[], None]) -> None:
    # A reset takes seconds to minutes; neither start-up nor the request that noticed a run's end waits for it.
    threading.Thread(target=target, name="flower-superlink-lifetime", daemon=True).start()


def _remove_path(path: Path) -> None:
    """Remove a file, a link (never what it points to) or a directory tree (whose links rmtree does not follow)."""
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def _is_model_folder(name: str) -> bool:
    # /upload_app names a model's job folder by its canonical UUID; anything else under the root is not one.
    try:
        return str(UUID(name)) == name
    except ValueError:
        return False


def _delete_job_folder(model_id: str) -> None:
    """Delete a model's job folder once its run's lifetime is over; the next run of the model uploads it again."""
    if not _is_model_folder(model_id):
        return
    try:
        _remove_path(_get_src_root() / model_id)
    except OSError as err:
        logger.warning("Could not delete the job folder of model %s: %s", model_id, err)


def _remove_other_models_files(model_id: str) -> None:
    """Leave the run's own job folder and credential as the only ones its ServerApp can see.

    Removes every other model's job folder under ``FLOWER_SRC_ROOT`` and every other credential in
    ``JOB_CREDENTIAL_DIR``. Entries that are not a model's (tutorial folders, the credential directory) stay.

    Raises:
        HTTPException: 500 when one cannot be removed, so the run does not start beside it.
    """
    targets = [p for p in _get_src_root().iterdir() if p.name != model_id and _is_model_folder(p.name)]
    credential_root = os.getenv(JOB_CREDENTIAL_DIR_ENV)
    if credential_root and Path(credential_root).is_dir():
        targets += [
            p for p in Path(credential_root).iterdir() if p.name != model_id and (p.is_symlink() or not p.is_dir())
        ]
    try:
        for target in targets:
            _remove_path(target)
    except OSError as err:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not remove another model's files before the run: {err}",
        ) from err


def _stop_serverapp(*, wait: bool) -> datetime:
    """Stop the ServerApp's ECS tasks and record when, or record that the stop failed, so the next submit stops them.

    Raises:
        HTTPException: From ``stop_serverapp_tasks``.
    """
    global _serverapp_fresh_after
    try:
        before = stop_serverapp_tasks(wait=wait)
    except HTTPException:
        with _node_mapping_lock:
            _serverapp_fresh_after = None
        raise
    with _node_mapping_lock:
        _serverapp_fresh_after = before
    return before


def _stop_serverapp_after_run() -> None:
    """On ECS, stop the ServerApp task once its run lifetime is over, so it does not sit through idle; no wait."""
    if not recycle_enabled():
        return
    try:
        _stop_serverapp(wait=False)
    except HTTPException as err:  # the next upload and the next submit stop it again
        logger.error("Could not stop the ServerApp task after its run: %s", err.detail)


def _await_fresh_serverapp() -> None:
    """On ECS, wait until the ServerApp service runs only tasks started after the latest stop, one of them running.

    With no successful stop recorded (fl-api restarted, or the last stop failed), the tasks running now are stopped
    first. The wait itself stops any older task it finds and waits for its containers to end.

    Raises:
        HTTPException: From ``stop_serverapp_tasks`` or ``wait_for_fresh_serverapp`` (503 when not so in time).
    """
    if not recycle_enabled():
        return
    with _node_mapping_lock:
        after = _serverapp_fresh_after
    if after is None:
        after = _stop_serverapp(wait=False)
    wait_for_fresh_serverapp(after, _get_seconds(FRESH_TIMEOUT_ENV, FRESH_TIMEOUT_DEFAULT))


def _return_to_idle(generation: int) -> None:
    """End a run lifetime: reset the SuperLink to every key, stop the ServerApp task, delete the run's job folder.

    Does nothing when the lifetime changed after ``generation`` was taken: a newer run's lifetime is not ended by
    what was seen of an older one.
    """
    global _idle_return_generation
    try:
        with _lifetime_lock:
            with _node_mapping_lock:
                if _lifetime != "run" or generation != _lifetime_generation:
                    return
                model_ids = list(_run_models.values())
            try:
                _reset(None)
            except HTTPException as err:
                logger.error("Could not return the SuperLink to idle after its run: %s", err.detail)
            # Under the lock, so it can never stop the fresh task a later upload and submit are waiting for.
            _stop_serverapp_after_run()
            for model_id in model_ids:
                _delete_job_folder(model_id)
    finally:
        # A failed return that left the lifetime as it was may be tried again by the next look.
        with _node_mapping_lock:
            if _idle_return_generation == generation:
                _idle_return_generation = None


def _spawn_return_to_idle(generation: int) -> None:
    """Return the net to idle in the background, once per generation however many looks saw its run end."""
    global _idle_return_generation
    with _node_mapping_lock:
        if _idle_return_generation == generation:
            return
        _idle_return_generation = generation
    _run_in_background(lambda: _return_to_idle(generation))


def _return_to_idle_if_done(jobs: list[JobMetadata], generation: int) -> None:
    """Return the net to idle, in the background, when ``jobs`` shows its run lifetime's run has ended.

    Args:
        jobs: The runs the SuperLink listed.
        generation: ``_lifetime_generation`` from before that list was taken.
    """
    if not supervisor_enabled():
        return
    with _node_mapping_lock:
        if _lifetime != "run" or generation != _lifetime_generation:
            return
        run_id = _current_run_id
    active = {job.job_id for job in jobs if job.status in _ACTIVE_STATUSES}
    # A known run has ended once it is not active, also when the SuperLink no longer lists it (restarted outside
    # fl-api); an unknown one once no run is.
    if (run_id not in active) if run_id is not None else not active:
        _spawn_return_to_idle(generation)


def _reconcile_run_lifetime() -> None:
    """In a run lifetime, look at the runs and return to idle if the run has ended."""
    if not supervisor_enabled():
        return
    with _node_mapping_lock:
        if _lifetime != "run":
            return
        generation = _lifetime_generation
    try:
        jobs = _list_jobs()
    except HTTPException as err:
        logger.warning("Could not list runs to see whether the run has ended: %s", err.detail)
        return
    _return_to_idle_if_done(jobs, generation)


def _watch_run_lifetime(stop: threading.Event, interval: float) -> None:
    """Every ``interval`` seconds until ``stop`` is set, return the net to idle if its run has ended.

    So the end of a run returns the net to idle within one interval, not at the next request that lists runs.
    """
    while not stop.wait(interval):
        try:
            _reconcile_run_lifetime()
        except Exception:  # the next look tries again
            logger.exception("Could not see whether the run has ended.")


def _start_run_watcher() -> None:
    """Start the one run watcher of this process (``FLOWER_RUN_WATCH_SECONDS``, default 15 s between looks)."""
    global _run_watcher
    if _run_watcher is not None and _run_watcher.is_alive():
        return
    interval = _get_seconds("FLOWER_RUN_WATCH_SECONDS", 15.0)
    _run_watcher = threading.Thread(
        target=_watch_run_lifetime, args=(threading.Event(), interval), name="flower-run-watcher", daemon=True
    )
    _run_watcher.start()


def _settle_lifetime_at_startup() -> None:
    """Return an idle or ended net to idle, and leave a run that is under way running."""
    global _lifetime, _current_run_id, _lifetime_generation
    with _lifetime_lock:
        try:
            jobs = _list_jobs()
        except HTTPException as err:
            logger.warning("Could not list runs at start-up (%s); the net goes idle once none is active.", err.detail)
            _forget_lifetime()
            return
        active = [job.job_id for job in jobs if job.status in _ACTIVE_STATUSES]
        if active:
            with _node_mapping_lock:
                _lifetime, _current_run_id = "run", active[0]
                _lifetime_generation += 1
            logger.info("Started during run %s; the net returns to idle when it ends.", active[0])
            return
        try:
            _reset(None)
        except HTTPException as err:
            logger.error("Could not reset the SuperLink to idle at start-up: %s", err.detail)


def _end_run_lifetime(run_id: str) -> None:
    """Return the net to idle, in the background, after its run lifetime's run was stopped."""
    if not supervisor_enabled():
        return
    with _node_mapping_lock:
        if _lifetime != "run" or _current_run_id != run_id:
            return
        generation = _lifetime_generation
    _spawn_return_to_idle(generation)


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", version=build_identity() or "unknown")


@router.get(
    "/check_server_status",
    status_code=status.HTTP_200_OK,
    response_model=ServerInfoModel,
)
def check_server_status() -> ServerInfoModel:
    superlink_health_url = _get_superlink_health_url()
    timeout_seconds = _get_healthcheck_timeout_seconds()

    if not superlink_health_url:
        logger.warning("SUPERLINK_ADDRESS is not configured.")
        return ServerInfoModel(status="STOPPED")

    is_running = _check_health(superlink_health_url, timeout_seconds)
    return ServerInfoModel(status="RUNNING" if is_running else "STOPPED")


@router.get(
    "/check_client_status",
    status_code=status.HTTP_200_OK,
    response_model=list[ClientInfoModel],
)
def check_client_status(
    targets: list[str] | None = Query(None),
) -> list[ClientInfoModel]:
    _reconcile_run_lifetime()
    src_root = _get_src_root()
    nodes = _get_federation_nodes(src_root)

    # Build node_id → status from the federation list
    node_statuses: dict[str, str] = {}
    for node in nodes:
        nid = str(node.get("node_id", ""))
        if nid:
            node_statuses[nid] = node.get("status", "")

    # Build name → online using the in-memory node_id → trust_name mapping
    with _node_mapping_lock:
        mapping = dict(_node_trust_mapping)
        # A trust the run did not select has no key on this lifetime's SuperLink: it is not offline, just not in it.
        not_in_run = _idle_slots - _run_slots if _lifetime == "run" and _run_slots else set()

    name_online: dict[str, bool] = {}
    for nid, name in mapping.items():
        name_online[name] = node_statuses.get(nid, "") == "online"

    # Log unmapped nodes for debugging
    mapped_ids = set(mapping.keys())
    for nid in node_statuses:
        if nid not in mapped_ids:
            logger.debug("Federation node %s has no registered trust name.", nid)

    # If targets are specified, filter; otherwise return all registered names
    target_names = targets if targets is not None else sorted(name_online.keys() | not_in_run)

    result: list[ClientInfoModel] = []
    for name in target_names:
        if name in not_in_run:
            client_status = "NOT_IN_RUN"
        else:
            client_status = "CONNECTED" if name_online.get(name, False) else "DISCONNECTED"
        result.append(ClientInfoModel(name=name, status=client_status))
    return result


@router.get("/list_runs", status_code=status.HTTP_200_OK, response_model=list[JobMetadata])
@router.get("/list_jobs", include_in_schema=False)  # alias, hide from docs
def list_runs() -> list[JobMetadata]:
    generation = _lifetime_snapshot()
    jobs = _list_jobs()
    _return_to_idle_if_done(jobs, generation)
    return jobs


def _submit_from_job_dir(
    job_dir: Path,
    label: str,
    *,
    apply_config_toml: bool = True,
    trusts: list[str] | None = None,
    model_id: str | None = None,
) -> str:
    """Submit the app in ``job_dir`` with `flwr run`, on a supervised net in a SuperLink lifetime of its own.

    Args:
        job_dir: The folder holding the app.
        label: How the logs and errors name the submission.
        apply_config_toml: False for a tutorial, which runs on its own pyproject.toml values.
        trusts: The slots whose SuperNodes the run admits; required on a supervised net, None for a tutorial.
        model_id: The model whose job folder this is; None for a tutorial.

    Returns:
        The Flower run id.
    """
    global _submission_in_progress

    # config.toml holds the run-config overrides for this app. It may sit on a
    # read-only bind mount, so rather than mutating it we merge flip-job-dir into a
    # temp copy and pass that to `flwr run` -- flwr also rejects mixing a config
    # file with inline key=value overrides, so everything goes through one file.
    #
    # A tutorial submit (apply_config_toml=False) skips config.toml, which carries the
    # settings the tutorial is uploaded to the platform with, so flwr runs the tutorial's
    # own pyproject.toml values; only flip-job-dir is passed (FLIP#1432).
    config_toml_path = job_dir / "app" / "config.toml"

    with _state_lock:
        if _submission_in_progress:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another Flower submission is in progress.",
            )
        _submission_in_progress = True

    run_config_path: str | None = None
    try:
        command = ["flwr", "run", ".", "local", "--format", "json"]
        run_config_doc: TOMLDocument | None = None
        if not apply_config_toml:
            logger.info("Tutorial submit: using %s's pyproject.toml run config, not its config.toml.", label)
            run_config_doc = document()
        elif config_toml_path.is_file():
            logger.info("Using config.toml overrides from %s for job submission.", job_dir)
            run_config_doc = parse(config_toml_path.read_text())
        else:
            logger.warning("No config.toml found in %s. Using default configuration.", job_dir)
        if run_config_doc is not None:
            # flip-job-dir points the evaluation ServerApp at the app directory,
            # where the model checkpoint lives.
            run_config_doc["flip-job-dir"] = str(config_toml_path.parent)
            fd, run_config_path = tempfile.mkstemp(suffix=".toml", prefix="flwr-run-config-")
            os.close(fd)
            Path(run_config_path).write_text(dumps(run_config_doc))
            command += ["--run-config", run_config_path]

        if not supervisor_enabled():
            return _flwr_run(command, job_dir, label)
        if not trusts:  # the routes refuse this first; a supervised net never starts a run open to every trust
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_SUPERVISED_NEEDS_TRUSTS)
        with _lifetime_lock:
            return _run_in_own_lifetime(command, job_dir, label, trusts, model_id)
    finally:
        with _state_lock:
            _submission_in_progress = False
        if run_config_path is not None:
            os.unlink(run_config_path)


def _flwr_run(command: list[str], job_dir: Path, label: str) -> str:
    try:
        result = _run_flwr_command(
            command, job_dir, "submit", _get_seconds("FLOWER_RUN_TIMEOUT_SECONDS", FLOWER_RUN_TIMEOUT_DEFAULT)
        )
    except HTTPException as err:
        raise HTTPException(
            status_code=err.status_code,
            detail=f"Failed to submit job from folder {label}: {err.detail}",
        ) from err

    response_payload = _parse_flwr_payload(result, "submit")
    logger.info("Raw Flower submit response payload: %s", response_payload)

    # Check if Flower reported a failure
    if not response_payload.get("success", True):
        error_msg = response_payload.get("error-message") or response_payload.get("error", "Unknown error from Flower")
        logger.error("Flower run command failed: %s", error_msg)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Flower run failed: {error_msg}",
        )

    resp = FlowerSubmitRunCommandResponse.model_validate(response_payload)

    logger.info(
        "Submitted Flower job from '%s' using command: %s",
        label,
        " ".join(command),
    )
    return resp.run_id


def _run_in_own_lifetime(command: list[str], job_dir: Path, label: str, trusts: list[str], model_id: str | None) -> str:
    """Start the run on a SuperLink reset to its trusts' keys alone, under ``_lifetime_lock``.

    Flower's strategy waits for its minimum number of SuperNodes itself, so nothing here waits for them. On ECS the
    run starts only once the ServerApp service runs tasks started after the latest stop alone. Any failure after the
    reset was asked for returns the net to idle, and stops the ServerApp task, before it is raised.

    The wait for that task holds the lock, which costs nothing: a status route never takes it, and a return to idle
    that a look at the runs starts meanwhile finds a newer lifetime once the lock is free and does nothing.
    """
    global _current_run_id, _lifetime_generation
    if any(job.status in _ACTIVE_STATUSES for job in _list_jobs()):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A Flower run is in progress on this net; another starts once it has ended.",
        )
    try:
        _reset(trusts)
        if model_id is not None:
            _remove_other_models_files(model_id)
        _await_fresh_serverapp()
        run_id = _flwr_run(command, job_dir, label)
    except Exception:
        try:
            _reset(None)
        except HTTPException as err:
            logger.error("Could not return the SuperLink to idle after a failed submit: %s", err.detail)
        _stop_serverapp_after_run()
        raise
    with _node_mapping_lock:
        _current_run_id = run_id
        if model_id is not None:
            _run_models[run_id] = model_id
        _lifetime_generation += 1
    return run_id


@router.post("/submit_run/{job_folder}", status_code=status.HTTP_200_OK, response_model=str)
@router.post("/submit_job/{job_folder}", include_in_schema=False)  # alias flip-api calls with a UUID
def submit_run(job_folder: UUID, trusts: list[str] | None = Query(None)) -> str:
    """Submit the uploaded application in ``job_folder`` to the Flower control plane.

    Args:
        job_folder (UUID): The Central Hub model_id. The uploaded application lives in
            ``FLOWER_SRC_ROOT/<model_id>`` (created by ``/upload_app/{model_id}``), so the
            submit "job folder" and the upload "model_id" are the same UUID — flip-api calls
            this via the ``/submit_job`` alias. FastAPI rejects any non-UUID path segment
            with 422 before the handler runs, so the folder name is guaranteed safe.
        trusts (list[str] | None): The kit slots (``Trust_<N>``) selected for the run. Required on a
            supervised net, whose SuperLink then admits only their SuperNodes; ignored on an opted-out one.

    Returns:
        str: The Flower run id of the submitted job.
    """
    require_supervisor_or_opt_out()
    if supervisor_enabled() and not trusts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="trusts must name at least one trust slot (Trust_<N>): the run admits only their SuperNodes.",
        )
    model_id = str(job_folder)
    return _submit_from_job_dir(_resolve_job_dir(model_id), model_id, trusts=trusts, model_id=model_id)


@router.post("/submit_tutorial/{tutorial_name}", status_code=status.HTTP_200_OK, response_model=str)
def submit_tutorial(tutorial_name: str) -> str:
    # Tutorial path: pre-baked tutorial folders are submitted by name (not a UUID), e.g.
    # `xray_classification`. Charset/traversal-guarded, contained under the src root.
    # Runs on the tutorial's own pyproject.toml values, not its platform config.toml. A tutorial selects no trusts,
    # so it runs only on a net opted out of supervision (the standalone composes), never on a supervised one.
    require_supervisor_or_opt_out()
    if supervisor_enabled():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_SUPERVISED_NEEDS_TRUSTS)
    return _submit_from_job_dir(_validate_tutorial_folder(tutorial_name), tutorial_name, apply_config_toml=False)


def _find_terminal_run(src_root: Path, run_id: str) -> JobMetadata | None:
    """Return the run's JobMetadata if it exists and is already terminal, else None.

    Used to make ``DELETE /abort_run`` idempotent: a failed ``flwr stop`` followed by a
    ``flwr list`` showing the run in a terminal state is treated as a successful no-op.
    """
    list_command = ["flwr", "list", "local", "--format", "json"]
    list_result = _run_flwr_command(list_command, src_root, "list")
    if list_result.returncode != 0:
        return None
    try:
        payload = _extract_json_from_stdout(list_result.stdout)
    except ValueError:
        return None
    for run in payload.get("runs", []):
        if isinstance(run, dict) and str(run.get("run-id")) == run_id:
            try:
                metadata = JobMetadata(job_id=run_id, status=normalize_status(run["status"]))
            except KeyError:
                # Unlike _parse_runs_payload (which raises), this is a best-effort idempotency
                # probe: a malformed run means "can't confirm terminal" -> None -> 500 fallthrough.
                return None
            if metadata.status in (JobStatus.FINISHED, JobStatus.FAILED, JobStatus.STOPPED):
                return metadata
            return None
    return None


@router.delete("/abort_run/{run_id}", status_code=status.HTTP_200_OK, response_model=JobMetadata)
@router.delete("/abort_job/{run_id}", include_in_schema=False)  # alias, hide from docs
def abort_run(run_id: int) -> JobMetadata:
    # Flower run ids are integers (flwr Context.run_id: int). Typing the path param as int
    # makes FastAPI reject any non-numeric value with 422 before it can reach the `flwr
    # stop` argv, closing the command-line-injection surface; downstream code keeps using
    # the string form.
    src_root = _get_src_root()
    run_id_str = str(run_id)
    command = ["flwr", "stop", run_id_str, "local", "--format", "json"]
    result = _run_flwr_command(command, src_root, "stop")

    if result.returncode == 0:
        # A successful `flwr stop` means the run is stopped. `flwr stop --format json`
        # emits {"success": true, "run-id": ...} with no status field, so the post-abort
        # status is unconditionally STOPPED — same as fl-api-base's /abort_job.
        outcome = JobMetadata(job_id=run_id_str, status=JobStatus.STOPPED)
    else:
        # `flwr stop` failed: the run may already be terminal. Aborting an already-terminal
        # run must be idempotent — fall back to `flwr list` and return its terminal status.
        terminal = _find_terminal_run(src_root, run_id_str)
        if terminal is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to abort job {run_id_str}: {result.stderr.strip()}",
            )
        outcome = terminal
    _end_run_lifetime(run_id_str)
    return outcome


@router.post("/upload_app/{model_id}", status_code=status.HTTP_200_OK)
def upload_app(model_id: UUID, body: UploadAppRequest) -> dict[str, Any]:
    """
    Upload an application to the server.

    Args:
        model_id (UUID): The ID of the model to associate the application with.
        body (UploadAppRequest): The request body containing the application details.

    Returns:
        dict[str, Any]: The status of the upload, with the GPU request it recorded (never enforced on Flower).
    """
    upload_dir = _get_src_root()
    with _lifetime_lock:
        # The same check a submit makes: the SuperLink's own runs, not fl-api's lifetime, which ends only after.
        if supervisor_enabled() and any(job.status in _ACTIVE_STATUSES for job in _list_jobs()):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A Flower run is in progress on this net; the next app is uploaded once it has ended.",
            )
        if recycle_enabled():
            # On ECS, before any file of the bundle is written: no ServerApp task that existed until now sees it.
            _stop_serverapp(wait=True)
        reply = upload_application(str(model_id), body, upload_dir=upload_dir)
        # The folder now belongs to the model's next run: the end of an earlier lifetime that ran it keeps it.
        with _node_mapping_lock:
            for run_id in [run_id for run_id, model in _run_models.items() if model == str(model_id)]:
                del _run_models[run_id]
    return reply


app.include_router(router)
