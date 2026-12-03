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

import base64
import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from trust_api.services import fl_enrolment
from trust_api.services.fl_enrolment import DirStore, K8sSecretStore, fingerprint, generate_key

HEADERS = {"Authorization": "test-key"}  # pragma: allowlist secret
URL = "http://hub/api/trust/fl-enrolment"
PRIVATE = {"supernode_key", "client.key", "client.key.next"}


def _root(name: str = "net-1") -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime(2026, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2046, 1, 1, tzinfo=UTC))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


ROOT_KEY, ROOT_PEM = _root()


def _issue(csr_pem: str, days: int) -> tuple[str, str]:
    """Sign the CSR's public key with the test root, as the hub's signer would."""
    expires = datetime.now(UTC) + timedelta(days=days)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Trust_3")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "net-1")]))
        .public_key(x509.load_pem_x509_csr(csr_pem.encode()).public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(expires)
        .sign(ROOT_KEY, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode(), expires.isoformat()


class Hub:
    """The hub's two trust-facing enrolment routes, holding one request row."""

    def __init__(self) -> None:
        self.row: dict | None = None
        self.posts: list[dict] = []
        self.bodies: list[bytes] = []
        self.gets = 0
        self.post_status = 200

    def request(self, material: str, backend: str, status: str = "PENDING") -> dict:
        return {
            "id": "11111111-1111-1111-1111-111111111111",
            "status": status,
            "fl_backend": backend,
            "fl_name": "Trust_3",
            "fingerprint": fingerprint(material.encode()),
            "certificates": None,
            "root_certificates": None,
            "expires_at": None,
            "busy": False,
        }

    def approve(self, days: int = 90, busy: bool = False, material: str | None = None) -> None:
        """Approve the held row (or a row for ``material``), issuing an NVFLARE certificate for its CSR."""
        material = material or self.posts[-1]["public_material"]
        backend = self.posts[-1]["fl_backend"]
        self.row = self.request(material, backend, "APPROVED") | {"busy": busy}
        if backend == "nvflare":
            certificate, expires_at = _issue(material, days)
            self.row |= {
                "certificates": {"net-1": certificate},
                "root_certificates": {"net-1": ROOT_PEM},
                "expires_at": expires_at,
            }

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == URL
        assert request.headers["Authorization"] == "test-key"
        if request.method == "GET":
            self.gets += 1
            return httpx.Response(200, json=self.row) if self.row else httpx.Response(404)
        self.bodies.append(request.content)
        body = json.loads(request.content)
        self.posts.append(body)
        if self.post_status != 200:
            return httpx.Response(self.post_status, text="no")
        if "renewal" in body and self.renewal_valid:
            self.approve(busy=self.renewal_busy)
        elif self.row is None or self.row["fingerprint"] != fingerprint(body["public_material"].encode()):
            self.row = self.request(body["public_material"], body["fl_backend"])
        return httpx.Response(200, json=self.row)

    renewal_busy = False
    renewal_valid = True


@pytest.fixture
def hub():
    return Hub()


@pytest.fixture
def settings(tmp_path):
    values = SimpleNamespace(
        FL_ENROLMENT=True,
        FL_BACKEND="flower",
        FL_ENROLMENT_STORE="dir",
        FL_ENROLMENT_DIR=str(tmp_path / "fl-enrolment"),
        FL_ENROLMENT_SECRET_NAME=None,
        CENTRAL_HUB_API_URL="http://hub/api",
    )
    fl_enrolment.reset()
    with patch.object(fl_enrolment, "get_settings", return_value=values):
        yield values
    fl_enrolment.reset()


async def _tick(hub: Hub) -> None:
    """One tick with the minute between ticks already passed."""
    fl_enrolment._next_tick = 0.0
    async with httpx.AsyncClient(transport=httpx.MockTransport(hub.handler)) as client:
        await fl_enrolment.tick(client, HEADERS)


def _files(settings) -> dict[str, bytes]:
    root = settings.FL_ENROLMENT_DIR
    return {
        os.path.relpath(os.path.join(directory, name), root): open(os.path.join(directory, name), "rb").read()
        for directory, _, names in os.walk(root)
        for name in names
    }


def _mode(settings, name: str) -> int:
    return stat.S_IMODE(os.stat(os.path.join(settings.FL_ENROLMENT_DIR, name)).st_mode)


def _state(settings) -> dict:
    return json.loads(_files(settings)["state.json"])


# ---- fingerprint and key generation ----


def test_fingerprint_is_sha256_over_the_spki_der_unpadded():
    key, public = generate_key("flower")
    der = serialization.load_ssh_public_key(public).public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    expected = "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")
    assert fingerprint(public) == expected
    assert "=" not in expected


def test_flower_key_is_openssh_ecdsa_p384():
    key, public = generate_key("flower")
    assert key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----")  # pragma: allowlist secret
    assert public.startswith(b"ecdsa-sha2-nistp384 ")
    assert fingerprint(serialization.load_ssh_private_key(key, password=None).public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )) == fingerprint(public)  # fmt: skip


