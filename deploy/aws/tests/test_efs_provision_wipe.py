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

"""A failed wipe stops the EFS provisioning task.

The task empties each access point before ``aws s3 sync``, because the sync skips files that look unchanged and a
stale ``signature.json`` or ``fed_admin.json`` beside a new FLARE kit fails its signature check. Each branch runs
under ``set -e``, so the wipe stops the task only if nothing discards its error.
"""

from pathlib import Path

from tf_source import hcl_block, strip_comments

PROVISION = hcl_block(
    strip_comments((Path(__file__).resolve().parents[1] / "ecs_efs_provision.tf").read_text()),
    'resource "aws_ecs_task_definition" "efs_provision"',
)


def test_both_backends_stop_on_the_first_failed_command():
    assert PROVISION.count("set -e") == 2


def test_no_command_in_the_provisioning_script_discards_its_error():
    assert "|| true" not in PROVISION
    assert "2>/dev/null" not in PROVISION
