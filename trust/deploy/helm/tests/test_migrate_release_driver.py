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
"""Tests for the Secret-to-ConfigMap release migration (FLIP#1997).

A fake cluster holds the release records and answers the kubectl and helm calls the script makes, so
the order of writes, the refusals and the cleaning can be checked without a cluster. The kind
rehearsal (`trust/deploy/e2e/upgrade-agent/run.sh migrate`) runs the same script against a real one.
"""

from __future__ import annotations

import base64
import copy
import gzip
import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_release_driver.py"
_spec = importlib.util.spec_from_file_location("migrate_release_driver", SCRIPT)
assert _spec is not None
assert _spec.loader is not None
subject = importlib.util.module_from_spec(_spec)
sys.modules["migrate_release_driver"] = subject  # dataclasses resolves annotations through sys.modules
_spec.loader.exec_module(subject)

REL, NS = "trust-release", "flip-trust"
SECRET_NAME = f"{REL}-flip-trust-secrets"
PASSWORD = "s3cret-omop-password"  # pragma: allowlist secret (a test fixture)

CHART_SECRET = f"""# Source: flip-trust/templates/secrets.yaml
apiVersion: v1
kind: Secret
metadata:
  name: {SECRET_NAME}
data:
  omop-postgres-password: {base64.b64encode(PASSWORD.encode()).decode()}
"""
SERVICE = """# Source: flip-trust/templates/trust-api.yaml
apiVersion: v1
kind: Service
metadata:
  name: trust-api
"""
STATEFULSET = """# Source: flip-trust/templates/omop-db.yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: omop-db
"""


def _release(version: int, status: str = "superseded", create: bool = True, reused: bool = False) -> dict:
    secrets = {"create": True, "data": {"omop-postgres-password": PASSWORD}} if create else {"create": False}
    # `helm upgrade --reuse-values` folds the previous values into the stored chart's defaults.
    chart_values = {"secrets": copy.deepcopy(secrets) if reused else {"create": False, "data": {}}}
    manifest = "---\n" + SERVICE + "---\n" + (CHART_SECRET + "---\n" if create else "") + STATEFULSET
    return {
        "name": REL,
        "version": version,
        "namespace": NS,
        "info": {"status": status, "description": f"Upgrade {version}"},
        "chart": {
            "metadata": {"name": "flip-trust", "version": "0.15.0", "appVersion": "v0.15.0"},
            "values": chart_values,
        },
        "config": {"secrets": secrets, "global": {"image": {"tag": "v0.15.0"}}},
        "manifest": manifest,
    }


def _file(name: str, text: str) -> dict:
    """One entry of Helm's `chart.files` / `chart.templates`: the file's bytes, base64."""
    return {"name": name, "data": base64.b64encode(text.encode()).decode()}


def _values_secrets_file(values: dict[str, str]) -> dict:
    """`sync-kit`'s rendered credentials file, as a chart dir carries it before `.helmignore` excluded it."""
    return _file("values-secrets.yaml", "".join(f"{k}: {v}\n" for k, v in values.items()))


def _encode(release: dict) -> str:
    return base64.b64encode(gzip.compress(json.dumps(release).encode())).decode()


def _labels(release: dict) -> dict:
    return {"name": REL, "owner": "helm", "status": release["info"]["status"], "version": str(release["version"])}


