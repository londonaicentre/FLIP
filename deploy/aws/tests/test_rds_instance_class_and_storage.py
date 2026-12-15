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

"""Static guard: the FLIP database runs on Graviton with gp3 storage (FLIP#2460).

``storage_type`` has to be stated: left unset, an existing instance keeps the type it was created
with, which is gp2 on both estates. gp3 costs the same at this size and has a fixed 3,000 IOPS
baseline where a 20 GB gp2 volume has 100 IOPS and burst credits.
"""

import re
from pathlib import Path

import pytest
from tf_source import hcl_block, strip_comments

MAIN_TF = Path(__file__).resolve().parent.parent / "main.tf"


@pytest.mark.parametrize(("argument", "value"), [("instance_class", "db.t4g.micro"), ("storage_type", "gp3")])
def test_flip_db_sets(argument: str, value: str) -> None:
    """The module call sets the argument to the literal value."""
    body = strip_comments(hcl_block(MAIN_TF.read_text(), 'module "flip_db"'))
    assert re.search(rf'^\s*{argument}\s*=\s*"{re.escape(value)}"\s*$', body, re.MULTILINE), (
        f'module "flip_db" in main.tf must set {argument} = "{value}" (FLIP#2460)'
    )
