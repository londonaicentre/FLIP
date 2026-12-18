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
"""Focused tests for the on-prem trust readiness checks.

Regression cover for the on-prem onboarding crash: a trust data dir
(OMOP_DATA_DIR / ORTHANC_STORAGE_DIR) owned by a container after a previous
`up` — the omop-db postgres image leaves PGDATA mode 0700 owned by its own
uid — made check_data_dir raise an uncaught PermissionError instead of
rendering a clean checklist row. The dir is in use, so it passes; only a
root-owned one (a mount source Docker created) warns.

A real 0700 dir can't be exercised under CI's root user (root bypasses mode
bits), so the unreadable case monkeypatches Path.iterdir to raise
PermissionError. check_data_dir is loaded straight from the script via
importlib (the script is stdlib-only with a guarded __main__, so importing
it has no side effects).

Usage:
    uv run trust/deploy/scripts/tests/test_onboard_onprem_trust.py
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "onboard_onprem_trust.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("onboard_onprem_trust", SCRIPT)
    assert spec, f"could not load {SCRIPT}"
    assert spec.loader, f"no loader for {SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    # Register before exec so the @dataclass type resolution can find the
    # module in sys.modules (it looks up cls.__module__ there).
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_module()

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


def _check(path: Path):
    """Run check_data_dir for an OMOP dir at an absolute path (kit present)."""
    return mod.check_data_dir(
        "OMOP data dir",
        "OMOP_DATA_DIR",
        {"OMOP_DATA_DIR": str(path)},
        True,
        SCRIPTS_DIR.parents[2],
    )


def test_1_unreadable_dir_passes_not_crashes() -> None:
    """Container-owned dir we can't list -> PASS (a running site's normal state), never raises/FAILs."""
    print("▶ unreadable (container-owned) data dir -> PASS, no crash; root-owned -> WARN")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "db_data"
        d.mkdir()
        denied = PermissionError(13, "Permission denied")
        with mock.patch.object(mod.Path, "iterdir", side_effect=denied):
            try:
                result = _check(d)
                raised = False
            except Exception as exc:
                result = None
                raised = True
                print(f"    raised: {type(exc).__name__}: {exc}")
        _assert(not raised, "does not raise on PermissionError (the regression)")
        _assert(result is not None and result.status == mod.Status.PASS, "status is PASS", str(result))
        real = d.stat()
        as_root = os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, 0, *real[5:]))
        with (
            mock.patch.object(mod.Path, "iterdir", side_effect=denied),
            mock.patch.object(mod.Path, "stat", return_value=as_root),
        ):
            rooted = _check(d)
        _assert(rooted.status == mod.Status.WARN and "root" in rooted.detail, "root-owned: WARN", str(rooted))

        def as_uid(uid: int):
            return os.stat_result((real.st_mode, real.st_ino, real.st_dev, real.st_nlink, uid, *real[5:]))

        def orthanc(owner: int, **kit: str):
            kit_vars = {"ORTHANC_STORAGE_DIR": str(d), **kit}
            with (
                mock.patch.object(mod.Path, "iterdir", side_effect=denied),
                mock.patch.object(mod.Path, "stat", return_value=as_uid(owner)),
            ):
                return mod.check_data_dir(
                    "Orthanc storage dir", "ORTHANC_STORAGE_DIR", kit_vars, True, SCRIPTS_DIR.parents[2], image_uid=999
                )

        # The owner must be the uid the container runs as: FLIP_UID, else the image's (FLIP#1731).
        _assert(orthanc(999).status == mod.Status.PASS, "Orthanc dir owned by the image uid: PASS")
        _assert(orthanc(4242, FLIP_UID="4242").status == mod.Status.PASS, "owned by FLIP_UID: PASS")
        stale = orthanc(999, FLIP_UID="4242")
        _assert(stale.status == mod.Status.WARN and "uid 4242" in stale.detail, "left at 999: WARN", str(stale))
        _assert(orthanc(1234).status == mod.Status.WARN, "any other owner: WARN")
        with (
            mock.patch.object(mod.Path, "iterdir", side_effect=denied),
            mock.patch.object(mod.Path, "is_dir", return_value=True),
            mock.patch.object(mod.Path, "stat", side_effect=PermissionError(13, "Permission denied")),
        ):
            unknown = _check(d)
        _assert(unknown.status == mod.Status.WARN, "owner unreadable: WARN, nothing is known", str(unknown))
        with (
            mock.patch.object(mod.Path, "iterdir", side_effect=denied),
            mock.patch.object(mod.Path, "stat", return_value=as_uid(70)),
        ):
            postgres = _check(d)
        _assert(postgres.status == mod.Status.PASS, "OMOP dir without FLIP_UID: Postgres's uid is not fixed, PASS")


def test_2_populated_dir_passes() -> None:
    """A readable, non-empty data dir -> PASS."""
    print("▶ populated, readable data dir -> PASS")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "db_data"
        d.mkdir()
        (d / "PG_VERSION").write_text("16\n")
        result = _check(d)
        _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)


def test_3_empty_dir_warns() -> None:
    """A readable but empty data dir -> WARN: up-trust seeds it (FLIP#1187), so it is not a blocker."""
    print("▶ empty data dir -> FAIL")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "db_data"
        d.mkdir()
        result = _check(d)
        _assert(result.status == mod.Status.WARN, "status is WARN", result.detail)
        _assert("empty" in result.detail, "detail mentions empty")
        _assert(any("up-trust" in h for h in result.hints), "hint names the seeding target")


def test_4_missing_dir_warns() -> None:
    """A non-existent data dir -> FAIL with the does-not-exist message."""
    print("▶ missing data dir -> FAIL")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "does_not_exist"
        result = _check(d)
        _assert(result.status == mod.Status.WARN, "status is WARN", result.detail)
        _assert("does not exist" in result.detail, "detail mentions missing")


def test_5_site_privacy_uses_runtime_validator() -> None:
    """The readiness check accepts a valid FLARE percentile policy."""
    print("▶ valid FLARE site privacy policy -> PASS")
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "nvflare", "FL_SITE_PRIVACY_POLICY": "percentile"},
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)


def test_6_site_privacy_rejects_non_finite_value() -> None:
    """The readiness check inherits fail-closed numeric validation from the renderer."""
    print("▶ non-finite site privacy parameter -> FAIL")
    result = mod.check_site_privacy_policy(
        {
            "FL_BACKEND": "nvflare",
            "FL_SITE_PRIVACY_POLICY": "percentile",
            "FL_SITE_PRIVACY_GAMMA": "inf",
        },
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)


def test_7_site_privacy_rejects_unsupported_backend() -> None:
    """A configured policy must not appear active when Flower will ignore it."""
    print("▶ site privacy policy on Flower -> FAIL")
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "flower", "FL_SITE_PRIVACY_POLICY": "percentile"},
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)
    _assert("nothing on flower enforces it" in result.detail, "detail explains that Flower ignores the policy")


def test_8_site_privacy_not_configured_reports_cleanly() -> None:
    """A kit with no FL_SITE_PRIVACY_* vars passes without claiming a stale render exists."""
    print("▶ no site privacy policy configured -> PASS, clean detail")
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "nvflare"},
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)
    _assert("no site privacy policy configured" in result.detail, "detail names the no-policy state", result.detail)
    _assert("remove" not in result.detail, "detail does not claim a stale render", result.detail)
    _assert("/dev/null" not in result.detail, "detail names no validation path", result.detail)


def test_9_site_privacy_rejects_misspelt_variable() -> None:
    """A typo'd FL_SITE_PRIVACY_* kit var must FAIL here rather than run a weaker filter than intended.

    This check is where the renderer's unknown-name guard actually bites: it forwards every
    FL_SITE_PRIVACY_-prefixed kit key to the renderer, whereas the compose and Helm delivery paths
    enumerate only the three known names and drop a typo before it ever reaches the container.
    """
    print("▶ misspelt site privacy variable -> FAIL")
    result = mod.check_site_privacy_policy(
        {
            "FL_BACKEND": "nvflare",
            "FL_SITE_PRIVACY_POLICY": "percentile",
            "FL_SITE_PRIVACY_PERCENTIL": "25",
        },
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)
    _assert("FL_SITE_PRIVACY_PERCENTIL " in result.detail, "detail names the misspelt variable", result.detail)


def _gpu_check(kit_vars: dict[str, str], host_gpus: int | None):
    """Run check_gpu_capacity with the host GPU probe stubbed (kit present)."""
    with mock.patch.object(mod, "detect_host_gpu_count", return_value=host_gpus) as probe:
        result = mod.check_gpu_capacity(kit_vars, True, "TEST")
    return result, probe


def test_10_gpu_unset_on_nvflare_warns_without_probing() -> None:
    """An unset NUM_AVAILABLE_GPUS is not CPU-only: the GPU overlay is skipped but fl-client defaults to 1.

    The Makefile and the entrypoint disagree on the default, so the container crash-loops whatever
    the host carries — the check must WARN outright rather than consult the host GPU count.
    """
    print("▶ NUM_AVAILABLE_GPUS unset (nvflare) -> WARN, host not probed")
    result, probe = _gpu_check({"FL_BACKEND": "nvflare"}, host_gpus=1)
    _assert(result.status == mod.Status.WARN, "status is WARN, not a false CPU-only PASS", result.detail)
    _assert(not probe.called, "host GPU count is irrelevant and was not consulted")
    _assert(
        "unset" in result.detail and "defaults to 1" in result.detail,
        "detail explains the mismatch",
        result.detail,
    )
    _assert(any("explicitly" in h for h in result.hints), "hint tells the operator to set it explicitly")


def test_11_gpu_unset_on_flower_is_cpu_only() -> None:
    """The Flower client never reads NUM_AVAILABLE_GPUS, so an unset value is a plain CPU-only PASS there."""
    print("▶ NUM_AVAILABLE_GPUS unset (flower) -> CPU-only PASS")
    result, probe = _gpu_check({"FL_BACKEND": "flower"}, host_gpus=0)
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)
    _assert("CPU-only" in result.detail, "detail says CPU-only", result.detail)
    _assert(not probe.called, "host GPU count not consulted")


def test_12_gpu_explicit_zero_is_cpu_only_pass() -> None:
    """An explicit 0 is CPU-only and must not probe the host."""
    print("▶ NUM_AVAILABLE_GPUS=0 -> CPU-only PASS without probing the host")
    result, probe = _gpu_check({"FL_BACKEND": "nvflare", "NUM_AVAILABLE_GPUS": "0"}, host_gpus=0)
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)
    _assert("CPU-only" in result.detail, "detail says CPU-only", result.detail)
    _assert(not probe.called, "host GPU count not consulted for an explicit 0")


def test_13_gpu_explicit_one_unchanged() -> None:
    """An explicit 1 behaves as before: WARN on a GPU-less host, PASS when the host exposes one."""
    print("▶ NUM_AVAILABLE_GPUS=1 -> WARN on 0 host GPUs, PASS on 1")
    warn, probe = _gpu_check({"FL_BACKEND": "nvflare", "NUM_AVAILABLE_GPUS": "1"}, host_gpus=0)
    _assert(warn.status == mod.Status.WARN, "0 host GPUs -> WARN", warn.detail)
    _assert(probe.called, "host GPU count was consulted for an explicit value")
    _assert("NUM_AVAILABLE_GPUS=1" in warn.detail, "detail names the explicit value", warn.detail)
    ok, _ = _gpu_check({"FL_BACKEND": "nvflare", "NUM_AVAILABLE_GPUS": "1"}, host_gpus=1)
    _assert(ok.status == mod.Status.PASS, "1 host GPU -> PASS", ok.detail)


HUB_KEY_B64 = "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE="  # 32 x 0x01  # pragma: allowlist secret
HUB_KEY_FP = "72cd6e8422c4"  # sha256(32 x 0x01)[:12] — the hub's and trust-api's formula
STALE_KEY_B64 = "AgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgI="  # 32 x 0x02  # pragma: allowlist secret


def _hub_shared_current(kit_vars: dict, health):
    """Run check_hub_shared_current with trust-api's /health answering ``health`` (a dict, or an exception)."""
    if isinstance(health, BaseException):
        patched = mock.patch.object(mod, "fetch_local_trust_health", side_effect=health)
    else:
        patched = mock.patch.object(mod, "fetch_local_trust_health", return_value=health)
    with patched:
        return mod.check_hub_shared_current(kit_vars, True)