class FakeCluster:
    """The release records of one namespace, and the kubectl/helm calls the script makes on them."""

    def __init__(self, releases: list[dict]):
        self.secrets: dict[str, dict] = {}
        self.configmaps: dict[str, dict] = {}
        self.annotations: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.fail_on: str | None = None
        self.fail_after_creates: int | None = None
        self.created = 0
        # The live trust Secret the pods read, as the API returns it.
        self.trust_secret = {"omop-postgres-password": PASSWORD, "xnat-admin-user": "admin"}
        for r in releases:
            name = f"{subject.PREFIX}{REL}.v{r['version']}"
            self.secrets[name] = {
                "metadata": {"name": name, "namespace": NS, "labels": _labels(r)},
                "data": {"release": base64.b64encode(_encode(r).encode()).decode()},
            }

    def decoded(self, store: dict) -> dict[int, dict]:
        out = {}
        for name, item in store.items():
            text = item["data"]["release"]
            if store is self.secrets:
                text = base64.b64decode(text).decode()
            out[subject.revision_of(name)] = subject.decode_record(text)
        return out

    def run(self, argv: list[str], stdin: str | None = None) -> str:
        self.calls.append(argv)
        if self.fail_on and self.fail_on in " ".join(argv):
            raise subject.Refused(f"`{' '.join(argv)}` failed: injected")
        if argv[0] == "env":
            driver = argv[1].split("=", 1)[1]
            store = self.secrets if driver == "secret" else self.configmaps
            return json.dumps(
                [
                    {
                        "revision": rev,
                        "status": r["info"]["status"],
                        "chart": "flip-trust-0.15.0",
                        "app_version": "v0.15.0",
                        "description": r["info"]["description"],
                    }
                    for rev, r in sorted(self.decoded(store).items())
                ]
            )
        assert argv[:3] == ["kubectl", "-n", NS], argv
        verb, rest = argv[3], argv[4:]
        if verb == "get" and rest[0] == "secret":
            assert rest[1] == SECRET_NAME, rest
            data = {k: base64.b64encode(v.encode()).decode() for k, v in self.trust_secret.items()}
            return json.dumps({"metadata": {"name": SECRET_NAME}, "data": data})
        if verb == "get":
            store = self.secrets if rest[0] == "secrets" else self.configmaps
            return json.dumps({"items": list(store.values())})
        if verb == "create":
            if self.fail_after_creates is not None and self.created >= self.fail_after_creates:
                raise subject.Refused("`kubectl create` failed: injected")
            obj = json.loads(stdin or "")
            assert obj["kind"] == "ConfigMap"
            assert obj["metadata"]["name"] not in self.configmaps, "create must not overwrite"
            self.configmaps[obj["metadata"]["name"]] = obj
            self.created += 1
            return ""
        if verb == "annotate":
            self.annotations[rest[1]] = rest[2]
            return ""
        if verb == "delete":
            del self.secrets[rest[1]]
            return ""
        raise AssertionError(f"unexpected call {argv}")


def _cluster(fake: FakeCluster) -> object:
    return subject.Cluster(["kubectl"], ["helm"], NS, fake.run)


def _migrate(fake: FakeCluster, apply: bool = True) -> tuple[int, list[str]]:
    lines: list[str] = []
    return subject.migrate(_cluster(fake), REL, apply, say=lines.append), lines


