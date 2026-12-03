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
"""The ECS hub runs Flower's SuperLink under its supervisor, with the ServerApp as its own service (#2162).

The layout of the Compose hub (``deploy/compose/compose.prod.flower.yml``, ``tests/test_flower_hub_isolation.py``),
on Fargate. The SuperLink task runs the supervisor as its main process with ``--isolation process``, holds the
SuperNode public keys read-only and no jobs volume, and carries two sidecars: the fleet proxy trusts reach and the
runtime proxy, which serves the ServerApp the Runtime API routes alone. The ServerApp is a service of its own whose
task serves one run and exits, read-only, seeing the CA certificate and the jobs volume and no private key. fl-api
resets the SuperLink through the supervisor for each run, so no one-shot task registers keys any more.

Source-level assertions, like the rest of this suite: the CI plan runs against an NVFLARE estate, so the Flower
branch shows in no plan CI makes, and the NVFLARE branch must plan no change.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = AWS_DIR.parents[1]
# Runs of spaces collapsed, so no assertion depends on `terraform fmt`'s alignment.
SOURCES = {path.name: re.sub(r" +", " ", strip_comments(path.read_text())) for path in sorted(AWS_DIR.glob("*.tf"))}
TASKS = SOURCES["ecs_tasks.tf"]
SG = SOURCES["ecs_sg.tf"]
FLOWER_ONLY = re.compile(r'count\s*=\s*(?:var\.enable_\w+ && )*var\.fl_backend == "flower" \? 1 : 0')


def _resource(kind: str, name: str) -> str:
    for source in SOURCES.values():
        if f'resource "{kind}" "{name}"' in source:
            return hcl_block(source, f'resource "{kind}" "{name}"')
    raise AssertionError(f"no {kind}.{name} in {AWS_DIR}")


def _call(source: str, header: str) -> str:
    """The parenthesis-balanced arguments of the call that ``header`` (ending in ``(``) opens."""
    start = source.index(header) + len(header)
    depth = 1
    for index in range(start, len(source)):
        depth += {"(": 1, ")": -1}.get(source[index], 0)
        if depth == 0:
            return source[start:index]
    raise AssertionError(f"unbalanced parentheses after {header!r}")


def _superlink() -> str:
    return _resource("aws_ecs_task_definition", "fl_server_net_1")


def _serverapp() -> str:
    return _resource("aws_ecs_task_definition", "fl_serverapp_net_1")


def _flower_branch(body: str, attribute: str) -> str:
    """The Flower value of ``attribute = var.fl_backend == "flower" ? [ ... ] : ...`` (the first such list when
    ``attribute`` is empty)."""
    found = re.search(
        rf'{attribute}{" = " if attribute else ""}var\.fl_backend == "flower" \? \[(.*?)\]\s*:\s*', body, re.DOTALL
    )
    assert found, f"no Flower branch of {attribute}"
    return found.group(1)


def _ingress_rules_on(group: str) -> dict[str, str]:
    return {
        name: body
        for name, body in re.findall(r'resource "aws_security_group_rule" "(\w+)" \{(.*?)\n\}', SG, re.DOTALL)
        if re.search(rf"(?<!source_)security_group_id\s*=\s*aws_security_group\.{group}(\[0\])?\.id", body)
        and re.search(r'type\s*=\s*"ingress"', body)
    }


def _env_map(name: str) -> str:
    ecs_task_env = hcl_block(SOURCES["locals.tf"], "ecs_task_env = {")
    start = ecs_task_env.index(f"{name} = ")
    return hcl_block(ecs_task_env[start:], "{")


def test_superlink_ports_admit_only_their_callers():
    rules = _ingress_rules_on("ecs_fl_server")
    by_port = {}
    for name, body in rules.items():
        port = re.search(r"from_port\s*=\s*(\S+)", body).group(1)
        by_port.setdefault(port, []).append((name, body))
    expected = {
        "local.flower_superlink_control_port": "aws_security_group.ecs_fl_api.id",
        "local.flower_supervisor_port": "aws_security_group.ecs_fl_api.id",
        "local.flower_runtime_proxy_port": "aws_security_group.ecs_fl_serverapp[0].id",
    }
    for port, source in expected.items():
        assert len(by_port.get(port, [])) == 1, f"{port}: {by_port.get(port)}"
        name, body = by_port[port][0]
        assert f"source_security_group_id = {source}" in body, name
        assert "cidr_blocks" not in body, name
        assert FLOWER_ONLY.search(body), f"{name} must exist on a Flower estate only"
    assert re.search(r"^\s*flower_supervisor_port\s*=\s*8100$", TASKS, re.M)
    assert re.search(r"^\s*flower_runtime_proxy_port\s*=\s*9091$", TASKS, re.M)


def test_superlink_container_runs_serverapps_out_of_process():
    command = _flower_branch(_superlink(), "command")
    assert '"--isolation", "process"' in command
    assert '"--enable-supernode-auth"' in command
    # The image's own entrypoint is the supervisor (fl-services/flower/superlink/Dockerfile); nothing overrides it.
    assert "entryPoint" not in _superlink()
    dockerfile = (REPO_ROOT / "fl-services/flower/superlink/Dockerfile").read_text()
    assert 'ENTRYPOINT ["python", "/opt/flip/supervisors/superlink_supervisor.py", "--"]' in dockerfile
    assert 'linuxParameters = var.fl_backend == "flower" ? { initProcessEnabled = true } : null' in _superlink()
    ports = _flower_branch(_superlink(), "portMappings")
    assert "local.flower_superlink_control_port" in ports
    assert "local.flower_supervisor_port" in ports


def test_superlink_is_supervised_with_terraform_generated_secrets():
    secrets = _flower_branch(_superlink(), "secrets")
    assert re.search(r'name\s*=\s*"FLOWER_SUPERVISOR_KEY",\s*valueFrom = "\$\{module\.flower_hub_secret\[0\]', secrets)
    assert re.search(
        r'name\s*=\s*"FLOWER_SUPEREXEC_SECRET",\s*valueFrom = "\$\{module\.flower_hub_secret\[0\]', secrets
    )
    env = _env_map("fl_server_flower")
    assert re.search(r'^\s*KEYS_DIR\s*=\s*"/keys"$', env, re.M)
    assert re.search(r'^\s*SUPERLINK_ROOT_CERTIFICATES\s*=\s*"/certs/ca\.crt"$', env, re.M)
    assert re.search(r'^\s*FLWR_TELEMETRY_ENABLED\s*=\s*"0"$', env, re.M)


def test_fl_api_reaches_the_supervisor_with_its_key():
    env = _env_map("fl_api_flower")
    assert 'SUPERVISOR_URL = "http://${local.service_discovery_names.fl_server}:${local.flower_supervisor_port}"' in (
        re.sub(r" +", " ", env)
    )
    fl_api = _resource("aws_ecs_task_definition", "fl_api_net_1")
    flower_secrets = re.search(r'var\.fl_backend == "flower" \? \[(.*?)\] : \[\]', fl_api, re.DOTALL)
    assert flower_secrets, "fl-api's Flower-only secrets list was not found"
    assert re.search(r'name\s*=\s*"FLOWER_SUPERVISOR_KEY"', flower_secrets.group(1))
    assert ":supervisor_key::" in flower_secrets.group(1)


def test_fl_api_replaces_the_serverapp_task_of_its_own_service():
    """fl-api stops the ServerApp service's task around each run and waits for a fresh one (#2162)."""
    env = _env_map("fl_api_flower")
    assert re.search(r"^\s*SERVERAPP_ECS_CLUSTER\s*=\s*aws_ecs_cluster\.flip\.name$", env, re.M)
    service_name = re.search(r'name\s*=\s*"([\w-]+)"', _resource("aws_ecs_service", "fl_serverapp_net_1")).group(1)
    assert re.search(rf'^\s*SERVERAPP_ECS_SERVICE\s*=\s*"{service_name}"$', env, re.M)
    assert re.search(r"^\s*AWS_REGION\s*=\s*var\.AWS_REGION$", env, re.M)
    for name in ("SERVERAPP_ECS_CLUSTER", "SERVERAPP_ECS_SERVICE", "AWS_REGION"):
        assert name not in _env_map("fl_api"), f"the NVFLARE fl-api has no ServerApp task: {name}"


def _fl_api_ecs_statements() -> dict[str, str]:
    """The fl-api role's ECS statements, each its ``dynamic "statement"`` body, by sid."""
    policy = hcl_block(SOURCES["iam_ecs.tf"], 'data "aws_iam_policy_document" "ecs_fl_api_task"')
    actions = re.findall(r'"ecs:([A-Z]\w+)"', policy)
    assert sorted(actions) == ["DescribeTasks", "ListTasks", "StopTask"], "the fl-api role's only ECS actions"
    statements = {}
    for sid in ("ListServerAppTasks", "StopServerAppTasks"):
        start = policy.rindex('dynamic "statement"', 0, policy.index(f'sid = "{sid}"'))
        statements[sid] = hcl_block(policy[start:], 'dynamic "statement"')
    return statements


def test_fl_api_role_may_list_describe_and_stop_tasks_of_the_hub_cluster_only():
    statements = _fl_api_ecs_statements()
    for sid, body in statements.items():
        assert 'for_each = var.fl_backend == "flower" ? [1] : []' in body, sid
        assert re.search(
            r'condition \{\s*test = "ArnEquals"\s*variable = "ecs:cluster"\s*values = \[aws_ecs_cluster\.flip\.arn\]',
            body,
        ), sid
    listing, stopping = statements["ListServerAppTasks"], statements["StopServerAppTasks"]
    assert re.search(r'actions = \["ecs:ListTasks"\]', listing)
    # ListTasks names no task: the cluster condition is its scope.
    assert re.search(r'resources = \["\*"\]', listing)
    assert re.search(r'actions = \["ecs:DescribeTasks", "ecs:StopTask"\]', stopping)
    # Of that cluster's tasks, only those of the ServerApp service: never flip-api's or the SuperLink's.
    assert re.search(
        r'condition \{\s*test = "StringEquals"\s*variable = "aws:ResourceTag/flip:role"\s*'
        r'values = \[local\.flower_serverapp_tag\["flip:role"\]\]',
        stopping,
    )
    assert "aws:ResourceTag" not in listing
    assert (
        'resources = ["arn:aws:ecs:${var.AWS_REGION}:${data.aws_caller_identity.current.account_id}:task/'
        '${aws_ecs_cluster.flip.name}/*"]'
    ) in stopping
    role = _resource("aws_iam_role", "ecs_fl_api_task")
    assert "permissions_boundary = local.iam_permissions_boundary_arn" in role


def test_no_task_definition_disables_the_supervisor():
    """Ruling 3: an unsupervised net is an operator's visible choice, never an ECS default."""
    for name, source in SOURCES.items():
        assert "FLOWER_SUPERVISOR_DISABLED" not in source, name


def test_superlink_mounts_keys_writable_certs_read_only_and_no_jobs_volume():
    """The supervisor writes the public key of each enrolment an admin approves into KEYS_DIR (FLIP#1851)."""
    task = _superlink()
    mounts = _flower_branch(task[task.index("mountPoints = concat(") :], "")
    assert re.search(
        r'sourceVolume\s*=\s*"efs-fl-net-1-keys"\s*containerPath\s*=\s*"/keys"\s*readOnly\s*=\s*false', mounts
    )
    assert re.search(
        r'sourceVolume\s*=\s*"efs-fl-net-1-certs"\s*containerPath\s*=\s*"/certs"\s*readOnly\s*=\s*true', mounts
    )
    assert "efs-fl-net-1-jobs" not in mounts
    volumes = hcl_block(hcl_block(TASKS, "fl_server_task_volumes = {"), "flower = {")
    assert set(re.findall(r'"([\w-]+)"\s*=', volumes)) == {"efs-fl-net-1-certs", "efs-fl-net-1-keys"}


def test_provisioning_never_removes_a_key_it_did_not_sync():
    """KEYS_DIR also holds enrolled trusts' keys, which S3 never has; the kit's own are replaced by timestamp."""
    flower = _resource("aws_ecs_task_definition", "efs_provision").split(" : [", 1)[0]
    assert "/mnt/flower-keys -mindepth" not in flower
    sync = next(line for line in flower.splitlines() if "/mnt/flower-keys/" in line and "aws s3 sync" in line)
    assert "--delete" not in sync
    assert sync.rstrip().endswith('--exclude "*" --include "*.pub" --exact-timestamps')
    # The access point acts as its own uid whoever the caller is, so the SuperLink's user can write it.
    assert "FlServer = {" in SOURCES["efs.tf"]
    server = hcl_block(SOURCES["efs.tf"], "FlServer = {")
    assert "actions = local.efs_read_write" in server


def test_runtime_proxy_sidecar_serves_the_runtime_map():
    task = _superlink()
    start = task.index('name = "runtime-proxy"')
    proxy = hcl_block(task[task.rindex("{", 0, start) :], "{")
    assert "image = local.fl_fleet_proxy_image" in proxy
    assert "essential = true" in proxy
    env = dict(re.findall(r'^\s*\{ name = "(\w+)", value = (.+?) \},$', proxy, re.M))
    assert env == {
        "FLEET_PROXY_ROUTES_MAP": '"/etc/nginx/runtime-routes.map"',
        "FLEET_PROXY_LISTEN_PORT": "tostring(local.flower_runtime_proxy_port)",
        "FLEET_PROXY_UPSTREAM": '"127.0.0.1:${local.flower_superlink_control_port}"',
        "FLEET_PROXY_UPSTREAM_TLS_NAME": '"localhost"',
    }
    assert "containerPort = local.flower_runtime_proxy_port" in proxy
    assert "readonlyRootFilesystem = local.service_readonly_root" in proxy
    assert '{ sourceVolume = "runtime-proxy-tmp", containerPath = "/tmp", readOnly = false }' in proxy
    assert 'awslogs-stream-prefix = "runtime-proxy"' in proxy


def test_serverapp_task_is_read_only_and_reaches_only_the_runtime_proxy():
    task = _serverapp()
    assert FLOWER_ONLY.search(task)
    assert 'family = "fl-serverapp-net-1"' in task
    assert "image = local.fl_server_image" in task
    assert 'entryPoint = ["python", "/opt/flip/supervisors/serverapp_supervisor.py", "--", "flower-superexec"]' in task
    assert re.search(
        r'command = \[\s*"--runtime-api-address", "\$\{local\.service_discovery_names\.fl_server\}:\$\{local\.'
        r'flower_runtime_proxy_port\}",\s*"--root-certificates", "/certs/ca\.crt",\s*\]',
        task,
    )
    assert 'user = "49999:49999"' in task
    assert "readonlyRootFilesystem = true" in task
    assert "linuxParameters = { initProcessEnabled = true }" in task
    assert "essential = true" in task
    assert "environment = [for k, v in local.ecs_task_env.fl_serverapp_flower" in task
    assert re.search(r'name\s*=\s*"FLOWER_SUPEREXEC_SECRET",\s*valueFrom = "\$\{module\.flower_hub_secret\[0\]', task)
    assert "FLOWER_SUPERVISOR_KEY" not in task
    mounts = re.findall(r'\{ sourceVolume = "([\w-]+)", containerPath = "([^"]+)", readOnly = (\w+) \}', task)
    assert sorted(mounts) == [
        ("efs-fl-net-1-ca", "/certs", "true"),
        ("efs-fl-net-1-jobs", "/app/src", "true"),
        ("tmp", "/tmp", "false"),
    ], mounts
    assert "aws_iam_role.ecs_fl_serverapp_task[0].arn" in task


def test_serverapp_sees_the_ca_certificate_alone():
    """Ruling 8: its EFS access point holds ca.crt and nothing else, copied there by the provisioning task."""
    volumes = hcl_block(TASKS, "fl_serverapp_task_volumes = {")
    assert set(re.findall(r'"([\w-]+)"\s*=\s*"(\w+)"', volumes)) == {
        ("efs-fl-net-1-ca", "fl_server_ca"),
        ("efs-fl-net-1-jobs", "fl_jobs"),
    }
    access_points = _call(SOURCES["efs.tf"], "efs_access_points = merge(")
    ca = hcl_block(access_points, "fl_server_ca = {")
    assert 'path = "/fl-server-net-1/ca"' in ca
    assert 'var.fl_backend == "flower" ? {' in access_points
    provision = _resource("aws_ecs_task_definition", "efs_provision")
    flower = provision.split(" : [", 1)[0]
    assert "find /mnt/flower-ca -mindepth 1 -delete" in flower
    assert "cp /mnt/flower-certs/ca.crt /mnt/flower-ca/ca.crt" in flower
    assert '"efs-flower-ca" = "fl_server_ca"' in hcl_block(SOURCES["ecs_efs_provision.tf"], "flower = {")


@pytest.mark.parametrize("service", ["fl_server_net_1", "fl_api_net_1"])
def test_two_flower_superlinks_or_fl_apis_never_run_at_once(service):
    """A deploy of the Flower SuperLink, or of its fl-api, stops the old task before it starts the new one. Two
    SuperLinks behind one Cloud Map name could take a run on one fl-api never reset, and two fl-apis share neither
    their lifetime lock nor their one-submission guard. NVFLARE keeps its rolling deploy."""
    body = _resource("aws_ecs_service", service)

    assert 'deployment_minimum_healthy_percent = var.fl_backend == "flower" ? 0 : 100' in body
    assert 'deployment_maximum_percent = var.fl_backend == "flower" ? 100 : 200' in body
    # ECS refuses a maximum of 100 % while Availability Zone Rebalancing is on (#2207).
    assert 'availability_zone_rebalancing = "DISABLED"' in body


def test_serverapp_service_has_no_cloud_map_entry_or_load_balancer():
    service = _resource("aws_ecs_service", "fl_serverapp_net_1")
    assert FLOWER_ONLY.search(service)
    assert "service_registries" not in service
    assert "load_balancer" not in service
    assert "security_groups = [aws_security_group.ecs_fl_serverapp[0].id]" in service
    assert "enable_execute_command = false" in service
    assert re.search(r"ignore_changes\s*=\s*\[desired_count\]", service)


def test_serverapp_tasks_carry_the_tag_fl_apis_stop_grant_names():
    """ECS copies the service's tags onto each task it starts; a tag change redeploys, so the running task has it."""
    assert re.search(r'flower_serverapp_tag = \{ "flip:role" = "flower-serverapp" \}', SOURCES["ecs_services.tf"])
    service = _resource("aws_ecs_service", "fl_serverapp_net_1")
    assert 'propagate_tags = "SERVICE"' in service
    assert "tags = local.flower_serverapp_tag" in service
    assert "force_new_deployment = true" in service
    assert "triggers = local.flower_serverapp_tag" in service
    for name in ("flip_api", "fl_api_net_1", "fl_server_net_1"):
        assert "flower_serverapp_tag" not in _resource("aws_ecs_service", name), name


def test_serverapp_sg_has_no_ingress():
    group = _resource("aws_security_group", "ecs_fl_serverapp")
    assert FLOWER_ONLY.search(group)
    assert not _ingress_rules_on("ecs_fl_serverapp")
    efs = _resource("aws_security_group_rule", "efs_ingress_ecs_fl_serverapp")
    assert "source_security_group_id = aws_security_group.ecs_fl_serverapp[0].id" in efs
    assert FLOWER_ONLY.search(efs)


def test_serverapp_role_carries_the_boundary_and_no_policy():
    role = _resource("aws_iam_role", "ecs_fl_serverapp_task")
    assert FLOWER_ONLY.search(role)
    assert "permissions_boundary = local.iam_permissions_boundary_arn" in role
    iam = SOURCES["iam_ecs.tf"]
    assert not re.search(r"role\s*=\s*aws_iam_role\.ecs_fl_serverapp_task", iam)
    policy = _call(SOURCES["efs.tf"], "efs_access_points_by_role = merge(")
    assert re.search(
        r"FlServerApp = \{\s*role\s*=\s*aws_iam_role\.ecs_fl_serverapp_task\[0\]\.arn\s*"
        r"access_points = values\(local\.fl_serverapp_task_volumes\)",
        policy,
    )


def _efs_role_actions() -> dict[str, str]:
    """Each role of the EFS file system policy -> its ``actions`` expression."""
    roles = _call(SOURCES["efs.tf"], "efs_access_points_by_role = merge(")
    return dict(re.findall(r"(\w+) = \{[^{}]*?actions = (\S+(?: \S+)*?)\n", roles))


def test_the_serverapp_role_may_mount_its_volumes_but_never_write_them():
    """Researcher code holds the role's credentials and reaches EFS on 2049, so read-only cannot rest on the mount
    flag alone: the file system policy grants the ServerApp ClientMount, never ClientWrite or ClientRootAccess."""
    actions = _efs_role_actions()
    assert actions["FlServerApp"] == '["elasticfilesystem:ClientMount"]'
    statement = hcl_block(SOURCES["efs.tf"], 'resource "aws_efs_file_system_policy" "flip_fl"')
    allow = statement[statement.index('Sid = "Allow${name}"') :]
    assert re.search(r"Action = r\.actions\n", allow), "each Allow statement takes its role's own actions"


def test_the_other_efs_roles_keep_their_actions():
    """FlApi, FlServer and FlKitProvision keep exactly the pair they had, so the NVFLARE policy JSON is unchanged."""
    efs = SOURCES["efs.tf"]
    assert 'efs_read_write = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]' in efs
    actions = _efs_role_actions()
    assert set(actions) == {"FlApi", "FlServer", "FlKitProvision", "FlServerApp"}, actions
    for role in ("FlApi", "FlServer", "FlKitProvision"):
        assert actions[role] == "local.efs_read_write", role
    assert "ClientRootAccess" not in efs.split('Sid = "Allow${name}"', 1)[1]


def test_hub_secrets_come_from_terraform_not_tf_vars():
    main = SOURCES["main.tf"]
    for name in ("flower_superexec_secret", "flower_supervisor_key"):
        password = _resource("random_password", name)
        assert "length = 48" in password
        assert "special = false" in password
        assert FLOWER_ONLY.search(password)
    secret = hcl_block(main, 'module "flower_hub_secret"')
    assert FLOWER_ONLY.search(secret)
    assert 'name = "flower-hub"' in secret
    assert "superexec_secret = random_password.flower_superexec_secret[0].result" in secret
    assert "supervisor_key = random_password.flower_supervisor_key[0].result" in secret
    # A backend switch away from Flower and back must be able to create the secret again under its name.
    assert "recovery_window_in_days = 0" in secret
    assert re.search(r"checkov:skip=CKV2_AWS_57:\S", (AWS_DIR / "main.tf").read_text())
    execution = hcl_block(SOURCES["iam_ecs.tf"], 'data "aws_iam_policy_document" "ecs_task_execution_secrets"')
    assert 'for_each = var.fl_backend == "flower" ? [module.flower_hub_secret[0].secret_arn] : []' in execution
    # Nothing supplies them: no Terraform input, so no CI manifest entry or GitHub environment secret.
    inputs = [
        path
        for pattern in ("deploy/aws/*.tf", "deploy/aws/Makefile", "deploy/aws/scripts/*.sh", "deploy/*.mk")
        + (".github/workflows/*.yml",)
        for path in REPO_ROOT.glob(pattern)
    ]
    assert inputs
    assert not [str(p) for p in inputs if re.search(r"TF_VAR_flower_super", p.read_text(), re.I)]
    assert not re.search(r'variable "flower_super', SOURCES["variables.tf"], re.I)


def test_no_key_registration_task_remains():
    assert not (AWS_DIR / "ecs_flower.tf").exists()
    assert not (REPO_ROOT / "fl-services/flower/register-supernode-keys.sh").exists()
    for name, source in SOURCES.items():
        assert not re.search(r"register.supernode|flower_register", source), name
    # The one-shot ran with the fl-api's security group, which admitted itself for it; flip-api is its one caller now.
    assert set(_ingress_rules_on("ecs_fl_api")) == {"ecs_fl_api_ingress_flip_api_http"}


def test_nvflare_branch_is_unchanged():
    """Every new resource is Flower-only, and the shared ones keep their NVFLARE values."""
    for kind, name in (
        ("aws_ecs_task_definition", "fl_serverapp_net_1"),
        ("aws_ecs_service", "fl_serverapp_net_1"),
        ("aws_security_group", "ecs_fl_serverapp"),
        ("aws_security_group_rule", "ecs_fl_serverapp_egress_all"),
        ("aws_security_group_rule", "ecs_fl_server_ingress_fl_api_supervisor"),
        ("aws_security_group_rule", "ecs_fl_server_ingress_serverapp_runtime"),
        ("aws_security_group_rule", "efs_ingress_ecs_fl_serverapp"),
        ("aws_iam_role", "ecs_fl_serverapp_task"),
        ("random_password", "flower_superexec_secret"),
        ("random_password", "flower_supervisor_key"),
    ):
        assert FLOWER_ONLY.search(_resource(kind, name)), f"{kind}.{name}"
    assert 'data "aws_ecs_task_definition" "fl_serverapp_net_1"' in SOURCES["ecs_services.tf"]
    assert FLOWER_ONLY.search(
        hcl_block(SOURCES["ecs_services.tf"], 'data "aws_ecs_task_definition" "fl_serverapp_net_1"')
    )
    superlink = _superlink()
    assert re.search(r'memoryReservation = var\.fl_backend == "flower" \? \d+ : 8192', superlink)
    assert 'cpu = "1024"' in superlink
    assert 'memory = "8192"' in superlink
    assert 'secrets = var.fl_backend == "flower" ? [' in superlink
    assert "] : null" in superlink
    nvflare_volumes = hcl_block(hcl_block(TASKS, "fl_server_task_volumes = {"), "nvflare = {")
    assert set(re.findall(r'"([\w-]+)"\s*=', nvflare_volumes)) == {
        "efs-fl-server-net-1-local",
        "efs-fl-server-net-1-startup",
        "efs-fl-server-net-1-transfer",
        "efs-fl-server-net-1-checkpoints",
    }
    policy = _call(SOURCES["efs.tf"], "efs_access_points_by_role = merge(")
    assert 'var.fl_backend == "flower" ? {' in policy