def test_14_hub_shared_current_flags_a_stale_key() -> None:
    """trust-api says its key no longer matches the hub's -> FAIL naming the refreshed-kit fix (FLIP#1204)."""
    print("▶ hub-shared currency: stale AES key -> FAIL")
    kit = {"TRUST_API_PORT": "8020", "DOCKER_TAG": "v0.6.0", "AES_KEY_BASE64": STALE_KEY_B64}
    result = _hub_shared_current(
        kit, {"hub_version": "v0.6.0", "hub_key_match": False, "hub_key_fingerprint": HUB_KEY_FP}
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL")
    _assert(any("sync-trust-kit" in h for h in result.hints), "hint names the admin-side re-sync")


def test_15_hub_shared_current_passes_and_notes_the_release_gap() -> None:
    """Key matches: PASS. Kit pinned behind the hub: WARN naming upgrade-onprem-trust, never FAIL
    (the upgrade verb runs this checklist first, so a FAIL here would make it un-runnable)."""
    print("▶ hub-shared currency: key matches -> PASS; kit behind the hub -> WARN")
    kit = {"TRUST_API_PORT": "8020", "DOCKER_TAG": "v0.6.0", "AES_KEY_BASE64": HUB_KEY_B64}
    matched = {"hub_key_match": True, "hub_key_fingerprint": HUB_KEY_FP}
    ok = _hub_shared_current(kit, {"version": "v0.6.0", "hub_version": "v0.6.0", **matched})
    _assert(ok.status == mod.Status.PASS, "matching key + same release -> PASS")
    behind = _hub_shared_current(
        {**kit, "DOCKER_TAG": "v0.5.0"}, {"version": "v0.5.0", "hub_version": "v0.6.0", **matched}
    )
    _assert(behind.status == mod.Status.WARN, "kit behind the hub -> WARN (not blocking)")
    _assert(any("upgrade-onprem-trust" in h for h in behind.hints), "hint names the upgrade verb")


def test_16_hub_shared_current_warns_until_trust_api_can_answer() -> None:
    """First install (trust-api not running) or a pre-FLIP#1204 trust-api -> WARN, never FAIL or PENDING:
    the upgrade verb runs this checklist as its gate, and is exactly what gives the site a trust-api that
    can answer — a PENDING here would make an old site un-upgradeable."""
    print("▶ hub-shared currency: trust-api unreachable / pre-FLIP#1204 -> WARN")
    kit = {"TRUST_API_PORT": "8020", "DOCKER_TAG": "v0.6.0"}
    down = _hub_shared_current(kit, ConnectionRefusedError("refused"))
    _assert(down.status == mod.Status.WARN, "unreachable trust-api -> WARN")
    old = _hub_shared_current(kit, {"version": "0.5.0"})
    _assert(old.status == mod.Status.WARN, "trust-api without hub_key_match -> WARN")
    unknown = _hub_shared_current(kit, {"version": "v0.6.0", "hub_version": None, "hub_key_match": None})
    _assert(unknown.status == mod.Status.WARN, "hub_key_match None (no heartbeat reply yet) -> WARN")


def test_17_hub_shared_current_judges_the_kit_not_the_running_key() -> None:
    """After a refreshed Hub-shared block, trust-api still runs the old key until the upgrade recreates
    it; the gate must let that upgrade through (FLIP#1204) and FAIL only a kit that is still stale."""
    print("▶ hub-shared currency: judged by the kit's key against the hub's fingerprint")
    _assert(mod.kit_key_fingerprint({"AES_KEY_BASE64": HUB_KEY_B64}) == HUB_KEY_FP, "kit digest = hub formula")
    _assert(mod.kit_key_fingerprint({"AES_KEY_BASE64": "not base64!"}) is None, "undecodable key -> None")
    refreshed = {"TRUST_API_PORT": "8020", "DOCKER_TAG": "v0.6.0", "AES_KEY_BASE64": HUB_KEY_B64}
    pending = _hub_shared_current(
        refreshed, {"hub_version": "v0.6.0", "hub_key_match": False, "hub_key_fingerprint": HUB_KEY_FP}
    )
    _assert(pending.status == mod.Status.WARN, "refreshed kit, old running key -> WARN", pending.detail)
    _assert("recreates" in pending.detail, "says the upgrade recreates trust-api", pending.detail)
    stale = {**refreshed, "AES_KEY_BASE64": STALE_KEY_B64}
    still_stale = _hub_shared_current(
        stale, {"hub_version": "v0.6.0", "hub_key_match": False, "hub_key_fingerprint": HUB_KEY_FP}
    )
    _assert(still_stale.status == mod.Status.FAIL, "kit key differs from the hub's -> FAIL")
    broken_by_edit = _hub_shared_current(
        stale, {"hub_version": "v0.6.0", "hub_key_match": True, "hub_key_fingerprint": HUB_KEY_FP}
    )
    _assert(broken_by_edit.status == mod.Status.FAIL, "running key fine but the kit now differs -> FAIL")
    ok = _hub_shared_current(
        refreshed, {"hub_version": "v0.6.0", "hub_key_match": True, "hub_key_fingerprint": HUB_KEY_FP}
    )
    _assert(ok.status == mod.Status.PASS, "kit and running key both match -> PASS", ok.detail)
    damaged = _hub_shared_current(
        {**refreshed, "AES_KEY_BASE64": "not base64!"},
        {"hub_version": "v0.6.0", "hub_key_match": True, "hub_key_fingerprint": HUB_KEY_FP},
    )
    _assert(damaged.status == mod.Status.FAIL, "undecodable kit key -> FAIL", damaged.detail)
    _assert("not a valid base64" in damaged.detail, "says the key is damaged, not stale", damaged.detail)


def test_18_a_gate_never_suggests_a_command() -> None:
    """Standalone, READY names `up-onprem-trust`; as a verb's gate it would name the wrong command (the
    upgrade: up-onprem-trust resets XNAT) or the one already running (the first install)."""
    print("▶ READY footer: standalone names up-onprem-trust, a gate does not")
    all_pass = [mod.Check("x", mod.Status.PASS, "")]
    for argv, expect_first_install in ((["prog", "Trust_9"], True), (["prog", "Trust_9", "--gate"], False)):
        out = io.StringIO()
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(mod, "run_checks", return_value=all_pass),
        ):
            try:
                mod.main()
            except SystemExit as e:
                _assert(e.code == 0, f"{argv[1:]} READY exits 0")
        text = out.getvalue()
        named = "up-onprem-trust" in text.split("Status: READY", 1)[1]
        _assert(named == expect_first_install, f"{argv[1:]}: footer names up-onprem-trust = {expect_first_install}")


def test_67_out_writes_the_checklist_as_a_report_and_never_fails_on_it() -> None:
    """--out adds the report every trust check writes; a folder that cannot be written changes nothing else."""
    print("▶ --out: the checklist is also written as JSON + markdown")
    checks = [
        mod.Check("Kit file present", mod.Status.PASS, "trust/.env.Trust_9"),
        mod.Check("x", mod.Status.WARN, "w"),
        mod.Check("Hub API reachable", mod.Status.PASS, "answers"),
        mod.Check("Image registries reachable", mod.Status.WARN, "ghcr.io: timed out"),
        mod.Check("Trust-local passwords", mod.Status.SKIPPED, "not asked"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        blocked = Path(tmp) / "a-file"
        blocked.write_text("")
        for out, written in ((Path(tmp) / "reports", True), (blocked / "reports", False)):
            text = io.StringIO()
            with (
                mock.patch.object(sys, "argv", ["prog", "Trust_9", "--out", str(out)]),
                mock.patch.object(sys, "stdout", text),
                mock.patch.object(mod, "run_checks", return_value=checks),
            ):
                try:
                    mod.main()
                except SystemExit as e:
                    _assert(e.code == 0, f"READY exits 0 whether or not the report was written ({written})")
            if not written:
                _assert("Report not written" in text.getvalue(), "an unwritable folder is a note")
                continue
            report = json.loads(next(out.glob("checklist-Trust_9-*.json")).read_text())
            _assert(report["shape"] == "compose" and report["kit"] == "Trust_9", "the report names the kit")
            _assert(
                report["ok"] is True
                and [c["status"] for c in report["checks"]] == ["pass", "warn", "pass", "warn", "skipped"],
                "rows keep their status",
            )
            limits = report["not_covered"]
            _assert(limits[0] == mod.STARTS_NOTHING, "the report says first that nothing was started")
            _assert(
                sum("from this host" in line for line in limits) == 1
                and any("no image was pulled" in line for line in limits),
                "a limit two rows share is said once, beside each row's own",
                str(limits),
            )
            _assert(not any("passwords" in line for line in limits), "a row that did not run states no limit")
            md = (out / "latest-checklist-Trust_9.md").read_text()
            _assert("## Not covered" in md and mod.STARTS_NOTHING in md, "the markdown closes with the limits")
            _assert((out / "latest-checklist-Trust_9.md").is_file(), "latest-checklist-<kit>.md is written")


def test_67b_every_stated_limit_belongs_to_a_row_the_checklist_writes() -> None:
    """A renamed row would otherwise drop its limit from the report without a word."""
    print("▶ each limit is keyed by a row name the checklist uses")
    source = Path(mod.__file__).read_text()
    for name in mod.LIMITS:
        _assert(source.count(f'"{name}"') >= 2, f"{name!r} is a row's name as well as a limit's key")


def test_68_a_checklist_that_breaks_is_not_ready_and_exits_2() -> None:
    print("▶ a checklist that raises: could not run, NOT READY, exit 2")
    out = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["prog", "Trust_9"]),
        mock.patch.object(sys, "stdout", out),
        mock.patch.object(mod, "run_checks", side_effect=RuntimeError("docker info hung")),
    ):
        try:
            mod.main()
        except SystemExit as e:
            _assert(e.code == 2, "exits 2", str(e.code))
    said = out.getvalue()
    _assert("NOT READY" in said and "docker info hung" in said, "says why", said[-300:])
    _assert("1 could not run" in said and "The checklist itself broke" in said, "the summary counts it", said[-300:])
    _assert("Fix the" not in said, "and does not tell the operator to fix rows that did not fail")


def test_68b_a_row_that_raises_is_that_rows_error_and_the_rest_still_report() -> None:
    print("▶ one row raises: that row could not run, every other row still reports")

    def check_registries_reachable():
        raise RuntimeError("endpoints.toml broke")

    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.object(mod, "check_registries_reachable", check_registries_reachable):
            checks = mod.run_checks("Trust_9", Path(tmp))
    errors = [c for c in checks if c.status == mod.Status.ERROR]
    _assert(len(errors) == 1 and "endpoints.toml broke" in errors[0].detail, "one ERROR row, saying why", str(errors))
    _assert(errors[0].name == "registries reachable", "named after its check", errors[0].name)
    _assert(len(checks) > 20, "the other rows still ran", str(len(checks)))


def test_19_hub_on_its_release_sha_build_is_not_behind() -> None:
    """A CI-applied hub reports the sha build of its release commit; from that release's checkout the
    kit pinning the release is current, not "behind"."""
    print("▶ hub-shared currency: hub on sha-<release commit> vs a kit on that release -> PASS")
    kit = {"TRUST_API_PORT": "8020", "DOCKER_TAG": "v0.7.0", "AES_KEY_BASE64": HUB_KEY_B64}
    health = {"hub_version": "sha-23cf331", "hub_key_match": True, "hub_key_fingerprint": HUB_KEY_FP}
    with mock.patch.object(mod.site_upgrade, "release_for_sha", return_value="v0.7.0") as mapped:
        ok = _hub_shared_current(kit, health)
    _assert(ok.status == mod.Status.PASS, "sha of the kit's release -> PASS", ok.detail)
    _assert(mapped.call_args.args == ("sha-23cf331",), "asks the checkout about the hub's sha")
    with mock.patch.object(mod.site_upgrade, "release_for_sha", return_value=None):
        other = _hub_shared_current(kit, health)
    _assert(other.status == mod.Status.WARN, "an unrelated sha is still reported", other.detail)


EXAMPLE_DOCUMENT = SCRIPTS_DIR.parents[2] / "trust" / "governance.example.toml"


def _document(text: str) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
    handle.write(text)
    handle.close()
    return handle.name


def test_20_governance_document_valid_passes_with_its_digest() -> None:
    """The checklist that gates upgrade-onprem-trust validates the [disclosure]/[access] half."""
    print("▶ valid governance document -> PASS, names the digest")
    result = mod.check_governance_document(
        {"FL_BACKEND": "nvflare", "ACCESS_POLICY_FILE": str(EXAMPLE_DOCUMENT)}, True, "TEST", SCRIPTS_DIR.parents[2]
    )
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)
    _assert("sha256 " in result.detail, "detail carries the digest the service logs", result.detail)


def test_21_governance_document_below_the_floor_fails() -> None:
    print("▶ governance document lowering the kit floor -> FAIL")
    document = _document("[disclosure]\nmin_cohort_size = 5\n")
    result = mod.check_governance_document(
        {"ACCESS_POLICY_FILE": document, "COHORT_QUERY_THRESHOLD": "10"}, True, "TEST", SCRIPTS_DIR.parents[2]
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)
    _assert("below the configured COHORT_QUERY_THRESHOLD" in result.detail, "detail is the loader's", result.detail)


def test_22_governance_document_not_configured_passes() -> None:
    print("▶ no governance document -> PASS, platform defaults")
    result = mod.check_governance_document({"COHORT_QUERY_THRESHOLD": "12"}, True, "TEST", SCRIPTS_DIR.parents[2])
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)
    _assert("COHORT_QUERY_THRESHOLD=12" in result.detail, "detail names the floor in force", result.detail)


def test_23_site_privacy_reads_the_documents_section() -> None:
    """A document with gamma = 0 used to PASS "no site privacy policy configured" here, then crash-loop the client."""
    print("▶ fail-open gamma in the document -> FAIL")
    document = _document('[fl_privacy.nvflare]\npolicy = "percentile"\ngamma = 0\n')
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "nvflare", "ACCESS_POLICY_FILE": document}, True, "TEST", SCRIPTS_DIR.parents[2]
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)
    _assert("gamma" in result.detail, "detail names the parameter", result.detail)


