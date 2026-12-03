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

from unittest.mock import patch

from data_access_api.utils.aes_key_source import aes_key_base64


def test_reads_the_key_from_settings():
    with patch("data_access_api.utils.aes_key_source.get_settings") as get_settings:
        get_settings.return_value.AES_KEY_BASE64 = "from-the-kit-file"

        assert aes_key_base64() == "from-the-kit-file"
