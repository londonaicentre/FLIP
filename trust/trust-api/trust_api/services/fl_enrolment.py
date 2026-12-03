# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

"""The trust's side of FL enrolment (FLIP#1851).

With ``FL_ENROLMENT=true`` the FL client's credential is made here, on the trust, and only its
public half goes to the hub: a Flower SuperNode key, or an NVFLARE key and a CSR the hub's signer
turns into a certificate per net. The poll loop calls :func:`tick`, which makes the key when
there is none, asks the hub, waits for a hub admin's decision, writes the result where the
fl-client reads it, and renews an NVFLARE certificate before it expires.

The store is the whole state: every tick reads it again, so a deleted key is a re-enrolment and
a restart loses nothing. The private key is never sent and never logged.
"""

import base64
import hashlib
import json
import os
import re
import ssl
import tempfile
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID

from trust_api.config import Settings, get_settings
from trust_api.utils.logger import logger

TICK_SECONDS = 60  # the hub is asked once a minute; the task poll runs every few seconds
RENEW_BEFORE = timedelta(days=30)
RENEW_RETRY_SECONDS = 24 * 60 * 60

NVFLARE_ORG = "AICentre"
# backend -> (private key, public material sent to the hub)
_FILES = {"flower": ("supernode_key", "supernode_key.pub"), "nvflare": ("client.key", "client.csr")}
_NEXT = ".next"  # a renewal's key and CSR wait under this suffix until its certificates arrive
_CERT = "client.crt"
_ROOT = "rootCA.pem"
_STATE = "state.json"

# Net names come from the hub and become file and Secret key names: nothing else is accepted.
_NET = re.compile(r"net-[0-9]+")
_NAMES = {
    "supernode_key",
    "supernode_key.pub",
    "client.key",
    "client.csr",
    "client.key.next",
    "client.csr.next",
    _STATE,
}

Files = dict[str, bytes]
Changes = Mapping[str, bytes | None]  # None deletes


def _known(name: str) -> bool:
    """Whether ``name`` is one of the credential's own files: the only names a store writes or deletes."""
    net, _, leaf = name.partition("/")
    return name in _NAMES or (leaf in {_CERT, _ROOT} and _NET.fullmatch(net) is not None)


def _check(changes: Changes) -> None:
    unknown = sorted(name for name in changes if not _known(name))
    if unknown:
        raise ValueError(f"not a credential file: {unknown}")


class CredentialStore(Protocol):
    """Where the credential lives: trust-api writes it, the fl-client reads it."""

    async def load(self) -> Files:
        """Return every file in the store by its ``/``-separated name."""
        ...

    async def save(self, changes: Changes) -> None:
        """Write (or, for ``None``, delete) the given files; no reader sees a partly written one."""
        ...


class DirStore:
    """Files under ``FL_ENROLMENT_DIR``, each written whole to a temporary file beside it and renamed.

    The directory may be a volume where a rename is not atomic and modes cannot be set (a
    Snowflake stage), so the order carries the guarantee: every file of a change is complete
    before the first takes its name, and a certificate takes its name last — the fl-client
    restarts on a changed ``client.crt``, and must then find the key that goes with it.
    """

    _TMP = ".tmp-"
    _chmod_failure_logged = False

    def __init__(self, directory: Path, file_mode: int) -> None:
        self._dir = directory
        self._mode = file_mode

    async def load(self) -> Files:
        """Return every file in the directory by its path relative to it."""
        return {
            path.relative_to(self._dir).as_posix(): path.read_bytes()
            for path in self._dir.rglob("*")
            if path.is_file() and not path.name.startswith(self._TMP)
        }

    async def save(self, changes: Changes) -> None:
        """Write every file fully before the first rename, certificates last, then delete."""
        _check(changes)
        root = self._dir.resolve()
        paths = {name: (root / name).resolve() for name in changes}
        # A known name can still lead out of the store through a symlink planted in it.
        if any(not path.is_relative_to(root) for path in paths.values()):
            raise ValueError(f"credential path outside {self._dir}")
        staged: list[tuple[str, Path]] = []
        try:
            for name, content in changes.items():
                if content is None:
                    continue
                path = paths[name]
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=self._TMP)
                staged.append((tmp, path))
                with os.fdopen(fd, "wb") as f:
                    self._chmod(fd)
                    f.write(content)
                    f.flush()
                    os.fsync(fd)
            for tmp, path in sorted(staged, key=lambda pair: pair[1].name == _CERT):
                os.replace(tmp, path)
        finally:
            for tmp, _ in staged:
                Path(tmp).unlink(missing_ok=True)
        for name, content in changes.items():
            if content is None:
                paths[name].unlink(missing_ok=True)

    def _chmod(self, fd: int) -> None:
        try:
            os.fchmod(fd, self._mode)
        except OSError as e:
            # The volume has no modes to set; its own access rules are what protects the key.
            if not DirStore._chmod_failure_logged:
                logger.debug(f"FL enrolment: cannot set the mode of files in {self._dir}: {e}")
                DirStore._chmod_failure_logged = True