def test_24_site_privacy_in_both_sources_fails() -> None:
    print("▶ filter in both the document and the kit -> FAIL")
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "nvflare", "ACCESS_POLICY_FILE": str(EXAMPLE_DOCUMENT), "FL_SITE_PRIVACY_POLICY": "percentile"},
        True,
        "TEST",
        SCRIPTS_DIR.parents[2],
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)
    _assert("configured twice" in result.detail, "detail says why", result.detail)


def test_25_documents_nvflare_section_on_flower_fails() -> None:
    print("▶ [fl_privacy.nvflare] on a Flower trust -> FAIL")
    result = mod.check_site_privacy_policy(
        {"FL_BACKEND": "flower", "ACCESS_POLICY_FILE": str(EXAMPLE_DOCUMENT)}, True, "TEST", SCRIPTS_DIR.parents[2]
    )
    _assert(result.status == mod.Status.FAIL, "status is FAIL", result.detail)


def test_26_a_relative_document_resolves_against_trust() -> None:
    """Compose resolves ACCESS_POLICY_FILE against trust/ (--project-directory trust); so does the checklist."""
    print("▶ relative ACCESS_POLICY_FILE -> resolved against trust/")
    result = mod.check_governance_document(
        {"ACCESS_POLICY_FILE": "./governance.example.toml"}, True, "TEST", SCRIPTS_DIR.parents[2]
    )
    _assert(result.status == mod.Status.PASS, "status is PASS", result.detail)


def test_27_selected_kit_controls_values_and_filename_hints() -> None:
    """Read the suffixed kit, even when an unsuffixed kit with different values exists."""
    print("▶ selected kit controls values and filename hints")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        trust = root / "trust"
        trust.mkdir()
        (trust / ".env.SITE").write_text("EXPECTED_TRUST_ID=wrong-file\n")
        selected = trust / ".env.SITE.prod"
        selected.write_text(
            "EXPECTED_TRUST_ID=selected-file\nNUM_AVAILABLE_GPUS=invalid\n"  # pragma: allowlist secret (synthetic kit)
        )
        passed = mod.Check("external probe", mod.Status.PASS, "mocked")
        with (
            mock.patch.object(mod, "check_swarm", return_value=passed),
            mock.patch.object(mod, "check_hub_shared_current", return_value=passed),
            mock.patch.object(mod, "check_registries_reachable", return_value=passed),
            mock.patch.object(mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "invalid")),
        ):
            checks = mod.run_checks("SITE", root, selected)
        present = next(check for check in checks if check.name == "Kit file present")
        _assert(present.status == mod.Status.PASS, "selected file is present")
        _assert(present.detail == "trust/.env.SITE.prod", "names the selected file", present.detail)
        identity = next(check for check in checks if check.name == "EXPECTED_TRUST_ID self-check")
        _assert(identity.detail == "set to selected-file", "reads the selected kit's values", identity.detail)
        hints = "\n".join(hint for check in checks for hint in check.hints)
        _assert("trust/.env.SITE.prod" in hints, "edit hints name the selected kit", hints)
        _assert("trust/.env.SITE " not in hints and "trust/.env.SITE," not in hints, "no legacy-path advice", hints)
        missing = mod.check_kit_file("SITE", selected.with_name("missing.prod"))
        _assert(missing.status == mod.Status.FAIL, "missing explicit file still fails readiness")


def test_28_missing_file_heading_and_advice_name_the_selected_path() -> None:
    """Missing suffixed kits give actionable diagnostics without silently checking a legacy kit."""
    print("▶ selected missing kit is named in the heading and advice")
    selected = SCRIPTS_DIR.parents[2] / "trust/.env.MISSING.prod"
    out = io.StringIO()
    exit_code = None
    with (
        mock.patch.object(sys, "argv", ["prog", "MISSING", "--kit-file", str(selected), "--gate"]),
        mock.patch.object(sys, "stdout", out),
        mock.patch.object(mod, "check_swarm", return_value=mod.Check("swarm", mod.Status.PASS, "mocked")),
    ):
        try:
            mod.main()
        except SystemExit as error:
            exit_code = error.code
    _assert(exit_code == 1, "missing selected kit exits 1")
    _assert(out.getvalue().count("trust/.env.MISSING.prod") >= 3, "heading and hints name selected path")
    _assert("Status: NOT READY" in out.getvalue(), "reports NOT READY")


def test_29_ready_command_preserves_and_quotes_the_selected_kit() -> None:
    """Copying the READY command must deploy the kit that was checked, including custom filenames."""
    print("▶ READY command preserves and shell-quotes the selected kit")
    selected_paths = (
        SCRIPTS_DIR.parents[2] / "trust/.env.SITE.stag",
        Path("/opt/operator kits/kit's file; echo unsafe"),
        Path('/opt/operator kits/$HOME `echo unsafe` "file"'),
    )
    for selected in selected_paths:
        for hub, sudo_user in ((None, None), ("prod", None), ("stag", None), ("prod", "operator")):
            env = {k: v for k, v in (("HUB", hub), ("SUDO_USER", sudo_user)) if v is not None}
            out = io.StringIO()
            exit_code = None
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(sys, "argv", ["prog", "SITE", "--kit-file", str(selected)]),
                mock.patch.object(sys, "stdout", out),
                mock.patch.object(mod, "run_checks", return_value=[mod.Check("x", mod.Status.PASS, "mocked")]),
            ):
                try:
                    mod.main()
                except SystemExit as error:
                    exit_code = error.code
            text = out.getvalue().replace(mod.BOLD, "").replace(mod.RESET, "")
            command = next(line.strip() for line in text.splitlines() if "make up-onprem-trust" in line)
            _assert(exit_code == 0, f"{selected.name}: READY exits 0")
            # Docker socket access is the requirement; sudo appears only when the checklist ran under it.
            expected = ["sudo", "-E"] if sudo_user else []
            expected += ["make", "up-onprem-trust", "KIT=SITE", f"KIT_FILE={selected}".replace("$", "$$")]
            if hub and hub != "prod":
                expected.append(f"HUB={hub}")
            _assert(
                shlex.split(command) == expected,
                f"{selected.name}: selected path remains one argument and HUB={hub} is preserved",
                command,
            )


def test_30_governance_action_preserves_and_quotes_the_selected_kit() -> None:
    """Detailed governance checks must read the same kit as the failed readiness check."""
    print("▶ failed governance advice preserves and shell-quotes the selected kit")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        selected = root / 'trust/kit\'s $HOME `echo unsafe` "file".prod'
        selected.parent.mkdir()
        selected.write_text("ACCESS_POLICY_FILE=./governance.toml\n")
        passed = mod.Check("external probe", mod.Status.PASS, "mocked")
        for hub in (None, "prod", "stag"):
            with (
                mock.patch.dict(os.environ, {} if hub is None else {"HUB": hub}, clear=True),
                mock.patch.object(mod, "check_swarm", return_value=passed),
                mock.patch.object(mod, "check_hub_shared_current", return_value=passed),
                mock.patch.object(mod, "check_registries_reachable", return_value=passed),
                mock.patch.object(
                    mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "❌ bad policy\n", "")
                ),
            ):
                checks = mod.run_checks("SITE", root, selected)
            result = next(check for check in checks if check.name == "Governance document")
            _assert(result.status == mod.Status.FAIL, "governance validation still fails")
            hint = next(hint for hint in result.hints if "check-governance" in hint)
            command = hint[1 : hint.rfind("`")]
            expected = [
                "make",
                "-C",
                "trust",
                "check-governance",
                "KIT=SITE",
                f"KIT_FILE={selected}".replace("$", "$$"),
            ]
            if hub:
                expected.append(f"HUB={hub}")
            _assert(
                shlex.split(command) == expected,
                "detailed-check advice keeps the selected path as one argument and preserves HUB",
                command,
            )


def test_31_unrotated_passwords_compare_against_the_kit_template() -> None:
    """Every kit is scaffolded from trust/.env.example, so that is the template its defaults come from."""
    print("\n[31] Trust-local passwords: compared against trust/.env.example")
    repo_root = SCRIPTS_DIR.parents[2]
    defaults = mod.read_kit_vars(repo_root / "trust" / ".env.example")
    rotated = {key: "rotated-secret" for key in mod.TRUST_LOCAL_PASSWORD_KEYS}  # pragma: allowlist secret
    unrotated = {"ORTHANC_PASSWORD": defaults["ORTHANC_PASSWORD"]}
    for kit_vars, root, hub, status in (
        (unrotated, repo_root, "", mod.Status.WARN),
        (unrotated, repo_root, "stag", mod.Status.FAIL),  # a deployed kit: refuse
        (unrotated, repo_root, "prod", mod.Status.FAIL),
        (rotated, repo_root, "prod", mod.Status.PASS),
        (rotated, Path(tempfile.mkdtemp()), "prod", mod.Status.WARN),  # no template: say so, never PASS
    ):
        kit_path = f"trust/.env.SITE.{hub or 'development'}"
        with mock.patch.dict(os.environ, {"HUB": hub}):
            check = mod.check_unrotated_passwords(kit_vars, True, root, "SITE", kit_path)
        _assert(check.status == status, f"{kit_path} -> {status.name}: {check.detail}", str(check))


