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

"""Static guard: the hub's bastion carries no SSH key and configures itself at first boot (FLIP#2414).

The bastion is reached only through Session Manager, so a key pair on it is a long-lived operator
credential with nothing to protect, and a ``public_key`` read from a laptop file makes every plan
depend on whose laptop ran it. Its packages come from cloud-init, so a replaced bastion needs no
operator step.
"""

import re
from pathlib import Path

from tf_source import hcl_block, strip_comments

AWS_PROVIDER_DIR = Path(__file__).resolve().parent.parent


def _root_module() -> str:
    return "\n".join(strip_comments(p.read_text()) for p in sorted(AWS_PROVIDER_DIR.glob("*.tf")))


def test_the_hub_declares_no_key_pair():
    source = _root_module()
    assert 'resource "aws_key_pair"' not in source
    assert not re.search(r"^\s*key_name\s*=", source, re.MULTILINE)


def test_the_bastion_installs_its_packages_at_first_boot():
    # Read uncommented: strip_comments would take the "#cloud-config" line with it.
    body = hcl_block((AWS_PROVIDER_DIR / "main.tf").read_text(), 'resource "aws_instance" "ec2_instance"')
    assert "#cloud-config" in body
    assert re.search(r"^\s*- postgresql\d+$", body, re.MULTILINE)
    assert re.search(r"^\s*user_data_replace_on_change\s*=\s*true", body, re.MULTILINE)


def test_the_bastion_role_can_open_an_encrypted_session():
    # A platform-managed account encrypts interactive sessions with its own key; a role without
    # kms:Decrypt on it reaches Run Command but fails every `aws ssm start-session` at the handshake.
    source = _root_module()
    document = hcl_block(source, 'data "aws_iam_policy_document" "bastion_session"')
    assert '"kms:Decrypt"' in document
    assert '"alias/accelerator/sessionmanager-logs/session"' in document
    policy = hcl_block(source, 'resource "aws_iam_role_policy" "bastion_session"')
    assert "module.ec2_role.iam_role_name" in policy
    assert "data.aws_iam_policy_document.bastion_session.json" in policy
