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

"""Keyless provisioning (``KEYLESS=1``) and the script that fetches the hub's own FL identities (FLIP#1851)."""

import datetime
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

NVFLARE_DIR = Path(__file__).resolve().parents[3]
PROVISION_DIR = NVFLARE_DIR / "provision"
SCRIPTS = PROVISION_DIR / "scripts"
POLICY = json.loads((PROVISION_DIR / "authorization.json").read_text())

_spec = importlib.util.spec_from_file_location("issue_hub_fl_certs", SCRIPTS / "issue-hub-fl-certs.py")
assert _spec is not None
assert _spec.loader is not None
issue_hub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(issue_hub)

TOKEN = "approver-jwt"  # pragma: allowlist secret
KEY_MATERIAL = ("*.key", "*.crt", "*.pem", "*.pfx", "signature.json", "cert.json")


def _run(script: str, *args: object, keyless: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "KEYLESS": "1"} if keyless else {k: v for k, v in os.environ.items() if k != "KEYLESS"}
    return subprocess.run(
        [str(SCRIPTS / script), *map(str, args)], cwd=NVFLARE_DIR, env=env, capture_output=True, text=True
    )


@pytest.fixture(scope="module")
def workspace(tmp_path_factory) -> Path:
    """Dev net-1 provisioned keyless by the script the make targets run."""
    if not shutil.which("yq"):
        pytest.skip("the provisioning scripts need yq")
    parent = tmp_path_factory.mktemp("keyless")
    result = _run("provision-network.sh", "provision/net-1_project_dev.yml", 1, parent)
    assert result.returncode == 0, result.stderr
    return parent


def test_a_keyless_workspace_holds_no_key_material(workspace):
    net = workspace / "net-1"

    assert not [p for pattern in KEY_MATERIAL for p in net.rglob(pattern)]
    assert not (net / "state").exists()
    assert sorted(p.name for p in (net / "services").iterdir()) == [
        "Trust_1",
        "Trust_2",
        "fl-server-net-1",
        "flip-fl-api-net-1",
    ]


@pytest.mark.parametrize("site", ["fl-server-net-1", "Trust_1", "Trust_2"])
def test_a_keyless_kit_still_carries_flips_defaults(workspace, site):
    kit = workspace / "net-1" / "services" / site
    start = kit / "startup" / "start.sh"

    assert json.loads((kit / "local" / "authorization.json.default").read_text()) == POLICY
    assert "$DIR/sub_start.sh\n" in start.read_text()
    assert "sub_start.sh &" not in start.read_text()
    assert os.access(start, os.X_OK)


