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

FROM python:3.13-slim-bookworm

# Build identity: CI passes the release tag (v<X.Y.Z>) or the sha-<short7> tag it is
# publishing; /health reports it. Empty for a local build, where /health falls back to
# pyproject's version.
ARG FLIP_RELEASE=""
ENV FLIP_RELEASE=${FLIP_RELEASE}
LABEL org.opencontainers.image.version=${FLIP_RELEASE}

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -u 1000 -m -d /home/app -s /usr/sbin/nologin app

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/

COPY pyproject.toml uv.lock ./

# No --locked: the relative `exclude-newer` cooldown moves the resolver's cutoff, so a committed
# uv.lock drifts out of --locked compliance (same choice as the FL API images).
RUN uv sync --no-dev --no-cache && rm /bin/uv

COPY fl_signer/ /app/fl_signer/

# The dev `file` backend's key directory; a volume, so the root filesystem can be read-only.
# Nothing else is written: no bytecode, no temp files.
RUN mkdir /keys && chown app:app /keys
VOLUME ["/keys"]

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER app

EXPOSE 8080

CMD ["python", "-m", "uvicorn", "--factory", "fl_signer.app:create_app", "--host", "0.0.0.0", "--port", "8080"]
