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


class NotFoundError(Exception):
    """Raised when a requested resource is not found."""


class DatabaseError(Exception):
    """Raised for database interaction issues."""


class FLServerDownError(ValueError):
    """Raised when a net's FL API gives no FL server status: it could not be reached, timed out or answered an error."""


class JobAbortedError(Exception):
    """Raised when an FL job being prepared or submitted is no longer IN_PROGRESS: a Stop or the watchdog ended it."""
