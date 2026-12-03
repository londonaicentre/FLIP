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

from trust_api.config import Settings


def test_internal_url_vars_default(monkeypatch):
    """The sibling-service URLs are docker-topology constants (service name +
    container port), so Settings supplies them when the kit omits them — the
    kits no longer carry these."""
    monkeypatch.delenv("DATA_ACCESS_API_URL", raising=False)
    monkeypatch.delenv("IMAGING_API_URL", raising=False)

    settings = Settings()

    assert settings.DATA_ACCESS_API_URL == "http://data-access-api:8000"
    assert settings.IMAGING_API_URL == "http://imaging-api:8000"


def test_fl_enrolment_is_off_by_default_and_an_empty_kit_line_means_the_default(monkeypatch):
    """Compose passes a kit's missing line as an empty string: that must not stop trust-api booting (FLIP#1851)."""
    for name in ("FL_ENROLMENT", "FL_BACKEND", "FL_ENROLMENT_STORE", "FL_ENROLMENT_DIR", "FL_ENROLMENT_SECRET_NAME"):
        monkeypatch.setenv(name, "")

    settings = Settings(_env_file=None)

    assert settings.FL_ENROLMENT is False
    assert settings.FL_BACKEND == "nvflare"
    assert settings.FL_ENROLMENT_STORE == "dir"
    assert settings.FL_ENROLMENT_DIR == "/fl-enrolment"
    assert not settings.FL_ENROLMENT_SECRET_NAME


def test_fl_enrolment_settings_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("FL_ENROLMENT", "true")
    monkeypatch.setenv("FL_BACKEND", "flower")
    monkeypatch.setenv("FL_ENROLMENT_STORE", "k8s-secret")
    monkeypatch.setenv("FL_ENROLMENT_SECRET_NAME", "flip-fl-enrolment")  # pragma: allowlist secret

    settings = Settings(_env_file=None)

    assert settings.FL_ENROLMENT is True
    assert settings.FL_BACKEND == "flower"
    assert settings.FL_ENROLMENT_STORE == "k8s-secret"
    assert settings.FL_ENROLMENT_SECRET_NAME == "flip-fl-enrolment"  # pragma: allowlist secret
