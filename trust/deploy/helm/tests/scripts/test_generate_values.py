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

"""Unit tests for scripts/generate_values.py's env → Helm-values mapping, for the one
value whose absence the chart refuses to render: flClient.kitHostPath (FLIP#965/#1009).

generate_values.py and sync_k8s_kit.py both turn a kit file into a Helm override, so they
must agree on what a kit without FL_KIT_DIR means — the canonical /opt/flip/fl-kit that
every shipped kit sets and the default `make stage-kit` writes to — rather than one
falling back and the other dropping the key.
"""

import importlib.util
import json
import stat
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "generate_values.py"
_spec = importlib.util.spec_from_file_location("generate_values", _SCRIPT)
generate_values = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generate_values)


_KIT = {
    "TRUST_NAME": "Kubernetes Trust",
    "TRUST_NUMBER": "2",
    "CENTRAL_HUB_API_URL": "https://stag.flip.aicentre.co.uk/api",
    "FL_BACKEND": "Flower",
    "FL_KIT_DIR": "/srv/kits/Trust_K8s",
}


def kit_host_path(env):
    overrides, _secrets = generate_values.build_values(env)
    return overrides["flClient"]["kitHostPath"]


def test_kit_host_path_comes_from_fl_kit_dir():
    assert kit_host_path(_KIT) == "/srv/kits/Trust_K8s"


def test_kit_host_path_falls_back_to_the_canonical_path_when_fl_kit_dir_is_absent():
    """The chart's `required` guard would otherwise refuse the render for a kit that
    simply never carried the field — the same default sync_k8s_kit.py renders."""
    kit = {k: v for k, v in _KIT.items() if k != "FL_KIT_DIR"}
    assert kit_host_path(kit) == generate_values.DEFAULT_KIT_HOST_PATH == "/opt/flip/fl-kit"


def test_kit_host_path_falls_back_when_fl_kit_dir_is_blank():
    """A commented-out or cleared value must not surface as an empty path either."""
    assert kit_host_path({**_KIT, "FL_KIT_DIR": "   "}) == "/opt/flip/fl-kit"


def test_fallback_does_not_touch_the_other_mapped_values():
    overrides, _secrets = generate_values.build_values({k: v for k, v in _KIT.items() if k != "FL_KIT_DIR"})
    assert overrides["flBackend"] == "flower"
    assert overrides["trustNumber"] == "2"
    assert overrides["trustApi"]["env"]["CENTRAL_HUB_API_URL"] == _KIT["CENTRAL_HUB_API_URL"]


def test_both_override_generators_share_the_fallback():
    """sync_k8s_kit.render_override is the other writer of flClient.kitHostPath."""
    sync_script = Path(__file__).resolve().parents[2] / "sync_k8s_kit.py"
    sync_spec = importlib.util.spec_from_file_location("sync_k8s_kit", sync_script)
    sync_k8s_kit = importlib.util.module_from_spec(sync_spec)
    sync_spec.loader.exec_module(sync_k8s_kit)
    out = sync_k8s_kit.render_override({"FL_BACKEND": "nvflare"}, "Trust_K8s", "eu-west-2")
    assert f"\nflClient:\n  kitHostPath: {generate_values.DEFAULT_KIT_HOST_PATH}\n" in out


def test_the_kits_docker_tag_becomes_the_charts_release_pin():
    """The kit's Hub-shared DOCKER_TAG is the release the site runs (FLIP#1204); before this it
    never reached Helm, and a Kubernetes site stayed on nine hand-edited `image.tag: stag`."""
    overrides, _secrets = generate_values.build_values({**_KIT, "DOCKER_TAG": "v0.6.0"})
    assert overrides["global"]["image"]["tag"] == "v0.6.0"


def test_a_kit_without_docker_tag_leaves_the_release_pin_alone():
    """Dev kits keep the Hub-shared block commented out; the chart's own per-service tags apply."""
    overrides, _secrets = generate_values.build_values(_KIT)
    assert "global" not in overrides


