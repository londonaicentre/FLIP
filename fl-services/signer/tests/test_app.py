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

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import ClientError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from fl_signer.app import create_app
from fl_signer.backends import FileKey
from fl_signer.certificates import Authority, fingerprint, pem
from tests.conftest import SUBJECT, csr_pem, load, new_key, sign_csr


def issue_body(idp, key=None, **fields) -> dict:
    return {
        "net": "net-1",
        "name": "Trust_3",
        "org": "AICentre",
        "role": "client",
        "csr": csr_pem(key or new_key()),
        "approver_token": idp.token(),
    } | fields


def hub_body(idp, **fields) -> dict:
    return issue_body(idp, name="fl-server-net-1", role="server") | fields


@pytest.fixture
def enrolled(client, idp):
    """A trust holding a certificate from /issue: (its key, the certificate PEM)."""
    key = new_key()
    return key, client.post("/issue", json=issue_body(idp, key)).json()["certificate"]


def renew_body(current_key, certificate: str, new=None, **fields) -> dict:
    csr = csr_pem(new or new_key())
    return {
        "net": "net-1",
        "csr": csr,
        "current_certificate": certificate,
        "signature": sign_csr(current_key, csr),
    } | fields


def issuance_lines(caplog) -> list[dict]:
    return [json.loads(r.message) for r in caplog.records if r.name == "fl_signer"]


def test_health_needs_nothing(client):
    reply = client.get("/health")
    assert reply.status_code == 200
    assert reply.json()["status"] == "ok"


def test_roots_are_the_recomputed_root_per_net(client, backend):
    roots = client.get("/roots").json()
    assert roots == {"net-1": pem(Authority("net-1", backend).root())}


def test_issue_signs_the_csrs_key_under_the_requested_name(client, idp, backend, caplog):
    key = new_key()
    body = issue_body(idp, key)

    with caplog.at_level(logging.INFO, logger="fl_signer"):
        reply = client.post("/issue", json=body)

    assert reply.status_code == 200, reply.text
    leaf = load(reply.json()["certificate"])
    leaf.verify_directly_issued_by(load(client.get("/roots").json()["net-1"]))
    assert leaf.subject.rfc4514_string() == "O=AICentre,CN=Trust_3"  # not the CSR's "ignored"
    assert leaf.public_key().public_numbers() == key.public_key().public_numbers()
    assert reply.json()["expires_at"] == leaf.not_valid_after_utc.isoformat()
    assert leaf.not_valid_after_utc - datetime.now(UTC) <= timedelta(days=90)

    (line,) = issuance_lines(caplog)
    assert line == {
        "event": "issued",
        "net": "net-1",
        "name": "Trust_3",
        "role": "client",
        "serial": format(leaf.serial_number, "x"),
        "fingerprint": fingerprint(key.public_key()),
        "expires_at": reply.json()["expires_at"],
        "approver": SUBJECT,
    }
    assert body["approver_token"] not in caplog.text
    assert "CERTIFICATE REQUEST" not in caplog.text


def test_issue_honours_fewer_days(client, idp):
    leaf = load(client.post("/issue", json=issue_body(idp, days=7)).json()["certificate"])
    assert leaf.not_valid_after_utc - datetime.now(UTC) <= timedelta(days=7)


@pytest.mark.parametrize(
    "fields",
    [
        {"days": 91},
        {"days": 0},
        {"role": "server"},
        {"role": "project_admin"},
        {"dns_names": ["fl.example.org"]},
        {"name": "admin@nvidia.com"},
        {"name": "Trust 3"},
        {"name": "*.example.org"},
        {"org": "AICentre,CN=fl-server-net-1"},
        {"net": "../net-1"},
    ],
)
def test_issue_refuses_what_a_client_certificate_may_not_carry(client, idp, fields, caplog):
    with caplog.at_level(logging.INFO, logger="fl_signer"):
        assert client.post("/issue", json=issue_body(idp, **fields)).status_code == 422
    assert not issuance_lines(caplog)


def test_issue_refuses_an_unknown_net(client, idp):
    assert client.post("/issue", json=issue_body(idp, net="net-9")).status_code == 404


