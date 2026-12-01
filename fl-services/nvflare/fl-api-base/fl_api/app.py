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

import os
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from nvflare.fuel.flare_api.api_spec import JobNotFound
from starlette.exceptions import HTTPException as StarletteHTTPException

from fl_api.config import get_settings
from fl_api.routers import application, health, jobs, system
from fl_api.startup.session_manager import create_fl_session, open_study_session
from fl_api.utils.auth import require_fl_api_key, warn_if_fl_api_key_missing
from fl_api.utils.exception_handlers import (
    file_not_found_handler,
    http_exception_handler,
    job_not_found_handler,
    server_error_handler,
    validation_exception_handler,
    value_error_handler,
)
from fl_api.utils.logger import logger
from fl_api.utils.refusals import ResearcherRefusal, researcher_refusal_handler
from fl_api.utils.study_sessions import StudySessions
from fl_api.utils.validation import warn_if_bundle_url_allow_list_empty
from fl_api.utils.version import build_identity

# The route map (Swagger UI, ReDoc, the OpenAPI spec) answers without the FL API key, so it is served only where
# ENV says development; any other value, or none, turns it off.
_docs_enabled = os.getenv("ENV") == "development"

app = FastAPI(
    title="FLIP FL API (FLARE)",
    description="FL API for FLARE deployment runtime.",
    version=build_identity() or "unknown",
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

app.add_exception_handler(ResearcherRefusal, researcher_refusal_handler)

# Register exception handlers
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(RequestValidationError, validation_exception_handler)
app.add_exception_handler(FileNotFoundError, file_not_found_handler)  # type: ignore[arg-type]
app.add_exception_handler(JobNotFound, job_not_found_handler)
app.add_exception_handler(ValueError, value_error_handler)  # type: ignore[arg-type]

# Catch-all MUST be Exception (not 500)
app.add_exception_handler(Exception, server_error_handler)

# Include routers. Every router but health requires the hub's FL API key (fl_api/utils/auth.py).
app.include_router(health.router, tags=["Health"])
app.include_router(application.router, tags=["Application"], dependencies=[Depends(require_fl_api_key)])
app.include_router(jobs.router, tags=["Jobs"], dependencies=[Depends(require_fl_api_key)])
app.include_router(system.router, tags=["System"], dependencies=[Depends(require_fl_api_key)])


# Startup event to initialize FL session
@app.on_event("startup")
def on_startup() -> None:
    """FL API startup event: initializes the FL session."""
    logger.info("Running FL startup initialization...")
    # Report an empty bundle-fetch allow-list where an operator looks first: the boot log (FLIP#905).
    warn_if_bundle_url_allow_list_empty()
    warn_if_fl_api_key_missing()
    app.state.session = create_fl_session()
    # Each project is an NVFLARE study (FLIP#1678); its jobs are only visible from a session in it.
    app.state.studies = StudySessions(
        app.state.session, open_study_session, Path(get_settings().FL_ADMIN_DIRECTORY) / "startup"
    )
    logger.info("FL session initialized successfully.")