def test_nvflare_key_is_rsa_2048_with_a_csr_whose_fingerprint_is_the_keys():
    key, csr_pem = generate_key("nvflare", "Trust_3")
    private = serialization.load_pem_private_key(key, password=None)
    csr = x509.load_pem_x509_csr(csr_pem)
    assert isinstance(private, rsa.RSAPrivateKey)
    assert private.key_size == 2048
    assert csr.is_signature_valid
    assert csr.subject.rfc4514_string() == "O=AICentre,CN=Trust_3"
    ssh_line = private.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    assert fingerprint(csr_pem) == fingerprint(ssh_line)


# ---- the state machine ----


@pytest.mark.asyncio
async def test_off_does_nothing(hub, settings):
    settings.FL_ENROLMENT = False
    await _tick(hub)
    assert hub.posts == []
    assert hub.gets == 0
    assert not os.path.exists(settings.FL_ENROLMENT_DIR)
    assert fl_enrolment.current() is None


@pytest.mark.asyncio
async def test_first_tick_makes_the_key_and_asks_the_hub(hub, settings, caplog):
    with caplog.at_level("INFO"):
        await _tick(hub)

    files = _files(settings)
    assert set(files) == {"supernode_key", "supernode_key.pub", "state.json"}
    assert hub.posts == [{"fl_backend": "flower", "public_material": files["supernode_key.pub"].decode()}]
    own = fingerprint(files["supernode_key.pub"])
    assert _state(settings) == {"fingerprint": own, "status": "PENDING", "expires_at": None}
    assert fl_enrolment.current() == {"fingerprint": own, "status": "PENDING", "expires_at": None}
    assert f"FL enrolment requested, fingerprint {own}" in caplog.text
    # Flower's client reads the key through the directory's group.
    assert _mode(settings, "supernode_key") == 0o640


@pytest.mark.asyncio
async def test_a_tick_within_the_minute_does_not_call_the_hub(hub, settings):
    await _tick(hub)
    async with httpx.AsyncClient(transport=httpx.MockTransport(hub.handler)) as client:
        await fl_enrolment.tick(client, HEADERS)
    assert len(hub.posts) == 1
    assert hub.gets == 0


@pytest.mark.asyncio
async def test_pending_is_read_until_approved(hub, settings):
    await _tick(hub)
    await _tick(hub)
    assert hub.gets == 1
    assert _state(settings)["status"] == "PENDING"

    hub.approve()
    await _tick(hub)
    assert _state(settings)["status"] == "APPROVED"
    assert fl_enrolment.current()["status"] == "APPROVED"
    assert len(hub.posts) == 1


@pytest.mark.asyncio
async def test_rejected_stops_asking_until_the_key_changes(hub, settings):
    await _tick(hub)
    first = _files(settings)["supernode_key.pub"]
    hub.row["status"] = "REJECTED"
    await _tick(hub)
    assert _state(settings)["status"] == "REJECTED"

    await _tick(hub)
    await _tick(hub)
    assert (len(hub.posts), hub.gets) == (1, 1)

    os.remove(os.path.join(settings.FL_ENROLMENT_DIR, "supernode_key"))
    await _tick(hub)
    assert len(hub.posts) == 2
    assert _files(settings)["supernode_key.pub"] != first
    assert _state(settings)["status"] == "PENDING"


@pytest.mark.asyncio
async def test_a_request_the_hub_no_longer_holds_is_sent_again(hub, settings):
    await _tick(hub)
    hub.row = None  # revoked, or the hub lost it
    await _tick(hub)
    assert len(hub.posts) == 2
    assert hub.posts[0] == hub.posts[1]


