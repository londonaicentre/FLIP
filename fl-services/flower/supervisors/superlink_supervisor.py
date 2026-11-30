# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Runs the SuperLink so that each lifetime admits only the SuperNodes fl-api names (#2162).

The SuperLink container's entrypoint: ``superlink_supervisor.py -- <flower-superlink args>``. It starts
``flower-superlink`` with no SuperNode key registered and serves, on ``SUPERVISOR_PORT`` (default 8100):

- ``GET /health`` -> ``{"superlink": "running" | "starting"}``, no key needed.
- ``POST /reset`` with ``{"slots": ["Trust_1", ...]}``, or ``{"slots": null}`` for every key in ``KEYS_DIR``,
  and the ``X-Flower-Supervisor-Key`` header: restarts the SuperLink, whose state lives in memory, so the
  new lifetime holds no run and no node, then registers exactly those slots' keys and answers
  ``{"nodes": {"<slot>": "<node-id>", ...}}``. 400 names a slot that is malformed or has no key file
  (nothing is restarted), 401 is a wrong key, 503 a SuperLink that did not answer or did not take a key
  within ``SUPERLINK_READY_TIMEOUT_SECONDS`` (default 60).

Without ``FLOWER_SUPERVISOR_KEY`` it execs ``flower-superlink`` unchanged and runs are not scoped. Stdlib only:
it runs in the SuperLink image's Python, beside flwr.
"""

import hmac
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any

from _secret import write_secret_file

KEY_ENV = "FLOWER_SUPERVISOR_KEY"
SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"
KEY_HEADER = "X-Flower-Supervisor-Key"
SLOT = re.compile(r"Trust_([0-9]+)")
KEY_FILE = re.compile(r"supernode_credentials_([0-9]+)\.pub")
STOP_TIMEOUT_SECONDS = 10
FLWR_TIMEOUT_SECONDS = 30
MAX_BODY_BYTES = 64 * 1024


class NotReadyError(Exception):
    """The SuperLink did not answer, or did not register a key, in time."""


def log(message: str) -> None:
    """Write one line to stderr, where the container's logs are collected."""
    print(f"superlink-supervisor: {message}", file=sys.stderr, flush=True)


def slot_key_file(slot: str, keys_dir: Path) -> Path:
    """Return the SuperNode public key file of a kit slot.

    Args:
        slot: The slot name, ``Trust_<N>``.
        keys_dir: The directory holding ``supernode_credentials_<N>.pub``.

    Returns:
        The path of ``supernode_credentials_<N>.pub``.

    Raises:
        ValueError: If the name is not ``Trust_<N>`` or the key file is missing.
    """
    match = SLOT.fullmatch(slot) if isinstance(slot, str) else None
    if match is None:
        raise ValueError(f"unknown slot {slot!r}: a slot is named Trust_<N>")
    path = keys_dir / f"supernode_credentials_{match.group(1)}.pub"
    if not path.is_file():
        raise ValueError(f"no key file for slot {slot!r}: {path.name} is not in {keys_dir}")
    return path


def every_slot(keys_dir: Path) -> list[str]:
    """Return the slot of every ``supernode_credentials_<N>.pub`` in the directory, by number."""
    numbers = sorted((m.group(1) for p in keys_dir.iterdir() if (m := KEY_FILE.fullmatch(p.name))), key=int)
    return [f"Trust_{n}" for n in numbers]


