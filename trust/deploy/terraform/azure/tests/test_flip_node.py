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
"""Black-box tests for vm/templates/flip-node.sh with every system tool stubbed (FLIP#1390).

The helper runs as root on the node, so the tests point it at a temp dir through its env
overrides and put stub blkid/mkfs.ext4/mount/git/ansible-* commands first on PATH.
"""

from __future__ import annotations

import io
import os
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest
from conftest import AZURE_DIR

SCRIPT = AZURE_DIR / "vm" / "templates" / "flip-node.sh"


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _setup(tmp_path: Path, *, disk_present: bool, has_fs: bool) -> tuple[dict, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    disk = tmp_path / "lun0"
    if disk_present:
        disk.write_text("")
    for tool in ("mkfs.ext4", "mount", "mountpoint", "ansible-galaxy", "ansible-playbook", "systemd-run", "chown"):
        _stub(bin_dir, tool, f'echo "{tool} $*" >> "{log}"; [ "{tool}" = mountpoint ] && exit 1; exit 0')
    _stub(bin_dir, "blkid", f'echo "blkid $*" >> "{log}"; exit {0 if has_fs else 2}')
    _stub(bin_dir, "git", f'echo "git $*" >> "{log}"; if [ "$1" = clone ]; then mkdir -p "${{@: -1}}/.git"; fi; exit 0')
    env_file = tmp_path / "node.env"
    env_file.write_text(
        "FLIP_REPO_URL=https://github.com/londonaicentre/FLIP.git\n"
        "FLIP_REF=0123456789abcdef0123456789abcdef01234567\n"  # pragma: allowlist secret
        "FLIP_ADMIN_USER=azureuser\nFL_BACKEND=nvflare\n"  # pragma: allowlist secret
        "KIT_DROP_URL=https://flipazkit01234567.blob.core.windows.net/kits\n"
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FLIP_NODE_ENV": str(env_file),
        "FLIP_DIR": str(tmp_path / "opt-flip"),
        "FLIP_DISK_CANDIDATES": str(disk),
        "FLIP_DISK_WAIT_SECONDS": "1",
        "FLIP_FSTAB": str(tmp_path / "fstab"),
        "FLIP_NODE_BIN": str(tmp_path / "installed-flip-node"),
        "FLIP_FETCH_BACKOFF_SECONDS": "0",
        "FLIP_FL_KIT_DIR": str(tmp_path / "opt-flip" / "fl-kit"),
    }
    return env, log


def _run(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)


def test_flip_node_waits_for_disk(tmp_path):
    env, log = _setup(tmp_path, disk_present=False, has_fs=False)
    result = _run(env, "provision")
    assert result.returncode != 0
    assert "data disk" in result.stderr.lower()
    assert not log.exists() or "ansible-playbook" not in log.read_text(), "must not provision onto the OS disk"


def test_provision_formats_a_blank_disk_and_runs_the_play(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=False)
    result = _run(env, "provision")
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "mkfs.ext4" in calls
    assert "git clone" in calls
    assert "0123456789abcdef0123456789abcdef01234567" in calls  # pragma: allowlist secret
    assert "ansible-galaxy install -r" in calls
    assert "ansible-playbook -i localhost, -c local" in calls
    assert "fl_backend=nvflare" in calls
    assert "LABEL=flipdata" in Path(env["FLIP_FSTAB"]).read_text()


def test_flip_node_never_reformats(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "provision").returncode == 0
    assert "mkfs.ext4" not in log.read_text()


def test_fstab_entry_is_not_duplicated(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    _run(env, "provision")
    _run(env, "provision")
    assert Path(env["FLIP_FSTAB"]).read_text().count("LABEL=flipdata") == 1


def test_selftest_rejects_unknown_backend(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    result = _run(env, "selftest", "pytorch")
    assert result.returncode != 0
    assert "nvflare or flower" in result.stderr


def test_selftest_starts_a_detached_unit(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "selftest", "flower").returncode == 0
    calls = log.read_text()
    assert "systemd-run --unit=flip-selftest-flower" in calls
    assert f"{env['FLIP_NODE_BIN']} run-selftest flower" in calls, "the unit runs the installed flip-node"


@pytest.mark.parametrize("args", [("flip-provision; id",), ("flip-provision", "80; id"), ("",)])
def test_logs_rejects_an_unsafe_unit_or_line_count(tmp_path, args):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    _stub(Path(env["PATH"].split(":")[0]), "journalctl", f'echo "journalctl $*" >> "{log}"')
    result = _run(env, "logs", *args)
    assert result.returncode == 2
    assert not log.exists() or "journalctl" not in log.read_text()


@pytest.mark.parametrize("command", ["provision", "reprovision"])
@pytest.mark.parametrize("ref", ["main", "develop", "0123abc", "v1.2"])
def test_a_branch_or_partial_ref_is_refused_on_every_checkout_path(tmp_path, command, ref):
    """Terraform pins flip_ref at first boot; reprovision must hold the node to the same rule."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    result = _run(env, command, ref)
    assert result.returncode == 2
    assert "never a branch" in result.stderr
    calls = log.read_text() if log.exists() else ""
    for tool in ("git", "systemd-run", "mount"):
        assert tool not in calls, f"{tool} ran before the ref was checked"


def test_provision_checks_out_a_release_tag(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "provision", "v0.12.0").returncode == 0
    assert "checkout --quiet --detach v0.12.0" in log.read_text()


def test_a_bare_provision_keeps_the_ref_the_node_was_moved_to(tmp_path):
    """FLIP_REF is first boot's ref: returning to it would undo every `reprovision REF=`."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "provision", "v0.12.0").returncode == 0
    # From here the checkout is detached, as `checkout --detach` leaves it: symbolic-ref exits 1.
    _stub(tmp_path / "bin", "git", f'echo "git $*" >> "{log}"; [[ " $* " != *" symbolic-ref "* ]]')
    log.write_text("")

    result = _run(env, "provision")

    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "checkout" not in calls
    assert "fetch" not in calls
    assert "ansible-playbook" in calls, "the play still runs, on the code already there"


@pytest.mark.parametrize(
    ("git", "why"),
    [
        ('[[ " $* " != *" symbolic-ref "* ]] || exit 128', "symbolic-ref itself failed (dubious ownership)"),
        (
            'case " $* " in *" symbolic-ref "*) exit 1 ;; *" rev-parse "*) exit 128 ;; esac',
            "detached, but HEAD does not resolve (a damaged repo)",
        ),
    ],
)
def test_a_bare_provision_stops_on_a_checkout_it_cannot_read(tmp_path, git, why):
    """Only a HEAD git confirms as detached is kept: any other failure must not run the play on what is on disk."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    (Path(env["FLIP_DIR"]) / "FLIP" / ".git").mkdir(parents=True)
    _stub(tmp_path / "bin", "git", f'echo "git $*" >> "{log}"; {git}')

    result = _run(env, "provision")

    assert result.returncode != 0, why
    assert "ansible-playbook" not in log.read_text(), why


def test_a_bare_provision_pins_a_clone_that_was_never_checked_out(tmp_path):
    """A first boot that failed between clone and checkout left the default branch: not a pin to keep."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    (Path(env["FLIP_DIR"]) / "FLIP" / ".git").mkdir(parents=True)

    assert _run(env, "provision").returncode == 0
    first_boot_ref = "0123456789abcdef0123456789abcdef01234567"  # pragma: allowlist secret
    assert f"checkout --quiet --detach {first_boot_ref}" in log.read_text()


def test_unknown_command_prints_usage(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    result = _run(env, "explode")
    assert result.returncode == 2
    assert "usage:" in result.stderr.lower()


# ── fetch-kit: the node downloads its kit from the kit drop with its own identity ──────────


def _tarball(path: Path, members: dict[str, str]) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def _stub_curl(env: dict, tmp_path: Path, tarball: Path, *, refusals: int = 0) -> Path:
    """IMDS answers with a token; the blob endpoint refuses `refusals` times with 403, then serves `tarball`."""
    log = tmp_path / "curl.log"
    count = tmp_path / "blob.count"
    _stub(
        Path(env["PATH"].split(":")[0]),
        "curl",
        f'''echo "curl $*" >> "{log}"
out=""; prev=""
for a in "$@"; do [ "$prev" = -o ] && out="$a"; prev="$a"; done
case "$*" in
  *169.254.169.254*) echo \'{{"access_token":"tok-abc"}}\'; exit 0;;
esac
n=$(( $(cat "{count}" 2>/dev/null || echo 0) + 1 )); echo $n > "{count}"
if [ "$n" -le {refusals} ]; then printf 403; exit 0; fi
cp "{tarball}" "$out"; printf 200''',
    )
    _stub(Path(env["PATH"].split(":")[0]), "sleep", "exit 0")
    return log


def test_fetch_kit_extracts_into_the_kits_dir_and_deletes_the_tarball(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    tarball = _tarball(tmp_path / "src.tar.gz", {".env.Trust_3": "TRUST_API_KEY=x\n", "fl-kit/net-1/a.txt": "kit"})
    log = _stub_curl(env, tmp_path, tarball)
    result = _run(env, "fetch-kit", "flip-trust-kit-Trust_3.tar.gz")
    assert result.returncode == 0, result.stderr
    dest = Path(env["FLIP_DIR"]) / "kits" / "flip-trust-kit-Trust_3"
    assert (dest / "fl-kit" / "net-1" / "a.txt").read_text() == "kit"
    assert (dest / ".env.Trust_3").exists()
    assert oct(dest.stat().st_mode & 0o777) == "0o700", "kits hold secrets: the dir is owner-only"
    assert not list((Path(env["FLIP_DIR"]) / "kits").glob("*.tar.gz")), "the tarball is deleted after extraction"
    calls = log.read_text()
    assert "resource=https://storage.azure.com/" in calls, "the token must be for Storage"
    assert "Authorization: Bearer tok-abc" in calls
    assert "https://flipazkit01234567.blob.core.windows.net/kits/flip-trust-kit-Trust_3.tar.gz" in calls


def test_fetch_kit_refuses_a_member_that_escapes_the_kit_dir(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    tarball = _tarball(tmp_path / "src.tar.gz", {"../../escaped.txt": "pwned"})
    _stub_curl(env, tmp_path, tarball)
    result = _run(env, "fetch-kit", "evil.tar.gz")
    assert result.returncode != 0
    assert "unsafe" in result.stderr.lower()
    assert not list(tmp_path.rglob("escaped.txt")), "nothing may be written outside the kit dir"


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_fetch_kit_refuses_a_link_member(tmp_path, kind):
    """A link can point outside the kit dir under a harmless name; a kit is plain files and dirs."""
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    tarball = tmp_path / "src.tar.gz"
    with tarfile.open(tarball, "w:gz") as tar:
        link = tarfile.TarInfo("fl-kit/escape")
        link.type = kind
        link.linkname = str(tmp_path / "outside") if kind == tarfile.SYMTYPE else "fl-kit/x"
        tar.addfile(link)
    _stub_curl(env, tmp_path, tarball)
    result = _run(env, "fetch-kit", "evil.tar.gz")
    assert result.returncode != 0
    assert "unsafe" in result.stderr.lower()
    assert not (Path(env["FLIP_DIR"]) / "kits" / "evil" / "fl-kit").exists(), "nothing was extracted"


def test_fetch_kit_waits_out_role_propagation(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    tarball = _tarball(tmp_path / "src.tar.gz", {"fl-kit/x": "1"})
    _stub_curl(env, tmp_path, tarball, refusals=2)
    result = _run(env, "fetch-kit", "selftest-nvflare.tar.gz")
    assert result.returncode == 0, result.stderr
    assert (Path(env["FLIP_DIR"]) / "kits" / "selftest-nvflare" / "fl-kit" / "x").exists()


def test_fetch_kit_gives_up_naming_the_likely_causes(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    env["FLIP_FETCH_ATTEMPTS"] = "3"
    tarball = _tarball(tmp_path / "src.tar.gz", {"fl-kit/x": "1"})
    _stub_curl(env, tmp_path, tarball, refusals=99)
    result = _run(env, "fetch-kit", "selftest-nvflare.tar.gz")
    assert result.returncode != 0
    assert "HTTP 403" in result.stderr
    assert "role" in result.stderr.lower()


def test_fetch_kit_rejects_a_name_with_a_path(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    result = _run(env, "fetch-kit", "../other/kit.tar.gz")
    assert result.returncode == 2
    assert "tar.gz" in result.stderr


def test_fetch_kit_needs_a_kit_drop(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    Path(env["FLIP_NODE_ENV"]).write_text(
        Path(env["FLIP_NODE_ENV"])
        .read_text()
        .replace("KIT_DROP_URL=https://flipazkit01234567.blob.core.windows.net/kits", "KIT_DROP_URL=")
    )
    result = _run(env, "fetch-kit", "selftest-nvflare.tar.gz")
    assert result.returncode != 0
    assert "kit drop" in result.stderr.lower()


def test_provision_refreshes_flip_node_from_the_checkout(tmp_path):
    """cloud-init installs flip-node once; a reprovision to a new ref must bring its flip-node too."""
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    repo_copy = Path(env["FLIP_DIR"]) / "FLIP" / "deploy" / "providers" / "azure" / "vm" / "templates" / "flip-node.sh"
    repo_copy.parent.mkdir(parents=True)
    repo_copy.write_text("#!/bin/bash\necho new\n")
    assert _run(env, "provision").returncode == 0
    installed = Path(env["FLIP_NODE_BIN"])
    assert installed.read_text() == "#!/bin/bash\necho new\n"
    assert installed.stat().st_mode & stat.S_IXUSR


def test_run_selftest_runs_on_the_delivered_kit(tmp_path):
    """A production node never provisions: the self-test fetches the kit the operator packed."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    tarball = _tarball(tmp_path / "src.tar.gz", {"fl-kit/net-1/certificates/ca.crt": "ca"})
    _stub_curl(env, tmp_path, tarball)
    _stub(
        Path(env["PATH"].split(":")[0]),
        "make",
        f'echo "make $* SKIP=$SELFTEST_SKIP_PROVISION KIT=$SELFTEST_DEV_KIT_DIR STAGE=$SELFTEST_FL_KIT_DIR" >> "{log}"',
    )
    result = _run(env, "run-selftest", "flower")
    assert result.returncode == 0, result.stderr
    kit = Path(env["FLIP_DIR"]) / "kits" / "selftest-flower" / "fl-kit"
    staged = Path(env["FLIP_DIR"]) / "selftest" / "fl-kit"
    assert f"selftest-node FL_BACKEND=flower SKIP=1 KIT={kit} STAGE={staged}" in log.read_text()
    assert staged != Path(env["FLIP_FL_KIT_DIR"]), "never where a joined trust's kit lives"


@pytest.mark.parametrize("command", ["selftest", "run-selftest"])
def test_the_selftest_refuses_on_a_node_that_has_joined(tmp_path, command):
    """It would start a second trust beside the real one, and its first install empties XNAT's dir."""
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    Path(env["FLIP_DIR"]).mkdir(parents=True, exist_ok=True)
    (Path(env["FLIP_DIR"]) / ".joined").write_text("AZ1\n")
    _stub(Path(env["PATH"].split(":")[0]), "make", f'echo "make $*" >> "{log}"')
    result = _run(env, command, "nvflare")
    assert result.returncode == 1
    assert "joined a hub as trust AZ1" in result.stderr
    assert not log.exists() or ("selftest-node" not in log.read_text() and "systemd-run" not in log.read_text())


def test_run_selftest_stops_when_no_kit_was_delivered(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    env["FLIP_FETCH_ATTEMPTS"] = "1"
    tarball = _tarball(tmp_path / "src.tar.gz", {"fl-kit/x": "1"})
    _stub_curl(env, tmp_path, tarball, refusals=99)
    _stub(Path(env["PATH"].split(":")[0]), "make", f'echo "make $*" >> "{log}"')
    result = _run(env, "run-selftest", "nvflare")
    assert result.returncode != 0
    assert "trust/deploy/terraform/azure/vm selftest-kit FL_BACKEND=nvflare" in result.stderr, (
        "the error says how to deliver one"
    )
    assert not log.exists() or "selftest-node" not in log.read_text()


# ── join: install a hub-registered kit and bring the trust up ───────────────────────────────


def _join_kit(tmp_path: Path, backend: str, extra: dict[str, str] | None = None) -> Path:
    kit = f"TRUST_CODE=AZ1\nFL_BACKEND={backend}\nFL_KIT_SLOT=Trust_3\nFL_KIT_SLOT_NUMBER=3\n"
    members = {".env.AZ1.stag": kit + "OMOP_EXTERNAL_HOST=flip.postgres.database.azure.com\n"}
    if backend == "nvflare":
        members["fl-kit/net-1/services/Trust_3/startup/fed_client.json"] = "{}"
    else:
        members["fl-kit/net-1/certificates/ca.crt"] = "ca"
        members["fl-kit/net-1/keys/supernode_credentials_3"] = "key"
    return _tarball(tmp_path / "join.tar.gz", {**members, **(extra or {})})


def _join(tmp_path: Path, backend: str, *args: str, extra: dict[str, str] | None = None):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    (Path(env["FLIP_DIR"]) / "FLIP" / "trust").mkdir(parents=True)
    _stub_curl(env, tmp_path, _join_kit(tmp_path, backend, extra))
    for tool in ("make", "chgrp"):
        _stub(Path(env["PATH"].split(":")[0]), tool, f'echo "{tool} $*" >> "{log}"')
    return env, log, _run(env, "run-join", *(args or ("flip-trust-kit-AZ1-20261009.tar.gz", "AZ1", "stag")))


def test_join_installs_the_kit_file_owner_only_with_the_node_settings(tmp_path):
    env, log, result = _join(tmp_path, "nvflare")
    assert result.returncode == 0, result.stderr
    kit = Path(env["FLIP_DIR"]) / "FLIP" / "trust" / ".env.AZ1.stag"
    assert oct(kit.stat().st_mode & 0o777) == "0o600", "the kit file holds the trust's keys"
    text = kit.read_text()
    assert text.startswith("TRUST_CODE=AZ1\n"), "the hub's values come first, unchanged"
    assert f"FL_KIT_DIR={env['FLIP_FL_KIT_DIR']}" in text.split("flip-node join", 1)[1], (
        "node settings come last, so they win"
    )
    assert "NUM_AVAILABLE_GPUS=0" in text


def test_join_marks_the_node_as_joined_so_the_selftest_refuses(tmp_path):
    env, _, result = _join(tmp_path, "nvflare")
    assert result.returncode == 0, result.stderr
    assert (Path(env["FLIP_DIR"]) / ".joined").read_text().strip() == "AZ1"


def test_join_stages_the_nvflare_slot_for_its_client_and_brings_the_trust_up(tmp_path):
    env, log, result = _join(tmp_path, "nvflare")
    assert result.returncode == 0, result.stderr
    staged = Path(env["FLIP_FL_KIT_DIR"]) / "net-1" / "services" / "Trust_3" / "startup" / "fed_client.json"
    assert staged.exists()
    calls = log.read_text()
    assert f"chown -R 1000:1000 {env['FLIP_FL_KIT_DIR']}/net-1" in calls, "the NVFLARE client is uid 1000"
    assert "up-onprem-trust KIT=AZ1 HUB=stag" in calls


def test_join_points_the_kit_at_the_images_tree_the_play_made(tmp_path):
    """A per-kit dir would be made by root at bring-up, and net-N would inherit root (num_samples=0)."""
    env, _, result = _join(tmp_path, "nvflare")
    assert result.returncode == 0, result.stderr
    text = (Path(env["FLIP_DIR"]) / "FLIP" / "trust" / ".env.AZ1.stag").read_text()
    assert f"BASE_IMAGES_DOWNLOAD_DIR={env['FLIP_DIR']}/data/images\n" in text


def test_join_stages_no_certificate_file_but_the_ca(tmp_path):
    """A kit packed before the packager named its files also carries the SuperLink's TLS key: it is not staged."""
    server_files = {"fl-kit/net-1/certificates/server.key": "key", "fl-kit/net-1/certificates/server.pem": "pem"}
    env, _, result = _join(tmp_path, "flower", extra=server_files)
    assert result.returncode == 0, result.stderr
    certificates = Path(env["FLIP_FL_KIT_DIR"]) / "net-1" / "certificates"
    assert sorted(p.name for p in certificates.iterdir()) == ["ca.crt"]
    assert oct((certificates / "ca.crt").stat().st_mode & 0o777) == "0o644"


def test_join_stages_the_flower_key_for_the_supernode(tmp_path):
    env, log, result = _join(tmp_path, "flower")
    assert result.returncode == 0, result.stderr
    key = Path(env["FLIP_FL_KIT_DIR"]) / "net-1" / "keys" / "supernode_credentials_3"
    assert oct(key.stat().st_mode & 0o777) == "0o640"
    assert f"chgrp 49999 {key}" in log.read_text(), "the supernode reads its key as gid 49999"


def test_join_refuses_a_kit_without_its_kit_file(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    _stub_curl(env, tmp_path, _tarball(tmp_path / "j.tar.gz", {"fl-kit/net-1/x": "1"}))
    _stub(Path(env["PATH"].split(":")[0]), "make", f'echo "make $*" >> "{log}"')
    result = _run(env, "run-join", "flip-trust-kit-AZ1-20261009.tar.gz", "AZ1", "stag")
    assert result.returncode != 0
    assert ".env.AZ1" in result.stderr
    assert not log.exists() or "up-onprem-trust" not in log.read_text()


def test_join_refuses_a_kit_that_names_no_omop_database(tmp_path):
    """The stack would otherwise start a database container (FLIP#2604). Snowflake is the site's too."""
    kit = "\n".join(["FL_BACKEND=nvflare", "FL_KIT_SLOT=Trust_3", "FL_KIT_SLOT_NUMBER=3", ""])
    env, log, result = _join(tmp_path, "nvflare", extra={".env.AZ1.stag": kit})
    assert result.returncode != 0
    assert "sets no OMOP_EXTERNAL_HOST" in result.stderr
    assert "up-onprem-trust" not in (log.read_text() if log.exists() else "")
    assert not (Path(env["FLIP_DIR"]) / ".joined").exists(), "the self-test may still run"


def test_join_takes_a_kit_whose_omop_is_in_snowflake(tmp_path):
    kit = "\n".join(["FL_BACKEND=nvflare", "FL_KIT_SLOT=Trust_3", "FL_KIT_SLOT_NUMBER=3", "OMOP_BACKEND=snowflake", ""])
    _, _, result = _join(tmp_path, "nvflare", extra={".env.AZ1.stag": kit})
    assert result.returncode == 0, result.stderr


def test_join_rejects_unsafe_arguments(tmp_path):
    env, _ = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "join", "kit.tar.gz", "AZ1;rm", "stag").returncode == 2
    assert _run(env, "join", "kit.tar.gz", "AZ1", "$(id)").returncode == 2


def test_join_starts_a_detached_unit(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    assert _run(env, "join", "flip-trust-kit-AZ1-20261009.tar.gz", "AZ1", "stag").returncode == 0
    assert "systemd-run --unit=flip-join-AZ1" in log.read_text()


# ── prepare-omop: set up a test trust's OMOP database before the join (FLIP#2604) ────────────────


def test_prepare_omop_uses_the_admins_login_once_and_deletes_it(tmp_path):
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    (Path(env["FLIP_DIR"]) / "FLIP" / "trust").mkdir(parents=True)
    admin = {"omop-admin.env": "OMOP_POSTGRES_USER=flipadmin\n"}
    _stub_curl(env, tmp_path, _join_kit(tmp_path, "nvflare", admin))
    _stub(Path(env["PATH"].split(":")[0]), "make", f'echo "make $*" >> "{log}"')
    result = _run(env, "run-prepare-omop", "flip-trust-kit-AZ1.tar.gz", "AZ1", "stag")
    assert result.returncode == 0, result.stderr
    delivered = Path(env["FLIP_DIR"]) / "kits" / "flip-trust-kit-AZ1" / "omop-admin.env"
    assert f"prepare-omop KIT=AZ1 HUB=stag OMOP_ADMIN_ENV_FILE={delivered}" in log.read_text()
    assert not delivered.exists()
    assert "up-onprem-trust" not in log.read_text(), "the join starts the trust"
    assert not (Path(env["FLIP_DIR"]) / ".joined").exists(), "the self-test may still run"


def test_join_leaves_no_database_admin_login_on_the_node(tmp_path):
    env, _, result = _join(tmp_path, "nvflare", extra={"omop-admin.env": "OMOP_POSTGRES_USER=flipadmin\n"})
    assert result.returncode == 0, result.stderr
    assert not list(Path(env["FLIP_DIR"]).rglob("omop-admin.env"))


# ── upgrade: move the joined trust to a release, data kept ───────────────────────────────────


def _upgrade(
    tmp_path: Path,
    *args: str,
    resolved: str = "v0.19.0",
    plan_exit: int = 0,
    make_exit: int = 0,
    joined: str | None = "AZ1",
    omop: str = "OMOP_EXTERNAL_HOST=flip.postgres.database.azure.com",
):
    """Run flip-node on a node that joined as `joined`, with git, uv and make stubbed.

    uv answers `site_upgrade.py resolve` with `resolved` (exit 2 when empty) and `plan` with `plan_exit`.
    """
    env, log = _setup(tmp_path, disk_present=True, has_fs=True)
    flip_dir = Path(env["FLIP_DIR"])
    (flip_dir / "FLIP" / "trust").mkdir(parents=True)
    (flip_dir / "FLIP" / "trust" / ".env.AZ1.stag").write_text(f"TRUST_CODE=AZ1\n{omop}\n")
    shipped = flip_dir / "FLIP" / "trust" / "deploy" / "terraform" / "azure" / "vm" / "templates" / "flip-node.sh"
    shipped.parent.mkdir(parents=True)
    shipped.write_text("#!/bin/bash\necho target release\n")
    if joined is not None:
        (flip_dir / ".joined").write_text(f"{joined}\n")
    bin_dir = Path(env["PATH"].split(":")[0])
    _stub(
        bin_dir,
        "uv",
        f'''echo "uv $*" >> "{log}"
case " $* " in
  *" resolve "*) [ -n "{resolved}" ] || {{ echo "cannot ask the hub" >&2; exit 2; }}; echo "{resolved}" ;;
  *" plan "*) exit {plan_exit} ;;
esac''',
    )
    _stub(bin_dir, "make", f'echo "make $*" >> "{log}"; exit {make_exit}')
    return env, log, _run(env, *args)


def _calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_upgrade_starts_a_detached_unit(tmp_path):
    env, log, result = _upgrade(tmp_path, "upgrade", "AZ1", "stag", "v0.19.0")
    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "systemd-run --unit=flip-upgrade-AZ1" in calls
    assert f"{env['FLIP_NODE_BIN']} run-upgrade AZ1 stag v0.19.0" in calls, "the unit runs the installed flip-node"


@pytest.mark.parametrize(
    "args",
    [
        ("AZ1",),
        ("AZ1;id", "stag"),
        ("AZ1", "$(id)"),
        ("AZ1", "lza-stag"),
        ("AZ1", "stag", "main"),
        ("AZ1", "stag", "sha-1234567"),
        ("AZ1", "stag", "v0.19.0; id"),
        ("AZ1", "stag", "v0.19.0", "extra"),
        ("AZ1", "stag", "", "xnat-prepared"),
        ("AZ1", "stag", "v0.19.0", "xnat-prepared", "extra"),
    ],
)
@pytest.mark.parametrize("command", ["upgrade", "run-upgrade"])
def test_upgrade_rejects_unsafe_arguments(tmp_path, command, args):
    _, log, result = _upgrade(tmp_path, command, *args)
    assert result.returncode == 2
    assert "usage: flip-node upgrade KIT HUB [vX.Y.Z" in result.stderr
    assert not [c for c in _calls(log) if c.split()[0] in {"systemd-run", "git", "make"}], "nothing ran"


@pytest.mark.parametrize(
    ("joined", "args", "why"),
    [
        (None, ("AZ1", "stag"), "has not joined a hub"),
        ("AZ2", ("AZ1", "stag"), "joined as trust AZ2, not AZ1"),
        ("AZ1", ("AZ1", "prod"), "no kit file for HUB=prod"),
    ],
)
@pytest.mark.parametrize("command", ["upgrade", "run-upgrade"])
def test_upgrade_refuses_a_node_without_that_trust(tmp_path, command, joined, args, why):
    """There is nothing to upgrade, and up-onprem-trust's first install is never the fallback."""
    _, log, result = _upgrade(tmp_path, command, *args, joined=joined)
    assert result.returncode == 1
    assert why in result.stderr
    assert not [c for c in _calls(log) if c.split()[0] in {"systemd-run", "git", "uv", "make"}], "nothing ran"


@pytest.mark.parametrize("command", ["upgrade", "run-upgrade"])
def test_upgrade_refuses_a_kit_that_names_no_omop_database(tmp_path, command):
    """A node that joined before it needed one: the upgrade would otherwise leave it on a database container."""
    _, log, result = _upgrade(tmp_path, command, "AZ1", "stag", "v0.19.0", omop="")
    assert result.returncode == 1
    assert "sets no OMOP_EXTERNAL_HOST" in result.stderr
    assert not [c for c in _calls(log) if c.split()[0] in {"systemd-run", "git", "uv", "make"}], "nothing ran"


def test_upgrade_moves_the_checkout_to_the_tag_then_runs_the_data_safe_upgrade(tmp_path):
    env, log, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", "v0.19.0")
    assert result.returncode == 0, result.stderr
    repo = Path(env["FLIP_DIR"]) / "FLIP"
    kit_file = repo / "trust" / ".env.AZ1.stag"
    calls = _calls(log)
    steps = [
        f"git -C {repo} fetch --quiet --tags origin",
        f"uv run --no-config {repo}/trust/deploy/scripts/site_upgrade.py plan --kit-file {kit_file} --tag v0.19.0 "
        "--dry-run --allow-checkout-drift",
        f"git -C {repo} checkout --quiet --detach v0.19.0",
        f"make -C {repo} upgrade-onprem-trust KIT=AZ1 HUB=stag TAG=v0.19.0 YES=1",
    ]
    assert [c for c in calls if c in steps] == steps, "fetch, check from the old checkout, move, then upgrade"
    assert not [c for c in calls if " resolve " in c], "TAG= is taken as given"
    assert not [c for c in calls if "up-onprem-trust" in c.split()], "never the first-install verb"
    assert not [c for c in calls if c.startswith("ansible")], "the move is a checkout, not the play"
    assert Path(env["FLIP_NODE_BIN"]).read_text() == "#!/bin/bash\necho target release\n", (
        "flip-node comes from the release the checkout moved to"
    )


def test_upgrade_without_a_tag_moves_to_the_release_the_hub_runs(tmp_path):
    env, log, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", resolved="v0.20.0")
    assert result.returncode == 0, result.stderr
    repo = Path(env["FLIP_DIR"]) / "FLIP"
    calls = _calls(log)
    script = f"{repo}/trust/deploy/scripts/site_upgrade.py"
    resolve = f"uv run --no-config {script} resolve --kit-file {repo}/trust/.env.AZ1.stag"
    assert resolve in calls
    assert calls.index(f"git -C {repo} fetch --quiet --tags origin") < calls.index(resolve), (
        "a hub on the sha- build of a release is matched against freshly fetched tags"
    )
    assert f"git -C {repo} checkout --quiet --detach v0.20.0" in calls
    assert f"make -C {repo} upgrade-onprem-trust KIT=AZ1 HUB=stag TAG=v0.20.0 YES=1" in calls
    assert "The hub runs v0.20.0." in result.stdout


@pytest.mark.parametrize(
    ("resolved", "why"),
    [("", "no release to move to"), ("main", "not a vX.Y.Z release")],
)
def test_upgrade_stops_when_the_hubs_release_cannot_be_named(tmp_path, resolved, why):
    _, log, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", resolved=resolved)
    assert result.returncode == 1
    assert why in result.stderr
    assert "nothing changed" in result.stderr
    assert not [c for c in _calls(log) if " checkout " in c or c.startswith("make ")]


def test_a_target_the_upgrade_would_refuse_leaves_the_checkout_alone(tmp_path):
    """A downgrade or an unpublished release is refused before the checkout moves away from the running trust."""
    env, log, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", "v0.17.0", plan_exit=3)
    assert result.returncode == 1
    assert "v0.17.0 was refused" in result.stderr
    assert not [c for c in _calls(log) if " checkout " in c or c.startswith("make ")]
    assert not Path(env["FLIP_NODE_BIN"]).exists(), "flip-node stays the one for the running release"


def test_a_failed_upgrade_says_how_to_resume(tmp_path):
    env, _, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", "v0.19.0", make_exit=2)
    assert result.returncode == 1
    assert "The checkout stays at v0.19.0" in result.stderr
    assert "run the same make upgrade again" in result.stderr
    assert "add XNAT_PREPARED=1" in result.stderr, "the resume a layout move that stopped XNAT needs"
    assert not Path(env["FLIP_NODE_BIN"]).exists(), (
        "the retry runs the flip-node that has the verb, not the release's, which may predate it"
    )


def test_a_resume_after_xnat_was_prepared_skips_the_backup_and_the_move(tmp_path):
    """migrate-trust-layout stopped XNAT after backing it up: the retry passes XNAT_PREPARED=1, whose backup
    would refuse with XNAT down, and the checkout is already at the tag."""
    env, log, result = _upgrade(tmp_path, "run-upgrade", "AZ1", "stag", "v0.19.0", "xnat-prepared")
    assert result.returncode == 0, result.stderr
    repo = Path(env["FLIP_DIR"]) / "FLIP"
    calls = _calls(log)
    assert f"make -C {repo} upgrade-onprem-trust KIT=AZ1 HUB=stag TAG=v0.19.0 YES=1 XNAT_PREPARED=1" in calls
    assert not [c for c in calls if " checkout " in c or " fetch " in c or " plan " in c], calls
    assert Path(env["FLIP_NODE_BIN"]).read_text() == "#!/bin/bash\necho target release\n"


def test_a_resume_refuses_a_checkout_not_at_the_tag(tmp_path):
    env, log, _ = _upgrade(tmp_path, "upgrade", "AZ1", "stag")  # sets the node up
    bin_dir = Path(env["PATH"].split(":")[0])
    _stub(bin_dir, "git", f'echo "git $*" >> "{log}"; case "$*" in *"rev-parse HEAD") echo aaa ;; *) echo bbb ;; esac')
    log.write_text("")
    result = _run(env, "run-upgrade", "AZ1", "stag", "v0.19.0", "xnat-prepared")
    assert result.returncode == 1
    assert "the checkout is not at" in result.stderr
    assert not [c for c in _calls(log) if c.startswith("make ")], "nothing ran"
