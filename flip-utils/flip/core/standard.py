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
Standard FLIP Implementation.

This module contains the production and development implementations of FLIP
for the standard, evaluation, fed_opt and inference job types.
"""

import atexit
import contextlib
import json
import math
import os
import shutil
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, override

import pandas as pd
import requests
from pydantic import ValidationError
from requests import HTTPError

from flip.constants.flip_constants import MASK_RESOURCE, XNAT_ARCHIVE_DIR, FlipConstants, ModelStatus, ResourceType
from flip.core.base import FLIPBase
from flip.core.masks import NiftiImage, check_mask_name, labels_json
from flip.exceptions import ResultsUploadError
from flip.schemas import DEFAULT_X_AXIS_LABEL, FLLogEvent, TrainingLog, TrainingMetrics
from flip.utils.utils import Utils

# (connect, read) bound on every hub call (update_status, send_metrics,
# send_handled_exception, send_event). The surrounding try/except arms cannot
# catch a hang — a hub that accepts TCP and then stalls would otherwise freeze
# the FL loop at the call site; send_event and send_metrics run inside result
# acceptance, the worst place to block.
_HUB_POST_TIMEOUT_SECONDS: tuple[int, int] = (5, 30)


def _trust_internal_headers() -> dict[str, str]:
    """Return the auth header sent on every trust-internal call.

    Used on outbound calls to imaging-api and data-access-api. The receiver
    (in the FLIP repo) compares the value with a constant-time compare against
    its own copy of the same per-trust key.

    Returns:
        dict[str, str]: Single-entry dict mapping the configured header name to
        the trust-internal service key.
    """
    return {FlipConstants.TRUST_INTERNAL_SERVICE_KEY_HEADER: FlipConstants.TRUST_INTERNAL_SERVICE_KEY}


def _join_url(base: object, path: str) -> str:
    """Join a base URL with a path, tolerating a trailing slash on the base.

    Pydantic v2 serializes a host-only ``HttpUrl`` with a trailing slash
    (e.g. ``http://data-access-api:8000/``), so naive f-string concatenation
    with ``/cohort/dataframe`` yields a double slash (``//cohort/dataframe``)
    that Starlette does not route — producing a spurious ``404 Not Found``.
    Normalising the base before joining keeps every trust-internal and
    hub-internal call working regardless of whether the configured URL carries
    a trailing slash. See FLIP#652.

    Args:
        base: The base URL (``str`` or pydantic ``HttpUrl``).
        path: The path to append (a leading slash is optional).

    Returns:
        str: ``<base-without-trailing-slash>/<path-without-leading-slash>``.
    """
    return f"{str(base).rstrip('/')}/{path.lstrip('/')}"


# The header the hub reads a job's credential from (flip_api.auth.job_callback.JOB_CREDENTIAL_HEADER).
JOB_CREDENTIAL_HEADER = "X-Job-Credential"


def _job_credential(model_id: str) -> str | None:
    """Read the hub credential of the model's job, left by the FL API in ``JOB_CREDENTIAL_DIR``.

    Args:
        model_id (str): The hub's model id, which names the file.

    Returns:
        str | None: The credential, or None when there is none to read: a run submitted outside the
        hub, or by a hub that mints none.
    """
    if not FlipConstants.JOB_CREDENTIAL_DIR:
        return None
    try:
        return Path(FlipConstants.JOB_CREDENTIAL_DIR, model_id).read_text()
    except OSError:
        return None


def _hub_internal_headers(model_id: str) -> dict[str, str]:
    """Return the auth headers sent on every hub-internal call about a model.

    Used by fl-server on the Central Hub for outbound calls to flip-api
    (update_status, send_metrics, send_handled_exception, send_event). The hub
    checks the job credential against the one it minted for this model's job, so
    a job can report on its own model only. Distinct boundary from the
    trust-internal key — a leak in one trust never affects this hub-side path and
    vice versa.

    Args:
        model_id (str): The model the call is about.

    Returns:
        dict[str, str]: The model's job credential, or nothing when there is none.
    """
    credential = _job_credential(model_id)
    return {JOB_CREDENTIAL_HEADER: credential} if credential else {}


# (connect, read) bound on the PUT of one results part to the object store.
_PART_PUT_TIMEOUT_SECONDS: tuple[int, int] = (5, 600)
# imaging-api's layout of a study: three XNAT reads of up to 30 s each, and the approved-cohort check.
_LAYOUT_TIMEOUT_SECONDS: tuple[int, int] = (5, 150)
_PART_PUT_ATTEMPTS = 3


class _FilePart:
    """The next ``length`` bytes of an open file as a sized, streamed request body.

    Sized so ``requests`` sends a Content-Length rather than chunked encoding, which S3 refuses.
    """

    def __init__(self, file: BinaryIO, length: int) -> None:
        self._file = file
        self._length = length

    def __len__(self) -> int:
        return self._length

    def __iter__(self) -> Iterator[bytes]:
        remaining = self._length
        while remaining:
            chunk = self._file.read(min(remaining, 1024 * 1024))
            remaining -= len(chunk)
            yield chunk


def _upload_file_via_hub(file_path: Path, model_id: str) -> None:
    """Upload a results file as a multipart upload the hub starts, presigns part by part and completes.

    The hub routes are ``flip_api.private_services.results_upload``; each call presents the job's
    credential, so the hub only signs for this model's own file, and only for the size declared here.

    Args:
        file_path (Path): The file to upload; it keeps its name.
        model_id (str): The model the results belong to.

    Raises:
        requests.RequestException: If a hub call fails.
        ResultsUploadError: If a part still fails after its retries.
    """
    endpoint = _join_url(FlipConstants.FLIP_API_INTERNAL_URL, f"model/{model_id}/results-upload")
    size = file_path.stat().st_size

    def hub(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = requests.post(
            endpoint + path, json=payload, headers=_hub_internal_headers(model_id), timeout=_HUB_POST_TIMEOUT_SECONDS
        )
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body

    started = hub("", {"file_name": file_path.name, "size": size})
    upload, part_size = started["upload"], started["part_size"]

    etags = []
    try:
        with file_path.open("rb") as file:
            for part_number in range(1, math.ceil(size / part_size) + 1):
                offset = (part_number - 1) * part_size
                for _ in range(_PART_PUT_ATTEMPTS):
                    # A fresh URL per attempt: each is short-lived.
                    url = hub("/part", {"upload": upload, "part_number": part_number})["url"]
                    file.seek(offset)
                    try:
                        response = requests.put(
                            url, data=_FilePart(file, min(part_size, size - offset)), timeout=_PART_PUT_TIMEOUT_SECONDS
                        )
                        response.raise_for_status()
                        break
                    except requests.RequestException as e:
                        failure = type(e).__name__
                else:
                    # Named by type only: the exception's message carries the signed URL.
                    raise ResultsUploadError(f"Uploading part {part_number} failed: {failure}")
                etags.append(response.headers["ETag"])
    except Exception:
        # Have the hub discard the parts sent so far. It does so itself when completing fails.
        with contextlib.suppress(requests.RequestException):
            hub("/abort", {"upload": upload})
        raise

    hub("/complete", {"upload": upload, "etags": etags})


def _resource_params(resource: ResourceType) -> dict[str, str]:
    """The query that selects one XNAT resource on imaging-api's download routes."""
    assessor_type = "assessor" if resource == ResourceType.SEGMENTATION else "scan"
    return {"assessor_type": assessor_type, "resource_type": resource.value}


def _under(root: Path, relative: str) -> Path:
    """A path imaging-api named, which must stay inside ``root``."""
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{relative!r} leaves {root}")
    return root / path


_study_dir_path: Path | None = None


def _study_dir() -> Path:
    """This process's directory for streamed or linked studies: created on first use, removed at exit."""
    global _study_dir_path
    if _study_dir_path is None:
        _study_dir_path = Path(tempfile.mkdtemp(prefix="flip-studies-"))
        atexit.register(shutil.rmtree, _study_dir_path, ignore_errors=True)
    return _study_dir_path


class FLIPStandardProd(FLIPBase):
    """Production implementation of FLIP for standard job types.

    Method usage by FL role:

    **Server-only** (fl-server on Central Hub → calls flip-api):
        - ``update_status()`` — update model training status
        - ``send_metrics()`` — forward per-client training/evaluation metrics
        - ``send_handled_exception()`` — forward client exception logs
        - ``send_event()`` — forward structured FL log events
        - ``upload_results_to_s3()`` — upload trained model to S3
        - ``cleanup()`` — remove a local path after upload

    **Client-only** (fl-client on trust side → calls local trust APIs):
        - ``get_dataframe()`` — fetch cohort data from data-access-api
        - ``get_by_accession_number()`` — download a study's images/resources from imaging-api
        - ``add_resource()`` — stage a per-accession resource under the client's images dir
    """

    @override
    def get_dataframe(self, project_id: str, query: str) -> pd.DataFrame:
        """
        Retrieves the dataframe from the trust OMOP using the SQL query.
        Calls the FLIP data-access-api.

        Args:
            project_id (str): Project identifier
            query (str): SQL query

        Returns:
            pd.DataFrame: The cohort rows the trust's query projects — accession ids plus any other
            columns for an imaging cohort, whatever the query selects for a tabular-only one.
        """
        self.check_query(query)
        self.check_project_id(project_id)

        self.logger.info("Attempting to fetch dataframe for imaging project...")

        payload = {
            "encrypted_project_id": project_id,
            "query": query,
        }

        endpoint = _join_url(FlipConstants.DATA_ACCESS_API_URL, "cohort/dataframe")

        response = requests.post(
            endpoint,
            json=payload,
            headers=_trust_internal_headers(),
        )

        # Do not log response.text: this body is the cohort's patient rows, and these INFO lines are
        # shipped to the trust's shared log store where a later job could read them (FLIP-SR-051).
        self.logger.info(f"Received response status code: {response.status_code}")

        response.raise_for_status()

        content = json.loads(response.text)

        df = pd.DataFrame(data=content)

        self.logger.info(f"Successfully fetched dataframe ({len(df)} rows)")

        return df

    @override
    def get_by_accession_number(
        self,
        project_id: str,
        accession_id: str,
        resource_type: ResourceType | list[ResourceType] = ResourceType.NIFTI,
    ) -> Path:
        """
        Calls the imaging-service to return a filepath that contains images downloaded from XNAT
        based on the accession number.

        Args:
            project_id (str): The ID of the project.
            accession_id (str): The accession ID of the imaging study.
            resource_type (ResourceType | list[ResourceType]): The type of resource to download. Defaults to
            ResourceType.NIFTI.

        Returns:
            Path: Path to the downloaded data for that accession_id.
        """
        self.check_project_id(project_id)
        self.check_accession_id(accession_id)
        resources = self.check_resource_type(resource_type)

        self.logger.info(f"Attempting to download {resources} images for {accession_id}")

        payload = {
            "encrypted_central_hub_project_id": project_id,
            "accession_id": accession_id,
        }

        if FlipConstants.IMAGES_TRANSPORT == "stream":
            return self._stream_study(payload, resources, accession_id)
        if FlipConstants.IMAGES_TRANSPORT == "archive":
            return self._link_study(payload, resources, accession_id)

        endpoint = _join_url(FlipConstants.IMAGING_API_URL, f"download/images/{FlipConstants.NET_ID}")

        for resource in resources:
            response = requests.post(
                endpoint,
                json=payload,
                params=_resource_params(resource),
                headers=_trust_internal_headers(),
            )
            self.logger.info(f"Received response status code: {response.status_code}")

            response.raise_for_status()

            self.logger.info(f"Successfully downloaded {resource} images for {accession_id}")

            imaging_service_response_json = response.json()

        return Path(imaging_service_response_json["path"])

    def _stream_study(self, payload: dict[str, str], resources: list[ResourceType], accession_id: str) -> Path:
        """Fetch each resource as a tar from imaging-api and extract it under this process's own study directory.

        For a job pod with no mount of the net's images folder (FLIP#1049): the directory holds this job's studies
        alone and goes with the process.
        """
        endpoint = _join_url(FlipConstants.IMAGING_API_URL, f"download/images/{FlipConstants.NET_ID}/stream")
        for resource in resources:
            response = requests.post(
                endpoint,
                json=payload,
                params=_resource_params(resource),
                headers=_trust_internal_headers(),
                stream=True,
            )
            response.raise_for_status()
            response.raw.decode_content = True
            with tarfile.open(fileobj=response.raw, mode="r|") as tar:
                tar.extractall(_study_dir(), filter="data")
            self.logger.info(f"Streamed {resource} images for {accession_id}")
        return _study_dir() / accession_id

    def _link_study(self, payload: dict[str, str], resources: list[ResourceType], accession_id: str) -> Path:
        """Lay the study out, in this process's own study directory, as links into XNAT's archive.

        For a job pod that mounts its project's directory of XNAT's archive read-only (FLIP#1857): imaging-api
        names each file's place in the archive and in the layout a download has, and nothing is copied. XNAT keeps
        assessor resources elsewhere, and a session shared in from another project under that project's directory,
        so those are streamed.
        """
        endpoint = _join_url(FlipConstants.IMAGING_API_URL, f"download/images/{FlipConstants.NET_ID}/layout")
        streamed = [r for r in resources if _resource_params(r)["assessor_type"] == "assessor"]
        for resource in resources:
            if resource in streamed:
                continue
            response = requests.post(
                endpoint,
                json=payload,
                params={"resource_type": resource.value},
                headers=_trust_internal_headers(),
                timeout=_LAYOUT_TIMEOUT_SECONDS,
            )
            if response.status_code == 409:  # not all in this project's directory of the archive
                self.logger.warning(f"Streaming {resource} images for {accession_id}: {response.text[:200]}")
                streamed.append(resource)
                continue
            if not response.ok:
                # The study and imaging-api's reason stay in the trust's log: Flower forwards a client's exception
                # text to the hub.
                self.logger.error(f"imaging-api could not lay out {accession_id}: {response.text[:200]}")
                raise HTTPError(f"imaging-api could not lay out a study: {response.status_code}", response=response)
            for file in response.json()["files"]:
                link = _under(_study_dir(), file["path"])
                target = _under(Path(XNAT_ARCHIVE_DIR), file["archive"])
                if not target.is_file():
                    raise FileNotFoundError(f"{target} is not in the mounted XNAT archive, or its group cannot read it")
                link.parent.mkdir(parents=True, exist_ok=True)
                link.unlink(missing_ok=True)  # a later round links the study again
                link.symlink_to(target)
            self.logger.info(f"Linked {resource} images for {accession_id}")
        if streamed:
            self._stream_study(payload, streamed, accession_id)
        return _study_dir() / accession_id

    @override
    def add_resource(
        self,
        project_id: str,
        accession_id: str,
        scan_id: str,
        resource_id: str,
        files: list[str],
        exist_ok: bool = False,
    ) -> None:
        """
        Calls the imaging-service to upload image(s) to XNAT based on the accession number,
        scan ID, and resource ID.

        Args:
            project_id (str): Unique project identifier
            accession_id (str): Accession ID to upload the resource to
            scan_id (str): ID of the scan to upload
            resource_id (str): Type of resource that is being uploaded (e.g. NIFTI)
            files (list[str]): Paths of the files to upload, relative to this net's upload folder,
                ``IMAGES_DIR/NET_ID/upload``: write each file there first. The same on both transports.
            exist_ok (bool): Replace a file of the same name already in the resource instead of raising
                ``FileExistsError``. Defaults to False.

        Raises:
            FileExistsError: If ``exist_ok`` is False and a file of the same name is already in the resource
                (imaging-api answers 409).
            requests.HTTPError: If imaging-api answers with any other error status.
        """
        if not isinstance(project_id, str):
            raise TypeError(f"expect project id to be string, but got {type(project_id)}")

        if not isinstance(accession_id, str):
            raise TypeError(f"expect accession_id to be string, but got {type(accession_id)}")

        if not isinstance(scan_id, str):
            raise TypeError(f"expect scan_id to be string, but got {type(scan_id)}")

        if not isinstance(resource_id, str):
            raise TypeError(f"expect resource_id to be string, but got {type(resource_id)}")

        if not isinstance(files, list):
            raise TypeError(f"expect files to be List, but got {type(files)}")

        self.logger.info(
            f"Attempting to add resources for experiments/{accession_id}/scans/{scan_id}/resources/{resource_id}"
        )

        payload = {
            "encrypted_central_hub_project_id": project_id,
            "accession_id": accession_id,
            "scan_id": scan_id,
            "resource_id": resource_id,
            "files": files,
            "exist_ok": exist_ok,
        }

        endpoint = _join_url(FlipConstants.IMAGING_API_URL, f"upload/images/{FlipConstants.NET_ID}")

        if FlipConstants.IMAGES_TRANSPORT != "mount":
            # No mount of the net's upload folder: the files travel in the request, each named by the same
            # relative path the mount route takes (FLIP#1049).
            upload_dir = Path(FlipConstants.IMAGES_DIR) / FlipConstants.NET_ID / "upload"
            with ExitStack() as stack:
                parts = [("files", (f, stack.enter_context(open(upload_dir / f, "rb")))) for f in files]
                response = requests.put(
                    f"{endpoint}/files",
                    data={key: value for key, value in payload.items() if key != "files"},
                    files=parts,
                    headers=_trust_internal_headers(),
                )
        else:
            response = requests.put(
                endpoint,
                json=payload,
                headers=_trust_internal_headers(),
            )

        if response.status_code == 409:  # XNAT kept a file of the same name (FLIP#1488)
            detail = response.json().get("detail", response.text)
            raise FileExistsError(f"imaging-api did not upload to {accession_id}: {detail}")
        response.raise_for_status()

        self.logger.info(
            f"Successfully uploaded resources for experiments/{accession_id}/scans/{scan_id}/resources/{resource_id}"
        )

    @override
    def update_status(self, model_id: str, new_model_status: ModelStatus) -> bool:
        """
        Updates the model status on the Central Hub.

        Args:
            model_id (str): Unique model identifier.
            new_model_status (ModelStatus): New model status value.

        Returns:
            bool: True if the hub accepted the update, False if it failed (the failure is logged, not raised).
        """
        if Utils.is_valid_uuid(model_id) is False:
            raise ValueError(f"Invalid model ID: {model_id}, cant update model status")

        endpoint = _join_url(FlipConstants.FLIP_API_INTERNAL_URL, f"model/{model_id}/status/{new_model_status.value}")

        self.logger.info(f"Attempting to update model status to [{new_model_status}]")
        try:
            self.logger.info(
                f"Sending PUT request to {endpoint} with model ID: {model_id} and new status: {new_model_status}"
            )
            response = requests.put(
                endpoint,
                headers=_hub_internal_headers(model_id),
                timeout=_HUB_POST_TIMEOUT_SECONDS,
            )
            self.logger.info(f"Received response status code: {response.status_code}")
            response.raise_for_status()

            self.logger.info(f"Successfully updated model status to [{new_model_status}]")
            return True
        except HTTPError as http_err:
            self.logger.error(
                f"An http error occurred when updating the model status, see exception below | status code "
                f"{http_err.response.status_code}"
            )
            self.logger.exception(http_err)
        except Exception as e:
            self.logger.error("Something went wrong when updating the model status, see exception below")
            self.logger.exception(e)
        return False

    @override
    def send_metrics(
        self,
        client_name: str,
        model_id: str,
        label: str,
        value: float,
        global_round: int,
        x_value: float | None = None,
        x_label: str | None = None,
    ) -> None:
        """
        Sends a finite metric value to the Central Hub, without interrupting training.

        Invalid metric values/coordinates and reporting failures are logged and dropped.

        Args:
            client_name (str): The name of the client.
            model_id (str): The ID of the model.
            label (str): The label of the metric.
            value (float): The value of the metric.
            global_round (int): Provenance — the FL global round the metric is reported in (never the
                plot coordinate).
            x_value (float | None): The x-coordinate the metric is plotted at; ``None`` plots it at
                ``global_round`` (the schema backfills it). A non-finite value drops the whole
                point here; the backend handlers sanitize it to ``None`` before calling.
            x_label (str | None): Label naming the x-axis; falls back to "Global Rounds" when not given.
        """
        try:
            # Validation belongs inside the guard: a NaN/Inf raises before HTTP serialization,
            # and an invalid point must not abort the FL run (FLIP#625).
            # model_validate lets None x_value reach the schema's global-round backfill.
            # A falsy x_label still selects the default rather than sending a blank axis title.
            payload = TrainingMetrics.model_validate(
                {
                    "fl_client_name": client_name,
                    "global_round": global_round,
                    "label": label,
                    "result": value,
                    "x_value": x_value,
                    "x_label": x_label or DEFAULT_X_AXIS_LABEL,
                }
            ).model_dump()
            endpoint = _join_url(FlipConstants.FLIP_API_INTERNAL_URL, f"model/{model_id}/metrics")
            self.logger.info(f"Attempting to send metrics raised by {client_name}...")

            response = requests.post(
                endpoint,
                json=payload,
                headers=_hub_internal_headers(model_id),
                timeout=_HUB_POST_TIMEOUT_SECONDS,
            )
            self.logger.info(f"Received response status code: {response.status_code}")
            response.raise_for_status()

            self.logger.info(f"Successfully sent metrics for {client_name}")
        except ValidationError as validation_err:
            self.logger.warning(
                "Dropping invalid metric %s from %s for model %s: %s", label, client_name, model_id, validation_err
            )
        except HTTPError as http_err:
            self.logger.error(
                f"An http error occurred when sending metrics, see exception below | status code "
                f"{getattr(http_err.response, 'status_code', 'unknown')}"
            )
            self.logger.exception(http_err)
        except Exception as e:
            self.logger.error("Something went wrong when sending metrics, see exception below")
            self.logger.exception(e)

    @override
    def send_handled_exception(self, formatted_exception: str, client_name: str | None, model_id: str) -> None:
        """
        Sends a handled exception to the Central Hub.

        Args:
            formatted_exception (str): The formatted exception message.
            client_name (str | None): The name of the client that raised the exception.
                None when the client cannot be identified (e.g. a Flower reply that
                crashed before its first healthy response), in which case the hub
                records the exception model-level rather than rejecting it.
            model_id (str): The ID of the model associated with the exception.
        """
        if not isinstance(formatted_exception, str):
            raise TypeError(f"formatted_exception must be type str but got {type(formatted_exception)}")

        if client_name is not None and not isinstance(client_name, str):
            raise TypeError(f"client_name must be type str or None but got {type(client_name)}")

        if Utils.is_valid_uuid(model_id) is False:
            raise ValueError(f"Invalid model ID: {model_id}, unable to send exception")

        # success=False so the hub persists (and the UI shows) a failure row —
        # the ingest default is success=True.
        payload = TrainingLog(
            fl_client_name=client_name,
            log=formatted_exception,
            success=False,
        ).model_dump()

        endpoint = _join_url(FlipConstants.FLIP_API_INTERNAL_URL, f"model/{model_id}/logs")

        self.logger.info(f"Attempting to send the exception raised by {client_name} to the Central Hub...")

        try:
            response = requests.post(
                endpoint,
                json=payload,
                headers=_hub_internal_headers(model_id),
                timeout=_HUB_POST_TIMEOUT_SECONDS,
            )
            self.logger.info(f"Received response status code: {response.status_code}")
            response.raise_for_status()

            self.logger.info(f"Successfully sent the exception raised by {client_name}")
        except HTTPError as http_err:
            self.logger.error(
                f"An http error occurred when sending the exception to the Central Hub, "
                f"see exception below | status code {http_err.response.status_code}"
            )
            self.logger.exception(http_err)
        except Exception as e:
            self.logger.error("Something went wrong when sending the exception to the Central Hub, see exception below")
            self.logger.exception(e)

    @override
    def send_event(
        self,
        model_id: str,
        event_type: FLLogEvent,
        global_round: int | None,
        client_name: str | None = None,
        details: dict[str, Any] | None = None,
        success: bool = True,
    ) -> None:
        """
        Sends a typed round-progress event to the Central Hub.

        Facts only — the hub composes display text at serve time. Best-effort:
        a failed post and a payload that fails validation are logged and never
        break training. Only an invalid ``model_id`` raises — a deliberate
        precondition, matching ``send_handled_exception``.

        Args:
            model_id (str): The ID of the model the event belongs to.
            event_type (FLLogEvent): Which round event this is.
            global_round (int | None): The 1-based federated round; None only for a
                round-less event (``flip.schemas.ROUND_LESS_EVENTS``).
            client_name (str | None): FL client identity for trust-attributed
                events; None for hub-attributed ones.
            details (dict[str, Any] | None): Event-specific facts.
            success (bool): Whether the event marks a healthy step.
        """
        if Utils.is_valid_uuid(model_id) is False:
            raise ValueError(f"Invalid model ID: {model_id}, unable to send event")

        endpoint = _join_url(FlipConstants.FLIP_API_INTERNAL_URL, f"model/{model_id}/logs")

        self.logger.info(f"Attempting to send {event_type} (round {global_round}) to the Central Hub...")

        try:
            # Constructed inside the guard: send_event runs inside result
            # acceptance, so a malformed fact must be dropped, not raised.
            payload = TrainingLog(
                fl_client_name=client_name,
                event_type=event_type,
                global_round=global_round,
                details=details,
                success=success,
            ).model_dump(mode="json")

            response = requests.post(
                endpoint,
                json=payload,
                headers=_hub_internal_headers(model_id),
                # The except arms cannot catch a hang: a hub that accepts TCP
                # and then stalls would freeze result acceptance mid-round.
                timeout=_HUB_POST_TIMEOUT_SECONDS,
            )
            self.logger.info(f"Received response status code: {response.status_code}")
            response.raise_for_status()

            self.logger.info(f"Successfully sent {event_type} for round {global_round}")
        except HTTPError as http_err:
            self.logger.error(
                f"An http error occurred when sending a round event to the Central Hub, "
                f"see exception below | status code {http_err.response.status_code}"
            )
            self.logger.exception(http_err)
        except Exception as e:
            self.logger.error("Something went wrong when sending a round event to the Central Hub, see exception below")
            self.logger.exception(e)

    @override
    def upload_results_to_s3(self, results_folder: Path, model_id: str) -> None:
        """
        Zips the results folder and uploads it to the model's results on the Central Hub.

        The upload goes through URLs the hub presigns for this job's own file, so the FL server holds
        no object-store credentials (``_upload_file_via_hub``).

        Args:
            results_folder (Path): The folder containing results to upload
            model_id (str): The model UUID for which results are being uploaded

        Raises:
            ResultsUploadError: If zipping or uploading fails.
        """
        self.logger.info(f"Attempting to upload results folder {results_folder} for model {model_id} ...")

        zip_name = datetime.now().strftime("%Y%m%d_%H%M%S")

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                zip_file = Path(shutil.make_archive(str(Path(tmpdir) / zip_name), "zip", results_folder))
                self.logger.info(f"Zip file created at: {zip_file}")

                _upload_file_via_hub(zip_file, model_id)

                self.logger.info("Upload of the results .zip successful")

        except Exception as e:
            # catch-all: ensures you still get a consistent exception type at the boundary
            self.logger.exception("Unexpected failure in upload_results_to_s3 for model_id=%s", model_id)
            raise ResultsUploadError("Unexpected failure uploading results to S3") from e

    @override
    def cleanup(self, path: Path) -> None:
        """Cleans up local files by deleting the specified path."""
        self.logger.info(f"Cleaning up path: {path}")
        try:
            shutil.rmtree(path)
        except Exception as e:
            self.logger.error(f"Failed to clean up path: {path}, see exception below")
            self.logger.exception(e)
            raise Exception(f"Failed to clean up path: {path}") from e


class FLIPStandardDev(FLIPBase):
    """Development implementation of FLIP for standard job types."""

    @override
    def get_dataframe(self, project_id: str, query: str) -> pd.DataFrame:
        """
        Retrieves the dataframe from the specified CSV path.

        Args:
            project_id (str): Project identifier (validated but not used in dev)
            query (str): SQL query (validated but not used in dev)

        Returns:
            pd.DataFrame: Dataframe from the DEV_DATAFRAME CSV file.
        """
        self.check_project_id(project_id)
        self.check_query(query)

        # No accession_id requirement (FLIP#1071): a tabular-only cohort has none, and the prod
        # client never checked — it returns whatever columns the trust's cohort query projects.
        df = pd.read_csv(FlipConstants.DEV_DATAFRAME)

        self.logger.info("Successfully fetched dataframe")

        return df

    @override
    def get_by_accession_number(
        self,
        project_id: str,
        accession_id: str,
        resource_type: ResourceType | list[ResourceType] = ResourceType.NIFTI,
    ) -> Path:
        """
        Returns the path to the image directory for a specific accession ID.

        Args:
            project_id (str): Project identifier
            accession_id (str): Accession ID to retrieve
            resource_type (ResourceType | list[ResourceType]): Type of imaging resource (not used in dev)

        Returns:
            Path: Path to the accession_id folder within the images folder.
        """
        accession_id_path = Path(FlipConstants.DEV_IMAGES_DIR) / accession_id
        if not os.path.isdir(accession_id_path):
            os.makedirs(accession_id_path, exist_ok=True)
            self.logger.info(
                f"[DEV] Accession ID {accession_id} directory {accession_id_path} does not exist. Created a blank one."
            )

        return accession_id_path

    @override
    def add_resource(
        self,
        project_id: str,
        accession_id: str,
        scan_id: str,
        resource_id: str,
        files: list[str],
        exist_ok: bool = False,
    ) -> None:
        """Log only in dev mode - no actual upload."""
        self.logger.info(
            "[DEV] Resource → add %s file(s) to accession=%s scan=%s resource=%s exist_ok=%s",
            len(files),
            accession_id,
            scan_id,
            resource_id,
            exist_ok,
        )

    @override
    def add_mask(
        self,
        project_id: str,
        accession_id: str,
        scan_id: str,
        mask: NiftiImage,
        name: str,
        labels: dict[int, str | dict[str, Any]],
        resource_id: str = MASK_RESOURCE,
    ) -> None:
        """Check the labels and keep the mask under DEV_MASKS_DIR when it is set - nothing is uploaded."""
        check_mask_name(name)
        labels_json(labels)
        if FlipConstants.DEV_MASKS_DIR:
            folder = Path(FlipConstants.DEV_MASKS_DIR) / accession_id
            folder.mkdir(parents=True, exist_ok=True)
            mask.to_filename(str(folder / name))
        self.logger.info(
            "[DEV] Mask → %s with %s label(s) to accession=%s scan=%s resource=%s",
            name,
            len(labels),
            accession_id,
            scan_id,
            resource_id,
        )

    @override
    def update_status(self, model_id: str, new_model_status: ModelStatus) -> bool:
        """Log only in dev mode - no actual status update, so there is nothing to fail."""
        self.logger.info("[DEV] Status → %s", new_model_status)
        return True

    @override
    def send_metrics(
        self,
        client_name: str,
        model_id: str,
        label: str,
        value: float,
        global_round: int,
        x_value: float | None = None,
        x_label: str | None = None,
    ) -> None:
        """Log only in dev mode - no actual metrics sending."""
        self.logger.info(
            "[DEV] Metric → %s=%0.4f (%s, global_round=%s, x_value=%s, x_label=%s)",
            label,
            value,
            client_name,
            global_round,
            x_value,
            x_label,
        )

    @override
    def send_handled_exception(self, formatted_exception: str, client_name: str | None, model_id: str) -> None:
        """Log only in dev mode - no actual exception sending."""
        self.logger.info("[DEV] Exception → reported from %s", client_name)

    @override
    def send_event(
        self,
        model_id: str,
        event_type: FLLogEvent,
        global_round: int | None,
        client_name: str | None = None,
        details: dict[str, Any] | None = None,
        success: bool = True,
    ) -> None:
        """Log only in dev mode - no actual event sending."""
        self.logger.info("[DEV] Event → %s (round %s) from %s", event_type, global_round, client_name or "hub")

    @override
    def upload_results_to_s3(self, results_folder: Path, model_id: str) -> None:
        """Log only in dev mode - no actual upload."""
        self.logger.info("[DEV] Upload → results from %s", results_folder)

    @override
    def cleanup(self, path: Path) -> None:
        """
        Log only in dev mode - no actual deletion of any files.
        """
        self.logger.info("[DEV] Cleanup → %s", path)