@pytest.mark.asyncio
async def test_a_refused_request_is_retried_and_never_raises(hub, settings):
    hub.post_status = 409
    await _tick(hub)
    assert "state.json" not in _files(settings)
    assert fl_enrolment.current()["status"] is None
    assert fl_enrolment.current()["fingerprint"] == fingerprint(_files(settings)["supernode_key.pub"])

    hub.post_status = 200
    await _tick(hub)
    assert _state(settings)["status"] == "PENDING"
    # The key made for the refused request is the one enrolled.
    assert hub.posts[0] == hub.posts[1]


@pytest.mark.asyncio
async def test_a_failing_store_or_hub_does_not_raise(hub, settings, caplog):
    def boom(request):
        raise httpx.ConnectError("hub down")

    hub.handler = boom
    await _tick(hub)
    assert "FL enrolment: ConnectError" in caplog.text

    settings.FL_ENROLMENT_STORE = "k8s-secret"  # no Secret name
    await _tick(hub)
    assert "FL_ENROLMENT_SECRET_NAME" in caplog.text


@pytest.mark.asyncio
async def test_nvflare_approval_writes_the_certificate_and_root_per_net(hub, settings):
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    assert set(_files(settings)) == {"client.key", "client.csr", "state.json"}
    assert _mode(settings, "client.key") == 0o600

    hub.approve()
    await _tick(hub)
    files = _files(settings)
    assert files["net-1/client.crt"].decode() == hub.row["certificates"]["net-1"]
    assert files["net-1/rootCA.pem"].decode() == ROOT_PEM
    assert _mode(settings, "net-1/client.crt") == 0o600
    assert _state(settings) == {
        "fingerprint": fingerprint(files["client.csr"]),
        "status": "APPROVED",
        "expires_at": hub.row["expires_at"],
    }
    assert len(hub.posts) == 1  # 90 days left: no renewal


@pytest.mark.asyncio
async def test_a_root_that_differs_from_the_pinned_one_is_refused(hub, settings, caplog):
    settings.FL_BACKEND = "nvflare"
    pinned = _root()[1].encode()
    os.makedirs(os.path.join(settings.FL_ENROLMENT_DIR, "net-1"))
    with open(os.path.join(settings.FL_ENROLMENT_DIR, "net-1", "rootCA.pem"), "wb") as f:
        f.write(pinned)
    await _tick(hub)
    hub.approve()
    await _tick(hub)

    files = _files(settings)
    assert "net-1/client.crt" not in files
    assert files["net-1/rootCA.pem"] == pinned
    assert _state(settings)["status"] == "PENDING"
    assert "not the one pinned" in caplog.text


@pytest.mark.asyncio
async def test_the_pinned_root_survives_a_new_key_and_accepts_the_same_root(hub, settings):
    settings.FL_BACKEND = "nvflare"
    os.makedirs(os.path.join(settings.FL_ENROLMENT_DIR, "net-1"))
    # The kit's copy, with other line endings: the same certificate.
    with open(os.path.join(settings.FL_ENROLMENT_DIR, "net-1", "rootCA.pem"), "wb") as f:
        f.write(ROOT_PEM.replace("\n", "\r\n").encode())
    await _tick(hub)
    hub.approve()
    await _tick(hub)
    assert "net-1/client.crt" in _files(settings)
    assert _state(settings)["status"] == "APPROVED"


@pytest.mark.asyncio
async def test_a_new_key_voids_what_the_old_one_was_issued(hub, settings):
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    hub.approve()
    await _tick(hub)
    os.remove(os.path.join(settings.FL_ENROLMENT_DIR, "client.key"))

    await _tick(hub)
    files = _files(settings)
    # The fl-client must not find the old certificate beside the new key.
    assert set(files) == {"client.key", "client.csr", "state.json", "net-1/rootCA.pem"}
    assert _state(settings)["status"] == "PENDING"


# ---- NVFLARE renewal ----


async def _approved_and_due(hub: Hub, settings) -> dict[str, bytes]:
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    hub.approve(days=10)
    return _files(settings)