@pytest.mark.parametrize("route", ["/issue", "/issue-hub"])
def test_issuing_needs_a_valid_approver_token(client, idp, route, caplog):
    body = issue_body(idp) if route == "/issue" else hub_body(idp)
    with caplog.at_level(logging.INFO, logger="fl_signer"):
        assert client.post(route, json=body | {"approver_token": idp.token(typ="ID")}).status_code == 401
        assert client.post(route, json=body | {"approver_token": "x"}).status_code == 401
        without = {k: v for k, v in body.items() if k != "approver_token"}
        assert client.post(route, json=without).status_code == 422
    assert not issuance_lines(caplog)


def test_issuing_honours_the_approver_allowlists(settings, backend, idp):
    listed = settings.model_copy(
        update={"SIGNER_APPROVER_SUBJECTS": ["someone-else"], "SIGNER_HUB_APPROVER_SUBJECTS": ["someone-else"]}
    )
    client = TestClient(create_app(listed, {"net-1": backend}))
    assert client.post("/issue", json=issue_body(idp)).status_code == 403
    assert client.post("/issue-hub", json=hub_body(idp)).status_code == 403


def test_a_trust_approver_cannot_issue_hub_certificates(settings, backend, idp, caplog):
    listed = settings.model_copy(update={"ENV": "production", "SIGNER_APPROVER_SUBJECTS": [SUBJECT]})
    client = TestClient(create_app(listed, {"net-1": backend}))

    with caplog.at_level(logging.INFO, logger="fl_signer"):
        assert client.post("/issue", json=issue_body(idp)).status_code == 200
        reply = client.post("/issue-hub", json=hub_body(idp))

    assert reply.status_code == 403
    assert reply.json() == {"detail": "no approver is configured"}
    assert [line["role"] for line in issuance_lines(caplog) if line["event"] == "issued"] == ["client"]


def test_a_hub_approver_cannot_approve_a_trust(settings, backend, idp):
    listed = settings.model_copy(update={"ENV": "production", "SIGNER_HUB_APPROVER_SUBJECTS": [SUBJECT]})
    client = TestClient(create_app(listed, {"net-1": backend}))
    assert client.post("/issue-hub", json=hub_body(idp)).status_code == 200
    assert client.post("/issue", json=issue_body(idp)).json() == {"detail": "no approver is configured"}


def test_with_no_approver_outside_development_only_issuing_is_refused(settings, backend, idp, caplog):
    """Fail closed: any signed-in user holds a valid token, so no list means no approver. The rest still serves."""
    production = settings.model_copy(update={"ENV": "production"})
    key = new_key()
    certificate = pem(Authority("net-1", backend).issue(key.public_key(), "Trust_3", "AICentre", "client", 90))

    with caplog.at_level(logging.INFO, logger="fl_signer"):
        client = TestClient(create_app(production, {"net-1": backend}))
        issue = client.post("/issue", json=issue_body(idp))
        issue_hub = client.post("/issue-hub", json=hub_body(idp))
        assert client.get("/health").status_code == 200
        assert "BEGIN CERTIFICATE" in client.get("/roots").json()["net-1"]
        assert client.post("/renew", json=renew_body(key, certificate)).status_code == 200

    for reply in (issue, issue_hub):
        assert reply.status_code == 403
        assert reply.json() == {"detail": "no approver is configured"}
    warnings = [json.loads(r.message) for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        {"event": "no_approver", "setting": "SIGNER_APPROVER_SUBJECTS", "refusing": "/issue"},
        {"event": "no_approver", "setting": "SIGNER_HUB_APPROVER_SUBJECTS", "refusing": "/issue-hub"},
    ]
    assert [line["approver"] for line in issuance_lines(caplog) if line["event"] == "issued"] == ["renewal"]


@pytest.mark.parametrize(
    ("env", "lists", "warned"),
    [
        ("development", {}, []),
        ("production", {"SIGNER_APPROVER_SUBJECTS": ["a"], "SIGNER_HUB_APPROVER_SUBJECTS": ["b"]}, []),
        ("production", {"SIGNER_APPROVER_SUBJECTS": ["a"]}, ["SIGNER_HUB_APPROVER_SUBJECTS"]),
        ("staging", {"SIGNER_HUB_APPROVER_SUBJECTS": ["b"]}, ["SIGNER_APPROVER_SUBJECTS"]),
    ],
)
def test_start_up_warns_once_for_each_empty_list_outside_development(settings, backend, caplog, env, lists, warned):
    with caplog.at_level(logging.WARNING, logger="fl_signer"):
        create_app(settings.model_copy(update={"ENV": env} | lists), {"net-1": backend})
    assert [json.loads(r.message)["setting"] for r in caplog.records] == warned


