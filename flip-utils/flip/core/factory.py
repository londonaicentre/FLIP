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
FLIP Factory.

This module provides the FLIP() factory function that returns the appropriate
FLIP implementation based on job type and environment.
"""

from flip.constants.flip_constants import FlipConstants
from flip.constants.job_types import JobType, JobTypeStr
from flip.core.base import FLIPBase


def FLIP(job_type: JobType | JobTypeStr = JobType.STANDARD) -> FLIPBase:
    """
    Factory function to create the FLIP instance for a job.

    This is the main entry point for users to create FLIP instances. Every job type gets the same
    implementation, chosen by the environment: ``FLIPStandardDev`` when ``LOCAL_DEV`` is set,
    ``FLIPStandardProd`` otherwise.

    Args:
        job_type: One of "standard", "evaluation", "fed_opt", "inference"
                  or a JobType enum value. Defaults to "standard".

    Returns:
        FLIPBase: The FLIP instance for the environment.

    Raises:
        ValueError: If ``job_type`` is not a JobType value.

    Examples:
        Create a standard FLIP instance:

        .. code-block:: python

            flip = FLIP()
            df = flip.get_dataframe(project_id, query)

        Name the job type:

        .. code-block:: python

            flip = FLIP(job_type="evaluation")

        Use the enum-based job type:

        .. code-block:: python

            from flip.constants import JobType
            flip = FLIP(job_type=JobType.EVALUATION)
    """
    try:
        JobType(job_type)
    except ValueError:
        valid_types = [t.value for t in JobType]
        raise ValueError(f"Unknown job_type: {job_type}. Must be one of {valid_types}")

    from flip.core.standard import FLIPStandardDev, FLIPStandardProd

    return FLIPStandardDev() if FlipConstants.LOCAL_DEV else FLIPStandardProd()