class K8sSecretStore:
    """One Secret in the release namespace, through the in-cluster API as trust-api's ServiceAccount.

    A Secret key cannot hold ``/``, so ``net-1/client.crt`` is stored as ``net-1__client.crt``.
    One merge patch carries a whole change, so a key and its certificates swap together.
    """

    def __init__(
        self,
        secret_name: str,
        service_account_dir: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount"),
        api_url: str = "https://kubernetes.default.svc",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._sa = service_account_dir
        self._name = secret_name
        self._api = api_url
        self._transport = transport

    async def _call(self, method: str, **kwargs) -> httpx.Response:
        # Read at every call: the kubelet rotates the projected token.
        token = (self._sa / "token").read_text().strip()
        namespace = (self._sa / "namespace").read_text().strip()
        verify = ssl.create_default_context(cafile=str(self._sa / "ca.crt"))
        async with httpx.AsyncClient(verify=verify, transport=self._transport, timeout=30.0) as client:
            response = await client.request(
                method,
                f"{self._api}/api/v1/namespaces/{namespace}/secrets/{self._name}",
                headers={"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})},
                **kwargs,
            )
        if not response.is_success:
            # Not raise_for_status: the message must not depend on what the API echoes back.
            raise RuntimeError(f"Kubernetes API answered HTTP {response.status_code} for Secret {self._name}")
        return response

    async def load(self) -> Files:
        """Return the Secret's keys, decoded, under their ``/``-separated names."""
        data = (await self._call("GET")).json().get("data") or {}
        return {key.replace("__", "/"): base64.b64decode(value) for key, value in data.items()}

    async def save(self, changes: Changes) -> None:
        """Apply the change as one JSON merge patch (a null value removes the key)."""
        _check(changes)
        data = {
            name.replace("/", "__"): None if content is None else base64.b64encode(content).decode()
            for name, content in changes.items()
        }
        await self._call(
            "PATCH", content=json.dumps({"data": data}), headers={"Content-Type": "application/merge-patch+json"}
        )


def _store(settings: Settings) -> CredentialStore:
    if settings.FL_ENROLMENT_STORE == "k8s-secret":
        if not settings.FL_ENROLMENT_SECRET_NAME:
            raise ValueError("FL_ENROLMENT_STORE=k8s-secret needs FL_ENROLMENT_SECRET_NAME")
        return K8sSecretStore(settings.FL_ENROLMENT_SECRET_NAME)
    # Flower's client runs as another uid and reads the key through the directory's group.
    return DirStore(Path(settings.FL_ENROLMENT_DIR), 0o640 if settings.FL_BACKEND == "flower" else 0o600)


def fingerprint(public_material: bytes) -> str:
    """Fingerprint a public key: ``SHA256:`` + unpadded base64 of SHA-256 over its DER SubjectPublicKeyInfo.

    Args:
        public_material (bytes): An OpenSSH public key line, or a PEM CSR (its public key is fingerprinted).

    Returns:
        str: The fingerprint, the same value the hub and the UI show for this key.
    """
    public_key = (
        x509.load_pem_x509_csr(public_material).public_key()
        if public_material.lstrip().startswith(b"-----BEGIN")
        else serialization.load_ssh_public_key(public_material)
    )
    der = public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).rstrip(b"=").decode()


def generate_key(backend: str, fl_name: str = "fl-client") -> tuple[bytes, bytes]:
    """Make a new key pair for the FL client.

    Args:
        backend (str): ``flower`` (ECDSA P-384, both halves in OpenSSH format) or ``nvflare`` (RSA-2048 and a CSR).
        fl_name (str): The CSR's common name. The trust does not know its FL name before the hub's
            first reply, and the signer takes only the public key from the CSR.

    Returns:
        tuple[bytes, bytes]: The private key, and the public material the hub is sent.
    """
    if backend == "flower":
        ec_key = ec.generate_private_key(ec.SECP384R1())
        return (
            ec_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
            ),
            ec_key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH),
        )
    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, fl_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, NVFLARE_ORG),
        ]
    )
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(rsa_key, hashes.SHA256())
    return (
        rsa_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
        ),
        csr.public_bytes(serialization.Encoding.PEM),
    )


