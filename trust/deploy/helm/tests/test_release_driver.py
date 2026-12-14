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
"""Tests for the release-driver report (FLIP#1644).

The report exists so an operator can tell, before pointing an agent at a trust, whether the agent
will be able to see the release at all. The cases that matter are the three answers plus the
half-migrated one, which is the state a real migration can leave behind.
"""

from __future__ import annotations

import importlib.util
import io
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

DRIVER_PY = Path(__file__).resolve().parents[1] / "scripts" / "release_driver.py"
_spec = importlib.util.spec_from_file_location("release_driver", DRIVER_PY)
assert _spec is not None
assert _spec.loader is not None
subject = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(subject)


def _object(name: str) -> dict:
    return {"metadata": {"name": name}}


class TestReleaseNames(unittest.TestCase):
    def test_it_reads_the_release_and_the_highest_revision(self):
        objects = [
            _object("sh.helm.release.v1.flip-trust.v1"),
            _object("sh.helm.release.v1.flip-trust.v7"),
            _object("sh.helm.release.v1.flip-trust.v3"),
        ]
        assert subject.release_names(objects, "secrets") == {"flip-trust": 7}

    def test_it_keeps_releases_apart_when_the_name_contains_a_dot(self):
        objects = [_object("sh.helm.release.v1.flip-trust-rel.v2")]
        assert subject.release_names(objects, "configmaps") == {"flip-trust-rel": 2}

    def test_it_ignores_objects_that_are_not_release_records(self):
        objects = [_object("governance-configmap"), _object("sh.helm.release.v1.broken"), _object("")]
        assert subject.release_names(objects, "secrets") == {}


class TestDescribe(unittest.TestCase):
    def test_a_configmap_record_is_the_answer_the_agent_needs(self):
        driver, why = subject.describe("flip-trust", {}, {"flip-trust": 4})
        assert driver == subject.CONFIGMAP
        assert "can upgrade" in why

    def test_a_secret_record_names_the_migration(self):
        driver, why = subject.describe("flip-trust", {"flip-trust": 4}, {})
        assert driver == subject.SECRET
        assert "migration" in why
        assert "FAILED" in why

    def test_a_half_migrated_release_is_named_as_one(self):
        """Both stores means an interrupted migration: the wrong answer is to pick one silently."""
        driver, why = subject.describe("flip-trust", {"flip-trust": 9}, {"flip-trust": 10})
        assert driver == subject.CONFIGMAP
        assert "twice" in why
        assert "9" in why
        assert "10" in why

    def test_no_record_at_all_is_its_own_answer(self):
        driver, why = subject.describe("flip-trust", {"other": 1}, {})
        assert driver == subject.NONE
        assert "no release" in why


class TestDeployRefusal(unittest.TestCase):
    """A deploy must never use the driver that cannot see the live release: --install would duplicate it."""

    def test_a_first_install_is_safe_with_either_driver(self):
        for driver in (subject.SECRET, subject.CONFIGMAP):
            assert subject.deploy_refusal("flip-trust", driver, {}, {}) is None

    def test_each_driver_is_safe_on_its_own_records(self):
        assert subject.deploy_refusal("flip-trust", subject.SECRET, {"flip-trust": 3}, {}) is None
        assert subject.deploy_refusal("flip-trust", subject.CONFIGMAP, {}, {"flip-trust": 3}) is None

    def test_auto_upgrade_on_a_secret_recorded_release_is_refused(self):
        why = subject.deploy_refusal("flip-trust", subject.CONFIGMAP, {"flip-trust": 7}, {})
        assert why is not None
        assert "second release" in why
        assert "7" in why

    def test_a_plain_deploy_of_an_auto_upgrade_release_is_refused(self):
        why = subject.deploy_refusal("flip-trust", subject.SECRET, {}, {"flip-trust": 4})
        assert why is not None
        assert "AUTO_UPGRADE=1" in why

    def test_a_half_migrated_release_is_refused_either_way(self):
        for driver in (subject.SECRET, subject.CONFIGMAP):
            why = subject.deploy_refusal("flip-trust", driver, {"flip-trust": 9}, {"flip-trust": 10})
            assert why is not None
            assert "not finished" in why

    def test_other_releases_in_the_namespace_do_not_count(self):
        assert subject.deploy_refusal("flip-trust", subject.CONFIGMAP, {"other": 2}, {}) is None


class TestReport(unittest.TestCase):
    def _kubectl(self, secrets: list[dict], configmaps: list[dict], seen: list | None = None):
        def fake(cmd, **kwargs):
            if seen is not None:
                seen.append(cmd)
            items = secrets if "-l" in cmd and "secrets" in cmd else configmaps
            return subprocess.CompletedProcess(cmd, 0, "".join(f"{i['metadata']['name']}\n" for i in items), "")

        return fake

    def test_it_asks_kubectl_for_names_only(self):
        """A release Secret holds the whole release, passwords included: never fetch its data."""
        seen: list = []
        with mock.patch.object(subject.subprocess, "run", side_effect=self._kubectl([], [], seen)):
            subject.report("flip-trust", "flip-trust")
        assert len(seen) == 2
        for cmd in seen:
            assert cmd[cmd.index("-o") + 1] == "custom-columns=NAME:.metadata.name"
            assert "--no-headers" in cmd

    def test_it_reads_both_stores_through_kubectl(self):
        secrets = [_object("sh.helm.release.v1.flip-trust.v2")]
        configmaps = [_object("sh.helm.release.v1.flip-trust.v5")]
        with mock.patch.object(subject.subprocess, "run", side_effect=self._kubectl(secrets, configmaps)):
            driver, why = subject.report("flip-trust", "flip-trust")
        assert driver == subject.CONFIGMAP
        assert "twice" in why