def test_32_hub_reachable_reports_the_release_or_the_failure() -> None:
    """GET <hub>/health from this host: PASS names the release; FAIL names why, in firewall-request words."""
    print("\n[32] Hub API reachable: release on PASS, reason on FAIL, PENDING without the URL")
    kit = {"CENTRAL_HUB_API_URL": "https://hub.example/api"}
    with mock.patch.object(mod.site_upgrade, "fetch_hub_version", return_value="v0.14.0"):
        ok = mod.check_hub_reachable(kit, True)
    _assert(ok.status == mod.Status.PASS, "answers -> PASS", str(ok))
    _assert("v0.14.0" in ok.detail, "PASS names the hub's release", ok.detail)
    failures = (
        (urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided")), "DNS lookup failed"),
        (urllib.error.URLError(TimeoutError()), "timed out"),
        (urllib.error.URLError(ConnectionRefusedError()), "connection refused"),
        (urllib.error.HTTPError("https://hub.example/api/health", 503, "unavailable", {}, None), "HTTP 503"),
        (json.JSONDecodeError("Expecting value", "<html>", 0), "not with the health JSON"),  # UI page: URL lacks /api
    )
    for error, reason in failures:
        with mock.patch.object(mod.site_upgrade, "fetch_hub_version", side_effect=error):
            bad = mod.check_hub_reachable(kit, True)
        _assert(bad.status == mod.Status.FAIL, f"{reason}: FAIL", str(bad))
        _assert(reason in bad.detail, f"detail names the reason: {reason}", bad.detail)
        _assert("hub.example" in bad.detail, "detail names the host", bad.detail)
        _assert(any("Network requirements" in h for h in bad.hints), "hint points at the egress list")
    pending = mod.check_hub_reachable({}, True)
    _assert(pending.status == mod.Status.PENDING, "no CENTRAL_HUB_API_URL -> PENDING", str(pending))
    _assert(mod.check_hub_reachable(kit, False).status == mod.Status.PENDING, "no kit file -> PENDING")


def test_33_fl_endpoint_comes_from_what_the_client_dials() -> None:
    """FLARE: the kit slice's fed_client.json host when on disk, else the kit's NLB_SUBDOMAIN;
    Flower: the kit's NLB_SUBDOMAIN. The port is FL_EDGE_PORT_OVERRIDE, else FL_EDGE_PORT (fl-client-init
    writes it into FLARE's fed_client.json, FLIP#2051), else the slice's or FL_SERVER_PORT. Probed by a
    plain TCP connect."""
    print("\n[33] FL endpoint reachable: source per backend, TCP probe, TLS-inspection hint on FAIL")
    with tempfile.TemporaryDirectory() as tmp:
        kit_dir = Path(tmp)
        startup = kit_dir / "net-1" / "services" / "Trust_5" / "startup"
        startup.mkdir(parents=True)
        (startup / "fed_client.json").write_text(
            json.dumps({"servers": [{"service": {"target": "fl.hub.example:8002"}}]})
        )
        flare = {
            "FL_BACKEND": "nvflare",
            "FL_KIT_DIR": str(kit_dir),
            "FL_KIT_SLOT": "Trust_5",
            "NLB_SUBDOMAIN": "kit.hub.example",
            "FL_SERVER_PORT": "8002",
            "FL_EDGE_PORT": "8012",
        }
        from_slice = mod.fl_endpoint(flare)
        _assert(
            from_slice == ("fl.hub.example", 8012, "startup/fed_client.json"),
            "FLARE with the slice on disk dials fed_client.json's host on the kit's FL_EDGE_PORT",
            str(from_slice),
        )
        no_edge = {k: v for k, v in flare.items() if k != "FL_EDGE_PORT"}
        _assert(mod.fl_endpoint(no_edge)[1] == 8002, "FLARE without FL_EDGE_PORT keeps the slice's port")
        pinned = mod.fl_endpoint({**flare, "FL_EDGE_PORT_OVERRIDE": "8002"})
        _assert(pinned[1] == 8002, "the site's FL_EDGE_PORT_OVERRIDE beats the hub's port", str(pinned))
        _assert(
            mod.fl_endpoint({**flare, "FL_BACKEND": "flower", "FL_EDGE_PORT_OVERRIDE": "443"})[1] == 443,
            "Flower honours the override too",
        )
        no_slice = mod.fl_endpoint({**flare, "FL_KIT_SLOT": "Trust_6"})
        _assert(
            no_slice == ("kit.hub.example", 8012, "the kit's NLB_SUBDOMAIN"),
            "FLARE without the slice falls back to the kit",
            str(no_slice),
        )
        flower = {**flare, "FL_BACKEND": "flower"}
        _assert(
            mod.fl_endpoint(flower) == ("kit.hub.example", 8012, "the kit's NLB_SUBDOMAIN"), "Flower: kit, edge port"
        )
        del flower["FL_EDGE_PORT"]
        _assert(mod.fl_endpoint(flower)[1] == 8002, "Flower pre-FLIP#1365 kit: FL_SERVER_PORT")
        _assert(mod.fl_endpoint({"FL_BACKEND": "flower"}) is None, "no host yet -> None")

        with mock.patch.object(mod, "probe_tcp", return_value=None) as probe:
            ok = mod.check_fl_endpoint_reachable(flare, True)
        _assert(ok.status == mod.Status.PASS, "connects -> PASS", str(ok))
        _assert(probe.call_args.args == ("fl.hub.example", 8012), "probed the dialled host:port", str(probe.call_args))
        with (
            mock.patch.object(mod, "probe_tcp", return_value="timed out (blackholed or filtered)"),
            mock.patch.object(mod, "lookup_egress_ip", return_value="203.0.113.7"),
        ):
            bad = mod.check_fl_endpoint_reachable(flare, True)
        _assert(bad.status == mod.Status.FAIL, "cannot connect -> FAIL", str(bad))
        _assert("fl.hub.example:8012" in bad.detail, "FAIL names host:port", bad.detail)
        _assert(any("TLS-inspection" in h for h in bad.hints), "hint covers the TLS-inspection proxy case")
        _assert("leaves from: 203.0.113.7." in bad.hints[-1], "timeout hint names this host's egress address")
        pending = mod.check_fl_endpoint_reachable({"FL_BACKEND": "flower"}, True)
        _assert(pending.status == mod.Status.PENDING, "no endpoint yet -> PENDING", str(pending))


def test_34_registries_warn_and_name_the_mirror() -> None:
    """Both hosts of each registry on 443; unreachable ones WARN (an offline mirror is supported, FLIP#1721)."""
    print("\n[34] Image registries reachable: PASS, else WARN naming the hosts and the mirror")
    with mock.patch.object(mod, "probe_tcp", return_value=None):
        ok = mod.check_registries_reachable()
    _assert(ok.status == mod.Status.PASS, "all connect -> PASS", str(ok))

    def layers_blocked(host: str, port: int, timeout: float = 0) -> str | None:
        return "DNS lookup failed" if host == "pkg-containers.githubusercontent.com" else None

    with mock.patch.object(mod, "probe_tcp", side_effect=layers_blocked):
        warn = mod.check_registries_reachable()
    _assert(warn.status == mod.Status.WARN, "a blocked host -> WARN, never FAIL", str(warn))
    _assert(
        "pkg-containers.githubusercontent.com: DNS lookup failed" in warn.detail, "names host and reason", warn.detail
    )
    _assert(any("FLIP#1721" in h for h in warn.hints), "hint names the mirror alternative")


def test_35_the_checklist_carries_the_three_rows_and_gates_on_the_hub() -> None:
    """run_checks includes the rows; an unreachable hub is a FAIL, so --gate refuses to start."""
    print("\n[35] run_checks: the reachability rows are present; hub FAIL makes the checklist NOT READY")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "trust").mkdir()
        kit_file = root / "trust" / ".env.SITE.prod"
        kit_file.write_text("CENTRAL_HUB_API_URL=https://hub.example/api\n")
        passed = mod.Check("external probe", mod.Status.PASS, "mocked")
        with (
            mock.patch.object(mod, "check_swarm", return_value=passed),
            mock.patch.object(mod, "check_hub_shared_current", return_value=passed),
            mock.patch.object(mod, "probe_hub_health", return_value=(None, "timed out (blackholed or filtered)")),
            mock.patch.object(mod, "probe_tcp", return_value=None),
            mock.patch.object(mod.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")),
        ):
            checks = mod.run_checks("SITE", root, kit_file)
    labels = [check.name for check in checks]
    for label in ("Hub API reachable", "Clock matches hub", "FL endpoint reachable", "Image registries reachable"):
        _assert(label in labels, f"row present: {label}")
    _assert(
        labels.index("Clock matches hub") == labels.index("Hub API reachable") + 1,
        "Clock matches hub follows Hub API reachable",
    )
    hub = next(check for check in checks if check.name == "Hub API reachable")
    _assert(hub.status == mod.Status.FAIL, "unreachable hub is a FAIL (blocks --gate)", str(hub))
    registries = next(check for check in checks if check.name == "Image registries reachable")
    _assert(registries.status == mod.Status.PASS, "registries probed through probe_tcp", str(registries))


def _paths(**kit: str):
    return mod.check_data_dir_paths(kit, True, "trust/.env.SITE.prod")


def test_36_relative_data_dirs_warn() -> None:
    """The kit template's development paths resolve inside the checkout on a deployed trust (FLIP#1723)."""
    print("▶ relative data dir paths -> WARN naming them")
    with tempfile.TemporaryDirectory() as td:
        check = _paths(
            OMOP_DATA_DIR=f"{td}/omop",
            ORTHANC_STORAGE_DIR="./orthanc/orthanc-storage-trust1",
            BASE_IMAGES_DOWNLOAD_DIR="./data/trust",
            COHORT_SNAPSHOT_STORAGE_DIR=f"{td}/snapshots",
            XNAT_DATA_DIR=f"{td}/xnat",
        )
    _assert(check.status == mod.Status.WARN, "WARN", f"{check.status}: {check.detail}")
    _assert("ORTHANC_STORAGE_DIR, BASE_IMAGES_DOWNLOAD_DIR" in check.detail, "names both", check.detail)
    _assert("trust/.env.SITE.prod" in check.hints[0], "hint names the kit", check.hints[0])


def test_37_uncreatable_data_dir_fails() -> None:
    """A dir the bring-up's mkdir cannot create fails here, not halfway through `up` (FLIP#1723).

    Every dir counts, the membership store and XNAT's tree included: on an on-prem host they are
    plain mkdirs as this user too. An unset one is judged at its /opt/flip default for the kit's slot."""
    print("▶ data dir under an unwritable parent -> FAIL, store and XNAT included; unset -> the slot default")
    with tempfile.TemporaryDirectory() as td:
        locked = Path(td) / "locked"
        locked.mkdir()
        (locked / "pacs").mkdir()  # exists, under a parent this user cannot write: nothing is created there
        writable = lambda path, mode: Path(path) != locked  # noqa: E731 — root ignores mode bits, so fake it
        with mock.patch.object(mod.os, "access", side_effect=writable):
            existing = _paths(OMOP_DATA_DIR=f"{td}/omop", ORTHANC_STORAGE_DIR=f"{locked}/pacs")
            check = _paths(
                OMOP_DATA_DIR=f"{locked}/omop",
                ORTHANC_STORAGE_DIR=f"{td}/orthanc",
                BASE_IMAGES_DOWNLOAD_DIR=f"{td}/images",
                COHORT_SNAPSHOT_STORAGE_DIR=f"{locked}/snapshots",
                XNAT_DATA_DIR=f"{td}/xnat",
            )
            unset = _paths(OMOP_DATA_DIR=f"{td}/omop", ORTHANC_STORAGE_DIR=f"{td}/orthanc", FL_KIT_SLOT_NUMBER="3")
    _assert(check.status == mod.Status.FAIL, "FAIL", f"{check.status}: {check.detail}")
    _assert(f"OMOP_DATA_DIR ({locked} is not writable)" in check.detail, "names the var and parent", check.detail)
    _assert(f"COHORT_SNAPSHOT_STORAGE_DIR ({locked} is not writable)" in check.detail, "store counted", check.detail)
    # Nothing is written beside a data dir any more (FLIP#2111): an existing dir under a root-owned parent is fine.
    _assert(existing.status == mod.Status.PASS, "an existing dir's parent is not checked", str(existing))
    _assert(unset.status == mod.Status.PASS, "unset dirs judged at their /opt/flip defaults", str(unset))


def test_38_absolute_creatable_data_dirs_pass() -> None:
    print("▶ absolute, creatable data dirs -> PASS")
    with tempfile.TemporaryDirectory() as td:
        check = _paths(**{var: f"{td}/{var.lower()}" for var in mod.DATA_DIR_VARS})
    _assert(check.status == mod.Status.PASS, "PASS", f"{check.status}: {check.detail}")


def test_41_untraversable_parent_is_a_fail_not_a_crash() -> None:
    """Path.exists re-raises EACCES; a kit path under a 700 mount of another uid must not kill the checklist."""
    print("▶ data dir under a parent this user cannot traverse -> FAIL naming it")
    if os.getuid() == 0:
        print("  (skipped as root: every directory is traversable)")
        return
    with tempfile.TemporaryDirectory() as td:
        locked = Path(td) / "locked"
        locked.mkdir(mode=0o000)
        try:
            check = _paths(
                OMOP_DATA_DIR=f"{locked}/opt/flip/omop",
                ORTHANC_STORAGE_DIR=f"{td}/orthanc",
                BASE_IMAGES_DOWNLOAD_DIR=f"{td}/images",
                COHORT_SNAPSHOT_STORAGE_DIR=f"{td}/snapshots",
                XNAT_DATA_DIR=f"{td}/xnat",
            )
        finally:
            locked.chmod(0o755)
    _assert(check.status == mod.Status.FAIL, "FAIL", f"{check.status}: {check.detail}")
    _assert("OMOP_DATA_DIR" in check.detail and "not traversable" in check.detail, "names the var", check.detail)


def test_42_rows_judge_the_sudo_user_not_root() -> None:
    """Under `sudo -E` the operator's own ids come from SUDO_UID/SUDO_GID, as the next-step prefix already does."""
    print("▶ container uid and data-dir rows judge SUDO_UID under sudo")
    with mock.patch.dict(os.environ, {"SUDO_UID": "4242", "SUDO_GID": "4243", "SUDO_USER": "op"}):
        check = mod.check_container_uid({"FLIP_UID": "4242", "FLIP_GID": "4243"}, True, "trust/.env.SITE.prod")
        hint = mod.check_data_dir_paths({"FLIP_UID": "4242", "ORTHANC_STORAGE_DIR": "./p"}, True, "k").hints[0]
    _assert(check.status == mod.Status.PASS and "this user" in check.detail, "sudo user's ids PASS", str(check))
    _assert("mkdir -p" in hint, "data-dir hint says mkdir for the sudo user", hint)


def test_39_trust_health_probe_ignores_the_proxy() -> None:
    """Behind a TRE proxy with NO_PROXY unset, urllib would send 127.0.0.1 to the proxy (FLIP#1723)."""
    print("▶ local trust-api probe bypasses http_proxy")
    import http.server
    import threading

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — http.server's name
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "no_proxy": ""}):
            try:
                body = mod.fetch_local_trust_health(str(server.server_address[1]))
            except OSError as error:
                body = {"error": str(error)}
    finally:
        server.shutdown()
    _assert(body == {"status": "ok"}, "answers directly", str(body))


def test_40_container_uid_row() -> None:
    """FLIP_UID/FLIP_GID: unset keeps the image users, this user's ids PASS, another's WARN, FLIP_GID alone
    or a non-number FAIL, and FLIP_UID alone takes FLIP_GID=FLIP_UID as deploy/portable.mk does."""
    print("▶ container uid row")
    me = {"FLIP_UID": str(os.getuid()), "FLIP_GID": str(os.getgid())}
    cases = (
        ({}, mod.Status.PASS, "each image's own user"),
        (me, mod.Status.PASS, "this user"),
        ({"FLIP_UID": str(os.getuid() + 1), "FLIP_GID": str(os.getgid())}, mod.Status.WARN, "is not this user"),
        ({"FLIP_GID": str(os.getgid())}, mod.Status.FAIL, "FLIP_UID must be set"),
        ({"FLIP_UID": "alex", "FLIP_GID": "1"}, mod.Status.FAIL, "FLIP_UID must be set"),
    )
    for kit, status, words in cases:
        check = mod.check_container_uid(kit, True, "trust/.env.SITE.prod")
        _assert(check.status == status and words in check.detail, f"{status.name}: {check.detail}", str(check))
    uid_only = mod.check_container_uid({"FLIP_UID": "4242"}, True, "trust/.env.SITE.prod")
    _assert(uid_only.status == mod.Status.WARN and "4242:4242" in uid_only.detail, "gid follows uid", str(uid_only))
    pending = mod.check_container_uid({}, False, "trust/.env.SITE.prod")
    _assert(pending.status == mod.Status.PENDING, "PENDING without the kit")
    hint = mod.check_data_dir_paths({**me, "ORTHANC_STORAGE_DIR": "./pacs"}, True, "trust/.env.SITE.prod").hints[0]
    _assert("mkdir -p" in hint and "prepare-host-dirs" not in hint, "data-dir hint says mkdir when run as me", hint)


