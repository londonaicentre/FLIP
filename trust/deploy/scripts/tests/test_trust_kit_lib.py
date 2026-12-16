#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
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
"""Unit tests for trust/deploy/scripts/trust_kit_lib.py — the single kit-file writer.

trust_kit_lib.write_kit() merges a kit dict (as emitted by
flip_api.scripts.register_trust) into trust/.env.<...> in place, preserving
operator edits. It is the single implementation behind the dev distributor,
the prod distributor, and sync — so these tests pin the behaviours the old
distribute-trust-kits.sh and sync_trust_kit.py relied on.

trust_kit_lib.read_kit() is the one kit-file reader, and every Python reader of a kit (the scripts here, the
Helm chart's sync_k8s_kit.py and generate_values.py, the Snowflake kitfile.py) is run on one fixture here and
held to what docker compose reads from it.

Usage:
    uv run --no-config trust/deploy/scripts/tests/test_trust_kit_lib.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DEPLOY_DIR = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import onboard_onprem_trust  # noqa: E402
import site_upgrade  # noqa: E402
import trust_kit_lib as tkl  # noqa: E402

# Kit lines and what `docker compose config` reads from them (checked with Compose v5.1.1): one matching pair of
# quotes around a value goes, every other quote stays.
COMPOSE_KIT = (
    "# a comment\n"
    "\n"
    'D="mixed"\n'
    "S='single'\n"
    "DS='\"mixed\"'\n"
    "SD=\"'single'\"\n"
    'E=pw"\n'
    'AB=a"b"\n'
    "EQ=a=b==\n"
    "EMPTY=\n"
    'EMPTY_QUOTED=""\n'
    'PADDED=" kept "\n'
    "  SPACED =  spaced value  \n"
    "NAME=Guy's and St Thomas' Trust\n"
    "TWICE=old\n"
    "TWICE=new\n"
    "CRLF=value\r\n"
)
COMPOSE_READS = {
    "D": "mixed",
    "S": "single",
    "DS": '"mixed"',
    "SD": "'single'",
    "E": 'pw"',
    "AB": 'a"b"',
    "EQ": "a=b==",
    "EMPTY": "",
    "EMPTY_QUOTED": "",
    "PADDED": " kept ",
    "SPACED": "spaced value",
    "NAME": "Guy's and St Thomas' Trust",
    "TWICE": "new",
    "CRLF": "value",
}

PASS = 0
FAIL = 0


def _assert(condition: bool, label: str, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        print(f"  ✅ {label}")
        PASS += 1
    else:
        print(f"  ❌ {label}")
        if detail:
            for line in detail.splitlines():
                print(f"    {line}")
        FAIL += 1


def _full_kit(**overrides: object) -> dict:
    kit = {
        "trust_id": "11111111-1111-1111-1111-111111111111",
        "trust_name": "GSTT Hospital",
        "trust_api_key": "plain-api-key",  # pragma: allowlist secret
        "trust_internal_service_key": "plain-internal-key",  # pragma: allowlist secret
        "fl_kit_slot": "Trust_1",
        "fl_kit_slot_number": 1,
        "hub_shared": {"AES_KEY_BASE64": "v1==", "FL_BACKEND": "flower"},
    }
    kit.update(overrides)
    return kit


def test_new_kit_writes_creds_meta_and_hub_shared() -> None:
    print("▶ write_kit on absent target seeds from example + writes creds/meta/hub-shared")
    with tempfile.TemporaryDirectory() as td:
        trust = Path(td)
        example = trust / ".env.GSTT.development.example"
        example.write_text("# host-local\nOMOP_DB_PORT=5436\n")
        target = trust / ".env.GSTT.development"

        tkl.write_kit(target, _full_kit(), example=example)

        content = target.read_text()
        _assert("OMOP_DB_PORT=5436" in content, "host-local profile seeded from example")
        _assert("TRUST_API_KEY=plain-api-key" in content, "TRUST_API_KEY written")
        # pragma: allowlist nextline secret
        _assert("TRUST_INTERNAL_SERVICE_KEY=plain-internal-key" in content, "internal key written")
        _assert("EXPECTED_TRUST_ID=11111111-1111-1111-1111-111111111111" in content, "EXPECTED_TRUST_ID written")
        _assert("FL_KIT_SLOT=Trust_1" in content, "FL_KIT_SLOT written")
        _assert("FL_KIT_SLOT_NUMBER=1" in content, "FL_KIT_SLOT_NUMBER written")
        _assert(tkl.SENTINEL in content, "hub-shared sentinel present")
        _assert("AES_KEY_BASE64=v1==" in content, "hub-shared AES key written (trailing = preserved)")
        _assert("FL_BACKEND=flower" in content, "hub-shared FL_BACKEND written")
        _assert((target.stat().st_mode & 0o777) == 0o600, "kit file chmod 600")


def test_existing_world_readable_kit_is_tightened_before_creds_land() -> None:
    print("▶ write_kit tightens an existing 0644 kit file before writing credentials into it")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.GSTT.development"
        target.write_text("TRUST_API_KEY=old-key\n")
        target.chmod(0o644)

        seen_at_chmod: dict[str, object] = {}
        real_fchmod = os.fchmod

        def spy(fd: int, mode: int) -> None:
            # Path.write_text + chmod would already have written the new credentials by now; the
            # fd-based write must still show the OLD contents at the moment the mode is tightened.
            seen_at_chmod["mode"] = mode
            seen_at_chmod["content"] = target.read_text()
            real_fchmod(fd, mode)

        with mock.patch.object(os, "fchmod", spy):
            tkl.write_kit(target, _full_kit())

        # .get, not [...]: write_text-then-chmod never calls os.fchmod at all, and that must read as
        # a failed assertion rather than a KeyError.
        _assert(seen_at_chmod.get("mode") == 0o600, "fchmod called with 0600 before writing")
        _assert(
            "plain-api-key" not in str(seen_at_chmod.get("content", "plain-api-key")),
            "new credentials absent from disk until after the mode is tightened",
        )
        _assert("TRUST_API_KEY=plain-api-key" in target.read_text(), "credentials written after chmod")
        _assert((target.stat().st_mode & 0o777) == 0o600, "kit file ends at 0600")


def test_skip_path_preserves_existing_creds() -> None:
    print("▶ skip-path kit (no creds) preserves existing creds, refreshes hub-shared")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.GSTT.development"
        target.write_text(
            "TRUST_API_KEY=preserved-key\n"
            "TRUST_INTERNAL_SERVICE_KEY=preserved-internal\n"  # pragma: allowlist secret
            "FL_KIT_SLOT=Trust_1\n"
            "FL_KIT_SLOT_NUMBER=1\n"
        )
        skip_kit = {
            "trust_id": "11111111-1111-1111-1111-111111111111",
            "trust_name": "GSTT Hospital",
            "fl_kit_slot": "Trust_1",
            "fl_kit_slot_number": 1,
            "hub_shared": {"AES_KEY_BASE64": "rotated=="},
        }
        tkl.write_kit(target, skip_kit)

        content = target.read_text()
        _assert("TRUST_API_KEY=preserved-key" in content, "TRUST_API_KEY preserved on skip path")
        # pragma: allowlist nextline secret
        _assert("TRUST_INTERNAL_SERVICE_KEY=preserved-internal" in content, "internal key preserved on skip path")
        _assert("AES_KEY_BASE64=rotated==" in content, "hub-shared refreshed on skip path")


def test_idempotent_rotation_no_dupes() -> None:
    print("▶ second write rotates hub-shared in place — no dupes, one sentinel, creds untouched")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.GSTT.development"
        tkl.write_kit(target, _full_kit())
        tkl.write_kit(target, _full_kit(hub_shared={"AES_KEY_BASE64": "v2==", "FL_BACKEND": "nvflare"}))

        content = target.read_text()
        _assert(content.count("AES_KEY_BASE64=") == 1, "no duplicate AES_KEY_BASE64")
        _assert("AES_KEY_BASE64=v2==" in content, "AES key rotated to v2")
        _assert("FL_BACKEND=nvflare" in content, "FL_BACKEND rotated")
        _assert(content.count(tkl.SENTINEL) == 1, "exactly one sentinel")
        _assert(content.count("TRUST_API_KEY=") == 1, "no duplicate TRUST_API_KEY")


def test_absent_target_no_example_creates_file() -> None:
    print("▶ write_kit with absent target and no example creates the file with managed content")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.DEMO.prod"
        tkl.write_kit(target, _full_kit())
        _assert(target.exists(), "file created")
        _assert("TRUST_API_KEY=plain-api-key" in target.read_text(), "creds written into new file")
        # The seeding call passes [] when there is no example; writing a lone newline for that
        # would leave the finished kit starting with a blank line.
        _assert(not target.read_text().startswith("\n"), "no leading blank line when seeded empty")


def test_ec2_rerun_preserves_host_local_profile() -> None:
    print("▶ ec2 re-run: pre-seeded host-local + old creds; skip kit preserves both, refreshes hub-shared")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.DEMO.prod"
        target.write_text(
            "# Host-local profile\n"
            "LOKI_PORT=3201\n"
            "GRAFANA_PORT=3301\n"
            "TRUST_API_KEY=existing-prod-key\n"  # pragma: allowlist secret
            "FL_KIT_SLOT=Trust_2\n"
            "FL_KIT_SLOT_NUMBER=2\n"
            f"{tkl.SENTINEL}\n"
            "AES_KEY_BASE64=old==\n"
        )
        skip_kit = {
            "trust_id": "22222222-2222-2222-2222-222222222222",
            "trust_name": "DEMO",
            "fl_kit_slot": "Trust_2",
            "fl_kit_slot_number": 2,
            "hub_shared": {"AES_KEY_BASE64": "new=="},
        }
        tkl.write_kit(target, skip_kit)

        content = target.read_text()
        _assert("LOKI_PORT=3201" in content, "host-local LOKI_PORT preserved")
        _assert("GRAFANA_PORT=3301" in content, "host-local GRAFANA_PORT preserved")
        # pragma: allowlist nextline secret
        _assert("TRUST_API_KEY=existing-prod-key" in content, "existing prod creds preserved")
        _assert("AES_KEY_BASE64=new==" in content, "hub-shared rotated")
        _assert(content.count("AES_KEY_BASE64=") == 1, "no duplicate AES_KEY_BASE64 after re-run")


def test_dev_commented_hub_shared() -> None:
    print("▶ write_kit(hub_shared_commented=True) comments the whole hub-shared block (no live values)")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.GSTT.development"
        # Seed with a host-local line + a STALE live hub-shared line (the drift we're killing).
        target.write_text("OMOP_DB_PORT=5436\nAES_KEY_BASE64=STALE_LIVE_VALUE\n")

        tkl.write_kit(target, _full_kit(), hub_shared_commented=True)
        content = target.read_text()
        lines = content.splitlines()

        _assert(tkl.SENTINEL in content, "sentinel present")
        for key in tkl.HUB_SHARED_KEYS:
            _assert(f"# {key}=" in content, f"{key} written commented")
            live = [ln for ln in lines if not ln.lstrip().startswith("#") and ln.split("=", 1)[0] == key]
            _assert(not live, f"{key} has no live line", detail=f"found: {live}")
        _assert("AES_KEY_BASE64=STALE_LIVE_VALUE" not in content, "stale live hub-shared value commented away")
        _assert("OMOP_DB_PORT=5436" in content, "host-local preserved")
        _assert("TRUST_API_KEY=plain-api-key" in content, "credentials still written in dev")

        tkl.write_kit(target, _full_kit(), hub_shared_commented=True)
        content2 = target.read_text()
        _assert(content2.count(tkl.SENTINEL) == 1, "no duplicate sentinel on re-run")
        _assert(content2.count("# AES_KEY_BASE64=") == 1, "no duplicate commented key on re-run")


def test_a_kit_that_would_not_be_one_line_per_known_key_is_refused() -> None:
    print("▶ write_kit: refuses a hub-shared key it does not manage and a value make or compose would expand")
    refused = {
        "a hub-shared key outside the managed set": _full_kit(hub_shared={"TRUST_BIND_ADDRESS": "0.0.0.0"}),
        "a newline in a value": _full_kit(fl_kit_slot="Trust_1\nDOCKER_TAG=other"),
        "a make expansion in a value": _full_kit(hub_shared={"DOCKER_TAG": "$(shell id)"}),
        "a backquote in a value": _full_kit(hub_shared={"DOCKER_TAG": "`id`"}),
        "a value that is not text": _full_kit(hub_shared={"DOCKER_TAG": ["stag"]}),
    }
    for label, kit in refused.items():
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / ".env.GSTT.prod"
            target.write_text("OMOP_DB_PORT=5436\n")
            raised = False
            try:
                tkl.write_kit(target, kit)
            except ValueError:
                raised = True
            _assert(raised, f"{label} is refused")
            _assert(target.read_text() == "OMOP_DB_PORT=5436\n", f"{label}: the kit file is left as it was")


def test_an_interrupted_write_leaves_the_old_kit_whole() -> None:
    print("▶ write_secure: a failure before the rename leaves the old kit intact and no temp file")
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / ".env.GSTT.prod"
        target.write_text("TRUST_API_KEY=old-key\n")
        raised = False
        with mock.patch.object(os, "fsync", side_effect=OSError("disk full")):
            try:
                tkl.write_secure(target, ["TRUST_API_KEY=new-key"])
            except OSError:
                raised = True
        _assert(raised, "the write error reaches the caller")
        _assert(target.read_text() == "TRUST_API_KEY=old-key\n", "old kit unchanged")
        _assert(sorted(p.name for p in Path(td).iterdir()) == [".env.GSTT.prod"], "no temp file left behind")


def test_a_symlinked_kit_is_written_through() -> None:
    print("▶ write_secure: a kit moved behind a symlink is written through and the link is kept")
    with tempfile.TemporaryDirectory() as td:
        real = Path(td) / "etc" / ".env.GSTT.prod"
        real.parent.mkdir()
        real.write_text("TRUST_API_KEY=old-key\n")
        link = Path(td) / ".env.GSTT.prod"
        link.symlink_to(real)
        tkl.write_secure(link, ["TRUST_API_KEY=new-key"])
        _assert(link.is_symlink(), "the link is still a link")
        _assert(real.read_text() == "TRUST_API_KEY=new-key\n", "the linked file holds the new kit")
        _assert((real.stat().st_mode & 0o777) == 0o600, "the linked file is 0600")


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _kit_readers() -> dict[str, Callable[[Path], dict[str, str]]]:
    """Every Python reader of a kit file, each as the script that uses it calls it."""
    sync_k8s_kit = _load("sync_k8s_kit", DEPLOY_DIR / "helm" / "sync_k8s_kit.py")
    generate_values = _load("generate_values", DEPLOY_DIR / "helm" / "scripts" / "generate_values.py")
    kitfile = _load("kitfile", DEPLOY_DIR / "snowflake" / "kitfile.py")
    return {
        "trust_kit_lib.read_kit": tkl.read_kit,
        "site_upgrade.read_kit (plan, check_node)": site_upgrade.read_kit,
        "onboard_onprem_trust.read_kit_vars (checklist, install_kit)": onboard_onprem_trust.read_kit_vars,
        "helm sync_k8s_kit.read_env_vars": sync_k8s_kit.read_env_vars,
        "helm generate_values.parse_env_file": lambda path: generate_values.parse_env_file(str(path)),
        "snowflake kitfile.read_env_vars": kitfile.read_env_vars,
    }


def test_every_kit_reader_reads_a_line_as_compose_does() -> None:
    """The Helm Secret, values-secrets.yaml, the Snowflake SECRETs and the Compose containers get one value."""
    print("\n▶ every Python kit reader reads each line as compose does")
    with tempfile.TemporaryDirectory() as td:
        kit = Path(td) / ".env.SITE.prod"
        kit.write_bytes(COMPOSE_KIT.encode())
        for name, read in _kit_readers().items():
            got = read(kit)
            _assert(got == COMPOSE_READS, name, f"got      {got}\nexpected {COMPOSE_READS}")


def test_a_missing_kit_is_empty_except_to_the_upgrade_verb() -> None:
    """``site_upgrade.plan`` must not read a missing kit as one with no DOCKER_TAG; every other reader may."""
    print("\n▶ a missing kit reads as empty, except to site_upgrade.read_kit")
    with tempfile.TemporaryDirectory() as td:
        missing = Path(td) / ".env.SITE.prod"
        readers = _kit_readers()
        for name in ("trust_kit_lib.read_kit", "site_upgrade.read_kit (plan, check_node)"):
            try:
                readers.pop(name)(missing)
                raised = False
            except FileNotFoundError:
                raised = True
            _assert(raised, f"{name} raises")
        for name, read in readers.items():
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                got = read(missing)
            _assert(got == {}, f"{name} reads it as empty", str(got))
            if "generate_values" in name:
                _assert("WARNING: Env file not found" in stderr.getvalue(), f"{name} warns", stderr.getvalue())


def main() -> None:
    test_every_kit_reader_reads_a_line_as_compose_does()
    test_a_missing_kit_is_empty_except_to_the_upgrade_verb()
    test_new_kit_writes_creds_meta_and_hub_shared()
    test_a_kit_that_would_not_be_one_line_per_known_key_is_refused()
    test_an_interrupted_write_leaves_the_old_kit_whole()
    test_a_symlinked_kit_is_written_through()
    test_existing_world_readable_kit_is_tightened_before_creds_land()
    test_dev_commented_hub_shared()
    test_skip_path_preserves_existing_creds()
    test_idempotent_rotation_no_dupes()
    test_absent_target_no_example_creates_file()
    test_ec2_rerun_preserves_host_local_profile()
    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
