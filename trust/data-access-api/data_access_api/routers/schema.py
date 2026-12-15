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

from typing import Any

from pydantic import BaseModel, Field


class CohortQueryInput(BaseModel):
    """Represents the input for a cohort query."""

    encrypted_project_id: str = Field(
        ...,
        description="The unique identifier for the central hub project",
        json_schema_extra={"example": "12345"},
    )
    query_id: str = Field(
        ...,
        description="The unique identifier for the query",
        json_schema_extra={"example": "1"},
    )
    query_name: str = Field(
        ...,
        description="A human-readable name for the query",
        json_schema_extra={"example": "Sample Query"},
    )
    query: str = Field(
        ...,
        description="The raw SQL query to execute",
        json_schema_extra={"example": "SELECT * FROM omop.image_occurrence"},
    )
    trust_id: str = Field(
        ...,
        description="The unique identifier for the trust",
        json_schema_extra={"example": "trust_001"},
    )


class DataframeQuery(BaseModel):
    """Represents the input for a dataframe query."""

    encrypted_project_id: str = Field(
        ...,
        description="The encrypted identifier for the central hub project",
        json_schema_extra={"example": "encrypted_12345"},
    )
    query: str = Field(
        ...,
        description="The raw SQL query to execute",
        json_schema_extra={"example": "SELECT * FROM omop.image_occurrence"},
    )


class AccessionIdsQuery(DataframeQuery):
    """Input for ``POST /cohort/accession-ids``."""

    fresh: bool = Field(
        default=False,
        description="Ask OMOP which approved accessions are imaging studies now, rather than read the saved list",
    )


class StatisticsResponse(BaseModel):
    """Represents the response for a statistics query."""

    query_id: str
    trust_id: str
    record_count: int
    # Distinct patients behind ``record_count`` (FLIP#2582): the two differ for an imaging cohort
    # (one row per study) and a tabular cohort with one row per visit. Set only for a cohort that
    # cleared the threshold, whose age and sex charts already sum to it; 0 when suppressed, so a
    # suppressed or policy-denied response is unchanged in shape.
    subject_count: int = 0
    created: str
    data: list[dict[str, Any]]
    # True when the count was privacy-suppressed for being below ``COHORT_QUERY_THRESHOLD``.
    # A genuine zero is suppressed identically to a 1..N-1 count, so this never reveals
    # whether >=1 patient matched; it only tells the hub/UI to render a "below-threshold"
    # chip instead of a bare 0 that reads as "no data available". See issue #519.
    suppressed: bool = False


class AccessionIdsResponse(BaseModel):
    """Represents the response for an accession-ids query."""

    accession_ids: list[str] = Field(
        ...,
        description="The accession IDs of the cohort, in query order.",
    )


class SnapshotResponse(BaseModel):
    """What ``POST /cohort/snapshot`` froze — aggregates only, no ids and no row-level data."""

    row_count: int = Field(..., description="Rows the query of record returned at approval")
    columns: list[str] = Field(..., description="Column names the query of record returned at approval")
    has_accessions: bool = Field(
        ...,
        description="Whether the frozen membership includes accession ids (i.e. the project pulls imaging)",
    )
    snapshot_at: str = Field(..., description="ISO-8601 UTC timestamp of snapshot creation")
    query_hash: str = Field(
        ...,
        description="SHA-256 of the normalised query of record (drift detection, not a control)",
    )


class SnapshotCreateRequest(DataframeQuery):
    """Input for ``POST /cohort/snapshot``: freeze a project's approved cohort membership.

    There is deliberately no way to replace a membership already frozen: a repeated request returns the frozen
    record's facts, so a re-queued snapshot can never let the cohort grow.
    """


class SnapshotDeleteRequest(BaseModel):
    """Input for ``POST /cohort/snapshot/delete``."""

    encrypted_project_id: str = Field(
        ...,
        description="The encrypted identifier for the central hub project",
        json_schema_extra={"example": "encrypted_12345"},
    )
