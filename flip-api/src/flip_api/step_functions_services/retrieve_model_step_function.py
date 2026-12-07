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

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session

from flip_api.auth.dependencies import verify_token
from flip_api.db.database import get_session
from flip_api.domain.interfaces.model import IModelResponse
from flip_api.model_services.retrieve_model import retrieve_model
from flip_api.utils.logger import logger

router = APIRouter(prefix="/step", tags=["step_functions_services"])


@router.post("/model/{model_id}", response_model=IModelResponse, status_code=status.HTTP_200_OK)
def retrieve_model_step_function_endpoint(
    model_id: UUID,
    request: Request,
    db: Session = Depends(get_session),
    user_id: UUID = Depends(verify_token),
) -> IModelResponse:
    """
    Retrieve model by ID.

    Read-only: ``retrieve_model`` checks access before it reads anything, so a caller without access gets the same
    403 whether or not the model exists, and a caller with access gets a 404 for an unknown id.

    Args:
        model_id (UUID): The ID of the model to retrieve.
        request (Request): The FastAPI request object.
        db (Session): The database session.
        user_id (UUID): The ID of the current user.

    Returns:
        IModelResponse: The response containing the model details.

    Raises:
        HTTPException: 403 without access, 404 for an unknown model, 500 on an unexpected error.
    """
    try:
        logger.info(f"Retrieving model: {model_id}")
        return retrieve_model(model_id=model_id, db=db, user_id=user_id)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in retrieve_model_endpoint")
        raise HTTPException(status_code=500, detail="Internal server error") from e