@pytest.mark.asyncio
async def test_renewal_is_staged_and_proved_with_the_current_key(hub, settings):
    hub.renewal_busy = True
    before = await _approved_and_due(hub, settings)
    await _tick(hub)

    files = _files(settings)
    renewal = hub.posts[1]
    assert renewal["public_material"] == files["client.csr.next"].decode()
    assert renewal["renewal"]["certificates"] == {"net-1": files["net-1/client.crt"].decode()}
    current_key = serialization.load_pem_private_key(before["client.key"], password=None)
    current_key.public_key().verify(  # raises unless the CURRENT key signed the new CSR's bytes
        base64.b64decode(renewal["renewal"]["signature"]),
        files["client.csr.next"],
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    assert x509.load_pem_x509_csr(files["client.csr.next"]).subject.rfc4514_string() == "O=AICentre,CN=Trust_3"
    assert _mode(settings, "client.key.next") == 0o600


@pytest.mark.asyncio
async def test_a_busy_trust_keeps_the_staged_pair_and_swaps_when_free(hub, settings):
    hub.renewal_busy = True
    before = await _approved_and_due(hub, settings)
    await _tick(hub)
    staged = _files(settings)
    old_certificate = staged["net-1/client.crt"]
    assert staged["client.key"] == before["client.key"]
    assert _state(settings)["fingerprint"] == fingerprint(before["client.csr"])

    await _tick(hub)  # still busy
    assert _files(settings) == staged

    hub.row["busy"] = False
    await _tick(hub)
    files = _files(settings)
    assert files["client.key"] == staged["client.key.next"]
    assert files["client.csr"] == staged["client.csr.next"]
    assert files["net-1/client.crt"].decode() == hub.row["certificates"]["net-1"]
    assert files["net-1/client.crt"] != old_certificate
    assert "client.key.next" not in files
    assert "client.csr.next" not in files
    assert _state(settings) == {
        "fingerprint": fingerprint(staged["client.csr.next"]),
        "status": "APPROVED",
        "expires_at": hub.row["expires_at"],
    }
    assert len(hub.posts) == 2  # the renewal was asked once


@pytest.mark.asyncio
async def test_renewal_swaps_at_once_when_not_busy(hub, settings):
    before = await _approved_and_due(hub, settings)
    await _tick(hub)
    files = _files(settings)
    assert files["client.key"] != before["client.key"]
    assert "client.key.next" not in files
    certificate = x509.load_pem_x509_certificate(files["net-1/client.crt"])
    new_key = serialization.load_pem_private_key(files["client.key"], password=None)
    assert certificate.public_key().public_numbers() == new_key.public_key().public_numbers()


@pytest.mark.asyncio
async def test_a_refused_renewal_is_asked_at_most_once_a_day(hub, settings):
    await _approved_and_due(hub, settings)
    hub.post_status = 503
    await _tick(hub)
    staged = _files(settings)
    await _tick(hub)
    assert len(hub.posts) == 2

    fl_enrolment._renewal_asked -= fl_enrolment.RENEW_RETRY_SECONDS
    await _tick(hub)
    assert len(hub.posts) == 3
    # The same staged pair is offered again.
    assert hub.posts[2]["public_material"] == staged["client.csr.next"].decode()


@pytest.mark.asyncio
async def test_an_invalid_renewal_waits_for_the_admin_and_keeps_the_current_credential(hub, settings):
    """The hub treats a renewal it cannot verify as a first enrolment: PENDING until an admin approves."""
    hub.renewal_valid = False
    before = await _approved_and_due(hub, settings)
    await _tick(hub)
    staged = _files(settings)
    assert hub.row["status"] == "PENDING"
    assert staged["client.key"] == before["client.key"]
    assert _state(settings)["status"] == "APPROVED"

    await _tick(hub)
    assert _files(settings) == staged
    assert len(hub.posts) == 2

    hub.approve()
    await _tick(hub)
    assert _files(settings)["client.key"] == staged["client.key.next"]
    assert _state(settings)["fingerprint"] == fingerprint(staged["client.csr.next"])


@pytest.mark.asyncio
async def test_a_rejected_renewal_drops_the_staged_pair(hub, settings):
    hub.renewal_valid = False
    before = await _approved_and_due(hub, settings)
    await _tick(hub)
    hub.row["status"] = "REJECTED"
    await _tick(hub)
    files = _files(settings)
    assert "client.key.next" not in files
    assert files["client.key"] == before["client.key"]


# ---- the private key never leaves ----


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["flower", "nvflare"])
async def test_no_request_carries_private_key_material(hub, settings, backend, caplog):
    settings.FL_BACKEND = backend
    hub.renewal_busy = True
    keys = set()
    with caplog.at_level("DEBUG"):
        for _ in range(3):
            await _tick(hub)
            keys |= {content for name, content in _files(settings).items() if name in PRIVATE}
            if len(hub.posts) == 1:
                hub.approve(days=10)

    assert len(hub.bodies) == (2 if backend == "nvflare" else 1)
    assert len(keys) == (2 if backend == "nvflare" else 1)
    for body in hub.bodies:
        assert b"PRIVATE KEY" not in body
        assert set(json.loads(body)) <= {"fl_backend", "public_material", "renewal"}
        for key in keys:
            # The base64 body of the key, without its PEM armour.
            assert key.splitlines()[1] not in body
    assert "PRIVATE KEY" not in caplog.text


