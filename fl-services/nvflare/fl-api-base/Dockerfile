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

FROM python:3.13-slim-bookworm AS development

# Build identity: CI passes the release tag (v<X.Y.Z>) or the sha-<short7> tag it is
# publishing; /health reports it. Empty for a local build, where /health falls back to
# pyproject's version.
ARG FLIP_RELEASE=""
ENV FLIP_RELEASE=${FLIP_RELEASE}
LABEL org.opencontainers.image.version=${FLIP_RELEASE}

RUN apt-get update && apt-get install -y gettext-base \
    && rm -rf /var/lib/apt/lists/*

# Fixed image identity, defaulted here rather than supplied per-build (FLIP#1171) so
# a locally-built :dev image is identical to CI's :stag. See fl-base/Dockerfile for
# the full rationale; in short, the dev composes reuse this identity as runtime config,
# so taking it from the building developer would make published images and local ones
# behave differently. Whether the runtime uid is re-pointed depends on what the
# compose bind-mounts: the deploy composes (deploy/compose/compose.development.nvflare.yml)
# give this image only the kit's read-only admin/local and admin/startup, so they
# set no `user:` and it keeps running as `flip`; the standalone harness
# (fl-services/nvflare/compose.dev.yml) also mounts the host-provisioned
# admin/transfer, which fl-api writes, so there it runs as the host uid like
# fl-server and fl-client (see scripts/tests/test_container_identity.py).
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

# The project's metadata and lockfile, for the sync below
COPY pyproject.toml uv.lock ./

COPY ./entrypoint.sh /app/entrypoint.sh
RUN chown -R ${UNAME}:${UNAME} /app

RUN chmod +x /app/entrypoint.sh
USER ${UNAME}

# Sync the runtime dependencies only: the image ships no dev group (FLIP#2276).
RUN uv sync --no-dev

# Add fastapi executable to path. The entrypoint starts the API through `uv run`, which would
# otherwise sync the dev group at start. ECS also sets UV_NO_SYNC, for its read-only root (FLIP#1795).
ENV PATH="/app/.venv/bin:$PATH" UV_NO_SYNC=1

# Expose port (use 8000 since we dropped NGINX and aren't using a socket)
EXPOSE 8000

# Run FastAPI application using uvicorn via uv
CMD ["bash", "-c", "/app/entrypoint.sh"]

FROM development AS production
COPY --chown=${UNAME}:${UNAME} fl_api/ /app/fl_api/

# NOTE the transfer dir in the new provisioning is not straightforward to configure - for now, we keep "transfer"
# as both the download_dir and upload_dir in fed_admin.json
RUN mkdir -p /app/admin/transfer && chown -R ${UNAME}:${UNAME} /app/admin

# The paths the API writes on ECS's read-only root filesystem; must stay VOLUMEs (FLIP#1795, deploy/aws/AGENTS.md).
VOLUME ["/tmp", "/app/admin/transfer"]
