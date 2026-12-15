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
"""trust/Makefile's upgrade verb never reaches a first-install step (FLIP#1204).

`up-trust` seeds an empty OMOP / Orthanc and runs `xnat-reset`; `upgrade-trust` exists so a live
site can move to a release without either. These
dry-run the targets against a scratch kit, so a refactor that reuses up-trust's prerequisites
fails here rather than on a live site.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))

from make_dry_run import KIT, assert_data_safe, dry_run, kit_with, main, run_target  # noqa: E402

# fl_client_key("abc-123_x"), pinned alike in the services, the trust Makefile and the Helm chart.
PINNED_FL_CLIENT_KEY = "a388d819a22203daba57bef3eaa6fbd4abb10a6a720f7630a91756672adce472"  # pragma: allowlist secret

# What reload-governance runs once make has resolved the services (FLIP#2324).
RELOAD_SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "scripts" / "reload_governance.sh"

# The scratch kit as a site that never set the two data dirs.
DATA_DIRS_UNSET = kit_with("ORTHANC_STORAGE_DIR=/nonexistent/orthanc\nOMOP_DATA_DIR=/nonexistent/omop\n", "")


class UpgradeTrust(unittest.TestCase):
    def test_upgrade_trust_pulls_recreates_and_upgrades_xnat_without_reset(self):
        out = dry_run("upgrade-trust", "TAG=v0.6.0", "YES=1")
        assert "site_upgrade.py plan" in out, out
        assert "_upgrade-trust-apply" in out, out
        assert_data_safe(out, "upgrade-trust")

    def test_apply_phase_names_the_tag_only_via_the_kit(self):
        """The apply sub-make re-includes the kit, so the tag it uses is whatever the resolver wrote."""
        out = dry_run("_upgrade-trust-apply")
        assert "compose" in out, out
        assert " pull" in out, out
        assert " up -d" in out, out
        assert "upgrade-xnat" in out, out
        assert "sha-badcff1" in out, out  # printed from the kit, not from TAG=
        assert_data_safe(out, "_upgrade-trust-apply")

    def test_apply_phase_re_applies_the_read_only_role_after_the_recreate(self):
        """The database outlives the upgrade, and the postgres entrypoint provisions the role at first initdb only:
        the grants come from the image just pulled, by the script that image ships, and a failure does not stop
        the upgrade before XNAT's."""
        out = dry_run("_upgrade-trust-apply")
        assert "/docker-entrypoint-initdb.d/50_create_readonly_users.sh" in out, out
        assert out.index(" up -d") < out.index("50_create_readonly_users.sh") < out.index("upgrade-xnat"), out
        assert "com.docker.compose.service=omop-db" in out, out
        assert "make -C trust omop-db-roles KIT=SCR HUB=prod" in out, out

    def test_a_resumed_apply_skips_the_xnat_backup_it_already_took(self):
        """After a layout move stopped XNAT, its backup cannot run again: XNAT_PREPARED=1 resumes past it."""
        assert "xnat-upgrade-prepare" in dry_run("_upgrade-trust-apply")
        out = dry_run("_upgrade-trust-apply", "XNAT_PREPARED=1")
        assert "xnat-upgrade-prepare" not in out, out
        assert "migrate-trust-layout" in out, out

    def test_the_role_target_runs_only_the_role_script(self):
        out = dry_run("omop-db-roles")
        assert "50_create_readonly_users.sh" in out, out
        assert_data_safe(out, "omop-db-roles")

    def test_apply_phase_claims_only_what_it_did(self):
        """`up -d` returns before any container is healthy, so the last line names the checks still owed."""
        last = dry_run("_upgrade-trust-apply").split("upgrade-xnat", 1)[1]
        for overclaim in ("is on sha-badcff1", "✅"):
            assert overclaim not in last, last
        for needle in (
            "kit pinned to sha-badcff1",
            "were not checked",
            "docker compose -p flip-trust ps",
            "hub_key_match=true",
        ):
            assert needle in last, (needle, last)

    def test_apply_phase_honours_a_cpu_only_override(self):
        """The EC2 root's upgrade passes NUM_AVAILABLE_GPUS=0: it must beat a template kit's 1 (FLIP#1204).

        The EC2 node is GPU-less; with the kit's value the apply phase adds the GPU overlay and the
        recreated fl-client fails with "could not select device driver nvidia".
        """
        gpu_kit = kit_with("NUM_AVAILABLE_GPUS=0", "NUM_AVAILABLE_GPUS=1")
        assert ".gpu.yml" in dry_run("_upgrade-trust-apply", kit=gpu_kit), "a GPU kit should get the overlay"
        out = dry_run("_upgrade-trust-apply", "NUM_AVAILABLE_GPUS=0", kit=gpu_kit)
        assert ".gpu.yml" not in out, f"the CPU-only override did not drop the GPU overlay:\n{out}"

    def test_apply_phase_prepares_the_membership_store_before_compose_does(self):
        """A site upgrading into the membership store (FLIP#857) has no directory for it; compose would create it
        root-owned and the non-root data-access-api would disable the store. The production default is absolute and
        prepared by a container on the docker host, so it also works over a remote DOCKER_CONTEXT (EC2)."""
        out = dry_run("_upgrade-trust-apply")
        assert 'dir="/opt/flip/cohort-snapshots/trust-9"; owner="1000:1000"' in out, out
        assert out.index('dir="/opt/flip/cohort-snapshots/trust-9"') < out.index(" up -d"), out

    def test_compose_mounts_the_directory_the_makefile_prepared(self):
        """One resolved path: the Makefile's default and the compose default can no longer disagree."""
        out = dry_run("_upgrade-trust-apply")
        assert 'COHORT_SNAPSHOT_STORAGE_DIR="/opt/flip/cohort-snapshots/trust-9"' in out, out
        kit = KIT + "COHORT_SNAPSHOT_STORAGE_DIR=/srv/flip/members\n"  # pragma: allowlist secret
        out = dry_run("_upgrade-trust-apply", kit=kit)
        assert 'dir="/srv/flip/members"' in out, out
        assert 'COHORT_SNAPSHOT_STORAGE_DIR="/srv/flip/members"' in out, out

    def test_omop_and_orthanc_dirs_have_one_default_and_compose_is_handed_it(self):
        """An unset OMOP_DATA_DIR / ORTHANC_STORAGE_DIR on a deployed kit is the prod compose's own fallback, which
        a running site already mounts, and compose is handed the path the Makefile prepared (FLIP#2047)."""
        omop, pacs = "/opt/flip/omop/db_data", "/opt/flip/orthanc/orthanc-storage"
        compose = (Path(__file__).resolve().parents[1] / "deploy" / "compose" / "compose_trust.prod.yml").read_text()
        assert f"${{OMOP_DATA_DIR:-{omop}}}:" in compose, "the prod compose's OMOP fallback moved"
        assert f"${{ORTHANC_STORAGE_DIR:-{pacs}}}:" in compose, "the prod compose's Orthanc fallback moved"
        out = dry_run("up-trust", kit=DATA_DIRS_UNSET)
        assert f'omop="{omop}"; pacs="{pacs}"' in out, out
        up = next(line for line in out.splitlines() if "docker compose" in line and " up -d" in line)
        assert f'OMOP_DATA_DIR="{omop}"' in up, up
        assert f'ORTHANC_STORAGE_DIR="{pacs}"' in up, up

    def test_a_line_the_kit_sets_reaches_compose_from_the_kit_alone(self):
        """Make and compose parse a kit line differently (make keeps quotes and does not expand ~), and the
        shell environment beats --env-file: handing compose make's reading could move a live site's mount."""
        quoted = kit_with("OMOP_DATA_DIR=/nonexistent/omop", 'OMOP_DATA_DIR="/srv/flip/omop"')
        pacs = "ORTHANC_STORAGE_DIR=/nonexistent/orthanc"  # pragma: allowlist secret
        for kit in (KIT, quoted, kit_with(pacs, "ORTHANC_STORAGE_DIR=~/pacs")):
            for target in ("up-trust", "_upgrade-trust-apply"):
                out = dry_run(target, kit=kit)
                up = next(line for line in out.splitlines() if "docker compose" in line and " up -d" in line)
                assert "--env-file" in up, up
                for var in ("OMOP_DATA_DIR=", "ORTHANC_STORAGE_DIR="):
                    assert var not in up, (var, up)

    def test_build_without_a_kit_gets_no_kit_data_dirs(self):
        result = run_target("build", "KIT=", dry=True, hub="")
        assert result.returncode == 0, result.stderr
        build = next(line for line in result.stdout.splitlines() if "docker compose" in line)
        assert "OMOP_DATA_DIR=" not in build, build
        assert build.count("ORTHANC_STORAGE_DIR=") == 1, build

    def test_development_keeps_every_store_in_one_folder_named_by_trust_code(self):
        result = run_target("up-trust", kit=DATA_DIRS_UNSET, dry=True, hub="")
        assert result.returncode == 0, result.stderr
        out = result.stdout
        assert '/trust/data/SCR/omop"; pacs="' in out, out
        assert '/trust/data/SCR/orthanc"' in out, out
        assert '/trust/data/SCR/cohort-snapshots"' in out, out
        assert "/opt/flip/omop" not in out, out
        assert "/opt/flip/orthanc" not in out, out

    def test_flip_data_root_holds_every_store_the_kit_does_not_name(self):
        """One kit line moves every store (FLIP#2113): what the recipes prepare and what compose mounts agree."""
        stores = ("ORTHANC_STORAGE_DIR", "OMOP_DATA_DIR", "XNAT_DATA_DIR", "BASE_IMAGES_DOWNLOAD_DIR")
        kit = "".join(line + "\n" for line in KIT.splitlines() if line.split("=", 1)[0] not in stores)
        out = dry_run("_upgrade-trust-apply", kit=kit + "FLIP_DATA_ROOT=/srv/SCR-prod/\n")
        for env in ("OMOP_DATA_DIR", "ORTHANC_STORAGE_DIR", "BASE_IMAGES_DOWNLOAD_DIR", "COHORT_SNAPSHOT_STORAGE_DIR"):
            folder = {"OMOP_DATA_DIR": "omop", "ORTHANC_STORAGE_DIR": "orthanc", "BASE_IMAGES_DOWNLOAD_DIR": "images"}
            assert f'{env}="/srv/SCR-prod/{folder.get(env, "cohort-snapshots")}"' in out, out
        assert 'dir="/srv/SCR-prod/cohort-snapshots"' in out, out
        assert "/srv/SCR-prod/xnat" in out, out  # upgrade-xnat names the data dir it keeps
        assert "/opt/flip" not in out, out

    def test_a_store_key_beats_flip_data_root_and_no_root_changes_nothing(self):
        out = dry_run("_upgrade-trust-apply", kit=KIT + "FLIP_DATA_ROOT=/srv/SCR-prod\n")
        assert 'OMOP_DATA_DIR="/nonexistent/omop"' in out, out
        assert "/nonexistent/xnat" in out, out
        assert "/srv/SCR-prod/xnat" not in out, out
        assert 'dir="/srv/SCR-prod/cohort-snapshots"' in out, out  # the kit names no store for it
        out = dry_run("_upgrade-trust-apply")
        assert 'OMOP_DATA_DIR="' not in out, f"compose is handed a path the kit did not ask for:\n{out}"

    def test_a_relative_flip_data_root_is_refused(self):
        result = run_target("_upgrade-trust-apply", kit=KIT + "FLIP_DATA_ROOT=data/SCR-prod\n", dry=True)
        assert result.returncode != 0, result.stdout
        assert "FLIP_DATA_ROOT must be an absolute path" in result.stderr, result.stderr

    def test_the_prepared_store_image_is_pinned(self):
        """A tag is a moving target, and a docker.io pull fails on a host that reaches only GHCR (FLIP#1784)."""
        out = dry_run("_upgrade-trust-apply")
        assert "ghcr.io/londonaicentre/mirror/library/busybox:1.36@sha256:" in out, out
        assert "alpine" not in out, out

    def test_a_local_deployed_store_is_checked_not_escalated(self):
        """Only a remote DOCKER_CONTEXT prepares the store through a container; locally a non-root operator
        gets the check and the prepare-host-dirs remedy (FLIP#1723)."""
        out = dry_run("_upgrade-trust-apply")
        assert '[ -n "$DOCKER_CONTEXT" ]' in out, out
        assert not re.search(r"busybox:1\.36@sha256:[0-9a-f]{64} chown", out), out
        assert "prepare-host-dirs KIT=SCR HUB=prod" in out, out

    def test_the_store_owner_follows_the_kits_flip_uid(self):
        """data-access-api runs as the kit's FLIP_UID when set, so that is who must own the store (FLIP#1731)."""
        out = dry_run("_upgrade-trust-apply", kit=KIT + "FLIP_UID=4242\nFLIP_GID=4243\n")
        assert 'owner="4242:4243"' in out, out
        assert 'owner="1000:1000"' not in out, out

    def test_apply_phase_refuses_a_flip_uid_the_data_dirs_do_not_carry(self):
        """FLIP_UID is a first-install choice: turned on, changed or cleared afterwards, the recreated Orthanc and
        APIs would own none of their files. The apply phase checks the data dirs' owner before pulling anything
        (FLIP#1731): all three under FLIP_UID, and the Orthanc dir (999 on the image-uid route) either way."""
        out = dry_run("_upgrade-trust-apply", kit=KIT + "FLIP_UID=4242\nFLIP_GID=4243\n")
        assert '[ "$owner" = "4242" ]' in out, out
        assert '"/nonexistent/omop"' in out, out
        assert out.index("FLIP_UID is a first-install choice") < out.index(" pull"), out
        assert out.index("which writes the XNAT backup") < out.index(" pull"), "the backup dir is checked first too"
        assert out.index("could not create the XNAT data dirs") < out.index(" pull"), "and XNAT's mount sources made"
        unset = dry_run("_upgrade-trust-apply")
        assert '[ "$owner" = "999" ]' in unset, unset
        assert '"/nonexistent/omop"' not in unset, unset
        with tempfile.TemporaryDirectory() as td:
            for d in ("omop", "pacs", "images/net-1"):
                Path(td, d).mkdir(parents=True)
            kit = KIT.replace("/nonexistent/omop", f"{td}/omop").replace("/nonexistent/orthanc", f"{td}/pacs")
            kit = kit.replace("/nonexistent/images", f"{td}/images")
            assert kit.count(td) == 3, kit
            other_uid = f"FLIP_UID={os.getuid() + 1}\nFLIP_GID={os.getgid()}\n"
            changed = run_target("_upgrade-trust-apply", kit=kit + other_uid)
            cleared = run_target("_upgrade-trust-apply", kit=kit)  # installed as this user, FLIP_UID since removed
            remote = run_target("_upgrade-trust-apply", kit=kit, env={"DOCKER_CONTEXT": "ec2-node"})
        assert changed.returncode != 0, changed.stdout
        assert f"{td}/omop is owned by uid {os.getuid()}" in changed.stdout, changed.stdout
        assert " pull" not in changed.stdout, "refused before anything was pulled"
        assert cleared.returncode != 0, cleared.stdout
        assert f"leaves FLIP_UID unset (the image uids), but {td}/pacs is owned by uid {os.getuid()}" in cleared.stdout
        assert " pull" not in cleared.stdout, "refused before anything was pulled"
        assert "FLIP_UID is a first-install choice" not in remote.stdout, "a remote host's dirs are not here"

    def test_up_trust_is_still_the_first_install_verb(self):
        """The guard would be meaningless if up-trust had quietly stopped seeding and resetting."""
        out = dry_run("up-trust")
        assert "ensure-seeded" in out, out
        assert "up-xnat" in out, out


