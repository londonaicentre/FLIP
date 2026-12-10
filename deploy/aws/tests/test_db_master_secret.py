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

from tf_source import strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
MASTER_SECRET = "module.flip_db.db_instance_master_user_secret_arn"


def test_only_the_database_role_task_is_given_the_master_secret() -> None:
    users = {
        path.name for path in AWS_DIR.glob("*.tf") if MASTER_SECRET in strip_comments(path.read_text(encoding="utf-8"))
    }
    # main.tf only outputs the ARN; rds_proxy.tf is the unused proxy, removed with it.
    assert users == {"db_app_role.tf", "main.tf", "rds_proxy.tf"}


def test_the_database_role_task_runs_under_its_own_execution_role() -> None:
    source = strip_comments((AWS_DIR / "db_app_role.tf").read_text(encoding="utf-8"))
    assert "execution_role_arn = aws_iam_role.db_app_role_execution.arn" in source
    assert "aws_iam_role.ecs_task_execution" not in source
