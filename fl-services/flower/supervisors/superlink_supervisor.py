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
``flower-superlink`` idle, a fresh SuperLink holding no run, with every SuperNode key in ``KEYS_DIR`` registered, so
a SuperLink restarted outside fl-api (a deploy, a crash) admits every trust as fl-api expects of an idle net. Only
then, so that no reset can be overtaken by the start-up's, it serves on ``SUPERVISOR_PORT`` (default 8100):

- ``GET /health`` -> ``{"superlink": "running" | "starting"}``, no key needed. ``running`` means the
  SuperLink answers and holds exactly the keys the start-up or the last reset asked for. A start-up whose
  registration fails leaves the SuperLink with no key registered, reported ``starting`` until a reset works.
- ``POST /reset`` with ``{"slots": ["Trust_1", ...]}``, or ``{"slots": null}`` for every key in ``KEYS_DIR``,
  and the ``X-Flower-Supervisor-Key`` header: restarts the SuperLink, whose state lives in memory, so the
  new lifetime holds no run and no node, then registers exactly those slots' keys and answers
  ``{"nodes": {"<slot>": "<node-id>", ...}}``. 400 is a malformed body or a slot that is malformed or has no
  key file (nothing is restarted), 401 a wrong key, 502 a key the SuperLink refused, 503 a SuperLink that
  did not answer within ``SUPERLINK_READY_TIMEOUT_SECONDS`` (default 60). After a 502 or 503 the SuperLink
  is restarted with no key registered, so it never holds part of a selection.

