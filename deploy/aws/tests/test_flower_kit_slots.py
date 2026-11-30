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
"""A Flower kit slot is its SuperNode key pair in S3, on the hub and at the SuperLink alike (FLIP#1942).

Three places name the slot of ``keys/supernode_credentials_<N>{,.pub}`` as ``Trust_<N>``: flip-api (the pool
it claims from), ``add_fl_kits_flower.sh`` (the names it mints) and the SuperLink's supervisor (the name it
registers the key under, #2162). The keys are therefore the only slot list: the supervisor registers every key
on EFS at each reset to idle, and the SuperLink keeps registrations in memory, so nothing replays them.
"""

import re
from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = AWS_DIR.parents[1]
EFS_PROVISION = strip_comments((AWS_DIR / "ecs_efs_provision.tf").read_text())
LOCALS = strip_comments((AWS_DIR / "locals.tf").read_text())
ADD_KITS = (AWS_DIR / "scripts" / "add_fl_kits_flower.sh").read_text()
SUPERVISOR = (REPO_ROOT / "fl-services" / "flower" / "supervisors" / "superlink_supervisor.py").read_text()
RESOLVER = (REPO_ROOT / "flip-api" / "src" / "flip_api" / "db" / "seed" / "fl_kit_slots.py").read_text()


def test_the_three_sides_name_a_key_and_its_slot_alike():
    assert 'slot = f"Trust_{number}"' in RESOLVER
    assert r"keys/(supernode_credentials_(\d+)(?:\.pub)?)$" in RESOLVER
    assert 'MINT_NAMES+=("Trust_$((max_num + i))")' in ADD_KITS
    assert 'key="supernode_credentials_${number}"' in ADD_KITS
    assert r'KEY_FILE = re.compile(r"supernode_credentials_([0-9]+)\.pub")' in SUPERVISOR
    assert 'return [f"Trust_{n}" for n in numbers]' in SUPERVISOR


def test_the_superlink_takes_its_slots_from_the_keys():
    """The supervisor reads the keys from the directory the task mounts them at; no slot list is configured."""
    superlink = hcl_block(hcl_block(LOCALS, "ecs_task_env = {"), "fl_server_flower = merge(")
    assert re.search(r'^\s*KEYS_DIR\s*=\s*"/keys"$', superlink, re.M)
    for path in AWS_DIR.glob("*.tf"):
        text = strip_comments(path.read_text())
        assert "TRUST_NAMES" not in text, path.name
        assert "FL_KIT_SLOT_NAMES" not in text, path.name


def test_the_superlink_keeps_its_state_in_memory():
    """Every supervisor restart starts a SuperLink with no run and no key: the reset registers them afresh."""
    superlink = hcl_block(
        strip_comments((AWS_DIR / "ecs_tasks.tf").read_text()), 'resource "aws_ecs_task_definition" "fl_server_net_1"'
    )
    assert "--database" not in superlink


def test_flip_api_is_told_the_flower_kit_prefix_on_a_flower_hub_only():
    flip_api = hcl_block(hcl_block(LOCALS, "ecs_task_env = {"), "flip_api = merge(")
    uri = r'FLOWER_KITS_S3_URI\s*=\s*var\.fl_backend == "flower" \? local\.flower_kits_base_s3 : ""'
    assert re.search(uri, flip_api)
    assert 'flower_creds_base_s3 = "${local.flower_kits_base_s3}/net-1"' in re.sub(r" +", " ", EFS_PROVISION)


def test_add_fl_kits_copies_keys_to_the_hub_with_the_provisioning_tasks_own_sync():
    """The override is the task's key sync alone: additive, and public keys only."""
    sync = '/mnt/flower-keys/ --exclude "*" --include "*.pub"'
    assert f'aws s3 sync "$S3_BASE/keys/" {sync}' in EFS_PROVISION
    assert "aws s3 sync ${BASE_S3}/${NET}/keys/ " + sync.replace('"', "'") in ADD_KITS
    assert "--delete" not in re.sub(r"(?m)^\s*#.*$", "", ADD_KITS)


def test_add_fl_kits_runs_the_task_definition_terraform_owns():
    families = dict(re.findall(r"run_one_shot (\S+) (\S+) ", re.sub(r"(?m)^\s*#.*$", "", ADD_KITS)))
    assert families == {"efs-provision-certs": "provision-efs-certs"}
    assert re.search(r'family\s*=\s*"efs-provision-certs"', EFS_PROVISION)
    assert re.search(r'name\s*=\s*"provision-efs-certs"', EFS_PROVISION)


def test_add_fl_kits_restarts_the_fl_api_service_terraform_owns():
    """The fl-api's start-up resets the SuperLink to idle with every key on EFS, so a new deployment of the
    service Terraform names is what registers the new keys; the private keys wait for it to settle and for its
    log to say the reset registered them. The script reads that log from the stream the task definition names."""
    code = re.sub(r"(?m)^\s*#.*$", "", ADD_KITS)
    assert 'FL_API_SERVICE="fl-api-${NET}"' in code
    assert 'FL_API_LOG_GROUP="/ecs/${FL_API_SERVICE}"' in code
    assert '"${FL_API_SERVICE}/${FL_API_SERVICE}/${arn##*/}"' in code
    restart = code.index(
        'aws ecs update-service --cluster "${ECS_CLUSTER}" --service "${FL_API_SERVICE}" --force-new-deployment'
    )
    stable = code.index('aws ecs wait services-stable --cluster "${ECS_CLUSTER}" --services "${FL_API_SERVICE}"')
    outcome = code.index('fl_api_log_line \'"Start-up reset"\' "${restart_ms}"')
    private_keys = code.index('aws s3 cp "${work_dir}/keys/${key}" "${BASE_S3}/${NET}/keys/${key}"')
    assert code.index("run_one_shot efs-provision-certs") < restart < stable < outcome < private_keys
    services = strip_comments((AWS_DIR / "ecs_services.tf").read_text())
    assert 'name    = "fl-api-net-1"' in hcl_block(services, 'resource "aws_ecs_service" "fl_api_net_1"')
    tasks = (AWS_DIR / "ecs_tasks.tf").read_text()
    assert 'awslogs-stream-prefix = "fl-api-net-1"' in tasks
    assert 'name              = "fl-api-net-1"' in tasks
    assert 'name              = "/ecs/fl-api-net-1"' in (AWS_DIR / "ecs.tf").read_text()
    assert "run-task" not in code.replace("aws ecs run-task --cluster", "")


def test_the_copy_tasks_command_override_runs_in_a_shell():
    """add-fl-kits overrides the copy task's command with one shell string: the task must run it with
    a shell entrypoint, not the image's `aws`."""
    task = hcl_block(EFS_PROVISION, 'resource "aws_ecs_task_definition" "efs_provision"')
    assert 'entryPoint = ["/bin/sh", "-c"]' in task
