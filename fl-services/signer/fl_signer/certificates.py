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

"""Building and signing certificates with a key this process cannot read.

``cryptography`` only signs with a private key object, so a certificate is first laid out by signing
with a throwaway key of the root key's size, and that signature is then replaced by the backend's
over the same to-be-signed bytes. Same algorithm and same length, so nothing else in the DER moves.
"""

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from fl_signer.backends import KeyBackend

ROOT_NOT_BEFORE = datetime(2026, 1, 1, tzinfo=UTC)
ROOT_NOT_AFTER = datetime(2046, 1, 1, tzinfo=UTC)
RENEWAL_DAYS = 90
# Roles NVFLARE reads from the subject's unstructuredName; a server or client certificate has none.
ADMIN_ROLES = ("project_admin",)


class Refusal(Exception):
    """A request the signer will not serve; the app answers ``status_code`` with ``detail``."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _spki(public_key: rsa.RSAPublicKey) -> bytes:
    return public_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def fingerprint(public_key: rsa.RSAPublicKey) -> str:
    """``SHA256:`` + unpadded base64 of SHA-256 over the DER SubjectPublicKeyInfo (the FLIP#1851 contract)."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(_spki(public_key)).digest()).decode().rstrip("=")


def pem(certificate: x509.Certificate) -> str:
    """The certificate as PEM text."""
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


@lru_cache(maxsize=4)
def _scratch_key(bits: int) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=bits)


def load_csr_key(csr_pem: str) -> rsa.RSAPublicKey:
    """The public key of a CSR whose self-signature holds. Nothing else in the CSR is used.

    Raises:
        Refusal: 400 when it is not a CSR, its signature fails, or its key is not RSA of 2048 bits or more.
    """
    try:
        csr = x509.load_pem_x509_csr(csr_pem.encode())
    except ValueError:
        raise Refusal(400, "csr is not a PEM certificate signing request") from None
    if not csr.is_signature_valid:
        raise Refusal(400, "the CSR's signature does not verify")
    key = csr.public_key()
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
        raise Refusal(400, "the CSR's key must be RSA, 2048 bits or more")
    return key


class Authority:
    """One FL network's certificate authority over a :class:`KeyBackend`."""

    def __init__(self, net: str, backend: KeyBackend) -> None:
        self.net = net
        self._backend = backend
        self._root: x509.Certificate | None = None

    def _finish(self, builder: x509.CertificateBuilder, issuer: x509.Certificate | None) -> x509.Certificate:
        """Sign ``builder`` with the backend and check the result against ``issuer`` (itself when None)."""
        draft = builder.sign(_scratch_key(self._backend.public_key().key_size), hashes.SHA256())
        der = draft.public_bytes(serialization.Encoding.DER)
        signature = self._backend.sign_digest(hashlib.sha256(draft.tbs_certificate_bytes).digest())
        if not der.endswith(draft.signature) or len(signature) != len(draft.signature):
            raise RuntimeError("the backend's signature does not fit the certificate")
        certificate = x509.load_der_x509_certificate(der[: -len(signature)] + signature)
        certificate.verify_directly_issued_by(issuer or certificate)
        return certificate

    def root(self) -> x509.Certificate:
        """The root certificate: a function of the key alone, so it is recomputed and never stored."""
        if self._root is None:
            key = self._backend.public_key()
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.net)])
            builder = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(key)
                .serial_number(int.from_bytes(hashlib.sha256(_spki(key)).digest()[:8]))
                .not_valid_before(ROOT_NOT_BEFORE)
                .not_valid_after(ROOT_NOT_AFTER)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(_key_usage(key_cert_sign=True, crl_sign=True), critical=True)
            )
            self._root = self._finish(builder, None)
        return self._root

    def issue(
        self, key: rsa.RSAPublicKey, name: str, org: str, role: str, days: int, dns_names: tuple[str, ...] = ()
    ) -> x509.Certificate:
        """A leaf certificate for ``key``.

        Args:
            key: The subject's public key, from a checked CSR.
            name: Subject CN, and the first SAN DNS name.
            org: Subject O.
            role: ``client``, ``server`` or an admin role; an admin role goes into unstructuredName.
            days: Validity from now.
            dns_names: Further SAN DNS names (a server's other host names).
        """
        root = self.root()
        subject = [x509.NameAttribute(NameOID.COMMON_NAME, name), x509.NameAttribute(NameOID.ORGANIZATION_NAME, org)]
        if role in ADMIN_ROLES:
            subject.append(x509.NameAttribute(NameOID.UNSTRUCTURED_NAME, role))
        now = datetime.now(UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name(subject))
            .issuer_name(root.subject)
            .public_key(key)
            .serial_number(x509.random_serial_number())
            # Five minutes back: a trust whose clock runs slightly behind can use it at once.
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=days))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._backend.public_key()), critical=False
            )
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(digital_signature=True, key_encipherment=True), critical=True)
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]),
                critical=False,
            )
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(n) for n in dict.fromkeys((name, *dns_names))]),
                critical=False,
            )
        )
        return self._finish(builder, root)

    def renew(self, csr_pem: str, current_pem: str, signature: bytes) -> x509.Certificate:
        """A new 90-day client certificate for the holder of a current one, with the same names.

        Args:
            csr_pem: The CSR carrying the new key.
            current_pem: The certificate being renewed.
            signature: RSASSA-PKCS1-v1_5 SHA-256 by the current private key over the CSR PEM's UTF-8 bytes.

        Raises:
            Refusal: 403 when the current certificate is not this network's, is outside its validity or
                is not a client's, or the signature fails; 400 on malformed input or an unchanged key.
        """
        try:
            current = x509.load_pem_x509_certificate(current_pem.encode())
        except ValueError:
            raise Refusal(400, "current_certificate is not a PEM certificate") from None
        try:
            current.verify_directly_issued_by(self.root())
        except (ValueError, TypeError, InvalidSignature):
            raise Refusal(403, "the current certificate was not issued by this network") from None
        if not current.not_valid_before_utc <= datetime.now(UTC) <= current.not_valid_after_utc:
            raise Refusal(403, "the current certificate is outside its validity")
        current_key = current.public_key()
        assert isinstance(current_key, rsa.RSAPublicKey)  # this root only ever signed RSA keys
        try:
            current_key.verify(signature, csr_pem.encode(), padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise Refusal(403, "the signature over the CSR does not verify with the current certificate") from None

        names = current.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        orgs = current.subject.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
        san = current.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        # Only what /issue makes is renewable: an admin role or a server's extra names need an approver again.
        if (
            len(current.subject.rdns) != 2
            or len(names) != 1
            or len(orgs) != 1
            or san.get_values_for_type(x509.DNSName) != [names[0].value]
        ):
            raise Refusal(403, "only a client certificate can be renewed")

        key = load_csr_key(csr_pem)
        if _spki(key) == _spki(current_key):
            raise Refusal(400, "the CSR must carry a new key")
        return self.issue(key, str(names[0].value), str(orgs[0].value), "client", RENEWAL_DAYS)


def _key_usage(**set_bits: bool) -> x509.KeyUsage:
    bits = dict.fromkeys(
        (
            "digital_signature",
            "content_commitment",
            "key_encipherment",
            "data_encipherment",
            "key_agreement",
            "key_cert_sign",
            "crl_sign",
        ),
        False,
    )
    return x509.KeyUsage(**(bits | set_bits), encipher_only=False, decipher_only=False)