_UNKNOWN: dict[str, str | None] = {"status": None, "fingerprint": None, "expires_at": None}
_status: dict[str, str | None] = dict(_UNKNOWN)
_next_tick = 0.0
_announced: str | None = None  # the fingerprint already logged for the operator
_renewal_asked: float | None = None
_root_taken_from_hub: set[str] = set()  # nets already warned about


def current() -> dict[str, str | None] | None:
    """Return ``{"status", "fingerprint", "expires_at"}`` as of the last tick, or ``None`` with enrolment off."""
    return dict(_status) if get_settings().FL_ENROLMENT else None


def reset() -> None:
    """Forget everything this process remembers between ticks (tests)."""
    global _next_tick, _announced, _renewal_asked  # noqa: PLW0603
    _status.update(_UNKNOWN)
    _next_tick = 0.0
    _announced = None
    _renewal_asked = None
    _root_taken_from_hub.clear()


def _state(own: str, reply: dict) -> dict[str, str | None]:
    return {"fingerprint": own, "status": reply["status"], "expires_at": reply.get("expires_at")}


def _encode(state: dict[str, str | None]) -> bytes:
    return json.dumps(state).encode()


def _der(pem: bytes) -> bytes:
    return x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)


def _certificate_files(files: Files, reply: dict) -> Files | None:
    """Return the per-net files of an approved NVFLARE reply, or ``None`` when the reply is refused.

    A ``rootCA.pem`` already in the store (from the kit, or from the first approval) is the root
    this trust trusts: a hub that names another one is not written over it. With none stored the
    hub's is written, and said: the fl-client checks it against the kit's before it starts.
    """
    nets = set(reply["certificates"]) | set(reply["root_certificates"])
    if not all(_NET.fullmatch(net) for net in nets):
        logger.error("FL enrolment: the hub's reply names a net that is not net-<N>; the credential is not written.")
        return None
    # One certificate per root: a second block would ride along unseen behind the one that is compared.
    if any(pem.count("-----BEGIN CERTIFICATE-----") != 1 for pem in reply["root_certificates"].values()):
        logger.error("FL enrolment: a root certificate in the hub's reply is not one certificate; nothing is written.")
        return None
    out = {f"{net}/{_CERT}": pem.encode() for net, pem in reply["certificates"].items()}
    for net, pem in reply["root_certificates"].items():
        name = f"{net}/{_ROOT}"
        pinned = files.get(name)
        if pinned is None:
            out[name] = pem.encode()
            if net not in _root_taken_from_hub:
                logger.warning(f"FL root certificate for {net} taken from the hub: no root was pinned from the kit")
                _root_taken_from_hub.add(net)
        elif _der(pinned) != _der(pem.encode()):
            logger.error(
                f"FL enrolment: the hub's root certificate for {net} is not the one pinned on this trust; "
                "the credential is not written."
            )
            return None
    return out


async def _post(client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict) -> dict | None:
    response = await client.post(url, headers=headers, json=body)
    if not response.is_success:
        logger.error(f"FL enrolment request refused by hub: HTTP {response.status_code} — {response.text[:200]}")
        return None
    return response.json()


async def _record(store: CredentialStore, files: Files, backend: str, own: str, reply: dict) -> bool:
    """Write what the hub decided about the current key; return whether its credential is in place."""
    approved = reply["status"] == "APPROVED"
    changes: Files = {}
    if approved and backend == "nvflare":
        certificates = _certificate_files(files, reply)
        if certificates is None:
            return False
        changes = certificates
    state = _state(own, reply)
    changes[_STATE] = _encode(state)
    changes = {name: content for name, content in changes.items() if files.get(name) != content}
    if changes:
        await store.save(changes)
        files.update(changes)
        logger.info(f"FL enrolment {reply['status']}, fingerprint {own}")
    _status.update(state)
    return approved


async def _swap(store: CredentialStore, files: Files, reply: dict) -> None:
    """Replace the NVFLARE key and certificates with the staged renewal, once the hub allows it."""
    key_name, csr_name = _FILES["nvflare"]
    if reply["status"] == "REJECTED":
        logger.error("FL enrolment: the hub rejected the renewal; a new one is staged at the next attempt.")
        await store.save({key_name + _NEXT: None, csr_name + _NEXT: None})
        return
    # A client restarts on a new certificate, so the swap waits for the trust's running job.
    if reply["status"] != "APPROVED" or reply.get("busy"):
        return
    certificates = _certificate_files(files, reply)
    if certificates is None:
        return
    state = _state(fingerprint(files[csr_name + _NEXT]), reply)
    await store.save(
        {
            key_name: files[key_name + _NEXT],
            csr_name: files[csr_name + _NEXT],
            **certificates,
            _STATE: _encode(state),
            key_name + _NEXT: None,
            csr_name + _NEXT: None,
        }
    )
    _status.update(state)
    logger.info(f"FL credential renewed, fingerprint {state['fingerprint']}, expires {state['expires_at']}")


