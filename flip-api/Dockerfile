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
# tag it is publishing; /api/health reports it so a trust site can pick the release the
# hub runs. Empty for a local build, where /api/health falls back to pyproject's version.
ARG FLIP_RELEASE=""
ENV FLIP_RELEASE=${FLIP_RELEASE}
LABEL org.opencontainers.image.version=${FLIP_RELEASE}

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client

# Fixed image identity, defaulted here rather than taken from the building
# developer's environment (FLIP#1171), so a BUILD=true image and the pulled GHCR
# image agree on where /home lives — the compose names /home/flip literally. The
# `user:` override in compose.development.yml is what re-points the runtime uid to
# the host user, which is what actually needs to match the bind mounts.
ARG UID=1000
ARG GID=1000
ARG UNAME=flip
RUN groupadd -g ${GID} ${UNAME}
# Create the non-root user, with home directory at /home/${UNAME}
RUN useradd -u ${UID} -g ${GID} -m -d /home/${UNAME} -s /bin/bash ${UNAME}
WORKDIR /app
RUN chown -R ${UNAME}:${UNAME} /app

# Add uv
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/

# Sync the project into a new environment, using the lockfile
COPY pyproject.toml uv.lock ./
RUN chown -R ${UNAME}:${UNAME} /app
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh
# alembic.ini is read by `alembic upgrade head` at boot (entrypoint) and by the
# `make migration*` targets. It is NOT bind-mounted in dev (unlike src/ and
# entrypoint.sh), so changing it requires `make up BUILD=true`. The migrations
# package itself lives under src/ and rides the existing mount / COPY.
COPY alembic.ini /app/alembic.ini
# Bake the base FL application templates (the repo-root fl-apps/ tree, supplied as the `fl_apps`
# named build context — see deploy/compose/compose*.yml and docker_build_flip_api.yml) into the image so
# the bundler reads them from FL_APP_BASE_DIR (default /app/fl-apps) instead of S3 (FLIP#724). In
# dev this path is overlaid by a bind-mount of ../fl-apps for live iteration.
COPY --chown=${UNAME}:${UNAME} --from=fl_apps . /app/fl-apps/
WORKDIR /app
USER ${UNAME}

# The runtime dependencies only. The development stage below adds the dev group on top.
RUN uv sync --locked --no-dev

# Add fastapi executable to path
ENV PATH="/app/.venv/bin:$PATH"
# The venv is baked at build time and must never be re-resolved at run time:
# `uv run` would otherwise try to rebuild the project's editable install,
# fetching its build backend (setuptools) from PyPI -- on the egress-less LZA
# account (FLIP#749) that hangs every start, and on legacy it silently
# re-downloads setuptools each time -- and would install the dev group the
# production image leaves out. UV_NO_SYNC makes the build-time venv
# authoritative; with the sync gone nothing installs the flip_api package, so
# PYTHONPATH puts the src layout on the import path directly. Image ENV is the
# one mechanism that covers every way the image runs: the entrypoint, the dev
# bind-mount of src/, `docker exec`, and ECS run-task command overrides (an
# override replaces the entrypoint and inherits only what the image declares).
# Dependency changes ship by rebuilding the image (BUILD=true in dev), never at boot.
ENV UV_NO_SYNC=1 PYTHONPATH=/app/src

# The path the API writes on ECS's read-only root filesystem; must stay a VOLUME (FLIP#1795, deploy/aws/AGENTS.md).
VOLUME ["/tmp"]

# Expose the application port
EXPOSE 8000
EXPOSE 8080

# Run FastAPI application using uvicorn via uv, but wait before starting to allow the database to be ready
CMD ["/app/entrypoint.sh"]

# The image development runs, published as flip-api-dev: the production image plus the dev
# group (pytest, mypy, ruff, debugpy, ...), which `make test` and `make debug` run
# inside. The dev compose bind-mounts src/ over the copy here.
FROM base AS development

RUN uv sync --locked

COPY --chown=${UNAME}:${UNAME} src/ /app/src/

EXPOSE 5678

# The image ECS and the prod compose run, published as flip-api: no dev-group package. The
# last stage, so a build without --target produces it.
FROM base AS production

COPY --chown=${UNAME}:${UNAME} src/ /app/src/
