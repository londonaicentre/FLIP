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

from tests.xnat_seg_upload import kit_admin_password


def _kits(tmp_path):
    (tmp_path / ".env.GSTT.development").write_text(
        "XNAT_PORT=8104\nXNAT_WEB_PORT=8105\nXNAT_ADMIN_PASSWORD=gstt-pass\n"  # pragma: allowlist secret
    )
    (tmp_path / ".env.KCH.development").write_text(
        "# XNAT_WEB_PORT=8105\nXNAT_PORT=8107\nXNAT_ADMIN_PASSWORD=kch-pass\n"  # pragma: allowlist secret
    )
    (tmp_path / ".env.GSTT.development.example").write_text("XNAT_WEB_PORT=8109\nXNAT_ADMIN_PASSWORD=x\n")
    return tmp_path


def test_each_xnat_gets_the_password_of_the_kit_that_publishes_its_port(tmp_path):
    trust_dir = _kits(tmp_path)
    assert kit_admin_password("http://127.0.0.1:8105", trust_dir) == "gstt-pass"  # pragma: allowlist secret
    # No XNAT_WEB_PORT (the commented line does not count): the web UI is on XNAT_PORT.
    assert kit_admin_password("http://127.0.0.1:8107", trust_dir) == "kch-pass"  # pragma: allowlist secret


def test_the_loopback_port_finds_the_kit_too(tmp_path):
    """xnat-web's loopback port is the web port + 10000, unless the kit sets XNAT_LOOPBACK_PORT (FLIP#2524)."""
    trust_dir = _kits(tmp_path)
    assert kit_admin_password("http://127.0.0.1:18105", trust_dir) == "gstt-pass"  # pragma: allowlist secret
    (trust_dir / ".env.KCH.development").write_text(
        "XNAT_WEB_PORT=8107\nXNAT_LOOPBACK_PORT=28107\nXNAT_ADMIN_PASSWORD=kch-pass\n"  # pragma: allowlist secret
    )
    assert kit_admin_password("http://127.0.0.1:28107", trust_dir) == "kch-pass"  # pragma: allowlist secret
    assert kit_admin_password("http://127.0.0.1:18107", trust_dir) is None


def test_no_kit_for_the_port_gives_none(tmp_path):
    # The .example template is not a kit.
    assert kit_admin_password("http://127.0.0.1:8109", _kits(tmp_path)) is None
