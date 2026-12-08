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

"""Fetch a cohort's studies one at a time, skipping the ones imaging-api cannot serve (FLIP#677).

One study whose images cannot be fetched must not end a federated run for every site. imaging-api
answers 404 for a study it does not hold for the project, such as one whose imaging resource is empty;
:class:`StudyFetcher` skips that study and counts it. Any other error (a 5xx, a wrong key, a timeout, a
full disk) is about the site rather than one study, so it is raised as it is. When too large a share of
the cohort is skipped, :meth:`StudyFetcher.check` stops the run with a message that names the counts.

The counts reach the researcher as per-site metrics (:meth:`StudyFetcher.metrics`), which the app
reports the way it reports its losses: ``SummaryWriter.add_scalar`` on NVFLARE, the reply's
``MetricRecord`` on Flower. Accession ids stay in the trust's own log.
"""

import logging
from pathlib import Path

import pandas as pd
import requests

from flip.constants.flip_constants import ResourceType
from flip.core.base import FLIPBase
from flip.exceptions import TooFewStudiesError

# Below this share of the cohort's studies fetched, the run stops: a minority of missing studies is a data
# gap, a majority usually means the image pull has not finished or the job asks for the wrong resource type.
DEFAULT_MIN_FETCHED_FRACTION = 0.5

logger = logging.getLogger(__name__)


class StudyFetcher:
    """Fetches each study of a site's cohort, skips the ones imaging-api has no images for, and counts both.

    Usage::

        fetcher = StudyFetcher(flip, project_id, ResourceType.NIFTI, config.get("MIN_FETCHED_FRACTION"))
        for accession_id in dataframe["accession_id"]:
            folder = fetcher.fetch(accession_id)
            if folder is None:
                continue
            ...
        fetcher.check()
    """

    def __init__(
        self,
        flip: FLIPBase,
        project_id: str,
        resource_type: ResourceType | list[ResourceType],
        min_fetched_fraction: float | None = None,
    ) -> None:
        """
        Args:
            flip (FLIPBase): The FLIP client, ``FLIP()``.
            project_id (str): The FLIP project id.
            resource_type (ResourceType | list[ResourceType]): Passed to ``get_by_accession_number``.
            min_fetched_fraction (float | None): The share of studies, in ``[0, 1]``, that must be fetched for
                :meth:`check` to pass. None means :data:`DEFAULT_MIN_FETCHED_FRACTION`.

        Raises:
            ValueError: If ``min_fetched_fraction`` is outside ``[0, 1]``.
        """
        if min_fetched_fraction is None:
            min_fetched_fraction = DEFAULT_MIN_FETCHED_FRACTION
        if not 0 <= min_fetched_fraction <= 1:
            raise ValueError(f"min_fetched_fraction must be in [0, 1], got {min_fetched_fraction!r}")
        self.min_fetched_fraction = min_fetched_fraction
        self._flip = flip
        self._project_id = project_id
        self._resource_type = resource_type
        self.fetched = 0
        self.skipped: list[str] = []
        self.rows_without_accession = 0
        # Each accession id's answer. A cohort can name a study on several rows: it is fetched and counted once.
        self._folders: dict[str, Path | None] = {}

    def fetch(self, accession_id: str) -> Path | None:
        """Fetch one study's images.

        A study the cohort names on several rows is fetched once: later calls return the first answer and
                count nothing. A row with no accession id (None or NaN, as a LEFT JOIN onto the imaging table gives a
                patient with no study) names no study, so it is passed over and is in neither count.

                Args:
                    accession_id (str): The study's accession id.

                Returns:
                    Path | None: The study's folder, or None when the row has no accession id or imaging-api has no
                    images for the study (404).

                Raises:
                    requests.RequestException: Any failure other than a 404 from imaging-api.
                    TypeError: If ``accession_id`` is neither a string nor null.
        """
        if not isinstance(accession_id, str) and pd.isna(accession_id):
            self.rows_without_accession += 1
            return None
        if accession_id in self._folders:
            return self._folders[accession_id]
        try:
            folder = self._flip.get_by_accession_number(
                self._project_id, accession_id, resource_type=self._resource_type
            )
        except requests.HTTPError as err:
            if err.response is None or err.response.status_code != 404:
                raise
            logger.warning("Skipping accession_id=%s: imaging-api has no images for it (404)", accession_id)
            self.skipped.append(accession_id)
            self._folders[accession_id] = None
            return None
        self.fetched += 1
        self._folders[accession_id] = Path(folder)
        return self._folders[accession_id]

    def check(self) -> None:
        """Log what was skipped, and stop the run when too few studies were fetched.

        An empty cohort passes: the caller's own no-data check names that case better.

        Raises:
            TooFewStudiesError: If no study, or less than ``min_fetched_fraction`` of them, was fetched.
        """
        requested = self.fetched + len(self.skipped)
        if self.rows_without_accession:
            logger.warning("Passed over %d cohort rows that have no accession id", self.rows_without_accession)
        if self.skipped:
            logger.warning(
                "Skipped %d of %d studies that imaging-api has no images for: %s",
                len(self.skipped),
                requested,
                ", ".join(self.skipped),
            )
        if requested and (not self.fetched or self.fetched < self.min_fetched_fraction * requested):
            raise TooFewStudiesError(
                f"Only {self.fetched} of {requested} studies could be fetched; imaging-api had no images for "
                f"{len(self.skipped)}. The minimum is {self.min_fetched_fraction:.0%} (MIN_FETCHED_FRACTION in "
                "the app config). Has the image pull finished, and does the job ask for the resource type the "
                "studies hold?"
            )

    def metrics(self, training_samples: int) -> dict[str, int]:
        """The counts to report to the Central Hub as this site's metrics.

        The study counts are of distinct studies. They are left out when no study was asked for through this
                fetcher, as when an app reads its images from a local folder in the simulator: a zero there would say
                the site fetched nothing.

                Args:
                    training_samples (int): The items the training loader iterates, after the app's own checks.

                Returns:
                    dict[str, int]: ``TRAINING_SAMPLES``, and ``STUDIES_FETCHED`` and ``STUDIES_SKIPPED`` when any study
                    was asked for.
        """
        metrics = {"TRAINING_SAMPLES": training_samples}
        if self.fetched or self.skipped:
            metrics["STUDIES_FETCHED"] = self.fetched
            metrics["STUDIES_SKIPPED"] = len(self.skipped)
        return metrics
