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

"""Only the fl-signer can sign with an FL net's root key (FLIP#1851).

The root keys in KMS sign every NVFLARE certificate of their net. Their key policy is explicit and
does not hand the key to IAM, so an administrator's (or the CI apply role's) ``kms:*`` signs nothing:
the account gets the management actions, and ``kms:Sign`` goes to the signer's task role alone. These
are source-level assertions, like the rest of this suite; no plan is made.
"""

import re
import subprocess
from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_DIR = Path(__file__).resolve().parents[1]
SOURCES = {path.name: re.sub(r" +", " ", strip_comments(path.read_text())) for path in sorted(AWS_DIR.glob("*.tf"))}
ALL = "\n".join(SOURCES.values())
KMS = SOURCES["kms.tf"]
SIGNER_ROLE = "aws_iam_role.ecs_fl_signer_task.arn"
NVFLARE_ONLY = re.compile(r"count = (var\.enable_service_discovery && )?local\.fl_signer_enabled")


def _resource(kind: str, name: str) -> str:
    return hcl_block(ALL, f'resource "{kind}" "{name}"')


def _key_policy_statements() -> dict[str, str]:
    policy = hcl_block(KMS, 'data "aws_iam_policy_document" "fl_root_key"')
    statements = {}
    for found in re.finditer(r"^ statement \{", policy, re.M):
        body = hcl_block(policy[found.start() :], "statement")
        statements[re.search(r'sid = "(\w+)"', body).group(1)] = body
    return statements


def test_the_root_key_is_an_asymmetric_signing_key_that_cannot_be_destroyed():
    key = _resource("aws_kms_key", "fl_root")
    assert 'key_usage = "SIGN_VERIFY"' in key
    assert 'customer_master_key_spec = "RSA_4096"' in key
    assert "deletion_window_in_days = 30" in key
    assert "prevent_destroy = true" in hcl_block(key, "lifecycle")
    assert "policy = data.aws_iam_policy_document.fl_root_key.json" in key
    assert "for_each = local.fl_root_key_nets" in key
    assert 'name = "alias/flip-fl-root-${each.key}"' in _resource("aws_kms_alias", "fl_root")


def test_the_account_manages_the_key_but_cannot_sign_or_delegate_signing():
    statements = _key_policy_statements()
    assert set(statements) == {"AccountManagesTheKeyButCannotSign", "SignerReadsThePublicKey", "SignerSigns"}
    account = statements["AccountManagesTheKeyButCannotSign"]
    assert ":root" in account
    actions = set(re.findall(r'"kms:([\w*]+)"', account))
    # No wildcard: `kms:*` to the account root is the default policy, which hands the key to IAM.
    assert not [action for action in actions if "*" in action]
    # CreateGrant and the grant retirements could hand signing on; Verify needs no grant at all.
    assert not actions & {"Sign", "Verify", "CreateGrant", "RetireGrant", "RevokeGrant", "ReplicateKey"}
    assert {"DescribeKey", "GetKeyPolicy", "PutKeyPolicy", "ScheduleKeyDeletion", "TagResource"} <= actions


def test_only_the_signer_role_signs_and_with_one_algorithm():
    statements = _key_policy_statements()
    signing = [sid for sid, body in statements.items() if '"kms:Sign"' in body]
    assert signing == ["SignerSigns"]
    sign = statements["SignerSigns"]
    assert f"identifiers = [{SIGNER_ROLE}]" in sign
    assert 'actions = ["kms:Sign"]' in sign
    assert re.search(
        r'test = "StringEquals"\s*variable = "kms:SigningAlgorithm"\s*values = \["RSASSA_PKCS1_V1_5_SHA_256"\]', sign
    )
    public = statements["SignerReadsThePublicKey"]
    assert f"identifiers = [{SIGNER_ROLE}]" in public
    assert 'actions = ["kms:GetPublicKey"]' in public
    # A wildcard principal would let any role of the account in.
    assert not re.search(r'identifiers = \["\*"\]', "".join(statements.values()))


