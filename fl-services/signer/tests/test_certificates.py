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

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.x509.verification import PolicyBuilder, Store

from fl_signer.backends import FileKey
from fl_signer.certificates import Authority, fingerprint
from tests.conftest import new_key


def test_root_is_a_function_of_the_key(backend):
    root = Authority("net-1", backend).root()
    again = Authority("net-1", backend).root()
    spki = backend.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    assert root.public_bytes(serialization.Encoding.DER) == again.public_bytes(serialization.Encoding.DER)
    assert root.subject.rfc4514_string() == "CN=net-1"
    assert root.issuer == root.subject
    assert root.serial_number == int.from_bytes(hashlib.sha256(spki).digest()[:8])
    assert root.not_valid_before_utc == datetime(2026, 1, 1, tzinfo=UTC)
    assert root.not_valid_after_utc == datetime(2046, 1, 1, tzinfo=UTC)
    assert root.signature_algorithm_oid == x509.SignatureAlgorithmOID.RSA_WITH_SHA256
    constraints = root.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.critical
    assert constraints.value.ca
    assert constraints.value.path_length == 0
    assert root.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    root.verify_directly_issued_by(root)


def test_leaf_fields(backend):
    ca = Authority("net-1", backend)
    key = new_key().public_key()

    before = datetime.now(UTC)
    leaf = ca.issue(key, "Trust_3", "AICentre", "client", 90)

    assert leaf.subject.rfc4514_string() == "O=AICentre,CN=Trust_3"
    assert [a.oid for a in leaf.subject] == [NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME]
    assert leaf.issuer == ca.root().subject
    assert leaf.public_key().public_numbers() == key.public_numbers()
    assert timedelta(days=90) - timedelta(seconds=5) < leaf.not_valid_after_utc - before <= timedelta(days=90)
    assert leaf.not_valid_before_utc < before
    assert leaf.signature_algorithm_oid == x509.SignatureAlgorithmOID.RSA_WITH_SHA256

    ext = leaf.extensions
    assert len(ext) == 6
    ski = ext.get_extension_for_class(x509.SubjectKeyIdentifier).value
    assert ski == x509.SubjectKeyIdentifier.from_public_key(key)
    assert ext.get_extension_for_class(
        x509.AuthorityKeyIdentifier
    ).value == x509.AuthorityKeyIdentifier.from_issuer_public_key(backend.public_key())
    constraints = ext.get_extension_for_class(x509.BasicConstraints)
    assert constraints.critical
    assert not constraints.value.ca
    usage = ext.get_extension_for_class(x509.KeyUsage)
    assert usage.critical
    assert usage.value.digital_signature
    assert usage.value.key_encipherment
    assert not usage.value.key_cert_sign
    assert not usage.value.crl_sign
    assert list(ext.get_extension_for_class(x509.ExtendedKeyUsage).value) == [
        ExtendedKeyUsageOID.CLIENT_AUTH,
        ExtendedKeyUsageOID.SERVER_AUTH,
    ]
    san = ext.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["Trust_3"]


def test_an_admin_role_goes_into_unstructured_name_and_other_roles_do_not(backend):
    ca = Authority("net-1", backend)
    admin = ca.issue(new_key().public_key(), "admin@nvidia.com", "AICentre", "project_admin", 365)
    server = ca.issue(new_key().public_key(), "fl-server-net-1", "AICentre", "server", 365)

    assert admin.subject.get_attributes_for_oid(NameOID.UNSTRUCTURED_NAME)[0].value == "project_admin"
    assert not server.subject.get_attributes_for_oid(NameOID.UNSTRUCTURED_NAME)


def test_extra_dns_names_follow_the_name_once_each(backend):
    leaf = Authority("net-1", backend).issue(
        new_key().public_key(), "fl-server-net-1", "AICentre", "server", 365, ("fl.example.org", "fl-server-net-1")
    )
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["fl-server-net-1", "fl.example.org"]


def test_serials_differ(backend):
    ca = Authority("net-1", backend)
    key = new_key().public_key()
    assert ca.issue(key, "Trust_1", "AICentre", "client", 90).serial_number != (
        ca.issue(key, "Trust_1", "AICentre", "client", 90).serial_number
    )


def test_the_chain_verifies_as_a_tls_server_and_client(backend):
    """Path validation by ``cryptography`` itself, with no OpenSSL command line in the way."""
    ca = Authority("net-1", backend)
    leaf = ca.issue(new_key().public_key(), "fl.example.org", "AICentre", "server", 365)
    builder = PolicyBuilder().store(Store([ca.root()])).time(datetime.now(UTC))

    chain = builder.build_server_verifier(x509.DNSName("fl.example.org")).verify(leaf, [])
    assert chain == [leaf, ca.root()]
    assert builder.build_client_verifier().verify(leaf, []).chain == [leaf, ca.root()]


def test_a_certificate_from_another_root_does_not_verify(backend, tmp_path):
    other = Authority("net-1", FileKey(tmp_path / "net-1.key", bits=2048))
    leaf = other.issue(new_key().public_key(), "Trust_1", "AICentre", "client", 90)
    with pytest.raises(InvalidSignature):
        leaf.verify_directly_issued_by(Authority("net-1", backend).root())


def test_fingerprint_is_the_contract_format(backend):
    value = fingerprint(backend.public_key())
    assert value.startswith("SHA256:")
    assert len(value) == len("SHA256:") + 43
    assert "=" not in value
