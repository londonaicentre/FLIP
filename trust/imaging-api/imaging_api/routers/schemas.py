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

import string
import uuid
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from imaging_api.config import get_settings

XNAT_PORT = get_settings().XNAT_PORT
XNAT_AETITLE = get_settings().XNAT_AETITLE

# Blocks the three characters most likely to enable structural XML injection
# in the XNAT projectData payload built by imaging_api.services.projects. This
# is not exhaustive — ElementTree also escapes " and ' where they're significant
# (attribute values), but project_name lands as element text where they aren't,
# so blocking them at this layer is unnecessary. The serializer is the canonical
# defence; this validator is the trust-boundary fail-fast that returns a 422
# instead of letting the corrupted entity reach XNAT.
_XML_FORBIDDEN_CHARS = ("<", ">", "&")

# Accession IDs, scan IDs and resource IDs become path segments in XNAT URLs
# issued with the XNAT service-admin session. Reject unsafe input at the request
# boundary as well as quoting it at the URL sinks, before any filesystem guard.
#
# Charset: RFC 3986 §2.3 *unreserved* characters — the only characters that
# are never percent-encoded and never a URL delimiter, so a value composed
# solely of them cannot change the structure of a URL.  They also contain no
# path separator on any OS, which is why the same set covers the filesystem
# cache path. (see #908)
#
# Dot-segment: RFC 3986 §5.2.4 — only a segment that is *entirely* "." or ".."
# is collapsed during path resolution, which is the urllib3 behaviour that made
# the original blind-SSRF possible.  A value like "ACC..123" is harmless in
# both a URL and a filesystem path.
_URL_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")


def _validate_url_path_segment(value: str) -> str:
    """Rejects values that could traverse or inject into an XNAT URL.

    Args:
        value (str): The caller-supplied identifier.

    Returns:
        str: The unchanged value when it is safe.

    Raises:
        ValueError: If the value is empty, an RFC 3986 §5.2.4 dot-segment, or
            contains a character outside the RFC 3986 §2.3 unreserved set.
    """
    if not value:
        raise ValueError("must not be empty")
    if value in (".", ".."):
        raise ValueError("must not be a dot-segment ('.' or '..')")
    if not set(value) <= _URL_UNRESERVED:
        raise ValueError("must contain only RFC 3986 unreserved characters [A-Za-z0-9._~-]")
    return value


# Known XNAT resource labels accepted on the download route. Matches the
# flip-utils ResourceType enum (flip/constants/flip_constants.py: DICOM, NIFTI,
# SEG, ALL) — the only in-tree caller of this route — kept in sync here.
ResourceType = Literal["DICOM", "NIFTI", "SEG", "ALL"]


class _AccessionIdRequest(BaseModel):
    """Shared shape and validation for request bodies carrying a PACS accession ID."""

    accession_id: str

    @field_validator("accession_id")
    @classmethod
    def _reject_unsafe_accession_id(cls, v: str) -> str:
        return _validate_url_path_segment(v)


# #########################
# Users
# #########################


class User(BaseModel):
    """Represents a user profile on XNAT."""

    # XNAT omits lastModified for never-modified users (e.g. a freshly configured
    # admin that has only logged in), so it must be optional — otherwise parsing
    # the user list fails and project creation 500s.
    lastModified: int | None = None
    username: str
    enabled: bool
    id: int
    secured: bool
    email: EmailStr
    verified: bool
    firstName: str
    lastName: str
    lastSuccessfulLogin: int | None = None


class CreateUser(BaseModel):
    """Represents a 'create user request' for XNAT."""

    username: str
    password: str
    email: EmailStr
    firstName: str
    lastName: str
    enabled: bool = True  # Default to True


class CreatedUser(BaseModel):
    """Represents a user created on XNAT.

    Carries the AES-encrypted, host-less setup path (an XNAT alias-token link) the new user
    follows to set their own password — never a password. See FLIP-PT-079.
    """

    username: str
    encrypted_setup_path: str
    email: EmailStr


class UpdateUser(BaseModel):
    email: EmailStr
    enabled: bool


class CentralHubUser(BaseModel):
    id: UUID
    email: EmailStr
    is_disabled: bool = False


# #########################
# Projects
# #########################


class CreateProject(BaseModel):
    """Represents a 'create project request' for XNAT."""

    id: str  # This is the XNAT project ID
    secondary_id: str  # This is the central hub project ID
    name: str
    description: str = ""


