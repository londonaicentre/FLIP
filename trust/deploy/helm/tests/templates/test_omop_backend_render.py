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

"""A trust whose OMOP is in Snowflake, rendered (dataAccessApi.omop.backend, FLIP#2355).

data-access-api gets the account settings and the private key as a mounted file, trust-api is told
which probe to use, and the release holds no omop-db, vocabulary load or OMOP seed. The default
render is the PostgreSQL one it always was. Skipped without helm.
"""

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

CHART_DIR = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sync_k8s_kit", CHART_DIR / "sync_k8s_kit.py")
sync_k8s_kit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync_k8s_kit)
SNOWFLAKE = (
    "dataAccessApi.omop.backend=snowflake",
    "dataAccessApi.omop.snowflake.account=ORG-ACCT.privatelink",
    "dataAccessApi.omop.snowflake.warehouse=FLIP_WH",
    "dataAccessApi.omop.snowflake.database=FLIP_DB",
    "dataAccessApi.omop.snowflake.role=FLIP_OMOP_READER",
    "dataAccessApi.omop.snowflake.user=FLIP_DATA_ACCESS_USER",
)

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _helm(*sets: str) -> subprocess.CompletedProcess:
    args = ["helm", "template", "trust-release", str(CHART_DIR), "--set", "flClient.kitHostPath=/opt/flip/fl-kit"]
    for item in sets:
        args += ["--set", item]
    return subprocess.run(args, capture_output=True, text=True, timeout=120)


def _docs(*sets: str) -> list[dict]:
    result = _helm(*sets)
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _component(docs: list[dict], component: str) -> list[dict]:
    return [d for d in docs if d["metadata"].get("labels", {}).get("app.kubernetes.io/component") == component]


def _data_access(docs: list[dict]) -> tuple[dict, dict]:
    """data-access-api's pod spec and its container's environment by name."""
    (deployment,) = [d for d in _component(docs, "data-access-api") if d["kind"] == "Deployment"]
    pod = deployment["spec"]["template"]["spec"]
    return pod, {entry["name"]: entry for entry in pod["containers"][0]["env"]}


def _trust_api_config(docs: list[dict]) -> dict:
    (config,) = [d for d in _component(docs, "trust-api") if d["kind"] == "ConfigMap"]
    return config["data"]


def test_the_default_release_reads_its_own_omop_db():
    docs = _docs()
    pod, env = _data_access(docs)
    assert {d["kind"] for d in _component(docs, "omop-db")} >= {"StatefulSet", "Service"}
    assert "POSTGRES_PASSWORD" in env
    assert not [name for name in env if name.startswith("SNOWFLAKE_") or name == "OMOP_BACKEND"]
    assert "snowflake-credential" not in [v["name"] for v in pod.get("volumes", [])]
    assert _trust_api_config(docs)["OMOP_BACKEND"] == "postgres"


def test_a_snowflake_trust_gets_its_account_and_no_postgres_settings():
    docs = _docs(*SNOWFLAKE)
    _, env = _data_access(docs)
    assert {name: env[name]["value"] for name in env if "value" in env[name] and "SNOWFLAKE" in name} == {
        "SNOWFLAKE_ACCOUNT": "ORG-ACCT.privatelink",
        "SNOWFLAKE_WAREHOUSE": "FLIP_WH",
        "SNOWFLAKE_DATABASE": "FLIP_DB",
        "SNOWFLAKE_SCHEMA": "OMOP",
        "SNOWFLAKE_ROLE": "FLIP_OMOP_READER",
        "SNOWFLAKE_USER": "FLIP_DATA_ACCESS_USER",
        "SNOWFLAKE_PRIVATE_KEY_FILE": "/run/secrets/snowflake/private-key",
    }
    assert env["OMOP_BACKEND"]["value"] == "snowflake"
    assert "POSTGRES_PASSWORD" not in env
    (config,) = [d for d in _component(docs, "data-access-api") if d["kind"] == "ConfigMap"]
    assert not [key for key in config["data"] if "POSTGRES" in key or key.startswith("OMOP_DB")]


