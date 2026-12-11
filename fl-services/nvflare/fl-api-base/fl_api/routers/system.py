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

# System and service status functions

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from fl_api.core.dependencies import get_session
from fl_api.utils.flip_session import FLIP_Session
from fl_api.utils.schemas import ClientInfoModel, ServerInfoModel

router = APIRouter()


@router.get("/check_server_status", response_model=ServerInfoModel)
def check_server_status(session: FLIP_Session = Depends(get_session)) -> ServerInfoModel:
    """
    Checks the status of the server.

    Args:
        session (FLIP_Session): the FLIP session instance.

    Returns:
        ServerInfoModel: status information about the server.
    """
    return session.check_server_status()


@router.get("/check_client_status", response_model=list[ClientInfoModel])
def check_client_status(
    targets: list[str] | None = Query(None),
    session: FLIP_Session = Depends(get_session),
) -> list[ClientInfoModel]:
    """
    Checks the status of specified clients or all clients if no specific targets are provided.

    Args:
        targets (list[str] | None): list of client names to check status for. If not specified, the status of all
        clients will be checked.
        session (FLIP_Session): the FLIP session instance.

    Returns:
        list[ClientInfoModel]: a list of ClientInfoModel objects containing client status information.
    """
    return session.check_client_status(targets)


@router.post("/disable_client/{client_name}", status_code=status.HTTP_204_NO_CONTENT)
def disable_client(
    client_name: Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")],
    session: FLIP_Session = Depends(get_session),
) -> None:
    """Make the FL server refuse a client name: its sessions are dropped and it cannot register again.

    For the FL kit slot of a deleted trust (FLIP#2550). Repeating it is harmless. The FL server forgets
    the name when it is replaced, so the hub sends it again before each job. There is no route to admit
    the name again.

    Args:
        client_name (str): The FL client name, which is the FL kit slot (``Trust_3``).
        session (FLIP_Session): the FLIP session instance.
    """
    session.disable_client(client_name)