def test_no_other_role_is_granted_kms_sign():
    """No IAM document in the root grants kms:Sign, a kms wildcard or a grant but the signer's own."""
    granting = {}
    for name, source in SOURCES.items():
        for document in re.findall(r'data "aws_iam_policy_document" "(\w+)"', source):
            body = hcl_block(source, f'data "aws_iam_policy_document" "{document}"')
            if re.search(r'"(kms:(Sign|\*|CreateGrant)|\*)"\s*[,\]]', re.sub(r"resources = \[[^\]]*\]", "", body)):
                granting[document] = name
    assert granting == {"ecs_fl_signer_task": "iam_ecs.tf", "fl_root_key": "kms.tf"}, granting
    policy = hcl_block(SOURCES["iam_ecs.tf"], 'data "aws_iam_policy_document" "ecs_fl_signer_task"')
    assert 'actions = ["kms:GetPublicKey", "kms:Sign"]' in policy
    assert "resources = [for key in aws_kms_key.fl_root : key.arn]" in policy
    # The signer's role holds nothing else, and nobody gets a shell in its task.
    assert len(re.findall(r"^ statement \{", policy, re.M)) == 1
    attached = re.findall(r"role = aws_iam_role\.ecs_fl_signer_task\.(?:id|name)", ALL)
    assert len(attached) == 1
    for other in ("ecs_flip_api_task", "ecs_fl_api_task", "ecs_fl_server_task", "ecs_task_execution_secrets"):
        document = hcl_block(SOURCES["iam_ecs.tf"], f'data "aws_iam_policy_document" "{other}"')
        assert "fl_root" not in document, other


def test_the_signer_role_carries_the_boundary_and_runs_only_the_signer():
    role = _resource("aws_iam_role", "ecs_fl_signer_task")
    assert 'name = "ecs-fl-signer-task-role"' in role
    assert "permissions_boundary = local.iam_permissions_boundary_arn" in role
    users = re.findall(r'resource "aws_ecs_task_definition" "(\w+)"', ALL)
    running = [
        task
        for task in users
        if "aws_iam_role.ecs_fl_signer_task" in hcl_block(ALL, f'resource "aws_ecs_task_definition" "{task}"')
    ]
    assert running == ["fl_signer"]
    service = _resource("aws_ecs_service", "fl_signer")
    assert "enable_execute_command = false" in service
    assert "load_balancer" not in service
    assert "subnets = local.app_subnet_ids" in service
    assert "assign_public_ip = false" in service


def test_the_key_and_the_signer_role_survive_a_backend_switch():
    """A key that existed on one backend only would be planned for destruction, which prevent_destroy refuses."""
    assert 'fl_root_key_nets = toset(["net-1"])' in KMS
    for block in (
        _resource("aws_kms_key", "fl_root"),
        _resource("aws_kms_alias", "fl_root"),
        hcl_block(KMS, 'data "aws_iam_policy_document" "fl_root_key"'),
        _resource("aws_iam_role", "ecs_fl_signer_task"),
        _resource("aws_iam_role_policy", "ecs_fl_signer_task"),
        hcl_block(SOURCES["iam_ecs.tf"], 'data "aws_iam_policy_document" "ecs_fl_signer_task"'),
    ):
        assert "fl_backend" not in block
        assert "fl_signer_enabled" not in block
        assert not re.search(r"^\s*count\s*=", block, re.M)


def test_the_signer_itself_runs_on_an_nvflare_estate_only():
    assert 'fl_signer_enabled = var.fl_backend == "nvflare"' in KMS
    for kind, name in (
        ("aws_security_group", "ecs_fl_signer"),
        ("aws_cloudwatch_log_group", "ecs_fl_signer"),
        ("aws_service_discovery_service", "fl_signer"),
        ("aws_ecs_task_definition", "fl_signer"),
        ("aws_ecs_service", "fl_signer"),
    ):
        assert NVFLARE_ONLY.search(_resource(kind, name)), f"{kind}.{name}"


def test_only_flip_api_reaches_the_signer():
    group = _resource("aws_security_group", "ecs_fl_signer")
    assert "name_prefix" in group
    assert not re.search(r"^\s*ingress\b", group, re.M)
    ingress = [
        body
        for body in re.findall(r'resource "aws_security_group_rule" "\w+" \{(.*?)\n\}', SOURCES["ecs_sg.tf"], re.S)
        if re.search(r"(?<!source_)security_group_id = aws_security_group\.ecs_fl_signer\[0\]\.id", body)
        and 'type = "ingress"' in body
    ]
    assert len(ingress) == 1
    assert "source_security_group_id = aws_security_group.ecs_flip_api.id" in ingress[0]
    assert "from_port = local.fl_signer_port" in ingress[0]
    assert "cidr_blocks" not in ingress[0]
    assert re.search(r"^\s*fl_signer_port = 8080$", SOURCES["ecs_tasks.tf"], re.M)


