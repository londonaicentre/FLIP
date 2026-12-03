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

- ``GET /health`` -> 200 ``{"superlink": "running" | "starting"}``, no key needed. ``running`` means the
  SuperLink answers and holds exactly the keys the start-up or the last reset asked for. A start-up whose
  registration fails leaves the SuperLink with no key registered, reported ``starting`` until a reset works;
  a reset under way, and a SuperLink that exited by itself, are ``starting`` too.
- ``POST /reset`` with ``{"slots": ["Trust_1", ...]}``, or ``{"slots": null}`` for every key in ``KEYS_DIR``,
  and the ``X-Flower-Supervisor-Key`` header: restarts the SuperLink, whose state lives in memory, so the
  new lifetime holds no run and no node, then registers exactly those slots' keys and answers 200
  ``{"lifetime": "<id>", "nodes": {"<slot>": "<node-id>", ...}, "slots": [...] | null}``, ``slots`` being the
  selection the lifetime was started with (duplicates dropped), null for an idle one. Its errors:

  - 400: a malformed body, or a slot that is malformed or whose key file is missing or does not load as an
    OpenSSH EC key on a NIST curve; nothing is restarted.
  - 401: a missing or wrong key.
  - 404: any other path.
  - 502: a key the SuperLink refused, or a registration ``flwr`` printed no JSON for.
  - 503: a SuperLink that did not answer within ``SUPERLINK_READY_TIMEOUT_SECONDS`` (default 60), or a
    registration that did not finish within 30 s; or ``null`` with no key file at all, or a keys directory that
    cannot be read (nothing is restarted).
  - 500: any other failure, which can only come before the SuperLink is stopped; the error is in the log.

  Any failure after the stop is a 502 or 503, and the SuperLink is then restarted with no key registered, so it
  never holds part of a selection.
- ``GET /lifetime`` with the same header -> 200 ``{"lifetime": "<id>" | null, "nodes": {...}, "slots": [...] |
  null, "keys": [...], "ready": bool}`` (401 without the key): the id, node map and selection (null: idle) of
  the SuperLink running now, null and empty while none is ready, and the slot of every key in ``KEYS_DIR``.
  Every start of ``flower-superlink`` (start-up, each reset, the restart after a failed one) has a fresh random
  id, so a caller that compares ids before and after a step knows whether the SuperLink restarted in between.
- ``PUT /keys/<slot>`` with ``{"public_key": "<OpenSSH line>"}`` and ``DELETE /keys/<slot>``, with the same header:
  write or remove the slot's key file in ``KEYS_DIR`` (FLIP#1851: a key a trust made itself, approved on the hub)
  and answer 200 ``{"lifetime": "<id>" | null, "node_id": "<node-id>" | null}``, the slot's node on the SuperLink
  running now. An idle lifetime registers or unregisters the key at once, so it goes on holding every key; a run
  lifetime keeps its selection, and only the file changes. ``DELETE`` of an absent key is a 200 too. Their errors:
  400 for a malformed slot or body, a key that is not an OpenSSH EC key on a NIST curve, or one another slot
  holds; 401; 502 when the SuperLink refused the change; 503 when it did not answer in time or ``KEYS_DIR``
  cannot be written; 500 for anything else. The key file is changed first, so the next reset agrees with it.

If the SuperLink exits outside a reset, the supervisor exits with its status, so the container restarts idle.

