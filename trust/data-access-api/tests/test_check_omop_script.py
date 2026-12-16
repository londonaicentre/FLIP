# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import OperationalError

from data_access_api.scripts import check_omop


@pytest.fixture
def engine():
    engine = MagicMock()
    with patch.object(check_omop, "get_engine", return_value=engine), patch.object(check_omop.time, "sleep"):
        yield engine


def test_a_prepared_database_passes(engine, capsys):
    engine.connect.return_value.__enter__.return_value.scalar.return_value = True
    assert check_omop.main() == 0
    assert "holds the OMOP tables" in capsys.readouterr().out


def test_a_database_nobody_prepared_names_the_step_that_does(engine, capsys):
    engine.connect.return_value.__enter__.return_value.scalar.return_value = False
    assert check_omop.main() == 1
    assert "make prepare-omop" in capsys.readouterr().out


def test_a_database_that_refuses_shows_the_drivers_reason(engine, capsys):
    engine.connect.side_effect = OperationalError("select 1", {}, Exception("certificate verify failed"))
    assert check_omop.main() == 1
    assert engine.connect.call_count == check_omop.ATTEMPTS
    assert "certificate verify failed" in capsys.readouterr().out
