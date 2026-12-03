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

"""Tests for where the service reads the shared AES key from."""

import base64
from unittest.mock import patch

import pytest

from data_access_api.config import get_settings
from data_access_api.utils.aes_key_source import aes_key_base64
from data_access_api.utils.encryption import get_aes_key


def test_reads_the_key_from_settings():
    with patch("data_access_api.utils.aes_key_source.get_settings") as settings:
        settings.return_value.AES_KEY_BASE64 = "from-the-kit-file"

        assert aes_key_base64() == "from-the-kit-file"


@pytest.mark.parametrize("value", ["", None])
def test_an_empty_key_is_refused_by_name(value):
    with patch("data_access_api.utils.aes_key_source.get_settings") as settings:
        settings.return_value.AES_KEY_BASE64 = value

        with pytest.raises(ValueError, match="AES_KEY_BASE64 is not set"):
            aes_key_base64()


def test_the_configured_key_reaches_the_envelope():
    """Unmocked from settings to key, which every envelope test mocks."""
    with patch("data_access_api.utils.encryption._aes_key_cache", None):
        key = get_aes_key()

    assert key == base64.b64decode(get_settings().AES_KEY_BASE64)
    assert len(key) == 32