def test_issue_refuses_a_csr_that_is_not_one_or_does_not_verify(client, idp):
    good = csr_pem(new_key())
    der = bytearray(x509.load_pem_x509_csr(good.encode()).public_bytes(serialization.Encoding.DER))
    der[-1] ^= 1
    tampered = x509.load_der_x509_csr(bytes(der)).public_bytes(serialization.Encoding.PEM).decode()

    assert client.post("/issue", json=issue_body(idp, csr="not a csr")).status_code == 400
    assert client.post("/issue", json=issue_body(idp, csr=tampered)).status_code == 400
    not_rsa = csr_pem(ec.generate_private_key(ec.SECP384R1()))
    assert client.post("/issue", json=issue_body(idp, csr=not_rsa)).status_code == 400


def test_issue_hub_issues_a_server_certificate_with_its_extra_names(client, idp, caplog):
    body = hub_body(idp, dns_names=["fl.example.org", "fl-server-net-1"])

    with caplog.at_level(logging.INFO, logger="fl_signer"):
        reply = client.post("/issue-hub", json=body)

    assert reply.status_code == 200, reply.text
    leaf = load(reply.json()["certificate"])
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["fl-server-net-1", "fl.example.org"]
    assert timedelta(days=364) < leaf.not_valid_after_utc - datetime.now(UTC) <= timedelta(days=365)
    assert not leaf.subject.get_attributes_for_oid(NameOID.UNSTRUCTURED_NAME)
    assert issuance_lines(caplog)[0]["role"] == "server"


def test_issue_hub_issues_an_admin_certificate(client, idp):
    reply = client.post("/issue-hub", json=hub_body(idp, name="admin@nvidia.com", role="project_admin"))
    assert reply.status_code == 200, reply.text
    leaf = load(reply.json()["certificate"])
    assert leaf.subject.get_attributes_for_oid(NameOID.UNSTRUCTURED_NAME)[0].value == "project_admin"


@pytest.mark.parametrize(
    "fields",
    [{"role": "client"}, {"days": 366}, {"dns_names": ["*.example.org"]}, {"dns_names": ["a"] * 9}, {"extra": 1}],
)
def test_issue_hub_refusals(client, idp, fields):
    assert client.post("/issue-hub", json=hub_body(idp, **fields)).status_code == 422


def test_renew_gives_the_same_names_a_new_key_for_90_days(client, enrolled, caplog):
    key, certificate = enrolled
    new = new_key()

    with caplog.at_level(logging.INFO, logger="fl_signer"):
        reply = client.post("/renew", json=renew_body(key, certificate, new))

    assert reply.status_code == 200, reply.text
    current, renewed = load(certificate), load(reply.json()["certificate"])
    renewed.verify_directly_issued_by(load(client.get("/roots").json()["net-1"]))
    assert renewed.subject == current.subject
    assert (
        renewed.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        == current.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    )
    assert renewed.public_key().public_numbers() == new.public_key().public_numbers()
    assert renewed.serial_number != current.serial_number
    assert timedelta(days=89) < renewed.not_valid_after_utc - datetime.now(UTC) <= timedelta(days=90)
    (line,) = issuance_lines(caplog)
    assert line["approver"] == "renewal"
    assert line["name"] == "Trust_3"
    assert line["role"] == "client"


def test_a_renewed_certificate_can_renew_again(client, enrolled):
    key, certificate = enrolled
    new = new_key()
    renewed = client.post("/renew", json=renew_body(key, certificate, new)).json()["certificate"]
    assert client.post("/renew", json=renew_body(new, renewed)).status_code == 200


def test_renew_refuses_a_certificate_from_another_root(client, tmp_path):
    key = new_key()
    other = Authority("net-1", FileKey(tmp_path / "net-1.key", bits=2048))
    foreign = pem(other.issue(key.public_key(), "Trust_3", "AICentre", "client", 90))
    assert client.post("/renew", json=renew_body(key, foreign)).status_code == 403