def test_the_kits_image_opt_outs_become_chart_pins():
    """OMOP_DB_TAG / ORTHANC_TAG / XNAT_TAG hold one image back from DOCKER_TAG on compose
    (`${OMOP_DB_TAG:-${DOCKER_TAG}}`); the chart's `<svc>.image.pin` is their twin."""
    pins = {"OMOP_DB_TAG": "latest", "ORTHANC_TAG": "sha-2bf07b9", "XNAT_TAG": "v0.6.0"}
    kit = {**_KIT, "DOCKER_TAG": "sha-badcff1", **pins}
    overrides, _secrets = generate_values.build_values(kit)
    assert overrides["omopDb"]["image"]["pin"] == "latest"
    assert overrides["orthanc"]["image"]["pin"] == "sha-2bf07b9"
    assert overrides["xnat"]["image"]["pin"] == "v0.6.0"
    unpinned, _secrets = generate_values.build_values({**_KIT, "DOCKER_TAG": "v0.6.0"})
    assert "pin" not in unpinned.get("omopDb", {}).get("image", {})
    assert "orthanc" not in unpinned or "image" not in unpinned["orthanc"]


def test_the_fl_client_follows_docker_fl_tag_only_when_it_names_an_immutable_image():
    """Compose runs the client at DOCKER_FL_TAG outright; the chart does so for a release or a
    CI sha- tag, and leaves a dev kit's locally built `dev` / the floating `stag` alone."""
    for tag in ("v0.6.1", "v0.6.1-rc.1", "sha-03fdb61"):
        overrides, _secrets = generate_values.build_values({**_KIT, "DOCKER_TAG": "v0.6.1", "DOCKER_FL_TAG": tag})
        assert overrides["flClient"]["image"]["pin"] == tag, tag
    for tag in ("dev", "stag", "prod", "latest", ""):
        overrides, _secrets = generate_values.build_values({**_KIT, "DOCKER_TAG": "stag", "DOCKER_FL_TAG": tag})
        assert "image" not in overrides["flClient"], tag


def test_the_trust_data_version_maps_through():
    overrides, _ = generate_values.build_values({"TRUST_DATA_VERSION": "20260901"})

    assert overrides["trustData"]["version"] == "20260901"


def test_orthanc_users_come_from_the_kits_orthanc_login():
    """Compose builds the same map from the same two keys (trust/deploy/compose/compose_trust.*.yml)."""
    _, secrets = generate_values.build_values({"ORTHANC_USERNAME": "admin", "ORTHANC_PASSWORD": 'p"w'})

    assert json.loads(secrets["orthanc-registered-users"]) == {"admin": 'p"w'}


def test_an_explicit_orthanc_user_map_wins():
    login = {"ORTHANC_USERNAME": "admin", "ORTHANC_PASSWORD": "pw"}  # pragma: allowlist secret
    _, secrets = generate_values.build_values({**login, "ORTHANC_REGISTERED_USERS": '{"a": "b"}'})

    assert secrets["orthanc-registered-users"] == '{"a": "b"}'


def test_no_orthanc_users_without_both_halves_of_the_login():
    _, secrets = generate_values.build_values({"ORTHANC_USERNAME": "admin"})

    assert "orthanc-registered-users" not in secrets


def test_the_xnat_admin_password_reaches_its_key():
    """xnat-web seeds a new database's admin with it and xnat-init signs in with it (FLIP#1569)."""
    _, secrets = generate_values.build_values({"XNAT_ADMIN_PASSWORD": "own"})  # pragma: allowlist secret

    assert secrets["xnat-admin-password"] == "own"  # pragma: allowlist secret
    assert not [key for key in secrets if "initial" in key]


def test_kit_host_path_is_under_the_data_root_whatever_fl_kit_dir_says():
    """A kit with FLIP_DATA_ROOT (FLIP#2113) renders fl-kit/ under it, where KIT_DEST stages and the deploys mount."""
    kit = {k: v for k, v in _KIT.items() if k != "FL_KIT_DIR"}
    assert kit_host_path({**kit, "FLIP_DATA_ROOT": "/data/flip/ABC-prod/"}) == "/data/flip/ABC-prod/fl-kit"
    assert kit_host_path({**_KIT, "FLIP_DATA_ROOT": "/data/flip/ABC-prod"}) == "/data/flip/ABC-prod/fl-kit"


def test_an_existing_world_readable_secrets_file_is_left_0600(tmp_path, monkeypatch):
    """os.open's mode reaches only a file it creates, and the secrets file is usually there already."""
    kit = tmp_path / ".env.SITE.prod"
    kit.write_text("TRUST_API_KEY=live-api\nAES_KEY_BASE64=live-aes\n")  # pragma: allowlist secret
    secrets = tmp_path / "values-secrets.yaml"
    secrets.write_text("secrets:\n  data: {}\n")
    secrets.chmod(0o644)
    monkeypatch.setattr(sys, "argv", ["generate_values.py", "--env-file", str(kit), "--output-dir", str(tmp_path)])

    generate_values.main()

    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    assert "trust-api-key: live-api" in secrets.read_text()
