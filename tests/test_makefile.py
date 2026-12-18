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
"""The root Makefile's site upgrade verb is gated and data-safe (FLIP#1204), the hub-only
bring-up creates every network it needs (FLIP#1344), and the targets that drive the hub compose
project refuse one that another checkout created (FLIP#1227).

`make upgrade-onprem-trust` must run the readiness checklist and then reach the trust-level
upgrade, never the first-install steps (`ensure-seeded` seeds an empty OMOP / Orthanc, `xnat-reset`
wipes the XNAT archive and database).

Usage:
    python3 tests/test_makefile.py
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_dry_run import KIT as DRY_RUN_KIT  # noqa: E402
from make_dry_run import REPO, assert_data_safe, dry_run, kit_with, main, run_target  # noqa: E402

HUB_ONLY_SERVICES = {"flip-db", "flip-api"}  # what `make central-hub` starts (flip-api/Makefile `up`)


def hub_only_networks() -> set[str]:
    """The unprefixed names of the external networks HUB_ONLY_SERVICES join in the dev compose.

    Read from the file rather than listed here, so a network added to either service fails the
    test instead of breaking `make central-hub` on a fresh host again. Line-based: the root tests
    are stdlib-only (no PyYAML on the runner).
    """
    keys: set[str] = set()
    names: dict[str, str] = {}
    section = entry = None
    in_networks = False
    for line in (REPO / "deploy" / "compose" / "compose.development.yml").read_text().splitlines():
        if top := re.match(r"^([\w-]+):", line):
            section, entry = top[1], None
        elif key := re.match(r"^  ([\w-]+):\s*$", line):
            entry, in_networks = key[1], False
        elif section == "services" and entry in HUB_ONLY_SERVICES:
            if re.match(r"^    networks:\s*$", line):
                in_networks = True
            elif in_networks and (item := re.match(r"^      - ([\w-]+)", line)):
                keys.add(item[1])
            elif re.match(r"^    \S", line):
                in_networks = False
        elif section == "networks" and (name := re.match(r"^    name: \$\{FLIP_INSTANCE:[^}]*\}(\S+)", line)):
            names[entry] = name[1]
    return {names[key] for key in keys}


def repo_built_services(compose: str) -> dict[str, str]:
    """Each dev-compose service that runs a repo-built image, mapped to its service block.

    `ghcr.io/londonaicentre/mirror/` holds digest-pinned copies of third-party images (FLIP#1721): not
    built here, and nothing to re-pull.
    """
    blocks = re.findall(r"^  ([\w-]+):\n((?:(?:    .*)?\n)+)", (REPO / compose).read_text(), re.MULTILINE)
    return {
        name: body
        for name, body in blocks
        if re.search(r"^    image: (?:ghcr\.io/londonaicentre/(?!mirror/)|\$\{DOCKER_REGISTRY\})", body, re.MULTILINE)
    }


class BuildTrue(unittest.TestCase):
    """`make up BUILD=true` (`--build --pull missing`) rebuilds only services with a build: block."""

    def test_every_repo_built_dev_service_pulls_by_default_and_builds_on_build_true(self):
        services = {
            **repo_built_services("deploy/compose/compose.development.yml"),
            **repo_built_services("trust/deploy/compose/compose_trust.development.yml"),
        }
        assert {"flip-api", "omop-db", "orthanc", "trust-api"} <= services.keys(), services.keys()
        for name, body in services.items():
            assert re.search(r"^    pull_policy: always$", body, re.MULTILINE), f"{name} lacks pull_policy: always"
            assert re.search(r"^    build:$", body, re.MULTILINE), f"{name} has no build: for BUILD=true"


class UpgradeOnpremTrust(unittest.TestCase):
    def test_upgrade_onprem_trust_is_gated_and_data_safe(self):
        out = dry_run("upgrade-onprem-trust", "TAG=v0.6.0", "YES=1", subdir=".")
        assert "onboard_onprem_trust.py" in out, out  # the readiness checklist gates it
        assert "site_upgrade.py plan" in out, out
        assert "--tag v0.6.0" in out, out
        assert "--yes" in out, out
        gate = next(line for line in out.splitlines() if "onboard_onprem_trust.py" in line)
        assert "--gate" in gate, gate  # the gate must not suggest up-onprem-trust
        assert "--kit-file" in gate, gate
        assert ".env.SCR.prod" in gate, gate
        assert "_upgrade-trust-apply" in out, out
        # XNAT's port guard runs before the plan rewrites the kit's tag: nothing changes on a refusal.
        assert out.index("bash scripts/xnat_check_ports.sh") < out.index("site_upgrade.py plan"), out
        assert_data_safe(out, "upgrade-onprem-trust")

    def test_a_relative_kit_file_reaches_the_xnat_sub_make_as_a_full_path(self):
        """A command-line KIT_FILE is passed on as typed, and trust/xnat would look for it in its own directory."""
        out = dry_run("upgrade-trust", "KIT_FILE=.env.SCR.prod", "YES=1")
        assert "XNAT_PORT='8198' XNAT_WEB_PORT='8199'" in out, f"the port guard did not read the kit's ports:\n{out}"
        for line in out.splitlines():
            if "-C xnat " in line and "KIT=SCR" in line:
                assert "KIT_FILE='/" in line, line

    def test_upgrade_trust_asks_the_gpu_driver_only_for_a_gpu_kit(self):
        """FLIP#2309: a GPU kit's guard runs before the plan pins the kit; SKIP_GPU_CHECK=1 skips it, =0 does not."""
        gpu_kit = kit_with("NUM_AVAILABLE_GPUS=0", "NUM_AVAILABLE_GPUS=1")
        for kit, extra, gated_off, skip in (
            (DRY_RUN_KIT, (), True, False),
            (gpu_kit, (), False, False),
            (gpu_kit, ("SKIP_GPU_CHECK=1",), False, True),
            (gpu_kit, ("SKIP_GPU_CHECK=0",), False, False),
        ):
            out = dry_run("upgrade-trust", "YES=1", *extra, kit=kit)
            guard = next(line for line in out.splitlines() if "gpu_driver.py --docker" in line)
            assert guard.startswith('[ -z "" ]') is gated_off, guard
            assert guard.rstrip().endswith("--skip") is skip, guard
            assert out.index("gpu_driver.py") < out.index("site_upgrade.py plan"), out


class UvScripts(unittest.TestCase):
    def test_every_script_a_makefile_starts_with_uv_run_carries_its_own_metadata(self):
        """Without a ``# /// script`` block, ``uv run --no-config x.py`` builds the root project and rewrites the
        tracked uv.lock first (FLIP#2309's guard did): on a host with no PyPI route the verb fails before x.py runs."""
        makefiles = subprocess.run(
            ["git", "ls-files", "*Makefile", "*.mk"], cwd=REPO, capture_output=True, text=True, check=True
        ).stdout.split()
        found = 0
        for makefile in makefiles:
            text = (REPO / makefile).read_text()
            for script in re.findall(r"uv run --no-config\s+((?:\$\([A-Z_]+\)/?)?[\w./-]+\.py)", text):
                found += 1
                relative = re.sub(r"^\$\((REPO_ROOT|CURDIR|CHART_DIR)\)/?", "", script)
                base = REPO if script.startswith("$(REPO_ROOT)") else (REPO / makefile).parent
                path = base / relative
                assert path.is_file(), f"{makefile}: {script} not found at {path}"
                assert "# /// script" in path.read_text(), f"{makefile} uv-runs {script}, which has no metadata"
        assert found, "no uv run --no-config script found: the pattern no longer matches the Makefiles"


class CheckOnpremTrust(unittest.TestCase):
    """The running-stack check (FLIP#1449): what the new targets run, and that a failed check never fails a verb."""

    def test_check_node_checks_this_kits_own_stack_as_a_site(self):
        out = dry_run("check-node")
        line = next(line for line in out.splitlines() if "check_node.py" in line)
        for expected in (
            "--site",
            "--backend",
            "--project",
            "--xnat-stack",
            "--kit-file '/",
            ".env.SCR.prod",
            "--out '/",
        ):
            assert expected in out[out.index(line) :], f"{expected} missing from:\n{out}"

    def test_the_drift_row_is_given_what_up_trust_would_render(self):
        """The declared hashes come from the compose files and variables up-trust uses (FLIP#2078)."""
        out = dry_run("check-node")
        declared = dry_run("_declared-hashes")  # the self-test's drift row, on the stack it has just started
        up = dry_run("up-trust")
        started = next(line for line in up.splitlines() if " up -d" in line and "docker compose" in line)
        for flag in re.findall(r"-f \S+|-p \S+", started):
            assert flag in out, f"check-node renders without {flag}:\n{out}"
            assert flag in declared, f"_declared-hashes renders without {flag}:\n{declared}"
        assert "config --hash '*'" in declared, declared
        assert "--declared-hashes /dev/stdin" in out, out
        assert "2>/dev/null" not in out, "compose's own complaints explain a hash that cannot be computed"

    def test_check_node_refuses_a_kit_that_is_not_there(self):
        """An empty kit would read as "sample data on" and send a study into a site's own XNAT."""
        result = run_target("check-node", "KIT=NOPE", dry=False)
        assert result.returncode != 0, result.stdout
        assert "not found" in result.stdout + result.stderr
        assert "check_node.py" not in result.stdout

    def test_both_verbs_end_with_the_check_and_survive_its_failure(self):
        for target, extra in (("up-onprem-trust", ()), ("upgrade-onprem-trust", ("TAG=v0.6.0", "YES=1"))):
            out = dry_run(target, *extra, subdir=".")
            lines = [line for line in out.splitlines() if "check-onprem-trust" in line]
            assert lines, f"{target} does not run the check:\n{out}"
            assert "|| echo" in lines[-1], lines[-1]
            assert "make check-onprem-trust KIT=SCR" in lines[-1], "the hint names the command to re-run"

    def test_the_standalone_check_fails_when_the_check_does(self):
        out = dry_run("check-onprem-trust", subdir=".")
        line = next(line for line in out.splitlines() if "check-node" in line)
        assert "|| echo" not in line, line


class HostDirsArePreparedNotEscalated(unittest.TestCase):
    """A deployed bring-up checks bind-mount ownership and never escalates to set it: that is
    prepare-host-dirs, run once as root by whoever prepares the host (FLIP#1723)."""

    def test_deployed_up_trust_runs_no_root_container_and_names_the_remedy(self):
        out = dry_run("up-trust")
        assert not re.search(r"busybox:1\.36@sha256:[0-9a-f]{64} chown", out), out
        assert "make -C trust prepare-host-dirs KIT=SCR HUB=prod" in out, out

    def test_prepare_host_dirs_creates_every_mount_source(self):
        out = dry_run("prepare-host-dirs")
        for needle in ('pacs="/nonexistent/orthanc"', 'base="/nonexistent/images"', "cohort-snapshots/trust-9"):
            assert needle in out, (needle, out)
        assert "xnat-prepare-dirs KIT=SCR HUB=prod" in out, out
        assert "chown 1001:1001 /nonexistent/xnat /nonexistent/xnat/xnat-data" in out, out
        assert "rm -rf" not in out, out
        # The images base goes to imaging-api's uid whoever created it (an operator-owned base would hand
        # its owner to the net dirs, which imaging-api then cannot write); xnat-db-data is Postgres's own
        # after its first boot, so it is created and never re-owned (FLIP#1731 review).
        assert '= "1000" ] || chown 1000:1000 "$base"' in out, out
        xnat_chown = next(line for line in out.splitlines() if "chown 1001:1001 /nonexistent/xnat " in line)
        assert "xnat-db-data" not in xnat_chown, xnat_chown

    def test_prepare_host_dirs_follows_the_kits_flip_uid(self):
        """A kit's FLIP_UID:FLIP_GID is who every bind-mount writer runs as, so it is who owns the dirs;
        FLIP_GID alone unset follows FLIP_UID (FLIP#1731)."""
        out = dry_run("prepare-host-dirs", kit=DRY_RUN_KIT + "FLIP_UID=4242\nFLIP_GID=4243\n")
        for needle in (
            'chown 4242:4243 "$base"',  # the images base, then its net dirs
            'owner="4242:4243"; mode=755',
            "chown 4242:4243 /nonexistent/xnat /nonexistent/xnat/xnat-data",
            'dir="/opt/flip/cohort-snapshots/trust-9"; owner="4242:4243"',
            'chown 4242:4243 "$pacs"',
            'chown 4242:4243 "$omop"',  # omop-db runs as that uid too, so its dir must be its
        ):
            assert needle in out, (needle, out)
        for image_user in ("chown 999:999", "chown 1001:1001", 'owner="1000:1000"'):
            assert image_user not in out, (image_user, out)
        out = dry_run("prepare-host-dirs", kit=DRY_RUN_KIT + "FLIP_UID=4242\n")
        assert 'owner="4242:4242"; mode=755' in out, out

    def test_prepare_host_dirs_refuses_a_non_root_user(self):
        if os.getuid() == 0:
            self.skipTest("running as root")
        result = run_target("prepare-host-dirs")
        assert result.returncode != 0, result.stdout
        assert "needs root" in result.stdout, result.stdout


class RestartFlFleetProxies(unittest.TestCase):
    """restart-fl's server step carries Flower's fleet proxies, and drops them on NVFLARE (FLIP#1517).

    On Flower a trust dials ``fl-server-net-<N>`` on ``fl-net-<N>``, which is the proxy's alias
    there: a switch that restarts the servers alone leaves no trust able to reach the SuperLink.
    On NVFLARE a proxy left over from a Flower run still answers to that alias and takes a share
    of the clients' connections, so the step removes orphans as ``up`` and ``down`` do.
    """

    @staticmethod
    def _server_step(backend: str) -> str:
        out = dry_run("restart-fl", f"FL_BACKEND={backend}", "ALLOW_FOREIGN_PROJECT=1", subdir=".")
        return next(line for line in out.splitlines() if " up " in line and "fl-server-net-1" in line)

    def test_flower_restarts_the_proxies_with_the_servers(self):
        step = self._server_step("flower")
        for n in (1, 2):
            for svc in ("fl-server-net", "fl-fleet-proxy-net", "fl-runtime-proxy-net", "fl-serverapp-net"):
                assert f"{svc}-{n}" in step.split(), step
        assert "--remove-orphans" in step, step

    def test_nvflare_drops_leftover_proxies(self):
        step = self._server_step("nvflare")
        for svc in ("fl-fleet-proxy", "fl-runtime-proxy", "fl-serverapp"):
            assert svc not in step, step
        assert "--remove-orphans" in step, step


class RestartFlChecksTheKit(unittest.TestCase):
    """restart-fl checks the backend's kit before step 1 removes every FL client (FLIP#2047).

    ``make restart-fl FL_BACKEND=flower`` on a tree provisioned for NVFLARE alone otherwise stops the
    clients and then starts the servers on bind sources that are not there.
    """

    def test_the_check_runs_before_anything_stops(self):
        for backend in ("flower", "nvflare"):
            with self.subTest(backend=backend):
                lines = dry_run(
                    "restart-fl", f"FL_BACKEND={backend}", "ALLOW_FOREIGN_PROJECT=1", subdir="."
                ).splitlines()
                check = next(i for i, line in enumerate(lines) if "scripts/check-fl-provisioned.sh" in line)
                assert f"FL_BACKEND='{backend}'" in lines[check - 1] + lines[check], lines[check - 1 : check + 1]
                assert check < next(i for i, line in enumerate(lines) if "down-fl-clients" in line), lines


class RestartNoTrustIsFlipApiAlone(unittest.TestCase):
    """restart-no-trust recreates the flip-api container and nothing else (FLIP#2047).

    It used to forward to flip-api/Makefile's ``restart``, which names the hub project with the
    common compose file alone: ``--remove-orphans`` then removed every FL overlay service, and
    flip-db went down and came back with flip-api.
    """

    def test_it_names_only_flip_api_on_the_full_project(self):
        for backend in ("flower", "nvflare"):
            with self.subTest(backend=backend):
                out = dry_run(
                    "restart-no-trust",
                    "HUB=",
                    f"FL_BACKEND={backend}",
                    "ALLOW_FOREIGN_PROJECT=1",
                    subdir=".",
                )
                assert "-C flip-api" not in out, out
                compose = [line for line in out.splitlines() if "docker compose -p deploy " in line]
                removed, started = compose  # exactly two compose commands
                for line in compose:
                    assert f"-f deploy/compose/compose.development.{backend}.yml" in line, line
                    assert line.split()[-1] == "flip-api", line
                    assert "--remove-orphans" not in line, line
                    assert "flip-db" not in line, line
                assert " rm -fsv " in removed, removed
                # Without --no-deps, so compose starts a stopped dependency and waits on it.
                assert " up -d --no-recreate " in started, started
                assert "--no-deps" not in started, started


class CleanAsks(unittest.TestCase):
    """`make clean` ends in `docker system prune -f`, which prunes the whole host, so it asks first (FLIP#2320)."""

    def run_clean(self, *extra: str, answer: str) -> tuple[int, str, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp).resolve() / "docker"
            docker.write_text('#!/bin/sh\ncase "$1" in ps) ;; *) echo "CALLED docker $*";; esac\n')
            docker.chmod(0o755)
            result = run_target(
                "clean", *extra, subdir=".", hub="", stdin=answer, env={"PATH": f"{docker.parent}:{os.environ['PATH']}"}
            )
            calls = [line for line in result.stdout.splitlines() if line.startswith("CALLED ")]
            return result.returncode, result.stdout + result.stderr, calls

    def test_anything_but_yes_removes_nothing(self):
        for answer in ("", "no\n", "Y\n"):
            with self.subTest(answer=answer):
                code, out, calls = self.run_clean(answer=answer)
                assert code != 0, out
                assert "Nothing removed." in out, out
                assert calls == [], calls

    def test_yes_or_yes_1_removes_the_stack_then_prunes(self):
        for extra, answer in (((), "yes\n"), (("YES=1",), "")):
            with self.subTest(extra=extra):
                code, out, calls = self.run_clean(*extra, answer=answer)
                assert code == 0, out
                assert calls[0].startswith("CALLED docker compose -p deploy "), calls
                assert calls[0].endswith(" down --rmi local"), calls
                assert calls[-1] == "CALLED docker system prune -f", calls


# The data directories the scratch kit names, by kit key, plus the two the hub keeps.
TRUST_DATA_KEYS = ("OMOP_DATA_DIR", "ORTHANC_STORAGE_DIR", "XNAT_DATA_DIR", "BASE_IMAGES_DOWNLOAD_DIR")


class ResetDeletesTheStacksData(unittest.TestCase):
    """`make reset` stops the dev stack and deletes what it stored, hub and trusts, with no sudo (FLIP#2493)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.dirs = {key: self.tmp / key.lower() for key in (*TRUST_DATA_KEYS, "SNAPSHOTS", "STORE", "JOBS")}
        for path in self.dirs.values():
            path.mkdir()
            (path / "data").write_text("x")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text('#!/bin/sh\ncase "$1" in ps) ;; *) echo "CALLED docker $*";; esac\n')
        (bin_dir / "uv").write_text("#!/bin/sh\n")  # generate-keycloak-secrets, which `down` runs too
        for stub in bin_dir.iterdir():
            stub.chmod(0o755)
        self.path = f"{bin_dir}:{os.environ['PATH']}"

    def kit(self, **overrides: str) -> str:
        kit = DRY_RUN_KIT
        for key in TRUST_DATA_KEYS:
            kit = re.sub(rf"^{key}=.*$", f"{key}={overrides.get(key, self.dirs[key])}", kit, count=1, flags=re.M)
        return kit + f"COHORT_SNAPSHOT_STORAGE_DIR={self.dirs['SNAPSHOTS']}\n"

    def reset(self, *extra: str, answer: str = "", hub: str = "", kit: str | None = None) -> tuple[int, str, list[str]]:
        result = run_target(
            "reset",
            f"OBJECT_STORE_DIR={self.dirs['STORE']}",
            f"FL_JOBS_DIR={self.dirs['JOBS']}",
            *extra,
            subdir=".",
            hub=hub,
            kit=kit or self.kit(),
            stdin=answer,
            env={"PATH": self.path},
        )
        calls = [line for line in result.stdout.splitlines() if line.startswith("CALLED ")]
        return result.returncode, result.stdout + result.stderr, calls

    def left(self) -> list[str]:
        return sorted(key for key, path in self.dirs.items() if path.exists())

    def test_anything_but_yes_deletes_nothing(self):
        for answer in ("", "no\n", "Y\n"):
            with self.subTest(answer=answer):
                code, out, calls = self.reset(answer=answer)
                assert code != 0, out
                assert "Nothing removed." in out, out
                assert calls == [], calls
                assert self.left() == sorted(self.dirs), out

    def test_yes_stops_every_project_with_its_volumes_and_deletes_the_data(self):
        code, out, calls = self.reset("YES=1")
        assert code == 0, out
        assert self.left() == [], out
        downs = [call for call in calls if " down " in call or call.endswith(" down")]
        assert all("--volumes" in call for call in downs), downs
        trust, xnat, hub = downs  # the trust, its XNAT, then the hub
        assert " -p trust9 down " in trust, trust
        assert " -p xnat9 down " in xnat, xnat
        assert hub.startswith("CALLED docker compose -p deploy "), hub

    def test_a_deployed_hub_is_refused(self):
        code, out, calls = self.reset("YES=1", hub="stag")
        assert code != 0, out
        assert "deployed hub" in out, out
        assert calls == [], calls
        assert self.left() == sorted(self.dirs), out

    def test_a_data_dir_holding_the_checkout_is_refused_before_the_hub_is_touched(self):
        code, out, calls = self.reset("YES=1", kit=self.kit(OMOP_DATA_DIR=".."))
        assert code != 0, out
        assert "the checkout is in it" in out, out
        assert not any(call.startswith("CALLED docker compose -p deploy ") for call in calls), calls
        assert {"STORE", "JOBS"} <= set(self.left()), out

    def test_data_another_stacks_container_mounts_is_refused(self):
        # A second FLIP_INSTANCE in this checkout shares the kits' data directories: its reset must not
        # delete the data the default stack's still-running OMOP database holds.
        (self.tmp / "bin" / "docker").write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  "ps -aq") echo c1 ;;  # the guard\'s list of every container\n'
            "  ps*) ;;\n"
            f'  inspect*) echo "/trust1-omop-db-1 {self.dirs["OMOP_DATA_DIR"]}/db_data" ;;\n'
            '  *) echo "CALLED docker $*" ;;\n'
            "esac\n"
        )
        code, out, _ = self.reset("YES=1")
        assert code != 0, out
        assert "container /trust1-omop-db-1 mounts it" in out, out
        assert "OMOP_DATA_DIR" in self.left(), out


class UiPathsAreMadeFirst(unittest.TestCase):
    """The dev UI runs as root on a bind mount, so make creates what it writes there first (FLIP#2493)."""

    def test_the_paths_are_made_before_the_ui_starts(self):
        for target in ("ui", "up-no-trust"):
            with self.subTest(target=target):
                result = run_target(target, "ALLOW_FOREIGN_PROJECT=1", subdir=".", hub="", dry=True)
                lines = result.stdout.splitlines()
                mkdir = "mkdir -p flip-ui/node_modules flip-ui/public/js"
                made = next(i for i, line in enumerate(lines) if mkdir in line)
                started = next(i for i, line in enumerate(lines) if " up --remove-orphans -d" in line)
                assert made < started, result.stdout
                assert ": > flip-ui/public/js/window.js" in lines[made], lines[made]

    def test_the_ui_one_shots_make_them_first(self):
        # The same root container runs the unit tests (from `make unit_test`), a shell and npm install.
        for target in ("unit_test", "shell", "npm-install"):
            with self.subTest(target=target):
                result = subprocess.run(
                    ["make", "-n", "-C", str(REPO / "flip-ui"), target], capture_output=True, text=True, timeout=60
                )
                lines = result.stdout.splitlines()
                made = next(i for i, line in enumerate(lines) if "mkdir -p node_modules public/js coverage" in line)
                ran = next(i for i, line in enumerate(lines) if " run " in line and " flip-ui " in line)
                assert made < ran, result.stdout

    def test_a_deployed_hub_makes_none(self):
        result = run_target("up-no-trust", "ALLOW_FOREIGN_PROJECT=1", subdir=".", hub="stag", dry=True)
        assert "flip-ui/node_modules" not in result.stdout, result.stdout


class EveryRootVerbIsInAHelp(unittest.TestCase):
    """A root target is listed by `make help` or `make help-dev` (FLIP#2322); `_`-prefixed ones are internal."""

    def test_every_root_target_is_listed(self):
        makefile = (REPO / "Makefile").read_text()
        targets = dict.fromkeys(re.findall(r"^([a-zA-Z0-9][a-zA-Z0-9_-]*)\s*:(?!=)", makefile, re.MULTILINE))
        env = {k: v for k, v in os.environ.items() if k not in {"MAKEFLAGS", "HUB", "FLIP_INSTANCE", "FORCE"}}
        listed = subprocess.run(
            ["make", "-s", "-C", str(REPO), "help", "help-dev"], capture_output=True, text=True, check=True, env=env
        ).stdout
        # A verb is printed after `make `, after ` | ` in a row of alternatives, or as `(<verb>: ...)`; a word in a
        # description is not a listing.
        verbs = set(re.findall(r"(?:(?<![\w-])make |\| |\()([a-zA-Z0-9][\w-]*)", listed))
        missing = [t for t in targets if t not in verbs and t != "help"]
        assert not missing, f"in neither make help nor make help-dev: {missing}"


SERVICE_MAKEFILES = (
    "fl-services/flower",
    "fl-services/flower/fl-api-flower",
    "fl-services/nvflare",
    "fl-services/nvflare/fl-api-base",
    "flip-api",
    "flip-ui",
    "flip-utils",
    "trust/data-access-api",
    "trust/imaging-api",
    "trust/omop-db",
    "trust/orthanc",
    "trust/trust-api",
)


class ServiceMakefilesDescribeTheirTargets(unittest.TestCase):
    """Each service Makefile's `make help` lists its `## `-described targets (FLIP#2323)."""

    def test_help_lists_every_described_target(self):
        env = {**os.environ, "MAIN_ENV_FILE": ".env.help-probe"}
        env.pop("HUB", None)
        for directory in SERVICE_MAKEFILES:
            with self.subTest(directory=directory):
                makefile = (REPO / directory / "Makefile").read_text()
                described = set(re.findall(r"^([a-zA-Z0-9_-]+):.*## ", makefile, re.MULTILINE))
                out = subprocess.run(
                    ["make", "-s", "-C", str(REPO / directory), "help"], capture_output=True, text=True, env=env
                )
                assert out.returncode == 0, out.stdout + out.stderr
                listed = set(re.findall(r"^  make (\S+) ", out.stdout, re.MULTILINE))
                assert listed == described, (directory, described ^ listed)

    def test_the_deprecated_tls_shortcut_runs_provision(self):
        env = {**os.environ, "MAIN_ENV_FILE": ".env.help-probe"}
        env.pop("HUB", None)
        out = subprocess.run(
            ["make", "-n", "-C", str(REPO / "fl-services/flower"), "generate-tls-certificates-net-1"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert out.returncode == 0, out.stdout + out.stderr
        assert "is now: make provision NET_NUMBER=1" in out.stdout, out.stdout
        assert "generate-tls-certificates.sh net-1" in out.stdout, out.stdout

    def test_flip_utils_answers_to_unit_test(self):
        out = subprocess.run(
            ["make", "-n", "-C", str(REPO / "flip-utils"), "unit_test"], capture_output=True, text=True
        )
        assert out.returncode == 0, out.stdout + out.stderr
        assert "pytest" in out.stdout, out.stdout


class HubScratchVolumes(unittest.TestCase):
    """restart-fl and down remove a hub container's anonymous volumes with it (FLIP#1795).

    The hub images declare the paths they write as volumes. A recreate in place hands the new
    container its predecessor's, so the FLARE server restarts on an old job store, or after a backend
    switch on the other backend's ``/tmp``; ``down`` and ``up --renew-anon-volumes`` leave them
    dangling on the host. ``rm -fsv`` is the one that takes them with the container.
    """

    @staticmethod
    def _hub_compose_lines(target: str) -> list[str]:
        out = dry_run(target, "FL_BACKEND=flower", "ALLOW_FOREIGN_PROJECT=1", subdir=".")
        return [line for line in out.splitlines() if "docker compose -p deploy " in line]

    def test_restart_fl_removes_each_service_before_starting_it(self):
        lines = self._hub_compose_lines("restart-fl")
        assert not any("--force-recreate" in line for line in lines), lines
        for svc in ("flip-api", "fl-api-net-1", "fl-server-net-1", "fl-serverapp-net-1", "fl-runtime-proxy-net-1"):
            removed = next(i for i, line in enumerate(lines) if " rm -fsv " in line and svc in line.split())
            started = next(i for i, line in enumerate(lines) if " up " in line and svc in line.split())
            assert removed < started, lines

    def test_down_removes_them_before_the_project(self):
        lines = self._hub_compose_lines("down")
        removed = next(i for i, line in enumerate(lines) if " rm -fsv " in line)
        for svc in ("flip-api", "fl-api-net-1", "fl-api-net-2", "fl-server-net-1", "fl-fleet-proxy-net-2"):
            assert svc in lines[removed].split(), lines[removed]
        assert removed < next(i for i, line in enumerate(lines) if " down " in line), lines


class CentralHubNetworks(unittest.TestCase):
    def test_the_compose_file_is_still_parsed(self):
        assert "deploy_central-hub-network" in hub_only_networks(), hub_only_networks()

    def test_create_networks_centralhub_creates_every_hub_only_network(self):
        """`make central-hub` on a fresh host must not need the trust Makefile's `create-networks`."""
        for instance in ("", "kc"):
            out = dry_run("create-networks-centralhub", f"FLIP_INSTANCE={instance}", subdir=".")
            for network in hub_only_networks():
                name = f"{instance}-{network}" if instance else network
                assert f"docker network create --driver bridge {name}" in out, f"{name}:\n{out}"

    def test_remove_networks_removes_them(self):
        out = dry_run("remove-networks", "FLIP_INSTANCE=kc", subdir=".")
        for network in hub_only_networks():
            assert f"kc-{network}" in out, f"kc-{network}:\n{out}"

    def test_stopping_a_named_instance_gives_its_networks_back(self):
        """A host has room for about 30 bridge networks, and each instance takes six."""
        out = dry_run("down", "FLIP_INSTANCE=kc", subdir=".")
        for network in hub_only_networks():
            assert re.search(rf"docker network rm .*kc-{network}", out), f"kc-{network}:\n{out}"

    def test_stopping_the_default_stack_keeps_its_networks(self):
        assert "docker network rm" not in dry_run("down", subdir=".")

    def test_a_failed_create_says_how_to_make_room(self):
        out = dry_run("create-networks-centralhub", subdir=".")
        assert "fully subnetted" in out, out
        assert "make remove-networks FLIP_INSTANCE=" in out, out


ENVIRONMENTS = (
    (None, "prod"),
    ("prod", "prod"),
    ("stag", "stag"),
)
#: Kit names before FLIP#1479, by the HUB that still finds them (env_mode.mk's kit_file).
OLD_KIT_NAMES = (
    ("prod", ".env.SITE.production"),
    ("prod", ".env.SITE.lza-prod"),
    ("stag", ".env.SITE.lza-stag"),
)
#: The smallest hub env file the AWS Makefile's parse-time guards accept (inert values).
AWS_STUB_ENV = {
    "AWS_PROFILE": "probe",
    "PROD_AWS_PROFILE": "probe",
    "FLARE_KIT_DATE": "00000000",
    "FLIP_MODEL_FILES_UPLOADS_BUCKET_NAME": "probe-uploads",
    "FLIP_FL_RESULTS_BUCKET_NAME": "probe-results",
    "FLIP_APP_BUNDLES_BUCKET_NAME": "probe-bundles",
    "AICENTRE_BUCKET_NAME": "probe-aicentre",
    "COGNITO_ADMIN_EMAIL": "admin@example.invalid",
    "COGNITO_RESEARCHER_EMAIL": "researcher@example.invalid",
    "FL_API_KEY": "probe",  # pragma: allowlist secret
    "MANAGE_DNS": "false",
}
AWS = "deploy/aws"
KIT = (
    "FL_BACKEND=nvflare\n"  # Synthetic kit values; no credentials.
    "FL_KIT_SLOT=Trust_9\n"
    "FL_KIT_SLOT_NUMBER=9\n"
    "NUM_AVAILABLE_GPUS=0\n"
    "XNAT_AETITLE=XNAT\n"
)


class MakeKitSelection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        for rel in (
            "Makefile",
            "deploy/env_mode.mk",
            "deploy/fl_backend.mk",
            "deploy/instance.mk",
            "deploy/aws/Makefile",
            "deploy/data_root.mk",
            "deploy/portable.mk",
            "flip-api/Makefile",  # register-trusts recurses into it to mint the XNAT credentials
            "trust/Makefile",
            "trust/deploy/helm/Makefile",
            "trust/xnat/Makefile",
            "trust/xnat/.env",
        ):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, target)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        uv = bin_dir / "uv"
        uv.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "with open(os.environ['ARGS_FILE'], 'w') as out: json.dump(sys.argv[1:], out)\n"
            "with open(os.environ['HUB_FILE'], 'w') as out: out.write(os.environ.get('HUB', 'unset'))\n"
            "sys.exit(bool(os.environ.get('UV_FAIL_ON')) and any(os.environ['UV_FAIL_ON'] in a for a in sys.argv))\n"
        )
        uv.chmod(0o755)
        self.args_file = self.root / "args.json"
        self.hub_file = self.root / "hub.txt"
        self.env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"PROD", "HUB", "KIT", "KIT_FILE", "MAKEFLAGS"}
        }
        self.env.update(
            PATH=f"{bin_dir}:{os.environ['PATH']}", ARGS_FILE=str(self.args_file), HUB_FILE=str(self.hub_file)
        )

    def make(self, target, *extra, dry=False, subdir="."):
        command = ["make", "--no-print-directory", *(["-n"] if dry else []), "-C", str(self.root / subdir), target]
        return subprocess.run(command + list(extra), env=self.env, capture_output=True, text=True, timeout=30)

    def run_make(self, target, hub=None, *extra, dry=False, subdir="."):
        hub_arg = [] if hub is None else [f"HUB={hub}"]
        result = self.make(target, "KIT=SITE", *hub_arg, *extra, dry=dry, subdir=subdir)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    def write_kits(self, *names):
        for name in names:
            (self.root / "trust" / name).write_text(KIT)

    def check_selected(self, expected, hub=None, *extra, subdir="."):
        output = self.run_make("onboard-onprem-trust", hub, *extra, subdir=subdir)
        args = json.loads(self.args_file.read_text())
        assert args[:4] == ["run", "--no-config", "deploy/scripts/onboard_onprem_trust.py", "SITE"], args
        assert Path(args[args.index("--kit-file") + 1]) == self.root / "trust" / expected, args
        assert self.hub_file.read_text() == (hub or ("" if subdir == "trust" else "prod"))
        return output

    def test_the_checklist_needs_a_kit_named(self):
        """It checked `Trust_2` when none was given; its sibling verbs refuse."""
        result = self.make("onboard-onprem-trust")
        assert result.returncode != 0, result.stdout
        assert "KIT=<CODE> is required" in result.stdout, result.stdout + result.stderr

    def test_a_kit_under_two_names_is_refused(self):
        """Only one of them holds the live kit; choosing either silently could deploy the stale one."""
        for hub, names in (
            (None, (".env.SITE", ".env.SITE.prod")),
            ("prod", (".env.SITE.production", ".env.SITE.lza-prod")),
            ("stag", (".env.SITE.lza-stag", ".env.SITE.stag")),
        ):
            with self.subTest(hub=hub, names=names):
                self.write_kits(*names)
                result = self.make("onboard-onprem-trust", "KIT=SITE", *([f"HUB={hub}"] if hub else []))
                assert result.returncode != 0, result.stdout
                assert all(name in result.stderr for name in names), result.stderr
                assert f"keep the live one as .env.SITE.{hub or 'prod'}" in result.stderr, result.stderr
                for name in names:
                    (self.root / "trust" / name).unlink()

    def test_a_bare_kit_is_found_under_prod_only(self):
        """The bare .env.<CODE> was only ever a prod kit, so stag never falls back to it."""
        self.write_kits(".env.SITE")
        for hub, suffix in ENVIRONMENTS:
            with self.subTest(hub=hub):
                self.check_selected(".env.SITE" if suffix == "prod" else f".env.SITE.{suffix}", hub)

    def test_old_kit_names_are_still_found_with_a_rename_hint(self):
        """A live site's next upgrade must not break on a kit named before FLIP#1479."""
        probe = ".DEFAULT_GOAL := __probe\ninclude Makefile\n__probe:\n\t@printf '%s' '$(KIT_FILE)'\n"
        for hub, filename in OLD_KIT_NAMES:
            with self.subTest(filename=filename):
                self.write_kits(filename)
                output = self.check_selected(filename, hub)
                hint = f"trust/{filename} is an old kit name — rename (mv) it to trust/.env.SITE.{hub}"
                assert output.count(hint) == 1, output  # once, though several makes resolve it
                xnat = subprocess.run(
                    ["make", "-s", "-f", "-", "__probe", "KIT=SITE", f"HUB={hub}", "TRUST_NUM=9"],
                    input=probe,
                    cwd=self.root / "trust/xnat",
                    env=self.env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert xnat.stdout == f"../{filename}", xnat.stdout + xnat.stderr
                (self.root / "trust" / filename).unlink()

    def test_new_trust_refuses_beside_an_old_named_kit(self):
        self.write_kits(".env.SITE.production")
        result = self.make("new-trust", "TRUST_CODE=SITE", "TRUST_NAME=Site", "HUB=prod")
        assert result.returncode != 0, result.stdout
        assert "trust/.env.SITE.production already exists under an old kit name" in result.stdout, result.stdout
        assert not self.args_file.exists(), "new_trust.py must not run"
        result = self.make("new-trust", "TRUST_CODE=OTHER", "TRUST_NAME=Other", "HUB=prod")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "trust/deploy/scripts/new_trust.py" in self.args_file.read_text()

    def test_sweeps_take_current_names_and_name_the_old_kits_they_skip(self):
        """Only KIT= finds an old name: a sweep also took trust/.env.<word> (.env.local) for a kit."""
        self.write_kits(".env.SITE.production", ".env.OK.prod", ".env.local")
        for target, subdir, loop in (
            ("down-fl-clients", "trust", "for kit in OK;"),
            ("sync-trust-kits", ".", "for code in OK;"),
        ):
            with self.subTest(target=target):
                result = self.make(target, "HUB=prod", dry=True, subdir=subdir)
                assert loop in result.stdout, result.stdout + result.stderr
                assert "rename (mv) to include them: trust/.env.SITE.production → .env.SITE.prod" in result.stdout

    def test_a_sweep_fails_when_an_earlier_kit_fails(self):
        """A bare `for` loop exits with the last kit's status, so an earlier kit's failure was lost."""
        (self.root / "trust/.env.OTHER.prod").write_text(KIT.replace("SLOT_NUMBER=9", "SLOT_NUMBER=8"))
        (self.root / "trust/.env.SITE.prod").write_text(KIT)
        docker = self.root / "bin/docker"
        docker.write_text(
            '#!/bin/sh\ncase "$*" in compose*OTHER*) exit 1;; *config*) echo fl-client-net-1;;'
            ' compose*) echo "$*";; esac\n'
        )
        docker.chmod(0o755)
        result = self.make("down-fl-clients", "HUB=prod", subdir="trust")
        assert result.returncode != 0, result.stdout + result.stderr
        assert ".env.SITE.prod" in result.stdout, result.stdout  # the later kit still ran

    def test_sync_trust_kits_fails_when_a_kit_fails(self):
        self.write_kits(".env.SITE.prod", ".env.OTHER.prod")
        self.env["UV_FAIL_ON"] = "OTHER."  # the first kit fails, the last succeeds
        result = self.make("sync-trust-kits", "HUB=prod")
        assert result.returncode != 0, result.stdout + result.stderr

    def register_dev_kit(self, sudo_rc: int) -> str:
        """register-trust KIT=NEW on a dev hub, with the hub, its register CLI and sudo stubbed; the kit it leaves."""
        for name, body in (("curl", "exit 0"), ("docker", "exit 0"), ("sudo", f"exit {sudo_rc}")):
            stub = self.root / "bin" / name
            stub.write_text(f"#!/bin/sh\n{body}\n")
            stub.chmod(0o755)
        (self.root / "trust/.env.NEW.development.example").write_text("TRUST_NAME=New\nTRUST_CODE=NEW\n")
        result = self.make("register-trust", "KIT=NEW", "ALLOW_FOREIGN_PROJECT=1")
        assert result.returncode == 0, result.stdout + result.stderr
        return (self.root / "trust/.env.NEW.development").read_text()

    def test_a_seeded_dev_kit_runs_the_trust_as_the_operator_without_passwordless_sudo(self):
        """Every `make up` resets the dev XNAT, which needs root unless the trust runs as the operator (FLIP#2487)."""
        ids = f"FLIP_UID={os.getuid()}\nFLIP_GID={os.getgid()}\n"
        for sudo_rc in (1, 0):
            with self.subTest(sudo_rc=sudo_rc):
                (self.root / "trust/.env.NEW.development").unlink(missing_ok=True)
                assert (ids in self.register_dev_kit(sudo_rc)) is (sudo_rc != 0 and os.getuid() != 0)

    def test_an_existing_dev_kit_keeps_its_users(self):
        """FLIP_UID is a first-install choice: the trust's data dirs already carry the ids the kit gave them."""
        (self.root / "trust/.env.NEW.development").write_text("TRUST_NAME=New\nTRUST_CODE=NEW\n")
        assert "FLIP_UID" not in self.register_dev_kit(sudo_rc=1)

    def test_the_aws_and_helm_targets_find_an_old_named_kit(self):
        self.write_kits(".env.SITE.lza-prod")
        env_file = self.root / "hub.env"
        env_file.write_text("".join(f"{key}={value}\n" for key, value in AWS_STUB_ENV.items()))
        kit = f"{self.root}/trust/.env.SITE.lza-prod"
        for target, subdir, expected in (
            ("register-trusts", "deploy/aws", f'KIT_FILES="{kit}"'),
            ("sync-kit", "trust/deploy/helm", f"--kit-file {kit}"),
            ("upgrade-trust-k8s", "trust/deploy/helm", f"plan --kit-file {kit}"),
        ):
            with self.subTest(target=target):
                args = ("HUB=prod", f"MAIN_ENV_FILE={env_file}", "KIT=SITE")
                result = self.make(target, *args, dry=True, subdir=subdir)
                assert expected in result.stdout, result.stdout + result.stderr
                assert "trust/.env.SITE.lza-prod is an old kit name" in result.stdout, result.stdout
        # Without KIT= it is a sweep: current names only.
        result = self.make("register-trusts", "HUB=prod", f"MAIN_ENV_FILE={env_file}", dry=True, subdir=AWS)
        assert 'KIT_FILES=""' in result.stdout, result.stdout + result.stderr
        assert "trust/.env.SITE.lza-prod → .env.SITE.prod" in result.stdout, result.stdout

    def test_a_kit_file_given_outright_is_not_looked_up(self):
        """Two names for one kit stop the lookup, which a KIT_FILE= makes unnecessary."""
        self.write_kits(".env.SITE.prod", ".env.SITE.production", "operator-kit")
        env_file = self.root / "hub.env"
        env_file.write_text("".join(f"{key}={value}\n" for key, value in AWS_STUB_ENV.items()))
        kit = self.root / "trust/operator-kit"
        self.check_selected("operator-kit", "prod", f"KIT_FILE={kit}")
        for target, subdir, expected in (
            ("register-trusts", AWS, f'KIT_FILES="{kit}"'),
            ("sync-kit", "trust/deploy/helm", f"--kit-file {kit}"),
            ("down-xnat", "trust/xnat", "xnat"),
        ):
            with self.subTest(target=target):
                args = ("KIT=SITE", "HUB=prod", f"KIT_FILE={kit}", f"MAIN_ENV_FILE={env_file}")
                result = self.make(target, *args, dry=True, subdir=subdir)
                assert result.returncode == 0, result.stdout + result.stderr
                assert expected in result.stdout, result.stdout

    def test_an_occupied_slot_is_its_own_trust_under_any_name_its_kit_answers_to(self):
        """A stack started before the FLIP#1479 rename still carries the old kit name in its label."""
        self.write_kits(".env.SITE.prod")
        docker = self.root / "bin/docker"
        docker.write_text(
            '#!/bin/sh\ncase "$*" in *" -q") echo occupied;; *environment_file*) echo "$OWNER";;'
            " *config*) echo fl-client-net-1;; esac\n"
        )
        docker.chmod(0o755)
        for owner, allowed in (
            ("/srv/flip/trust/.env.SITE.production", True),
            ("/srv/flip/trust/.env.SITE.lza-prod", True),
            ("/srv/flip/trust/.env.SITE", True),
            ("/srv/flip/trust/.env.SITE.lza-stag", False),  # the staging hub's kit
            ("/srv/flip/trust/.env.OTHER.production", False),
        ):
            with self.subTest(owner=owner):
                self.env["OWNER"] = owner
                result = self.make("down-fl-clients-kit", "KIT=SITE", "HUB=prod", subdir="trust")
                assert (result.returncode == 0) == allowed, result.stdout + result.stderr

    def test_trust_commands_ignore_an_old_named_hub_env_file(self):
        """They read only the kit, so a hub admin's .env.lza-prod must not stop them; a hub command still refuses."""
        self.write_kits(".env.SITE.prod")
        (self.root / ".env.lza-prod").write_text("")
        self.check_selected(".env.SITE.prod", "prod")
        self.run_make("upgrade-onprem-trust", "prod", dry=True)
        for target, subdir in (("down-fl-clients-kit", "trust"), ("upgrade-trust-k8s", "trust/deploy/helm")):
            with self.subTest(target=target):
                result = self.make(target, "KIT=SITE", "HUB=prod", dry=True, subdir=subdir)
                assert result.returncode == 0, result.stdout + result.stderr
        result = self.make("sync-trust-kits", "HUB=prod", dry=True)
        assert result.returncode != 0, result.stdout
        assert ".env.lza-prod is the hub env file's pre-FLIP#1479 name" in result.stderr, result.stderr

    def test_a_staging_hub_env_file_must_name_the_lza_vpc(self):
        """A .env.stag left from the retired self-contained staging account must not reach a kit."""
        self.write_kits(".env.SITE.stag")
        env_file = self.root / ".env.stag"
        env_file.write_text("CENTRAL_HUB_API_URL=https://retired.example/api\n")
        result = self.make("sync-trust-kits", "HUB=stag", dry=True)
        assert result.returncode != 0, result.stdout
        assert ".env.stag sets no LZA_VPC_NAME" in result.stderr, result.stderr
        env_file.write_text("LZA_VPC_NAME=probe-vpc\n")
        result = self.make("sync-trust-kits", "HUB=stag", dry=True)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_missing_kit_is_still_passed_to_the_checklist_for_diagnostics(self):
        self.check_selected(".env.SITE.prod")

    def test_a_development_kit_cannot_override_the_onprem_prod_default(self):
        (self.root / "trust/.env.SITE.development").write_text(KIT)
        (self.root / "trust/.env.SITE.prod").write_text(KIT)
        self.check_selected(".env.SITE.prod")
        self.check_selected(".env.SITE.development", subdir="trust")

    def test_explicit_kit_file_override_reaches_the_checklist(self):
        (self.root / "trust/.env.SITE.prod").write_text(KIT)
        (self.root / "trust/operator-kit").write_text(KIT)
        self.check_selected("operator-kit", None, "KIT_FILE=operator-kit")

    def test_the_checklist_passes_shell_metacharacters_as_part_of_the_path(self):
        for filename in ('operator kits/kit\'s $HOME `echo unsafe` "file"', "kit$(echo unsafe)`echo unsafe`\"file'"):
            selected = self.root / "trust" / filename
            selected.parent.mkdir(parents=True, exist_ok=True)
            selected.write_text(KIT)
            for path in (filename, str(selected)):
                with self.subTest(path=path):
                    # Dollars are escaped for Make's variable expansion, then passed literally to the shell.
                    self.check_selected(filename, None, f"KIT_FILE={path.replace('$', '$$')}")

    def test_copied_ready_and_governance_assignments_reach_make_unchanged(self):
        selected = self.root / 'trust/operator kits/kit\'s $HOME `echo unsafe` "file"'
        selected.parent.mkdir()
        selected.write_text(KIT)
        code = """
import contextlib, io, json, sys
from pathlib import Path
from unittest import mock
import onboard_onprem_trust as mod
selected = Path(sys.argv[1])
sys.argv = ['checklist', 'SITE', '--kit-file', str(selected)]
out = io.StringIO()
with contextlib.redirect_stdout(out), \\
     mock.patch.object(mod, 'run_checks', return_value=[mod.Check('x', mod.Status.PASS, 'mocked')]):
    try:
        mod.main()
    except SystemExit as error:
        assert error.code == 0
ready = next(line.strip() for line in out.getvalue().splitlines() if 'make up-onprem-trust' in line)
with mock.patch.object(mod.subprocess, 'run', return_value=mod.subprocess.CompletedProcess([], 1, 'bad policy', '')):
    check = mod.check_governance_document(
        {'ACCESS_POLICY_FILE': 'governance.toml'}, True, 'SITE', selected.parents[2], selected)
hint = next(hint for hint in check.hints if 'check-governance' in hint)
print(json.dumps({'ready': ready, 'governance': hint[1:hint.rfind('`')]}))
"""
        for hub in ("prod", "stag"):
            generated = subprocess.run(
                [sys.executable, "-c", code, str(selected)],
                env={**self.env, "PYTHONPATH": str(REPO / "trust" / "deploy" / "scripts"), "HUB": hub},
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert generated.returncode == 0, generated.stdout + generated.stderr
            commands = json.loads(generated.stdout)
            for name, command in commands.items():
                with self.subTest(hub=hub, command=name):
                    # Reuse the printed assignments, but run only the read-only checklist through stub uv.
                    tokens = shlex.split(command)
                    target = "up-onprem-trust" if name == "ready" else "check-governance"
                    assignments = tokens[tokens.index(target) + 1 :]
                    self.run_make(
                        "onboard-onprem-trust",
                        None,
                        *assignments,
                        subdir="trust" if name == "governance" else ".",
                    )
                    args = json.loads(self.args_file.read_text())
                    assert Path(args[args.index("--kit-file") + 1]) == selected, args
                    assert self.hub_file.read_text() == hub

    def test_an_occupied_slot_allows_only_its_own_kit_for_absolute_and_relative_paths(self):
        selected = self.root / "trust/.env.SITE.prod"
        selected.write_text(KIT)
        calls_file = self.root / "docker-calls.jsonl"
        docker = self.root / "bin/docker"
        docker.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['DOCKER_CALLS'], 'a') as out: out.write(json.dumps(args) + '\\n')\n"
            "if args[0] == 'ps':\n"
            "    if '-q' in args: print('occupied-container')\n"
            "    elif 'environment_file' in args[-1]: print(os.environ['SLOT_OWNER'])\n"
            "    elif 'working_dir' in args[-1]: print('/previous/checkout/trust')\n"
            "elif args[0] != 'compose': sys.exit('Unexpected Docker command')\n"
            "elif 'config' in args: print('fl-client-net-1')\n"
        )
        docker.chmod(0o755)
        self.env["DOCKER_CALLS"] = str(calls_file)
        makefile = self.root / "trust/Makefile"
        with makefile.open("a") as out:
            out.write("\n_test-slot-guard:\n\t$(check_slot_not_taken)\n\t@echo slot guard passed\n")
        overrides = (
            self.root / "trust/operator kits" / selected.name,
            self.root / 'trust/operator\'s $HOME `echo unsafe` "kits"' / selected.name,
            self.root / 'trust/operator kits/kit\'s $HOME `echo unsafe` "file"',
        )
        for override in overrides:
            override.parent.mkdir(parents=True, exist_ok=True)
            override.write_text(KIT)
        for requested in (selected.name, str(selected), *(str(override) for override in overrides)):
            # The guard itself can accept arbitrary filenames; other deployment recipes still assume CODE kits.
            target = "down-fl-clients-kit" if requested in (selected.name, str(selected)) else "_test-slot-guard"
            for owner, allowed in (
                (f"/previous/checkout/{Path(requested).name}", True),
                ("/other/.env.OTHER.prod", False),
                ("", False),
            ):
                with self.subTest(requested=requested, owner=owner):
                    self.env["SLOT_OWNER"] = owner
                    calls_file.write_text("")
                    result = subprocess.run(
                        [
                            "make",
                            "--no-print-directory",
                            "-C",
                            str(self.root / "trust"),
                            target,
                            "KIT=SITE",
                            "HUB=prod",
                            "FL_KIT_SLOT_NUMBER=9",
                            f"KIT_FILE={requested.replace('$', '$$')}",
                        ],
                        env=self.env,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    calls = [json.loads(line) for line in calls_file.read_text().splitlines()]
                    assert (result.returncode == 0) == allowed, result.stdout + result.stderr
                    if target == "down-fl-clients-kit":
                        assert any(call[0] == "compose" for call in calls) == allowed, calls
                    else:
                        assert ("slot guard passed" in result.stdout) == allowed, result.stdout
                        assert all(call[0] == "ps" for call in calls), calls
                    if not allowed:
                        assert "trust//" not in result.stdout, result.stdout
                        hint_path = requested if Path(requested).is_absolute() else f"trust/{requested}"
                        assert f"in {hint_path}" in result.stdout, result.stdout
                        expected = "already runs a trust" if owner else "cannot be identified"
                        assert expected in result.stdout, result.stdout

    def test_missing_kit_diagnostics_show_absolute_or_repo_relative_paths(self):
        for requested in ("missing-kit", str(self.root / "trust/missing-kit")):
            result = subprocess.run(
                [
                    "make",
                    "-C",
                    str(self.root / "trust"),
                    "up-trust-ec2",
                    "KIT=SITE",
                    "HUB=prod",
                    f"KIT_FILE={requested}",
                ],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            expected = requested if Path(requested).is_absolute() else f"trust/{requested}"
            assert result.returncode != 0, result.stdout
            assert f"Kit file {expected} not found" in result.stdout, result.stdout
            assert f"copy it to {expected}." in result.stdout, result.stdout
            assert "trust//" not in result.stdout, result.stdout

    def test_both_gate_callers_and_the_deployment_use_the_same_file(self):
        for filename in (".env.SITE.prod", ".env.SITE.production", ".env.SITE"):
            with self.subTest(filename=filename):
                kit_file = self.root / "trust" / filename
                kit_file.write_text(KIT)
                down = self.run_make("down-onprem-trust", dry=True)
                assert "down-trust KIT=SITE HUB=prod" in down, down
                assert f"--env-file {filename} " in down, down
                for target in ("up-onprem-trust", "upgrade-onprem-trust"):
                    output = self.run_make(target, dry=True)
                    gate = next(line for line in output.splitlines() if "onboard_onprem_trust.py" in line)
                    args = shlex.split(gate)
                    assert "--gate" in args, gate
                    assert Path(args[args.index("--kit-file") + 1]) == kit_file, gate
                    if target == "upgrade-onprem-trust":
                        plan = next(line for line in output.splitlines() if "site_upgrade.py plan" in line)
                        plan_args = shlex.split(plan)
                        assert plan_args[plan_args.index("--kit-file") + 1] == filename, plan
                    else:
                        assert f"Using kit file trust/{filename}" in output, output
                kit_file.unlink()


# Every root target that acts on the hub compose project: the ones whose recipe runs compose on
# it (see compose_targets), plus central-hub, which hands it to flip-api/Makefile. `restart` is
# `down up`, so the guard reaches it through both.
OWNER_GUARDED_TARGETS = {
    "up",
    "up-no-trust",
    "central-hub",
    "down",
    "clean",
    "clean-object-store",
    "reset",
    "restart-fl",
    "restart-no-trust",
    "ui",
    "ui-off",
    "up-pgadmin",
    "reset-keycloak",
    "register-trust",
    "rotate-trust-keys",
}


COMPOSE_COMMAND = re.compile(r"\bDOCKER_COMMAND\b")


class RotateTrustKeys(unittest.TestCase):
    """The dev rotation target drives the register_trust CLI the way its argparse accepts.

    `--name` is the CLI's required argument and `--code` belongs to registration only: the CLI
    exits 2 on `--rotate --code`, before anything rotates.
    """

    def recipe(self) -> str:
        out = dry_run("rotate-trust-keys", subdir=".")
        line = next((ln for ln in out.splitlines() if "flip_api.scripts.register_trust" in ln), None)
        assert line is not None, out
        return line

    def test_it_rotates_by_name_only(self):
        line = self.recipe()
        assert "--rotate" in line, line
        assert "--name" in line, line
        assert "--code" not in line, line

    def test_it_stages_by_default_and_revokes_only_on_request(self):
        """FLIP#1714: the old key keeps working unless REVOKE_OLD=1 asks for the immediate cutover."""
        assert "--revoke-old" not in self.recipe()
        out = dry_run("rotate-trust-keys", "REVOKE_OLD=1", subdir=".")
        line = next((ln for ln in out.splitlines() if "flip_api.scripts.register_trust" in ln), "")
        assert "--revoke-old" in line, out

    def test_a_revoke_old_value_other_than_0_or_1_is_refused_before_anything_runs(self):
        """`REVOKE_OLD=true` must not quietly stage and leave a leaked key valid (FLIP#1714)."""
        for value in ("true", "yes", "2"):
            with self.subTest(value=value):
                result = run_target("rotate-trust-keys", f"REVOKE_OLD={value}", "ALLOW_FOREIGN_PROJECT=1", subdir=".")
                assert result.returncode != 0, result.stdout
                assert "REVOKE_OLD must be empty, 0 or 1" in result.stdout, result.stdout
                assert "flip_api.scripts.register_trust" not in result.stdout, result.stdout
                assert "Waiting for the hub" not in result.stdout, result.stdout
        for value in ("", "0", "1"):
            with self.subTest(value=value):
                out = dry_run("rotate-trust-keys", f"REVOKE_OLD={value}", subdir=".")
                assert "flip_api.scripts.register_trust" in out

    def test_it_reports_which_mode_ran_from_the_kit(self):
        """The closing line comes from the kit's `staged_until`, not from the flag the operator typed."""
        out = dry_run("rotate-trust-keys", subdir=".")
        assert "staged_until" in out, out
        assert "Old key refused from now on" in out, out

    def test_it_does_not_call_a_separate_rotation_module(self):
        """Rotation is a flag on the registration CLI; there is no rotate_trust_keys module."""
        assert "rotate_trust_keys" not in dry_run("rotate-trust-keys", subdir=".")

    def test_the_kit_writer_failure_is_fatal(self):
        """A kit the writer could not save must not be reported as a completed rotation.

        The hub commits the new hash before the kit is written, so an unchecked writer
        leaves the kit file holding the old, now-refused keys while make exits 0.
        """
        out = dry_run("rotate-trust-keys", subdir=".")
        writer = next((ln for ln in out.splitlines() if "distribute_trust_kits.py" in ln), None)
        assert writer is not None, out
        assert writer.rstrip().endswith("\\"), "the writer call must continue into its failure guard"
        assert "could not be written" in out, out


class LocalRegistrationRefusesADeployedHub(unittest.TestCase):
    """With HUB set, the targets that exec into the local flip-api point at the AWS Makefile (FLIP#938).

    Otherwise they wait 3 minutes for a local hub, or register on a dev one and overwrite the real kit.
    """

    TARGETS = {"register-trust": "register-trusts", "rotate-trust-keys": "rotate-trust-keys"}

    def test_a_deployed_hub_is_refused_before_waiting_for_one(self):
        for target, aws_target in self.TARGETS.items():
            with self.subTest(target=target):
                # ALLOW_FOREIGN_PROJECT: a dev stack on this host belongs to another checkout than the scratch copy.
                result = run_target(target, "HUB=stag", "ALLOW_FOREIGN_PROJECT=1", subdir=".")
                assert result.returncode != 0, result.stdout
                assert f"make -C deploy/aws {aws_target} KIT=SCR HUB=stag" in result.stdout, result.stdout
                assert "Waiting for the hub" not in result.stdout, result.stdout

    def test_the_deployed_hub_hint_keeps_revoke_old(self):
        """An operator who copies the hint for a leaked key must get the cutover, not a staged rotation."""
        result = run_target("rotate-trust-keys", "HUB=stag", "REVOKE_OLD=1", "ALLOW_FOREIGN_PROJECT=1", subdir=".")
        assert result.returncode != 0, result.stdout
        hint = "make -C deploy/aws rotate-trust-keys KIT=SCR HUB=stag REVOKE_OLD=1"
        assert hint in result.stdout, result.stdout

    def test_development_still_registers_on_the_local_hub(self):
        for target in self.TARGETS:
            with self.subTest(target=target):
                assert "flip_api.scripts.register_trust" in dry_run(target, "HUB=", subdir=".")


def compose_targets(makefile: str) -> set[str]:
    """The targets whose recipe runs `$(DOCKER_COMMAND)`."""
    targets: set[str] = set()
    current = None
    for line in makefile.splitlines():
        if header := re.match(r"^([\w.-]+):(?![:=])", line):
            current = header[1]
        elif current and line.startswith("\t") and COMPOSE_COMMAND.search(line):
            targets.add(current)
    return targets


#: The fragments the root Makefile includes, which a scratch copy of it needs beside it.
HUB_FRAGMENTS = ("deploy/env_mode.mk", "deploy/fl_backend.mk", "deploy/instance.mk", "deploy/portable.mk")


class HubProjectOwnerGuard(unittest.TestCase):
    """Targets that drive the hub compose project refuse one another checkout created (FLIP#1227)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "checkout"
        for rel in ("Makefile", *HUB_FRAGMENTS):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / rel, target)
        self.link = base / "link"
        self.link.symlink_to(self.root)
        bin_dir = base / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        # Lists one working_dir label per container, and only for a filter on project $PROJECT.
        docker.write_text(
            f"#!{sys.executable}\nimport json, os, sys\n"
            "project = 'label=com.docker.compose.project=' + os.environ['PROJECT']\n"
            "if sys.argv[1:3] == ['ps', '-a'] and project in sys.argv:\n"
            "    for working_dir in json.loads(os.environ['WORKING_DIRS']): print(working_dir)\n"
        )
        docker.chmod(0o755)
        excluded = {"MAKEFLAGS", "PROD", "HUB", "FLIP_INSTANCE", "ALLOW_FOREIGN_PROJECT", "FORCE"}
        self.env = {key: value for key, value in os.environ.items() if key not in excluded}
        self.env.update(PATH=f"{bin_dir}:{os.environ['PATH']}", PROJECT="deploy")

    def guard(self, *working_dirs, extra=()):
        self.env["WORKING_DIRS"] = json.dumps([str(working_dir) for working_dir in working_dirs])
        return subprocess.run(
            ["make", "--no-print-directory", "-C", str(self.root), "_check-compose-project-owner", *extra],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_an_empty_project_or_one_this_checkout_created_passes(self):
        for working_dirs in ((), (self.root / "deploy",), (self.root / "deploy", self.link / "deploy")):
            with self.subTest(working_dirs=working_dirs):
                result = self.guard(*working_dirs)
                assert result.returncode == 0, result.stdout + result.stderr

    def test_another_checkout_is_refused_and_named(self):
        result = self.guard(self.root / "deploy", "/home/someone/FLIP/deploy")
        assert result.returncode != 0, result.stdout
        assert "Compose project 'deploy' has containers created from another checkout" in result.stdout, result.stdout
        assert "/home/someone/FLIP/deploy" in result.stdout, result.stdout
        assert str(self.root / "deploy") not in result.stdout, result.stdout
        assert "FLIP_INSTANCE=<name>" in result.stdout, result.stdout

    def test_an_unlabelled_container_is_refused(self):
        result = self.guard("")
        assert result.returncode != 0, result.stdout
        assert "<no working_dir label>" in result.stdout, result.stdout

    def test_the_project_follows_flip_instance(self):
        self.env["PROJECT"] = "kc-deploy"
        assert self.guard("/elsewhere/deploy", extra=("FLIP_INSTANCE=kc",)).returncode != 0
        assert self.guard("/elsewhere/deploy").returncode == 0  # project `deploy` is not kc-deploy

    def test_only_allow_foreign_project_1_skips_the_check(self):
        # Not FORCE: `up` hands it on to generate-fl-api-key, which rotates the key.
        cases = (("ALLOW_FOREIGN_PROJECT=1", True), ("ALLOW_FOREIGN_PROJECT=true", False), ("FORCE=1", False))
        for extra, allowed in cases:
            with self.subTest(extra=extra):
                result = self.guard("/elsewhere/deploy", extra=(extra,))
                assert (result.returncode == 0) == allowed, result.stdout + result.stderr

    def test_it_is_the_first_prerequisite_of_every_target_that_drives_the_project(self):
        makefile = (REPO / "Makefile").read_text()
        unguarded = compose_targets(makefile) - {"build"} - OWNER_GUARDED_TARGETS  # build only builds images
        assert not unguarded, f"add these to OWNER_GUARDED_TARGETS and gate them: {sorted(unguarded)}"
        for target in sorted(OWNER_GUARDED_TARGETS):
            with self.subTest(target=target):
                assert re.search(rf"^{re.escape(target)}: _check-compose-project-owner(\s|$)", makefile, re.M), target


class GenerateFlApiKey(unittest.TestCase):
    """The key lands in the env file the stack runs from, not always `.env.development` (FLIP#1603)."""

    def env_file_arg(self, *extra: str) -> str:
        out = dry_run("generate-fl-api-key", *extra, subdir=".")
        line = next(line for line in out.splitlines() if "generate_fl_api_key" in line)
        args = shlex.split(line)
        return args[args.index("--env-file") + 1]

    def test_it_follows_main_env_file(self):
        assert self.env_file_arg().endswith("/.env.prod")  # run_target pins HUB=prod
        assert self.env_file_arg("MAIN_ENV_FILE=.env.b.development").endswith("/.env.b.development")

    def test_it_resolves_against_the_repo_root(self):
        for extra in ((), ("ENV_FILE=.env.x",)):
            path = Path(self.env_file_arg(*extra))
            assert path.is_absolute(), path
            assert path.parent.name != "flip-api", path

    def test_an_explicit_env_file_wins(self):
        assert self.env_file_arg("ENV_FILE=/abs/.env.x") == "/abs/.env.x"


class FlEnvFile(unittest.TestCase):
    """The FL Makefiles load MAIN_ENV_FILE from the repo root, like every other Makefile (FLIP#1608).

    A command-line MAIN_ENV_FILE (a bare filename, as the root passes it) used to override the FL
    Makefiles' absolute path, so the include resolved inside fl-services/<backend>/, matched nothing
    and was skipped silently: the FL targets of a second instance ran with no env at all.
    """

    PROBE = "__env_path: ; @echo env_path=[$(MAIN_ENV_PATH)]\n"

    def env_path(self, backend: str, *extra: str) -> str:
        out = run_target("__env_path", *extra, subdir=f"fl-services/{backend}", probe=self.PROBE)
        assert out.returncode == 0, out.stdout + out.stderr
        return re.search(r"env_path=\[(.*)\]", out.stdout).group(1)

    def test_default_is_the_prod_selected_file_in_the_repo_root(self):
        for backend in ("nvflare", "flower"):
            path = Path(self.env_path(backend))
            assert path.name == ".env.prod", path
            assert "fl-services" not in path.parts, path

    def test_a_command_line_env_file_resolves_against_the_repo_root(self):
        for backend in ("nvflare", "flower"):
            path = Path(self.env_path(backend, "MAIN_ENV_FILE=.env.b.development"))
            assert path.name == ".env.b.development", path
            assert "fl-services" not in path.parts, path


class BuildFl(unittest.TestCase):
    """`make build-fl` tags the whole FL image chain with DOCKER_FL_TAG from the command line, else :dev (FLIP#1605).

    `:dev` is global to the Docker daemon, so an isolated instance building with its own tag must not
    overwrite the images other stacks on the host run. The env file's DOCKER_FL_TAG (the GHCR pull tag,
    exported into the backend Makefile's environment) is not a build tag.
    """

    COMPOSE_FILES = {
        "nvflare": ["compose.dev.yml"],
        "flower": ["compose.dev.yml", "compose.secure.yml"],
    }

    def build_lines(self, backend: str, *extra: str) -> list[str]:
        env = {"DOCKER_FL_TAG": "stag"}  # what the env file exports into the backend Makefile
        out = run_target("build-fl", f"FL_BACKEND={backend}", *extra, subdir=".", dry=True, env=env)
        assert out.returncode == 0, out.stdout + out.stderr
        lines = [line for line in out.stdout.splitlines() if "docker compose" in line and " build " in line]
        # fl-base, then the images built FROM it; flower also builds its fleet proxy from the secure compose
        assert len(lines) == {"nvflare": 2, "flower": 3}[backend], out.stdout
        return lines

    def test_default_tag_stays_dev(self):
        for backend in self.COMPOSE_FILES:
            for line in self.build_lines(backend):
                assert "DOCKER_FL_TAG=dev " in line, line

    def test_command_line_tag_reaches_every_build(self):
        for backend in self.COMPOSE_FILES:
            for line in self.build_lines(backend, "DOCKER_FL_TAG=rc-check"):
                assert "DOCKER_FL_TAG=rc-check " in line, line

    def test_compose_images_and_base_follow_the_tag(self):
        for backend, files in self.COMPOSE_FILES.items():
            for name in files:
                text = (REPO / "fl-services" / backend / name).read_text()
                images = re.findall(r"^\s+image: ((?:flare|flower)-\S+)", text, re.M)
                bases = re.findall(r"^\s+BASE_REF: (\S+)", text, re.M)
                assert images, name
                assert bases, name
                for ref in images:
                    assert ref.endswith(":${DOCKER_FL_TAG:-dev}"), f"{backend}/{name}: {ref}"
                for ref in bases:
                    assert ref.endswith(":${DOCKER_FL_TAG:-dev}}"), f"{backend}/{name}: {ref}"


class E2eSmokeQuery(unittest.TestCase):
    """`make e2e_smoke` picks the x-ray query from HUB: dev and staging (whose trusts can lack the
    licensed OMOP vocabulary, #2633) get the vocabulary-free copy (FLIP#1390), and prod keeps query.sql."""

    def query_file(self, *extra: str, hub: str = "prod", subdir: str = ".") -> str:
        result = run_target("e2e_smoke", *extra, subdir=subdir, hub=hub, dry=True)
        assert result.returncode == 0, f"make -n e2e_smoke failed:\n{result.stdout}\n{result.stderr}"
        match = re.search(r'--query-file "([^"]+)"', result.stdout)
        assert match, result.stdout
        return match[1]

    def test_the_canonical_query_stays_the_default_on_prod(self):
        for backend in ("nvflare", "flower"):
            assert self.query_file(f"FL_BACKEND={backend}", hub="prod").endswith("/query.sql"), backend

    def test_dev_and_staging_pick_the_sibling_query_on_both_backends(self):
        for hub in ("", "stag"):
            for subdir in (".", "flip-api"):
                for backend in ("nvflare", "flower"):
                    with self.subTest(hub=hub, subdir=subdir, backend=backend):
                        path = self.query_file(f"FL_BACKEND={backend}", hub=hub, subdir=subdir)
                        assert path.endswith("/query_novocab.sql"), (hub, subdir, backend, path)
                        # The scratch copy holds Makefiles only; the file must exist where the path points in the repo.
                        rel = path.split("/fl-tutorials/", 1)[1]
                        assert (REPO / "fl-tutorials" / rel).is_file(), (backend, rel)

    def test_an_explicit_query_file_still_wins(self):
        for hub in ("", "stag", "prod"):
            with self.subTest(hub=hub):
                assert self.query_file("QUERY_FILE=/tmp/mine.sql", hub=hub) == "/tmp/mine.sql"


class E2eSmokeSpleenBackend(unittest.TestCase):
    """The spleen smokes upload the tutorial matching FL_BACKEND and keep the label enrichment (FLIP#1695)."""

    def test_each_backend_uploads_its_own_app(self):
        apps = {"nvflare": "app_files", "flower": "app"}
        tutorials = {
            "e2e_smoke_spleen": "image_segmentation/3d_spleen_segmentation",
            "e2e_smoke_spleen_evaluation": "image_evaluation/3d_spleen_segmentation_evaluation",
        }
        for target, tutorial in tutorials.items():
            for backend, app in apps.items():
                out = dry_run(target, f"FL_BACKEND={backend}", subdir="flip-api")
                model_dir = re.search(r'--model-files-dir "([^"]+)"', out)[1]
                query = re.search(r'--query-file "([^"]+)"', out)[1]
                assert model_dir.endswith(f"/fl-tutorials/{backend}/{tutorial}/{app}"), (target, out)
                assert query.endswith(f"/fl-tutorials/{backend}/image_segmentation/3d_spleen_segmentation/query.sql")
                assert "upload_spleen_labels_to_xnat.py" in out, (target, backend)
                for rel in (model_dir, query):
                    assert (REPO / "flip-api" / rel).exists(), (target, backend, rel)

    def test_the_inference_smoke_uploads_the_flare_app_with_the_spleen_cohort_and_no_labels(self):
        out = dry_run("e2e_smoke_totalsegmentator_inference", "FL_BACKEND=nvflare", subdir="flip-api")
        model_dir = re.search(r'--model-files-dir "([^"]+)"', out)[1]
        query = re.search(r'--query-file "([^"]+)"', out)[1]
        assert model_dir.endswith("/fl-tutorials/nvflare/image_inference/totalsegmentator_inference/app_files"), out
        assert query.endswith("/fl-tutorials/nvflare/image_segmentation/3d_spleen_segmentation/query.sql"), out
        assert "upload_spleen_labels_to_xnat.py" not in out
        for rel in (model_dir, query):
            assert (REPO / "flip-api" / rel).exists(), rel

    def test_the_inference_smoke_waits_for_the_nifti_conversion_on_every_trust(self):
        """The pull counts a study before XNAT converts it and the app skips one with no NIfTI, so a job
        started straight after the pull passed on 4 of 41 studies (FLIP#1945)."""
        out = dry_run("e2e_smoke_totalsegmentator_inference", "FL_BACKEND=nvflare", subdir="flip-api")
        wait = re.search(r"--data-enrichment-cmd '([^']+)'", out)[1]
        assert "python -m tests.xnat_nifti_wait" in wait, out
        assert "--flip-project-id $FLIP_PROJECT_ID" in wait, out
        assert wait.count("--xnat-url ") == 2, out
        assert "--timeout 1800" in wait, out
        assert "--data-enrichment-cwd ." in out

    def test_a_command_line_enrichment_replaces_the_default_and_keeps_its_project_id(self):
        """A trust whose XNAT is out of reach (a TRE) swaps in its own step; `$$` survives one make."""
        step = "--data-enrichment-cwd /tmp/s --data-enrichment-cmd 'echo $$FLIP_PROJECT_ID > /tmp/s/id'"
        out = dry_run("e2e_smoke_spleen", "FL_BACKEND=nvflare", f"ENRICHMENT_ARGS={step}", subdir="flip-api")
        assert "upload_spleen_labels_to_xnat.py" not in out, out
        assert "echo $FLIP_PROJECT_ID > /tmp/s/id" in out, out


class FlipApiEnvFile(unittest.TestCase):
    """`make -C flip-api` loads the env file HUB names, so a smoke against a remote hub runs with that
    hub's settings (FLIP#2127). It used to load .env.development whatever HUB said."""

    PROBE = "print-env-file:\n\t@echo MAIN_ENV_FILE=$(MAIN_ENV_FILE)\n"

    def env_file(self, hub: str, env: dict[str, str] | None = None) -> str:
        result = run_target("print-env-file", subdir="flip-api", probe=self.PROBE, hub=hub, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        return re.search(r"MAIN_ENV_FILE=(\S+)", result.stdout)[1]

    def test_hub_picks_the_hub_env_file(self):
        assert self.env_file("prod") == ".env.prod"
        assert self.env_file("stag") == ".env.stag"

    def test_no_hub_keeps_the_development_file(self):
        assert self.env_file("") == ".env.development"

    def test_the_root_makefile_choice_still_wins(self):
        """The root exports MAIN_ENV_FILE to every `make -C flip-api`, so a second dev hub keeps its file."""
        assert self.env_file("prod", env={"MAIN_ENV_FILE": ".env.b.development"}) == ".env.b.development"


HUB_MAKEFILES = ("Makefile", *HUB_FRAGMENTS)


# What `make up` mints into the env file and must hand compose fresh, not as exported at parse time.
GENERATED = (
    "FL_API_KEY",
    "KEYCLOAK_ADMIN_PASSWORD",
    "KEYCLOAK_ADMIN_CLIENT_SECRET",
    "FLOWER_SUPEREXEC_SECRET",
    "FLOWER_SUPERVISOR_KEY",
)


class FirstUpFlApiKey(unittest.TestCase):
    """The first `make up` hands compose the FL_API_KEY generate-fl-api-key just wrote (FLIP#1501).

    Real generator behind a stub `uv`, a stub `docker` recording compose's env, a non-default MAIN_ENV_FILE.
    """

    def run_up(self, env_text, *extra, chosen=".env.b.development"):
        """`make up-no-trust` in a scratch checkout: compose's key, and the one the generator left in `chosen`."""
        seen, written = self.run_up_all(env_text, *extra, chosen=chosen)
        return seen["FL_API_KEY"], written["FL_API_KEY"]

    def run_up_all(self, env_text, *extra, chosen=".env.b.development"):
        """Like run_up, for every generated value: what compose saw, and what the env file holds."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "checkout"
            for rel in (*HUB_MAKEFILES, "flip-api/Makefile"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / rel, root / rel)
            (root / ".env.b.development").write_bytes(b"FL_API_KEY=\n")
            env_file = root / chosen
            env_file.write_bytes(env_text.encode())
            bin_dir = base / "bin"
            bin_dir.mkdir()
            seen = base / "compose-env.json"
            (bin_dir / "uv").write_text(  # `uv run python -m <module> <args>` -> the real module, on env_file only
                f"#!{sys.executable}\nimport runpy, sys\n"
                f"sys.path.insert(0, {str(REPO / 'flip-api' / 'src')!r})\n"
                "args = sys.argv[sys.argv.index('-m') + 1:]\n"
                f"if '--env-file' not in args or args[args.index('--env-file') + 1] != {str(env_file)!r}:\n"
                "    sys.exit(f'uv stub: unexpected env file in {args}')\n"
                "sys.argv = args\n"
                "runpy.run_module(args[0], run_name='__main__')\n"
            )
            (bin_dir / "docker").write_text(
                f"#!{sys.executable}\nimport json, os, sys\n"
                "if 'compose' in sys.argv and 'up' in sys.argv:\n"
                f"    json.dump({{k: os.environ.get(k) for k in {GENERATED!r}}}, open({str(seen)!r}, 'w'))\n"
            )
            for stub in bin_dir.iterdir():
                stub.chmod(0o755)
            excluded = {"MAKEFLAGS", "PROD", "HUB", "FLIP_INSTANCE", "FORCE", "ENV_FILE", *GENERATED}
            env = {key: value for key, value in os.environ.items() if key not in excluded}
            env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
            skipped = ("create-networks", "_ensure-fl-jobs-dir", "_ensure-object-store-dir", "_check-fl-provisioned")
            result = subprocess.run(
                ["make", "--no-print-directory", "-C", str(root), "up-no-trust", "MAIN_ENV_FILE=.env.b.development"]
                + list(extra)
                + [f"--old-file={name}" for name in skipped],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            written: dict[str, str] = {}  # first match, stripped: what the generator's read_env_value sees
            for line in env_file.read_bytes().decode().splitlines():
                key, sep, value = line.partition("=")
                if sep:
                    written.setdefault(key, value.strip())
            return json.loads(seen.read_text()), written

    def test_compose_gets_the_key_the_generator_wrote(self):
        cases = {
            "generated": "FL_API_KEY=\n",
            "kept": "FL_API_KEY=k\n",
            "duplicate lines": "FL_API_KEY=k\nFL_API_KEY=x\n",
            "CRLF": "FL_API_KEY=k\r\n",
        }
        for name, env_text in cases.items():
            with self.subTest(case=name):
                seen, written = self.run_up(env_text)
                assert written, name
                assert seen == written, seen

    def test_an_explicit_env_file_is_both_written_and_read(self):
        seen, written = self.run_up("FL_API_KEY=\n", "ENV_FILE=other.env", chosen="other.env")
        assert written
        assert seen == written, seen

    def test_every_target_that_generates_the_key_composes_with_the_fresh_one(self):
        makefile = (REPO / "Makefile").read_text()
        targets = re.findall(r"^([\w-]+):[^=\n]*\bgenerate-fl-api-key\b", makefile, re.M)
        assert {"up", "up-no-trust"} <= set(targets), targets
        for target in targets:
            recipe = re.search(rf"^{re.escape(target)}:.*\n((?:\t.*\n)+)", makefile, re.M)[1]
            compose = [line for line in recipe.splitlines() if COMPOSE_COMMAND.search(line)]
            with self.subTest(target=target):
                assert compose, recipe
                assert all("$(FRESH_FL_API_KEY)" in line for line in compose), recipe

    def test_every_target_that_mints_the_keycloak_secrets_composes_with_them(self):
        # Compose refuses any command (down and build too) while a `${VAR:?}` is unset, so the targets
        # a new or pre-existing checkout runs first mint the secrets, and their compose lines read them
        # fresh: the env file was exported before the generator ran. A sub-make re-reads it itself.
        makefile = (REPO / "Makefile").read_text()
        targets = re.findall(r"^([\w-]+):[^=\n]*\bgenerate-keycloak-secrets\b", makefile, re.M)
        assert {"up", "up-no-trust", "down", "build", "central-hub"} <= set(targets), targets
        for target in targets:
            recipe = re.search(rf"^{re.escape(target)}:.*\n((?:\t.*\n|\n)+)", makefile, re.M)[1]
            compose = [line for line in recipe.splitlines() if COMPOSE_COMMAND.search(line)]
            with self.subTest(target=target):
                assert all("$(FRESH_FL_API_KEY)" in line for line in compose), recipe

    def test_compose_gets_the_keycloak_secrets_the_generator_wrote(self):
        # An empty password and the old shipped client secret: both minted afresh.
        stale = (
            "FL_API_KEY=k\nKEYCLOAK_ADMIN_PASSWORD=\n"
            "KEYCLOAK_ADMIN_CLIENT_SECRET=flip-dev-admin-secret\n"  # pragma: allowlist secret
        )
        seen, written = self.run_up_all(stale)
        for name in ("KEYCLOAK_ADMIN_PASSWORD", "KEYCLOAK_ADMIN_CLIENT_SECRET"):
            with self.subTest(name=name):
                assert len(written[name]) >= 32, written
                assert seen[name] == written[name], seen

    def test_up_mints_the_flower_hub_secrets_and_composes_with_them(self):
        makefile = (REPO / "Makefile").read_text()
        for target in ("up", "up-no-trust"):
            with self.subTest(target=target):
                line = re.search(rf"^{target}:(.*)$", makefile, re.M)[1]
                assert "generate-flower-hub-secrets" in line.split(), line
        seen, written = self.run_up_all("FL_API_KEY=k\nFLOWER_SUPEREXEC_SECRET=keep\n")
        assert seen["FLOWER_SUPEREXEC_SECRET"] == written["FLOWER_SUPEREXEC_SECRET"] == "keep"
        assert len(written["FLOWER_SUPERVISOR_KEY"]) >= 32
        assert seen["FLOWER_SUPERVISOR_KEY"] == written["FLOWER_SUPERVISOR_KEY"]

    def test_the_example_ships_no_key(self):
        example = (REPO / ".env.development.example").read_text()
        assert re.search(r"^FL_API_KEY=$", example, re.M), "the example's key must be empty"
        for name in ("FLOWER_SUPEREXEC_SECRET", "FLOWER_SUPERVISOR_KEY"):
            assert re.search(rf"^{name}=$", example, re.M), f"the example's {name} must be empty"


DEV_KEYS = ("POSTGRES_PASSWORD", "AES_KEY_BASE64", "ADMIN_USER_PASSWORD")


class FirstRun(unittest.TestCase):
    """A first `make up` makes the env file it needs, and a placeholder left in one stops it (FLIP#2492).

    Real generators behind a stub `uv`, a stub `docker` recording what compose was handed.
    """

    def up(self, env_text: str | None, *extra: str, main_env_file: str = ".env.development"):
        """`make up-no-trust` in a scratch checkout: the result, compose's env (None if it never ran), the file."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "checkout"
            for rel in (*HUB_MAKEFILES, "flip-api/Makefile", ".env.development.example"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / rel, root / rel)
            env_file = root / main_env_file
            if env_text is not None:
                env_file.write_text(env_text)
            bin_dir = base / "bin"
            bin_dir.mkdir()
            seen = base / "compose-env.json"
            (bin_dir / "uv").write_text(  # `uv run python -m <module> <args>` -> the real module
                f"#!{sys.executable}\nimport runpy, sys\n"
                f"sys.path.insert(0, {str(REPO / 'flip-api' / 'src')!r})\n"
                "sys.argv = sys.argv[sys.argv.index('-m') + 1:]\n"
                "runpy.run_module(sys.argv[0], run_name='__main__')\n"
            )
            (bin_dir / "docker").write_text(
                f"#!{sys.executable}\nimport json, os, sys\n"
                "if 'compose' in sys.argv and 'up' in sys.argv:\n"
                f"    json.dump({{k: os.environ.get(k) for k in {DEV_KEYS!r}}}, open({str(seen)!r}, 'w'))\n"
            )
            for stub in bin_dir.iterdir():
                stub.chmod(0o755)
            excluded = {"MAKEFLAGS", "PROD", "HUB", "FLIP_INSTANCE", "FORCE", "ENV_FILE", *GENERATED, *DEV_KEYS}
            env = {key: value for key, value in os.environ.items() if key not in excluded}
            env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
            skipped = ("create-networks", "_ensure-fl-jobs-dir", "_ensure-object-store-dir", "_check-fl-provisioned")
            result = subprocess.run(
                ["make", "--no-print-directory", "-C", str(root), "up-no-trust", f"MAIN_ENV_FILE={main_env_file}"]
                + list(extra)
                + [f"--old-file={name}" for name in skipped],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            compose = json.loads(seen.read_text()) if seen.exists() else None
            text = env_file.read_text() if env_file.exists() else None
            return result, compose, text

    @staticmethod
    def last_values(text: str) -> dict[str, str]:
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line and not line.startswith("#"))

    def test_first_up_makes_the_env_file_and_starts_on_it(self):
        result, compose, text = self.up(None)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "First run: creating .env.development" in result.stdout
        values = self.last_values(text)
        for name in DEV_KEYS:
            with self.subTest(name=name):
                assert values[name]
                assert not values[name].startswith("<"), values[name]
                # make started again on the new file, so compose got the generated values, not placeholders.
                assert compose[name] == values[name]

    def test_a_second_instances_file_is_never_made(self):
        result, compose, text = self.up(None, main_env_file=".env.b.development")
        assert text is None
        assert compose is None

    def test_a_placeholder_stops_up_naming_the_key(self):
        result, compose, _ = self.up("FL_API_KEY=k\nAES_KEY_BASE64=<key>\nPOSTGRES_PASSWORD=<pw>\nOTHER=fine\n")
        assert result.returncode != 0
        assert "placeholder for: AES_KEY_BASE64 POSTGRES_PASSWORD" in result.stdout, result.stdout
        assert "make generate-dev-secrets" in result.stdout
        assert compose is None

    def test_an_indented_quoted_or_commented_placeholder_stops_up(self):
        text = 'FL_API_KEY=k\n  AES_KEY_BASE64=<key>\nPOSTGRES_PASSWORD="<pw>"\nADMIN_USER_PASSWORD=<pw> # set me\n'
        result, compose, _ = self.up(text)
        assert result.returncode != 0
        assert "placeholder for: ADMIN_USER_PASSWORD AES_KEY_BASE64 POSTGRES_PASSWORD" in result.stdout, result.stdout
        assert compose is None

    def test_a_value_after_the_placeholder_is_the_one_checked(self):
        # As CI writes it: the copied example's placeholder, then the real value appended.
        result, compose, _ = self.up("FL_API_KEY=k\nAES_KEY_BASE64=<key>\nAES_KEY_BASE64=real\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert compose is not None

    def test_an_existing_env_file_is_left_as_it_is(self):
        result, _, text = self.up("FL_API_KEY=k\nPOSTGRES_PASSWORD=mine\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert self.last_values(text)["POSTGRES_PASSWORD"] == "mine"  # pragma: allowlist secret
        assert "AES_KEY_BASE64" not in text


class FirstRunProvisionsFl(unittest.TestCase):
    """In development the FL check provisions a missing net before checking (FLIP#2492)."""

    def check(self, provision_missing: str):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "scripts").mkdir()
            shutil.copy(REPO / "scripts/check-fl-provisioned.sh", root / "scripts")
            workspace = root / "ws"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            calls = root / "make-calls"
            # A stub `make` that records the call and writes the marker the check looks for.
            (bin_dir / "make").write_text(
                f"#!{sys.executable}\nimport pathlib, sys\n"
                f"open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                "n = [a for a in sys.argv if a.startswith('NET_NUMBER=')][0].split('=')[1]\n"
                f"p = pathlib.Path({str(workspace)!r}) / f'net-{{n}}' / 'certificates' / 'ca.crt'\n"
                "p.parent.mkdir(parents=True, exist_ok=True); p.write_text('')\n"
            )
            (bin_dir / "make").chmod(0o755)
            (workspace / "net-1" / "certificates").mkdir(parents=True)
            (workspace / "net-1" / "certificates" / "ca.crt").write_text("")
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "FL_BACKEND": "flower",
                "NET_ENDPOINTS": '{"net-1": "a", "net-2": "b"}',
                "FL_PROVISIONED_DIR": str(workspace),
                "FL_PROVISION_MISSING": provision_missing,
            }
            result = subprocess.run(
                ["bash", "scripts/check-fl-provisioned.sh"], cwd=root, env=env, capture_output=True, text=True
            )
            return result, calls.read_text() if calls.exists() else ""

    def test_development_provisions_only_the_missing_net(self):
        result, calls = self.check("1")
        assert result.returncode == 0, result.stdout + result.stderr
        assert calls.splitlines() == ["--no-print-directory -C fl-services/flower provision NET_NUMBER=2"]

    def test_elsewhere_a_missing_net_still_fails(self):
        result, calls = self.check("")
        assert result.returncode != 0
        assert "net(s): net-2" in result.stderr
        assert calls == ""


if __name__ == "__main__":
    main()