def test_a_snowflake_trust_can_name_its_omop_schema():
    _, env = _data_access(_docs(*SNOWFLAKE, "dataAccessApi.omop.snowflake.schema=CDM"))
    assert env["SNOWFLAKE_SCHEMA"]["value"] == "CDM"


def _data_access_config(docs: list[dict]) -> dict:
    (config,) = [d for d in _component(docs, "data-access-api") if d["kind"] == "ConfigMap"]
    return config["data"]


def test_the_local_omop_db_is_dialled_on_the_default_port_and_schema():
    config = _data_access_config(_docs())
    assert config["POSTGRES_HOST"] == "omop-db"
    assert "POSTGRES_PORT" not in config
    assert "POSTGRES_SCHEMA" not in config


def test_an_external_postgres_omop_is_dialled_on_its_own_port_and_schema():
    """The omop-db ExternalName Service is a DNS alias: it maps no port, so the port must travel."""
    config = _data_access_config(
        _docs(
            "omopDb.enabled=false",
            "omopDb.external.host=omop.site.internal",
            "omopDb.external.port=6543",
            "omopDb.external.schema=cdm",
        )
    )
    assert (config["POSTGRES_HOST"], config["POSTGRES_PORT"], config["POSTGRES_SCHEMA"]) == (
        "omop.site.internal",
        "6543",
        "cdm",
    )


def test_the_private_key_is_a_read_only_file_from_its_own_secret():
    pod, env = _data_access(_docs(*SNOWFLAKE))
    (volume,) = [v for v in pod["volumes"] if v["name"] == "snowflake-credential"]
    assert volume["secret"] == {
        "secretName": "trust-release-flip-trust-snowflake-key",  # pragma: allowlist secret
        "items": [{"key": "private-key", "path": "private-key"}],
    }
    (mount,) = [m for m in pod["containers"][0]["volumeMounts"] if m["name"] == "snowflake-credential"]
    assert mount == {"name": "snowflake-credential", "mountPath": "/run/secrets/snowflake", "readOnly": True}
    assert "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE" not in env


def test_an_access_token_is_mounted_in_place_of_the_key():
    pod, env = _data_access(_docs(*SNOWFLAKE, "dataAccessApi.omop.snowflake.auth=pat"))
    (volume,) = [v for v in pod["volumes"] if v["name"] == "snowflake-credential"]
    assert volume["secret"] == {
        "secretName": "trust-release-flip-trust-snowflake-pat",  # pragma: allowlist secret
        "items": [{"key": "token", "path": "token"}],
    }
    # A subPath mount would never see a renewed token.
    (mount,) = [m for m in pod["containers"][0]["volumeMounts"] if m["name"] == "snowflake-credential"]
    assert mount == {"name": "snowflake-credential", "mountPath": "/run/secrets/snowflake", "readOnly": True}
    assert env["SNOWFLAKE_PAT_FILE"]["value"] == "/run/secrets/snowflake/token"
    assert "SNOWFLAKE_PRIVATE_KEY_FILE" not in env


def test_a_site_can_name_its_own_token_secret():
    sets = ("dataAccessApi.omop.snowflake.auth=pat", "dataAccessApi.omop.snowflake.patSecretName=site-pat")
    pod, _ = _data_access(_docs(*SNOWFLAKE, *sets))
    (volume,) = [v for v in pod["volumes"] if v["name"] == "snowflake-credential"]
    assert volume["secret"]["secretName"] == "site-pat"  # pragma: allowlist secret


def test_an_unknown_sign_in_is_refused():
    result = _helm(*SNOWFLAKE, "dataAccessApi.omop.snowflake.auth=password")
    assert result.returncode != 0
    assert "snowflake/auth" in result.stderr