class TestCleaning(unittest.TestCase):
    def test_the_values_lose_the_secret_data_and_point_at_the_live_secret(self):
        cleaned = subject.clean_release(_release(1), SECRET_NAME)
        assert cleaned["config"]["secrets"] == {"create": False, "existingName": SECRET_NAME}
        assert cleaned["config"]["global"] == {"image": {"tag": "v0.15.0"}}

    def test_the_manifest_loses_the_chart_secret_and_keeps_everything_else_byte_for_byte(self):
        cleaned = subject.clean_release(_release(1), SECRET_NAME)["manifest"]
        assert "kind: Secret" not in cleaned
        assert PASSWORD not in cleaned
        assert base64.b64encode(PASSWORD.encode()).decode() not in cleaned
        assert cleaned == "---\n" + SERVICE + "---\n" + STATEFULSET

    def test_a_secret_from_another_template_is_not_touched(self):
        other = "# Source: flip-trust/templates/fl-kit.yaml\napiVersion: v1\nkind: Secret\nmetadata:\n  name: kit\n"
        manifest = "---\n" + other + "---\n" + CHART_SECRET
        assert subject.clean_manifest(manifest) == "---\n" + other

    def test_the_original_revision_is_not_modified(self):
        original = _release(1)
        subject.clean_release(original, SECRET_NAME)
        assert original["config"]["secrets"]["data"] == {"omop-postgres-password": PASSWORD}

    def test_a_reuse_values_revision_loses_the_copy_in_the_chart_defaults_too(self):
        cleaned = subject.clean_release(_release(2, reused=True), SECRET_NAME)
        assert cleaned["chart"]["values"]["secrets"] == {"create": False, "data": {"omop-postgres-password": ""}}
        assert PASSWORD not in json.dumps(cleaned)

    def test_leaks_finds_a_trust_secret_value_anywhere_in_the_record(self):
        record = subject.clean_release(_release(1), SECRET_NAME)
        record["hooks"] = [{"manifest": f"env: [{{value: {base64.b64encode(PASSWORD.encode()).decode()}}}]"}]
        found = subject.leaks(record, [PASSWORD])
        assert len(found) == 1
        assert "1 value(s) of the trust Secret" in found[0]

    def test_a_packaged_file_is_decoded_before_it_is_searched(self):
        """`chart.files` holds base64 of the file, where a value's own base64 only lines up one time in three."""
        record = subject.clean_release(_release(1), SECRET_NAME)
        record["chart"]["files"] = [_values_secrets_file({"omop-postgres-password": PASSWORD})]
        # The failure this pins: the stored string is clean to a substring search for either form.
        stored = json.dumps(record)
        assert PASSWORD not in stored
        assert base64.b64encode(PASSWORD.encode()).decode() not in stored
        found = subject.leaks(record, [PASSWORD])
        assert "1 value(s) of the trust Secret" in found[0]
        assert "still carries values-secrets.yaml" in found[1]

    def test_the_cleaning_drops_the_credentials_file_from_the_packaged_chart(self):
        record = _release(1)
        record["chart"]["files"] = [
            _values_secrets_file({"aes-key": PASSWORD}),
            _file("config/validate.sh", "#!/bin/sh\n"),
        ]
        cleaned = subject.clean_release(record, SECRET_NAME)
        assert [f["name"] for f in cleaned["chart"]["files"]] == ["config/validate.sh"]
        assert subject.leaks(cleaned, [PASSWORD]) == []
        assert [f["name"] for f in record["chart"]["files"]] == ["values-secrets.yaml", "config/validate.sh"]

    def test_a_value_with_quotes_in_it_is_found_in_its_escaped_form(self):
        """`orthanc-registered-users` is a JSON map held as a string, so the record carries it escaped."""
        registered = json.dumps({"xnat": "pw-for-the-xnat-account"})  # pragma: allowlist secret (a test fixture)
        record = subject.clean_release(_release(1), SECRET_NAME)
        record["config"]["orthanc"] = {"registered-users": registered}
        assert registered not in json.dumps(record)
        assert subject.leaks(record, [registered]) == [
            "revision 1: 1 value(s) of the trust Secret are still in the record"
        ]

    def test_short_values_are_not_searched_for(self):
        """`admin` is in every record by chance (a default user name); it is not evidence of a leak."""
        record = subject.clean_release(_release(1), SECRET_NAME)
        record["config"]["xnat"] = {"user": "admin"}
        assert subject.leaks(record, ["admin"]) == []

    def test_leaks_names_what_a_record_would_still_hand_over(self):
        assert subject.leaks(subject.clean_release(_release(3), SECRET_NAME)) == []
        assert len(subject.leaks(_release(3))) == 2
        assert len(subject.leaks(_release(3), [PASSWORD])) == 3

    def test_the_encoding_round_trips_and_is_deterministic(self):
        r = _release(2)
        assert subject.decode_record(subject.encode_record(r)) == r
        assert subject.encode_record(r) == subject.encode_record(r)


class TestSecretName(unittest.TestCase):
    def test_a_chart_made_secret_is_named_after_the_release(self):
        assert subject.live_resource_name({1: _release(1)}, REL) == SECRET_NAME

    def test_an_existing_secret_named_in_the_values_wins(self):
        r = _release(1, create=False)
        r["config"]["secrets"]["existingName"] = "flip-trust-secrets"
        assert subject.live_resource_name({1: r}, REL) == "flip-trust-secrets"

    def test_the_rendered_secret_document_names_it(self):
        """A release is not always named `trust-release`: `_helpers.tpl` folds a name it already contains."""
        r = _release(1)
        r["manifest"] = r["manifest"].replace(f"name: {SECRET_NAME}", "name: flip-trust-gstt-secrets")
        assert subject.live_resource_name({1: r}, "flip-trust-gstt") == "flip-trust-gstt-secrets"

    def test_a_fullname_override_is_followed_when_nothing_was_rendered(self):
        r = _release(1, create=False)
        r["config"]["fullnameOverride"] = "site"
        assert subject.live_resource_name({1: r}, REL) == "site-secrets"

    def test_the_values_beat_the_rendered_document_when_they_name_an_existing_secret(self):
        r = _release(1)
        r["config"]["secrets"] = {"create": False, "existingName": "kit-secrets"}
        assert subject.live_resource_name({1: r}, REL) == "kit-secrets"