def test_renew_refuses_a_self_signed_certificate_naming_the_root(client):
    """Issuer name alone proves nothing: the root's signature is what is checked."""
    key = new_key()
    now = datetime.now(UTC)
    forged = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Trust_3")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "net-1")]))
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    assert client.post("/renew", json=renew_body(key, pem(forged))).status_code == 403


@pytest.mark.parametrize(("start", "end"), [(-100, -1), (1, 100)])
def test_renew_refuses_a_certificate_outside_its_validity(client, backend, key_dir, start, end):
    key = new_key()
    root_key = serialization.load_pem_private_key((key_dir / "net-1.key").read_bytes(), password=None)
    now = datetime.now(UTC)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Trust_3"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "AICentre"),
        ]
    )
    stale = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(Authority("net-1", backend).root().subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=start))
        .not_valid_after(now + timedelta(days=end))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("Trust_3")]), critical=False)
        .sign(root_key, hashes.SHA256())
    )

    reply = client.post("/renew", json=renew_body(key, pem(stale)))

    assert reply.status_code == 403
    assert "validity" in reply.json()["detail"]


def test_renew_refuses_a_signature_by_another_key_or_over_another_csr(client, enrolled):
    key, certificate = enrolled
    by_another = renew_body(new_key(), certificate)
    over_another = renew_body(key, certificate, signature=sign_csr(key, csr_pem(new_key())))

    assert client.post("/renew", json=by_another).status_code == 403
    assert client.post("/renew", json=over_another).status_code == 403
    assert client.post("/renew", json=renew_body(key, certificate, signature="***")).status_code == 400


def test_renew_refuses_the_same_key(client, enrolled):
    key, certificate = enrolled
    reply = client.post("/renew", json=renew_body(key, certificate, new=key))
    assert reply.status_code == 400
    assert "new key" in reply.json()["detail"]


def test_renew_refuses_a_bad_csr_or_certificate(client, enrolled):
    key, certificate = enrolled
    bad_csr = "not a csr"
    body = renew_body(key, certificate) | {"csr": bad_csr, "signature": sign_csr(key, bad_csr)}

    assert client.post("/renew", json=body).status_code == 400
    assert client.post("/renew", json=renew_body(key, "not a certificate")).status_code == 400
    assert client.post("/renew", json=renew_body(key, certificate, net="net-9")).status_code == 404


@pytest.mark.parametrize("extra", [{"dns_names": ["fl.example.org"]}, {"name": "Trust_4"}, {"days": 365}])
def test_renew_takes_no_names_or_lifetime_from_the_caller(client, enrolled, extra):
    key, certificate = enrolled
    assert client.post("/renew", json=renew_body(key, certificate, **extra)).status_code == 422


@pytest.mark.parametrize(
    "fields",
    [{"name": "admin@nvidia.com", "role": "project_admin"}, {"dns_names": ["fl.example.org"]}],
)
def test_renew_refuses_hub_certificates_that_needed_an_approver(client, idp, fields):
    """An admin role or extra host names came from /issue-hub and do not renew without a person."""
    key = new_key()
    body = hub_body(idp, csr=csr_pem(key)) | fields
    certificate = client.post("/issue-hub", json=body).json()["certificate"]

    reply = client.post("/renew", json=renew_body(key, certificate))

    assert reply.status_code == 403
    assert "client certificate" in reply.json()["detail"]


def test_a_backend_failure_is_a_503_without_the_error_text(settings, idp):
    class Failing:
        def public_key(self):
            error = {"Code": "AccessDeniedException", "Message": "arn:secret-detail"}
            raise ClientError({"Error": error}, "GetPublicKey")

        def sign_digest(self, sha256_digest):
            raise AssertionError

    client = TestClient(create_app(settings, {"net-1": Failing()}))
    reply = client.get("/roots")
    assert reply.status_code == 503
    assert "secret-detail" not in reply.text


def test_docs_exist_only_in_development(client, settings, backend):
    assert client.get("/openapi.json").status_code == 200
    production = TestClient(create_app(settings.model_copy(update={"ENV": "production"}), {"net-1": backend}))
    assert production.get("/openapi.json").status_code == 404
    assert production.get("/docs").status_code == 404
