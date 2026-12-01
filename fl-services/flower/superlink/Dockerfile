# Copyright (c) 2026 Flower Labs GmbH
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

ARG BASE_REF=flower-fl-base:dev
FROM ${BASE_REF}

# The path the SuperLink writes on ECS's read-only root filesystem, where HOME and WORKING_DIR point
# at it; must stay a VOLUME (FLIP#1795, deploy/aws/AGENTS.md).
VOLUME ["/tmp"]
# The supervisor starts flower-superlink with everything after `--` and, when fl-api asks, restarts it
# with only the selected trusts' SuperNode keys registered (#2162; fl-services/flower/supervisors/).
ENTRYPOINT ["python", "/opt/flip/supervisors/superlink_supervisor.py", "--"]