It needs ``FLOWER_SUPERVISOR_KEY``, ``FLOWER_SUPEREXEC_SECRET`` and ``--isolation process`` (the ServerApp runs
in its own container, never beside this process). Only ``FLOWER_SUPERVISOR_DISABLED=1`` runs the SuperLink
unsupervised, and then runs are not scoped. Stdlib only: it runs in the SuperLink image's Python, beside flwr.
"""

import hmac
import json
import os
import re
import shutil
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

from _process import signal_group
from _secret import write_secret_file

KEY_ENV = "FLOWER_SUPERVISOR_KEY"
SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"  # pragma: allowlist secret
DISABLED_ENV = "FLOWER_SUPERVISOR_DISABLED"
KEY_HEADER = "X-Flower-Supervisor-Key"
SLOT = re.compile(r"Trust_([0-9]+)")
KEY_FILE = re.compile(r"supernode_credentials_([0-9]+)\.pub")
STOP_TIMEOUT_SECONDS = 10
FLWR_TIMEOUT_SECONDS = 30
MAX_BODY_BYTES = 64 * 1024


class NotReadyError(Exception):
    """The SuperLink did not answer in time."""


class RefusedError(Exception):
    """The SuperLink answered but did not register a key."""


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
    match = SLOT.fullmatch(slot)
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


def isolation_is_process(args: list[str]) -> bool:
    """Whether ``flower-superlink`` would run with ``--isolation process``.

    argparse takes the last occurrence and any unambiguous prefix of the option name (``--isol``), so every
    such occurrence counts and the last one decides.
    """
    value = None
    for i, arg in enumerate(args):
        name, eq, inline = arg.partition("=")
        if len(name) > 2 and "--isolation".startswith(name):
            value = inline if eq else (args[i + 1] if i + 1 < len(args) else None)
    return value == "process"


class Supervisor:
    """Owns the ``flower-superlink`` process group; every restart goes through one lock."""

    def __init__(
        self,
        superlink: list[str],
        flwr: str,
        env: dict[str, str],
        flwr_env: dict[str, str],
        keys_dir: Path,
        timeout: float,
    ):
        self._superlink = superlink
        self._flwr_bin = flwr
        self._env = env
        self._flwr_env = flwr_env
        self._keys_dir = keys_dir
        self._timeout = timeout
        self._lock = threading.Lock()
        self._child: subprocess.Popen[bytes] | None = None
        self.ready = False

    def start_idle(self) -> None:
        """Start the SuperLink idle, with every key registered; on failure, with none, to wait for a reset."""
        try:
            nodes = self.reset(None)
            log(f"started idle: registered {', '.join(nodes) or 'no slot'}")
        except Exception as e:  # the SuperLink is left with no key registered, as after a failed reset
            log(f"could not start idle ({e!r}); waiting for a reset")
            with self._lock:
                if self._child is None:  # nothing was started: the keys directory could not be read
                    try:
                        self._start()
                    except NotReadyError as err:
                        log(f"{err}; waiting for a reset")

    def run(self) -> int:
        """Wait for the SuperLink to exit outside a reset.

        Returns:
            The SuperLink's exit status (1 if it could not be started again after a failed reset).
        """
        while True:
            with self._lock:
                code = 1 if self._child is None else self._child.poll()
            if code is not None:
                log(f"flower-superlink is not running (status {code})")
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
            RefusedError: The SuperLink refused a key; it was restarted with no key registered.
            NotReadyError: The SuperLink did not answer in time; it was restarted with no key registered.
        """
        with self._lock:
            names = every_slot(self._keys_dir) if slots is None else list(dict.fromkeys(slots))
            key_files = {slot: slot_key_file(slot, self._keys_dir) for slot in names}
            self.stop()
            try:
                self._start()
                nodes = {slot: self._register(slot, path) for slot, path in key_files.items()}
            except Exception:
                # Never leave the SuperLink holding part of the selection.
                self.stop()
                try:
                    self._start()
                except Exception as e:
                    log(f"the SuperLink did not restart with no key registered: {e!r}")
                raise
            self.ready = True
            return nodes

    def stop(self) -> None:
        """SIGTERM the SuperLink's process group, then SIGKILL whatever of it is left after the SuperLink exits.

        The SuperLink waits up to ``STOP_TIMEOUT_SECONDS``; nothing from its lifetime outlives this call.
        """
        self.ready = False
        child, self._child = self._child, None
        if child is None:
            return
        signal_group(child.pid, signal.SIGTERM)
        try:
            child.wait(STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        signal_group(child.pid, signal.SIGKILL)
        child.wait()

    def _start(self) -> None:
        # Its own session, so that stop() reaches everything it started, not only itself.
        self._child = child = subprocess.Popen(self._superlink, env=self._env, start_new_session=True)
        deadline = time.monotonic() + self._timeout
        while self._flwr(["ls", "local"], max(1.0, deadline - time.monotonic())).get("success") is not True:
            if child.poll() is not None:
                raise NotReadyError(f"flower-superlink exited with status {child.returncode}")
            if time.monotonic() >= deadline:
                raise NotReadyError(f"the SuperLink did not answer within {self._timeout:g} s")
            time.sleep(0.5)

    def _register(self, slot: str, key_file: Path) -> str:
        reply = self._flwr(["register", str(key_file), "local", "--name", slot], FLWR_TIMEOUT_SECONDS)
        if not reply:
            raise NotReadyError(f"the SuperLink did not answer the registration of {slot}")
        # Flower answers a refused key with exit status 0 and "success": false, so only the reply counts.
        if reply.get("success") is not True or "node-id" not in reply:
            raise RefusedError(f"the SuperLink refused the key of {slot}: {reply.get('error-message', reply)}")
        return str(reply["node-id"])

    def _flwr(self, args: list[str], timeout: float) -> dict[str, Any]:
        """Run ``flwr supernode <args> --format json``; an empty dict when it gives no JSON object."""
        try:
            result = subprocess.run(
                [self._flwr_bin, "supernode", *args, "--format", "json"],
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
        timeout = 10  # a client that stops sending cannot hold a server thread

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
            except RefusedError as e:
                log(f"reset failed: {e}")
                return self._reply(502, {"detail": str(e)})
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
            if slots is None:
                return None
            if not isinstance(slots, list) or not slots:
                raise ValueError('"slots" must name at least one slot, or be null for every key')
            for slot in slots:
                if not isinstance(slot, str):
                    raise ValueError(f"unknown slot {slot!r}: a slot is named Trust_<N>")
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
    """Supervise ``flower-superlink``, or exec it unchanged when ``FLOWER_SUPERVISOR_DISABLED=1``.

    Args:
        argv: The arguments after the script name; everything after a leading ``--`` goes to the SuperLink.
    """
    superlink_args = argv[1:] if argv[:1] == ["--"] else argv
    if os.environ.get(DISABLED_ENV) == "1":
        log(
            f"WARNING: {DISABLED_ENV}=1, so this net is unsupervised: runs are not scoped to their selected "
            "trusts, and every SuperNode key registered with the SuperLink can join any run."
        )
        os.execvp("flower-superlink", ["flower-superlink", *superlink_args])
    key = os.environ.get(KEY_ENV, "")
    if not key:
        sys.exit(
            f"superlink-supervisor: {KEY_ENV} is not set. Set it (fl-api presents the same key), or set "
            f"{DISABLED_ENV}=1 to run the SuperLink unsupervised, with runs not scoped to their selected trusts."
        )
    if not isolation_is_process(superlink_args):
        sys.exit(
            "superlink-supervisor: the SuperLink must run with --isolation process, so that no ServerApp runs "
            "in this container"
        )
    superlink, flwr = shutil.which("flower-superlink"), shutil.which("flwr")
    if superlink is None or flwr is None:
        sys.exit("superlink-supervisor: flower-superlink and flwr must both be on PATH")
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
        [superlink, *superlink_args, "--superexec-auth-secret-file", str(secret_file)],
        flwr,
        env,
        {**env, "FLWR_HOME": str(flwr_home)},
        Path(os.environ.get("KEYS_DIR", "/keys")),
        float(os.environ.get("SUPERLINK_READY_TIMEOUT_SECONDS", "60")),
    )

    def shut_down(signum: int, frame: FrameType | None) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shut_down)
    code = 0
    try:
        # Idle before the first request is served: a reset fl-api asks for is never followed by the start-up's.
        supervisor.start_idle()
        port = int(os.environ.get("SUPERVISOR_PORT", "8100"))
        server = ThreadingHTTPServer(("0.0.0.0", port), handler_for(supervisor, key))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        code = supervisor.run()
    finally:
        supervisor.stop()
        secret_file.unlink(missing_ok=True)
    sys.exit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