def test_flip_api_is_told_the_signer_url_on_nvflare_only_and_the_signer_its_keys():
    locals_tf = SOURCES["locals.tf"]
    assert re.search(
        r"fl_signer_env = local\.fl_signer_enabled \? \{\s*FL_SIGNER_URL = "
        r'"http://\$\{local\.service_discovery_names\.fl_signer\}:\$\{local\.fl_signer_port\}"\s*\} : \{\}',
        locals_tf,
    )
    assert "local.fl_signer_env, {" in locals_tf
    assert 'fl_signer = "fl-signer.${local.flip_local_domain}"' in locals_tf
    assert "FL_ENROLMENT_REQUIRED = tostring(var.fl_enrolment_required)" in locals_tf
    env = hcl_block(hcl_block(locals_tf, "ecs_task_env = {"), "fl_signer = {")
    assert dict(re.findall(r"^\s*(\w+) = (.+)$", env, re.M)) == {
        "ENV": '"production"',
        "AWS_REGION": "var.AWS_REGION",
        "SIGNER_KEY_BACKEND": '"kms"',
        "SIGNER_KMS_KEY_IDS": "jsonencode({ for net, key in aws_kms_key.fl_root : net => key.arn })",
        "SIGNER_OIDC_ISSUER": '"https://cognito-idp.${var.AWS_REGION}.amazonaws.com/${module.cognito.user_pool_id}"',
        "SIGNER_OIDC_AUDIENCE": "module.cognito.app_client_id",
        "SIGNER_APPROVER_SUBJECTS": "jsonencode(var.fl_signer_approver_subjects)",
        "SIGNER_HUB_APPROVER_SUBJECTS": "jsonencode(var.fl_signer_hub_approver_subjects)",
    }
    task = hcl_block(SOURCES["ecs_tasks.tf"], 'resource "aws_ecs_task_definition" "fl_signer"')
    assert "environment = [for k, v in local.ecs_task_env.fl_signer : { name = k, value = v }]" in task
    variable = hcl_block(SOURCES["variables.tf"], 'variable "fl_enrolment_required"')
    assert "default = false" in variable


def test_the_approver_lists_default_to_nobody_and_reach_terraform_as_lists(tmp_path):
    """The signer fails closed on an empty list, so unset must stay empty, never a list holding ""."""
    for name in ("fl_signer_approver_subjects", "fl_signer_hub_approver_subjects"):
        variable = hcl_block(SOURCES["variables.tf"], f'variable "{name}"')
        assert "type = list(string)" in variable
        assert "default = []" in variable
        assert "sensitive" not in variable
    makefile = (AWS_DIR / "Makefile").read_text()
    start = makefile.index("fl_signer_comma := ,")
    snippet = makefile[start : makefile.index("export TF_VAR_docker_registry", start)]
    probe = tmp_path / "Makefile"
    probe.write_text(
        snippet
        + "show:\n\t@echo 'A=$(TF_VAR_fl_signer_approver_subjects)'\n"
        + "\t@echo 'H=$(TF_VAR_fl_signer_hub_approver_subjects)'\n"
    )

    def show(*args: str) -> list[str]:
        result = subprocess.run(["make", "-s", "-f", str(probe), "show", *args], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout.splitlines()

    assert show() == ["A=", "H="]
    assert show("FL_SIGNER_APPROVER_SUBJECTS=aa-1, bb-2 ", "FL_SIGNER_HUB_APPROVER_SUBJECTS=cc-3") == [
        'A=["aa-1","bb-2"]',
        'H=["cc-3"]',
    ]
    manifest = (AWS_DIR / "scripts" / "compose-ci-env.sh").read_text()
    assert "\n    FL_SIGNER_APPROVER_SUBJECTS\n    FL_SIGNER_HUB_APPROVER_SUBJECTS\n" in manifest


def test_the_signer_image_is_pinned_like_the_other_fl_images():
    tasks = SOURCES["ecs_tasks.tf"]
    assert 'fl_signer_image = "${var.docker_registry}fl-signer:${local.fl_signer_tag}"' in tasks
    assert (
        'fl_signer_tag = var.fl_signer_image_tag != "" ? var.fl_signer_image_tag : split("@", var.flip_fl_image_tag)[0]'
    ) in tasks
    variable = hcl_block(SOURCES["variables.tf"], 'variable "fl_signer_image_tag"')
    assert 'default = ""' in variable
    assert "must not be 'latest'" in variable
    resolver = (AWS_DIR / "scripts" / "resolve-image-tags.sh").read_text()
    line = next(line for line in resolver.splitlines() if 'resolve "FL signer image"' in line)
    assert '"fl-signer" "fl-signer"' in line
    assert "DOCKER_FL_SIGNER_TAG=${fl_signer_tag}" in resolver
    makefile = (AWS_DIR / "Makefile").read_text()
    assert "ifneq ($(DOCKER_FL_SIGNER_TAG),)" in makefile
    assert "export TF_VAR_fl_signer_image_tag=${DOCKER_FL_SIGNER_TAG}" in makefile