def test_keyless_provisioning_has_yq_read_nothing_in_the_temporary_directory(tmp_path):
    """A snap-installed yq cannot open files there, and that is where the keyless project file is made."""
    yq = shutil.which("yq")
    if not yq:
        pytest.skip("the provisioning scripts need yq")
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    confined = tmp_path / "bin" / "yq"
    confined.parent.mkdir()
    confined.write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do case "$arg" in "$TMPDIR"/*) echo "Error: open $arg" >&2; exit 1 ;; esac; done\n'
        f'exec "{yq}" "$@"\n'
    )
    confined.chmod(0o755)
    env = {
        **os.environ,
        "KEYLESS": "1",
        "TMPDIR": str(temporary),
        "PATH": f"{confined.parent}{os.pathsep}{os.environ['PATH']}",
    }

    result = subprocess.run(
        [str(SCRIPTS / "provision-network.sh"), "provision/net-1_project_dev.yml", "1", str(tmp_path / "workspace")],
        cwd=NVFLARE_DIR,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "workspace" / "net-1" / "services" / "Trust_1" / "startup" / "fed_client.json").is_file()


def test_a_client_is_added_to_a_keyless_net_without_any_ca_state(workspace):
    result = _run("add-client.sh", 1, "Trust_3", "provision/net-1_project_dev.yml", workspace)

    assert result.returncode == 0, result.stderr
    net = workspace / "net-1"
    assert (net / "services" / "Trust_3" / "startup" / "fed_client.json").is_file()
    assert not [p for pattern in KEY_MATERIAL for p in net.rglob(pattern)]
    assert not (net / "state").exists()


def test_adding_a_client_with_keys_to_a_keyless_net_is_refused(workspace):
    result = _run("add-client.sh", 1, "Trust_4", "provision/net-1_project_dev.yml", workspace, keyless=False)

    assert result.returncode == 1
    assert "KEYLESS=1" in result.stderr
    assert not (workspace / "net-1" / "services" / "Trust_4").exists()


class StubSigner:
    """The contract's ``GET /roots`` and ``POST /issue-hub``, signing with a throwaway root."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.requests: list[dict] = []
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "net-1")])
        self.root = self._certificate(name, name, self.key.public_key(), ca=True)

    def _certificate(self, subject, issuer, public_key, ca=False, dns_names=()):
        now = datetime.datetime.now(datetime.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
        )
        if dns_names:
            san = x509.SubjectAlternativeName([x509.DNSName(n) for n in dns_names])
            builder = builder.add_extension(san, critical=False)
        return builder.sign(self.key, hashes.SHA256())

    def root_pem(self) -> str:
        return self.root.public_bytes(serialization.Encoding.PEM).decode()

    def issue_hub(self, body: dict) -> dict:
        self.requests.append(body)
        csr = x509.load_pem_x509_csr(body["csr"].encode())
        subject = [
            x509.NameAttribute(NameOID.COMMON_NAME, body["name"]),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, body["org"]),
        ]
        if body["role"] != "server":
            subject.append(x509.NameAttribute(NameOID.UNSTRUCTURED_NAME, body["role"]))
        cert = self._certificate(
            x509.Name(subject), self.root.subject, csr.public_key(), dns_names=body.get("dns_names", [body["name"]])
        )
        return {
            "certificate": cert.public_bytes(serialization.Encoding.PEM).decode(),
            "expires_at": cert.not_valid_after_utc.isoformat(),
        }


@pytest.fixture
def signer():
    stub = StubSigner()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: dict) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            self._reply(200, {"net-1": stub.root_pem()}) if self.path == "/roots" else self._reply(404, {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path != "/issue-hub" or body.get("approver_token") != TOKEN:
                return self._reply(401, {"detail": "not an approver"})
            self._reply(200, stub.issue_hub(body))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.url = f"http://127.0.0.1:{server.server_address[1]}"  # type: ignore[attr-defined]
    yield stub
    server.shutdown()
    server.server_close()


@pytest.fixture
def keyless_net(tmp_path) -> Path:
    """A keyless stag workspace as far as the issuing script reads it: the two hub kits' config files."""
    for kit, config in (("fl-server-net-1", "fed_server.json"), ("flip-fl-api-net-1", "fed_admin.json")):
        startup = tmp_path / "net-1" / "services" / kit / "startup"
        startup.mkdir(parents=True)
        (startup / config).write_text("{}")
    return tmp_path


def _issue(signer, workspace: Path, monkeypatch, token: str = TOKEN, project: str = "net-1_project_stag.yml") -> int:
    monkeypatch.setenv(issue_hub.TOKEN_ENV, token)
    args = ["--signer-url", signer.url, "--net-number", "1", "--workspace", str(workspace)]
    return issue_hub.main([*args, "--project-file", str(PROVISION_DIR / project)])


def _subject(cert: x509.Certificate) -> dict[str, str]:
    return {a.oid._name: str(a.value) for a in cert.subject}


def test_the_hubs_two_identities_are_issued_where_the_kits_expect_them(signer, keyless_net, monkeypatch):
    assert _issue(signer, keyless_net, monkeypatch) == 0

    services = keyless_net / "net-1" / "services"
    server, admin = services / "fl-server-net-1" / "startup", services / "flip-fl-api-net-1" / "startup"
    for startup, base in ((server, "server"), (admin, "client")):
        key = serialization.load_pem_private_key((startup / f"{base}.key").read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate((startup / f"{base}.crt").read_bytes())
        assert isinstance(key, rsa.RSAPrivateKey)
        assert key.key_size == 2048
        assert stat.S_IMODE((startup / f"{base}.key").stat().st_mode) == 0o600
        assert cert.public_key().public_numbers() == key.public_key().public_numbers()
        assert (startup / "rootCA.pem").read_text() == signer.root_pem()

    server_cert = x509.load_pem_x509_certificate((server / "server.crt").read_bytes())
    assert _subject(server_cert) == {"commonName": "fl.stag.flip.aicentre.co.uk", "organizationName": "AICentre"}
    sans = server_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert sans.get_values_for_type(x509.DNSName) == ["fl.stag.flip.aicentre.co.uk", "fl-server-net-1"]
    admin_cert = x509.load_pem_x509_certificate((admin / "client.crt").read_bytes())
    assert _subject(admin_cert) == {
        "commonName": "admin@nvidia.com",
        "organizationName": "AICentre",
        "unstructuredName": "project_admin",
    }


def test_the_requests_follow_the_contract_and_carry_no_private_key(signer, keyless_net, monkeypatch):
    assert _issue(signer, keyless_net, monkeypatch) == 0

    server, admin = signer.requests
    assert {k: v for k, v in server.items() if k != "csr"} == {
        "net": "net-1",
        "name": "fl.stag.flip.aicentre.co.uk",
        "org": "AICentre",
        "role": "server",
        "days": 365,
        "approver_token": TOKEN,
        "dns_names": ["fl.stag.flip.aicentre.co.uk", "fl-server-net-1"],
    }
    assert {k: v for k, v in admin.items() if k != "csr"} == {
        "net": "net-1",
        "name": "admin@nvidia.com",
        "org": "AICentre",
        "role": "project_admin",
        "days": 365,
        "approver_token": TOKEN,
    }
    for request in (server, admin):
        assert "PRIVATE KEY" not in json.dumps(request)
        assert x509.load_pem_x509_csr(request["csr"].encode()).is_signature_valid


def test_a_dev_server_asks_for_no_extra_names(signer, keyless_net, monkeypatch):
    # The dev project file has no host_names: the request is the contract's, with nothing added.
    assert _issue(signer, keyless_net, monkeypatch, project="net-1_project_dev.yml") == 0

    assert "dns_names" not in signer.requests[0]
    assert signer.requests[0]["name"] == "fl-server-net-1"


def test_a_second_run_renews_the_certificates_and_keeps_the_keys(signer, keyless_net, monkeypatch):
    assert _issue(signer, keyless_net, monkeypatch) == 0
    startup = keyless_net / "net-1" / "services" / "fl-server-net-1" / "startup"
    key, cert = (startup / "server.key").read_bytes(), (startup / "server.crt").read_bytes()

    assert _issue(signer, keyless_net, monkeypatch) == 0

    assert (startup / "server.key").read_bytes() == key
    assert (startup / "server.crt").read_bytes() != cert


def test_a_refused_token_writes_no_certificate_and_is_not_echoed(signer, keyless_net, monkeypatch, capsys):
    assert _issue(signer, keyless_net, monkeypatch, token="wrong-token") == 1  # pragma: allowlist secret

    err = capsys.readouterr().err
    assert "401" in err
    assert "wrong-token" not in err
    assert not list(keyless_net.rglob("*.crt"))


def test_a_workspace_with_its_own_ca_is_refused(signer, keyless_net, monkeypatch, capsys):
    (keyless_net / "net-1" / "state").mkdir()
    (keyless_net / "net-1" / "state" / "cert.json").write_text("{}")

    assert _issue(signer, keyless_net, monkeypatch) == 1

    assert "KEYLESS=1" in capsys.readouterr().err
    assert not signer.requests
    assert not list(keyless_net.rglob("*.key"))


def test_a_certificate_for_another_key_is_refused(signer, keyless_net, monkeypatch, capsys):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        signer, "issue_hub", lambda body, real=signer.issue_hub: real({**body, "csr": _csr_for(other)}), raising=True
    )

    assert _issue(signer, keyless_net, monkeypatch) == 1

    assert "not for this key" in capsys.readouterr().err
    assert not list(keyless_net.rglob("*.crt"))


def _csr_for(key: rsa.RSAPrivateKey) -> str:
    return issue_hub.build_csr(key, "x", "AICentre", None, ["x"])


def test_the_token_is_read_from_stdin_when_the_variable_is_unset(monkeypatch):
    monkeypatch.delenv(issue_hub.TOKEN_ENV, raising=False)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(f"{TOKEN}\n"))

    assert issue_hub.read_token() == TOKEN