class SampleDataOff(unittest.TestCase):
    """TRUST_DATA_SEED=false: a real trust's first install asks, fetches and loads nothing (FLIP#1687)."""

    KIT_OFF = KIT + "TRUST_DATA_SEED=false\n"
    SEED_STEPS = ("seed-omop", "seed-orthanc", "image_occurrence", "/statistics", "pg_isready")

    def test_a_first_install_loads_nothing_even_after_a_data_version_bump(self):
        for extra in ((), ("HF_TRUST_DATA_REVISION=main",)):
            out = dry_run("up-trust", *extra, kit=self.KIT_OFF)
            assert "Sample data is off for SCR" in out, out
            for step in self.SEED_STEPS:
                assert step not in out, f"{step!r} with the sample data off:\n{out}"

    def test_unset_or_true_still_seeds(self):
        for kit in (KIT, KIT + "TRUST_DATA_SEED=true\n"):
            out = dry_run("ensure-seeded", kit=kit)
            assert "seed-omop" in out, out
            assert "seed-orthanc" in out, out

    def test_any_other_value_is_refused_rather_than_read_as_true(self):
        for value in ("no", "False"):
            result = run_target("ensure-seeded", kit=KIT + f"TRUST_DATA_SEED={value}\n")
            assert result.returncode != 0, result.stdout
            assert "TRUST_DATA_SEED must be true or false" in result.stdout, result.stdout + result.stderr

    def test_up_trust_refuses_a_bad_value_before_any_container_starts(self):
        out = dry_run("up-trust", kit=KIT + "TRUST_DATA_SEED=no\n")
        assert out.index("TRUST_DATA_SEED must be true or false") < out.index(" up -d"), out

    def test_quotes_and_a_trailing_comment_read_as_sync_kit_reads_them(self):
        for line in ('TRUST_DATA_SEED="false"', "TRUST_DATA_SEED='false'", "TRUST_DATA_SEED=false  # real trust"):
            out = dry_run("ensure-seeded", kit=KIT + line + "\n")
            assert "Sample data is off for SCR" in out, f"{line}:\n{out}"

    def test_the_explicit_seed_verbs_refuse_a_trust_with_the_sample_data_off_unless_forced(self):
        for target in ("seed", "seed-omop", "seed-orthanc", "unseed-omop", "unseed-orthanc", "remove-stray-studies"):
            result = run_target(target, kit=self.KIT_OFF)
            assert result.returncode != 0, f"{target} ran with the sample data off:\n{result.stdout}"
            assert "has TRUST_DATA_SEED=false" in result.stdout, result.stdout + result.stderr
            assert "TRUST_INDEX" not in result.stdout, result.stdout
        out = dry_run("seed", "FORCE_SEED=1", kit=self.KIT_OFF)
        assert "seed-omop TRUST_INDEX" in out, out
        assert "seed-orthanc TRUST_INDEX" in out, out

    def test_the_seed_verbs_refuse_what_they_cannot_read_as_true_or_false(self):
        """A mistyped value, or a kit file that is not there, must not read as "sample data on"."""
        for target in ("seed-omop", "seed-orthanc", "unseed-omop", "unseed-orthanc", "remove-stray-studies"):
            mistyped = run_target(target, kit=KIT + "TRUST_DATA_SEED=False\n")
            assert mistyped.returncode != 0, f"{target} ran on TRUST_DATA_SEED=False:\n{mistyped.stdout}"
            assert "TRUST_DATA_SEED must be true or false" in mistyped.stdout, mistyped.stdout + mistyped.stderr
            no_kit = run_target(target, "KIT=NOPE")
            assert no_kit.returncode != 0, f"{target} ran without a kit file:\n{no_kit.stdout}"
            assert "not found" in no_kit.stdout, no_kit.stdout + no_kit.stderr
            for result in (mistyped, no_kit):
                assert "TRUST_INDEX" not in result.stdout, result.stdout

    def test_a_plain_force_from_an_outer_make_does_not_open_the_guard(self):
        """FORCE=1 belongs to upgrade-onprem-trust and release-instance, and make hands it to every sub-make."""
        result = run_target("outer", "FORCE=1", kit=self.KIT_OFF, probe="outer:\n\t$(MAKE) seed-omop\n")
        assert result.returncode != 0, result.stdout
        assert "FORCE_SEED=1 runs it anyway" in result.stdout, result.stdout + result.stderr
        assert "seed-omop TRUST_INDEX" not in result.stdout, result.stdout

    def test_a_dry_run_passes_only_where_it_writes_nothing(self):
        """seed-orthanc, unseed-orthanc, remove-stray-studies honour DRY_RUN=1; seed-omop, unseed-omop write."""
        for target in ("seed-orthanc", "unseed-orthanc", "remove-stray-studies"):
            result = run_target(target, "DRY_RUN=1", kit=self.KIT_OFF)
            assert "has TRUST_DATA_SEED=false" not in result.stdout, f"{target}:\n{result.stdout}"
            assert f"{target} TRUST_INDEX" in result.stdout, f"{target} never ran:\n{result.stdout}{result.stderr}"
        for target in ("seed-omop", "unseed-omop"):
            result = run_target(target, "DRY_RUN=1", kit=self.KIT_OFF)
            assert result.returncode != 0, f"{target} ran:\n{result.stdout}"
            assert "has TRUST_DATA_SEED=false" in result.stdout, f"{target}:\n{result.stdout}"

    def test_the_guard_needs_the_kit_file_not_a_complete_one(self):
        """A kit still waiting on the hub's values can seed its own stores, as before the guard (needs only KIT)."""
        kit = KIT + "SOMETHING=<run-make-sync-trust-kit>\n"
        result = run_target("guard", kit=kit, probe="guard:\n\t$(refuse_seed_when_off)\n\t@echo GUARD-PASSED\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "GUARD-PASSED" in result.stdout, result.stdout


def stub_docker(tmp: str) -> dict[str, str]:
    """A PATH whose ``docker`` prints each call (``CALLED docker …``) except ``ps`` (no containers)."""
    docker = Path(tmp).resolve() / "docker"
    docker.write_text('#!/bin/sh\ncase "$1" in ps) ;; *) echo "CALLED docker $*";; esac\n')
    docker.chmod(0o755)
    return {"PATH": f"{docker.parent}:{os.environ['PATH']}"}


class MigrateTrustLayout(unittest.TestCase):
    """A deployed trust installed before FLIP#2356 moves off its swarm overlay and slot-numbered names in one step."""

    # Each docker call is logged; this node is slot 9's overlay with nothing else on it, and a Loki volume (no
    # Grafana one) under trust9.
    LEGACY = """#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in
  "network inspect -f {{.Driver}} deploy_trust-network-9") echo overlay ;;
  "volume inspect trust9_trust-local-loki-data") ;;
  "network inspect "*|"volume inspect "*) exit 1 ;;
esac
"""

    OUTPUT = "--- make output ---\n"

    def migrate(self, stub: str, hub: str = "prod", fails: bool = False, dry: bool = False) -> str:
        """The docker calls migrate-trust-layout makes against ``stub``, then its output."""
        with tempfile.TemporaryDirectory() as tmp:
            docker = Path(tmp).resolve() / "docker"
            docker.write_text(stub)
            docker.chmod(0o755)
            sleep = docker.with_name("sleep")
            sleep.write_text("#!/bin/sh\n")
            sleep.chmod(0o755)
            calls = Path(tmp) / "calls"
            calls.touch()
            env = {"PATH": f"{docker.parent}:{os.environ['PATH']}", "CALLS": str(calls)}
            result = run_target("migrate-trust-layout", env=env, hub=hub, dry=dry)
            assert (result.returncode != 0) == fails, result.stdout + result.stderr
            return calls.read_text() + self.OUTPUT + result.stdout

    def test_a_legacy_node_is_stopped_moved_to_a_bridge_and_keeps_its_volumes(self):
        out = self.migrate(self.LEGACY)
        steps = [
            "docker compose -p xnat9 down",
            "-p trust9 down",
            "docker network rm deploy_trust-network-9",
            "docker volume create --label com.docker.compose.project=flip-trust",
            "trust9_trust-local-loki-data:/from:ro -v flip-trust_trust-local-loki-data:/to",
            "docker network create --driver bridge flip-trust-network",
        ]
        for step in steps:
            assert step in out, (step, out)
        assert [out.index(step) for step in steps] == sorted(out.index(step) for step in steps), out
        assert "com.docker.compose.volume=trust-local-grafana" not in out, "a volume the node never had is not made"
        assert "volume rm" not in out, "the old volumes stay, for a rollback"

    def test_a_dry_run_stops_nothing(self):
        """make runs a recipe line naming $(MAKE) even under -n; the stop line must not be one."""
        out = self.migrate(self.LEGACY, dry=True)
        calls = out.split(self.OUTPUT)[0].splitlines()  # the stub's log, not make's echo of the recipe
        for step in (" down", "network rm", "stack rm", "volume create", "network create"):
            assert not any(step in call for call in calls), (step, calls)
        assert "xnat-stack-down STACK=xnat9" in out, "the step is still shown"

    def test_the_bridge_waits_for_the_overlay_to_leave_the_node(self):
        """Swarm removes an overlay asynchronously: it is still listed for a moment after `docker network rm`."""
        lagging = self.LEGACY.replace(
            '"network inspect "*|',
            '"network inspect deploy_trust-network-9")\n'
            '    n=$(grep -c "^docker network inspect deploy_trust-network-9$" "$CALLS"); [ "$n" -le 2 ] ;;\n'
            '  "network inspect "*|',
        )
        out = self.migrate(lagging)
        assert out.count("docker network inspect deploy_trust-network-9\n") == 3, out
        assert out.index("network rm deploy_trust-network-9") < out.index("network create --driver bridge"), out

    def test_a_container_from_outside_the_trust_stops_it_before_anything_is_stopped(self):
        outsider = self.LEGACY.replace(
            "esac\n",
            '  "ps -a --filter network=deploy_trust-network-9"*)\n'
            '    printf "%s\\n" "trust9-orthanc-1 trust9" "xnat9_xnat-web.1.abc xnat9" "debug-1 " ;;\nesac\n',
        )
        out = self.migrate(outsider, fails=True)
        assert "are on deploy_trust-network-9: debug-1 \n" in out, out
        assert "Nothing was stopped" in out, out
        for step in (" down", "network rm", "stack rm"):
            assert step not in out, (step, out)

    def test_a_failure_after_the_stop_names_the_resume(self):
        """XNAT is down by then and cannot be backed up again, so the hint skips the backup already taken."""
        out = self.migrate(self.LEGACY.replace("esac\n", '  "network rm "*) exit 1 ;;\nesac\n'), fails=True)
        assert "-p trust9 down" in out, out
        assert "run the same upgrade-trust again with XNAT_PREPARED=1" in out, out

    def test_a_moved_node_only_ensures_its_network(self):
        out = self.migrate(
            self.LEGACY.replace("echo overlay", "exit 1").replace(
                '"volume inspect trust9_trust-local-loki-data") ;;', ""
            )
        )
        for step in (" down", "network rm", "volume create"):
            assert step not in out, (step, out)
        assert "docker network create --driver bridge flip-trust-network" in out, out

    def test_a_dev_trust_on_a_bridge_keeps_its_names(self):
        out = self.migrate(self.LEGACY.replace("echo overlay", "echo bridge"), hub="")
        for step in (" down", "network rm", "volume create"):
            assert step not in out, (step, out)


class UnseedHasNoOmopDryRun(unittest.TestCase):
    """`unseed DRY_RUN=1` counts the PACS half and skips the OMOP half, which has no dry run and would delete."""

    def test_unseed_omop_refuses_a_dry_run_before_the_loader_runs(self):
        for value in ("1", "true"):
            with self.subTest(value=value):
                result = run_target("unseed-omop", f"DRY_RUN={value}", "PROJECTS=spleen_project")
                assert result.returncode != 0, result.stdout
                assert "unseed-omop has no dry run" in result.stdout, result.stdout + result.stderr
                assert "unseed-omop TRUST_INDEX" not in result.stdout, result.stdout

    def test_a_dry_unseed_counts_the_pacs_half_and_skips_the_omop_half(self):
        # orthanc's Makefile reads only DRY_RUN=1: DRY_RUN=true used to reach it as a real delete.
        for value in ("1", "true"):
            with self.subTest(value=value):
                result = run_target("unseed", f"DRY_RUN={value}", "PROJECTS=spleen_project", dry=True)
                assert result.returncode == 0, result.stdout + result.stderr
                pacs = result.stdout.split("unseed-orthanc TRUST_INDEX", 1)[1].split("\n\n", 1)[0]
                assert "DRY_RUN=1" in pacs, pacs
                assert "unseed-omop skipped" in result.stdout, result.stdout
                assert "unseed-omop TRUST_INDEX" not in result.stdout, result.stdout

    def test_without_dry_run_it_still_removes(self):
        out = dry_run("unseed-omop", "PROJECTS=spleen_project")
        assert "unseed-omop TRUST_INDEX" in out, out


class MissingKitNamesTheHub(unittest.TestCase):
    """A command without HUB reads the development kit; a site's prod or stag kit beside it is named (FLIP#2320)."""

    def test_a_site_kit_beside_the_missing_development_kit_is_named(self):
        result = run_target("up-trust", "HUB=", hub="prod")
        assert result.returncode != 0, result.stdout
        assert "Kit file trust/.env.SCR.development not found" in result.stdout, result.stdout + result.stderr
        assert "For the kit at trust/.env.SCR.prod add HUB=prod." in result.stdout, result.stdout
        assert "Copy trust/.env.SCR.development.example" not in result.stdout, result.stdout

    def test_a_site_kit_under_an_older_name_is_named_too(self):
        result = run_target("up-trust", "HUB=", hub="production")
        assert result.returncode != 0, result.stdout
        assert "For the kit at trust/.env.SCR.production add HUB=prod." in result.stdout, result.stdout
        assert result.stdout.count("Without HUB this reads the development kit.") == 1, result.stdout

    def test_with_no_site_kit_the_development_advice_is_unchanged(self):
        result = run_target("up-trust", "KIT=NOSUCH", "HUB=", hub="prod")
        assert result.returncode != 0, result.stdout
        assert "Copy trust/.env.NOSUCH.development.example" in result.stdout, result.stdout + result.stderr
        assert "add HUB=" not in result.stdout, result.stdout


class XnatCleanAsks(unittest.TestCase):
    """`make -C trust/xnat clean` prunes the whole host, so it asks before it stops anything (FLIP#2320)."""

    def test_anything_but_yes_stops_before_any_stack_is_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            for answer in ("", "no\n", "y\n"):
                with self.subTest(answer=answer):
                    result = run_target("clean", subdir="trust/xnat", stdin=answer, env=stub_docker(tmp))
                    assert result.returncode != 0, result.stdout
                    assert "Nothing removed." in result.stdout, result.stdout + result.stderr
                    assert "CALLED " not in result.stdout, result.stdout

    def test_yes_or_yes_1_stops_every_stack_then_prunes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for extra, answer in (((), "yes\n"), (("YES=1",), ""), (("YES=true",), "")):
                with self.subTest(extra=extra):
                    result = run_target("clean", *extra, subdir="trust/xnat", stdin=answer, env=stub_docker(tmp))
                    assert result.returncode == 0, result.stdout + result.stderr
                    calls = [line for line in result.stdout.splitlines() if line.startswith("CALLED ")]
                    assert calls[0].startswith("CALLED docker compose -p "), calls
                    assert calls[-1] == "CALLED docker system prune -f", calls


class ObservabilityConfigDir(unittest.TestCase):
    """Where the deployed compose mounts its logging config from (FLIP#2246)."""

    PROBE = "obs:\n\t@echo OBS=$(OBSERVABILITY_CONFIG_DIR)\n\t@echo ENV=$$OBSERVABILITY_CONFIG_DIR\n"

    def _dir(self, *extra: str, kit: str = KIT) -> str:
        # Emptied: under `make test-trust-data-tools` this suite inherits the value that Makefile exported.
        result = run_target("obs", *extra, kit=kit, probe=self.PROBE, env={"OBSERVABILITY_CONFIG_DIR": ""})
        assert result.returncode == 0, result.stdout + result.stderr
        shown = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        assert shown["ENV"] == shown["OBS"], "compose reads it from the environment"
        return shown["OBS"]

    def test_a_host_no_playbook_prepared_mounts_the_checkout(self):
        """The /opt default did not exist there, and Docker made it as root-owned empty directories."""
        assert self._dir("OBSERVABILITY_PLAYBOOK_DIR=/nonexistent").endswith("/trust/observability")

    CHECKOUT = Path(__file__).resolve().parents[1] / "observability"

    def _with_playbook_copy(self, copy: str) -> str:
        return self._dir(f"OBSERVABILITY_PLAYBOOK_DIR={copy}", f"OBSERVABILITY_CHECKOUT_DIR={self.CHECKOUT}")

    def _playbook_copy(self, copy: str) -> None:
        for rel in ("alloy/config.alloy", "loki/loki-config.yml"):
            (Path(copy) / rel).parent.mkdir()
            shutil.copy(self.CHECKOUT / rel, Path(copy) / rel)

    def test_the_playbook_copy_is_kept_while_it_is_the_checkouts(self):
        with tempfile.TemporaryDirectory() as copy:
            self._playbook_copy(copy)
            assert self._with_playbook_copy(copy) == copy

    def test_a_playbook_copy_an_upgrade_left_behind_gives_way_to_the_checkout(self):
        """An upgrade does not re-run the playbook, and what Alloy collects is set in these files (FLIP#2397)."""
        for stale in ("alloy/config.alloy", "loki/loki-config.yml"):
            with tempfile.TemporaryDirectory() as copy:
                self._playbook_copy(copy)
                (Path(copy) / stale).write_text("# the release before\n")
                assert self._with_playbook_copy(copy) == str(self.CHECKOUT), stale

    def test_the_directories_docker_left_at_the_path_are_not_a_copy(self):
        """A start that failed on the missing path leaves `alloy/config.alloy` there as an empty directory."""
        with tempfile.TemporaryDirectory() as left:
            (Path(left) / "alloy" / "config.alloy").mkdir(parents=True)
            assert self._dir(f"OBSERVABILITY_PLAYBOOK_DIR={left}").endswith("/trust/observability")

    def test_a_kit_that_names_the_directory_wins(self):
        named = KIT + "OBSERVABILITY_CONFIG_DIR=/srv/obs\n"  # pragma: allowlist secret
        assert self._dir(kit=named) == "/srv/obs"


def _command(out: str, start: str) -> str:
    """The make invocation in ``out`` beginning ``start``, its backslash-continued lines joined."""
    match = re.search(re.escape(start) + r"(?:[^\n]*\\\n)*[^\n]*", out)
    assert match, f"no {start!r} in:\n{out}"
    return match.group(0)


class EnsureSeeded(unittest.TestCase):
    """ensure-seeded loads only an empty store, asking the store itself rather than a marker file (FLIP#2111)."""

    KIT_DB = KIT + "OMOP_POSTGRES_USER=site_user\nOMOP_POSTGRES_DB=site_db\n"
    KIT_DB += "ORTHANC_USERNAME=o\nORTHANC_PASSWORD=p\n"  # pragma: allowlist secret

    def _ensure(self, omop_row: str, studies: str, *extra: str) -> tuple[str, str]:
        """`make -n ensure-seeded` against stub stores: what the probes asked, and the recipe that followed.

        ``omop_row`` is what psql prints for the image_occurrence probe ("" for an empty table) and
        ``studies`` Orthanc's CountStudies ("" for an Orthanc that does not answer).
        """
        with tempfile.TemporaryDirectory() as tmp:
            stub, asked = Path(tmp), Path(tmp) / "asked.log"
            docker = f'echo "docker $*" >> "{asked}"; [ "$1" = ps ] && echo cid; [ "$1" = exec ] && echo "{omop_row}"'
            curl = f'echo "curl $*" >> "{asked}"; [ -n "{studies}" ] && echo \'{{ "CountStudies" : {studies} }}\''
            for name, body in (("docker", docker), ("curl", curl)):
                (stub / name).write_text(f"#!/bin/sh\n{body}\nexit 0\n")
                (stub / name).chmod(0o755)
            env = {"PATH": f"{stub}:{os.environ['PATH']}"}
            result = run_target("ensure-seeded", *extra, kit=self.KIT_DB, dry=True, env=env)
            assert result.returncode == 0, result.stdout + result.stderr
            return (asked.read_text() if asked.exists() else ""), result.stdout

    # Under -n the recipe is printed as well as run, so a dispatch is told apart by the sub-make's own line.
    OMOP_SEED = "make -C ./omop-db seed-omop TRUST_INDEX=9"
    PACS_SEED = "make -C ./orthanc seed-orthanc TRUST_INDEX=9"

    def test_empty_stores_are_seeded_after_probes_with_the_kit_login_and_port(self):
        """Image rows, not persons: load-synthea-ehr adds persons to a database no project was seeded into."""
        asked, out = self._ensure("", "0")
        # This trust's own omop-db (project flip-trust): a second trust on the host must not read
        # the first one's database as its own and skip its seed.
        own = "ps -q -f label=com.docker.compose.project=flip-trust -f label=com.docker.compose.service=omop-db"
        assert own in asked
        assert "exec cid psql -U site_user -d site_db -tAc SELECT 1 FROM omop.image_occurrence LIMIT 1" in asked
        assert "-u o:p http://127.0.0.1:18099/statistics" in asked, asked  # Orthanc's loopback port (FLIP#2549)
        assert self.OMOP_SEED in out, out
        assert self.PACS_SEED in out, out
        assert "CLEAR=" not in _command(out, self.PACS_SEED), "an empty PACS has nothing to clear"

    def test_stores_that_hold_data_are_left_alone_even_after_a_data_version_bump(self):
        """A seeded trust re-seeds only when asked: the release checklist names the step when the pin moves."""
        for extra in ((), ("HF_TRUST_DATA_REVISION=main",), ("PROJECTS=cxr_project arkplus_project",)):
            _, out = self._ensure("1", "12", *extra)
            assert self.OMOP_SEED not in out, f"{extra}:\n{out}"
            assert self.PACS_SEED not in out, f"{extra}:\n{out}"
            assert "\n✅ OMOP (SCR) already holds data" in out, out
            assert "\n✅ PACS (SCR) already holds studies" in out, out

    def test_each_store_is_judged_on_its_own(self):
        _, out = self._ensure("1", "0")
        assert self.OMOP_SEED not in out, out
        assert self.PACS_SEED in out, out

    def test_a_store_that_does_not_answer_is_seeded_and_so_fails_loudly(self):
        """An unreachable store is never read as a seeded one: the seed's own error says what is wrong."""
        _, out = self._ensure("", "")
        assert self.OMOP_SEED in out, out
        assert self.PACS_SEED in out, out


class ReseedClearsThePacs(unittest.TestCase):
    """`seed … CLEAR=1` is how a Compose trust moves to a new data version (FLIP#2111): Orthanc never
    overwrites an instance it holds, so without --clear-projects the PACS stays on the old cut."""

    def test_clear_reaches_seed_orthanc(self):
        out = dry_run("seed", "CLEAR=1", kit=EnsureSeeded.KIT_DB)
        assert "CLEAR=1" in _command(out, EnsureSeeded.PACS_SEED), out

    def test_the_orthanc_seeder_is_told_to_clear(self):
        orthanc = Path(__file__).resolve().parents[1] / "orthanc"
        result = subprocess.run(
            ["make", "-n", "-C", str(orthanc), "seed-orthanc", "CLEAR=1", "PROJECTS=cxr_project"],
            capture_output=True, text=True, timeout=60,
            env={k: v for k, v in os.environ.items() if k not in {"MAKEFLAGS", "MAKELEVEL", "MFLAGS"}},
        )  # fmt: skip
        assert result.returncode == 0, result.stderr
        assert "seed_orthanc.py --trust-index 1 --projects cxr_project" in result.stdout, result.stdout
        assert "--clear-projects" in result.stdout, result.stdout


class SeedPartition(unittest.TestCase):
    """The default partition is the FL slot wrapped round the sample data's two (FLIP#2234)."""

    def test_the_slot_wraps_and_the_first_two_are_unchanged(self):
        for slot, partition in ((1, 1), (2, 2), (3, 1), (4, 2), (9, 1)):
            out = dry_run("seed-omop", kit=KIT.replace("FL_KIT_SLOT_NUMBER=9", f"FL_KIT_SLOT_NUMBER={slot}"))
            assert f"seed-omop TRUST_INDEX={slot} SOURCE_TRUST={partition} NUM_TRUSTS=2 " in out, out

    def test_a_named_partition_wins_from_the_command_line_and_from_the_kit(self):
        assert "SOURCE_TRUST=2 " in dry_run("seed-omop", "SOURCE_TRUST=2")
        assert "SOURCE_TRUST=2 " in dry_run("seed-omop", kit=KIT + "SOURCE_TRUST=2\n")

    def test_a_slot_past_the_partitions_says_which_one_it_seeds(self):
        """A dry run prints the recipe, so the test reads the comparison the note is printed under."""
        out = dry_run("seed-omop")
        assert '[ "9" -gt "2" ]' in out, out
        assert "using partition 1 by default," in out, out
        slot_2 = KIT.replace("FL_KIT_SLOT_NUMBER=9", "FL_KIT_SLOT_NUMBER=2")
        assert '[ "2" -gt "2" ]' in dry_run("seed-omop", kit=slot_2)

    def test_every_seed_verb_says_so_and_a_named_partition_is_not_told(self):
        """A trust first seeded with another partition must not change it with no word (review of #2245)."""
        # A dry run prints the recipe: `case "1:9"` is the default on slot 9, `case ":9"` a named partition.
        for verb in ("seed-orthanc", "unseed-omop", "unseed-orthanc", "remove-stray-studies", "load-synthea-ehr"):
            assert 'case "1:9" in' in dry_run(verb), verb
        for named in (dry_run("seed-omop", "SOURCE_TRUST=1"), dry_run("seed-omop", kit=KIT + "SOURCE_TRUST=1\n")):
            assert 'case ":9" in' in named, named
        assert "by default" not in dry_run("load-synthea-ehr", "TRUST_INDEX=3", "NUM_TRUSTS=4")
        assert "SOURCE_TRUST_IS_DEFAULT=1 " in dry_run("ensure-seeded")

    def test_the_partition_count_reaches_the_loader(self):
        """NUM_TRUSTS is the wrap AND what the loader checks the partition against."""
        out = dry_run("seed-omop", "NUM_TRUSTS=3", kit=KIT.replace("FL_KIT_SLOT_NUMBER=9", "FL_KIT_SLOT_NUMBER=3"))
        assert "seed-omop TRUST_INDEX=3 SOURCE_TRUST=3 NUM_TRUSTS=3 " in out, out
        assert "load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5499 NUM_TRUSTS=2 " in dry_run("load-synthea-ehr")


MONAI_KIT = KIT.replace("NUM_AVAILABLE_GPUS=0", "NUM_AVAILABLE_GPUS=1")


class SyntheaEhr(unittest.TestCase):
    """load-synthea-ehr reads the trust's kit like the seed verbs (FLIP#2107): its OMOP login, port and half."""

    KIT_DB = KIT + "OMOP_POSTGRES_USER=site_user\nOMOP_POSTGRES_PASSWORD=rotated pw\nOMOP_POSTGRES_DB=site_db\n"

    def test_a_kit_hands_the_loader_its_login_port_and_slot(self):
        """Without them the loader logs in with the dev template's password and loads half 1 on every trust."""
        out = dry_run("load-synthea-ehr", kit=self.KIT_DB)
        assert "load-synthea-ehr TRUST_INDEX=1 OMOP_DB_PORT=5499" in out, out  # slot 9, wrapped (FLIP#2234)
        login = "OMOP_POSTGRES_USER=site_user OMOP_POSTGRES_PASSWORD='rotated pw'"  # pragma: allowlist secret
        assert login in out, out
        assert "OMOP_POSTGRES_DB=site_db" in out, out

    def test_the_half_follows_source_trust_and_an_explicit_index_wins(self):
        assert "TRUST_INDEX=1 " in dry_run("load-synthea-ehr", "SOURCE_TRUST=1", kit=self.KIT_DB)
        assert "TRUST_INDEX=2 " in dry_run("load-synthea-ehr", "SOURCE_TRUST=1", "TRUST_INDEX=2", kit=self.KIT_DB)

    def test_without_a_kit_the_dev_usage_is_unchanged(self):
        """The documented dev call passes the index and port by hand and needs no kit file."""
        out = dry_run("load-synthea-ehr", "KIT=", "TRUST_INDEX=2", "OMOP_DB_PORT=5436")
        assert "load-synthea-ehr TRUST_INDEX=2 OMOP_DB_PORT=5436" in out, out
        assert "OMOP_POSTGRES_" not in out, out
        assert "TRUST_DATA_SEED" not in out, out

    def test_a_trust_with_the_sample_data_off_is_refused_unless_forced(self):
        """A working login could otherwise put synthetic persons into a trust's own data."""
        result = run_target("load-synthea-ehr", kit=self.KIT_DB + "TRUST_DATA_SEED=false\n")
        assert result.returncode != 0, result.stdout
        assert "has TRUST_DATA_SEED=false" in result.stdout, result.stdout + result.stderr
        out = dry_run("load-synthea-ehr", "FORCE_SEED=1", kit=self.KIT_DB + "TRUST_DATA_SEED=false\n")
        assert "load-synthea-ehr TRUST_INDEX=1" in out, out


class MonaiLabelArchive(unittest.TestCase):
    """up-xnat's xnat-reset recreates the archive under a running monailabel, whose mount keeps the deleted one."""

    def test_up_trust_checks_the_fresh_archive_then_recreates_monailabel_onto_it(self):
        out = dry_run("up-trust", "MONAI_LABEL=true", kit=MONAI_KIT)
        reset = out.index("xnat-reset")
        check = out.index('[ ! -d "/nonexistent/xnat/xnat-data/archive" ]')
        recreate = out.index("up -d --force-recreate --no-deps monailabel")
        assert reset < check < recreate, out

    def test_a_trust_without_monai_label_recreates_nothing(self):
        assert "--force-recreate" not in dry_run("up-trust")


class MonaiLabelPublicUrl(unittest.TestCase):
    """web-proxy serves MONAI Label over https, and the https viewer blocks an http one (FLIP#2549)."""

    def test_an_http_public_url_is_refused_before_anything_starts_or_upgrades(self):
        kit = MONAI_KIT + "MONAI_LABEL=true\nMONAI_LABEL_PUBLIC_URL=http://10.0.0.5:8030\n"
        for target in ("up-trust", "_upgrade-trust-apply"):
            result = run_target(target, kit=kit, dry=True)
            assert result.returncode != 0, f"{target} accepted it:\n{result.stdout}"
            assert "https://10.0.0.5:8030" in result.stderr, result.stderr

    def test_an_https_public_url_and_a_trust_without_monai_label_pass(self):
        dry_run("up-trust", kit=MONAI_KIT + "MONAI_LABEL=true\nMONAI_LABEL_PUBLIC_URL=https://10.0.0.5:8030\n")
        dry_run("up-trust", kit=KIT + "MONAI_LABEL=false\nMONAI_LABEL_PUBLIC_URL=http://10.0.0.5:8030\n")


SITE_CA_KIT = KIT + "SITE_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt\n"


class SiteCaBundle(unittest.TestCase):
    """A kit that names a site CA bundle gets the overlay on every compose command (FLIP#2316)."""

    VERBS = ("up-trust", "_upgrade-trust-apply", "up-fl-clients-kit", "down-trust", "check-node")

    @staticmethod
    def compose_commands(target: str, kit: str) -> list[str]:
        return [line for line in dry_run(target, kit=kit).splitlines() if "docker compose --env-file" in line]

    def test_every_verb_and_the_drift_render_carry_the_overlay(self):
        """One left out would recreate trust-api without the bundle, or report the mount as drift."""
        for verb in self.VERBS:
            commands = self.compose_commands(verb, SITE_CA_KIT)
            assert commands, f"{verb} runs no compose command"
            for command in commands:
                assert "-f deploy/compose/compose_trust.site-ca.yml" in command, (verb, command)
                assert "SITE_CA_BUNDLE=" not in command, f"compose reads the path from the kit alone: {command}"

    def test_a_kit_without_a_bundle_is_unchanged(self):
        for kit in (KIT, KIT + "SITE_CA_BUNDLE=\n"):
            for verb in self.VERBS:
                assert "site-ca" not in "".join(self.compose_commands(verb, kit)), verb


TRUST_1_KIT = kit_with("FL_KIT_SLOT=Trust_9\nFL_KIT_SLOT_NUMBER=9\n", "FL_KIT_SLOT=Trust_1\nFL_KIT_SLOT_NUMBER=1\n")


class TrustOneHostPorts(unittest.TestCase):
    """compose_trust-1_override.yml is for the development trust on slot Trust_1 alone (trust/deploy/README.md)."""

    PROBE = "trust-override: ; @echo '[$(TRUST_OVERRIDE)]'\n"

    def override(self, hub: str, kit: str) -> str:
        result = run_target("trust-override", hub=hub, kit=kit, probe=self.PROBE)
        assert result.returncode == 0, result.stdout + result.stderr
        return next(line for line in result.stdout.splitlines() if line.startswith("["))

    def test_development_trust_1_gets_the_overlay(self):
        assert self.override("", TRUST_1_KIT) == "[-f deploy/compose/compose_trust-1_override.yml]"

    def test_no_deployed_trust_and_no_other_slot_gets_it(self):
        for hub, kit in (("stag", TRUST_1_KIT), ("prod", TRUST_1_KIT), ("", KIT)):
            with self.subTest(hub=hub, kit=kit[-40:]):
                assert self.override(hub, kit) == "[]"


GOVERNED_KIT = KIT + "ACCESS_POLICY_FILE=./governance.SCR.toml\n"
FLOWER_GOVERNED_KIT = GOVERNED_KIT.replace("FL_BACKEND=nvflare", "FL_BACKEND=flower")
# Also on the command line: CI runs this suite from `make ... FL_BACKEND=nvflare`, whose MAKEFLAGS
# the scratch make inherits, and a command-line variable beats the kit file's.
ON_FLOWER = "FL_BACKEND=flower"


def _reload(probe_output: str, policy: bool = True, logged: str = "") -> tuple[subprocess.CompletedProcess[str], str]:
    """Run reload_governance.sh on NVFLARE against a stub docker; return the result and the calls it made.

    The stub prints ``probe_output`` for every ``compose run`` probe and a ``[governance]`` line naming
    ``logged`` (by default the document's own hash) for ``compose logs``.
    """
    with tempfile.TemporaryDirectory() as tmp:
        doc = Path(tmp) / "governance.toml"
        doc.write_text("[fl_privacy]\n")
        want = hashlib.sha256(doc.read_bytes()).hexdigest()[:12]
        calls = Path(tmp) / "calls"
        stub = Path(tmp) / "docker"
        stub.write_text(
            "#!/bin/sh\n"
            'echo " $*" | sed "s/ compose -p trust9//" >> "$CALLS"\n'
            'case "$*" in *" run "*) echo "$PROBE";; *" logs "*) echo "[governance] $LOGGED";; esac\n'
        )
        stub.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{tmp}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "PROBE": probe_output,
            "LOGGED": logged or f"policy sha256={want}",
            "SERVICES": "data-access-api fl-governance-init",
            "COMPOSE": "docker compose -p trust9",
            "COMPOSE_UP": "docker compose -p trust9",
            "TRUST_PROJECT": "trust9",
            "POLICY_DOC": str(doc) if policy else "",
            "GOVERNANCE_INIT": "fl-governance-init",
            "FL_CLIENT_INIT": "fl-client-init",
            "FL_CLIENT_INIT_PROBE": "test -x /opt/flip/fl-client-init.sh",
            "API_IMAGE_TAG": "v1",
            "FL_IMAGE_TAG": "v1",
        }
        result = subprocess.run(
            ["bash", str(RELOAD_SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False
        )
        return result, calls.read_text() if calls.exists() else ""


class Governance(unittest.TestCase):
    """check-governance / reload-governance and the remote-daemon refusal (FLIP#1259)."""

    def test_check_governance_runs_both_checkers_without_syncing_a_project(self):
        """`uv run` in a service directory installed nvflare/pandas/fastapi onto the trust host to
        run stdlib-only modules. Both halves now run as files on a bare interpreter."""
        out = dry_run("check-governance", kit=GOVERNED_KIT)
        assert out.count("--no-project") == 2, out
        assert "data-access-api/data_access_api/scripts/check_governance.py" in out, out
        assert "flip-utils/flip/nvflare/site_policy.py --check --fl-backend nvflare" in out, out
        assert "cd ../flip-utils" not in out, out
        assert "cd data-access-api" not in out, out

    def test_check_governance_forwards_every_site_privacy_name(self):
        """Only the three known names were forwarded, so a misspelt one was never seen."""
        kit = GOVERNED_KIT + "FL_SITE_PRIVACY_PERCENTIL=5\n"
        out = dry_run("check-governance", kit=kit)
        assert 'FL_SITE_PRIVACY_PERCENTIL="5"' in out, out

    def test_check_governance_tells_the_renderer_the_backend(self):
        out = dry_run("check-governance", ON_FLOWER, kit=FLOWER_GOVERNED_KIT)
        assert "--fl-backend flower" in out, out

    def test_reload_governance_on_nvflare_re_extracts_for_the_clients(self):
        out = dry_run("reload-governance", kit=GOVERNED_KIT)
        script = RELOAD_SCRIPT.read_text()
        assert "fl-governance-init fl-client-init $clients" in out, out
        assert "bash deploy/scripts/reload_governance.sh" in out, out
        assert "--force-recreate --pull never" in script
        assert "[governance]" in script  # waits for the startup line
        assert_data_safe(out + script, "reload-governance")

    def test_reload_governance_on_flower_leaves_the_clients_alone(self):
        """Nothing on Flower reads the document, so recreating its clients only killed their jobs."""
        out = dry_run("reload-governance", ON_FLOWER, kit=FLOWER_GOVERNED_KIT)
        assert "fl-governance-init" not in out, out
        assert "fl-client-init" not in out, out
        assert 'services="data-access-api"' in out, out
        assert 'if [ -n "" ]' in out, out  # the client branch is compiled out

    def test_reload_governance_neither_pulls_nor_prepares_data_dirs(self):
        """A policy edit must not swap the image (dev pull_policy: always) or touch data dirs."""
        out = dry_run("reload-governance", kit=GOVERNED_KIT) + RELOAD_SCRIPT.read_text()
        assert 'mkdir -p "$base/net-1"' not in out, out
        assert " pull" not in out.replace("--pull never", ""), out

    def test_up_fl_clients_kit_runs_the_extract_first(self):
        """--no-deps skips dependencies, so the init must be named or the clients start on a stale extract."""
        out = dry_run("up-fl-clients-kit", kit=GOVERNED_KIT)
        assert "fl-governance-init fl-client-init $clients" in out, out

    def test_up_fl_clients_kit_renders_an_ungoverned_kit_too(self):
        """fl-client-init renders resources.json and the FL_SITE_PRIVACY_* policy with or without a document."""
        out = dry_run("up-fl-clients-kit", kit=KIT)
        assert "fl-governance-init fl-client-init $clients" in out, out

    def test_up_fl_clients_kit_on_flower_names_no_flare_init(self):
        """The Flower composes have no fl-client-init, and `up` would refuse an unknown service."""
        out = dry_run("up-fl-clients-kit", ON_FLOWER, kit=KIT.replace("FL_BACKEND=nvflare", "FL_BACKEND=flower"))
        assert "fl-client-init" not in out, out
        assert "fl-governance-init" not in out, out

    def test_a_governance_document_is_refused_over_a_remote_daemon(self):
        """Compose resolves the document on this machine and the trust host would mount a path it
        does not have (EC2 over DOCKER_CONTEXT=flip-trust)."""
        for target in ("upgrade-trust", "up-trust-ec2"):
            result = run_target(target, "YES=1", kit=GOVERNED_KIT, env={"DOCKER_HOST": "ssh://flip-trust"})
            assert result.returncode != 0, (target, result.stdout)
            assert "remote daemon (ssh://flip-trust)" in result.stdout, (target, result.stdout, result.stderr)
        # reload-governance validates first (its prerequisite needs the real checkers), so its
        # refusal is read off the recipe instead.
        assert "points at a remote daemon" in dry_run("reload-governance", kit=GOVERNED_KIT)

    def test_the_current_context_counts_when_docker_context_is_unset(self):
        """`docker context use flip-trust` leaves no DOCKER_CONTEXT in the environment."""
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = Path(stub_dir) / "docker"
            stub.write_text('#!/bin/sh\ncase "$*" in "context inspect"*) echo ssh://flip-trust;; *) exit 0;; esac\n')
            stub.chmod(0o755)
            env = {"PATH": f"{stub_dir}:{os.environ['PATH']}", "DOCKER_HOST": "", "DOCKER_CONTEXT": ""}
            result = run_target("upgrade-trust", "YES=1", kit=GOVERNED_KIT, env=env)
        assert result.returncode != 0, result.stdout
        assert "remote daemon (ssh://flip-trust)" in result.stdout, result.stdout + result.stderr

    def test_a_local_tcp_daemon_is_not_remote(self):
        result = run_target("upgrade-trust", "YES=1", kit=GOVERNED_KIT, env={"DOCKER_HOST": "tcp://localhost:2375"})
        assert "remote daemon" not in result.stdout, result.stdout

    def test_check_governance_validates_the_kits_filter_without_a_document(self):
        """A misspelt FL_SITE_PRIVACY_* name is dropped silently by compose, so it must be caught here
        even when the trust has no document."""
        out = dry_run("check-governance", kit=KIT + "FL_SITE_PRIVACY_PERCENTIL=5\n")
        assert "site_policy.py --check --fl-backend nvflare" in out, out
        assert 'FL_SITE_PRIVACY_PERCENTIL="5"' in out, out

    def test_reload_governance_refuses_an_fl_image_that_cannot_extract_before_recreating(self):
        script = RELOAD_SCRIPT.read_text()
        preflight = script.index("site_policy --help")
        recreate = script.index("--force-recreate")
        assert preflight < recreate, script
        result, calls = _reload(probe_output="")
        assert result.returncode == 1, result.stdout
        assert "cannot extract it" in result.stdout, result.stdout
        assert " up " not in calls, calls

    def test_reload_governance_refuses_an_fl_image_without_the_init_step_before_recreating(self):
        """An FL client held back to an image from before FLIP#1570 would not start under these composes."""
        for kit in (KIT, GOVERNED_KIT):
            out = dry_run("reload-governance", kit=kit)
            assert "FL_CLIENT_INIT_PROBE='test -x /opt/flip/fl-client-init.sh" in out, out
        script = RELOAD_SCRIPT.read_text()
        assert script.index("grep -q -- --assert-rendered") < script.index("--force-recreate"), script
        assert "test -x" not in dry_run("reload-governance", ON_FLOWER, kit=FLOWER_GOVERNED_KIT)
        result, calls = _reload(probe_output="--extract", policy=False)
        assert result.returncode == 1, result.stdout
        assert "predates the read-only client kit" in result.stdout, result.stdout
        assert " up " not in calls, calls

    def test_reload_governance_recreates_then_checks_the_document_it_validated(self):
        """With both probes passing it recreates without pulling and reads back the document's hash."""
        result, calls = _reload(probe_output="--extract --assert-rendered")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "up -d --no-deps --force-recreate --pull never data-access-api fl-governance-init" in calls, calls
        assert "✅ data-access-api enforces the document you validated" in result.stdout, result.stdout
        mismatch, _ = _reload(probe_output="--extract --assert-rendered", logged="policy sha256=000000000000")
        assert mismatch.returncode == 1, mismatch.stdout
        assert "reports a different document" in mismatch.stdout, mismatch.stdout

    def test_a_remote_daemon_without_a_document_is_not_refused(self):
        out = run_target("upgrade-trust", "YES=1", dry=True, env={"DOCKER_HOST": "ssh://flip-trust"})
        assert out.returncode == 0, out.stdout + out.stderr


class DevelopmentFlRegistry(unittest.TestCase):
    """A direct `make -C trust …` in development resolves the FL registry like `make up` (FLIP#1384).

    A dev kit leaves its Hub-shared block commented out and inherits it from the hub's
    .env.development, which normally sets DOCKER_REGISTRY but not DOCKER_FL_REGISTRY. A bare
    `export DOCKER_FL_REGISTRY` ahead of fl_backend.mk defines it as empty, so its
    `?= $(DOCKER_REGISTRY)` never applies and the FL client image loses its registry.
    """

    HUB_ENV = "DOCKER_REGISTRY=ghcr.io/londonaicentre/\nDOCKER_TAG=stag\nDOCKER_FL_TAG=stag\nFL_BACKEND=nvflare\n"
    DEV_KIT = KIT.split("# ── Hub-shared")[0] + "# ── Hub-shared (managed) ──\n# DOCKER_FL_REGISTRY=\n"

    def fl_registry(self, *extra: str, hub_env: str = HUB_ENV) -> str:
        """DOCKER_FL_REGISTRY as trust/Makefile exports it to its recipes (what compose reads)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in (
                "deploy/data_root.mk",
                "deploy/env_mode.mk",
                "deploy/fl_backend.mk",
                "deploy/instance.mk",
                "deploy/portable.mk",
                "trust/Makefile",
            ):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text((Path(__file__).resolve().parents[2] / rel).read_text())
            (root / ".env.development").write_text(hub_env)
            (root / "trust" / ".env.SCR.development").write_text(self.DEV_KIT)
            (root / "probe.mk").write_text("fl-registry: ; @echo [$$DOCKER_FL_REGISTRY]\n")
            # The caller's DOCKER_*/HUB/MAKEFLAGS would pre-empt the scratch env files.
            dropped = {"PROD", "HUB", "MAKEFLAGS"}
            env = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_") and k not in dropped}
            out = subprocess.run(
                [
                    "make",
                    "-s",
                    "-C",
                    str(root / "trust"),
                    # Read after the Makefile, like --eval, which make 3.81 lacks.
                    "-f",
                    "Makefile",
                    "-f",
                    str(root / "probe.mk"),
                    "fl-registry",
                    "KIT=SCR",
                    *extra,
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            )
            assert out.returncode == 0, out.stdout + out.stderr
            return out.stdout.strip().splitlines()[-1]

    def test_fl_registry_defaults_to_the_hub_registry(self):
        assert self.fl_registry() == "[ghcr.io/londonaicentre/]"

    def test_a_hub_env_fl_registry_wins_over_the_default(self):
        assert self.fl_registry(hub_env=self.HUB_ENV + "DOCKER_FL_REGISTRY=localhost:5000/\n") == "[localhost:5000/]"

    def test_an_explicit_empty_fl_registry_still_selects_local_images(self):
        assert self.fl_registry("DOCKER_FL_REGISTRY=") == "[]"


class ReconvertNifti(unittest.TestCase):
    """reconvert-nifti reports unless LAUNCH is set, and hands each option to the command (FLIP#1456 G3)."""

    COMMAND = "python -m imaging_api.scripts.reconvert_nifti"

    def test_by_default_it_only_reports(self):
        out = dry_run("reconvert-nifti")
        assert self.COMMAND in out, out
        for flag in ("--launch", "--project", "--wait", "--max-attempts", "--relaunch-unfinished"):
            assert flag not in out, f"{flag} without being asked:\n{out}"
        assert_data_safe(out, "reconvert-nifti")

    def test_each_option_reaches_the_command(self):
        out = dry_run(
            "reconvert-nifti", "PROJECT=P1 P2", "LAUNCH=1", "WAIT=5", "MAX_ATTEMPTS=2", "RELAUNCH_UNFINISHED=1"
        )
        expected = f"{self.COMMAND} --project P1 --project P2 --launch --wait 5 --max-attempts 2 --relaunch-unfinished"
        assert expected in " ".join(out.replace("\\\n", " ").split()), out

    def test_the_seeding_projects_list_does_not_narrow_it(self):
        """PROJECTS is the datasets to seed (default cxr_project), not XNAT projects."""
        out = dry_run("reconvert-nifti", "PROJECTS=cxr_project prostate_project")
        assert "--project" not in out, out


@unittest.skipUnless(shutil.which("docker"), "docker CLI not installed")
class FlClientList(unittest.TestCase):
    """up/down-fl-clients-kit act on the fl-clients the composed stack defines (FLIP#1677).

    Development runs one per FL net, a deployed trust only net-1: a hardcoded net-2 made both
    targets fail on every deployed Compose trust. Renders the real compose files (config only).
    """

    PROBE = 'fl-clients: ; @$(resolve_fl_clients); echo "[$$clients]"\n'

    def clients(self, hub: str, backend: str, gpus: str = "0") -> list[str]:
        kit = KIT.replace("FL_BACKEND=nvflare", f"FL_BACKEND={backend}").replace(
            "NUM_AVAILABLE_GPUS=0", f"NUM_AVAILABLE_GPUS={gpus}"
        )
        result = run_target("fl-clients", hub=hub, kit=kit, probe=self.PROBE)
        assert result.returncode == 0, result.stdout + result.stderr
        listed = next(line for line in result.stdout.splitlines() if line.startswith("["))
        return sorted(listed.strip("[ ]").split())

    def test_development_runs_a_client_per_net_and_production_one(self):
        for backend in ("nvflare", "flower"):
            for gpus in ("0", "1"):
                with self.subTest(backend=backend, gpus=gpus):
                    assert self.clients("", backend, gpus) == ["fl-client-net-1", "fl-client-net-2"]
                    assert self.clients("prod", backend, gpus) == ["fl-client-net-1"]

    def test_no_client_in_the_config_fails_instead_of_acting_on_every_service(self):
        with tempfile.TemporaryDirectory() as stub_dir:
            stub = Path(stub_dir) / "docker"
            stub.write_text("#!/bin/sh\necho trust-api\n")
            stub.chmod(0o755)
            result = run_target("fl-clients", probe=self.PROBE, env={"PATH": f"{stub_dir}:{os.environ['PATH']}"})
        assert result.returncode != 0, result.stdout
        assert "No fl-client-net-N service" in result.stdout, result.stdout

    def test_the_targets_take_the_list_from_the_config(self):
        for target in ("up-fl-clients-kit", "down-fl-clients-kit"):
            out = dry_run(target)
            assert "config --services" in out, out
            assert "fl-client-net-2" not in out.replace('"$base/net-2"', ""), out


class DeployedPull(unittest.TestCase):
    def test_a_deployed_trust_without_a_kit_registry_still_pulls_fresh(self):
        """Kits carry no registry since FLIP#1480; the FL client's `--pull always` must not go with it."""
        # A calling make (this suite's own runner) exports an empty DOCKER_FL_REGISTRY, which would decide it.
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCKER_") and k != "MAKEFLAGS"}
        with mock.patch.dict(os.environ, env, clear=True):
            assert "up -d --pull always" in dry_run("up-trust")


class FlClientKey(unittest.TestCase):
    """The fl-client runs researcher code, so it gets a key derived from the trust-internal one."""

    def test_the_makefile_derives_the_key_the_services_expect(self):
        # Pinned with fl_client_key() in imaging-api / data-access-api and the Helm chart.
        kit = kit_with("TRUST_INTERNAL_SERVICE_KEY=x", "TRUST_INTERNAL_SERVICE_KEY=abc-123_x")
        result = run_target("print-fl-key", kit=kit, probe="print-fl-key:\n\t@echo $(TRUST_FL_CLIENT_KEY)\n")
        assert result.returncode == 0, result.stderr
        # Not the last word: under a calling make (CI's runner) make ends with its "Leaving directory" line.
        assert PINNED_FL_CLIENT_KEY in result.stdout.split(), result.stdout

    def test_the_key_is_hashed_as_compose_reads_the_kit_line(self):
        # The services get compose's reading of the line (quotes, trailing blanks and CR dropped).
        for line in ('"abc-123_x"', "'abc-123_x'", "abc-123_x  ", "abc-123_x\r"):
            kit = kit_with("TRUST_INTERNAL_SERVICE_KEY=x", f"TRUST_INTERNAL_SERVICE_KEY={line}")
            result = run_target("print-fl-key", kit=kit, probe="print-fl-key:\n\t@echo $(TRUST_FL_CLIENT_KEY)\n")
            assert result.returncode == 0, result.stderr
            assert PINNED_FL_CLIENT_KEY in result.stdout.split(), repr(line)

    def test_a_key_holding_shell_syntax_is_hashed_not_run(self):
        key = "ab'c;echo INJECTED;`echo TICK`"
        expected = hashlib.sha256(f"flip-fl-client:{key}".encode()).hexdigest()
        kit = kit_with("TRUST_INTERNAL_SERVICE_KEY=x", f"TRUST_INTERNAL_SERVICE_KEY={key}")
        result = run_target("print-fl-key", kit=kit, probe="print-fl-key:\n\t@echo $(TRUST_FL_CLIENT_KEY)\n")
        assert result.returncode == 0, result.stderr
        assert expected in result.stdout.split(), result.stdout
        assert "INJECTED" not in result.stdout + result.stderr
        assert "TICK" not in result.stdout + result.stderr

    def test_no_fl_client_compose_service_gets_the_trust_internal_key(self):
        compose_dir = Path(__file__).resolve().parents[1] / "deploy" / "compose"
        for name in ("development", "prod"):
            for backend in ("nvflare", "flower"):
                text = (compose_dir / f"compose_trust.{name}.{backend}.yml").read_text()
                # `?`: compose run without the Makefile refuses, rather than start a client with an empty key.
                assert "TRUST_INTERNAL_SERVICE_KEY=${TRUST_FL_CLIENT_KEY?" in text, f"{name}.{backend}"
                assert "${TRUST_INTERNAL_SERVICE_KEY}" not in text, f"{name}.{backend}"


class FlKitOwner(unittest.TestCase):
    """prepare-host-dirs gives the FL kit to its client's uid, owner-only (FLIP#1964)."""

    PROBE = "probe-kit:\n\t$(ensure_fl_kit_owner)\n"
    FLOWER = kit_with("FL_BACKEND=nvflare", "FL_BACKEND=flower")

    def test_prepare_host_dirs_owns_the_kit(self):
        assert "go-rwx" in dry_run("prepare-host-dirs"), "prepare-host-dirs no longer reaches ensure_fl_kit_owner"

    def test_the_owner_and_path_follow_the_backend(self):
        flare = run_target("probe-kit", probe=self.PROBE, dry=True).stdout
        assert 'kit="/nonexistent/fl-kit/net-1/services/Trust_9"; owner="1000:1000"' in flare, flare
        flower = run_target("probe-kit", kit=self.FLOWER, probe=self.PROBE, dry=True).stdout
        assert 'kit="/nonexistent/fl-kit/net-1"; owner="49999:49999"' in flower, flower
        uid = run_target("probe-kit", kit=self.FLOWER + "FLIP_UID=4242\nFLIP_GID=4243\n", probe=self.PROBE, dry=True)
        assert 'owner="4242:4243"' in uid.stdout, uid.stdout

    def test_a_kit_not_unpacked_yet_is_left_for_a_rerun(self):
        result = run_target("probe-kit", probe=self.PROBE)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "No FL kit at /nonexistent/fl-kit/net-1/services/Trust_9 yet" in result.stdout, result.stdout

    def test_the_kit_ends_up_private_to_its_owner(self):
        """Run for real with FLIP_UID as this user, so chown needs no root; a world-readable kit is closed."""
        ids = f"FLIP_UID={os.getuid()}\nFLIP_GID={os.getgid()}\n"
        for kit, sub in ((KIT, "net-1/services/Trust_9"), (self.FLOWER, "net-1")):
            with tempfile.TemporaryDirectory() as td, self.subTest(sub=sub):
                key = Path(td, "net-1/services/Trust_9/startup/client.key")
                key.parent.mkdir(parents=True)
                key.write_text("key")
                for p in (key, *key.parents):
                    if str(p).startswith(td + "/"):
                        p.chmod(0o755 if p.is_dir() else 0o644)
                kit = kit.replace("FL_KIT_DIR=/nonexistent/fl-kit", f"FL_KIT_DIR={td}") + ids
                result = run_target("probe-kit", kit=kit, probe=self.PROBE)
                assert result.returncode == 0, result.stdout + result.stderr
                for p in [Path(td, sub), *Path(td, sub).rglob("*")]:
                    assert p.stat().st_mode & 0o077 == 0, f"{p} is {oct(p.stat().st_mode & 0o777)}"


class KitIsCheckedFirstTests(unittest.TestCase):
    def test_a_wrong_kit_stops_before_anything_is_created(self):
        """The check sat in the recipe, behind prerequisites that create five Docker networks."""
        out = dry_run("up-trust")
        assert out.index("Kit file") < out.index("docker network"), out
        result = run_target("up-trust", "KIT=NOPE")
        assert result.returncode != 0
        assert "Kit file trust/.env.NOPE.prod not found." in result.stdout, result.stdout + result.stderr
        assert "make -C trust install-kit FILE=<downloaded kit> HUB=prod" in result.stdout, result.stdout
        assert "network" not in result.stdout + result.stderr, result.stdout + result.stderr

    def test_a_development_kit_is_still_told_to_register(self):
        result = run_target("up-trust", "KIT=NOPE", hub="")
        assert "make register-trusts" in result.stdout, result.stdout + result.stderr

    def test_help_lists_the_operator_verbs(self):
        out = run_target("help").stdout
        for verb in (
            "install-kit",
            "up-onprem-trust",
            "check-onprem-trust",
            "upgrade-onprem-trust",
            "down-onprem-trust",
        ):
            assert verb in out, out


class DownUnregisteredKitTests(unittest.TestCase):
    """A kit register-trust never filled has never run, so `down` has nothing to stop (FLIP#2297)."""

    UNREGISTERED = kit_with("FL_KIT_SLOT_NUMBER=9", "FL_KIT_SLOT_NUMBER=<run-make-register-trust>")

    def test_an_unregistered_kit_stops_nothing_and_passes(self):
        planned = run_target("down-trust", kit=self.UNREGISTERED, hub="", dry=True)
        assert planned.returncode == 0, planned.stdout + planned.stderr
        assert "compose" not in planned.stdout, planned.stdout
        result = run_target("down-trust", kit=self.UNREGISTERED, hub="")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "never registered" in result.stdout, result.stdout

    def test_a_registered_kit_is_still_stopped(self):
        out = dry_run("down-trust")
        assert "-p flip-trust down --remove-orphans" in out, out
        assert "down-xnat" in out, out


class OrthancLoopbackPort(unittest.TestCase):
    """Orthanc's plain HTTP sits on the host's loopback at PACS_LOOPBACK_PORT, PACS_UI_PORT + 10000 unless the
    kit sets it: PACS_UI_PORT is web-proxy's HTTPS listener, which is not up before the XNAT stack (FLIP#2549)."""

    def test_wait_pacs_asks_the_loopback_port(self):
        out = dry_run("wait-pacs")
        assert "http://127.0.0.1:18099/system" in out, out

    def test_the_kit_can_name_the_loopback_port(self):
        out = dry_run("wait-pacs", kit=KIT + "PACS_LOOPBACK_PORT=28099\n")
        assert "http://127.0.0.1:28099/system" in out, out

    def test_seeding_is_given_the_loopback_port(self):
        out = dry_run("seed-orthanc", "PROJECTS=p")
        assert "PACS_LOOPBACK_PORT=18099" in out, out

    def test_a_port_that_gives_no_loopback_port_is_refused(self):
        """Not a number, or past 65535 once 10000 is added: Compose would publish Orthanc on a random port."""
        for line in ("PACS_UI_PORT=pacs\n", "PACS_UI_PORT=60000\n", "PACS_LOOPBACK_PORT=70000\n"):
            result = run_target("wait-pacs", kit=KIT + line, dry=True)
            assert result.returncode != 0, f"{line.strip()} accepted:\n{result.stdout}"
            assert "PACS_LOOPBACK_PORT" in result.stderr, result.stderr


if __name__ == "__main__":
    main()
