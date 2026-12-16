#!/usr/bin/env python3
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
"""Tests for scripts/release/ — the deterministic release pipeline (FLIP#1608).

Only the parts that need no Docker, GPU, network or GitHub: env and kit generation, the provenance checks
against fake ``docker inspect`` output, the gate runner's bookkeeping, the *Release checks* rendering and the
version-bump rules.

Usage:
    python3 scripts/tests/test_release_scripts.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "release"))

import acknowledgements  # noqa: E402
import gates  # noqa: E402
import instance  # noqa: E402
import main_check  # noqa: E402
import preflight  # noqa: E402
import prepare  # noqa: E402
import record  # noqa: E402
import tutorials  # noqa: E402
import verify  # noqa: E402
from release_lib import ReleaseError, default_instance, documented_value, placeholders, read_env  # noqa: E402

HUB_EXAMPLE = (ROOT / ".env.development.example").read_text()
KIT_EXAMPLES = sorted((ROOT / "trust").glob(".env.*.development.example"))
# Kit ports that live inside the trust's own network: the same in every instance.
TRUST_CONTAINER_PORTS = {"PACS_QR_PORT"}
# Stand-ins for what instance._mint returns, recognisable in any output that leaks them.
MINTED = {
    "POSTGRES_PASSWORD": "pg-SECRET",  # pragma: allowlist secret
    "AES_KEY_BASE64": "aes-SECRET",  # pragma: allowlist secret
    "ADMIN_USER_PASSWORD": "admin-SECRET",  # pragma: allowlist secret
    "FL_API_KEY": "flk-SECRET",  # pragma: allowlist secret
    "KEYCLOAK_ADMIN_PASSWORD": "kc-admin-SECRET",  # pragma: allowlist secret
    "KEYCLOAK_ADMIN_CLIENT_SECRET": "kc-client-SECRET",  # pragma: allowlist secret
}


def refused(fn, *args) -> ReleaseError:
    """Call ``fn`` and return the ReleaseError it raises (fail if it does not)."""
    try:
        fn(*args)
    except ReleaseError as e:
        return e
    raise AssertionError("ReleaseError not raised")


def numeric_ports(text: str) -> set[str]:
    return {m[1] for m in re.finditer(r"^(?:# ?)?([A-Z0-9_]+_PORT)=(\d+)", text, re.M)}


class Instance(unittest.TestCase):
    def test_default_instance_name(self):
        assert default_instance("v0.13.0") == "rel0130"
        refused(default_instance, "v0.13.0-rc.1")

    def test_every_hub_host_port_is_moved(self):
        # A port added to the example without being listed would leave the instance on the default stack's.
        assert numeric_ports(HUB_EXAMPLE) <= set(instance.HUB_HOST_PORTS), numeric_ports(HUB_EXAMPLE)
        text = instance.hub_env(HUB_EXAMPLE, "rel0130", 10000, MINTED)
        for key in instance.HUB_HOST_PORTS:
            assert read_env_text(text)[key] == str(int(documented_value(HUB_EXAMPLE, key)) + 10000), key

    def test_hub_env_targets_the_instance(self):
        env = read_env_text(instance.hub_env(HUB_EXAMPLE, "rel0130", 10000, MINTED))
        assert env["FLIP_INSTANCE"] == "rel0130"
        assert env["CENTRAL_HUB_API_URL"] == env["FLIP_E2E_BASE_URL"] == "http://localhost:18080/api"
        assert env["KEYCLOAK_PUBLIC_URL"] == "http://localhost:18180"
        assert env["DOCKER_TAG"] == env["DOCKER_FL_TAG"] == "rel0130"
        assert env["DOCKER_FL_REGISTRY"] == ""
        assert not placeholders(instance.hub_env(HUB_EXAMPLE, "rel0130", 10000, MINTED))

    def test_minted_secrets_are_real(self):
        env = read_env_text(instance.hub_env(HUB_EXAMPLE, "x", 10000))
        import base64

        assert len(base64.b64decode(env["AES_KEY_BASE64"])) == 32
        assert len(env["FL_API_KEY"]) >= 32
        # Compose refuses to run without them, and the unit gate runs before `make up` mints them.
        assert len(env["KEYCLOAK_ADMIN_PASSWORD"]) >= 32
        assert len(env["KEYCLOAK_ADMIN_CLIENT_SECRET"]) >= 32

    def test_unknown_placeholder_is_refused(self):
        refused(instance.hub_env, HUB_EXAMPLE + "\nNEW_SECRET=<fill-me>\n", "x", 10000, MINTED)

    def test_port_out_of_range_is_refused(self):
        refused(instance.hub_env, HUB_EXAMPLE, "x", 60000, MINTED)

    def test_trust_kits_move_host_ports_only(self):
        assert KIT_EXAMPLES
        for example in KIT_EXAMPLES:
            text = example.read_text()
            assert numeric_ports(text) <= set(instance.TRUST_HOST_PORTS) | TRUST_CONTAINER_PORTS, example
            kit = read_env_text(instance.trust_kit(text, "rel0130", 10000))
            for key in instance.TRUST_HOST_PORTS:
                assert kit[key] == str(int(documented_value(text, key)) + 10000), (example, key)
            for key in TRUST_CONTAINER_PORTS:
                assert kit[key] == documented_value(text, key), (example, key)
            assert kit["OMOP_DB_TAG"] == "rel0130"
            assert kit["NUM_AVAILABLE_GPUS"] == "0"
            assert read_env_text(instance.trust_kit(text, "rel0130", 10000, gpus=1))["NUM_AVAILABLE_GPUS"] == "1"

    def test_host_gpus_counts_nvidia_smi_lines(self):
        listing = "GPU 0: NVIDIA GeForce RTX 5090 (UUID: GPU-x)\nGPU 1: NVIDIA A100 (UUID: GPU-y)\n"
        done = subprocess.CompletedProcess([], 0, stdout=listing)
        with mock.patch.object(instance.subprocess, "run", return_value=done):
            assert instance.host_gpus() == 2
        with mock.patch.object(instance.subprocess, "run", side_effect=FileNotFoundError):
            assert instance.host_gpus() == 0

    def test_write_files_refuses_to_overwrite_and_hides_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            shutil.copy(ROOT / ".env.development.example", repo)
            (repo / "trust").mkdir()
            for example in KIT_EXAMPLES:
                shutil.copy(example, repo / "trust")
            out = io.StringIO()
            with mock.patch.object(instance, "_mint", return_value=MINTED), contextlib.redirect_stdout(out):
                written = instance.write_files("rel0130", 10000, False, repo)
            assert len(written) == 1 + len(KIT_EXAMPLES)
            assert all(p.stat().st_mode & 0o777 == 0o600 for p in written)
            assert not any(s in out.getvalue() for s in MINTED.values())
            refused(instance.write_files, "rel0130", 10000, False, repo)
            with contextlib.redirect_stdout(io.StringIO()):
                instance.write_files("rel0130", 10000, True, repo)

    def test_only_kits_another_stack_wrote_are_foreign(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "trust").mkdir()
            for example in KIT_EXAMPLES:
                shutil.copy(example, repo / "trust")
            kits = list(instance.kit_examples(repo))
            assert instance.foreign_kits("rel0130", repo) == []  # nothing written yet
            kits[0].write_text(instance.trust_kit(KIT_EXAMPLES[0].read_text(), "rel0130", 10000))
            assert instance.foreign_kits("rel0130", repo) == []  # a re-run finds its own kit
            assert instance.foreign_kits("rel0140", repo) == [kits[0]]  # another release's instance
            kits[-1].write_text(KIT_EXAMPLES[-1].read_text())  # a developer's kit: OMOP_DB_TAG unset
            assert kits[-1] in instance.foreign_kits("rel0130", repo)

    def test_gates_refuse_a_checkout_with_a_developers_kits(self):
        err = io.StringIO()
        with (
            mock.patch.object(gates, "assert_clean"),
            mock.patch.object(gates, "assert_at_pr_head", return_value="a" * 40),
            mock.patch.object(gates.instance_mod, "foreign_kits", return_value=[ROOT / "trust/.env.GSTT.development"]),
            mock.patch.object(gates, "run") as run,
            contextlib.redirect_stderr(err),
        ):
            assert gates.main(["--tag", "v0.13.0"]) == 1
        run.assert_not_called()
        assert "trust/.env.GSTT.development" in err.getvalue()
        assert ".env.rel0130.development" in err.getvalue()
        assert "dedicated release worktree" in err.getvalue()


def read_env_text(text: str) -> dict[str, str]:
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
        f.write(text)
    try:
        return read_env(Path(f.name))
    finally:
        Path(f.name).unlink()


def container(name: str, image: str, workdir: str | None, service: str = "", running: bool = True) -> dict:
    labels = {"com.docker.compose.service": service} if service else {}
    if workdir is not None:
        labels["com.docker.compose.project.working_dir"] = workdir
    return {"Name": f"/{name}", "Config": {"Image": image, "Labels": labels}, "State": {"Running": running}}


class RunStep(unittest.TestCase):
    """A build or download step gets one retry for a transient failure; any other step fails at once."""

    def flaky(self, tmp: Path, target: str, failures: int) -> list[str]:
        script = (
            "import pathlib, sys; c = pathlib.Path(sys.argv[1]); n = int(c.read_text() or 0) + 1; c.write_text(str(n));"
            f" sys.exit(1 if n <= {failures} else 0)"
        )
        counter = tmp / "count"
        counter.write_text("")
        return [sys.executable, "-c", script, str(counter), target]

    def run_step(self, step: list[str]) -> tuple[int, bool]:
        """How many times the step ran, and whether run_step raised."""
        raised = False
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                instance.run_step(step, self.tmp, {})
            except instance.subprocess.CalledProcessError:
                raised = True
        return int((self.tmp / "count").read_text()), raised

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_a_transient_build_failure_is_retried_once(self):
        assert self.run_step(self.flaky(self.tmp, "build-fl", failures=1)) == (2, False)

    def test_a_build_failing_twice_fails(self):
        assert self.run_step(self.flaky(self.tmp, "build-fl", failures=2)) == (2, True)

    def test_other_steps_are_not_retried(self):
        assert self.run_step(self.flaky(self.tmp, "up", failures=1)) == (1, True)

    def test_a_failure_keeps_its_exit_code(self):
        code = None
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                instance.run_step([sys.executable, "-c", "raise SystemExit(7)", "up"], self.tmp, {})
        except instance.subprocess.CalledProcessError as e:
            code = e.returncode
        assert code == 7


class Verify(unittest.TestCase):
    REPO = Path("/w/flip")

    def test_health_waits_for_a_hub_that_is_still_starting(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps({"status": "ok", "version": "0.13.0"}).encode()
        starting = ConnectionResetError("Remote end closed connection without response")
        with (
            mock.patch.object(verify.urllib.request, "urlopen", side_effect=[starting, starting, answer]) as get,
            mock.patch.object(verify.time, "sleep"),
        ):
            assert verify.check_health("18080", "v0.13.0") == []
        assert get.call_count == 3

    def test_health_reports_an_error_status_at_once(self):
        error = verify.urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)
        with mock.patch.object(verify.urllib.request, "urlopen", side_effect=error) as get:
            (problem,) = verify.check_health("18080", "v0.13.0")
        assert get.call_count == 1
        assert "answered 404 Not Found" in problem

    def test_health_gives_up_at_the_deadline(self):
        with (
            mock.patch.object(verify.urllib.request, "urlopen", side_effect=ConnectionRefusedError("refused")),
            mock.patch.object(verify.time, "sleep"),
        ):
            (problem,) = verify.check_health("18080", "v0.13.0", wait=0)
        assert "unreachable after 0 s" in problem

    def test_this_checkout_at_the_instance_tag_passes(self):
        found = [
            container("rel0130-deploy-flip-api-1", "ghcr.io/londonaicentre/flip-api:rel0130", "/w/flip/deploy"),
            container("rel0130-deploy-flip-ui-1", "rel0130-deploy-flip-ui", "/w/flip/deploy"),
            container("rel0130-deploy-flip-db-1", "postgres:17", "/w/flip/deploy"),
            container(
                "rel0130-trust1-grafana-1",
                "ghcr.io/londonaicentre/mirror/grafana/grafana:11.5.0@sha256:0a28",
                "/w/flip/trust",
            ),
            container("rel0130-trust1-fl-client-net-1-1", "flare-fl-client:rel0130", "/w/flip/trust"),
            container("rel0130-xnat1-xnat-web-1", "ghcr.io/londonaicentre/xnat-web:rel0130", "/w/flip/trust/xnat"),
        ]
        assert verify.check_containers(found, "rel0130", self.REPO) == []

    def test_pulled_or_foreign_containers_fail(self):
        found = [
            container("rel0130-trust1-omop-db-1", "ghcr.io/londonaicentre/omop-db:stag", "/w/flip/trust"),
            container("rel0130-deploy-fl-server-net-1-1", "flare-fl-server:dev", "/w/flip/deploy"),
            container("rel0130-deploy-flip-api-1", "ghcr.io/londonaicentre/flip-api:rel0130", "/w/other/deploy"),
            container("rel0130-stray", "busybox", None),
        ]
        problems = verify.check_containers(found, "rel0130", self.REPO)
        assert len(problems) == 4, problems
        assert verify.check_containers([], "rel0130", self.REPO)

    def test_xnat_must_be_running(self):
        web = container("rel0130-xnat1-xnat-web-1", "xnat-web:rel0130", "/w/flip/trust/xnat", "xnat-web")
        db = container("rel0130-xnat1-xnat-db-1", "postgres", "/w/flip/trust/xnat", "xnat-db", running=False)
        api = container("rel0130-trust1-trust-api-1", "trust-api:rel0130", "/w/flip/trust", "trust-api")
        assert verify.check_xnat([web, api]) == []
        assert verify.check_xnat([web, db]) == ["rel0130-xnat1-xnat-db-1: not running"]
        assert verify.check_xnat([api]) == ["no XNAT containers"]


class Gates(unittest.TestCase):
    def test_tutorial_metrics(self):
        lines = [
            (0.0, "🚀 Running FLARE tutorial xray_classification"),
            (60.0, "🚀 Running FLARE tutorial 3d_spleen_segmentation"),
            (100.0, "❌ tutorial 3d_spleen_segmentation failed"),
        ]
        m = gates.tutorial_metrics(lines)
        assert m["total"] == 2
        assert m["passed"] == 1
        assert m["tutorials"][0] == {"name": "xray_classification", "passed": True, "seconds": 60}
        assert m["tutorials"][1]["passed"] is False
        assert m["tutorials"][1]["seconds"] == 40
        flower = gates.tutorial_metrics(
            [(0.0, "🚀 Running Flower tutorial fl-tutorials/flower/image_classification/xray_classification")]
        )
        assert flower["tutorials"][0]["name"] == "xray_classification"

    def test_tutorial_metrics_count_an_access_controlled_skip_as_skipped(self):
        lines = [
            (0.0, "🚀 Running Flower tutorial fl-tutorials/flower/tabular_causal_discovery/biomarker_causal_discovery"),
            (1.0, "⏭️ tutorial biomarker_causal_discovery skipped: access-controlled dataset absent (/x.csv)"),
            (2.0, "🚀 Running Flower tutorial fl-tutorials/flower/tabular_classification/ehr_risk_prediction"),
        ]
        m = gates.tutorial_metrics(lines + [(30.0, "done")])
        assert (m["total"], m["passed"], m["skipped"]) == (2, 1, 1)
        skipped = {"name": "biomarker_causal_discovery", "passed": False, "skipped": True, "seconds": 2}
        assert m["tutorials"][0] == skipped
        assert m["tutorials"][1]["passed"] is True

    def test_tutorial_metrics_count_dp_reports_and_heavy_clipping(self):
        report = "INFO :      FLIP local DP: update pre-clip L2 norm 50.0000 clipped to 1.0000 (scaled by 0.0200) ..."
        warn = "WARNING :   FLIP local DP: clipping scaled this update by 0.0200; raise dp-clipping-norm ..."
        lines = [
            (0.0, "🚀 Running Flower tutorial ehr_risk_prediction"),
            (1.0, "🚀 Running Flower tutorial 3d_spleen_segmentation"),
            (2.0, report),
            (3.0, warn),
            (4.0, report),
        ]
        ehr, spleen = gates.tutorial_metrics(lines)["tutorials"]
        assert (spleen["dp_reports"], spleen["dp_over_clipped"]) == (2, 1)
        assert "dp_reports" not in ehr
        assert "dp_over_clipped" not in ehr

    def test_the_dp_markers_are_the_mods_own_log_lines(self):
        # Reworded in flip-utils alone, the gate would silently stop catching over-clipping.
        privacy = (ROOT / "flip-utils" / "flip" / "flower" / "privacy.py").read_text()
        assert gates.DP_OVER_CLIPPED in privacy
        assert gates.DP_REPORTED in privacy

    def test_the_dp_tutorials_are_those_that_register_the_mod(self):
        assert {"3d_spleen_segmentation", "ehr_risk_prediction", "xray_classification"} <= gates.dp_tutorials()
        assert "3d_spleen_segmentation_evaluation" not in gates.dp_tutorials()

    def test_flower_tutorial_verdict_fails_on_heavy_dp_clipping(self):
        dp = {"ehr_risk_prediction", "3d_spleen_segmentation"}
        clean = {
            "tutorials": [
                {"name": "ehr_risk_prediction", "dp_reports": 4},
                {"name": "3d_spleen_segmentation", "dp_reports": 4},
                {"name": "eval"},
            ]
        }
        clipped = {"tutorials": [{"name": "3d_spleen_segmentation", "dp_reports": 4, "dp_over_clipped": 1}]}
        assert gates.dp_clipping_verdict(clean, dp) is None
        reason = gates.dp_clipping_verdict(clipped, dp)
        assert "3d_spleen_segmentation (1x)" in reason
        assert "dp-clipping-norm" in reason

    def test_flower_tutorial_verdict_fails_when_a_dp_tutorial_reports_nothing(self):
        # No WARNING because no DP line arrived at all (logs lost, mod unwired) must not read as clean.
        silent = {"tutorials": [{"name": "ehr_risk_prediction"}]}
        reason = gates.dp_clipping_verdict(silent, {"ehr_risk_prediction"})
        assert "ehr_risk_prediction" in reason
        assert "no DP report" in reason
        flower = gates.build_gates("v0.0.1", "rel0001", lambda: "")["tutorials-flower"]
        assert flower.verdict is gates.dp_clipping_verdict

    def test_flower_tutorial_verdict_fails_when_a_dp_tutorial_did_not_run(self):
        ran = {"tutorials": [{"name": "ehr_risk_prediction", "dp_reports": 4}]}
        reason = gates.dp_clipping_verdict(ran, {"ehr_risk_prediction", "xray_classification"})
        assert "xray_classification" in reason
        assert "ehr_risk_prediction" not in reason

    def test_flower_tutorial_verdict_fails_when_no_tutorial_ran(self):
        # An empty run-all-tutorials that still exits 0 must not pass vacuously.
        reason = gates.dp_clipping_verdict({"tutorials": []}, set())
        assert "no tutorial was reported" in reason
        assert gates.dp_clipping_verdict({}, set()) == reason

    def test_a_verdict_fails_a_gate_whose_steps_passed(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        gate = gates.Gate(
            "x",
            [[sys.executable, "-c", "print('🚀 Running Flower tutorial a')"]],
            gates.tutorial_metrics,
            verdict=lambda metrics: "tutorial a learned nothing" if metrics["total"] else None,
        )
        with contextlib.redirect_stdout(io.StringIO()):
            result = gates.run_gate(gate, tmp, {}, {})
        assert result["status"] == "failed"
        assert result["exit_code"] == 1
        assert "❌ tutorial a learned nothing" in (tmp / "x.log").read_text()

    def test_cleanup_runs_when_the_verdict_raises(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)

        def broken(_metrics):
            raise KeyError("name")

        gate = gates.Gate(
            "x", [[sys.executable, "-c", "print(1)"]], gates.tutorial_metrics, lambda: ["stopped 42"], broken
        )
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                gates.run_gate(gate, tmp, {}, {})
            except KeyError:
                pass
            else:
                raise AssertionError("the verdict's exception was swallowed")
        assert "🧹 stopped 42" in (tmp / "x.log").read_text()

    def test_a_tutorial_with_dp_off_is_not_expected_to_report(self):
        # biomarker_causal_discovery registers the mod but sets dp-enabled = false: the mod logs no per-round report.
        assert "biomarker_causal_discovery" not in gates.dp_tutorials()

    def test_a_skipped_tutorial_owes_no_dp_report(self):
        runs = {
            "tutorials": [
                {"name": "restricted", "passed": False, "skipped": True},
                {"name": "ehr_risk_prediction", "dp_reports": 4},
            ]
        }
        assert gates.dp_clipping_verdict(runs, {"restricted", "ehr_risk_prediction"}) is None

    def test_smoke_metrics(self):
        lines = [
            (0.0, "   project_id   = a02be724"),
            (0.0, "   model_id     = 440df334"),
            (0.0, "   final_status = RESULTS_UPLOADED"),
        ]
        assert gates.smoke_metrics(lines) == {
            "project_id": "a02be724",
            "model_id": "440df334",
            "final_status": "RESULTS_UPLOADED",
        }

    def test_smoke_metrics_keep_the_project_of_a_smoke_that_failed(self):
        lines = [(0.0, "  ✅ project_id=1ab83312-5130"), (1.0, "❌ Smoke failed: Model entered ERROR state")]
        assert gates.smoke_metrics(lines) == {"project_id": "1ab83312-5130"}

    def test_flower_smoke_creates_its_own_project_without_a_flare_one(self):
        flower = gates.build_gates("v0.0.1", "rel0001", lambda: "")["smoke-flower"].steps[0]
        assert not any("--project-id" in arg for arg in flower())
        reused = gates.build_gates("v0.0.1", "rel0001", lambda: "abc")["smoke-flower"].steps[0]
        assert "EXTRA_ARGS=--project-id abc" in reused()

    def test_container_logs_are_saved_when_a_stack_gate_fails(self):
        cases = (({"smoke-nvflare": 1}, ["smoke-nvflare"]), ({"unit": 1}, []), ({"integration": 1}, []), ({}, []))
        for codes, gates_with_logs in cases:
            with mock.patch.object(gates, "collect_logs", return_value=[]) as collect:
                _, tmp = self.run_fake(codes, keep_going=True, instance="rel0001")
            assert [c.args[1].name for c in collect.call_args_list] == gates_with_logs, codes
            assert all(c.args[1].parent == tmp / "container-logs" for c in collect.call_args_list)

    def test_quiet_gates_run_before_the_instance_comes_up(self):
        order = list(gates.ORDER)
        quiet = ("unit", "integration", "tutorials-nvflare", "tutorials-flower")
        assert all(order.index(g) < order.index("instance") for g in quiet)
        assert all(order.index(g) > order.index("instance") for g in gates.STACK_GATES if g != "instance")

    def test_the_quickest_gates_run_first(self):
        assert list(gates.ORDER)[:2] == ["unit", "integration"]

    def run_fake(self, codes: dict[str, int], keep_going: bool = False, instance: str = "") -> tuple[dict, Path]:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        fake = {n: gates.Gate(n, [[sys.executable, "-c", f"raise SystemExit({codes.get(n, 0)})"]]) for n in gates.ORDER}
        with contextlib.redirect_stdout(io.StringIO()):
            results = gates.run(fake, list(gates.ORDER), tmp, {"sha": "abc"}, {}, keep_going, instance)
        return results, tmp

    def test_a_failure_stops_the_run_but_not_teardown(self):
        results, tmp = self.run_fake({"unit": 3})
        assert results["unit"]["status"] == "failed"
        assert results["unit"]["exit_code"] == 3
        assert results["smoke-nvflare"]["status"] == "not-run"
        assert results["teardown"]["status"] == "passed"
        written = json.loads((tmp / "smoke-flower.json").read_text())
        assert written == {"sha": "abc", "gate": "smoke-flower", "status": "not-run"}

    def test_continue_runs_every_gate(self):
        results, _ = self.run_fake({"unit": 1}, keep_going=True)
        assert all(r["status"] == "passed" for n, r in results.items() if n != "unit")

    def test_own_simulator_pids_only_matches_this_checkout(self):
        repo = Path("/home/u/flip-wt-a")
        ps = [
            "11 /home/u/flip-wt-a/flip-utils/.venv/bin/python /home/u/flip-wt-a/flip-utils/.venv/bin/flower-superlink",
            "12 /home/u/flip-wt-ab/flip-utils/.venv/bin/flower-superlink --insecure",  # a sibling with a longer name
            "13 /home/u/flip-wt-b/flip-utils/.venv/bin/flwr-simulation --run-once",  # another checkout's
            "14 /usr/local/bin/flower-superlink --insecure",  # a dev stack's container, visible on the host
            "15 /home/u/flip-wt-a/flip-utils/.venv/bin/python -m pytest",  # ours, but not a simulator
            "16 /home/u/flip-wt-a/flip-utils/.venv/bin/flwr-serverapp --insecure",
        ]
        assert gates.own_simulator_pids(ps, repo) == [11, 16]

    def test_cleanup_runs_after_a_failed_step(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        gate = gates.Gate("x", [[sys.executable, "-c", "raise SystemExit(2)"]], cleanup=lambda: ["stopped 42"])
        with contextlib.redirect_stdout(io.StringIO()):
            result = gates.run_gate(gate, tmp, {}, {})
        assert result["status"] == "failed"
        assert "🧹 stopped 42" in (tmp / "x.log").read_text()

    def test_a_failed_teardown_names_what_remains(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        check = gates.build_gates("v0.0.1", "rel0001", lambda: "")["teardown"].steps[-2]
        ps = mock.Mock(stdout="rel0001-flip-db-1\n")
        with (
            mock.patch.object(gates.subprocess, "run", return_value=ps),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            result = gates.run_gate(gates.Gate("teardown", [check]), tmp, {}, {})
        assert result["status"] == "failed"
        log = (tmp / "teardown.log").read_text()
        assert "container rel0001-flip-db-1 remains" in log

    def test_a_failing_check_fails_its_gate(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        gate = gates.Gate("x", [gates.Check(lambda: ["not this commit"]), [sys.executable, "-c", "print('never')"]])
        with contextlib.redirect_stdout(io.StringIO()):
            result = gates.run_gate(gate, tmp, {}, {})
        assert result["status"] == "failed"
        assert "never" not in (tmp / "x.log").read_text()


def result(gate: str, status: str = "passed", **metrics) -> dict:
    return {
        "gate": gate, "status": status, "sha": "a" * 40, "instance": "rel0130", "host": "gpu-box",
        "gpu": "NVIDIA RTX 5090", "start": "2026-10-20T21:00:00+00:00", "seconds": 90, "exit_code": 0,
        "log": f"/x/{gate}.log", "metrics": metrics,
    }  # fmt: skip


class Record(unittest.TestCase):
    def test_passing_results_tick_every_box(self):
        results = {
            "tutorials-nvflare": result("tutorials-nvflare", tutorials=[{"name": "xray", "seconds": 53}], total=1),
            "tutorials-flower": result("tutorials-flower", tutorials=[], total=5),
            "smoke-nvflare": result("smoke-nvflare", final_status="RESULTS_UPLOADED"),
            "smoke-flower": result("smoke-flower", final_status="RESULTS_UPLOADED"),
            "unit": result("unit"),
            "integration": result("integration"),
        }
        text = record.render(results)
        assert "[ ]" not in text, text
        assert "NVIDIA RTX 5090 workstation, 20 October 2026" in text
        assert "gpu-box" not in text  # the public notes never name the host
        assert "xray 53 s" in text
        assert "`aaaaaaaaa`" in text

    def test_a_skipped_tutorial_is_named_not_counted_as_passed(self):
        tutorials = [{"name": "xray", "seconds": 53}, {"name": "biomarker_causal_discovery", "skipped": True}]
        text = record.render(
            {"tutorials-flower": result("tutorials-flower", tutorials=tutorials, passed=1, skipped=1, total=2)}
        )
        assert "Flower: 1 of 2 tutorials passed" in text
        assert "skipped (access-controlled data absent): biomarker_causal_discovery" in text
        assert "all 2 tutorials passed" not in text

    def test_failed_or_missing_gates_stay_unticked(self):
        text = record.render({"tutorials-nvflare": result("tutorials-nvflare", "failed")})
        assert text.count("[x]") == 1  # only host and date
        assert "FLARE: failed (exit 0, log `tutorials-nvflare.log`)" in text
        assert "Flower: not run" in text
        assert record.render({}).count("[ ]") == 5

    def test_only_the_section_is_replaced(self):
        template = record.TEMPLATE.read_text()
        new = record.replace_section(template, record.render({}))
        before, after = template.split(record.HEADING)
        assert new.startswith(before)
        assert new.endswith(after[after.index("\n## ") + 1 :])

    def test_results_from_another_commit_are_refused(self):
        results = {"a": result("a"), "b": {**result("b"), "sha": "b" * 40}}
        refused(record.check_commit, results, "a" * 40)
        record.check_commit({"a": result("a")}, "a" * 40)
        with mock.patch.object(record, "git", return_value=".github/RELEASE_NOTES_TEMPLATE.md"):
            record.check_commit({"a": result("a")}, "c" * 40)
        with mock.patch.object(record, "git", return_value="flip-api/x.py\n.github/RELEASE_NOTES_TEMPLATE.md"):
            refused(record.check_commit, {"a": result("a")}, "c" * 40)


class Prepare(unittest.TestCase):
    def test_step_and_bump(self):
        assert prepare.step("v0.12.0", "v0.13.0") == "minor"
        assert prepare.step("v0.12.0", "v0.12.1") == "patch"
        assert prepare.step("v0.12.3", "v1.0.0") == "major"
        refused(prepare.step, "v0.13.0", "v0.13.0")
        assert prepare.bump("0.9.4", "minor") == "0.10.0"
        assert prepare.bump("0.9.4", "patch") == "0.9.5"
        assert prepare.bump("0.9.4", "major") == "1.0.0"

    def test_tests_and_markdown_do_not_count(self):
        assert prepare.counts_as_change("flip-api/src/x.py", "flip-api")
        assert not prepare.counts_as_change("flip-api/tests/unit/x.py", "flip-api")
        assert not prepare.counts_as_change("trust/trust-api/README.md", "trust/trust-api")
        assert not prepare.counts_as_change("flip-api-other/x.py", "flip-api")

    def test_plan_sets_every_service_to_the_release(self):
        versions = prepare.plan("v9.9.0", "v9.8.0", "flip-utils-v99.0.0", ["flip-api/src/a.py"], ROOT)
        assert versions == {"pyproject.toml": "9.9.0"} | dict.fromkeys(prepare.SERVICES, "9.9.0")

    def test_plan_bumps_flip_utils_only_when_it_changed(self):
        changed = ["flip-utils/flip/c.py"]
        versions = prepare.plan("v9.9.0", "v9.8.0", "flip-utils-v99.0.0", changed, ROOT)
        assert versions[prepare.FLIP_UTILS] == "99.1.0"  # strictly above the last flip-utils tag
        assert prepare.FLIP_UTILS not in prepare.plan("v9.9.0", "v9.8.0", None, ["flip-utils/tests/t.py"], ROOT)

    def test_unlabelled_prs_are_those_merged_after_the_previous_tag_by_commit(self):
        # #3 merged before a hotfix tag's date but is not in the tag, so it ships now (v0.13.2); #4 is in the tag.
        prs = [
            {"number": 1, "title": "a", "labels": [], "mergeCommit": {"oid": "aaa"}},
            {"number": 2, "title": "b", "labels": [{"name": "x"}], "mergeCommit": {"oid": "bbb"}},
            {"number": 3, "title": "c", "labels": [], "mergeCommit": {"oid": "ccc"}},
            {"number": 4, "title": "d", "labels": [], "mergeCommit": {"oid": "ddd"}},
        ]
        log = "aaa 1792843200\nbbb 1792497600\nccc 1792670400"  # 24, 20 and 22 Oct 2026
        with (
            mock.patch.object(prepare, "git", return_value=log) as git,
            mock.patch.object(prepare, "_gh_json", return_value=prs) as gh,
        ):
            assert [p["number"] for p in prepare.unlabelled_prs("v9.8.1")] == [1, 3]
        assert git.call_args.args[-1] == "v9.8.1..HEAD"
        assert "merged:>=2026-10-19" in gh.call_args.args  # a day before the oldest commit in the range

    def test_unlabelled_prs_refuses_a_truncated_search(self):
        prs = [{"number": 1, "title": "a", "labels": [{"name": "x"}], "mergeCommit": {"oid": "aaa"}}]
        with (
            mock.patch.object(prepare, "git", return_value="aaa 1792497600"),
            mock.patch.object(prepare, "PR_LIMIT", 1),
            mock.patch.object(prepare, "_gh_json", return_value=prs),
        ):
            assert "truncated" in str(refused(prepare.unlabelled_prs, "v9.8.1"))

    def test_unlabelled_prs_refuses_a_pr_without_a_merge_commit(self):
        # Fail closed: without its merge commit the range cannot say whether the PR ships in this release.
        prs = [
            {"number": 1, "title": "a", "labels": [], "mergeCommit": {"oid": "aaa"}},
            {"number": 2, "title": "b", "labels": [{"name": "x"}], "mergeCommit": None},
        ]
        with (
            mock.patch.object(prepare, "git", return_value="aaa 1792497600"),
            mock.patch.object(prepare, "_gh_json", return_value=prs),
        ):
            assert "#2" in str(refused(prepare.unlabelled_prs, "v9.8.1"))

    def test_version_files_round_trip(self):
        for rel in ("pyproject.toml", "flip-ui/package.json", prepare.FLIP_UTILS):
            path = ROOT / rel
            new = prepare.write_version(path.read_text(), path.suffix, "9.9.9")
            assert re.search(prepare.VERSION_PATTERNS[path.suffix], new, re.M)[2] == "9.9.9"
            assert len(new.splitlines()) == len(path.read_text().splitlines())
        lock = prepare.set_package_lock((ROOT / "flip-ui/package-lock.json").read_text(), "9.9.9")
        data = json.loads(lock)
        assert data["version"] == data["packages"][""]["version"] == "9.9.9"


def release_pr(**overrides) -> dict:
    pr = {
        "number": 1700, "baseRefName": "main", "headRefName": "develop", "mergeable": "MERGEABLE",
        "statusCheckRollup": [
            {"workflowName": main_check.ORIGIN_WORKFLOW, "conclusion": "SUCCESS"},
            {"workflowName": main_check.VERSION_WORKFLOW, "conclusion": "SUCCESS"},
            {"workflowName": "CodeQL", "conclusion": "SUCCESS"},
        ],
        "comments": [{"body": f"{main_check.PREVIEW_MARKER}\n## Release notes preview"}],
    }  # fmt: skip
    return {**pr, **overrides}


class MainCheck(unittest.TestCase):
    def test_a_ready_pr_passes(self):
        assert main_check.problems(release_pr(), flip_utils_changed=True) == []

    def test_each_gate_is_required(self):
        assert main_check.problems(release_pr(mergeable="CONFLICTING"), True)
        assert main_check.problems(release_pr(headRefName="feature"), True)
        assert main_check.problems(release_pr(comments=[]), True)
        no_origin = release_pr(statusCheckRollup=release_pr()["statusCheckRollup"][1:])
        assert main_check.problems(no_origin, True)

    def test_the_version_check_is_required_only_when_flip_utils_changed(self):
        # check-version-bump.yml only triggers on flip-utils/**, so its absence is fine otherwise.
        rollup = [c for c in release_pr()["statusCheckRollup"] if c["workflowName"] != main_check.VERSION_WORKFLOW]
        assert main_check.problems(release_pr(statusCheckRollup=rollup), flip_utils_changed=False) == []
        assert main_check.problems(release_pr(statusCheckRollup=rollup), flip_utils_changed=True)
        failed = [*rollup, {"workflowName": main_check.VERSION_WORKFLOW, "conclusion": "FAILURE"}]
        assert main_check.problems(release_pr(statusCheckRollup=failed), flip_utils_changed=False)

    def test_create_command_carries_the_title_checklist_and_owed_items(self):
        argv = shlex.split(main_check.create_command("v0.13.0", ["Delete JOB_RESOURCE_SPEC_MEM_PER_GPU_IN_GIB"]))
        assert argv[:7] == ["gh", "pr", "create", "--base", "main", "--head", "develop"]
        assert argv[argv.index("--title") + 1] == "Release v0.13.0 (develop → main)"
        assert argv[argv.index("--label") + 1] == "release"  # excluded from the generated notes
        body = argv[argv.index("--body") + 1]
        assert "merge commit" in body
        assert "fl_quiesced" in body
        assert "`:v0.13.0` on every image the release builds publish" in body
        assert "deploy-ui" not in body  # the apply publishes the UI (#1186)
        assert "open the live demo host" in body  # published by the same run, to its own host (#2012)
        assert "- [ ] Delete JOB_RESOURCE_SPEC_MEM_PER_GPU_IN_GIB" in body

    def test_a_release_that_moves_the_trust_data_pin_names_the_re_seed(self):
        """Nothing re-seeds a trust that holds data (FLIP#2111), so the checklist is where a bump is remembered."""
        assert not any("trust-data pin" in step for step in main_check.after_merge("v0.13.0"))
        step = main_check.after_merge("v0.13.0", "20261125")[-1]
        assert "The trust-data pin moves to `20261125`" in step
        assert 'make -C trust seed KIT=<CODE> PROJECTS="…" CLEAR=1' in step  # Compose
        assert "make -C trust/deploy/helm reseed KIT=<CODE>" in step  # Kubernetes
        assert "make seed RESEED=1" in step  # EC2
        body = shlex.split(main_check.create_command("v0.13.0", [], "20261125"))[-1]
        assert "- [ ] The trust-data pin moves to `20261125`" in body

    def test_the_docs_gifs_pin_must_name_this_release(self):
        """A release build reads the pin only when it names its own version (#2629), so a stale one is refused."""
        pin = json.dumps({"version": "0.13.0", "dataset_commit": "hf", "source_commit": "src"})
        assert main_check.docs_gifs_problem("v0.13.0", pin) is None
        assert "pins the docs GIFs of 0.12.0, not v0.13.0" in main_check.docs_gifs_problem(
            "v0.13.0", pin.replace("0.13.0", "0.12.0")
        )
        assert "is missing" in main_check.docs_gifs_problem("v0.13.0", None)

    def test_develop_without_a_pin_reads_as_none(self):
        missing = subprocess.CalledProcessError(128, ["git", "show"])
        with mock.patch.object(main_check, "git", side_effect=missing):
            assert main_check.develop_docs_gifs_pin() is None

    def test_the_pin_counts_as_moved_only_when_develop_changes_it(self):
        def fake_git(*args, **kwargs):
            if args[0] == "diff":
                return moved
            return "20261125\n" if args[0] == "show" else ""

        with mock.patch.object(main_check, "git", fake_git):
            moved = ""
            assert main_check.data_version_moved() is None
            moved = main_check.DATA_VERSION
            assert main_check.data_version_moved() == "20261125"


class HeadStart(unittest.TestCase):
    """The instance's images build beside the tutorials, and the instance gate waits for them (FLIP#2298)."""

    def run_with(self, selected: list[str], codes: dict[str, int] | None = None, build: str = "pass"):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        order: list[str] = []
        stamp = tmp / "built"
        script = f"import pathlib,time; time.sleep(0.3); pathlib.Path({str(stamp)!r}).write_text('x')"
        if build == "slow":
            script = "import time; time.sleep(30)"

        def head_start():
            order.append("head-start")
            return subprocess.Popen([sys.executable, "-c", script], start_new_session=True)

        # Each gate records when it ran and whether the build had finished by then.
        fake = {
            n: gates.Gate(
                n,
                [[sys.executable, "-c", f"import pathlib; print(pathlib.Path({str(stamp)!r}).exists())"]],
                lambda lines, n=n: order.append(f"{n}:{lines[-1][1]}") or {},
            )
            for n in gates.ORDER
        }
        for n, code in (codes or {}).items():
            fake[n].steps = [[sys.executable, "-c", f"raise SystemExit({code})"]]
        with contextlib.redirect_stdout(io.StringIO()):
            gates.run(fake, selected, tmp, {}, {}, False, "", head_start)
        return order

    def test_the_build_starts_with_the_tutorials_and_the_instance_waits_for_it(self):
        order = self.run_with(list(gates.ORDER))
        assert order.index("head-start") == order.index("integration:False") + 1, order
        assert "instance:True" in order, order

    def test_no_build_without_the_instance_gate_or_the_tutorials(self):
        assert "head-start" not in self.run_with(["tutorials-nvflare", "tutorials-flower"])
        assert "head-start" not in self.run_with(["instance", "smoke-nvflare"])

    def test_a_failure_stops_the_build(self):
        start = time.monotonic()
        order = self.run_with(list(gates.ORDER), codes={"tutorials-nvflare": 1}, build="slow")
        assert "head-start" in order
        assert time.monotonic() - start < 20, "the head-start build was left running"

    def test_build_only_runs_the_image_builds_and_nothing_else(self):
        with mock.patch.object(instance, "run_step") as step, mock.patch.object(instance, "instance_env"):
            instance.bring_up("rel0001", build_only=True)
        ran = [c.args[0] for c in step.call_args_list]
        assert ran == instance.build_steps("rel0001")
        with mock.patch.object(instance, "run_step") as step, mock.patch.object(instance, "instance_env"):
            instance.bring_up("rel0001")
        full = [c.args[0] for c in step.call_args_list]
        assert full[3:6] == instance.build_steps("rel0001"), full
        assert full[-1][:2] == ["make", "up"], full


class TutorialRunner(unittest.TestCase):
    """The FLARE tutorials run a few at a time, each one's output in one block (FLIP#2298)."""

    def tutorial(self, root: Path, name: str, recipe: str) -> Path:
        d = root / "cat" / name
        d.mkdir(parents=True)
        (d / ".env.app").write_text("")
        (d / "Makefile").write_text(f"run:\n\t@{recipe}\n")
        return d

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def run_all(self, dirs: list[Path], jobs: int) -> tuple[int, str, float]:
        out = io.StringIO()
        start = time.monotonic()
        with contextlib.redirect_stdout(out):
            code = tutorials.run_all(dirs, jobs, {"PATH": "/usr/bin:/bin"})
        return code, out.getvalue(), time.monotonic() - start

    def test_the_tutorials_found_are_the_makefiles(self):
        listed = subprocess.run(
            ["make", "-s", "-C", str(ROOT / "fl-tutorials" / "nvflare"), "list-tutorials"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        names = re.findall(r"^\s+- (\S+)", listed, re.M)
        assert [d.name for d in tutorials.tutorial_dirs()] == names

    def test_each_tutorial_has_its_own_simulator_workspace(self):
        workspaces = [
            re.search(r'default="(/tmp/nvflare/[^"]+)"', (d / "job.py").read_text()) for d in tutorials.tutorial_dirs()
        ]
        assert all(workspaces), "a FLARE tutorial's job.py no longer names its workspace"
        assert len({w[1] for w in workspaces}) == len(workspaces), "two tutorials share a simulator workspace"

    def test_two_at_a_time_overlap_and_each_block_stays_whole(self):
        dirs = [self.tutorial(self.tmp, n, f"echo {n} one; sleep 1; echo {n} two") for n in ("a", "b")]
        code, out, seconds = self.run_all(dirs, 2)
        assert code == 0, out
        assert seconds < 1.9, (seconds, out)
        for n in ("a", "b"):
            block = out.split(f"🚀 Running FLARE tutorial {n}\n", 1)[1].split("⏱️", 1)[0]
            assert block == f"{n} one\n{n} two\n", out
        metrics = gates.tutorial_metrics([(0.0, line) for line in out.splitlines()])
        assert [(r["name"], r["passed"], r["seconds"]) for r in metrics["tutorials"]] in (
            [("a", True, 1), ("b", True, 1)],
            [("b", True, 1), ("a", True, 1)],
        ), metrics

    def test_a_failure_starts_no_more_and_fails_the_run(self):
        dirs = [self.tutorial(self.tmp, "bad", "exit 3"), self.tutorial(self.tmp, "next", "echo ran")]
        code, out, _ = self.run_all(dirs, 1)
        assert code == 1
        assert "❌ tutorial bad failed" in out, out
        assert "ran" not in out, out
        metrics = gates.tutorial_metrics([(0.0, line) for line in out.splitlines()])
        assert metrics["total"] == 1, metrics
        assert metrics["passed"] == 0, metrics

    def test_a_skip_inside_a_block_is_counted_as_skipped(self):
        dirs = [self.tutorial(self.tmp, "restricted", "echo '⏭️ tutorial restricted skipped'")]
        _, out, _ = self.run_all(dirs, 2)
        assert gates.tutorial_metrics([(0.0, line) for line in out.splitlines()])["skipped"] == 1

    def test_a_makefile_default_is_not_overridden_by_the_shell(self):
        d = self.tutorial(self.tmp, "ws", 'echo "workspace=$(WORKSPACE)"')
        (d / "Makefile").write_text("WORKSPACE ?= /tmp/nvflare/ws\nrun:\n\t@echo workspace=$(WORKSPACE)\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tutorials.run_all([d], 1, {"PATH": "/usr/bin:/bin", "WORKSPACE": "/shared"})
        assert "workspace=/tmp/nvflare/ws" in out.getvalue(), out.getvalue()
        assert "WORKSPACE" in tutorials.own_settings(
            next(t for t in tutorials.tutorial_dirs() if t.name == "arkplus_fine_tuning")
        )

    def test_each_tutorial_writes_its_own_log_as_it_runs(self):
        d = self.tutorial(self.tmp, "slow", "echo first; sleep 2; echo second")
        logs = self.tmp / "logs"
        logs.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            future = ThreadPoolExecutor(1).submit(tutorials.run_all, [d], 1, {"PATH": "/usr/bin:/bin"}, logs)
            log = logs / "slow.log"
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline and not (log.exists() and log.read_text()):
                time.sleep(0.05)
            assert log.read_text() == "first\n"  # while the tutorial is still running
            assert future.result() == 0
        assert log.read_text() == "first\nsecond\n"

    def test_a_new_release_orders_by_the_latest_earlier_result(self):
        for tag, age in (("v0.1.0", 200), ("v0.2.0", 100)):
            path = self.tmp / "release-gates" / tag / "tutorials-nvflare.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            os.utime(path, (time.time() - age, time.time() - age))
        assert (
            gates.tutorial_times("v0.3.0", self.tmp) == self.tmp / "release-gates" / "v0.2.0" / "tutorials-nvflare.json"
        )
        assert gates.tutorial_times("v0.1.0", self.tmp).parent.name == "v0.1.0"
        assert gates.tutorial_times("v0.1.0", self.tmp / "nowhere") is None

    def test_tutorial_jobs_below_one_is_refused_before_any_gate(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(gates, "assert_clean") as started:
            try:
                gates.main(["--tag", "v0.0.1", "--tutorial-jobs", "0"])
            except SystemExit as e:  # argparse refuses with exit 2
                code = e.code
        assert code == 2
        assert "--tutorial-jobs must be 1 or more" in err.getvalue()
        started.assert_not_called()

    def test_the_longest_start_first_and_new_ones_before_them(self):
        dirs = [Path(n) for n in ("a", "b", "c", "new")]
        times = {"a": 30, "b": 200, "c": 90}
        assert [d.name for d in tutorials.longest_first(dirs, times)] == ["new", "b", "c", "a"]

    def test_times_come_from_an_earlier_result(self):
        result = self.tmp / "tutorials-nvflare.json"
        result.write_text(json.dumps({"metrics": {"tutorials": [{"name": "a", "seconds": 7}, {"name": "b"}]}}))
        assert tutorials.earlier_times(result) == {"a": 7}
        assert tutorials.earlier_times(self.tmp / "absent.json") == {}

    def test_the_flare_gate_runs_them_with_the_jobs_asked_for(self):
        step = gates.build_gates("v0.0.1", "rel0001", lambda: "", tutorial_jobs=3)["tutorials-nvflare"].steps[0]
        assert step[1].endswith("tutorials.py"), step
        assert step[step.index("--jobs") + 1] == "3", step
        flower = gates.build_gates("v0.0.1", "rel0001", lambda: "")["tutorials-flower"].steps[0]
        assert flower == ["make", "-C", "fl-tutorials", "run-all-tutorials", "FL_BACKEND=flower"]


class AcknowledgementsTest(unittest.TestCase):
    NOTES = (
        "## :file_folder: PRs merged in this release\n\n<!-- auto-populated by the release workflow -->\n\n"
        "## :star: Acknowledgements\n\nA big thank you:\n\n<!-- auto-populated by the release workflow -->\n\n"
        "## What's Changed\n"
        "* Fix it by @zoe in https://github.com/o/r/pull/3\n"
        "* Bump x by @dependabot[bot] in https://github.com/o/r/pull/4\n"
        "* Add it by @Amy-1 in https://github.com/o/r/pull/5\n"
        "* More by @zoe in https://github.com/o/r/pull/6\n"
    )

    def test_fills_only_the_acknowledgements_placeholder(self):
        out = acknowledgements.fill(self.NOTES)
        assert "A big thank you:\n\n@Amy-1, @zoe\n" in out, out
        assert out.count(acknowledgements.PLACEHOLDER) == 1, out
        assert out.index(acknowledgements.PLACEHOLDER) < out.index("Acknowledgements"), out

    def test_notes_without_prs_or_heading_pass_through(self):
        no_prs = self.NOTES.split("## What's Changed")[0]
        assert acknowledgements.fill(no_prs) == no_prs
        no_heading = self.NOTES.replace(":star: Acknowledgements", "Thanks")
        assert acknowledgements.fill(no_heading) == no_heading


def kit_lines(text: str) -> dict[str, str]:
    return dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", text, re.M))


class Reproducible(unittest.TestCase):
    """FLIP#2301: the instance's data in one place, whom the trusts run as, the run's environment, RESUME."""

    def test_a_kit_carries_its_data_root_and_the_operator_ids_when_given(self):
        example = KIT_EXAMPLES[0].read_text()
        kit = kit_lines(instance.trust_kit(example, "rel0130", 10000, 1, Path("/d/rel0130/GSTT"), (1234, 5678)))
        assert (kit["FLIP_DATA_ROOT"], kit["FLIP_UID"], kit["FLIP_GID"]) == ("/d/rel0130/GSTT", "1234", "5678")
        plain = kit_lines(instance.trust_kit(example, "rel0130", 10000))
        assert not {"FLIP_DATA_ROOT", "FLIP_UID", "FLIP_GID"} & plain.keys()

    def test_each_trust_gets_its_own_folder_under_the_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            shutil.copy(ROOT / ".env.development.example", repo)
            (repo / "trust").mkdir()
            for example in KIT_EXAMPLES:
                shutil.copy(example, repo / "trust")
            with (
                mock.patch.object(instance, "_mint", return_value=MINTED),
                mock.patch.object(instance, "own_ids", return_value=None),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                written = instance.write_files("rel0130", 10000, False, repo, base=repo / "data")
            roots = {kit_lines(p.read_text()).get("FLIP_DATA_ROOT") for p in written if p.parent.name == "trust"}
            assert roots == {str((repo / "data" / "rel0130" / instance.kit_code(k)).resolve()) for k in written[1:]}
            assert len(roots) == len(KIT_EXAMPLES)
            assert not any("FLIP_UID" in kit_lines(p.read_text()) for p in written)

    def test_the_trusts_run_as_the_operator_only_without_passwordless_sudo(self):
        with mock.patch.object(instance.subprocess, "run", return_value=mock.Mock(returncode=0)):
            assert instance.own_ids() is None
        with mock.patch.object(instance.subprocess, "run", return_value=mock.Mock(returncode=1)):
            assert instance.own_ids() == (instance.os.getuid(), instance.os.getgid())
        with mock.patch.object(instance.subprocess, "run", side_effect=FileNotFoundError):
            assert instance.own_ids() == (instance.os.getuid(), instance.os.getgid())

    def test_teardown_removes_the_data_as_whoever_wrote_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rel0130"
            (root / "GSTT" / "omop").mkdir(parents=True)
            with mock.patch.object(instance, "own_ids", return_value=(1, 1)):
                assert gates.remove_data(root) == []
            assert not root.exists()
            root.mkdir()
            with (
                mock.patch.object(instance, "own_ids", return_value=None),
                mock.patch.object(gates.subprocess, "run") as run,
            ):
                assert gates.remove_data(root) == [f"{root} remains"]  # the mocked sudo removed nothing
            assert run.call_args.args[0] == ["sudo", "-n", "rm", "-rf", "--", str(root)]
        teardown = gates.build_gates("v0.0.1", "rel0001", lambda: "", data_root=Path("/d/rel0001"))["teardown"]
        assert isinstance(teardown.steps[-1], gates.Check)

    def test_the_instance_gate_puts_its_data_where_teardown_removes_it(self):
        step = gates.build_gates("v0.0.1", "rel0001", lambda: "", data_root=Path("/d/rel0001"))["instance"].steps[0]
        assert step[step.index("--data-root") + 1] == "/d"

    def test_resume_skips_what_passed_at_this_commit(self):
        sha = "a" * 40
        earlier = {g: {"status": "passed", "sha": sha} for g in gates.ORDER}
        earlier["smoke-flower"] = {"status": "failed", "sha": sha}
        earlier["teardown"] = {"status": "failed", "sha": sha}
        assert gates.resume_plan(list(gates.ORDER), earlier, sha) == ["smoke-flower", "teardown"]

    def test_resume_reruns_the_stack_from_the_first_gate_that_did_not_pass(self):
        sha = "a" * 40
        earlier = {g: {"status": "passed", "sha": sha} for g in gates.ORDER}
        earlier["smoke-nvflare"] = {"status": "failed", "sha": sha}
        # teardown passed, so the stack is gone and the instance comes back first
        assert gates.resume_plan(list(gates.ORDER), earlier, sha) == [
            "instance",
            "smoke-nvflare",
            "switch-flower",
            "smoke-flower",
            "teardown",
        ]

    def test_resume_reruns_a_gate_that_passed_at_another_commit(self):
        earlier = {"unit": {"status": "passed", "sha": "b" * 40}, "integration": {"status": "passed", "sha": "a" * 40}}
        assert gates.resume_plan(["unit", "integration"], earlier, "a" * 40) == ["unit"]

    def test_the_environment_names_the_tools_and_whom_the_trusts_ran_as(self):
        with mock.patch.object(instance, "own_ids", return_value=(1, 1)):
            env = gates.host_environment()
        assert env["trusts_run_as"] == "operator (FLIP_UID)"
        assert {"docker", "compose", "nvidia_driver", "uv", "python"} <= env.keys()

    def test_record_shows_the_environment_and_the_data(self):
        env = {"docker": "29.1", "compose": "2.40", "uv": "0.11.16", "python": "3.13.1", "trusts_run_as": "operator"}
        results = {
            "unit": {**result("unit"), "environment": env},
            "tutorials-nvflare": {
                **result("tutorials-nvflare", tutorials=[], total=0),
                "environment": env,
                "datasets": {"spleen": "0123456789ab", "ad_biomarkers": "present"},
            },
        }
        text = record.render(results)
        assert "Environment: Docker 29.1, Compose 2.40, uv 0.11.16, Python 3.13.1;" in text
        assert "the instance's trusts ran as the operator (`FLIP_UID`)" in text
        assert "spleen `0123456789ab`, ad_biomarkers present" in text
        results["unit"]["environment"] = {**env, "docker": "29.2"}
        assert "Environment (unit): Docker 29.2" in record.render(results)


class Preflight(unittest.TestCase):
    def test_every_tutorial_reads_data_the_parser_finds(self):
        inputs = preflight.tutorial_inputs()
        names = {d.name for d in tutorials.tutorial_dirs()}
        assert names <= inputs.keys(), names - inputs.keys()
        assert preflight.dataset_of(next(iter(inputs["xray_classification"]))) == "xrays_mini_300"

    def test_an_output_folder_under_data_is_not_a_required_input(self):
        paths = preflight.tutorial_inputs()["totalsegmentator_inference"]
        assert "masks" not in {p.name for p in paths}

    def test_the_access_controlled_datasets_come_from_the_simulator_script(self):
        assert preflight.access_controlled() == {"ad_biomarkers"}

    def test_missing_data_fails_and_absent_restricted_data_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            (data / "spleen").mkdir()
            (data / "spleen" / "dataframe.csv").write_text("x")
            inputs = {
                "spleen_seg": {data / "spleen" / "dataframe.csv"},
                "xray": {data / "xrays" / "dataframe.csv"},
                "causal": {data / "ad_biomarkers" / "dataframe.csv"},
            }
            failures, warnings = preflight.check_data(inputs, {"ad_biomarkers"}, data)
        assert failures == ["xray: dataset xrays missing under fl-tutorials/data (see its README)"]
        assert warnings == ["causal will be skipped: access-controlled dataset ad_biomarkers absent"]

    def test_a_fingerprint_follows_the_file_list_and_names_nothing_of_restricted_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            for name in ("spleen", "ad_biomarkers"):
                (data / name).mkdir()
                (data / name / "dataframe.csv").write_text("abc")
            inputs = {"a": {data / "spleen" / "dataframe.csv"}, "b": {data / "ad_biomarkers" / "dataframe.csv"}}
            inputs["c"] = {data / "xrays" / "x.csv"}
            first = preflight.dataset_fingerprints(inputs, {"ad_biomarkers"}, data)
            (data / "spleen" / "dataframe.csv").write_text("abcd")
            second = preflight.dataset_fingerprints(inputs, {"ad_biomarkers"}, data)
        assert first["ad_biomarkers"] == "present"
        assert first["xrays"] == "absent"
        assert len(first["spleen"]) == 12
        assert first["spleen"] != second["spleen"]

    def test_a_network_docker_cannot_create_fails_with_the_fix(self):
        refusal = mock.Mock(returncode=1, stderr="all predefined address pools have been fully subnetted")
        with mock.patch.object(preflight.subprocess, "run", return_value=refusal):
            (problem,) = preflight.network_probe("rel0130")
        assert "fully subnetted" in problem
        assert "docker network rm" in problem

    def test_an_earlier_runs_containers_and_data_are_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rel0130"
            (root / "GSTT").mkdir(parents=True)
            ps = mock.Mock(stdout="rel0130-flip-db-1\n")
            with mock.patch.object(preflight.subprocess, "run", return_value=ps):
                found = preflight.leftovers("rel0130", root)
        assert "1 container(s) of rel0130 remain" in found[0]
        assert found[1].startswith(f"{root} holds an earlier run's data")
        assert "GATES=teardown" in found[1]

    def test_busy_ports_finds_a_listener_and_only_it(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            port = s.getsockname()[1]
            assert preflight.busy_ports([port]) == [port]
        assert preflight.busy_ports([port]) == []

    def test_the_instance_ports_are_the_examples_moved_by_the_offset(self):
        ports = preflight.instance_ports(10000)
        assert int(documented_value((ROOT / ".env.development.example").read_text(), "API_PORT")) + 10000 in ports

    def test_a_gpu_driver_that_cannot_answer_fails_the_gpu_gates(self):
        mismatch = "Failed to initialize NVML: Driver/library version mismatch"
        with (
            mock.patch.object(preflight, "check_data", return_value=([], [])),
            mock.patch.object(preflight, "gpu_processes", return_value=[]),
            mock.patch.object(preflight, "gpu_driver_error", return_value=mismatch),
            # The instance and unit gates' other checks ask the host's Docker, ports and sudo: answer for them.
            mock.patch.object(preflight, "network_probe", return_value=[]),
            mock.patch.object(preflight, "leftovers", return_value=[]),
            mock.patch.object(preflight, "busy_ports", return_value=[]),
            mock.patch.object(preflight, "docker_free_gb", return_value=float("inf")),
            mock.patch.object(preflight.instance_mod, "own_ids", return_value=None),
        ):
            failures, _, _ = preflight.run(["tutorials-nvflare"], "rel0130", 10000, Path("/nope"))
            assert any(mismatch in f and "reboot" in f for f in failures), failures
            assert any(mismatch in f for f in preflight.run(["instance"], "rel0130", 10000, Path("/nope"))[0])
            assert preflight.run(["unit"], "rel0130", 10000, Path("/nope"))[0] == []
        with (
            mock.patch.object(preflight, "check_data", return_value=([], [])),
            mock.patch.object(preflight, "gpu_processes", return_value=[]),
            mock.patch.object(preflight, "gpu_driver_error", return_value="nvidia-smi did not run: timed out"),
        ):
            failures, _, _ = preflight.run(["tutorials-nvflare"], "rel0130", 10000, Path("/nope"))
            assert failures
            assert not any("reboot" in f for f in failures), failures
        with (
            mock.patch.object(preflight, "check_data", return_value=([], [])),
            mock.patch.object(preflight, "gpu_processes", return_value=[]),
            mock.patch.object(preflight, "gpu_driver_error", return_value=None),
        ):
            failures, warnings, _ = preflight.run(["tutorials-nvflare"], "rel0130", 10000, Path("/nope"))
            assert failures == [], failures
            assert any("no nvidia-smi" in w for w in warnings), warnings

    def test_gpu_driver_error_reads_nvidia_smi(self):
        done = subprocess.CompletedProcess([], 18, "Failed to initialize NVML: Driver/library version mismatch\n", "")
        with mock.patch.object(preflight.subprocess, "run", return_value=done):
            assert "version mismatch" in preflight.gpu_driver_error()
        with mock.patch.object(
            preflight.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "GPU 0", "")
        ):
            assert preflight.gpu_driver_error() == ""
        with mock.patch.object(preflight.subprocess, "run", side_effect=FileNotFoundError):
            assert preflight.gpu_driver_error() is None
        hung = subprocess.TimeoutExpired("nvidia-smi", 30)
        with mock.patch.object(preflight.subprocess, "run", side_effect=hung):
            assert "did not run" in preflight.gpu_driver_error()

    def test_only_what_the_selected_gates_need_is_checked(self):
        with (
            mock.patch.object(preflight, "network_probe", return_value=[]) as probe,
            mock.patch.object(preflight, "check_data", return_value=([], [])) as data,
            mock.patch.object(preflight, "gpu_processes", return_value=[]),
            mock.patch.object(preflight, "gpu_driver_error", return_value=""),
        ):
            assert preflight.run(["unit"], "rel0130", 10000, Path("/nope")) == ([], [], [])
            data.assert_not_called()
            preflight.run(["tutorials-flower"], "rel0130", 10000, Path("/nope"))
            probe.assert_called_once()
            data.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=1)
