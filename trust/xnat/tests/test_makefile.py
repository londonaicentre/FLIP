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
"""trust/xnat/Makefile's in-place upgrade: where the directories are checked, and a backup that only
counts when complete (FLIP#1204).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from make_dry_run import KIT, dry_run, kit_with, main, run_target  # noqa: E402

# The kit file the recipes read: none, as in CI. KIT= alone would read this checkout's gitignored
# trust/.env.<CODE>.<env>, whose values (NIFTI_TO_SEG, MONAI_LABEL, XNAT_RESOLVE_IMAGE, ...) change the recipe.
NO_KIT_FILE = "KIT_FILE=/nonexistent/kit-file"


def _path_with(tmp: str, **stubs: str) -> str:
    """A PATH whose ``<tmp>/bin`` holds each stub (name -> script body) ahead of the real one."""
    bin_dir = Path(tmp) / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    return f"{bin_dir}:{os.environ['PATH']}"


class FirstInstallGuard(unittest.TestCase):
    """A first-install verb deletes XNAT's archive and database: on a deployed trust that holds any, it stops first."""

    # A local Docker context, whatever the developer's own is (an ssh one would send the check to that host).
    LOCAL_DOCKER = (
        '#!/bin/sh\ncase "$1 $2" in "context show") echo default ;; *) echo unix:///var/run/docker.sock ;; esac\n'
    )

    def _guard(self, data_dir: Path, *args: str, docker: str = LOCAL_DOCKER) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as stubs:
            return subprocess.run(
                ["make", "-s", "xnat-first-install-guard", "KIT=SCR", NO_KIT_FILE, f"XNAT_DATA_DIR={data_dir}", *args],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "PATH": _path_with(stubs, docker=docker)},
                capture_output=True,
                text=True,
            )

    def test_a_deployed_trust_that_holds_data_is_refused_before_anything_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "archive").mkdir()
            (Path(tmp) / "archive" / "scan.dcm").touch()
            refused = self._guard(Path(tmp), "HUB=prod")
            assert refused.returncode != 0
            assert "holds XNAT data" in refused.stdout
            assert "upgrade-trust KIT=SCR HUB=prod" in refused.stdout
            assert "RESET_XNAT=1" in refused.stdout
            assert self._guard(Path(tmp), "HUB=prod", "RESET_XNAT=1").returncode == 0, "the deliberate wipe"
            assert self._guard(Path(tmp)).returncode == 0, "development resets as before"

    def test_a_symlinked_data_dir_is_looked_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "volume" / "archive").mkdir(parents=True)
            (Path(tmp) / "volume" / "archive" / "scan.dcm").touch()
            (Path(tmp) / "xnat").symlink_to(Path(tmp) / "volume")
            assert self._guard(Path(tmp) / "xnat", "HUB=prod").returncode != 0

    def test_a_context_that_does_not_resolve_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            refused = self._guard(Path(tmp), "HUB=prod", docker="#!/bin/sh\nexit 1\n")
            assert refused.returncode != 0
            assert "could not be checked" in refused.stdout

    def test_a_first_install_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "archive").mkdir()  # what prepare-host-dirs leaves: directories, no files
            assert self._guard(Path(tmp), "HUB=prod").returncode == 0
            assert self._guard(Path(tmp) / "absent", "HUB=prod").returncode == 0

    def test_the_guard_runs_before_xnat_or_the_trust_is_stopped(self):
        up_xnat = dry_run("up-xnat", subdir="trust/xnat")
        assert up_xnat.index("xnat-first-install-guard") < up_xnat.index("down-xnat")
        makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text()
        restart = makefile.split("\nrestart-trust:\n", 1)[1].split("\n\n", 1)[0]
        assert restart.index("$(xnat_reset_guard)") < restart.index("down-trust")
        ec2 = makefile.split("\nup-trust-ec2: ", 1)[1].split("\n\n", 1)[0]
        assert "$(xnat_reset_guard)" in ec2
        ec2_root = (Path(__file__).resolve().parents[2] / "deploy/terraform/aws/ec2/Makefile").read_text()
        deploy = ec2_root.split("\ndeploy: ", 1)[1].split("\n\n", 1)[0]
        assert deploy.index("xnat-first-install-guard") < deploy.index("down-trust-ec2")
        assert "RESET_XNAT=1" not in deploy, "the EC2 deploy is a first install, not a standing override"


