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

from flip_api.config import get_settings
from flip_api.utils.aes_key_source import aes_key_base64
from flip_api.utils.encryption import get_aes_key


def test_production_reads_the_key_from_secrets_manager():
    with (
        patch("flip_api.utils.aes_key_source.get_settings") as get_settings,
        patch("flip_api.utils.aes_key_source.get_secret", return_value="from-secrets-manager") as get_secret,
    ):
        get_settings.return_value.ENV = "production"
        get_settings.return_value.AES_KEY_BASE64 = "from-env"

        assert aes_key_base64() == "from-secrets-manager"
    get_secret.assert_called_once_with("aes_key")


def test_development_reads_the_key_from_the_env_file():
    with (
        patch("flip_api.utils.aes_key_source.get_settings") as get_settings,
        patch("flip_api.utils.aes_key_source.get_secret") as get_secret,
    ):
        get_settings.return_value.ENV = "development"
        get_settings.return_value.AES_KEY_BASE64 = "from-env"

        assert aes_key_base64() == "from-env"
    get_secret.assert_not_called()


@pytest.mark.parametrize(("env", "message"), [("production", "aes_key secret is empty"), ("development", "not set")])
def test_an_empty_key_is_refused_by_name(env, message):
    with (
        patch("flip_api.utils.aes_key_source.get_settings") as get_settings_mock,
        patch("flip_api.utils.aes_key_source.get_secret", return_value=""),
    ):
        get_settings_mock.return_value.ENV = env
        get_settings_mock.return_value.AES_KEY_BASE64 = ""

        with pytest.raises(ValueError, match=message):
            aes_key_base64()


def test_the_configured_key_reaches_the_envelope():
    """Unmocked from settings to key, which every envelope test mocks (tests run with the development settings)."""
    with patch("flip_api.utils.encryption._aes_key_cache", None):
        key = get_aes_key()

    assert key == base64.b64decode(get_settings().AES_KEY_BASE64)
    assert len(key) == 32