async def _renew(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], store: CredentialStore, files: Files, reply: dict
) -> None:
    """Ask for a new NVFLARE certificate from 30 days before the current one expires, at most once a day."""
    global _renewal_asked  # noqa: PLW0603
    if not reply.get("expires_at"):
        return
    expires = datetime.fromisoformat(reply["expires_at"])
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if datetime.now(UTC) < expires - RENEW_BEFORE:
        return
    if _renewal_asked is not None and time.monotonic() - _renewal_asked < RENEW_RETRY_SECONDS:
        return

    key_name, csr_name = _FILES["nvflare"]
    csr = files.get(csr_name + _NEXT)
    # A staged CSR for the current key is the remains of an interrupted swap.
    if key_name + _NEXT not in files or csr is None or fingerprint(csr) == reply["fingerprint"]:
        key, csr = generate_key("nvflare", reply["fl_name"])
        staged = {key_name + _NEXT: key, csr_name + _NEXT: csr}
        await store.save(staged)
        files.update(staged)

    current_key = serialization.load_pem_private_key(files[key_name], password=None)
    if not isinstance(current_key, rsa.RSAPrivateKey):
        raise ValueError(f"{key_name} is not an RSA key")
    body = {
        "fl_backend": "nvflare",
        "public_material": csr.decode(),
        "renewal": {
            "certificates": {
                name.split("/")[0]: content.decode() for name, content in files.items() if name.endswith(f"/{_CERT}")
            },
            "signature": base64.b64encode(current_key.sign(csr, padding.PKCS1v15(), hashes.SHA256())).decode(),
        },
    }
    renewed = await _post(client, url, headers, body)
    _renewal_asked = time.monotonic()
    if renewed and renewed["fingerprint"] == fingerprint(csr):
        await _swap(store, files, renewed)


async def _run(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    global _announced  # noqa: PLW0603
    settings = get_settings()
    backend = settings.FL_BACKEND
    if backend not in _FILES:
        raise ValueError(f"FL_BACKEND={backend!r} cannot enrol")
    key_name, material_name = _FILES[backend]
    store = _store(settings)
    files = await store.load()

    if key_name not in files or material_name not in files:
        key, material = generate_key(backend)
        # What was issued to an earlier key is void; the pinned roots stay.
        kept = {name: content for name, content in files.items() if name.endswith(_ROOT)}
        void = {name: None for name in files if name not in kept and _known(name)}
        await store.save({**void, key_name: key, material_name: material})
        files = {**kept, key_name: key, material_name: material}

    material = files[material_name]
    own = fingerprint(material)
    state = json.loads(files[_STATE]) if _STATE in files else {}
    if state.get("fingerprint") != own:
        state = {"fingerprint": own, "status": None, "expires_at": None}
    _status.update(state)
    if state["status"] == "REJECTED":
        return  # until the key changes

    url = f"{settings.CENTRAL_HUB_API_URL}/trust/fl-enrolment"
    reply = None
    if state["status"] is not None:
        response = await client.get(url, headers=headers)
        if response.status_code == 200:
            reply = response.json()
        elif response.status_code != 404:
            logger.warning(f"Unexpected status {response.status_code} reading the FL enrolment")
            return

    staged = files.get(material_name + _NEXT)
    staged_fingerprint = fingerprint(staged) if staged else None
    if reply is None or reply["fingerprint"] not in {own, staged_fingerprint}:
        if _announced != own:
            logger.info(f"FL enrolment requested, fingerprint {own}")
            _announced = own
        reply = await _post(client, url, headers, {"fl_backend": backend, "public_material": material.decode()})
        if reply is None:
            return

    if reply["fingerprint"] == own:
        if await _record(store, files, backend, own, reply) and backend == "nvflare":
            await _renew(client, url, headers, store, files, reply)
    elif reply["fingerprint"] == staged_fingerprint:
        await _swap(store, files, reply)


async def tick(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    """Advance the enrolment by one step; a no-op with ``FL_ENROLMENT`` off or within a minute of the last one.

    Never raises: the task poll that calls it must not stop for an enrolment fault.

    Args:
        client (httpx.AsyncClient): The poll loop's HTTP client.
        headers (dict[str, str]): The trust's hub authentication headers.
    """
    global _next_tick  # noqa: PLW0603
    if not get_settings().FL_ENROLMENT or time.monotonic() < _next_tick:
        return
    _next_tick = time.monotonic() + TICK_SECONDS
    try:
        await _run(client, headers)
    except Exception as e:
        logger.error(f"FL enrolment: {type(e).__name__}: {e}")