class Project(BaseModel):
    """Represents a project on XNAT."""

    pi_firstname: str
    secondary_ID: str
    pi_lastname: str
    name: str
    description: str | None = None
    ID: str
    URI: str


class CreatedProject(BaseModel):
    """Represents a project created on XNAT."""

    ID: UUID
    name: str
    created_users: list[CreatedUser]
    added_users: list[User]


class CentralHubProject(BaseModel):
    """Represents a project on the central hub from which an imaging project is created on XNAT."""

    project_id: UUID  # This is the central hub project ID
    trust_id: UUID
    project_name: str
    query: str
    users: list[CentralHubUser] = []
    dicom_to_nifti: bool = True

    @field_validator("project_name")
    @classmethod
    def _reject_xml_control_chars(cls, v: str) -> str:
        if any(c in v for c in _XML_FORBIDDEN_CHARS):
            raise ValueError(f"project_name must not contain XML control characters {_XML_FORBIDDEN_CHARS}")
        return v


class Subject(BaseModel):
    """
    Short representation of a subject on XNAT, it is the result of the REST API call

    ``GET f"{XNAT_URL}/data/projects/{project_id}/subjects"``
    """

    id: str = Field(..., alias="ID")
    label: str
    insert_date: str
    project: str
    insert_user: str
    uri: str = Field(..., alias="URI")


class Experiment(BaseModel):
    """
    Short representation of an experiment on XNAT, it is the result of the REST API call

    ``GET f"{XNAT_URL}/data/experiments?project={project_id}"``
    """

    id: str = Field(..., alias="ID")
    label: str
    date: str
    project: str
    insert_date: str
    xsiType: str = Field(..., alias="xsiType")
    uri: str = Field(..., alias="URI")
    subject_assessor_data_id: str | None = Field(None, alias="xnat:subjectassessordata/id")


# #########################
# Imaging
# #########################


class RegisteredPacs(BaseModel):
    """One queryable PACS registered in XNAT."""

    pacs_id: int = Field(..., alias="pacsId")
    ae_title: str | None = Field(None, alias="aeTitle")
    default: bool


class PacsStatus(BaseModel):
    """Represents the status of a PACS system."""

    pacs_id: int = Field(..., alias="pacsId")
    successful: bool
    ping_time: int = Field(..., alias="pingTime")
    created: int
    enabled: bool
    timestamp: int
    id: int
    disabled: int = Field(..., alias="disabled")
    # Every queryable PACS registered in XNAT, the default included, listed and not pinged. Set by the ping that
    # names no id.
    registered: list[RegisteredPacs] | None = None


class Patient(BaseModel):
    id: str
    name: str
    sex: str


class Study(BaseModel):
    """A DQR study; anonymised responses may omit descriptive tags."""

    study_instance_uid: str = Field(..., alias="studyInstanceUid")
    study_description: str = Field(default="", alias="studyDescription")
    accession_number: str = Field(..., alias="accessionNumber")
    study_date: str = Field(..., alias="studyDate")
    modalities_in_study: list[str] = Field(..., alias="modalitiesInStudy")
    referring_physician_name: str = Field(default="", alias="referringPhysicianName")
    patient: Patient


class StudyQuery(BaseModel):
    """Represents a study query for PACS through XNAT DQR. It names no PACS, so DQR uses its default one."""

    accession_number: str = Field(..., alias="accessionNumber")
    modality: str | None = Field(default="", alias="modality")


class ImportStudy(BaseModel):
    """Represents a study to be imported via DQR."""

    study_instance_uid: str = Field(..., alias="studyInstanceUid")
    accession_number: str = Field(..., alias="accessionNumber")
    relabel_map: dict[str, str] = Field(default={}, alias="relabelMap")

    # The accession number becomes XNAT's session label via set_relabel_map();
    # it then round-trips the same download URL accession_id has to pass, so
    # enforce that rule at import time — a value that passed import but fails
    # the route validator would 422 on every download for the life of the
    # experiment ("silently dropped study", #908) rather than at the boundary.
    @field_validator("accession_number")
    @classmethod
    def _validate_accession_number(cls, v: str) -> str:
        return _validate_url_path_segment(v)

    def set_relabel_map(self) -> None:
        """Sets the relabel_map dictionary for subject and session."""
        self.relabel_map = {
            "Subject": str(uuid.uuid4()),  # Generate new UUID for Subject
            "Session": self.accession_number,
        }

    def __init__(self, **data: object) -> None:
        """Initializes the ImportStudy instance and sets the relabel_map."""
        super().__init__(**data)
        self.set_relabel_map()