def test_a_changed_data_access_config_rolls_the_pod():
    """data-access-api reads its ConfigMap at start, so a changed value must change the pod template."""

    def checksum(*sets: str) -> str:
        (deployment,) = [d for d in _component(_docs(*sets), "data-access-api") if d["kind"] == "Deployment"]
        return deployment["spec"]["template"]["metadata"]["annotations"]["checksum/config"]

    external = ("omopDb.enabled=false", "omopDb.external.host=omop.example.org")
    base = checksum(*external)
    assert checksum(*external) == base, "the same values roll nothing"
    assert checksum(*external, "omopDb.external.schema=cdm") != base, "a new schema rolls it"
    assert checksum(*external, "omopDb.external.port=6543") != base, "a new port rolls it"


def test_a_site_can_name_its_own_key_secret():
    pod, env = _data_access(_docs(*SNOWFLAKE, "dataAccessApi.omop.snowflake.keySecretName=site-key"))
    (volume,) = [v for v in pod["volumes"] if v["name"] == "snowflake-credential"]
    assert volume["secret"]["secretName"] == "site-key"  # pragma: allowlist secret


def test_trust_api_asks_data_access_api_whether_a_snowflake_omop_is_up():
    assert _trust_api_config(_docs(*SNOWFLAKE))["OMOP_BACKEND"] == "snowflake"


@pytest.mark.parametrize("omop_db", ["true", "false"])
def test_a_snowflake_trust_runs_no_omop_db_whatever_omopdb_enabled_says(omop_db):
    """No StatefulSet, and no ExternalName Service either: with no host to name, the API server refuses one."""
    docs = _docs(*SNOWFLAKE, f"omopDb.enabled={omop_db}", "omopDb.vocabLoad.hostPath=/opt/flip/omop-vocab")
    assert _component(docs, "omop-db") == []
    assert not [d for d in docs if d["metadata"]["name"] == "omop-db"]
    assert not [d for d in docs if d["metadata"]["name"].endswith("-omop-vocab-load")]


def test_a_snowflake_trust_seeds_orthanc_only():
    docs = _docs(*SNOWFLAKE, "trustData.seed.orthanc=true")
    (job,) = [d for d in docs if d["kind"] == "Job" and d["metadata"]["name"].endswith("-trust-seed")]
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert (env["SEED_OMOP"], env["SEED_ORTHANC"]) == ("false", "true")
    assert not [d for d in _docs(*SNOWFLAKE) if d["metadata"]["name"].endswith("-trust-seed")]


def test_the_default_seed_job_still_seeds_omop():
    (job,) = [d for d in _docs() if d["kind"] == "Job" and d["metadata"]["name"].endswith("-trust-seed")]
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["SEED_OMOP"] == "true"


@pytest.mark.parametrize("missing", ["account", "warehouse", "database", "role", "user"])
def test_a_snowflake_trust_without_a_setting_is_refused(missing):
    sets = [item for item in SNOWFLAKE if not item.startswith(f"dataAccessApi.omop.snowflake.{missing}=")]
    result = _helm(*sets)
    assert result.returncode != 0
    assert f"dataAccessApi.omop.snowflake.{missing} is required" in result.stderr


def test_an_unknown_backend_is_refused():
    result = _helm("dataAccessApi.omop.backend=oracle")
    assert result.returncode != 0
    assert "omop/backend" in result.stderr