It needs ``FLOWER_SUPERVISOR_KEY``, ``FLOWER_SUPEREXEC_SECRET``, ``--isolation process`` (the ServerApp runs
in its own container, never beside this process), ``--enable-supernode-auth`` and the in-memory database (no
``--database`` but ``:flwr-in-memory:``), without which registering keys would not limit who joins a lifetime.
Only ``FLOWER_SUPERVISOR_DISABLED=1`` runs the SuperLink unsupervised, and then runs are not scoped. It runs in
the SuperLink image's Python, beside flwr: the standard library, and flwr's own ``cryptography`` to load keys.
"""

import base64
import binascii
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any

from _process import stop_group
from _secret import write_secret_file

try:  # flwr depends on cryptography, so it is in the SuperLink image
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
except ImportError:  # the key's form alone is checked
    serialization = None  # type: ignore[assignment]

KEY_ENV = "FLOWER_SUPERVISOR_KEY"
SECRET_ENV = "FLOWER_SUPEREXEC_SECRET"  # pragma: allowlist secret
DISABLED_ENV = "FLOWER_SUPERVISOR_DISABLED"
KEY_HEADER = "X-Flower-Supervisor-Key"
SLOT = re.compile(r"Trust_([0-9]+)")
KEY_FILE = re.compile(r"supernode_credentials_([0-9]+)\.pub")
STOP_TIMEOUT_SECONDS = 10
FLWR_TIMEOUT_SECONDS = 30
# The wait for a started SuperLink to answer (SUPERLINK_READY_TIMEOUT_SECONDS), looked at every READY_POLL_SECONDS
# with a `flwr` call of at least READY_CHECK_MIN_SECONDS, so it can overrun by their sum.
READY_TIMEOUT_DEFAULT = 60.0
READY_POLL_SECONDS = 0.5
READY_CHECK_MIN_SECONDS = 1.0
MAX_BODY_BYTES = 64 * 1024
# flwr's own name for the SuperLink's default state, which lives and dies with the process.
IN_MEMORY_DATABASE = ":flwr-in-memory:"
# The key types `flwr supernode register` loads: an OpenSSH EC public key on a NIST curve.
KEY_TYPES = ("ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521")


class NotReadyError(Exception):
    """The SuperLink did not answer in time."""


class RefusedError(Exception):
    """The SuperLink answered but did not register a key."""


class NoKeyError(Exception):
    """A reset to every key found no key to register; nothing was restarted."""


class FlwrTimeoutError(Exception):
    """A ``flwr`` command did not finish in time."""


class FlwrOutputError(Exception):
    """A ``flwr`` command printed no JSON object."""


def log(message: str) -> None:
    """Write one line to stderr, where the container's logs are collected."""
    print(f"superlink-supervisor: {message}", file=sys.stderr, flush=True)


def slot_key_path(slot: str, keys_dir: Path) -> Path:
    """Return where a kit slot's SuperNode public key file is kept, present or not.

    Raises:
        ValueError: If the name is not ``Trust_<N>``.
    """
    match = SLOT.fullmatch(slot)
    if match is None:
        raise ValueError(f"unknown slot {slot!r}: a slot is named Trust_<N>")
    return keys_dir / f"supernode_credentials_{match.group(1)}.pub"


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
    path = slot_key_path(slot, keys_dir)
    if not path.is_file():
        raise ValueError(f"no key file for slot {slot!r}: {path.name} is not in {keys_dir}")
    check_key_file(path)
    return path


def check_key_file(path: Path) -> None:
    """Check that a file holds a key ``flwr supernode register`` loads: an OpenSSH ECDSA key on a NIST curve.

    Raises:
        ValueError: Naming the file, when it cannot be read or holds anything else.
    """
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"{path.name} cannot be read: {e}") from e
    check_key(text, path.name)


def check_key(text: str, name: str) -> None:
    """Check that a text is a key ``flwr supernode register`` loads; ``name`` is what an error calls it.

    Raises:
        ValueError: When it is anything but an OpenSSH ECDSA public key on a NIST curve.
    """
    fields = text.split()
    if len(fields) < 2 or fields[0] not in KEY_TYPES:
        raise ValueError(f"{name} is not an OpenSSH ECDSA public key ({', '.join(KEY_TYPES)})")
    try:
        blob = base64.b64decode(fields[1], validate=True)
    except binascii.Error as e:
        raise ValueError(f"{name} does not hold a base64 key: {e}") from e
    # The blob opens with its own key type, length-prefixed; a key labelled with another curve is refused.
    kind = fields[0].encode()
    if blob[:4] != len(kind).to_bytes(4, "big") or blob[4 : 4 + len(kind)] != kind:
        raise ValueError(f"{name} holds a key that is not the {fields[0]} key it is labelled as")
    if serialization is None:
        return
    # Loaded as flwr loads it, so a truncated or corrupt key is refused too.
    try:
        key = serialization.load_ssh_public_key(text.encode())
    except (ValueError, UnsupportedAlgorithm) as e:
        raise ValueError(f"{name} does not hold a key that loads: {e}") from e
    if not isinstance(key, EllipticCurvePublicKey):
        raise ValueError(f"{name} does not hold an EC public key")