class TestExitCodes(unittest.TestCase):
    """The exit code is what a CI check or an operator's script branches on."""

    def _run(self, driver: str) -> int:
        with redirect_stdout(io.StringIO()):
            return subject.main(["--release", "r"], run=lambda *a: (driver, "why"))

    def test_a_configmap_record_exits_zero(self):
        assert self._run(subject.CONFIGMAP) == 0

    def test_a_secret_record_exits_one(self):
        assert self._run(subject.SECRET) == 1

    def test_no_record_exits_one(self):
        assert self._run(subject.NONE) == 1

    def test_an_unreadable_cluster_exits_two(self):
        def boom(*a):
            raise subprocess.CalledProcessError(1, "kubectl")

        with redirect_stdout(io.StringIO()), mock.patch.object(subject.sys, "stderr", io.StringIO()):
            assert subject.main([], run=boom) == 2


class TestPrintDriver(unittest.TestCase):
    """What the Makefile exports as HELM_DRIVER for the targets that take no kit (FLIP#2475)."""

    def _printed(self, secrets: list[str] | None, configmaps: list[str] | None) -> tuple[int, str]:
        """What ``--print-driver`` exits with and prints; None is a store kubectl may not list."""

        def fake(cmd, **kwargs):
            names = secrets if "secrets" in cmd else configmaps
            if names is None:
                raise subprocess.CalledProcessError(1, cmd, stderr="Forbidden")
            return subprocess.CompletedProcess(cmd, 0, "".join(f"{n}\n" for n in names), "")

        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(subject.sys, "stderr", io.StringIO()),
            mock.patch.object(subject.subprocess, "run", side_effect=fake),
        ):
            code = subject.main(["--release", "trust-release", "--print-driver"])
        return code, out.getvalue().strip()

    def test_a_release_in_the_store_that_can_be_read_is_the_answer(self):
        record = "sh.helm.release.v1.trust-release.v3"
        assert self._printed(None, [record]) == (0, "configmap unreadable")
        assert self._printed([record], None) == (0, "secret unreadable")

    def test_a_release_not_found_beside_an_unreadable_store_is_not_called_absent(self):
        assert self._printed(None, []) == (2, "")
        assert self._printed([], None) == (2, "")

    def test_each_store_prints_its_own_driver(self):
        record = "sh.helm.release.v1.trust-release.v3"
        assert self._printed([record], []) == (0, "secret")
        assert self._printed([], [record]) == (0, "configmap")

    def test_no_release_prints_nothing(self):
        assert self._printed(["sh.helm.release.v1.another.v1"], []) == (0, "")

    def test_a_half_migrated_release_says_so_after_the_driver(self):
        record = "sh.helm.release.v1.trust-release.v3"
        assert self._printed([record], [record]) == (0, "configmap half-migrated")

    def test_an_unreadable_cluster_prints_nothing_and_exits_two(self):
        out = io.StringIO()
        with (
            redirect_stdout(out),
            mock.patch.object(subject.sys, "stderr", io.StringIO()),
            mock.patch.object(subject.subprocess, "run", side_effect=FileNotFoundError("kubectl")),
        ):
            assert subject.main(["--print-driver"]) == 2
        assert out.getvalue() == ""


class TestKubectlCommandLine(unittest.TestCase):
    """The Makefile passes "$(KUBECTL)", which carries `--context <ctx>` whenever KUBE_CONTEXT is set (FLIP#1997)."""

    def test_a_kubectl_with_a_context_is_split_into_arguments(self):
        done = subprocess.CompletedProcess([], 0, stdout="sh.helm.release.v1.trust-release.v2\n", stderr="")
        with mock.patch.object(subject.subprocess, "run", return_value=done) as run:
            names = subject._kubectl_names("kubectl --context gstt", ["get", "secrets"])
        assert run.call_args.args[0][:4] == ["kubectl", "--context", "gstt", "get"]
        assert names == [{"metadata": {"name": "sh.helm.release.v1.trust-release.v2"}}]

    def test_the_preflight_runs_with_a_context_through_make(self):
        """The real target, a stub kubectl on PATH: KUBE_CONTEXT must reach kubectl, not become its file name."""
        import os
        import shutil
        import tempfile

        if shutil.which("make") is None:
            self.skipTest("make is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "kubectl"
            log = Path(tmp) / "calls"
            stub.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
            stub.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
            chart = DRIVER_PY.parents[1]
            out = subprocess.run(
                [
                    "python3",
                    str(DRIVER_PY),
                    "--release",
                    "trust-release",
                    "--namespace",
                    "flip-trust",
                    "--kubectl",
                    "kubectl --context gstt",
                    "--deploy-driver",
                    "configmap",
                ],
                capture_output=True,
                text=True,
                env=env,
                cwd=chart,
                timeout=60,
            )
            assert out.returncode == 0, out.stderr
            calls = log.read_text().splitlines()
        assert calls
        assert all(c.startswith("--context gstt get ") for c in calls), calls
