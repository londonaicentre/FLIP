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

import stat

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from pydantic import ValidationError

from fl_signer import backends
from fl_signer.backends import FileKey, KmsKey, build_backends
from fl_signer.certificates import Authority
from fl_signer.config import Settings
from tests.conftest import new_key

OIDC = {"SIGNER_OIDC_ISSUER": "https://issuer.example", "SIGNER_OIDC_AUDIENCE": "flip-api"}


class FakeKms:
    """Stands in for the boto3 KMS client. Any call but the two the signer may make fails the test."""

    def __init__(self, key=None) -> None:
        self._key = key or new_key()
        self.calls: list[tuple[str, dict]] = []

    def __getattr__(self, name):
        raise AssertionError(f"the signer called kms:{name}")

    def get_public_key(self, **kwargs):
        self.calls.append(("get_public_key", kwargs))
        der = self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return {"PublicKey": der}

    def sign(self, **kwargs):
        self.calls.append(("sign", kwargs))
        return {"Signature": self._key.sign(kwargs["Message"], padding.PKCS1v15(), Prehashed(hashes.SHA256()))}


def test_kms_backend_only_reads_the_public_key_and_signs_digests():
    kms = FakeKms()
    ca = Authority("net-1", KmsKey(kms, "arn:aws:kms:eu-west-2:000000000000:key/abc"))

    root = ca.root()
    leaf = ca.issue(new_key().public_key(), "Trust_1", "AICentre", "client", 90)

    leaf.verify_directly_issued_by(root)
    assert {name for name, _ in kms.calls} == {"get_public_key", "sign"}
    assert [name for name, _ in kms.calls].count("get_public_key") == 1
    signs = [kwargs for name, kwargs in kms.calls if name == "sign"]
    assert len(signs) == 2
    for kwargs in signs:
        assert kwargs["KeyId"] == "arn:aws:kms:eu-west-2:000000000000:key/abc"
        assert kwargs["MessageType"] == "DIGEST"
        assert kwargs["SigningAlgorithm"] == "RSASSA_PKCS1_V1_5_SHA_256"
        assert len(kwargs["Message"]) == 32


def test_kms_backend_refuses_a_key_that_is_not_rsa():
    with pytest.raises(ValueError, match="not an RSA key"):
        KmsKey(FakeKms(ec.generate_private_key(ec.SECP384R1())), "k").public_key()


def test_file_backend_makes_a_4096_bit_owner_only_key_once(tmp_path):
    path = tmp_path / "net-1.key"

    first = FileKey(path).public_key()

    assert first.key_size == 4096
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert FileKey(path).public_key().public_numbers() == first.public_numbers()


def test_file_backend_signs_a_digest(backend):
    digest = hashes.Hash(hashes.SHA256())
    digest.update(b"tbs")
    signature = backend.sign_digest(digest.finalize())
    backend.public_key().verify(signature, b"tbs", padding.PKCS1v15(), hashes.SHA256())


@pytest.mark.parametrize("env", ["production", "staging"])
def test_file_backend_refuses_to_start_outside_development(tmp_path, env):
    with pytest.raises(ValidationError, match="development only"):
        Settings(ENV=env, SIGNER_KEY_BACKEND="file", SIGNER_KEY_DIR=tmp_path, **OIDC)


def test_env_defaults_to_production(tmp_path, monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    with pytest.raises(ValidationError, match="development only"):
        Settings(SIGNER_KEY_BACKEND="file", SIGNER_KEY_DIR=tmp_path, **OIDC)


def test_file_backend_needs_a_directory():
    with pytest.raises(ValidationError, match="SIGNER_KEY_DIR"):
        Settings(ENV="development", SIGNER_KEY_BACKEND="file", **OIDC)


def test_kms_backend_needs_key_ids():
    with pytest.raises(ValidationError, match="SIGNER_KMS_KEY_IDS"):
        Settings(SIGNER_KEY_BACKEND="kms", **OIDC)


def test_settings_read_the_documented_environment(monkeypatch):
    monkeypatch.setenv("SIGNER_KEY_BACKEND", "kms")
    monkeypatch.setenv("SIGNER_KMS_KEY_IDS", '{"net-1": "alias/flip-fl-root-net-1"}')
    monkeypatch.setenv("SIGNER_OIDC_ISSUER", "https://issuer.example")
    monkeypatch.setenv("SIGNER_OIDC_AUDIENCE", "client-id")
    monkeypatch.setenv("SIGNER_APPROVER_SUBJECTS", '["a", "b"]')
    monkeypatch.setenv("SIGNER_HUB_APPROVER_SUBJECTS", '["c"]')

    settings = Settings()

    assert settings.SIGNER_KMS_KEY_IDS == {"net-1": "alias/flip-fl-root-net-1"}
    assert settings.SIGNER_APPROVER_SUBJECTS == ["a", "b"]
    assert settings.SIGNER_HUB_APPROVER_SUBJECTS == ["c"]


def test_build_backends_makes_one_kms_backend_per_net(monkeypatch):
    kms = FakeKms()
    monkeypatch.setattr(backends.boto3, "client", lambda service: kms if service == "kms" else None)
    settings = Settings(SIGNER_KEY_BACKEND="kms", SIGNER_KMS_KEY_IDS={"net-1": "k1", "net-2": "k2"}, **OIDC)

    built = build_backends(settings)

    assert sorted(built) == ["net-1", "net-2"]
    built["net-2"].public_key()
    assert kms.calls == [("get_public_key", {"KeyId": "k2"})]


def test_build_backends_makes_one_file_backend_per_net(tmp_path):
    settings = Settings(
        ENV="development", SIGNER_KEY_BACKEND="file", SIGNER_KEY_DIR=tmp_path, SIGNER_NETS=["net-1", "net-2"], **OIDC
    )
    assert sorted(build_backends(settings)) == ["net-1", "net-2"]
    assert not list(tmp_path.iterdir()), "a key is made on first use, not at start"


@pytest.mark.parametrize("net", ["../net-1", "net-1/x", "prod", ""])
def test_build_backends_refuses_a_net_name_that_is_not_a_net(tmp_path, net):
    settings = Settings(
        ENV="development", SIGNER_KEY_BACKEND="file", SIGNER_KEY_DIR=tmp_path, SIGNER_NETS=[net], **OIDC
    )
    with pytest.raises(ValueError, match="not an FL network name"):
        build_backends(settings)


def test_the_backend_interface_is_two_operations():
    for cls in (KmsKey, FileKey):
        assert {n for n in vars(cls) if not n.startswith("_")} == {"public_key", "sign_digest"}