def test_the_override_sync_kit_writes_for_a_snowflake_kit_renders(tmp_path):
    """The kit's lines, through sync-kit's override, are a release the chart accepts and that has no omop-db."""
    kit = {
        "TRUST_NAME": "Snowflake Trust",
        "FL_KIT_SLOT_NUMBER": "0",
        "CENTRAL_HUB_API_URL": "https://hub.example/api",
        "FL_BACKEND": "nvflare",
        "FL_KIT_DIR": "/opt/flip/fl-kit",
        "OMOP_BACKEND": "snowflake",
        "SNOWFLAKE_ACCOUNT": "ORG-ACCT.privatelink",
        "SNOWFLAKE_WAREHOUSE": "FLIP_WH",
        "SNOWFLAKE_DATABASE": "FLIP_DB",
        "SNOWFLAKE_ROLE": "FLIP_OMOP_READER",
        "SNOWFLAKE_USER": "FLIP_DATA_ACCESS_USER",
        "SNOWFLAKE_PRIVATE_KEY_FILE": "/etc/flip/snowflake_key.p8",
    }
    override = tmp_path / "k8s-trust-SF.yaml"
    override.write_text(sync_k8s_kit.render_override(kit, "SF", "eu-west-2"))
    result = subprocess.run(
        ["helm", "template", "trust-release", str(CHART_DIR), "-f", str(override)]
        + ["--set", "flClient.kitHostPath=/opt/flip/fl-kit"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]
    assert _component(docs, "omop-db") == []
    assert _data_access(docs)[1]["SNOWFLAKE_ACCOUNT"]["value"] == "ORG-ACCT.privatelink"


EXTERNAL = ("omopDb.enabled=false", "omopDb.external.host=omop.site.internal", "global.image.tag=sha-abcdef1")
PREPARE = (*EXTERNAL, "omopDb.external.prepare=true")


def _egress_to_the_database(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"].endswith("-external-omop-egress")]


def test_an_external_postgres_is_verified_probed_and_reachable_from_data_access_api_alone():
    """FLIP#2604: an encrypted, checked connection; a probe that signs in; no route for the training pods."""
    docs = _docs(*EXTERNAL)
    assert _data_access_config(docs)["POSTGRES_SSLMODE"] == "verify-full"
    assert _trust_api_config(docs)["OMOP_BACKEND"] == "postgres-external"
    assert not [d for d in _component(docs, "omop-db") if d["kind"] == "StatefulSet"]
    (policy,) = _egress_to_the_database(docs)
    (component,) = policy["spec"]["podSelector"]["matchExpressions"]
    assert component["values"] == ["data-access-api", "omop-prepare"]
    assert policy["spec"]["egress"][0]["ports"] == [{"port": 5432, "protocol": "TCP"}]
    assert not _egress_to_the_database(_docs()), "a trust with its own omop-db needs no such rule"
    assert "POSTGRES_SSLMODE" not in _data_access_config(_docs())


def test_an_sslmode_libpq_does_not_know_is_refused():
    result = _helm(*EXTERNAL, "omopDb.external.sslmode=on")
    assert result.returncode != 0
    assert "sslmode" in result.stderr


def test_the_prepare_job_is_rendered_only_when_asked_for():
    assert not _component(_docs(*EXTERNAL), "omop-prepare")
    (job,) = _component(_docs(*PREPARE), "omop-prepare")
    pod = job["spec"]["template"]["spec"]
    (prepare,) = pod["initContainers"]
    (seed,) = pod["containers"]
    assert prepare["command"] == ["/flip/omop/prepare_database.sh"]
    environment = {entry["name"]: entry["value"] for entry in seed["env"]}
    assert environment["OMOP_DB_HOST"] == "omop.site.internal"
    assert environment["PGSSLMODE"] == "verify-full"
    assert environment["PGSSLROOTCERT"] == "/work/ca-bundle.pem"
    assert (environment["SEED_OMOP"], environment["SEED_ORTHANC"]) == ("true", "false")
    # The admin's login comes from the Secret make prepare-omop writes and deletes, never from the release's own.
    for container in (prepare, seed):
        assert container["envFrom"] == [{"secretRef": {"name": "trust-release-flip-trust-omop-prepare"}}]
        assert "OMOP_POSTGRES_PASSWORD" not in {entry["name"] for entry in container["env"]}


def test_a_trust_with_its_own_data_gets_the_schema_and_no_sample_rows():
    (job,) = _component(_docs(*PREPARE, "trustData.seed.enabled=false"), "omop-prepare")
    pod = job["spec"]["template"]["spec"]
    assert "initContainers" not in pod
    assert [container["name"] for container in pod["containers"]] == ["prepare"]


def test_preparing_a_trust_that_runs_its_own_omop_db_is_refused():
    result = _helm("omopDb.external.prepare=true")
    assert result.returncode != 0
    assert "omopDb.external.prepare needs omopDb.enabled=false" in result.stderr
