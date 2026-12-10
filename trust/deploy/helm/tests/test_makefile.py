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

"""The chart Makefile's release upgrade reads the kit the site was synced from, for every HUB (FLIP#1204).

``upgrade-trust-k8s`` hands trust/deploy/scripts/site_upgrade.py ``trust/.env.<KIT>.<env>``; the env token comes
from ``deploy/env_mode.mk`` like every other Makefile that reads HUB, so a deployed site's kit is
``.stag`` / ``.prod`` rather than a development kit that does not exist.
"""

import base64
import gzip
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

CHART_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


def _kit_file(hub: str) -> str:
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "upgrade-trust-k8s", "KIT=ABC", f"HUB={hub}", "TAG=v0.7.0"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    line = next(line for line in out.splitlines() if "site_upgrade.py plan" in line)
    return line.split("--kit-file ", 1)[1].split()[0]


@pytest.mark.parametrize(("hub", "suffix"), [("", "development"), ("stag", "stag"), ("prod", "prod")])
def test_upgrade_reads_the_kit_for_its_environment(hub, suffix):
    assert _kit_file(hub).endswith(f"/trust/.env.ABC.{suffix}")


def test_deploy_trust_k8s_regenerates_the_override_from_the_kit_first():
    """Redeploying the file an earlier sync-kit left behind shipped a stale governance document,
    and a document edit never reached the pods (FLIP#1259)."""
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "deploy-trust-k8s", "KIT=ABC", "HUB=stag"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    regenerate = out.index("--no-apply-secret")
    deploy = out.index("helm upgrade --install")
    assert regenerate < deploy, out


def _kit(tmp_path: Path, line: str) -> Path:
    kit = tmp_path / ".env.ABC.stag"
    kit.write_text(f"FL_BACKEND=nvflare\n{line}\n")
    return kit


@pytest.mark.parametrize(
    ("line", "off"), [("TRUST_DATA_SEED=false  # our own data", True), ("TRUST_DATA_SEED=true", False), ("", False)]
)
def test_a_kit_with_its_own_data_turns_the_seed_hook_off_without_the_override(tmp_path, line, off):
    """TRUST_DATA_SEED=false (FLIP#1687) holds on a deploy that names the KIT but no override, where a missing or
    stale one would leave the chart's default and seed a real trust's OMOP."""
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "deploy", "KIT=ABC", "HUB=stag", f"KIT_FILE={_kit(tmp_path, line)}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.replace("\\\n", " ")
    install = next(row for row in out.splitlines() if "upgrade --install" in row)
    assert ("--set trustData.seed.enabled=false" in install) is off, install


def test_a_mistyped_sample_data_setting_stops_preflight_before_it_reaches_the_cluster(tmp_path):
    kit = _kit(tmp_path, "TRUST_DATA_SEED=no")
    result = subprocess.run(
        ["make", "-C", str(CHART_DIR), "preflight", "KIT=ABC", "HUB=stag", f"KIT_FILE={kit}"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    lines = [row for row in result.stdout.splitlines() if not row.startswith("make")]
    assert lines == [f"❌ TRUST_DATA_SEED must be true or false in {tmp_path}/.env.ABC.stag, not 'no'."], result.stdout


def test_xnat_init_deletes_the_previous_init_job_before_applying_it():
    """Left in place, the apply reports the Job unchanged and the wait passes at once on the old one."""
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "xnat-init", "KUBE_CONTEXT=test"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.replace("\\\n", " ")

    delete = next(line for line in out.splitlines() if " delete job " in line)
    assert "--selector app.kubernetes.io/component=xnat-init" in delete
    assert "--ignore-not-found" in delete
    assert out.index(" delete job ") < out.index(" apply -n ") < out.index(" wait job"), out


@pytest.mark.parametrize(("make_args", "context_arg"), [(["KUBE_CONTEXT=test"], ["--context", "test"]), ([], [])])
def test_status_runs_its_smoke_tests_against_kube_context(make_args, context_arg):
    """Without it they judged kubectl's current context under another cluster's Helm status (FLIP#1807)."""
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR), "status", *make_args],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.replace("\\\n", " ")

    smoke = next(line for line in out.splitlines() if "check_status.py" in line)
    assert smoke.split("--helm-release ", 1)[1].split()[1:] == context_arg


