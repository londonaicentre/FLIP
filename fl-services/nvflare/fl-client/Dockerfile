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

# Use a configurable base image
ARG BASE_REF=ghcr.io/londonaicentre/flare-fl-base:latest
FROM ${BASE_REF} AS base

FROM base AS development

# Names the non-root user created in fl-base (GHSA-8465), used only for the USER
# below. Fixed at `flip` and no longer supplied per-build (FLIP#1171) — see
# fl-base/Dockerfile. UID/GID are not declared here because nothing in this file
# references them; the runtime uid is re-pointed by `user:` in the composes, which
# is what has to match the host-owned bind mounts.
ARG UNAME=flip

# Copy entrypoint script, and the one-shot init that does every write into the kit (FLIP#1570).
# Root-owned, like the venv: the runtime user executes them and can neither edit nor replace them.
COPY fl-client/entrypoint.sh /opt/flip/entrypoint.sh
COPY fl-client/init.sh /opt/flip/fl-client-init.sh
# The start-up step of a client whose credential comes from enrolment (FL_ENROLMENT=true, FLIP#1851).
COPY fl-client/enrolment-startup.sh /opt/flip/fl-enrolment-startup.sh

# Make entrypoint and init scripts executable
RUN chmod +x /opt/flip/entrypoint.sh /opt/flip/fl-client-init.sh /opt/flip/fl-enrolment-startup.sh

# Expose necessary ports
EXPOSE 8081 8082

# Switch to the non-root user created in fl-base (GHSA-8465)
USER ${UNAME}

# Use ENTRYPOINT instead of CMD for better signal handling
ENTRYPOINT ["/opt/flip/entrypoint.sh"]

FROM development AS production

# No USER/ARG re-declaration needed here: production is FROM development, which
# already switched to the non-root user (GHSA-8465) — re-asserting USER ${UNAME}
# would be a no-op inherited from that stage.

# Override entrypoint and command for production
# Use CMD instead of ENTRYPOINT for production to allow better orchestration
CMD ["/opt/flip/entrypoint.sh"]
