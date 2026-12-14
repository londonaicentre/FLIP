# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Only the database role task is given the RDS master user's credentials (FLIP#2456).

flip-api logs in as its own role, so the master secret has one reader left besides the unused
proxy: the execution role of the one-shot task in ``db_app_role.tf``. A grant on it anywhere else,
the shared execution role above all, would let any task definition be handed the master password.
"""

from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
MASTER_USER_ARN = "module.flip_db.db_instance_master_user_secret_arn"
SOURCES = {path.name: strip_comments(path.read_text(encoding="utf-8")) for path in AWS_DIR.glob("*.tf")}
EVERYTHING = "\n".join(SOURCES.values())


def test_only_the_database_role_task_is_given_the_master_secret() -> None:
    users = {name for name, source in SOURCES.items() if MASTER_USER_ARN in source}
    # main.tf only outputs the ARN; rds_proxy.tf is the unused proxy, removed with it.
    assert users == {"db_app_role.tf", "main.tf", "rds_proxy.tf"}


def test_no_policy_reaches_the_master_secret_by_its_name() -> None:
    # RDS names the secret `rds!db-<id>`: a grant on that pattern needs no reference to the module.
    assert "rds!" not in EVERYTHING


def test_in_its_file_the_master_secret_is_named_by_one_policy_and_one_task() -> None:
    source = SOURCES["db_app_role.tf"]
    policy = hcl_block(source, 'data "aws_iam_policy_document" "db_app_role_execution_secret"')
    task = hcl_block(source, 'resource "aws_ecs_task_definition" "db_app_role"')
    assert source.count(MASTER_USER_ARN) == policy.count(MASTER_USER_ARN) + task.count(MASTER_USER_ARN)
    assert policy.count(MASTER_USER_ARN) == 1


def test_that_policy_is_attached_to_the_tasks_own_execution_role_alone() -> None:
    assert EVERYTHING.count("data.aws_iam_policy_document.db_app_role_execution_secret.json") == 1
    attachment = hcl_block(SOURCES["db_app_role.tf"], 'resource "aws_iam_role_policy" "db_app_role_execution_secret"')
    assert "role   = aws_iam_role.db_app_role_execution.id" in attachment
    assert "policy = data.aws_iam_policy_document.db_app_role_execution_secret.json" in attachment


def test_the_database_role_task_alone_runs_under_that_execution_role() -> None:
    source = SOURCES["db_app_role.tf"]
    assert "execution_role_arn = aws_iam_role.db_app_role_execution.arn" in source
    assert "aws_iam_role.ecs_task_execution" not in source
    assert EVERYTHING.count("aws_iam_role.db_app_role_execution.arn") == 1