def test_sync_k8s_kit_runs_with_the_dependencies_it_declares():
    """A host python3 without PyYAML stopped every sync-kit and upgrade-trust-k8s after the Secret
    patch: the values-secrets realign refuses to write a file it cannot parse. uv installs it."""
    makefile = (CHART_DIR / "Makefile").read_text()
    script = (CHART_DIR / "sync_k8s_kit.py").read_text()

    assert "python3 $(CHART_DIR)/sync_k8s_kit.py" not in makefile
    assert makefile.count("uv run --no-config $(CHART_DIR)/sync_k8s_kit.py") == 3
    assert '# dependencies = ["pyyaml>=6.0.3"]' in script


# A stand-in for kubectl, for the dump verbs (FLIP#1812): every call is logged to $CALLS,
# `get` finds the xnat-db pod (or StatefulSet) unless $NO_DB, `exec -i` logs which script came on
# stdin, and `rollout` times out under $ROLLOUT_FAILS.
STUB_KUBECTL = r"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$1" in
  get) [[ "$*" == *component=xnat-db* ]] && [ -z "$NO_DB" ] && echo pod/trust-release-flip-trust-xnat-db-0; exit 0 ;;
  exec)
    if [ "$2" = -i ]; then
      [[ "$(cat)" == *"xnat-migrate.dump"* ]] && echo "stdin: drop-unused-dump" >> "$CALLS"
      exit
    fi
    exit 0 ;;
  rollout) [ -z "$ROLLOUT_FAILS" ]; exit ;;
esac
exit 0
"""


def _make(tmp_path: Path, target: str, fails: bool = False, **env: str) -> list[str]:
    stub = tmp_path / "bin" / "kubectl"
    stub.parent.mkdir()
    stub.write_text(STUB_KUBECTL)
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["make", "-C", str(CHART_DIR), target],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": f"{stub.parent}:{os.environ['PATH']}", "CALLS": str(calls), **env},
    )
    assert (result.returncode != 0) == fails, result.stdout + result.stderr
    return calls.read_text().splitlines() if calls.exists() else []


def test_the_helm_upgrade_verb_takes_no_dump_of_its_own(tmp_path):
    """The chart's pre-upgrade hook takes it (FLIP#2071), so every Helm path gets it — including
    the auto-upgrade agent, which cannot exec into a pod. A second implementation here would be a
    second thing to keep in step with the image's restore."""
    makefile = (CHART_DIR / "Makefile").read_text()
    apply = makefile.split("\n_upgrade-trust-k8s-apply:\n", 1)[1].split("\n\n", 1)[0]
    assert "xnat-db-migrate-dump" not in apply
    assert "\nxnat-db-migrate-dump:" not in makefile
    assert "migrateDump" in (CHART_DIR / "values.yaml").read_text()


def test_the_deploy_path_does_not_switch_the_dump_hook_off(tmp_path):
    """`deploy-release` passes xnat.initJob.enabled=false; nothing may disable the pre-upgrade hook,
    or `--reset-then-reuse-values` would carry that forward to every later upgrade."""
    release = (CHART_DIR / "Makefile").read_text().split("\ndeploy-release:", 1)[1].split("\n\n", 1)[0]
    assert "--set xnat.initJob.enabled=false" in release
    assert "migrateDump" not in release


def _drop_unused_dump(tmp_path: Path, fails: bool = False, **env: str) -> list[str]:
    return _make(tmp_path, "xnat-db-drop-unused-dump", fails=fails, **env)


def test_the_unused_dump_is_dropped_only_once_xnat_db_has_rolled_out(tmp_path):
    """helm upgrade does not wait: the pod being replaced still holds the dump the new one restores."""
    calls = _drop_unused_dump(tmp_path)
    rollout = next(i for i, c in enumerate(calls) if c.startswith("rollout status"))
    assert rollout < next(i for i, c in enumerate(calls) if c.startswith("exec -i")), calls


def test_a_rollout_that_times_out_drops_nothing(tmp_path):
    calls = _drop_unused_dump(tmp_path, fails=True, ROLLOUT_FAILS="1")
    assert not any(c.startswith("exec -i") for c in calls), calls


