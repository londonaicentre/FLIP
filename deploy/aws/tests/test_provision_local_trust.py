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
"""``make provision-local-trust`` (scripts/provision-local-trust.sh, FLIP#2324), with uv, sudo and aws stubbed.

The temporary NOPASSWD sudoers entry is removed as soon as the playbook ends, whatever it returns, and
before the kit download; the AWS CLI alone runs without the caller's static keys; each backend's kit is
staged in a fresh private directory under TMPDIR.
"""

from pathlib import Path

from stub_make import StubRun, run_make_with_stubs

STUB_UV = '#!/bin/sh\necho "uv $*" >>"$CALLS"\ncase "$*" in *ansible-playbook*) exit "${PLAY_EXIT:-0}";; esac\n'
STUB_SUDO = '#!/bin/sh\ncat >/dev/null\necho "sudo $*" >>"$CALLS"\n'
# Stages the trust's two files where the sync was asked to put them.
STUB_AWS = """#!/bin/sh
echo "aws $* key=${AWS_ACCESS_KEY_ID:-}" >>"$CALLS"
for a in "$@"; do case "$a" in */net-1/) dest="$a" ;; esac; done
[ -n "$dest" ] || exit 0
mkdir -p "$dest/certificates" "$dest/keys"
echo ca >"$dest/certificates/ca.crt"
echo key >"$dest/keys/supernode_credentials_3"
"""


def _provision(tmp_path: Path, backend: str = "flower", **env: str) -> StubRun:
    kit = tmp_path / ".env.SCR.stag"
    kit.write_text("FL_KIT_SLOT=Trust_3\nFL_KIT_SLOT_NUMBER=3\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return run_make_with_stubs(
        tmp_path,
        "provision-local-trust",
        {"uv": STUB_UV, "sudo": STUB_SUDO, "aws": STUB_AWS},
        {"ANSIBLE_BECOME_PASS": "probe", "TMPDIR": str(scratch), "AWS_ACCESS_KEY_ID": "caller-key", **env},
        KIT="SCR",
        KIT_FILE=str(kit),
        FL_BACKEND=backend,
    )


def test_the_sudoers_entry_goes_before_the_kit_download(tmp_path: Path) -> None:
    run = _provision(tmp_path)
    assert run.returncode == 0, run.output
    removal = run.calls.index("sudo -n rm -f /etc/sudoers.d/flip-ansible-local")
    playbook = next(i for i, call in enumerate(run.calls) if "ansible-playbook" in call)
    download = next(i for i, call in enumerate(run.calls) if call.startswith("aws s3 sync "))
    assert run.calls[download].endswith(" key="), "the caller's static keys reached the AWS CLI"
    assert playbook < removal < download, run.calls
    assert "✅ Flower kit staged" in run.output, run.output


def test_only_this_trusts_flower_files_are_staged_privately(tmp_path: Path) -> None:
    """The kit prefix holds the SuperLink's TLS key and every slot's credential; /tmp is shared."""
    run = _provision(tmp_path)
    assert run.returncode == 0, run.output
    sync = next(call for call in run.calls if call.startswith("aws s3 sync "))
    assert sync.endswith("--exclude * --include certificates/ca.crt --include keys/supernode_credentials_3 key="), (
        f"the sync is not limited to the trust's own two files: {sync}"
    )
    dest = Path(sync.split()[4])
    assert dest.parent.parent == tmp_path / "scratch", f"not a fresh directory under TMPDIR: {dest}"
    assert (dest / "keys" / "supernode_credentials_3").stat().st_mode & 0o077 == 0, (
        "the credential is readable by others"
    )


def test_the_flare_kit_is_staged_in_a_fresh_private_directory(tmp_path: Path) -> None:
    run = _provision(tmp_path, backend="nvflare")
    assert run.returncode == 0, run.output
    sync = next(call for call in run.calls if call.startswith("aws s3 sync "))
    dest = Path(sync.split()[4])
    assert dest.parent == tmp_path / "scratch", sync
    assert dest.name.startswith("Trust_3_kit."), sync
    assert dest.stat().st_mode & 0o077 == 0, "the staged kit is readable by others"
    assert f"rsync -av --delete {dest}/startup/" in run.output, run.output


def test_a_failed_playbook_still_removes_the_entry_and_stops(tmp_path: Path) -> None:
    run = _provision(tmp_path, PLAY_EXIT="3")
    assert run.returncode != 0, run.output
    assert run.calls[-1] == "sudo -n rm -f /etc/sudoers.d/flip-ansible-local", run.calls
    assert not any(call.startswith("aws ") for call in run.calls), run.calls


def test_without_the_sudo_password_nothing_runs_as_root(tmp_path: Path) -> None:
    run = _provision(tmp_path, ANSIBLE_BECOME_PASS="")
    assert run.returncode != 0, run.output
    assert "ANSIBLE_BECOME_PASS is not set" in run.output, run.output
    assert not any(call.startswith("sudo ") for call in run.calls), run.calls