def test_43_fl_kit_contents_warn_when_the_client_uid_cannot_read_its_key() -> None:
    """The kit's private key is 600/660 to whoever extracted it; the client runs as FLIP_UID (FLIP#1731)."""
    print("▶ FL kit contents: a key the client's uid cannot read -> WARN naming the chown")
    me, other = str(os.getuid()), str(os.getuid() + 1)
    with tempfile.TemporaryDirectory() as td:
        slot = Path(td) / "net-1" / "services" / "Trust_1"
        for d in ("local", "startup", "transfer"):
            (slot / d).mkdir(parents=True)
        key = slot / "startup" / "client.key"
        key.write_text("secret")
        key.chmod(0o600)
        base = {"FL_KIT_DIR": td, "FL_BACKEND": "nvflare", "FL_KIT_SLOT": "Trust_1", "FL_KIT_SLOT_NUMBER": "1"}
        mine = mod.check_fl_kit_contents({**base, "FLIP_UID": me, "FLIP_GID": str(os.getgid())}, True)
        theirs = mod.check_fl_kit_contents({**base, "FLIP_UID": other, "FLIP_GID": other}, True)
        image = mod.check_fl_kit_contents(base, True)  # the image's uid 1000 is not this user either
        (Path(td) / "net-1" / "certificates").mkdir()
        cred = Path(td) / "net-1" / "keys" / "supernode_credentials_1"
        cred.parent.mkdir()
        cred.write_text("secret")
        cred.chmod(0o600)
        flower = mod.check_fl_kit_contents({**base, "FL_BACKEND": "flower", "FLIP_UID": other}, True)
    _assert(mine.status == mod.Status.PASS, "my key, my uid: PASS", str(mine))
    _assert(theirs.status == mod.Status.WARN, "other uid: WARN", str(theirs))
    _assert(f"runs as uid {other}" in theirs.detail, "names the client uid", theirs.detail)
    _assert(f"chown -R <that uid> {slot}" in theirs.hints[0], "hint names the slot dir", theirs.hints[0])
    expected = mod.Status.PASS if os.getuid() == 1000 else mod.Status.WARN
    _assert(image.status == expected, "the image's uid 1000 is judged the same way", str(image))
    _assert(flower.status == mod.Status.WARN and "supernode_credentials_1" in flower.detail, "flower too", str(flower))


def test_44_fl_kit_contents_survives_a_non_numeric_flip_uid() -> None:
    """The Container uid row reports a non-numeric FLIP_UID; the kit row, run first, must not raise on it."""
    print("▶ FL kit contents: FLIP_UID=alice -> no traceback, the Container uid row FAILs it")
    with tempfile.TemporaryDirectory() as td:
        slot = Path(td) / "net-1" / "services" / "Trust_1"
        for d in ("local", "startup", "transfer"):
            (slot / d).mkdir(parents=True)
        (slot / "startup" / "client.key").write_text("secret")
        kit = {"FL_KIT_DIR": td, "FL_BACKEND": "nvflare", "FL_KIT_SLOT": "Trust_1", "FLIP_UID": "alice"}
        try:
            row = mod.check_fl_kit_contents(kit, True)
        except ValueError as exc:
            _assert(False, "no traceback", repr(exc))
            return
    _assert(row.status == mod.Status.PASS, "the kit row judges the layout only", str(row))
    uid_row = mod.check_container_uid(kit, True, "trust/.env.SITE.prod")
    _assert(uid_row.status == mod.Status.FAIL, "the Container uid row FAILs it", str(uid_row))


def test_45_fl_kit_contents_warn_when_the_client_cannot_enter_the_mount_root() -> None:
    """startup/ is the bind-mount root, so the client must enter it; it never walks the dirs above it."""
    print("▶ FL kit contents: a world-readable key in a 0700 startup/ -> WARN naming the dir")
    with tempfile.TemporaryDirectory() as td:
        slot = Path(td) / "net-1" / "services" / "Trust_1"
        for d in ("local", "startup", "transfer"):
            (slot / d).mkdir(parents=True)
        key = slot / "startup" / "client.key"
        key.write_text("secret")
        key.chmod(0o644)
        (slot / "startup").chmod(0o755)
        base = {"FL_KIT_DIR": td, "FL_BACKEND": "nvflare", "FL_KIT_SLOT": "Trust_1", "FLIP_UID": str(os.getuid() + 1)}
        Path(td).chmod(0o700)  # above the mount root: never walked by the client
        open_root = mod.check_fl_kit_contents(base, True)
        (slot / "startup").chmod(0o700)
        closed_root = mod.check_fl_kit_contents(base, True)
        (slot / "startup").chmod(0o755)
    _assert(open_root.status == mod.Status.PASS, "0700 above the mount root: PASS", str(open_root))
    _assert(closed_root.status == mod.Status.WARN, "0700 mount root: WARN", str(closed_root))
    _assert(f"{slot / 'startup'} (mode 700) cannot be entered" in closed_root.detail, "names it", closed_root.detail)


def test_46_swarm_worker_fails_naming_the_manager() -> None:
    """XNAT's Container Service creates swarm services, which needs a manager, so an active worker is not a PASS."""
    print("▶ Docker swarm: active manager PASS, active worker FAIL naming the manager")

    def state(stdout: str) -> str:
        done = subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
        with mock.patch.object(mod.subprocess, "run", return_value=done):
            return mod.docker_swarm_state()

    _assert(state("active true\n") == "active", "manager: active")
    _assert(state("active false\n") == "worker", "worker: worker")
    _assert(state("inactive false\n") == "inactive", "inactive stays inactive")
    with mock.patch.object(mod, "docker_swarm_state", return_value="worker"):
        row = mod.check_swarm()
    _assert(row.status == mod.Status.FAIL and "needs a manager" in row.detail, "worker FAILs", str(row))
    _assert("docker node promote" in row.hints[0], "hint names the promotion", row.hints[0])


def test_47_empty_dir_with_sample_data_off_says_nothing_is_seeded() -> None:
    """TRUST_DATA_SEED=false: an empty store is still a WARN, but the hint no longer promises a seed (FLIP#1687)."""
    print("\n[47] empty data dir with TRUST_DATA_SEED=false -> WARN, no seed promised")
    with tempfile.TemporaryDirectory() as td:
        for value in ("false", '"false"', "false  # real trust"):
            kit_vars = {"OMOP_DATA_DIR": td, "TRUST_DATA_SEED": value}
            result = mod.check_data_dir("OMOP data dir", "OMOP_DATA_DIR", kit_vars, True, SCRIPTS_DIR.parent)
            _assert(result.status == mod.Status.WARN, f"{value!r}: status is WARN", result.detail)
            _assert(any("TRUST_DATA_SEED=false" in h for h in result.hints), "hint says the sample data is off")
            _assert(not any("seeds it" in h for h in result.hints), "and does not say up-trust seeds it", str(result))


def test_49_a_sample_data_value_up_trust_refuses_fails_the_checklist() -> None:
    """TRUST_DATA_SEED other than true/false/unset: up-trust refuses it, so the gate fails first (FLIP#1687)."""
    print("\n[49] TRUST_DATA_SEED=no -> Sample data FAIL, and no data-dir hint promises a seed")
    with tempfile.TemporaryDirectory() as td:
        for value, status in (("", mod.Status.PASS), ("true", mod.Status.PASS), ('"false"', mod.Status.PASS)):
            row = mod.check_sample_data({"TRUST_DATA_SEED": value} if value else {}, True, "trust/.env.SITE.prod")
            _assert(row.status == status, f"{value or 'unset'!r}: {status.name}", f"{row.status}: {row.detail}")
        for value in ("no", "False"):
            row = mod.check_sample_data({"TRUST_DATA_SEED": value}, True, "trust/.env.SITE.prod")
            _assert(row.status == mod.Status.FAIL and "TRUST_DATA_SEED" in row.detail, f"{value!r}: FAIL", str(row))
            kit_vars = {"OMOP_DATA_DIR": td, "TRUST_DATA_SEED": value}
            data_dir = mod.check_data_dir("OMOP data dir", "OMOP_DATA_DIR", kit_vars, True, SCRIPTS_DIR.parent)
            _assert(not any("seeds it" in h for h in data_dir.hints), f"{value!r}: no seed promised", str(data_dir))
        pending = mod.check_sample_data({}, False, "trust/.env.SITE.prod")
        _assert(pending.status == mod.Status.PENDING, "PENDING without the kit", str(pending))


def test_50_fl_endpoint_timeout_hints_at_the_hub_source_address_list() -> None:
    print("\n[50] FL endpoint: a timeout asks for the site's egress address; the lookup never fails the row")
    kit = {"FL_BACKEND": "flower", "NLB_SUBDOMAIN": "fl.hub.example", "FL_EDGE_PORT": "8002"}
    timed_out = mock.patch.object(mod, "probe_tcp", return_value="timed out (blackholed or filtered)")

    with timed_out, mock.patch.object(mod, "lookup_egress_ip", return_value=None):
        unknown = mod.check_fl_endpoint_reachable(kit, True)
    _assert(unknown.status == mod.Status.FAIL, "lookup failed -> still the same FAIL", str(unknown))
    _assert("your network team knows it" in unknown.hints[-1], "hint survives without the address", unknown.hints[-1])

    for failure in (None, "connection refused"):
        with (
            mock.patch.object(mod, "probe_tcp", return_value=failure),
            mock.patch.object(mod, "lookup_egress_ip") as lookup,
        ):
            row = mod.check_fl_endpoint_reachable(kit, True)
        _assert(not lookup.called, f"no lookup when the probe says {failure or 'connected'}")
        _assert(not any("leaves from" in h for h in row.hints), f"no address hint on {failure or 'PASS'}")

    def answer(body: bytes) -> mock.MagicMock:
        opened = mock.MagicMock()
        opened.__enter__.return_value.read.return_value = body
        return opened

    with mock.patch.object(mod.urllib.request, "urlopen", return_value=answer(b"203.0.113.7\n")) as urlopen:
        _assert(mod.lookup_egress_ip() == "203.0.113.7", "lookup returns the address")
    _assert(urlopen.call_args.kwargs["timeout"] == mod.PROBE_TIMEOUT_SECONDS, "lookup is bounded by the probe timeout")
    with mock.patch.object(mod.urllib.request, "urlopen", return_value=answer(b"<html>Blocked by proxy</html>")):
        _assert(mod.lookup_egress_ip() is None, "an intercepted answer is not printed as an address")
    for error in (urllib.error.URLError("blocked"), TimeoutError(), RuntimeError("anything")):
        with mock.patch.object(mod.urllib.request, "urlopen", side_effect=error):
            _assert(mod.lookup_egress_ip() is None, f"{type(error).__name__} -> None, not a crash")


def test_51_log_level_debug_warns_on_every_kit() -> None:
    """FLIP-SR-050: DEBUG no longer logs credentials, so it is a WARN wherever the kit is deployed."""
    print("\n[51] TRUST_LOG_LEVEL=DEBUG -> WARN, deployed or not")
    for hub in ("prod", "stag", ""):
        with mock.patch.dict(os.environ, {"HUB": hub}):
            result = mod.check_log_level({"TRUST_LOG_LEVEL": "DEBUG"}, True, "trust/.env.SITE")
        _assert(result.status == mod.Status.WARN, f"HUB={hub!r} at DEBUG is a WARN, not a blocker", result.detail)
        _assert("credentials" not in result.detail, "detail does not claim DEBUG logs credentials", result.detail)
        _assert(any("INFO" in h for h in result.hints), "hint names INFO", result.detail)
        _assert(any("v0.16.0" in h for h in result.hints), "hint names the images that did log them")
        _assert(any("rotate" in h for h in result.hints), "hint says to rotate the keys")


def test_65_a_deployed_kit_is_judged_by_hub_not_by_its_file_name() -> None:
    """A prod kit under a pre-#1479 name, a bare name or a KIT_FILE= path is still a deployed kit (FLIP#2047)."""
    print("\n[65] deployed kit: HUB decides, whatever the file is called")
    repo_root = SCRIPTS_DIR.parents[2]
    emptied = {key: "" for key in mod.TRUST_LOCAL_PASSWORD_KEYS}

    def judged(name: str):
        return mod.check_unrotated_passwords(emptied, True, repo_root, "GSTT", name)

    for name in ("trust/.env.GSTT.development", "trust/.env.GSTT", "/srv/kits/gstt.env"):
        for hub in ("prod", "stag"):
            with mock.patch.dict(os.environ, {"HUB": hub}):
                _assert(judged(name).status == mod.Status.FAIL, f"HUB={hub} {name}: FAIL")
        # What `make -C trust onboard-onprem-trust` passes in development.
        with mock.patch.dict(os.environ, {"HUB": ""}):
            _assert(judged(name).status == mod.Status.WARN, f"HUB= {name}: WARN")
    without_hub = {k: v for k, v in os.environ.items() if k != "HUB"}
    with mock.patch.dict(os.environ, without_hub, clear=True):  # run by hand: prod, as make defaults
        check = judged("trust/.env.GSTT.development")
    _assert(check.status == mod.Status.FAIL, "no HUB: deployed", check.detail)
    _assert(any("HUB=prod" in h and "run with HUB=" in h for h in check.hints), "says how it was judged", str(check))