class ImportStudyRequest(BaseModel):
    """Represents an image import request for DQR."""

    # Resolved from XNAT at request time (the default query/retrieve PACS) and overwritten in
    # services/imaging.py before the request is sent, so a caller-supplied value has no effect. Kept on
    # the model because the resolved id is assigned here and serialised onward to DQR, whose import —
    # unlike its query — does not fall back to the default PACS; the description says so in the
    # OpenAPI schema rather than leaving a knob that silently does nothing.
    pacs_id: int | None = Field(
        default=None,
        alias="pacsId",
        description="Resolved from XNAT server-side; any value supplied here is ignored.",
    )
    # The C-MOVE destination the PACS is told to send to. DQR matches this against a registered
    # SCP receiver by exact AE title and port, so it must equal what configure-xnat.sh registered.
    ae_title: str = Field(default=XNAT_AETITLE, alias="aeTitle")
    port: int = Field(default=XNAT_PORT, alias="port")
    project_id: str = Field(..., alias="projectId")
    force_import: bool = Field(default=True, alias="forceImport")
    studies: Annotated[list[ImportStudy], Field(..., min_length=1)]

    @model_validator(mode="before")
    @classmethod
    def deduplicate_and_parse_studies(cls, data: dict) -> dict:
        """Deduplicates and parses studies before validation.

        Args:
            data (dict): The raw input payload being validated. ``data["studies"]`` may contain
                ``dict`` entries or already-parsed ``ImportStudy`` instances.

        Returns:
            dict: The same payload with ``studies`` replaced by a de-duplicated list of
            ``ImportStudy`` instances keyed by ``study_instance_uid``.
        """
        # Make sure studies exist in raw input
        studies = data.get("studies", [])
        if studies:
            # Convert dicts to ImportStudy instances, if not already
            parsed_studies = [ImportStudy.model_validate(study) for study in studies]
            # Deduplicate by studyInstanceUid
            unique_studies = {study.study_instance_uid: study for study in parsed_studies}
            data["studies"] = list(unique_studies.values())
        return data


class ImportStudyResponse(BaseModel):
    """Represents the response from an import request."""

    # There are more fields in the response, but we only need these for now.
    # Also, most of the fields are also in the request, so we don't need to
    # repeat them here.
    id: int
    pacs_id: int = Field(alias="pacsId")
    status: str
    accession_number: str = Field(alias="accessionNumber")
    queued_time: int = Field(alias="queuedTime")
    created: int
    priority: int


# #########################
# Retrieval
# #########################


class ImportStatus(BaseModel):
    """Tracks the status of imported studies."""

    successful: list[str] = []
    failed: list[str] = []
    processing: list[str] = []
    queued: list[str] = []
    queue_failed: list[str] = []


class ImportStatusCount(BaseModel):
    """Tracks the status of imported studies."""

    successful_count: int = 0
    failed_count: int = 0
    processing_count: int = 0
    queued_count: int = 0
    queue_failed_count: int = 0


class ProjectRetrieval(BaseModel):
    """Represents a project retrieval."""

    project_creation_completed: bool = False
    import_status: ImportStatusCount = ImportStatusCount()


# #########################
# Download
# #########################


class DownloadImagesRequestData(_AccessionIdRequest):
    """Represents a request to download images."""

    encrypted_central_hub_project_id: str


class DownloadImagesResponse(BaseModel):
    path: str


class StudyFile(BaseModel):
    """One file of a study: its place in a download, and in the project's directory of XNAT's archive."""

    path: str
    archive: str


class StudyLayoutResponse(BaseModel):
    files: list[StudyFile]


class ProjectArchiveResponse(BaseModel):
    """The XNAT project this trust holds for a hub project, and whether XNAT has archived a session in it."""

    xnat_project_id: str
    archived: bool


# ##########################
# Upload
# ##########################
class UploadDataRequest(_AccessionIdRequest):
    """Represents a request to upload data."""

    encrypted_central_hub_project_id: str
    scan_id: str
    resource_id: str
    files: list[str]
    exist_ok: bool = False

    @field_validator("scan_id", "resource_id")
    @classmethod
    def _reject_unsafe_path_segment(cls, v: str) -> str:
        return _validate_url_path_segment(v)