def held_key(path: Path) -> str | None:
    """The base64 key a key file holds, None when it holds none."""
    try:
        return path.read_text().split()[1]
    except (OSError, UnicodeDecodeError, IndexError):
        return None


def write_key_file(path: Path, text: str) -> None:
    """Write a key file whole or not at all (0644, a public key): no reset ever reads half of one."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def warn_if_keys_checked_by_form() -> None:
    """Say at start-up when ``cryptography`` cannot be imported, so key files are checked by their form alone."""
    if serialization is None:
        log("WARNING: cryptography cannot be imported, so key files are checked by their form alone")


def every_slot(keys_dir: Path) -> list[str]:
    """Return the slot of every ``supernode_credentials_<N>.pub`` in the directory, by number."""
    numbers = sorted((m.group(1) for p in keys_dir.iterdir() if (m := KEY_FILE.fullmatch(p.name))), key=int)
    return [f"Trust_{n}" for n in numbers]


def _given(args: list[str], option: str) -> tuple[bool, str | None]:
    """Whether ``flower-superlink`` would see an option, and the value it would take.

    argparse takes the last occurrence and any unambiguous prefix of the option name (``--isol``), so every
    such occurrence counts and the last one decides.
    """
    given, value = False, None
    for i, arg in enumerate(args):
        name, eq, inline = arg.partition("=")
        if len(name) > 2 and option.startswith(name):
            given, value = True, inline if eq else (args[i + 1] if i + 1 < len(args) else None)
    return given, value


def isolation_is_process(args: list[str]) -> bool:
    """Whether ``flower-superlink`` would run with ``--isolation process``."""
    return _given(args, "--isolation")[1] == "process"


def supernode_auth_enabled(args: list[str]) -> bool:
    """Whether ``flower-superlink`` would admit only registered SuperNode keys (``--enable-supernode-auth``)."""
    return _given(args, "--enable-supernode-auth")[0]


def database_is_in_memory(args: list[str]) -> bool:
    """Whether ``flower-superlink`` would keep its state in memory, flwr's default, so a restart forgets it."""
    given, value = _given(args, "--database")
    return not given or value == IN_MEMORY_DATABASE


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
        # What /lifetime reports, read without the reset lock, which a reset holds for minutes.
        self._state_lock = threading.Lock()
        self._lifetime: str | None = None
        self._nodes: dict[str, str] = {}
        self._slots: list[str] | None = None
        self.ready = False
        # Under the reset lock: the key each slot is registered with in this lifetime, and the keys unregistered
        # in it, which flwr goes on counting as in use.
        self._held: dict[str, str | None] = {}
        self._retired: set[str | None] = set()

    def lifetime(self) -> dict[str, Any]:
        """The SuperLink running now (null and empty while none is ready), and the slot of every key file."""
        try:
            keys = every_slot(self._keys_dir)
        except OSError:
            keys = []
        with self._state_lock:
            if not self.ready:
                return {"lifetime": None, "nodes": {}, "slots": None, "keys": keys, "ready": False}
            slots = None if self._slots is None else list(self._slots)
            return {"lifetime": self._lifetime, "nodes": dict(self._nodes), "slots": slots, "keys": keys, "ready": True}

    def start_idle(self) -> None:
        """Start the SuperLink idle, with every key registered; on failure, with none, to wait for a reset."""
        try:
            _, nodes, _ = self.reset(None)
            log(f"started idle: registered {', '.join(nodes) or 'no slot'}")
        except Exception as e:  # the SuperLink is left with no key registered, as after a failed reset
            log(f"ERROR: could not start idle ({e!r}); waiting for a reset")
            with self._lock:
                if self._child is None:  # nothing was started: the keys directory could not be read
                    try:
                        self._start()
                    except NotReadyError as err:
                        log(f"{err}; waiting for a reset")

    def run(self) -> int:
        """Wait for the SuperLink to exit outside a reset; from then on it is reported not ready.

        Returns:
            The SuperLink's exit status (1 if it could not be started again after a failed reset).
        """
        while True:
            with self._lock:
                code = 1 if self._child is None else self._child.poll()
                if code is not None:
                    with self._state_lock:
                        self.ready, self._lifetime, self._nodes, self._slots = False, None, {}, None
            if code is not None:
                log(f"flower-superlink is not running (status {code})")
                return code
            time.sleep(0.5)

    def reset(self, slots: list[str] | None) -> tuple[str, dict[str, str], list[str] | None]:
        """Restart the SuperLink and register exactly the given slots' keys.

        Everything that can be checked is checked before the SuperLink is stopped.

        Args:
            slots: The slots to register, or None for every key file in the keys directory.

        Returns:
            The new lifetime's id, each slot's node id, and the selection it was started with (None: idle).

        Raises:
            ValueError: A slot is malformed, or its key file is missing or not a key; nothing was restarted.
            NoKeyError: ``None`` found no key file; nothing was restarted.
            RefusedError: The SuperLink refused a key, or ``flwr`` printed no JSON for it; it was restarted with
                no key registered.
            NotReadyError: The SuperLink did not answer in time or could not be started; it was restarted with no
                key registered.
        """
        with self._lock:
            return self._reset(slots)

    def _reset(self, slots: list[str] | None) -> tuple[str, dict[str, str], list[str] | None]:
        """``reset``, under the reset lock."""
        names = self._every_slot() if slots is None else list(dict.fromkeys(slots))
        key_files = {slot: slot_key_file(slot, self._keys_dir) for slot in names}
        self.stop()
        try:
            self._start()
            nodes = {slot: self._register(slot, path) for slot, path in key_files.items()}
        except Exception as e:
            # Never leave the SuperLink holding part of the selection.
            self.stop()
            try:
                self._start()
            except Exception as err:
                log(f"the SuperLink did not restart with no key registered: {err!r}")
            if isinstance(e, (RefusedError, NotReadyError)):
                raise
            # Anything else also happened after the stop: never reported as "nothing restarted".
            raise NotReadyError(f"the SuperLink could not be restarted: {e!r}") from e
        selection = None if slots is None else names
        with self._state_lock:
            self._nodes, self._slots = nodes, selection
            self.ready = True
            return str(self._lifetime), nodes, selection

    def _every_slot(self) -> list[str]:
        try:
            names = every_slot(self._keys_dir)
        except OSError as e:
            raise NoKeyError(f"the keys directory {self._keys_dir} cannot be read: {e}") from e
        if not names:
            raise NoKeyError(f"no SuperNode key file (supernode_credentials_<N>.pub) is in {self._keys_dir}")
        return names

    def stop(self) -> None:
        """SIGTERM the SuperLink's process group, then SIGKILL whatever of it is left after the SuperLink exits.

        The SuperLink waits up to ``STOP_TIMEOUT_SECONDS``; nothing from its lifetime outlives this call.
        """
        with self._state_lock:
            self.ready, self._lifetime, self._nodes, self._slots = False, None, {}, None
        self._held, self._retired = {}, set()
        child, self._child = self._child, None
        if child is not None:
            stop_group(child, STOP_TIMEOUT_SECONDS, log)

    def _start(self) -> None:
        with self._state_lock:
            self._lifetime = secrets.token_hex(16)
        # Its own session, so that stop() reaches everything it started, not only itself.
        self._child = child = subprocess.Popen(self._superlink, env=self._env, start_new_session=True)
        deadline = time.monotonic() + self._timeout
        last = ""
        while True:
            try:
                reply = self._flwr(["ls", "local"], max(READY_CHECK_MIN_SECONDS, deadline - time.monotonic()))
                if reply.get("success") is True:
                    return
                last = str(reply.get("error-message", reply))
            except (FlwrTimeoutError, FlwrOutputError) as e:
                last = str(e)
            if child.poll() is not None:
                raise NotReadyError(f"flower-superlink exited with status {child.returncode}")
            if time.monotonic() >= deadline:
                raise NotReadyError(f"the SuperLink did not answer within {self._timeout:g} s ({last})")
            time.sleep(READY_POLL_SECONDS)

    def _register(self, slot: str, key_file: Path) -> str:
        command = ["register", str(key_file), "local", "--name", slot]
        try:
            reply = self._flwr(command, FLWR_TIMEOUT_SECONDS)
        except FlwrTimeoutError as e:
            log(f"registering {slot}: {e}")
            raise NotReadyError(f"the SuperLink did not answer the registration of {slot} within {e}") from e
        except FlwrOutputError as e:
            log(f"registering {slot}: {e}")
            raise RefusedError(f"flwr printed no JSON for the registration of {slot}: {e}") from e
        # Flower answers a refused key with exit status 0 and "success": false, so only the reply counts.
        if reply.get("success") is not True or "node-id" not in reply:
            raise RefusedError(f"the SuperLink refused the key of {slot}: {reply.get('error-message', reply)}")
        self._held[slot] = held_key(key_file)
        return str(reply["node-id"])

    def _unregister(self, slot: str) -> None:
        try:
            reply = self._flwr(["unregister", self._nodes[slot], "local"], FLWR_TIMEOUT_SECONDS)
        except FlwrTimeoutError as e:
            raise NotReadyError(f"the SuperLink did not unregister {slot} within {e}") from e
        except FlwrOutputError as e:
            raise RefusedError(f"flwr printed no JSON for unregistering {slot}: {e}") from e
        if reply.get("success") is not True:
            raise RefusedError(f"the SuperLink did not unregister {slot}: {reply.get('error-message', reply)}")
        with self._state_lock:
            del self._nodes[slot]
        self._retired.add(self._held.pop(slot))

    def put_key(self, slot: str, public_key: str) -> dict[str, str | None]:
        """Write a slot's key file and, on an idle lifetime, register it at once in place of the slot's old key.

        Args:
            slot: The slot name, ``Trust_<N>``.
            public_key: The SuperNode's OpenSSH public key line.

        Returns:
            The id of the SuperLink lifetime running now and the slot's node on it, each None when it has none.

        Raises:
            ValueError: The slot is malformed, or the key is not one flwr loads or is another slot's; nothing changed.
            OSError: The key file could not be written.
            RefusedError: The SuperLink refused the change; the key file is written, and the next reset registers it.
            NotReadyError: The SuperLink did not answer in time; as above.
        """
        path = slot_key_path(slot, self._keys_dir)
        text = " ".join(public_key.split()[:2]) + "\n"
        check_key(text, f"the key of {slot}")
        key = text.split()[1]
        with self._lock:
            # flwr registers a key once, so two slots holding one key would fail every reset to idle.
            for other in self._keys_dir.iterdir():
                if KEY_FILE.fullmatch(other.name) and other != path and held_key(other) == key:
                    raise ValueError(f"the key of {slot} is the key in {other.name}")
            if held_key(path) != key:
                write_key_file(path, text)
            if self.ready and self._slots is None:
                if slot in self._nodes and self._held[slot] != key:
                    self._unregister(slot)
                if slot not in self._nodes and key in self._retired:
                    self._reset(None)  # the only way flwr takes back a key it unregistered
                elif slot not in self._nodes:
                    node_id = self._register(slot, path)
                    with self._state_lock:
                        self._nodes[slot] = node_id
            return self._key_reply(slot)

    def delete_key(self, slot: str) -> dict[str, str | None]:
        """Remove a slot's key file, absent or not, and on an idle lifetime unregister its key at once.

        Returns:
            As ``put_key``.

        Raises:
            ValueError: The slot is malformed.
            OSError: The key file could not be removed.
            RefusedError: The SuperLink did not unregister the key; the file is gone, and asking again retries it.
            NotReadyError: The SuperLink did not answer in time; as above.
        """
        path = slot_key_path(slot, self._keys_dir)
        with self._lock:
            path.unlink(missing_ok=True)
            if self.ready and self._slots is None and slot in self._nodes:
                self._unregister(slot)
            return self._key_reply(slot)

    def _key_reply(self, slot: str) -> dict[str, str | None]:
        return {"lifetime": self._lifetime if self.ready else None, "node_id": self._nodes.get(slot)}

    def _flwr(self, args: list[str], timeout: float) -> dict[str, Any]:
        """Run ``flwr supernode <args> --format json`` and return the JSON object it prints.

        Its arguments and output hold no secret: the key file is a public key, and the CLI's config names only
        the local address and the CA certificate.

        Raises:
            FlwrTimeoutError: It did not finish within ``timeout``.
            FlwrOutputError: It printed no JSON object; the message gives its status and stderr.
        """
        try:
            result = subprocess.run(
                [self._flwr_bin, "supernode", *args, "--format", "json"],
                env=self._flwr_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            raise FlwrTimeoutError(f"{timeout:g} s") from e
        try:
            reply = json.loads(result.stdout)
        except json.JSONDecodeError:
            reply = None
        if not isinstance(reply, dict):
            stderr = result.stderr.strip()[-500:] or "nothing"
            raise FlwrOutputError(f"no JSON object (status {result.returncode}, stderr: {stderr})")
        return reply


def handler_for(supervisor: Supervisor, key: str) -> type[BaseHTTPRequestHandler]:
    """Build the request handler serving ``/health``, ``/lifetime``, ``/reset`` and ``/keys/<slot>``."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a client that stops sending cannot hold a server thread

        def do_GET(self) -> None:
            if self.path == "/health":
                return self._reply(200, {"superlink": "running" if supervisor.ready else "starting"})
            if self.path != "/lifetime":
                return self._reply(404, {"detail": "not found"})
            if not self._authorised():
                return self._reply(401, {"detail": f"missing or wrong {KEY_HEADER}"})
            self._reply(200, supervisor.lifetime())

        def do_POST(self) -> None:
            if self.path != "/reset":
                return self._reply(404, {"detail": "not found"})
            if not self._authorised():
                return self._reply(401, {"detail": f"missing or wrong {KEY_HEADER}"})
            try:
                lifetime, nodes, selection = supervisor.reset(self._slots())
            except ValueError as e:
                return self._reply(400, {"detail": str(e)})
            except NoKeyError as e:
                log(f"ERROR: reset failed: {e}")
                return self._reply(503, {"detail": str(e)})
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
            self._reply(200, {"lifetime": lifetime, "nodes": nodes, "slots": selection})

        def do_PUT(self) -> None:
            self._change_key(lambda slot: supervisor.put_key(slot, self._public_key()))

        def do_DELETE(self) -> None:
            self._change_key(supervisor.delete_key)

        def _change_key(self, change: Callable[[str], dict[str, str | None]]) -> None:
            if not self.path.startswith("/keys/"):
                return self._reply(404, {"detail": "not found"})
            if not self._authorised():
                return self._reply(401, {"detail": f"missing or wrong {KEY_HEADER}"})
            slot = self.path.removeprefix("/keys/")
            try:
                reply = change(slot)
            except ValueError as e:
                return self._reply(400, {"detail": str(e)})
            except RefusedError as e:
                log(f"key change failed: {e}")
                return self._reply(502, {"detail": str(e)})
            except (NotReadyError, OSError) as e:
                log(f"key change failed: {e}")
                return self._reply(503, {"detail": str(e)})
            except Exception as e:  # answer the caller rather than drop the connection
                log(f"key change failed: {e!r}")
                return self._reply(500, {"detail": "the key change failed; see the supervisor's log"})
            log(f"{self.command} key of {slot}: node {reply['node_id']}")
            self._reply(200, reply)

        def _public_key(self) -> str:
            body = self._body('{"public_key": "<OpenSSH public key>"}')
            if not isinstance(body, dict) or not isinstance(body.get("public_key"), str):
                raise ValueError('the body must be {"public_key": "<OpenSSH public key>"}')
            return body["public_key"]

        def _body(self, shape: str) -> Any:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY_BYTES:
                raise ValueError(f"the body must be {shape}, at most {MAX_BODY_BYTES} bytes")
            return json.loads(self.rfile.read(length))

        def _authorised(self) -> bool:
            return hmac.compare_digest(self.headers.get(KEY_HEADER, "").encode(), key.encode())

        def _slots(self) -> list[str] | None:
            body = self._body('{"slots": [...] | null}')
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
    if not supernode_auth_enabled(superlink_args):
        sys.exit(
            "superlink-supervisor: the SuperLink must run with --enable-supernode-auth, so that it admits only "
            "the SuperNode keys a reset registers"
        )
    if not database_is_in_memory(superlink_args):
        sys.exit(
            f"superlink-supervisor: the SuperLink must keep its state in memory (no --database, or --database "
            f"{IN_MEMORY_DATABASE}), so that a reset starts a lifetime with no run and no key"
        )
    warn_if_keys_checked_by_form()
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
        float(os.environ.get("SUPERLINK_READY_TIMEOUT_SECONDS", READY_TIMEOUT_DEFAULT)),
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