def test_68_host_os_row_names_the_release_and_warns_on_22_04() -> None:
    """24.04 or newer passes; 22.04 warns with its end date; older, another OS or none warns (FLIP#2201)."""
    print("\n[68] Host OS row")

    def host(release: dict[str, str] | None):
        side_effect = OSError("no os-release") if release is None else None
        with mock.patch.object(mod.platform, "freedesktop_os_release", return_value=release, side_effect=side_effect):
            return mod.check_host_os()

    for version in ("24.04", "26.04"):
        check = host({"ID": "ubuntu", "VERSION_ID": version, "PRETTY_NAME": f"Ubuntu {version} LTS"})
        _assert(check.status == mod.Status.PASS, f"Ubuntu {version} passes", str(check))
    check = host({"ID": "ubuntu", "VERSION_ID": "22.04", "PRETTY_NAME": "Ubuntu 22.04.5 LTS"})
    _assert(check.status == mod.Status.WARN, "22.04 warns", str(check))
    _assert(
        "May 2027" in check.detail and "24.04" in check.hints[0], "22.04 gives its end date and the move", str(check)
    )
    check = host({"ID": "ubuntu", "VERSION_ID": "20.04", "PRETTY_NAME": "Ubuntu 20.04.6 LTS"})
    _assert(check.status == mod.Status.WARN and "older" in check.detail, "20.04 warns as unsupported", str(check))
    check = host({"ID": "rhel", "VERSION_ID": "9.4", "PRETTY_NAME": "Red Hat Enterprise Linux 9.4"})
    _assert(check.status == mod.Status.WARN and "Red Hat" in check.detail, "another OS warns, named", str(check))
    _assert(host(None).status == mod.Status.WARN, "no /etc/os-release warns, not a traceback")


def test_69_a_swarm_listening_beyond_loopback_warns() -> None:
    """The swarm is only this host's Container Service's, so a listener on 2377 or 7946 off loopback warns (#2506).

    The /proc lines are a Docker 29 daemon's, after each form of `docker swarm init`.
    """
    print("\n[69] Docker swarm row: listeners beyond loopback")
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    tail = " 00000000:00000000 00:00000000 00000000     0        0 731618138 2 ffff8f0b12338980 100 0 0 10 0\n"
    any4, any6 = "00000000:0000", "0" * 32 + ":0000"

    def listeners(tcp: list[str], tcp6: list[str]) -> list[str]:
        with tempfile.TemporaryDirectory() as td:
            for name, rows, remote in (("tcp", tcp, any4), ("tcp6", tcp6, any6)):
                body = "".join(f"   {i}: {row.replace('REMOTE', remote)}{tail}" for i, row in enumerate(rows))
                (Path(td) / name).write_text(head + body)
            return mod.swarm_listeners_off_loopback(Path(td))

    v6_any, v6_loopback, v6_mapped_loopback = "0" * 32, "0" * 24 + "01000000", "0" * 16 + "FFFF0000" + "0100007F"
    loopback = listeners(
        ["0100007F:1F0A REMOTE 0A", "0100007F:0949 REMOTE 0A", "0100007F:0949 0100007F:A1B2 01"],
        [f"{v6_any}:0947 REMOTE 0A", f"{v6_loopback}:0949 REMOTE 0A", f"{v6_mapped_loopback}:1F0A REMOTE 0A"],
    )
    _assert(loopback == [], "--listen-addr 127.0.0.1:2377: none (dockerd's 2375 is not a swarm port)", str(loopback))
    advertise_only = listeners([], [f"{v6_any}:1F0A REMOTE 0A", f"{v6_any}:0949 REMOTE 0A"])
    _assert(advertise_only == ["[::]:2377", "[::]:7946"], "--advertise-addr 127.0.0.1 alone: both", str(advertise_only))
    plain = listeners(["0200A8C0:0949 REMOTE 0A", "0200A8C0:0949 0300A8C0:C350 01"], [])
    _assert(plain == ["192.168.0.2:2377"], "a host address, listeners only", str(plain))
    _assert(mod.swarm_listeners_off_loopback(Path("/nonexistent/proc/net")) == [], "no /proc (not Linux): nothing")

    with (
        mock.patch.object(mod, "docker_swarm_state", return_value="active"),
        mock.patch.object(mod, "swarm_listeners_off_loopback", return_value=["[::]:2377", "[::]:7946"]),
    ):
        row = mod.check_swarm()
    _assert(row.status == mod.Status.WARN and "[::]:2377, [::]:7946" in row.detail, "exposed: WARN, named", str(row))
    _assert(f"docker swarm leave --force && {mod.SWARM_INIT}" in row.hints[0], "hint re-creates it", row.hints[0])
    _assert("--listen-addr 127.0.0.1:2377" in mod.SWARM_INIT, "the loopback form")
    with (
        mock.patch.object(mod, "docker_swarm_state", return_value="active"),
        mock.patch.object(mod, "swarm_listeners_off_loopback", return_value=[]),
    ):
        _assert(mod.check_swarm().status == mod.Status.PASS, "on loopback: PASS")
    with mock.patch.object(mod, "docker_swarm_state", return_value="inactive"):
        row = mod.check_swarm()
    _assert(row.status == mod.Status.FAIL and mod.SWARM_INIT in row.hints[0], "inactive: the loopback init", str(row))


def test_67_dicom_sender_whitelist_row() -> None:
    """Real PACS: unset or not address-bound is a WARN, AE@IP or an address passes; mocked PACS: set is a WARN."""
    print("\n[67] DICOM sender whitelist row")
    kit = "trust/.env.SITE.prod"
    check = mod.check_dicom_senders
    _assert(check({}, False, kit).status == mod.Status.PENDING, "no kit: pending")
    for pacs in ({}, {"PACS_HOST": "orthanc"}):
        _assert(check(pacs, True, kit).status == mod.Status.PASS, f"mocked PACS {pacs or '(unset)'}: PASS")
    mock_set = check({"PACS_STORE_SENDERS": "PACSSTORE@10.0.0.10"}, True, kit)
    _assert(mock_set.status == mod.Status.WARN, "mocked PACS with a list: WARN", mock_set.detail)
    _assert(any("upgrade-xnat" in h for h in mock_set.hints), "hint names the redeploy verb", str(mock_set))
    _assert(check({"PACS_HOST": " "}, True, kit).status == mod.Status.FAIL, "empty PACS_HOST: FAIL")
    real = {"PACS_HOST": "pacs.trust.nhs.uk"}
    unset = check(real, True, kit)
    _assert(unset.status == mod.Status.WARN, "real PACS, unset: WARN, never FAIL", unset.detail)
    _assert(any("PACS_STORE_SENDERS=<AE>@<IP>" in h for h in unset.hints), "hint names the AE@IP form", str(unset))
    _assert(any("upgrade-xnat" in h for h in unset.hints), "hint applies it with upgrade-xnat", str(unset))
    _assert(not any("xnat-configure" in h for h in unset.hints), "not with xnat-configure alone", str(unset))
    for senders, bad in (
        ("PACSSTORE@10.0.0.10, PACSSTORE", "PACSSTORE:"),
        ("PACSSTORE@", "PACSSTORE@:"),
        ("PACSSTORE@pacs.trust.nhs.uk", "PACSSTORE@pacs.trust.nhs.uk:"),
        ("PACSSTORE@0.0.0.0/0", "PACSSTORE@0.0.0.0/0:"),
        ("::/0", "::/0:"),
    ):
        weak = check({**real, "PACS_STORE_SENDERS": senders}, True, kit)
        _assert(weak.status == mod.Status.WARN, f"{senders!r}: WARN", weak.detail)
        _assert(bad in weak.detail, f"{senders!r}: the WARN names the entry", weak.detail)
    for senders in ("PACSSTORE@10.0.0.10", "10.0.0.10", "10.0.0.0/24, PACSSTORE@10.0.0.0/28"):
        ok = check({**real, "PACS_STORE_SENDERS": senders}, True, kit)
        _assert(ok.status == mod.Status.PASS, f"{senders!r}: PASS", ok.detail)


def test_66_an_unset_data_dir_fails_naming_the_shared_fallback() -> None:
    """The deployed fallback is real but one directory for every trust on the host, so the line stays required
    and the row names the path, which must be the prod compose's (FLIP#2047)."""
    print("\n[66] unset OMOP / Orthanc dir -> FAIL naming the compose fallback")
    compose = (SCRIPTS_DIR.parent / "compose" / "compose_trust.prod.yml").read_text()
    for var, label in (("OMOP_DATA_DIR", "OMOP data dir"), ("ORTHANC_STORAGE_DIR", "Orthanc storage dir")):
        fallback = mod.PRE_ROOT_DEFAULTS[var]
        _assert(f"${{{var}:-{fallback}}}:" in compose, f"{var}: the fallback named is the prod compose's", fallback)
        check = mod.check_data_dir(label, var, {}, True, SCRIPTS_DIR.parents[2])
        _assert(check.status == mod.Status.FAIL, f"{var} unset is still a FAIL", check.detail)
        hints = "\n".join(check.hints)
        shared = f"On a deployed trust, unset mounts {fallback}, shared by every trust"
        _assert(shared in hints, "names the deployed fallback and that it is shared", hints)
        _assert(f"{var}={fallback}" in hints, "tells a running site the line that keeps its data", hints)
        _assert("trust/.env.example" in hints, "points at the template's line", hints)


def test_70_a_trust_whose_omop_is_elsewhere_has_no_omop_store() -> None:
    """Its kit needs no OMOP_DATA_DIR, and a line left from its own omop-db is not judged (FLIP#2604)."""
    print("\n[70] OMOP in an external PostgreSQL or Snowflake -> OMOP data dir skipped, Orthanc's still required")
    for kit in ({"OMOP_EXTERNAL_HOST": "omop.example"}, {"OMOP_BACKEND": "snowflake"}):
        omop = mod.check_data_dir("OMOP data dir", "OMOP_DATA_DIR", kit, True, SCRIPTS_DIR.parents[2])
        _assert(omop.status == mod.Status.SKIPPED, f"{kit}: skipped", omop.detail)
        _assert(next(iter(kit)) in omop.detail, "the reason names the kit line", omop.detail)
        orthanc = mod.check_data_dir("Orthanc storage dir", "ORTHANC_STORAGE_DIR", kit, True, SCRIPTS_DIR.parents[2])
        _assert(orthanc.status == mod.Status.FAIL, f"{kit}: Orthanc's is still required", orthanc.detail)
        with tempfile.TemporaryDirectory() as td:
            others = {var: f"{td}/{var.lower()}" for var in mod.DATA_DIR_VARS if var != "OMOP_DATA_DIR"}
            paths = mod.check_data_dir_paths({**kit, **others, "OMOP_DATA_DIR": "./omop"}, True, "trust/.env.SITE.prod")
        _assert(paths.status == mod.Status.PASS, f"{kit}: a leftover OMOP_DATA_DIR is not judged", paths.detail)


def test_53_log_level_info_passes_and_unset_warns() -> None:
    """INFO (any non-DEBUG level) passes; an unset level is a WARN naming the variable."""
    print("\n[53] TRUST_LOG_LEVEL=INFO -> PASS; unset -> WARN")
    ok = mod.check_log_level({"TRUST_LOG_LEVEL": "info"}, True, "trust/.env.SITE.prod")
    _assert(ok.status == mod.Status.PASS, "INFO passes (case-insensitive)", ok.detail)
    unset = mod.check_log_level({}, True, "trust/.env.SITE.prod")
    _assert(unset.status == mod.Status.WARN, "unset level is a WARN", unset.detail)


def test_60_log_level_passes_only_the_named_quiet_levels() -> None:
    """Only the four named levels pass; anything else is a WARN that says what the APIs do with it."""
    print("\n[60] TRUST_LOG_LEVEL: only INFO / WARNING / ERROR / CRITICAL pass")
    for level in ("INFO", "warning", "ERROR", "CRITICAL"):
        result = mod.check_log_level({"TRUST_LOG_LEVEL": level}, True, "trust/.env.SITE.prod")
        _assert(result.status == mod.Status.PASS, f"{level} passes", result.detail)
    for level in ("NOTSET", "0", "5", "TRACE"):
        with mock.patch.dict(os.environ, {"HUB": "prod"}):
            result = mod.check_log_level({"TRUST_LOG_LEVEL": level}, True, "trust/.env.SITE.prod")
        _assert(result.status == mod.Status.WARN, f"{level} is a WARN", result.detail)
        _assert("log at INFO" in result.detail, f"{level}: says the APIs log at INFO", result.detail)


def test_61_an_empty_trust_local_password_is_not_a_rotated_one() -> None:
    """A password set to nothing was not rotated; a key the kit does not carry at all is left to the other checks."""
    print("\n[61] Trust-local passwords: an empty value is unrotated")
    repo_root = SCRIPTS_DIR.parents[2]
    rotated = {key: "rotated-secret" for key in mod.TRUST_LOCAL_PASSWORD_KEYS}  # pragma: allowlist secret
    emptied = {**rotated, "GRAFANA_ADMIN_PASSWORD": ""}
    check = mod.check_unrotated_passwords(emptied, True, repo_root, "SITE", "trust/.env.SITE.prod")
    _assert(check.status == mod.Status.FAIL, "an empty password fails a deployed kit", str(check))
    _assert(any("GRAFANA_ADMIN_PASSWORD" in hint for hint in check.hints), "the hint names the empty key", str(check))
    absent = {key: value for key, value in rotated.items() if key != "GRAFANA_ADMIN_PASSWORD"}
    check = mod.check_unrotated_passwords(absent, True, repo_root, "SITE", "trust/.env.SITE.prod")
    _assert(check.status == mod.Status.PASS, "a key the kit does not carry is not counted", str(check))


