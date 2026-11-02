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

import hashlib
import os

# Plaintext test key used by tests to authenticate against the /cohort router.
# Provisioned via TRUST_INTERNAL_SERVICE_KEY below so Settings() picks it up at
# app-import time.
TEST_TRUST_INTERNAL_SERVICE_KEY = "test-trust-internal-key"  # pragma: allowlist secret
AUTH_HEADERS = {"X-Trust-Internal-Service-Key": TEST_TRUST_INTERNAL_SERVICE_KEY}

# 32-byte AES key (base64), pinned below so a developer's exported key cannot win.
TEST_AES_KEY_BASE64 = "QgZ+TBA0lUxcuCiRPLneFe/JjMaUEUJWHACHHGz2gGA="  # pragma: allowlist secret

# The fl-client sends a key derived from the trust-internal one, which opens /cohort/dataframe only.
FL_CLIENT_HEADERS = {
    "X-Trust-Internal-Service-Key": hashlib.sha256(
        f"flip-fl-client:{TEST_TRUST_INTERNAL_SERVICE_KEY}".encode()
    ).hexdigest()
}


def auth_headers_for(path: str) -> dict[str, str]:
    """The header the route's real caller sends: the fl-client's on /cohort/dataframe, else trust-api's."""
    return FL_CLIENT_HEADERS if path == "/cohort/dataframe" else AUTH_HEADERS


# Set dummy environment variables required by Settings() before any app code
# is imported.  These are only used in tests; real values come from Docker
# Compose environment or .env files in deployed environments.
_TEST_ENV_DEFAULTS = {
    "DATA_ACCESS_POSTGRES_USER": "test_user",
    "DATA_ACCESS_POSTGRES_PASSWORD": "test_password",  # pragma: allowlist secret
    "OMOP_POSTGRES_DB": "test_omop_db",
}
# The keys the test request headers are built from are pinned, not defaulted: a developer's exported key (a dev
# instance's env file mints a real one) would otherwise win and every authenticated route would answer 403.
os.environ["AES_KEY_BASE64"] = TEST_AES_KEY_BASE64
os.environ["TRUST_INTERNAL_SERVICE_KEY"] = TEST_TRUST_INTERNAL_SERVICE_KEY

for key, value in _TEST_ENV_DEFAULTS.items():
    # Treat unset *and* unreplaced `<placeholder>` values from .env.development.example
    # as missing — otherwise the placeholder leaks through and base64-decoding the
    # AES key fails with "Incorrect padding" mid-test.
    current = os.environ.get(key, "")
    if not current or (current.startswith("<") and current.endswith(">")):
        os.environ[key] = value
