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

"""The root keys. A backend can name its public key and sign a digest, and nothing else."""

import os
import re
from pathlib import Path
from typing import Any, Protocol

import boto3
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from fl_signer.config import Settings

_NET = re.compile(r"net-[0-9]{1,4}")


class KeyBackend(Protocol):
    """One FL network's root key."""

    def public_key(self) -> rsa.RSAPublicKey:
        """The root's public key."""
        ...

    def sign_digest(self, sha256_digest: bytes) -> bytes:
        """RSASSA-PKCS1-v1_5 signature over a SHA-256 digest."""
        ...


class KmsKey:
    """A root key held in AWS KMS: this process can ask for signatures and never sees the key."""

    def __init__(self, client: Any, key_id: str) -> None:
        self._client = client
        self._key_id = key_id
        self._public: rsa.RSAPublicKey | None = None

    def public_key(self) -> rsa.RSAPublicKey:
        if self._public is None:
            key = serialization.load_der_public_key(self._client.get_public_key(KeyId=self._key_id)["PublicKey"])
            if not isinstance(key, rsa.RSAPublicKey):
                raise ValueError("the KMS key is not an RSA key")
            self._public = key
        return self._public

    def sign_digest(self, sha256_digest: bytes) -> bytes:
        return self._client.sign(
            KeyId=self._key_id,
            Message=sha256_digest,
            MessageType="DIGEST",
            SigningAlgorithm="RSASSA_PKCS1_V1_5_SHA_256",
        )["Signature"]


class FileKey:
    """A root key in a file, made on first use. Development only (``Settings`` refuses it elsewhere)."""

    def __init__(self, path: Path, bits: int = 4096) -> None:
        self._path = path
        self._bits = bits
        self._key: rsa.RSAPrivateKey | None = None

    def _load(self) -> rsa.RSAPrivateKey:
        if self._key is None:
            if not self._path.exists():
                pem = rsa.generate_private_key(public_exponent=65537, key_size=self._bits).private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
                # O_EXCL: a second worker that lost the race reads the winner's key below.
                try:
                    fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    pass
                else:
                    with os.fdopen(fd, "wb") as f:
                        f.write(pem)
            key = serialization.load_pem_private_key(self._path.read_bytes(), password=None)
            if not isinstance(key, rsa.RSAPrivateKey):
                raise ValueError(f"{self._path.name} is not an RSA key")
            self._key = key
        return self._key

    def public_key(self) -> rsa.RSAPublicKey:
        return self._load().public_key()

    def sign_digest(self, sha256_digest: bytes) -> bytes:
        return self._load().sign(sha256_digest, padding.PKCS1v15(), Prehashed(hashes.SHA256()))


def build_backends(settings: Settings) -> dict[str, KeyBackend]:
    """One backend per FL network the settings name.

    Raises:
        ValueError: A net name that is not ``net-<N>`` (it becomes a file name and a certificate subject).
    """
    backends: dict[str, KeyBackend]
    if settings.SIGNER_KEY_BACKEND == "kms":
        client = boto3.client("kms")
        backends = {net: KmsKey(client, key_id) for net, key_id in settings.SIGNER_KMS_KEY_IDS.items()}
    else:
        assert settings.SIGNER_KEY_DIR is not None  # Settings checked it
        backends = {net: FileKey(settings.SIGNER_KEY_DIR / f"{net}.key") for net in settings.SIGNER_NETS}
    for net in backends:
        if not _NET.fullmatch(net):
            raise ValueError(f"not an FL network name: {net!r}")
    return backends
