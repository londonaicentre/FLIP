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
"""The NVFLARE fl-client's enrolment start-up, run against temp directories with a stub client (FLIP#1851).

``fl-enrolment-startup.sh`` waits for the credential trust-api enrols, builds the client's ``startup/``
from the kit and that credential, and leaves a watcher that ends the client when the certificate is
replaced. The harness below stands in for ``entrypoint.sh``: the same call and trap, then a client
that only sleeps. ``sleep`` is stubbed so the script's 5 s and 30 s polls take a fraction of a second.

Stdlib-only and run as a plain script, like the rest of scripts/tests; needs bash and openssl.
"""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENT_DIR = REPO_ROOT / "fl-services" / "nvflare" / "fl-client"
SCRIPT = CLIENT_DIR / "fl-client" / "enrolment-startup.sh"

# entrypoint.sh's own two lines, then start.sh's stand-in in the foreground (not last, or bash would exec it).
HARNESS = "\"$1\" || exit 1\ntrap 'exit 1' TERM\n/bin/sleep 300\nexit 0\n"

PASS = 0
FAIL = 0


def _assert(condition: bool, label: str) -> None:
    global PASS, FAIL
    print(f"  {'✅' if condition else '❌'} {label}")
    if condition:
        PASS += 1
    else:
        FAIL += 1


def _pair(directory: Path, name: str) -> tuple[bytes, bytes]:
    """A fresh RSA key and its self-signed certificate."""
    key, crt = directory / f"{name}.key", directory / f"{name}.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={name}"]
        + ["-keyout", str(key), "-out", str(crt)],
        check=True,
        capture_output=True,
    )
    return key.read_bytes(), crt.read_bytes()


def _replace(path: Path, content: bytes) -> None:
    """Write as trust-api does: a temp file beside it, renamed over it."""
    tmp = path.with_name(f".tmp-{path.name}")
    tmp.write_bytes(content)
    tmp.replace(path)


