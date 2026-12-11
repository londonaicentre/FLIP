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

from typing import Annotated

import requests
from fastapi import APIRouter, Depends, HTTPException

from imaging_api.routers.schemas import UpdateUser, User
from imaging_api.services.users import get_user_profile_by
from imaging_api.utils.auth import get_xnat_auth_headers
from imaging_api.utils.exceptions import NotFoundError
from imaging_api.utils.internal_auth import authenticate_internal_service
from imaging_api.utils.logger import logger
from imaging_api.utils.xnat_url import XNAT_REQUEST_TIMEOUT, xnat_url

router = APIRouter(prefix="/users", tags=["Users"], dependencies=[Depends(authenticate_internal_service)])

XNATAuthHeaders = Annotated[dict[str, str], Depends(get_xnat_auth_headers)]


@router.put("", summary="Update XNAT User")
def update_user_profile(update_profile_request: UpdateUser, headers: XNATAuthHeaders) -> User:
    """
    Updates the profile of a user on XNAT.

    Args:
        update_profile_request (imaging_api.routers.schemas.UpdateUser): User data to update.
        headers (XNATAuthHeaders): XNAT authentication headers.

    Returns:
        imaging_api.routers.schemas.User: The updated user profile.

    Raises:
        HTTPException: If there is an error during the update of the user profile or if the request cannot be processed.
    """
    # Get user
    try:
        user = get_user_profile_by("email", update_profile_request.email, headers)
        username = user.username
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    response = requests.put(
        xnat_url("xapi", "users", username),
        headers=headers,
        json=update_profile_request.model_dump(mode="json"),
        timeout=XNAT_REQUEST_TIMEOUT,
    )

    if response.status_code == 404:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found")

    if response.status_code == 304:
        logger.warning(f"User '{username}' not modified")
        return user

    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code, detail=response.text)

    # If the user was updated successfully, return the updated user profile
    user_data = response.json()
    return User(**user_data)