def test_61b_the_xnat_passwords_the_template_used_to_ship_are_unrotated() -> None:
    """The template now holds the mint placeholder (FLIP#1413); a kit from before still carries admin/flip."""
    print("\n[61b] Trust-local passwords: the former XNAT template values are unrotated")
    repo_root = SCRIPTS_DIR.parents[2]
    rotated = {key: "rotated-secret" for key in mod.TRUST_LOCAL_PASSWORD_KEYS}  # pragma: allowlist secret
    for key, old in (("XNAT_ADMIN_PASSWORD", "admin"), ("XNAT_SERVICE_PASSWORD", "flip")):
        check = mod.check_unrotated_passwords({**rotated, key: old}, True, repo_root, "SITE", "trust/.env.SITE.prod")
        _assert(check.status == mod.Status.FAIL, f"{key}={old} fails a deployed kit", str(check))
        _assert(any(key in hint for hint in check.hints), f"the hint names {key}", str(check))
    placeholder = {**rotated, "XNAT_ADMIN_PASSWORD": "<run-make-generate-xnat-credentials>"}
    check = mod.check_unrotated_passwords(placeholder, True, repo_root, "SITE", "trust/.env.SITE.prod")
    _assert(check.status == mod.Status.FAIL, "the placeholder itself fails a deployed kit", str(check))


def test_54_hub_shared_allows_the_other_backends_kit_date_empty() -> None:
    """Only the running backend's kit date is required (FLIP#1476); a placeholder still fails."""
    print("▶ hub-shared row: the other backend's kit date may be empty")
    base = {k: "x" for k in mod.HUB_SHARED_KEYS}
    for backend, other, own in (
        ("nvflare", "FLOWER_KIT_DATE", "FLARE_KIT_DATE"),
        ("flower", "FLARE_KIT_DATE", "FLOWER_KIT_DATE"),
    ):
        check = mod.check_hub_shared({**base, "FL_BACKEND": backend, other: ""}, True)
        _assert(check.status == mod.Status.PASS, f"{backend}: empty {other} passes", check.detail)
        check = mod.check_hub_shared({**base, "FL_BACKEND": backend, other: "<run-make-register-trust>"}, True)
        _assert(check.status == mod.Status.FAIL, f"{backend}: placeholder {other} fails", check.detail)
        check = mod.check_hub_shared({**base, "FL_BACKEND": backend, own: ""}, True)
        _assert(check.status == mod.Status.FAIL and own in check.detail, f"{backend}: empty {own} fails", check.detail)


def test_55_hub_shared_keys_are_trust_kit_libs_minus_the_optional_ones() -> None:
    print("55. The checklist's Hub-shared keys are trust_kit_lib's, minus FL_EDGE_PORT")
    expected = (
        "AES_KEY_BASE64",
        "CENTRAL_HUB_API_URL",
        "TRUST_API_KEY_HEADER",
        "FL_BACKEND",
        "FLOWER_KIT_DATE",
        "FLARE_KIT_DATE",
        "DOCKER_TAG",
        "DOCKER_FL_TAG",
        "NLB_SUBDOMAIN",
        "FL_SERVER_PORT",
    )
    _assert(mod.HUB_SHARED_KEYS == expected, "the ten required keys, in order", repr(mod.HUB_SHARED_KEYS))
    _assert("FL_EDGE_PORT" not in mod.HUB_SHARED_KEYS, "FL_EDGE_PORT is not required")
    check = mod.check_hub_shared({}, False)
    _assert(check.name == "Hub-shared block (10 keys)", "the row label still counts ten keys", check.name)


def test_56_fl_kit_contents_a_kit_private_to_another_uid_is_not_called_missing() -> None:
    """The kit is private to the FL client's uid (FLIP#1964); an operator who is not that uid cannot list it, and
    its subdirectories must not be reported missing. CI runs as root, which bypasses mode bits, so the access
    check itself is patched."""
    print("▶ FL kit contents: a slot dir this uid cannot enter -> WARN 'not checked', not FAIL 'missing'")
    with tempfile.TemporaryDirectory() as td:
        slot = Path(td) / "net-1" / "services" / "Trust_1"
        for d in ("local", "startup", "transfer"):
            (slot / d).mkdir(parents=True)
        (Path(td) / "net-1" / "certificates").mkdir()
        base = {"FL_KIT_DIR": td, "FL_BACKEND": "nvflare", "FL_KIT_SLOT": "Trust_1", "FL_KIT_SLOT_NUMBER": "1"}
        sealed: set[str] = set()
        real_access = os.access

        def access(path, mode):
            return False if str(path) in sealed else real_access(path, mode)

        with mock.patch.object(mod.os, "access", side_effect=access):
            sealed = {str(slot)}
            flare = mod.check_fl_kit_contents(base, True)
            sealed = {str(Path(td) / "net-1")}
            flower = mod.check_fl_kit_contents({**base, "FL_BACKEND": "flower"}, True)
        open_kit = mod.check_fl_kit_contents(base, True)
    _assert(flare.status == mod.Status.WARN, "nvflare: WARN, not FAIL", str(flare))
    _assert(flare.detail.startswith(f"not checked: {slot} belongs to uid"), "names the slot dir", flare.detail)
    _assert("sudo -E make onboard-onprem-trust" in flare.hints[0], "says how to check it", flare.hints[0])
    _assert(flower.status == mod.Status.WARN and "net-1 belongs to uid" in flower.detail, "flower too", str(flower))
    _assert(open_kit.status == mod.Status.PASS, "a kit this uid can enter is still checked", str(open_kit))


def test_57_fl_kit_contents_a_closed_folder_above_the_slot_is_named_not_crashed_on() -> None:
    """A closed net-1 above the slot (a `chown -R` one level too high): before Python 3.14 pathlib raises on every
    path below it, and from 3.14 answers False. Both are simulated here, so the row must come from os.access
    alone and name net-1, on every interpreter."""
    print("▶ FL kit contents: a net-1 this uid cannot enter, above the slot -> WARN naming net-1, no traceback")
    with tempfile.TemporaryDirectory() as td:
        net = Path(td) / "net-1"
        slot = net / "services" / "Trust_1"
        for d in ("local", "startup", "transfer"):
            (slot / d).mkdir(parents=True)
        (net / "keys").mkdir()
        (net / "keys" / "supernode_credentials_1").touch()
        base = {"FL_KIT_DIR": td, "FL_BACKEND": "nvflare", "FL_KIT_SLOT": "Trust_1", "FL_KIT_SLOT_NUMBER": "1"}
        real_access, real_is_dir, real_is_file = os.access, mod.Path.is_dir, mod.Path.is_file

        def below_net(path) -> bool:
            return str(path).startswith(f"{net}/")

        def access(path, mode):
            return False if str(path) == str(net) else real_access(path, mode)

        def raises(real):  # Python 3.12 and 3.13
            def probe(self, *args, **kwargs):
                if below_net(self):
                    raise PermissionError(13, "Permission denied", str(self))
                return real(self, *args, **kwargs)

            return probe

        def answers_false(real):  # Python 3.14 on
            return lambda self, *args, **kwargs: False if below_net(self) else real(self, *args, **kwargs)

        rows = []
        with mock.patch.object(mod.os, "access", side_effect=access):
            for backend in ("nvflare", "flower"):
                for pathlib_says in (raises, answers_false):
                    with (
                        mock.patch.object(mod.Path, "is_dir", pathlib_says(real_is_dir)),
                        mock.patch.object(mod.Path, "is_file", pathlib_says(real_is_file)),
                    ):
                        rows.append(mod.check_fl_kit_contents({**base, "FL_BACKEND": backend}, True))
    for row in rows:
        _assert(row.status == mod.Status.WARN, "WARN, not FAIL or a traceback", str(row))
        _assert(row.detail.startswith(f"not checked: {net} belongs to uid"), "names net-1", row.detail)


def test_58_a_site_without_the_membership_store_dir_is_told_the_exact_root_step() -> None:
    """An upgrade from before FLIP#857: the kit has no COHORT_SNAPSHOT_STORAGE_DIR and its /opt/flip default
    is root's. The row names the default and only that variable, and the root step carries KIT and HUB:
    run bare, `make -C trust prepare-host-dirs` prepares the development paths."""
    print("▶ unset store dir under a root-owned /opt/flip -> FAIL naming the default and the full root step")
    with tempfile.TemporaryDirectory() as td:
        kit = {
            "FL_KIT_SLOT_NUMBER": "2",
            "OMOP_DATA_DIR": "./omop-db/volumes/Trust_2/db_data",
            "BASE_IMAGES_DOWNLOAD_DIR": f"{td}/images",
            "XNAT_DATA_DIR": f"{td}/xnat",
        }
        # /opt/flip is root's on the BDMS host; root ignores mode bits, so fake it (and / when there is no /opt).
        writable = lambda path, mode: str(path) not in {"/", "/opt", "/opt/flip"}  # noqa: E731
        with (
            mock.patch.dict(os.environ, {"HUB": "prod"}),
            mock.patch.object(mod.os, "access", side_effect=writable),
        ):
            check = mod.check_data_dir_paths(kit, True, "trust/.env.BDMS.prod", "BDMS")
            uid_row = mod.check_container_uid({}, True, "trust/.env.BDMS.prod", "BDMS")
    store = "/opt/flip/cohort-snapshots/trust-2"
    _assert(check.status == mod.Status.FAIL, "FAIL", str(check))
    _assert(f"COHORT_SNAPSHOT_STORAGE_DIR (unset, so {store};" in check.detail, "names the default", check.detail)
    command = "sudo -E make -C trust prepare-host-dirs KIT=BDMS HUB=prod"
    _assert(command in check.hints[0], "the root step carries KIT and HUB", check.hints[0])
    _assert(check.hints[1].startswith("or set COHORT_SNAPSHOT_STORAGE_DIR in"), "names only that var", check.hints[1])
    _assert(command in uid_row.detail or os.getuid() == 0, "the container uid row too", uid_row.detail)


def test_62_flip_data_root_holds_every_store_the_kit_does_not_name() -> None:
    """One kit line moves every store (FLIP#2113): the checklist judges the folders deploy/data_root.mk resolves."""
    print("▶ FLIP_DATA_ROOT -> unset stores judged under it, a store's own key still wins, relative refused")
    with tempfile.TemporaryDirectory() as td:
        root = f"{td}/locked/aicp-prod"
        (Path(td) / "locked").mkdir()
        writable = lambda path, mode: Path(path) != Path(td) / "locked"  # noqa: E731 — root ignores mode bits
        with mock.patch.object(mod.os, "access", side_effect=writable):
            blocked = _paths(FLIP_DATA_ROOT=root, XNAT_DATA_DIR=f"{td}/xnat")
        omop = mod.check_data_dir("OMOP data dir", "OMOP_DATA_DIR", {"FLIP_DATA_ROOT": root + "/"}, True, Path(td))
        relative = _paths(FLIP_DATA_ROOT="data/aicp-prod")
    _assert(blocked.status == mod.Status.FAIL, "FAIL", f"{blocked.status}: {blocked.detail}")
    for var, folder in mod.DATA_ROOT_FOLDERS.items():
        if var != "XNAT_DATA_DIR":
            _assert(f"{var} (unset, so {root}/{folder};" in blocked.detail, f"{var} under the root", blocked.detail)
    _assert("XNAT_DATA_DIR" not in blocked.detail, "a store's own key beats the root", blocked.detail)
    _assert(f"{root}/omop" in omop.detail, "OMOP unset is not a FAIL under a root", f"{omop.status}: {omop.detail}")
    _assert(relative.status == mod.Status.FAIL and "relative" in relative.detail, "relative root", str(relative))


def test_63_a_data_root_never_strands_a_store_or_is_shared() -> None:
    """FLIP_DATA_ROOT moves no data (FLIP#2113): a store in use must not restart on an empty folder."""
    print("▶ Data root -> FAIL on a store left behind, FAIL on a root another kit has, inline comment dropped")
    with tempfile.TemporaryDirectory() as td:
        kit_file = Path(td) / ".env.SITE.prod"
        kit_file.write_text("")
        old = Path(td) / "old-xnat"
        (old / "archive").mkdir(parents=True)
        root = f"{td}/root"
        kit = {"FLIP_DATA_ROOT": f"{root}  # data disk", "FL_KIT_SLOT_NUMBER": "1"}
        defaults = {**mod.PRE_ROOT_DEFAULTS, "XNAT_DATA_DIR": str(old)}
        with mock.patch.object(mod, "PRE_ROOT_DEFAULTS", defaults):
            stranded = mod.check_data_root(kit, True, kit_file, "trust/.env.SITE.prod")
            kept = mod.check_data_root({**kit, "XNAT_DATA_DIR": str(old)}, True, kit_file, "trust/.env.SITE.prod")
            (Path(root) / "xnat" / "archive").mkdir(parents=True)
            moved = mod.check_data_root(kit, True, kit_file, "trust/.env.SITE.prod")
        (Path(td) / ".env.OTHER.prod").write_text(f"FLIP_DATA_ROOT={root}/\n")
        (Path(td) / ".env.example").write_text(f"FLIP_DATA_ROOT={root}\n")
        shared = mod.check_data_root(kit, True, kit_file, "trust/.env.SITE.prod")
    _assert(stranded.status == mod.Status.FAIL, "a store left behind FAILs", str(stranded))
    _assert(f"XNAT_DATA_DIR ({old} → {root}/xnat)" in stranded.detail, "it names both paths", stranded.detail)
    _assert(kept.status == mod.Status.PASS, "the store's own key keeps it where it is", str(kept))
    _assert(moved.status == mod.Status.PASS, "data moved under the root passes", str(moved))
    _assert(shared.status == mod.Status.FAIL and ".env.OTHER.prod" in shared.detail, "a shared root", str(shared))
    _assert(".env.example" not in shared.detail, "a template is not a trust", shared.detail)
    _assert(mod.data_root_error({"FLIP_DATA_ROOT": "/"}) == "is / itself", "/ is refused", "")
    _assert("spaces" in mod.data_root_error({"FLIP_DATA_ROOT": "/mnt/Data Disk"}), "spaces are refused", "")


