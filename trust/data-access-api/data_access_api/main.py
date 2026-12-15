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

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from log_config import LoggingMiddleware

from data_access_api.config import get_policy, get_settings
from data_access_api.db.backend import get_backend
from data_access_api.policy import describe_policy
from data_access_api.routers.cohort import fl_client_router as cohort_fl_client_router
from data_access_api.routers.cohort import router as cohort_router
from data_access_api.routers.health import router as health_router
from data_access_api.services.cohort_rows import run_row_expiry
from data_access_api.services.cohort_snapshot import ensure_store

# Importing the logger configures structured logging.
from data_access_api.utils.logger import logger

# Which governance policy this process enforces, once, at startup (FLIP#1259). The line is the
# operator's evidence that an edit reached the service: reload-governance waits for it, and its
# digest matches the one check-governance prints for the same document. WARNING rather than
# INFO so a trust running at TRUST_LOG_LEVEL=WARNING still prints it — without it
# reload-governance would report an image that ignores the document.
logger.warning(describe_policy(get_policy(), floor=get_settings().COHORT_QUERY_THRESHOLD))

# Read and validate the OMOP backend's settings now, so a kit missing one stops the service at
# start-up, naming the setting, rather than failing the first cohort query.
get_backend()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Boot-time check of the approved-cohort snapshot store (FLIP#857): creates the
    # directory, sweeps stale write debris, probes writability. Never raises — a broken
    # store must not take the service down; the row-level routes then refuse projects
    # whose artefact cannot be read (fail-closed) while statistics keep serving.
    ensure_store()
    expiry = asyncio.create_task(run_row_expiry())
    yield
    expiry.cancel()


# Disable Swagger / OpenAPI / ReDoc in production. Data-access-api executes SQL
# against OMOP under a service account; leaking its route + schema map to anyone
# who reaches the port (e.g. via a misconfigured SSM port-forward) is a free
# recon win.
_docs_enabled = get_settings().ENV != "production"

app = FastAPI(
    title="Data Access API",
    description="An API to interact with Trust OMOP database",
    version="0.1.0",
    docs_url="/docs" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    lifespan=lifespan,
)

app.add_middleware(LoggingMiddleware)

app.include_router(cohort_router)
app.include_router(cohort_fl_client_router)
app.include_router(health_router)
