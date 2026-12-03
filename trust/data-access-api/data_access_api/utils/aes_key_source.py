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

"""Where data-access-api reads the shared AES key from. The envelope that uses it is ``encryption.py``."""

from data_access_api.config import get_settings


def aes_key_base64() -> str:
    """Return the shared key, base64-encoded, from the trust's kit file (``AES_KEY_BASE64``).

    Raises:
        ValueError: The key is empty.
    """
    key = get_settings().AES_KEY_BASE64
    if not key:
        raise ValueError("AES_KEY_BASE64 is not set in the trust's kit file")
    return key