def test_64_a_data_dir_below_a_closed_directory_names_it() -> None:
    """Python 3.13 raised from is_dir and 3.14 answers False ("does not exist yet"): both must name the closed dir."""
    print("▶ OMOP data dir below a directory this user cannot enter -> FAIL naming that directory")
    if os.geteuid() == 0:
        print("  (skipped as root: root enters every directory)")
        return
    with tempfile.TemporaryDirectory() as td:
        closed = Path(td) / "closed"
        closed.mkdir()
        closed.chmod(0)
        try:
            kit = {"OMOP_DATA_DIR": f"{closed}/omop"}
            check = mod.check_data_dir("OMOP data dir", "OMOP_DATA_DIR", kit, True, Path(td))
        finally:
            closed.chmod(0o700)
    _assert(check.status == mod.Status.FAIL, "FAIL, not a traceback or a WARN", str(check))
    _assert(f"{closed} is not traversable" in check.detail, "names the closed directory", check.detail)


def test_59_standalone_ready_also_names_the_upgrade() -> None:
    """The checklist is the first step of a site upgrade too, where up-onprem-trust would reset XNAT."""
    print("▶ READY footer, standalone: names upgrade-onprem-trust beside the first install")
    out = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["prog", "BDMS"]),
        mock.patch.object(sys, "stdout", out),
        mock.patch.dict(os.environ, {"HUB": "prod"}),
        mock.patch.object(mod, "run_checks", return_value=[mod.Check("x", mod.Status.PASS, "")]),
    ):
        try:
            mod.main()
        except SystemExit:
            pass
    footer = out.getvalue().split("Status: READY", 1)[1]
    _assert("make upgrade-onprem-trust KIT=BDMS" in footer, "names the upgrade", footer)
    _assert("reset XNAT" in footer, "says why", footer)


def test_71_clock_matches_hub_shares_verdict_and_probes_via_host() -> None:
    """Clock matches hub delegates its verdict to node_checks and reads /health Date through the host proxy (#2473)."""
    print("▶ Clock matches hub shares node_checks verdict and probes /health Date via host proxy")
    import http.server
    import threading
    import time
    from email.utils import formatdate

    no_url = mod.check_clock_matches_hub({}, False)
    _assert(no_url.name == "Clock matches hub" and no_url.status == mod.Status.PENDING, "missing kit -> PENDING")
    skipped_hub = mod.check_clock_matches_hub(
        {"CENTRAL_HUB_API_URL": "https://hub.example/api"},
        True,
        hub_failure="timed out",
    )
    _assert(
        skipped_hub.status == mod.Status.PENDING and "timed out" in skipped_hub.detail,
        "prior hub failure -> PENDING without duplicate timeout",
        str(skipped_hub),
    )

    kit = {"CENTRAL_HUB_API_URL": "https://hub.example/api"}
    for span, expected_status, expected_text in (
        ((6.0, 8.2), mod.Status.FAIL, "5 s ahead"),
        ((-311.1, -308.9), mod.Status.FAIL, "305 s behind"),
        ((3.4, 5.6), mod.Status.WARN, "may be more than the 5 s ahead"),
        ((-61.2, -59.0), mod.Status.WARN, "behind by more than 60 s"),
        ((-1.1, 1.1), mod.Status.PASS, "from the hub's clock"),
    ):
        with (
            mock.patch.object(mod, "probe_hub_clock", return_value=(span, None)),
            mock.patch.object(mod.node_checks, "clock_verdict", wraps=mod.node_checks.clock_verdict) as verdict_spy,
        ):
            check = mod.check_clock_matches_hub(kit, True)
        _assert(
            check.status == expected_status and expected_text in check.detail,
            f"span {span} -> {expected_status.name}",
            str(check),
        )
        _assert(verdict_spy.call_count == 1, "delegates verdict to node_checks.clock_verdict")

    # Bad Date header or unreachable /health fails cleanly.
    with mock.patch.object(mod, "probe_hub_clock", return_value=(None, "missing Date header")):
        bad = mod.check_clock_matches_hub(kit, True)
    _assert(bad.status == mod.Status.FAIL and "missing Date header" in bad.detail, "unreadable Date -> FAIL")

    # Real loopback HTTP server: 20 s stale Date -> FAIL (host ahead); Age=20 compensates back to PASS; proxy applies.
    class HubHandler(http.server.BaseHTTPRequestHandler):
        skew = -20.0
        age = "0"
        send_date = True

        def send_header(self, keyword: str, value: str) -> None:
            if keyword.lower() == "date" and not self.send_date:
                return
            super().send_header(keyword, value)

        def date_time_string(self, timestamp=None) -> str:
            return formatdate(time.time() + self.skew, usegmt=True)

        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            body = b'{"status": "ok"}' if self.path == "/api/health" else b""
            self.send_response(200 if body else 404)
            if self.age:
                self.send_header("Age", self.age)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), HubHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        hub_url = f"http://127.0.0.1:{server.server_address[1]}/api"
        with mock.patch.dict(os.environ, {"http_proxy": "", "https_proxy": "", "HTTP_PROXY": "", "HTTPS_PROXY": ""}):
            ahead = mod.check_clock_matches_hub({"CENTRAL_HUB_API_URL": hub_url}, True)
            _assert(
                ahead.status == mod.Status.FAIL and "ahead of the hub's" in ahead.detail,
                "20s skewed Date -> FAIL",
                str(ahead),
            )

            HubHandler.age = "20"
            compensated = mod.check_clock_matches_hub({"CENTRAL_HUB_API_URL": hub_url}, True)
            _assert(compensated.status == mod.Status.PASS, "Age header compensates cached Date", str(compensated))

        # Unlike loopback trust-api, the hub clock probe uses host proxy settings rather than ProxyHandler({}).
        # Clear CPython's cached _opener singleton so the patched os.environ proxy vars are read cleanly.
        proxied_paths: list[str] = []

        class ProxyHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 — http.server's name
                proxied_paths.append(self.path)
                body = b'{"status": "ok"}'
                self.send_response(200)
                self.send_header("Date", formatdate(time.time(), usegmt=True))
                self.send_header("Age", "0")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        proxy = http.server.HTTPServer(("127.0.0.1", 0), ProxyHandler)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        try:
            proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"
            with (
                mock.patch.dict(os.environ, {"http_proxy": proxy_url, "HTTP_PROXY": proxy_url, "no_proxy": ""}),
                mock.patch.object(mod.urllib.request, "_opener", None),
            ):
                span, reason = mod.probe_hub_clock("http://hub.invalid/api", timeout=1.0)
        finally:
            proxy.shutdown()
        _assert(
            span is not None and reason is None and proxied_paths == ["http://hub.invalid/api/health"],
            "respects host proxy env rather than bypassing it",
            f"span={span} reason={reason} paths={proxied_paths}",
        )
    finally:
        server.shutdown()


def main() -> None:
    if not SCRIPT.is_file():
        sys.exit(f"❌ {SCRIPT} not found")
    # install_kit.py imports this module on the hosts' oldest Python (3.10), so loading it above is
    # itself the test there; the checks need 3.11, which the checklist demands when it runs.
    if sys.version_info < (3, 11):
        print(f"⏭️  module loads on Python {sys.version.split()[0]}; its checks need 3.11, skipped")
        return

    test_1_unreadable_dir_passes_not_crashes()
    test_2_populated_dir_passes()
    test_3_empty_dir_warns()
    test_4_missing_dir_warns()
    test_5_site_privacy_uses_runtime_validator()
    test_6_site_privacy_rejects_non_finite_value()
    test_7_site_privacy_rejects_unsupported_backend()
    test_8_site_privacy_not_configured_reports_cleanly()
    test_9_site_privacy_rejects_misspelt_variable()
    test_10_gpu_unset_on_nvflare_warns_without_probing()
    test_11_gpu_unset_on_flower_is_cpu_only()
    test_12_gpu_explicit_zero_is_cpu_only_pass()
    test_13_gpu_explicit_one_unchanged()
    test_14_hub_shared_current_flags_a_stale_key()
    test_15_hub_shared_current_passes_and_notes_the_release_gap()
    test_16_hub_shared_current_warns_until_trust_api_can_answer()
    test_17_hub_shared_current_judges_the_kit_not_the_running_key()
    test_18_a_gate_never_suggests_a_command()
    test_19_hub_on_its_release_sha_build_is_not_behind()
    test_20_governance_document_valid_passes_with_its_digest()
    test_21_governance_document_below_the_floor_fails()
    test_22_governance_document_not_configured_passes()
    test_23_site_privacy_reads_the_documents_section()
    test_24_site_privacy_in_both_sources_fails()
    test_25_documents_nvflare_section_on_flower_fails()
    test_26_a_relative_document_resolves_against_trust()
    test_27_selected_kit_controls_values_and_filename_hints()
    test_28_missing_file_heading_and_advice_name_the_selected_path()
    test_29_ready_command_preserves_and_quotes_the_selected_kit()
    test_30_governance_action_preserves_and_quotes_the_selected_kit()
    test_31_unrotated_passwords_compare_against_the_kit_template()
    test_32_hub_reachable_reports_the_release_or_the_failure()
    test_33_fl_endpoint_comes_from_what_the_client_dials()
    test_34_registries_warn_and_name_the_mirror()
    test_35_the_checklist_carries_the_three_rows_and_gates_on_the_hub()
    test_36_relative_data_dirs_warn()
    test_37_uncreatable_data_dir_fails()
    test_38_absolute_creatable_data_dirs_pass()
    test_39_trust_health_probe_ignores_the_proxy()
    test_40_container_uid_row()
    test_41_untraversable_parent_is_a_fail_not_a_crash()
    test_42_rows_judge_the_sudo_user_not_root()
    test_43_fl_kit_contents_warn_when_the_client_uid_cannot_read_its_key()
    test_44_fl_kit_contents_survives_a_non_numeric_flip_uid()
    test_45_fl_kit_contents_warn_when_the_client_cannot_enter_the_mount_root()
    test_46_swarm_worker_fails_naming_the_manager()
    test_47_empty_dir_with_sample_data_off_says_nothing_is_seeded()
    test_49_a_sample_data_value_up_trust_refuses_fails_the_checklist()
    test_50_fl_endpoint_timeout_hints_at_the_hub_source_address_list()
    test_51_log_level_debug_warns_on_every_kit()
    test_65_a_deployed_kit_is_judged_by_hub_not_by_its_file_name()
    test_66_an_unset_data_dir_fails_naming_the_shared_fallback()
    test_67_dicom_sender_whitelist_row()
    test_70_a_trust_whose_omop_is_elsewhere_has_no_omop_store()
    test_53_log_level_info_passes_and_unset_warns()
    test_54_hub_shared_allows_the_other_backends_kit_date_empty()
    test_55_hub_shared_keys_are_trust_kit_libs_minus_the_optional_ones()
    test_56_fl_kit_contents_a_kit_private_to_another_uid_is_not_called_missing()
    test_57_fl_kit_contents_a_closed_folder_above_the_slot_is_named_not_crashed_on()
    test_58_a_site_without_the_membership_store_dir_is_told_the_exact_root_step()
    test_59_standalone_ready_also_names_the_upgrade()
    test_60_log_level_passes_only_the_named_quiet_levels()
    test_61_an_empty_trust_local_password_is_not_a_rotated_one()
    test_61b_the_xnat_passwords_the_template_used_to_ship_are_unrotated()
    test_62_flip_data_root_holds_every_store_the_kit_does_not_name()
    test_63_a_data_root_never_strands_a_store_or_is_shared()
    test_64_a_data_dir_below_a_closed_directory_names_it()
    test_67_out_writes_the_checklist_as_a_report_and_never_fails_on_it()
    test_67b_every_stated_limit_belongs_to_a_row_the_checklist_writes()
    test_68_a_checklist_that_breaks_is_not_ready_and_exits_2()
    test_68b_a_row_that_raises_is_that_rows_error_and_the_rest_still_report()
    test_68_host_os_row_names_the_release_and_warns_on_22_04()
    test_69_a_swarm_listening_beyond_loopback_warns()
    test_71_clock_matches_hub_shares_verdict_and_probes_via_host()

    print("—")
    print(f"PASS={PASS}  FAIL={FAIL}")
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