class UpgradeXnat(unittest.TestCase):
    recipe: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.recipe = dry_run("upgrade-xnat", subdir="trust/xnat")

    def test_upgrade_xnat_refuses_a_port_collision_before_the_backup(self):
        """A kit from before the FLIP#993 split sets only XNAT_PORT, so the web port derives from it.

        xnat-reset always refused that; the upgrade deployed it, and xnat-web crash-looped on the one
        port published twice (BDMS, v0.8.0 to v0.15.0). The guard must run before anything changes.
        """
        out = self.recipe
        guard = "bash scripts/xnat_check_ports.sh"
        assert guard in out, f"upgrade-xnat has no port guard:\n{out}"
        assert out.index(guard) < out.index("xnat-backup"), f"the guard must come first:\n{out}"
        assert "must differ" in (Path(__file__).resolve().parents[1] / "scripts" / "xnat_check_ports.sh").read_text()

    def test_the_port_guard_refuses_a_kit_it_did_not_read(self):
        """With no kit read both ports fall back to one default: say so, not that the ports collide."""
        for kit, message in (("", "KIT is required"), ("NOPE", ".env.NOPE.prod not found")):
            result = run_target("xnat-check-ports", f"KIT={kit}", subdir="trust/xnat")
            assert result.returncode != 0, result.stdout
            assert message in result.stdout, result.stdout
            assert "must differ" not in result.stdout, result.stdout

    def test_upgrade_xnat_checks_ownership_where_the_directories_are(self):
        """With a remote (ssh://) docker context the XNAT dirs live on the trust host (FLIP#1204).

        An EC2 node's upgrade drives upgrade-xnat from the admin workstation, so a bare `stat -c` reads
        this machine's filesystem (and fails outright on BSD stat) instead of the trust host's —
        the same split xnat-reset already makes.
        """
        out = self.recipe
        assert "ssh://*)" in out, f"upgrade-xnat has no remote-context branch:\n{out}"
        assert 'ssh "$xnat_ctx" "stat -c' in out, f"the remote branch must stat over ssh:\n{out}"
        assert "Fix: ssh $xnat_ctx sudo chown" in out, f"the remote remedy must be runnable on the host:\n{out}"

    def test_upgrade_xnat_creates_the_mount_sources_before_checking_them(self):
        """A site installed before FLIP#1818 has no prearchive dir; Swarm fails a task whose mount source is missing."""
        out = self.recipe
        assert out.index("xnat-web-dirs KIT=SCR") < out.index("owned="), out

    def test_upgrade_xnat_backs_up_before_redeploying(self):
        out = self.recipe
        assert "xnat-backup KIT=SCR" in out, out
        assert out.index("xnat-backup KIT=SCR") < out.index("docker stack deploy"), out

    def test_upgrade_xnat_takes_the_migration_dump_while_the_old_db_still_runs(self):
        """The new image cannot read the old cluster, so its dump has to exist before the deploy (FLIP#1812)."""
        out = self.recipe
        assert out.index("xnat-backup KIT=SCR") < out.index("xnat-db-migrate-dump KIT=SCR"), out
        assert out.index("xnat-db-migrate-dump KIT=SCR") < out.index("docker stack deploy"), out

    def test_upgrade_xnat_drops_a_dump_the_deploy_did_not_use(self):
        """A kit pinning the old release keeps the old database live, and its dump goes stale."""
        out = self.recipe
        assert out.index("docker stack deploy") < out.index("xnat-db-drop-unused-dump KIT=SCR"), out

    def test_upgrade_xnat_drops_the_dump_when_the_deploy_fails(self):
        """The old server may stay up after a failed deploy, and a later one would restore that dump."""
        deploy = next(line for line in self.recipe.replace("\\\n", "").splitlines() if "docker stack deploy" in line)
        assert deploy.rstrip().endswith("xnat_db_drop_unused_dump.sh; exit 1; }"), deploy


