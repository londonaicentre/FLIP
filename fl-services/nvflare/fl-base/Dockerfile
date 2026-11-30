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

FROM python:3.13-slim-bookworm AS base

ARG LOCAL_DEV=false
# Job code runs as the image user, so everything it imports stays root-owned. PYTHONSAFEPATH keeps the
# working directory off sys.path; the placeholder PYTHONPATH stops sub_start.sh's trailing ':' adding it back.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONSAFEPATH=1 \
    PYTHONPATH=/opt/flip/empty-pythonpath \
    PATH="/app/.venv/bin:${PATH}"
RUN mkdir -p /opt/flip/empty-pythonpath && chmod 555 /opt/flip/empty-pythonpath

# Minimal OS deps including procps for pkill
RUN apt-get update && \
    apt-get install -y --no-install-recommends procps ca-certificates gettext-base && \
    rm -rf /var/lib/apt/lists/*

# Add uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Create a non-root user so the FL server and client containers never run as root
# (GHSA-8465). The identity is FIXED at flip/1000/1000 and is deliberately no
# longer wired from the building developer's environment (FLIP#1171): a published
# image is always `flip`, so the compose files can name /home/flip literally and a
# locally-built :dev image is identical in identity to CI's :stag. Baking the host
# developer's identity instead made the two diverge, and the dev composes — which
# reuse it as runtime config (HOME, the ~/.aws mount path) — then failed three
# separate ways on any host whose developer is not uid 1000: the bind-mounted kit
# dirs, $HOME, and the AWS SSO cache. Runtime identity is now decoupled: the dev
# composes pass `user: "${UID}:1000"`, so the process runs as the *host* user (which
# owns the bind mounts and the 0600 SSO token) while keeping this image's gid.
# The args are kept, rather than hardcoded below, so the values still appear once
# at the top and an out-of-tree build can still override them; nothing in-tree does.
# 1000 also matches the ubuntu uid that EC2/on-prem trust hosts stage kits as, which
# is why it was chosen — see deploy/aws/efs.tf.
# USER is NOT set here — derived images (fl-server, fl-client) switch after their
# own COPY/RUN.
ARG UID=1000
ARG GID=1000
ARG UNAME=flip
RUN groupadd -g ${GID} ${UNAME} && \
    useradd -u ${UID} -g ${GID} -m -d /home/${UNAME} -s /bin/bash ${UNAME}

# Sync the project into a new environment, using the frozen lockfile.
# Build input only: flip-utils is installed non-editable below, so nothing imports this tree at run
# time, and it sits outside the world-writable workspace.
COPY flip-utils/pyproject.toml flip-utils/uv.lock flip-utils/README.md /opt/flip-utils/
COPY flip-utils/docs/ /opt/flip-utils/docs/
COPY flip-utils/flip/ /opt/flip-utils/flip/

# Sync dependencies using uv into the venv at /app/.venv (UV_PROJECT_ENVIRONMENT; the path is
# part of this image's contract — the chart's job-pod pruner calls /app/.venv/bin/python).
# If LOCAL_DEV is set to true, install dev dependencies as well, else --no-dev
# --frozen ensures exact versions from uv.lock are used
# Install the nvflare extra (this image's FL backend; FLIP#1047) and the full ML extra
# --compile-bytecode ships the venv's .pyc files (FLIP#1782), so the runtime never writes there.
# --no-editable: flip goes into site-packages, so no .pth puts a source tree on sys.path. Nothing is
# chowned — the venv, its site-packages and the scripts in /app are read-only to the runtime user.
# The chmods stay non-recursive (FLIP#1171): a later layer would copy the ~7GB venv up. /app is 1777
# for a kit's FLIP_UID (FLIP#1731), sticky so that uid cannot unlink or rename the root-owned venv.
RUN cd /opt/flip-utils && \
    UV_PROJECT_ENVIRONMENT=/app/.venv uv sync --frozen --no-cache --compile-bytecode --no-editable \
      --extra nvflare --extra full $(if [ "$LOCAL_DEV" = "true" ]; then echo "--dev"; else echo "--no-dev"; fi) && \
    chmod 1777 /app && chmod g+rwX /home/${UNAME}
