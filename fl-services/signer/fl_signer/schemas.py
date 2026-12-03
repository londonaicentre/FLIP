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

"""Request and reply bodies. Unknown fields are refused, so ``/issue`` and ``/renew`` cannot be sent extra names."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Net = Annotated[str, StringConstraints(pattern=r"^net-[0-9]{1,4}$")]
# A name is a subject CN and a SAN DNS name. NVFLARE names an admin by email, hence "@" for the hub's own.
ClientName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")]
HubName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,62}$")]
Org = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,62}$")]
Pem = Annotated[str, StringConstraints(max_length=16384)]
Token = Annotated[str, StringConstraints(max_length=8192)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    net: Net
    csr: Pem


class IssueRequest(_Request):
    """A trust's first certificate, approved by a hub admin."""

    name: ClientName
    org: Org
    role: Literal["client"]
    days: int = Field(default=90, ge=1, le=90)
    approver_token: Token


class IssueHubRequest(_Request):
    """A certificate for the hub's own FL server or FL API."""

    name: HubName
    org: Org
    role: Literal["server", "project_admin"]
    days: int = Field(default=365, ge=1, le=365)
    dns_names: list[ClientName] = Field(default=[], max_length=8)
    approver_token: Token


class RenewRequest(_Request):
    """A trust renewing its own certificate, proved with the current key."""

    current_certificate: Pem
    signature: Annotated[str, StringConstraints(max_length=2048)]


class IssuedCertificate(BaseModel):
    """An issued certificate."""

    certificate: str
    expires_at: str