class Client:
    """The harness running the script with its own store, kit and scratch ``startup/``."""

    def __init__(self, tmp: Path, flat: bool = False) -> None:
        self.store, self.kit, self.startup = tmp / "store", tmp / "kit", tmp / "startup"
        for directory in (self.store, self.kit, self.startup, tmp / "bin"):
            directory.mkdir()
        self.flat = flat
        (self.kit / "fed_client.json").write_text("{}")
        (self.kit / "start.sh").write_text("#!/bin/bash\n")
        (self.kit / "start.sh").chmod(0o755)
        (self.kit / "rootCA.pem").write_text("the kit's root")
        (self.kit / "rootCA.pem").chmod(0o444)
        fast_sleep = tmp / "bin" / "sleep"
        fast_sleep.write_text("#!/bin/sh\nexec /bin/sleep 0.2\n")
        fast_sleep.chmod(0o755)
        self.process = subprocess.Popen(
            ["bash", "-c", HARNESS, "harness", str(SCRIPT)],
            env={
                "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}",
                "FL_NET": "net-1",
                "FL_ENROLMENT_DIR": str(self.store),
                "KIT_STARTUP": str(self.kit),
                "FL_STARTUP_DIR": str(self.startup),
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # the watcher signals its whole process group
        )

    def net_file(self, name: str) -> Path:
        if self.flat:
            return self.store / f"net-1__{name}"
        (self.store / "net-1").mkdir(exist_ok=True)
        return self.store / "net-1" / name

    def enrol(self, key: bytes, crt: bytes) -> None:
        """The whole credential, the certificate last."""
        _replace(self.store / "client.key", key)
        _replace(self.net_file("rootCA.pem"), b"the signer's root")
        _replace(self.net_file("client.crt"), crt)

    def built(self, crt: bytes, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.process.poll() is None:
            target = self.startup / "client.crt"
            if target.exists() and target.read_bytes() == crt:
                return True
            time.sleep(0.1)
        return False

    def exit_code(self, timeout: float) -> int | None:
        try:
            return self.process.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def stop(self) -> None:
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()


def test_waits_then_builds_startup(tmp: Path, pairs: list[tuple[bytes, bytes]], flat: bool) -> None:
    print(f"\n── waits for the credential, then builds startup/ ({'flat' if flat else 'nested'} store) ──")
    key, crt = pairs[0]
    client = Client(tmp, flat)
    try:
        _assert(
            client.exit_code(1.0) is None and not (client.startup / "client.key").exists(), "waits on an empty store"
        )
        _replace(client.store / "client.key", pairs[1][0])
        _replace(client.net_file("rootCA.pem"), b"the signer's root")
        _replace(client.net_file("client.crt"), crt)
        _assert(
            client.exit_code(1.0) is None and not (client.startup / "client.key").exists(),
            "waits on another key's certificate",
        )
        client.enrol(key, crt)
        _assert(client.built(crt), "startup/ holds the store's certificate")
        _assert((client.startup / "client.key").read_bytes() == key, "and its private key")
        _assert(stat.S_IMODE((client.startup / "client.key").stat().st_mode) == 0o600, "client.key is 0600")
        _assert(
            (client.startup / "rootCA.pem").read_bytes() == b"the signer's root", "the store's root replaces the kit's"
        )
        _assert((client.startup / "fed_client.json").exists(), "the kit's startup files are copied from KIT_STARTUP")
        _assert(os.access(client.startup / "start.sh", os.X_OK), "start.sh stays executable")
        _assert(client.exit_code(1.5) is None, "the client keeps running on an unchanged certificate")
    finally:
        client.stop()


def test_watcher_restarts_on_a_new_certificate_only(tmp: Path, pairs: list[tuple[bytes, bytes]]) -> None:
    print("\n── the watcher ends the client on a whole new credential, and on nothing less ──")
    (key, crt), (new_key, new_crt) = pairs
    client = Client(tmp)
    try:
        client.enrol(key, crt)
        _assert(client.built(crt), "started on the first certificate")
        client.net_file("client.crt").write_bytes(b"")
        _assert(client.exit_code(1.5) is None, "an empty certificate is waited out")
        client.net_file("client.crt").unlink()
        _assert(client.exit_code(1.5) is None, "a missing certificate is waited out")
        _replace(client.net_file("client.crt"), new_crt)
        _assert(client.exit_code(1.5) is None, "a new certificate without its key is waited out")
        _replace(client.store / "client.key", new_key)
        code = client.exit_code(10.0)
        _assert(code == 1, f"the new pair ends the client and the entrypoint exits 1 (got {code})")
        output = client.process.stdout.read().decode() if client.process.stdout else ""
        _assert("certificate" in output and "changed" in output, "and says why")
        _assert(new_key.decode() not in output and key.decode() not in output, "without printing a key")
    finally:
        client.stop()


def test_image_wiring() -> None:
    print("\n── the image installs the script and the entrypoint calls it ──")
    dockerfile = (CLIENT_DIR / "Dockerfile").read_text()
    entrypoint = (CLIENT_DIR / "fl-client" / "entrypoint.sh").read_text()
    _assert(
        "COPY fl-client/enrolment-startup.sh /opt/flip/fl-enrolment-startup.sh" in dockerfile, "Dockerfile copies it"
    )
    _assert("chmod +x" in dockerfile and "/opt/flip/fl-enrolment-startup.sh\n" in dockerfile, "and makes it executable")
    call = entrypoint.find("/opt/flip/fl-enrolment-startup.sh || exit 1\n    trap 'exit 1' TERM")
    _assert(
        call != -1 and '[ "${FL_ENROLMENT:-false}" = "true" ]' in entrypoint,
        "entrypoint.sh calls it under FL_ENROLMENT=true",
    )
    _assert(-1 < call < entrypoint.find("Kit check"), "before its kit checks")


def main() -> int:
    test_image_wiring()
    if not (shutil.which("openssl") and shutil.which("bash")):
        print("❌ bash and openssl are needed to run the script")
        return 1
    with tempfile.TemporaryDirectory(prefix="fl-enrolment-") as root:
        keys = Path(root) / "keys"
        keys.mkdir()
        pairs = [_pair(keys, "first"), _pair(keys, "second")]
        for case, flat in (("nested", False), ("flat", True)):
            (Path(root) / case).mkdir()
            test_waits_then_builds_startup(Path(root) / case, pairs, flat)
        (Path(root) / "watch").mkdir()
        test_watcher_restarts_on_a_new_certificate_only(Path(root) / "watch", pairs)
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
