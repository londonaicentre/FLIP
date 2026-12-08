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

FROM python:3.13-slim-bookworm AS base

# Build identity (FLIP#1204): CI passes the release tag (v<X.Y.Z>) or the sha-<short7>
# tag it is publishing; /health reports it so Connection Status names the build a site
# runs. Empty for a local build (pyproject version fallback).
ARG FLIP_RELEASE=""
ENV FLIP_RELEASE=${FLIP_RELEASE}
LABEL org.opencontainers.image.version=${FLIP_RELEASE}

ARG UID
ARG GID
ARG UNAME
RUN groupadd -g ${GID} ${UNAME}
# Create a user with the same UID and GID as the host user with home directory at /home/${UNAME}
RUN useradd -u ${UID} -g ${GID} -m -d /home/${UNAME} -s /bin/bash ${UNAME}

# Add uv
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/

WORKDIR /app

# Sync the project into a new environment, using the lockfile
COPY pyproject.toml uv.lock ./

RUN chown -R ${UNAME}:${UNAME} /app
COPY ./entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh
USER ${UNAME}
# The runtime dependencies only. The development stage below adds the dev group on top.
RUN uv sync --locked --no-dev

# Add fastapi executable to path
ENV PATH="/app/.venv/bin:$PATH"
# The venv baked above is the whole environment: `uv run` (the entrypoint, and the commands the
# compose files and the chart give) must never sync it at start, which would install the dev
# group the production image leaves out, from the network, into a venv the runtime uid may
# not own.
ENV UV_NO_SYNC=1

# Expose the application port
EXPOSE 8000

# Run FastAPI application using uvicorn via uv
CMD ["./entrypoint.sh"]

# The image development runs, published as data-access-api-dev: the production image plus the dev
# group (pytest, mypy, ruff, debugpy, ...), which `make test` and `make debug` run inside.
# The dev compose bind-mounts the package over the copy here.
FROM base AS development

RUN uv sync --locked

COPY --chown=${UNAME}:${UNAME} . .
RUN chmod +x /app/entrypoint.sh

# The image the prod compose, the Helm chart and Snowflake run, published as data-access-api: no
# dev-group package. The last stage, so a build without --target produces it.
FROM base AS production

COPY --chown=${UNAME}:${UNAME} . .
RUN chmod +x /app/entrypoint.sh