# ---- the directory store ----


@pytest.mark.asyncio
async def test_dir_store_round_trips_nested_names_with_the_given_mode(tmp_path):
    store = DirStore(tmp_path / "store", 0o600)
    await store.save({"client.key": b"k", "net-1/client.crt": b"c"})
    assert await store.load() == {"client.key": b"k", "net-1/client.crt": b"c"}
    assert stat.S_IMODE((tmp_path / "store" / "net-1" / "client.crt").stat().st_mode) == 0o600

    await store.save({"client.key": None, "client.csr": None})
    assert await store.load() == {"net-1/client.crt": b"c"}


@pytest.mark.asyncio
async def test_dir_store_renames_only_fully_written_files(tmp_path):
    """Every file of a change is complete on disk before the first one takes its name."""
    store = DirStore(tmp_path, 0o600)
    await store.save({"client.key": b"old-key", "net-1/client.crt": b"old-cert"})
    seen = []
    real_replace = os.replace

    def replace(tmp, path):
        temporaries = sorted(p.read_bytes() for p in tmp_path.rglob(".tmp-*"))
        seen.append((temporaries, (tmp_path / "client.key").read_bytes()))
        real_replace(tmp, path)

    with patch("trust_api.services.fl_enrolment.os.replace", side_effect=replace):
        await store.save({"client.key": b"new-key", "net-1/client.crt": b"new-cert"})

    assert seen[0] == ([b"new-cert", b"new-key"], b"old-key")
    assert await store.load() == {"client.key": b"new-key", "net-1/client.crt": b"new-cert"}


@pytest.mark.asyncio
async def test_dir_store_leaves_the_old_credential_when_a_write_fails(tmp_path):
    store = DirStore(tmp_path, 0o600)
    await store.save({"client.key": b"old-key", "net-1/client.crt": b"old-cert"})

    with patch("trust_api.services.fl_enrolment.os.fsync", side_effect=[None, OSError("disk full")]):
        with pytest.raises(OSError, match="disk full"):
            await store.save({"client.key": b"new-key", "net-1/client.crt": b"new-cert"})

    assert await store.load() == {"client.key": b"old-key", "net-1/client.crt": b"old-cert"}
    assert list(tmp_path.rglob(".tmp-*")) == []


@pytest.mark.asyncio
async def test_dir_store_names_the_certificate_last(tmp_path):
    """The fl-client restarts on a changed client.crt: by then the key beside it is the new one."""
    order = []
    real_replace = os.replace

    def replace(tmp, path):
        order.append(path.relative_to(tmp_path).as_posix())
        real_replace(tmp, path)

    with patch("trust_api.services.fl_enrolment.os.replace", side_effect=replace):
        await DirStore(tmp_path, 0o600).save(
            {
                "net-1/client.crt": b"c1",
                "net-2/client.crt": b"c2",
                "client.key": b"k",
                "net-1/rootCA.pem": b"r",
                "state.json": b"{}",
            }
        )

    assert order == ["client.key", "net-1/rootCA.pem", "state.json", "net-1/client.crt", "net-2/client.crt"]


@pytest.mark.asyncio
async def test_dir_store_writes_where_modes_cannot_be_set(tmp_path, caplog):
    """A Snowflake stage volume refuses chmod: the credential is still written, and it is said once."""
    DirStore._chmod_failure_logged = False
    with (
        patch("trust_api.services.fl_enrolment.os.fchmod", side_effect=OSError("not supported")),
        caplog.at_level("DEBUG"),
    ):
        store = DirStore(tmp_path, 0o600)
        await store.save({"client.key": b"k", "net-1/client.crt": b"c"})
        await store.save({"state.json": b"{}"})

    assert await store.load() == {"client.key": b"k", "net-1/client.crt": b"c", "state.json": b"{}"}
    assert caplog.text.count("cannot set the mode") == 1
    DirStore._chmod_failure_logged = False