class Supervisor:
    """Owns the ``flower-superlink`` child process; every restart goes through one lock."""

    def __init__(
        self, superlink_args: list[str], env: dict[str, str], flwr_env: dict[str, str], keys_dir: Path, timeout: float
    ):
        self._args = superlink_args
        self._env = env
        self._flwr_env = flwr_env
        self._keys_dir = keys_dir
        self._timeout = timeout
        self._lock = threading.Lock()
        self._child: subprocess.Popen[bytes] | None = None
        self.ready = False

    def run(self) -> int:
        """Start the SuperLink with no key registered, then wait for it to exit outside a reset.

        Returns:
            The SuperLink's exit status.
        """
        with self._lock:
            try:
                self._start()
            except NotReadyError as e:
                log(f"{e}; waiting for a reset")
        while True:
            with self._lock:
                code = self._child.poll() if self._child else None
            if code is not None:
                log(f"flower-superlink exited with status {code}")
                return code
            time.sleep(0.5)

    def reset(self, slots: list[str] | None) -> dict[str, str]:
        """Restart the SuperLink and register exactly the given slots' keys.

        Args:
            slots: The slots to register, or None for every key file in the keys directory.

        Returns:
            Each slot's node id.

        Raises:
            ValueError: A slot is malformed or has no key file; nothing was restarted.
            NotReadyError: The SuperLink did not answer or did not register a key in time.
        """
        with self._lock:
            names = every_slot(self._keys_dir) if slots is None else list(dict.fromkeys(slots))
            key_files = {slot: slot_key_file(slot, self._keys_dir) for slot in names}
            self.stop()
            self._start()
            return {slot: self._register(slot, path) for slot, path in key_files.items()}

    def stop(self) -> None:
        """SIGTERM the SuperLink, SIGKILL it after ``STOP_TIMEOUT_SECONDS``."""
        self.ready = False
        child = self._child
        if child is None or child.poll() is not None:
            return
        child.terminate()
        try:
            child.wait(STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

    def _start(self) -> None:
        self._child = subprocess.Popen(["flower-superlink", *self._args], env=self._env)
        deadline = time.monotonic() + self._timeout
        while self._flwr(["ls", "local"], max(1.0, deadline - time.monotonic())).get("success") is not True:
            if self._child.poll() is not None:
                raise NotReadyError(f"flower-superlink exited with status {self._child.returncode}")
            if time.monotonic() >= deadline:
                raise NotReadyError(f"the SuperLink did not answer within {self._timeout:g} s")
            time.sleep(0.5)
        self.ready = True

    def _register(self, slot: str, key_file: Path) -> str:
        # Flower answers a refused key with exit status 0 and "success": false, so only the reply counts.
        reply = self._flwr(["register", str(key_file), "local", "--name", slot], FLWR_TIMEOUT_SECONDS)
        if reply.get("success") is not True or "node-id" not in reply:
            raise NotReadyError(f"the SuperLink did not register {slot}: {reply.get('error-message', 'no reply')}")
        return str(reply["node-id"])

    def _flwr(self, args: list[str], timeout: float) -> dict[str, Any]:
        """Run ``flwr supernode <args> --format json``; an empty dict when it gives no JSON object."""
        try:
            result = subprocess.run(
                ["flwr", "supernode", *args, "--format", "json"],
                env=self._flwr_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            reply = json.loads(result.stdout)
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            return {}
        return reply if isinstance(reply, dict) else {}


def handler_for(supervisor: Supervisor, key: str) -> type[BaseHTTPRequestHandler]:
    """Build the request handler serving ``/health`` and ``/reset``."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/health":
                return self._reply(404, {"detail": "not found"})
            self._reply(200, {"superlink": "running" if supervisor.ready else "starting"})

        def do_POST(self) -> None:
            if self.path != "/reset":
                return self._reply(404, {"detail": "not found"})
            if not hmac.compare_digest(self.headers.get(KEY_HEADER, "").encode(), key.encode()):
                return self._reply(401, {"detail": f"missing or wrong {KEY_HEADER}"})
            try:
                nodes = supervisor.reset(self._slots())
            except ValueError as e:
                return self._reply(400, {"detail": str(e)})
            except NotReadyError as e:
                log(f"reset failed: {e}")
                return self._reply(503, {"detail": str(e)})
            except Exception as e:  # answer the caller rather than drop the connection
                log(f"reset failed: {e!r}")
                return self._reply(500, {"detail": "the reset failed; see the supervisor's log"})
            log(f"reset: registered {', '.join(nodes) or 'no slot'}")
            self._reply(200, {"nodes": nodes})

        def _slots(self) -> list[str] | None:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY_BYTES:
                raise ValueError(f'the body must be {{"slots": [...] | null}}, at most {MAX_BODY_BYTES} bytes')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or "slots" not in body:
                raise ValueError('the body must be {"slots": [...] | null}')
            slots = body["slots"]
            if slots is not None and not isinstance(slots, list):
                raise ValueError('"slots" must be a list of slot names or null')
            return slots

        def _reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            if self.path != "/health":  # health checks would drown the log
                super().log_request(code, size)

    return Handler


def main(argv: list[str]) -> None:
    """Supervise ``flower-superlink``, or exec it unchanged when no supervisor key is set.

    Args:
        argv: The arguments after the script name; everything after a leading ``--`` goes to the SuperLink.
    """
    superlink_args = argv[1:] if argv[:1] == ["--"] else argv
    key = os.environ.get(KEY_ENV, "")
    if not key:
        log(
            f"WARNING: {KEY_ENV} is not set, so this net is unsupervised: runs are not scoped to their "
            "selected trusts, and every SuperNode key registered with the SuperLink can join any run."
        )
        os.execvp("flower-superlink", ["flower-superlink", *superlink_args])
    try:
        secret_file = write_secret_file(SECRET_ENV)
    except ValueError as e:
        sys.exit(f"superlink-supervisor: {e}; it is required when {KEY_ENV} is set")

    env = {k: v for k, v in os.environ.items() if k not in (KEY_ENV, SECRET_ENV)}
    flwr_home = Path(tempfile.mkdtemp(prefix="flip-flwr-"))
    root_certificates = os.environ.get("SUPERLINK_ROOT_CERTIFICATES", "/certs/ca.crt")
    (flwr_home / "config.toml").write_text(
        f'[superlink.local]\naddress = "127.0.0.1:8000"\nroot-certificates = {json.dumps(root_certificates)}\n'
    )
    supervisor = Supervisor(
        [*superlink_args, "--superexec-auth-secret-file", str(secret_file)],
        env,
        {**env, "FLWR_HOME": str(flwr_home)},
        Path(os.environ.get("KEYS_DIR", "/keys")),
        float(os.environ.get("SUPERLINK_READY_TIMEOUT_SECONDS", "60")),
    )
    port = int(os.environ.get("SUPERVISOR_PORT", "8100"))
    server = ThreadingHTTPServer(("0.0.0.0", port), handler_for(supervisor, key))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def shut_down(signum: int, frame: FrameType | None) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shut_down)
    code = 0
    try:
        code = supervisor.run()
    finally:
        supervisor.stop()
        secret_file.unlink(missing_ok=True)
    sys.exit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
