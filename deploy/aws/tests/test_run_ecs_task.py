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

"""``run-ecs-task.sh`` waits out a role made in the same apply, and nothing else (FLIP#2456).

The database role task runs under an execution role its own apply creates. Until IAM has spread
the role's policies, the task starts and stops before its container does, because ECS is denied
the secret or the image. That is run again; any other task that never ran fails the apply.
"""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run-ecs-task.sh"

DENIED = (
    "ResourceInitializationError: unable to pull secrets or registry auth: AccessDeniedException: "
    "User: arn:aws:sts::000000000000:assumed-role/x is not authorized to perform: secretsmanager:GetSecretValue"
)

# The first DENIED_RUNS tasks stop with no exit code and STOPPED_REASON; later ones exit 0.
STUB_AWS = """#!/usr/bin/env bash
runs="$STATE/runs"
case "$1 $2" in
  "ecs run-task") echo x >> "$runs"; echo "arn:aws:ecs:eu-west-2:000000000000:task/flip/0123" ;;
  "ecs wait") exit 0 ;;
  "ecs describe-tasks")
    denied=0; [ "$(wc -l < "$runs")" -le "$DENIED_RUNS" ] && denied=1
    case "$*" in
      *stoppedReason*) echo "$STOPPED_REASON" ;;
      *) [ "$denied" = 1 ] && echo "None" || echo "0" ;;
    esac ;;
  *) echo "unexpected aws call: $*" >&2; exit 2 ;;
esac
"""


def _run(tmp_path: Path, denied_runs: int, reason: str = DENIED) -> tuple[subprocess.CompletedProcess, int]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("aws", STUB_AWS), ("sleep", "#!/usr/bin/env bash\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "STATE": str(tmp_path),
        "DENIED_RUNS": str(denied_runs),
        "STOPPED_REASON": reason,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), "flip", "flip-db-app-role:1", "db-app-role", "subnet-a,subnet-b", "sg-1", "eu-west-2"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    return result, len((tmp_path / "runs").read_text().splitlines())


def test_a_task_denied_its_secret_is_run_again(tmp_path):
    result, runs = _run(tmp_path, denied_runs=2)

    assert result.returncode == 0, result.stdout + result.stderr
    assert runs == 3


def test_a_task_that_stays_denied_fails_the_apply(tmp_path):
    result, runs = _run(tmp_path, denied_runs=99)

    assert result.returncode == 1
    assert runs == 6
    assert "never ran" in result.stderr


def test_a_task_that_never_ran_for_another_reason_is_not_run_again(tmp_path):
    result, runs = _run(tmp_path, denied_runs=99, reason="Timeout waiting for network interface provisioning")

    assert result.returncode == 1
    assert runs == 1