def test_after_a_failed_deploy_the_dump_is_dropped_whatever_the_rollout_did(tmp_path):
    calls = _drop_unused_dump(tmp_path, ROLLOUT_FAILS="1", AFTER_FAILED_DEPLOY="1")
    assert any(c.startswith("exec -i") for c in calls), calls


def test_no_xnat_db_means_no_rollout_wait_and_no_drop(tmp_path):
    calls = _drop_unused_dump(tmp_path, NO_DB="1")
    assert not any(c.startswith(("rollout", "exec")) for c in calls), calls


# A stand-in for kubectl, for sync-project-studies (FLIP#1678): every call is logged to $CALLS, `get` finds a pod,
# and `exec` runs data-access-api's listing here, against $COHORT_SNAPSHOT_DIR.
STUB_STUDIES_KUBECTL = r"""#!/bin/sh
echo "$*" >> "$CALLS"
case "$*" in
  get*) echo pod/x ;;
  *"-c fl-client"*) echo '{"studies": {}}' ;;
  exec*) while [ "$1" != "--" ]; do shift; done; shift; exec "$@" ;;
  *"apply -f -"*) cat > /dev/null ;;
  *) echo "kind: ConfigMap" ;;
esac
"""


def _sync_project_studies(tmp_path: Path, snapshot_dir: Path, fails: bool) -> list[str]:
    stub = tmp_path / "bin" / "kubectl"
    stub.parent.mkdir()
    stub.write_text(STUB_STUDIES_KUBECTL)
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    env = {"PATH": f"{stub.parent}:{os.environ['PATH']}", "CALLS": str(calls), "COHORT_SNAPSHOT_DIR": str(snapshot_dir)}
    result = subprocess.run(
        ["make", "-C", str(CHART_DIR), "sync-project-studies"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={**os.environ, **env},
    )
    assert (result.returncode != 0) == fails, result.stdout + result.stderr
    return calls.read_text().splitlines()


def test_sync_project_studies_gives_each_approved_project_its_entry(tmp_path):
    project = "8b2e9d6e-5a53-4f2e-9c37-2c8f4f0f2d11"
    (tmp_path / "snapshots" / project).mkdir(parents=True)
    (tmp_path / "snapshots" / project / "membership.json").write_text("{}")

    calls = _sync_project_studies(tmp_path, tmp_path / "snapshots", fails=False)

    assert any("flip.nvflare.project_studies" in c and c.endswith(project) for c in calls), calls
    assert any(c.startswith("create configmap") for c in calls), calls


@pytest.mark.parametrize("folder", ["empty", "missing"])
def test_sync_project_studies_never_replaces_the_file_when_it_finds_no_project(tmp_path, folder):
    """An empty or unmounted snapshot folder would otherwise remove every project's entry, and report success."""
    snapshot_dir = tmp_path / folder
    if folder == "empty":
        snapshot_dir.mkdir()

    calls = _sync_project_studies(tmp_path, snapshot_dir, fails=True)

    assert not any("project_studies" in c or "configmap" in c for c in calls), calls


def test_a_first_deploy_mounts_the_kit_under_the_kits_data_root(tmp_path):
    """No release yet, so nothing is kept: the kit path is fl-kit/ under FLIP_DATA_ROOT (FLIP#2113), where
    stage-kit with the same KIT put it."""
    out = subprocess.run(
        [
            "make",
            "-n",
            "-C",
            str(CHART_DIR),
            "deploy",
            "KIT=ABC",
            "HUB=stag",
            f"KIT_FILE={_kit(tmp_path, 'FLIP_DATA_ROOT=/data/flip/ABC-stag')}",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.replace("\\\n", " ")
    install = next(row for row in out.splitlines() if "upgrade --install" in row)
    assert "--set flClient.kitHostPath=/data/flip/ABC-stag/fl-kit" in install, install
    assert '--kit-path "/data/flip/ABC-stag/fl-kit"' in out, out


# A kubectl that serves one Secret-driver release record from $RECORDS (or none) and logs every call.
STUB_RELEASE_KUBECTL = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CALLS"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if "get" in args:
    kind = args[args.index("get") + 1]
    items = json.load(open(os.environ["RECORDS"])) if kind == "secrets" and os.environ.get("RECORDS") else []
    print(json.dumps({"items": items}))
    sys.exit(0)
sys.exit(3)  # any write
"""


def _migrate_release(tmp_path: Path, records: list | None, *make_args: str) -> tuple[subprocess.CompletedProcess, list]:
    stub = tmp_path / "bin" / "kubectl"
    stub.parent.mkdir()
    stub.write_text(STUB_RELEASE_KUBECTL)
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    env = {**os.environ, "PATH": f"{stub.parent}:{os.environ['PATH']}", "CALLS": str(calls)}
    if records is not None:
        items = []
        for rev, status in records:
            release = {"version": rev, "info": {"status": status}, "config": {}, "manifest": ""}
            payload = base64.b64encode(gzip.compress(json.dumps(release).encode())).decode()
            name = f"sh.helm.release.v1.trust-release.v{rev}"
            items.append(
                {
                    "metadata": {"name": name, "namespace": "flip-trust", "labels": {"owner": "helm"}},
                    "data": {"release": base64.b64encode(payload.encode()).decode()},
                }
            )
        (tmp_path / "records.json").write_text(json.dumps(items))
        env["RECORDS"] = str(tmp_path / "records.json")
    out = subprocess.run(
        ["make", "-s", "-C", str(CHART_DIR), "migrate-release-driver", *make_args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    return out, calls.read_text().splitlines()


def test_migrate_release_driver_is_a_plan_without_confirm(tmp_path):
    """FLIP#1997: on a live trust the target only reads unless CONFIRM=1."""
    out, calls = _migrate_release(tmp_path, [(1, "superseded"), (2, "deployed")], "KUBE_CONTEXT=gstt")
    assert out.returncode == 0, out.stderr
    assert "Plan only" in out.stdout
    assert calls
    assert all(c.startswith("--context gstt -n flip-trust get ") for c in calls), calls


def test_migrate_release_driver_fails_the_make_run_when_it_refuses(tmp_path):
    out, calls = _migrate_release(tmp_path, [(1, "pending-upgrade")], "CONFIRM=1")
    assert out.returncode != 0
    assert "in flight" in out.stderr
    assert all(" get " in f" {c} " for c in calls), calls


def test_migrate_release_driver_with_no_release_fails(tmp_path):
    out, _ = _migrate_release(tmp_path, None, "CONFIRM=1")
    assert out.returncode != 0
    assert "no release named trust-release" in out.stderr


def _chart_make(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "-C", str(CHART_DIR), *args], capture_output=True, text=True, input=stdin, timeout=60
    )


def test_the_repo_root_verb_runs_the_same_recipe():
    """It called the plain `deploy`, which drops KIT: no per-trust override and no key patch."""
    out = subprocess.run(
        ["make", "-n", "-C", str(CHART_DIR.parents[2]), "deploy-trust-k8s", "KIT=ABC", "HUB=stag"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    assert out.index("--no-apply-secret") < out.index("helm upgrade --install"), out


def test_help_names_each_target():
    """Every line named the file, not the target: grep prefixes its matches when given two makefiles."""
    out = _chart_make("help").stdout
    assert "deploy-trust-k8s" in out
    assert "stage-kit" in out
    assert "Makefile" not in out, out


def test_undeploy_asks_before_it_removes_the_release():
    """It was a bare `helm uninstall` on whatever context was current."""
    refused = _chart_make("undeploy", "HELM=echo helm", stdin="no\n")
    assert refused.returncode != 0
    assert "Nothing removed." in refused.stdout
    assert "helm uninstall" not in refused.stdout
    for agreed in (
        _chart_make("undeploy", "HELM=echo helm", stdin="yes\n"),
        _chart_make("undeploy", "HELM=echo helm", "YES=1"),
    ):
        assert agreed.returncode == 0, agreed.stdout + agreed.stderr
        assert "helm uninstall trust-release --namespace flip-trust" in agreed.stdout


# FLIP#2475: the targets that read the live release take no kit, so the Makefile asks the cluster which Helm
# driver recorded it. A kubectl that lists one release record per store named in $STORES, and a helm that logs
# the driver it was run with and finds no release.
STUB_DRIVER_KUBECTL = """#!/bin/sh
echo "kubectl $*" >> "$CALLS"
case " $* " in
  *" get secrets "*) kind=secret ;;
  *" get configmaps "*) kind=configmap ;;
  *) exit 0 ;;
esac
case " $STORES " in *" $kind "*) echo sh.helm.release.v1.trust-release.v4 ;; esac
"""
STUB_DRIVER_HELM = """#!/bin/sh
echo "helm driver=${HELM_DRIVER:-unset} $*" >> "$CALLS"
echo "Error: release: not found" >&2
exit 1
"""


def _driver_make(tmp_path: Path, stores: str, *make_args: str, **env: str) -> tuple[subprocess.CompletedProcess, list]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name, body in (("kubectl", STUB_DRIVER_KUBECTL), ("helm", STUB_DRIVER_HELM)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    base = {k: v for k, v in os.environ.items() if k not in {"HELM_DRIVER", "AUTO_UPGRADE", "KIT", "MAKEFLAGS"}}
    out = subprocess.run(
        ["make", "-C", str(CHART_DIR), *make_args, f"SELFTEST_OUT={tmp_path / 'out'}"],
        capture_output=True,
        text=True,
        env={**base, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CALLS": str(calls), "STORES": stores, **env},
        timeout=120,
    )
    return out, calls.read_text().splitlines()


@pytest.mark.parametrize("store", ["configmap", "secret"])
@pytest.mark.parametrize(
    ("target", "helm_call"), [("selftest", "get values trust-release"), ("list", "list"), ("status", "status")]
)
def test_a_kitless_target_finds_the_release_in_whichever_store_recorded_it(tmp_path, store, target, helm_call):
    """An auto-upgrade trust records its release in ConfigMaps; without KIT or AUTO_UPGRADE=1 helm looked in
    Secrets and the self-test stopped at "no release" (seen on L045)."""
    _, calls = _driver_make(tmp_path, store, target)

    helm = [c for c in calls if c.startswith("helm ") and helm_call in c]
    assert helm, calls
    assert all(c.startswith(f"helm driver={store} ") for c in helm), helm


def test_a_kitless_target_with_no_release_leaves_the_driver_alone(tmp_path):
    _, calls = _driver_make(tmp_path, "", "list")
    assert [c for c in calls if c.startswith("helm ")] == ["helm driver=unset list --namespace flip-trust"], calls


@pytest.mark.parametrize(
    ("make_args", "env", "driver"),
    [(["AUTO_UPGRADE=1"], {}, "configmap"), ([], {"HELM_DRIVER": "configmap"}, "configmap")],
)
def test_a_driver_the_operator_named_is_not_second_guessed(tmp_path, make_args, env, driver):
    _, calls = _driver_make(tmp_path, "secret", "list", *make_args, **env)
    assert [c for c in calls if c.startswith("helm ")] == [f"helm driver={driver} list --namespace flip-trust"], calls
    assert not any("owner=helm" in c for c in calls), calls


def test_a_deploy_never_takes_its_driver_from_the_cluster(tmp_path):
    """Preflight refuses a deploy whose driver cannot see the live release; a detected driver would always see it."""
    _, calls = _driver_make(tmp_path, "configmap", "-n", "deploy-release")
    assert not any("owner=helm" in c for c in calls), calls


def test_the_self_test_repeats_what_helm_said(tmp_path):
    out, _ = _driver_make(tmp_path, "", "selftest")
    assert out.returncode != 0
    assert "no release trust-release in flip-trust (helm get values failed: Error: release: not found)" in out.stderr


def test_undeploy_refuses_a_release_recorded_in_both_stores(tmp_path):
    """helm would remove the record its driver sees and leave the other behind."""
    out, calls = _driver_make(tmp_path, "secret configmap", "undeploy", "YES=1")
    assert out.returncode != 0
    assert "recorded in both Secrets and ConfigMaps" in out.stdout
    assert not any("uninstall" in c for c in calls), calls

    out, calls = _driver_make(tmp_path / "named", "secret configmap", "undeploy", "YES=1", "HELM_DRIVER=secret")
    assert "helm driver=secret uninstall trust-release --namespace flip-trust" in calls, out.stdout + out.stderr