class TestMigrate(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCluster([_release(1), _release(2, status="deployed")])

    def test_the_default_is_a_plan_that_writes_nothing(self):
        rc, lines = _migrate(self.fake, apply=False)
        assert rc == 0
        assert self.fake.configmaps == {}
        assert len(self.fake.secrets) == 2
        assert self.fake.annotations == {}
        assert any("--apply" in line for line in lines)

    def test_apply_moves_every_revision_cleaned_and_removes_the_secrets(self):
        rc, _ = _migrate(self.fake)
        assert rc == 0
        assert self.fake.secrets == {}
        moved = self.fake.decoded(self.fake.configmaps)
        assert sorted(moved) == [1, 2]
        for record in moved.values():
            assert subject.leaks(record) == []
            assert PASSWORD not in json.dumps(record)
        assert moved[2]["info"]["status"] == "deployed"
        labels = self.fake.configmaps[f"{subject.PREFIX}{REL}.v2"]["metadata"]["labels"]
        assert labels == {"name": REL, "owner": "helm", "status": "deployed", "version": "2"}

    def test_the_secret_is_kept_before_anything_else_and_deleted_only_after_the_check(self):
        _migrate(self.fake)
        verbs = [c[3] if c[0] == "kubectl" else "history" for c in self.fake.calls]
        assert verbs.index("annotate") < verbs.index("create")
        assert self.fake.annotations[SECRET_NAME] == "helm.sh/resource-policy=keep"  # pragma: allowlist secret
        last_history = max(i for i, v in enumerate(verbs) if v == "history")
        assert min(i for i, v in enumerate(verbs) if v == "delete") > last_history

    def test_a_second_run_does_nothing(self):
        _migrate(self.fake)
        before = len(self.fake.calls)
        rc, lines = _migrate(self.fake)
        assert rc == 0
        assert "nothing to do" in lines[0]
        writes = [c for c in self.fake.calls[before:] if c[0] == "kubectl" and c[3] != "get"]
        assert writes == []

    def test_a_run_that_stopped_before_deleting_the_secrets_is_finished(self):
        self.fake.fail_on = "delete"
        with pytest.raises(subject.Refused):
            _migrate(self.fake)
        assert len(self.fake.configmaps) == 2
        assert len(self.fake.secrets) == 2
        self.fake.fail_on = None
        rc, lines = _migrate(self.fake)
        assert rc == 0
        assert self.fake.secrets == {}
        assert any("previous run stopped" in line for line in lines)

    def test_a_run_that_stopped_between_creating_the_configmaps_is_finished(self):
        """`kubectl create` failing on revision k of N leaves the ConfigMaps a subset of the Secrets."""
        self.fake.fail_after_creates = 1
        with pytest.raises(subject.Refused):
            _migrate(self.fake)
        assert sorted(self.fake.decoded(self.fake.configmaps)) == [1]
        assert len(self.fake.secrets) == 2
        self.fake.fail_after_creates = None
        rc, lines = _migrate(self.fake)
        assert rc == 0
        assert sorted(self.fake.decoded(self.fake.configmaps)) == [1, 2]
        assert self.fake.secrets == {}
        assert any("still to write" in line for line in lines)

    def test_a_run_that_stopped_partway_through_deleting_the_secrets_is_finished(self):
        """`kubectl delete` failing partway leaves the Secrets a subset of the ConfigMaps."""
        last = f"{subject.PREFIX}{REL}.v2"
        self.fake.fail_on = last
        with pytest.raises(subject.Refused):
            _migrate(self.fake)
        assert sorted(self.fake.decoded(self.fake.configmaps)) == [1, 2]
        assert list(self.fake.secrets) == [last]
        self.fake.fail_on = None
        rc, lines = _migrate(self.fake)
        assert rc == 0
        assert self.fake.secrets == {}
        assert any("have no Secret record" in line for line in lines)

    def test_configmaps_sharing_no_revision_with_the_secrets_are_refused(self):
        """A stopped run cannot leave that behind, so something else wrote them."""
        first = f"{subject.PREFIX}{REL}.v1"
        self.fake.configmaps[first] = {
            "metadata": {"name": first, "namespace": NS},
            "data": {"release": _encode(subject.clean_release(_release(1), SECRET_NAME))},
        }
        del self.fake.secrets[first]
        with pytest.raises(subject.Refused) as caught:
            _migrate(self.fake)
        assert "no revision is recorded in both stores" in str(caught.value)
        assert len(self.fake.secrets) == 1

    def test_a_reuse_values_history_migrates_clean(self):
        fake = FakeCluster([_release(1), _release(2, status="deployed", reused=True)])
        rc, _ = _migrate(fake)
        assert rc == 0
        assert fake.secrets == {}
        for record in fake.decoded(fake.configmaps).values():
            assert PASSWORD not in json.dumps(record)

    def test_a_secret_in_a_place_the_cleaning_does_not_know_stops_it_before_any_write(self):
        leaky = _release(2, status="deployed")
        leaky["manifest"] += f"---\n# Source: flip-trust/templates/job.yaml\nkind: Job\nenv: {PASSWORD}\n"
        fake = FakeCluster([_release(1), leaky])
        with pytest.raises(subject.Refused) as caught:
            _migrate(fake)
        assert "nothing was written" in str(caught.value)
        assert fake.configmaps == {}
        assert len(fake.secrets) == 2
        assert fake.annotations == {}

    def test_the_plan_reports_a_leak_too(self):
        leaky = _release(1, status="deployed")
        leaky["config"]["other"] = PASSWORD
        with pytest.raises(subject.Refused):
            _migrate(FakeCluster([leaky]), apply=False)

    def test_configmaps_written_by_something_else_are_refused(self):
        foreign = _release(2, status="deployed")
        foreign["config"]["global"]["image"]["tag"] = "v0.16.0"
        name = f"{subject.PREFIX}{REL}.v2"
        self.fake.configmaps[name] = {"metadata": {"name": name}, "data": {"release": _encode(foreign)}}
        with pytest.raises(subject.Refused) as caught:
            _migrate(self.fake)
        assert "not what this migration writes" in str(caught.value)
        assert len(self.fake.secrets) == 2

    def test_an_operation_in_flight_is_refused(self):
        fake = FakeCluster([_release(1), _release(2, status="pending-upgrade")])
        with pytest.raises(subject.Refused) as caught:
            _migrate(fake)
        assert "in flight" in str(caught.value)
        assert fake.configmaps == {}

    def test_no_release_is_refused(self):
        with pytest.raises(subject.Refused):
            _migrate(FakeCluster([]))

    def test_a_history_mismatch_leaves_the_secret_records_in_place(self):
        real_run = self.fake.run

        def lying_history(argv, stdin=None):
            out = real_run(argv, stdin)
            if argv[0] == "env" and argv[1] == "HELM_DRIVER=configmap":
                return json.dumps(json.loads(out)[:1])
            return out

        cluster = subject.Cluster(["kubectl"], ["helm"], NS, lying_history)
        with pytest.raises(subject.Refused) as caught:
            subject.migrate(cluster, REL, True, say=lambda _: None)
        assert "history differs" in str(caught.value)
        assert len(self.fake.secrets) == 2


class TestMain(unittest.TestCase):
    def test_a_refusal_exits_one_with_the_reason(self):
        err = io.StringIO()
        with redirect_stderr(err):
            rc = subject.main(["--release", REL, "--namespace", NS], run=FakeCluster([]).run)
        assert rc == 1
        assert "no release named" in err.getvalue()

    def test_the_kubectl_and_helm_commands_may_carry_a_context(self):
        fake = FakeCluster([_release(1, status="deployed")])
        seen = []

        def strip_context(argv, stdin=None):
            seen.append(argv)
            if argv[0] == "kubectl":
                assert argv[1:3] == ["--context", "gstt"]
                argv = ["kubectl", *argv[3:]]
            else:
                assert argv[2:4] == ["helm", "--kube-context"]
                argv = [argv[0], argv[1], "helm", *argv[5:]]
            return fake.run(argv, stdin)

        with redirect_stdout(io.StringIO()):
            rc = subject.main(
                [
                    "--release",
                    REL,
                    "--namespace",
                    NS,
                    "--kubectl",
                    "kubectl --context gstt",
                    "--helm",
                    "helm --kube-context gstt",
                    "--apply",
                ],
                run=strip_context,
            )
        assert rc == 0
        assert fake.secrets == {}
        assert seen


if __name__ == "__main__":
    unittest.main()