@pytest.mark.asyncio
async def test_a_renewal_swap_names_the_new_key_before_its_certificate(hub, settings):
    await _approved_and_due(hub, settings)
    order = []
    real_replace = os.replace

    def replace(tmp, path):
        order.append(os.path.relpath(path, settings.FL_ENROLMENT_DIR))
        real_replace(tmp, path)

    with patch("trust_api.services.fl_enrolment.os.replace", side_effect=replace):
        await _tick(hub)  # writes the first approval, stages the renewal and swaps it in

    assert order[-4:] == ["client.key", "client.csr", "state.json", "net-1/client.crt"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    ["../escape", "/etc/passwd", "net-1/../../escape", "net-x/client.crt", "net-1/sub/client.crt", "other", ""],
)
async def test_stores_refuse_any_name_that_is_not_a_credential_file(tmp_path, service_account, name):
    store_dir = tmp_path / "store"
    store_dir.mkdir()
    for change in ({name: b"x"}, {name: None}):
        with pytest.raises(ValueError, match="not a credential file"):
            await DirStore(store_dir, 0o600).save({"client.key": b"k", **change})
        with pytest.raises(ValueError, match="not a credential file"):
            await _k8s(service_account, lambda request: pytest.fail("the API was called")).save(change)
    assert list(tmp_path.rglob("escape")) == []
    assert await DirStore(store_dir, 0o600).load() == {}


@pytest.mark.asyncio
async def test_dir_store_refuses_a_path_that_leaves_the_store_through_a_symlink(tmp_path):
    store_dir, outside = tmp_path / "store", tmp_path / "outside"
    store_dir.mkdir()
    outside.mkdir()
    (store_dir / "net-1").symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        await DirStore(store_dir, 0o600).save({"client.key": b"k", "net-1/client.crt": b"c"})
    assert list(outside.iterdir()) == []
    assert not (store_dir / "client.key").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["certificates", "root_certificates"])
@pytest.mark.parametrize("net", ["../../etc", "net-1/../..", "/abs", "net-", "net-1__x", "NET-1"])
async def test_a_reply_naming_a_net_that_is_not_net_n_is_refused_whole(hub, settings, caplog, field, net):
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    hub.approve()
    hub.row[field][net] = hub.row[field]["net-1"]
    before = _files(settings)
    await _tick(hub)

    assert _files(settings) == before  # not even net-1's certificate
    assert _state(settings)["status"] == "PENDING"
    assert "not net-<N>" in caplog.text


@pytest.mark.asyncio
async def test_a_root_holding_two_certificates_is_refused_whole(hub, settings, caplog):
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    hub.approve()
    hub.row["root_certificates"]["net-1"] *= 2
    before = _files(settings)
    await _tick(hub)

    assert _files(settings) == before
    assert _state(settings)["status"] == "PENDING"
    assert "not one certificate" in caplog.text


@pytest.mark.asyncio
async def test_a_root_taken_from_the_hub_is_said_once_and_never_replaced(hub, settings, caplog):
    """Nothing pinned (the Helm Secret starts empty): the hub's root is written, with a warning, and is then the pin."""
    settings.FL_BACKEND = "nvflare"
    await _tick(hub)
    hub.approve()
    with caplog.at_level("WARNING"):
        await _tick(hub)
        await _tick(hub)
    warning = "FL root certificate for net-1 taken from the hub: no root was pinned from the kit"
    assert caplog.text.count(warning) == 1
    files = _files(settings)
    assert files["net-1/rootCA.pem"].decode() == ROOT_PEM

    # The hub later names another root, with a certificate to match: neither is written.
    hub.row["root_certificates"]["net-1"] = _root()[1]
    hub.row["certificates"]["net-1"] = _issue(files["client.csr"].decode(), 60)[0]
    await _tick(hub)
    assert _files(settings) == files
    assert "not the one pinned" in caplog.text


@pytest.mark.asyncio
async def test_a_pinned_root_is_not_announced_as_taken_from_the_hub(hub, settings, caplog):
    settings.FL_BACKEND = "nvflare"
    os.makedirs(os.path.join(settings.FL_ENROLMENT_DIR, "net-1"))
    with open(os.path.join(settings.FL_ENROLMENT_DIR, "net-1", "rootCA.pem"), "w") as f:
        f.write(ROOT_PEM)
    await _tick(hub)
    hub.approve()
    await _tick(hub)
    assert "taken from the hub" not in caplog.text
    assert _state(settings)["status"] == "APPROVED"


