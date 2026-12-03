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

"""Settings, read once from the environment."""

from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """The signer's environment.

    Attributes:
        ENV: ``development`` is the only value the ``file`` backend starts under.
        SIGNER_KEY_BACKEND: Where the root keys live: ``kms`` or ``file`` (dev only).
        SIGNER_KMS_KEY_IDS: ``kms``: net name to KMS key id or ARN.
        SIGNER_KEY_DIR: ``file``: directory of ``<net>.key``, each made on first use.
        SIGNER_NETS: ``file``: the nets served (``kms`` serves the keys of ``SIGNER_KMS_KEY_IDS``).
        SIGNER_OIDC_ISSUER: Exact ``iss`` of an approver token.
        SIGNER_OIDC_AUDIENCE: The client id (Cognito) or audience (Keycloak) the token must be for.
        SIGNER_OIDC_JWKS_URL: Where to fetch the signing keys when the issuer's own discovery
            document names a URL this container cannot reach (the dev Keycloak's public one).
        SIGNER_APPROVER_SUBJECTS: The ``sub`` values that may approve ``/issue``. Empty refuses every
            approver, except in development, where it admits any valid token.
        SIGNER_HUB_APPROVER_SUBJECTS: The same for ``/issue-hub``; the two lists are independent.
    """

    ENV: str = "production"
    LOG_LEVEL: str = "INFO"
    SIGNER_KEY_BACKEND: Literal["kms", "file"]
    SIGNER_KMS_KEY_IDS: dict[str, str] = {}
    SIGNER_KEY_DIR: Path | None = None
    SIGNER_NETS: list[str] = ["net-1"]
    SIGNER_OIDC_ISSUER: str
    SIGNER_OIDC_AUDIENCE: str
    SIGNER_OIDC_JWKS_URL: str | None = None
    SIGNER_APPROVER_SUBJECTS: list[str] = []
    SIGNER_HUB_APPROVER_SUBJECTS: list[str] = []

    @model_validator(mode="after")
    def _backend_is_usable(self) -> Self:
        if self.SIGNER_KEY_BACKEND == "file":
            if self.ENV != "development":
                raise ValueError("SIGNER_KEY_BACKEND=file is for ENV=development only")
            if self.SIGNER_KEY_DIR is None:
                raise ValueError("SIGNER_KEY_BACKEND=file needs SIGNER_KEY_DIR")
        elif not self.SIGNER_KMS_KEY_IDS:
            raise ValueError("SIGNER_KEY_BACKEND=kms needs SIGNER_KMS_KEY_IDS")
        return self