# A stand-in for docker, for the xnat-db major-upgrade targets: every call is logged to $CALLS, `ps`
# finds the db, `exec … cat …PG_VERSION` answers $CURRENT, and `exec -i` logs which script came on stdin.
STUB_DOCKER_DB = r"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$1" in
  ps) [[ "$*" == *"service.name="*"_xnat-db"* ]] && echo stub-xnat-db; exit 0 ;;
  exec)
    if [ "$2" = -i ]; then
      script=$(cat)
      [[ "$script" == *"pg_dump -Fc"* ]] && echo "stdin: migrate-dump" >> "$CALLS"
      [[ "$script" == *"Removed the unused migration dump"* ]] && echo "stdin: drop-unused-dump" >> "$CALLS"
      [[ "$script" == *"pg_dump -Fc"* && -n "$DUMP_FAILS" ]] && exit 1
      [[ "$script" == *"-exec rm -rf"* ]] && echo "stdin: remove-old-cluster" >> "$CALLS"
      exit 0
    fi
    echo "$CURRENT"; exit 0 ;;
esac
exit 0
"""


class XnatDbMajorUpgrade(unittest.TestCase):
    """xnat-db-migrate-dump and xnat-db-remove-old-cluster, run for real against a stub docker (FLIP#1812)."""

    def _run(self, target: str, *extra: str, current: str = "12", fails: bool = False, **env: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            calls = Path(tmp) / "calls"
            result = run_target(
                target,
                *extra,
                subdir="trust/xnat",
                env={"PATH": _path_with(tmp, docker=STUB_DOCKER_DB), "CALLS": str(calls), "CURRENT": current, **env},
            )
            assert (result.returncode != 0) == fails, result.stdout + result.stderr
            return calls.read_text().splitlines() if calls.exists() else []

    def test_an_older_cluster_is_dumped_after_xnat_web_stops(self):
        calls = self._run("xnat-db-migrate-dump", current="12")
        scale = next(i for i, c in enumerate(calls) if c.startswith("service scale") and c.endswith("_xnat-web=0"))
        dump = next(i for i, c in enumerate(calls) if c.startswith("exec -i stub-xnat-db sh -s 16"))
        assert scale < dump, calls
        assert calls[dump + 1] == "stdin: migrate-dump", calls

    def test_a_cluster_already_on_the_major_is_left_alone(self):
        calls = self._run("xnat-db-migrate-dump", current="16")
        assert not any(c.startswith(("service scale", "exec -i")) for c in calls), calls

    def test_a_failed_dump_starts_xnat_web_again(self):
        """Nothing was upgraded, so the site must not stay down on a full disk."""
        calls = self._run("xnat-db-migrate-dump", fails=True, DUMP_FAILS="1")
        assert calls[-1].startswith("service scale --detach "), calls
        assert calls[-1].endswith("_xnat-web=1"), calls

    def test_a_major_that_is_not_a_number_is_refused_not_read_as_already_moved(self):
        calls = self._run("xnat-db-migrate-dump", current="", fails=True)
        assert not any(c.startswith(("service scale", "exec -i")) for c in calls), calls

    def test_the_unused_dump_check_runs_in_the_db(self):
        calls = self._run("xnat-db-drop-unused-dump")
        assert "stdin: drop-unused-dump" in calls, calls

    def test_removing_the_old_cluster_needs_yes(self):
        for extra, expected in (
            ((), "exec -i stub-xnat-db sh -s --"),
            (("YES=1",), "exec -i stub-xnat-db sh -s -- --delete"),
        ):
            with self.subTest(extra=extra):
                calls = self._run("xnat-db-remove-old-cluster", *extra)
                assert expected in [c.strip() for c in calls], calls
                assert "stdin: remove-old-cluster" in calls, calls


# A stand-in for the docker CLI, just enough of it for xnat-backup: `ps` finds the db by its service
# label (NO_DB hides it), `exec` is the db container's `pg_dumpall | gzip` (DUMP=ok|fail|truncated),
# `context` is a local daemon, and `run <HOST_TOOLS_IMAGE> …` runs the command here — under bash, as the
# containers' busybox sh has pipefail and dash does not — with each `-v src:dst` mount rewritten
# to its host path.
STUB_DOCKER = r"""#!/bin/bash
case "$1" in
  context)
    [ "$2" = show ] && echo default
    [ "$2" = inspect ] && echo unix:///var/run/docker.sock
    exit 0 ;;
  ps)
    [ -z "$NO_DB" ] && [[ "$*" == *"service.name="*"_xnat-db"* ]] && echo "stub-xnat-db"
    exit 0 ;;
  exec)
    {
      printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE xnat;\n'
      [ "$DUMP" = truncated ] || printf -- '--\n-- PostgreSQL database cluster dump complete\n--\n\n'
    } | gzip -c
    # fail: the stream looks complete but pg_dumpall's exit status says otherwise — only
    # pipefail can see that, the completion-trailer check cannot.
    [ "$DUMP" = fail ] && { echo "pg_dumpall: error: query failed" >&2; exit 1; }
    exit 0 ;;
  run)
    shift; mounts=()
    while [ $# -gt 0 ]; do
      case "$1" in
        --rm|-i) shift ;;
        --user) [ -n "$RUN_USERS" ] && echo "$2" >> "$RUN_USERS"; shift 2 ;;
        -v) mounts+=("$2"); shift 2 ;;
        ghcr.io/londonaicentre/mirror/library/busybox:*@sha256:*) shift; break ;;
        *) shift ;;
      esac
    done
    args=()
    for a in "$@"; do
      for m in "${mounts[@]}"; do
        src="${m%%:*}"; dst="${m#*:}"
        a="${a//$dst\//$src/}"; [ "$a" = "$dst" ] && a="$src"
      done
      args+=("$a")
    done
    [ "${args[0]}" = sh ] && args[0]=bash
    exec "${args[@]}" ;;
esac
exit 0
"""


class XnatBackup(unittest.TestCase):
    """xnat-backup, run for real against a stub docker: only a complete dump counts as a backup."""

    def _backup(
        self,
        *,
        locked_backups: bool = False,
        locked_data: bool = False,
        open_backups: bool = False,
        extra_kit: str = "",
        **env: str,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            path = _path_with(tmp, docker=STUB_DOCKER)
            data = Path(tmp) / "xnat"
            data.mkdir()
            if open_backups:  # a backups/ an earlier upgrade left readable by every host user
                (data / "backups").mkdir()
                (data / "backups").chmod(0o755)
            if locked_backups:  # a backups/ an earlier upgrade made as root: this uid cannot write it
                (data / "backups").mkdir(mode=0o555)
            if locked_data:  # no backups/ yet, in a data dir this uid cannot write
                data.chmod(0o555)
            users = Path(tmp) / "run-users"
            try:
                result = run_target(
                    "xnat-backup",
                    subdir="trust/xnat",
                    kit=kit_with("XNAT_DATA_DIR=/nonexistent/xnat", f"XNAT_DATA_DIR={data}") + extra_kit,
                    env={"PATH": path, "RUN_USERS": str(users), **env},
                )
                backups = data / "backups"
                kept = sorted(b.name for b in backups.glob("*.sql.gz")) if backups.exists() else []
                written = (backups, *backups.glob("*.sql.gz")) if kept else ()
                self.modes = [oct(p.stat().st_mode & 0o777) for p in written]
            finally:
                if locked_backups:
                    (data / "backups").chmod(0o755)
                data.chmod(0o755)
            self.run_users = users.read_text().split() if users.exists() else []
            return result.returncode, result.stdout + result.stderr, kept

    def test_a_complete_dump_is_kept(self):
        code, out, kept = self._backup(DUMP="ok")
        assert code == 0, out
        assert len(kept) == 1, (kept, out)

    def test_the_dump_is_readable_by_its_owner_only(self):
        """It holds every XNAT password hash and token secret, so no other user of the host may read it."""
        for open_backups in (False, True):
            with self.subTest(open_backups=open_backups):
                code, out, _ = self._backup(DUMP="ok", open_backups=open_backups)
                assert code == 0, out
                assert self.modes == ["0o700", "0o600"], f"backups/ and the dump are {self.modes}\n{out}"

    def test_a_failed_dump_fails_and_leaves_no_file(self):
        """pg_dumpall's exit status fails the backup even when its stream looks complete (pipefail)."""
        code, out, kept = self._backup(DUMP="fail")
        assert code != 0, out
        assert kept == [], kept
        assert "no backup was kept" in out, out

    def test_a_dump_without_its_completion_trailer_is_not_a_backup(self):
        code, out, kept = self._backup(DUMP="truncated")
        assert code != 0, out
        assert kept == [], kept

    def test_every_container_writes_as_the_xnat_uid(self):
        """Not root: the backups stay the operator's under FLIP_UID, and xnat-reset still owns the tree (FLIP#1731)."""
        code, out, _ = self._backup(DUMP="ok")
        assert code == 0, out
        assert self.run_users, "no container was run with --user"
        assert set(self.run_users) == {"1001:1001"}, self.run_users
        code, out, _ = self._backup(DUMP="ok", extra_kit="FLIP_UID=4242\nFLIP_GID=4243\n")
        assert code == 0, out
        assert set(self.run_users) == {"4242:4243"}, self.run_users

    def test_a_backups_dir_the_uid_cannot_write_is_refused_before_dumping(self):
        """Upgrades before FLIP#1731 made backups/ as root: refuse, naming the chown, and dump nothing."""
        if os.getuid() == 0:
            self.skipTest("root writes a 0555 directory anyway")
        code, out, kept = self._backup(DUMP="ok", locked_backups=True)
        assert code != 0, out
        assert "chown -R 1001:1001" in out, out
        assert "Backing up" not in out, "refused before dumping"
        assert kept == [], kept

    def test_a_data_dir_the_uid_cannot_create_backups_in_names_that_dir(self):
        """No backups/ yet: the fix is to create it for the uid, not to chown a path that is not there."""
        if os.getuid() == 0:
            self.skipTest("root writes a 0555 directory anyway")
        code, out, kept = self._backup(DUMP="ok", locked_data=True)
        assert code != 0, out
        assert "is not writable by uid 1001:1001, which creates backups/ in it" in out, out
        assert "&& chown 1001:1001" in out, out
        assert "chown -R" not in out, out
        assert "Backing up" not in out, "refused before dumping"

    def test_no_running_db_is_a_refusal(self):
        """Its one caller is upgrade-xnat: no db to dump means no upgrade, never a skipped backup."""
        code, out, _ = self._backup(NO_DB="1")
        assert code != 0, out
        assert "refusing to upgrade XNAT without a dump" in out, out


class XnatWebDirs(unittest.TestCase):
    """xnat-web-dirs, run for real against a stub docker: a live site gets the mount sources it lacks (FLIP#1818)."""

    def _run(self, data: Path, tmp: str) -> subprocess.CompletedProcess[str]:
        self.users = Path(tmp) / "run-users"
        return run_target(
            "xnat-web-dirs",
            subdir="trust/xnat",
            kit=kit_with("XNAT_DATA_DIR=/nonexistent/xnat", f"XNAT_DATA_DIR={data}"),
            env={"PATH": _path_with(tmp, docker=STUB_DOCKER), "RUN_USERS": str(self.users)},
        )

    def test_a_site_without_a_prearchive_gets_one_as_the_xnat_uid(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            study = data / "xnat-data" / "archive" / "study.dcm"
            study.parent.mkdir(parents=True)
            study.write_text("x")
            result = self._run(data, tmp)
            assert result.returncode == 0, result.stdout + result.stderr
            assert (data / "xnat-data" / "prearchive").is_dir()
            assert study.exists(), "an upgrade keeps the data"
            assert self.users.read_text().split() == ["1001:1001"], "made as xnat-web's uid, not root"

    def test_an_xnat_data_dir_the_uid_cannot_write_names_the_chown(self):
        """Recursive: a tree a root xnat-web wrote would otherwise pass here and fail upgrade-xnat's check."""
        if os.getuid() == 0:
            self.skipTest("root writes a 0555 directory anyway")
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            (data / "xnat-data" / "archive").mkdir(parents=True)
            (data / "xnat-data").chmod(0o555)
            try:
                result = self._run(data, tmp)
            finally:
                (data / "xnat-data").chmod(0o755)
            assert result.returncode != 0, result.stdout
            assert f"chown -R 1001:1001 {data}/xnat-data" in result.stdout, result.stdout

    def test_a_tree_without_an_archive_is_refused_and_left_alone(self):
        """A kit whose XNAT_DATA_DIR is not the site's tree must not get empty dirs the ownership check accepts."""
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            data.mkdir()
            result = self._run(data, tmp)
            assert result.returncode != 0, result.stdout
            assert f"{data}/xnat-data/archive does not exist" in result.stdout, result.stdout
            assert not (data / "xnat-data").exists(), "nothing is created in a tree that is not the site's"

    def test_a_docker_failure_is_not_reported_as_an_ownership_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _path_with(tmp, docker="#!/bin/sh\nexit 125\n")
            result = run_target("xnat-web-dirs", subdir="trust/xnat", env={"PATH": path})
            assert result.returncode != 0, result.stdout
            assert "docker run failed" in result.stdout, result.stdout
            assert "chown" not in result.stdout, result.stdout


class XnatImageRegistry(unittest.TestCase):
    """The registry `docker stack deploy` substitutes into the XNAT images, from make's environment (FLIP#1480)."""

    ECR = "111122223333.dkr.ecr.eu-west-2.amazonaws.com/ghcr/londonaicentre/"
    STACK = (Path(__file__).resolve().parents[1] / "docker-compose-stack.yml").read_text()

    def _images(self, *extra: str, **env: str) -> list[str]:
        result = run_target(
            "__registry",
            "-s",
            *extra,
            subdir="trust/xnat",
            probe="__registry: ; @echo registry=[$$DOCKER_REGISTRY]\n",
            kit=KIT + f"DOCKER_REGISTRY={self.ECR}\n",
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        match = re.search(r"^registry=\[(.*)\]$", result.stdout, re.MULTILINE)
        assert match, result.stdout
        images = re.findall(r"image: \$\{DOCKER_REGISTRY\}(\S+)", self.STACK)
        assert images, "the stack no longer takes its registry from DOCKER_REGISTRY"
        return [match.group(1) + image for image in images]

    def test_a_deployed_trust_pulls_xnat_from_ghcr_whatever_the_kit_says(self):
        """An older kit and the admin's exported hub env can both still name an LZA hub's ECR cache."""
        for image in self._images(DOCKER_REGISTRY=self.ECR):
            assert image.startswith("ghcr.io/londonaicentre/xnat-"), image

    def test_development_with_an_empty_registry_runs_local_images(self):
        for image in self._images("HUB=", HUB="", DOCKER_REGISTRY=""):
            assert image.startswith("xnat-"), image


class UpXnatBuild(unittest.TestCase):
    """`make up BUILD=true` builds the XNAT images from this checkout and deploys exactly those.

    The swarm agent re-pulls a tag on every deploy and keeps a local image only when that pull
    fails, so the build goes to the unpublished `dev` tag: tagged `stag`, it would be replaced
    by the registry's `stag` and the stack would run images built from another commit.
    """

    def test_build_true_builds_then_deploys_the_local_tag(self):
        out = dry_run("up-xnat", "BUILD=true", subdir="trust/xnat")
        for image in ("xnat-web", "xnat-db", "xnat-nginx"):
            assert f"{image}:dev " in out, f"{image} is not built at :dev:\n{out}"
        assert "XNAT_TAG=dev" in out, out
        assert '--resolve-image "never"' in out, out
        # Built before the running stack is torn down, so a failed build leaves it up.
        assert out.index("docker build") < out.index("down-xnat"), out

    def test_xnat_web_pulls_its_base_unless_told_not_to(self):
        """The Tomcat base tag moves; XNAT_BUILD_PULL= is the build on a host with no registry route."""
        assert "docker build --pull " in dry_run("up-xnat", "BUILD=true", subdir="trust/xnat")
        assert "--pull" not in dry_run("up-xnat", "BUILD=true", "XNAT_BUILD_PULL=", subdir="trust/xnat")

    def test_a_command_line_xnat_tag_names_the_build(self):
        """Tags are daemon-wide: a second stack on the host (a release check) keeps off the shared :dev."""
        out = dry_run("up-xnat", "BUILD=true", "XNAT_TAG=rel0130", subdir="trust/xnat")
        for image in ("xnat-web", "xnat-db", "xnat-nginx"):
            assert f"{image}:rel0130 " in out, f"{image} is not built at :rel0130:\n{out}"
        assert "XNAT_TAG=rel0130" in out, out
        assert ":dev" not in out, out
        assert '--resolve-image "never"' in out, out

    def test_a_kit_xnat_tag_is_a_pull_pin_not_a_build_tag(self):
        out = dry_run("up-xnat", "BUILD=true", subdir="trust/xnat", kit=KIT + "XNAT_TAG=stag\n")
        assert "xnat-web:dev " in out, out
        assert "XNAT_TAG=dev" in out, out

    def test_default_up_xnat_builds_nothing_and_deploys_the_kit_tag(self):
        out = dry_run("up-xnat", subdir="trust/xnat")
        assert "docker build" not in out, out
        assert "XNAT_TAG=sha-badcff1" in out, out

    def test_an_inherited_xnat_tag_does_not_beat_the_kit(self):
        """`make -C trust/xnat test` exports XNAT_TAG=stag (no kit there) into every test's environment."""
        with mock.patch.dict(os.environ, {"XNAT_TAG": "stag"}):
            out = dry_run("up-xnat", subdir="trust/xnat")
        assert "XNAT_TAG=sha-badcff1" in out, out


# Neither sudo nor a root container may be reached on the non-root path (FLIP#1723).
REFUSING = {
    "sudo": '#!/bin/sh\necho "STUB: sudo called" >&2\nexit 1\n',
    "docker": '#!/bin/sh\ncase "$1" in\n  context)\n    [ "$2" = show ] && echo default\n'
    '    [ "$2" = inspect ] && echo unix:///var/run/docker.sock\n    exit 0 ;;\nesac\n'
    'echo "STUB: docker $1 called" >&2\nexit 1\n',
}


XNAT_SUBDIRS = ("tomcat_logs", "archive", "build", "cache", "prearchive", "../xnat-db-data")


class XnatDirsWithoutRoot(unittest.TestCase):
    """xnat-reset's local prod branch and xnat-prepare-dirs, run for real as a non-root user: no sudo, no
    root container (FLIP#1723). As the container uid (a kit's FLIP_UID, FLIP#1731) the reset provisions the
    tree itself; as anyone else it deletes nothing and only checks."""

    def _run(self, target: str, data: Path, tmp: str, uid: int | None = None) -> subprocess.CompletedProcess[str]:
        return run_target(
            target,
            f"XNAT_DATA_DIR={data}",
            f"XNAT_CONTAINER_UID={os.getuid() if uid is None else uid}",
            f"XNAT_CONTAINER_GID={os.getgid() if uid is None else uid}",
            subdir="trust/xnat",
            env={"PATH": _path_with(tmp, **REFUSING)},
        )

    def setUp(self):
        if os.getuid() == 0:
            self.skipTest("running as root takes the direct branch")
        self.other_uid = os.getuid() + 1

    def test_prepare_dirs_then_reset_completes_without_escalating(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            prepared = self._run("xnat-prepare-dirs", data, tmp)
            assert prepared.returncode == 0, prepared.stdout + prepared.stderr
            for name in XNAT_SUBDIRS:
                assert (data / "xnat-data" / name).is_dir(), name
            reset = self._run("xnat-reset", data, tmp)
            assert reset.returncode == 0, reset.stdout + reset.stderr
            assert "STUB:" not in reset.stderr, reset.stderr

    def test_the_container_uid_provisions_and_wipes_the_tree_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            reset = self._run("xnat-reset", data, tmp)
            assert reset.returncode == 0, reset.stdout + reset.stderr
            assert "resetting it without root (FLIP#1731)" in reset.stdout, reset.stdout
            for name in XNAT_SUBDIRS:
                assert (data / "xnat-data" / name).is_dir(), name
            left = data / "xnat-data" / "archive" / "study.dcm"
            left.write_text("x")
            again = self._run("xnat-reset", data, tmp)
            assert again.returncode == 0, again.stdout + again.stderr
            assert not left.exists(), "a first install starts XNAT fresh"
            assert "STUB:" not in reset.stderr + again.stderr, reset.stderr + again.stderr

    def test_another_uids_tree_with_files_is_refused_not_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "xnat"
            left = data / "xnat-data" / "archive" / "study.dcm"
            left.parent.mkdir(parents=True)
            left.write_text("x")
            reset = self._run("xnat-reset", data, tmp, uid=self.other_uid)
            assert reset.returncode != 0, reset.stdout
            assert "from an earlier install" in reset.stdout, reset.stdout
            assert f"uid {os.getuid()} cannot wipe and re-create the tree for uid {self.other_uid}." in reset.stdout, (
                reset.stdout
            )
            assert f"rm -rf {data} && make -C trust prepare-host-dirs KIT=SCR HUB=prod" in reset.stdout, reset.stdout
            assert left.exists(), "a non-root reset must delete nothing"
            assert "STUB:" not in reset.stderr, reset.stderr

    def test_another_uids_missing_tree_names_prepare_host_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            reset = self._run("xnat-reset", Path(tmp) / "absent", tmp, uid=self.other_uid)
            assert reset.returncode != 0, reset.stdout
            assert "make -C trust prepare-host-dirs KIT=SCR HUB=prod" in reset.stdout, reset.stdout
            assert not (Path(tmp) / "absent").exists(), "another uid's tree is not created"
            assert "STUB:" not in reset.stderr, reset.stderr


if __name__ == "__main__":
    main()