@pytest.mark.asyncio
async def test_a_new_key_leaves_files_that_are_not_the_credentials(hub, settings):
    await _tick(hub)
    stray = os.path.join(settings.FL_ENROLMENT_DIR, "README")
    with open(stray, "w") as f:
        f.write("operator note")
    os.remove(os.path.join(settings.FL_ENROLMENT_DIR, "supernode_key"))
    await _tick(hub)
    assert os.path.exists(stray)
    assert _state(settings)["status"] == "PENDING"


# ---- the Kubernetes Secret store ----


@pytest.fixture
def service_account(tmp_path):
    (tmp_path / "token").write_text("sa-token\n")
    (tmp_path / "namespace").write_text("flip\n")
    (tmp_path / "ca.crt").write_text(ROOT_PEM)
    return tmp_path


def _k8s(service_account, handler) -> K8sSecretStore:
    return K8sSecretStore("flip-fl-enrolment", service_account, transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_k8s_store_reads_the_secret_with_the_service_account_token(service_account):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://kubernetes.default.svc/api/v1/namespaces/flip/secrets/flip-fl-enrolment"
        assert request.headers["Authorization"] == "Bearer sa-token"
        data = {"client.key": base64.b64encode(b"k").decode(), "net-1__client.crt": base64.b64encode(b"c").decode()}
        return httpx.Response(200, json={"kind": "Secret", "data": data})

    assert await _k8s(service_account, handler).load() == {"client.key": b"k", "net-1/client.crt": b"c"}


@pytest.mark.asyncio
async def test_k8s_store_reads_an_empty_secret(service_account):
    store = _k8s(service_account, lambda request: httpx.Response(200, json={"kind": "Secret"}))
    assert await store.load() == {}


@pytest.mark.asyncio
async def test_k8s_store_writes_one_merge_patch(service_account):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    await _k8s(service_account, handler).save({"client.key": b"k", "net-1/client.crt": b"c", "client.key.next": None})

    (request,) = requests
    assert request.method == "PATCH"
    assert str(request.url) == "https://kubernetes.default.svc/api/v1/namespaces/flip/secrets/flip-fl-enrolment"
    assert request.headers["Content-Type"] == "application/merge-patch+json"
    assert request.headers["Authorization"] == "Bearer sa-token"
    assert json.loads(request.content) == {
        "data": {
            "client.key": base64.b64encode(b"k").decode(),
            "net-1__client.crt": base64.b64encode(b"c").decode(),
            "client.key.next": None,
        }
    }


@pytest.mark.asyncio
async def test_k8s_store_error_does_not_echo_the_api_reply(service_account):
    store = _k8s(service_account, lambda request: httpx.Response(403, text="forbidden: secret-ish detail"))
    with pytest.raises(RuntimeError) as error:
        await store.save({"client.key": b"k"})
    assert "403" in str(error.value)
    assert "detail" not in str(error.value)


@pytest.mark.asyncio
async def test_enrolment_runs_on_the_k8s_store(hub, settings, service_account):
    """The same state machine, with the Secret as the store: approval lands as one patch."""
    settings.FL_BACKEND = "nvflare"
    settings.FL_ENROLMENT_STORE = "k8s-secret"
    settings.FL_ENROLMENT_SECRET_NAME = "flip-fl-enrolment"  # pragma: allowlist secret
    secret: dict[str, str] = {}
    patches = []

    def api(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            patches.append(json.loads(request.content)["data"])
            for key, value in patches[-1].items():
                if value is None:
                    secret.pop(key, None)
                else:
                    secret[key] = value
        return httpx.Response(200, json={"data": dict(secret)})

    store = _k8s(service_account, api)
    with patch.object(fl_enrolment, "K8sSecretStore", return_value=store):
        await _tick(hub)
        hub.approve()
        await _tick(hub)

    assert set(patches[-1]) == {"net-1__client.crt", "net-1__rootCA.pem", "state.json"}
    assert json.loads(base64.b64decode(secret["state.json"]))["status"] == "APPROVED"
    assert not os.path.exists(settings.FL_ENROLMENT_DIR)
