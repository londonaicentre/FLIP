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

"""Give a keyless net's fl-server and fl-api their FL identities, through the signer (FLIP#1851).

A net provisioned with ``KEYLESS=1`` holds no key. This makes the two the hub needs, in the workspace,
and asks the fl-signer for their certificates (``POST /issue-hub``) and the net's root (``GET /roots``):

- ``services/fl-server-net-<N>/startup/{server.key,server.crt,rootCA.pem}``
- ``services/flip-fl-api-net-<N>/startup/{client.key,client.crt,rootCA.pem}``

the names ``fed_server.json`` and ``fed_admin.json`` already point at. An existing key is kept, so a second
run renews the certificates. Only the public halves leave this machine.

The approver's bearer token is read from ``FL_SIGNER_TOKEN``, else from stdin: never from the arguments.
Run by ``make -C fl-services/nvflare issue-hub-certs``.
"""

import argparse
import getpass
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

TOKEN_ENV = "FL_SIGNER_TOKEN"
CERT_DAYS = 365


def participant(project: dict, kind: str) -> dict:
    """The project file's first participant of a type (``server`` or ``admin``)."""
    found = [p for p in project["participants"] if p["type"] == kind]
    if not found:
        raise ValueError(f"the project file declares no {kind} participant")
    return found[0]


def server_dns_names(server: dict) -> list[str]:
    """The names NVFLARE's own provisioning puts in a server certificate: the default host, then ``host_names``."""
    names = [server.get("default_host") or server["name"], *server.get("host_names", [])]
    return list(dict.fromkeys(names))


def ensure_key(path: Path) -> rsa.RSAPrivateKey:
    """Load the RSA key at ``path``, making it (RSA-2048, owner-only) if absent."""
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError(f"{path} is not an RSA key")
        return key
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(pem)
    return key


def build_csr(key: rsa.RSAPrivateKey, name: str, org: str, role: str | None, dns_names: list[str]) -> str:
    """A CSR PEM whose subject and SANs are the ones the certificate should carry."""
    subject = [x509.NameAttribute(NameOID.COMMON_NAME, name), x509.NameAttribute(NameOID.ORGANIZATION_NAME, org)]
    if role:
        subject.append(x509.NameAttribute(NameOID.UNSTRUCTURED_NAME, role))
    san = x509.SubjectAlternativeName([x509.DNSName(n) for n in dns_names])
    csr = x509.CertificateSigningRequestBuilder().subject_name(x509.Name(subject)).add_extension(san, critical=False)
    return csr.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()


def call_signer(url: str, body: dict | None = None) -> dict:
    """GET ``url``, or POST ``body`` to it as JSON, and return the JSON reply.

    Raises:
        RuntimeError: If the signer cannot be reached or refuses. The message never holds the request.
    """
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{url}: {exc.code} {exc.read(300).decode(errors='replace')}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"{url}: {exc.reason}") from None


def checked_certificate(pem: str, key: rsa.RSAPrivateKey, root: x509.Certificate, what: str) -> str:
    """The certificate PEM, once it is for this key and signed by the net's root.

    Raises:
        ValueError: If it is for another key or under another root (a signer configured for another net).
    """
    cert = x509.load_pem_x509_certificate(pem.encode())
    if cert.public_key().public_numbers() != key.public_key().public_numbers():
        raise ValueError(f"the signer's {what} certificate is not for this key")
    try:
        cert.verify_directly_issued_by(root)
    except Exception:
        raise ValueError(f"the signer's {what} certificate is not signed by the root it serves") from None
    return pem


def read_token() -> str:
    """The approver's bearer token: ``FL_SIGNER_TOKEN``, else stdin (a prompt without echo on a terminal)."""
    token = os.environ.get(TOKEN_ENV) or (getpass.getpass("Approver token: ") if sys.stdin.isatty() else input())
    if not token.strip():
        raise ValueError(f"no approver token: set {TOKEN_ENV} or pass it on stdin")
    return token.strip()


def issue(signer_url: str, net_number: int, project_file: Path, workspace: Path, token: str) -> None:
    """Make the hub's two key pairs for a net and write the certificates the signer issues for them.

    Raises:
        ValueError: If the workspace is not a keyless one, or the signer's reply does not fit the keys.
        RuntimeError: If the signer cannot be reached or refuses.
    """
    net = f"net-{net_number}"
    net_dir = workspace / net
    server_startup = net_dir / "services" / f"fl-server-{net}" / "startup"
    admin_startup = net_dir / "services" / f"flip-fl-api-{net}" / "startup"
    if (net_dir / "state" / "cert.json").exists():
        raise ValueError(f"{net_dir} was provisioned with its own CA: provision it with KEYLESS=1 first")
    for startup, config in ((server_startup, "fed_server.json"), (admin_startup, "fed_admin.json")):
        if not (startup / config).is_file():
            raise ValueError(f"{startup / config} not found: provision {net} with KEYLESS=1 first")

    project = yaml.safe_load(project_file.read_text())
    server, admin = participant(project, "server"), participant(project, "admin")
    dns_names = server_dns_names(server)
    base = signer_url.rstrip("/")

    roots = call_signer(f"{base}/roots")
    if net not in roots:
        raise ValueError(f"the signer has no root for {net}")
    root_pem = roots[net]
    root = x509.load_pem_x509_certificate(root_pem.encode())

    identities = (
        (server_startup, "server", server["name"], server["org"], "server", dns_names),
        (admin_startup, "client", admin["name"], admin["org"], admin["role"], [admin["name"]]),
    )
    for startup, base_name, name, org, role, names in identities:
        key = ensure_key(startup / f"{base_name}.key")
        body = {
            "net": net,
            "name": name,
            "org": org,
            "role": role,
            "csr": build_csr(key, name, org, None if role == "server" else role, names),
            "days": CERT_DAYS,
            "approver_token": token,
        }
        if names != [name]:
            body["dns_names"] = names  # the names trusts and the fl-api dial the server by
        reply = call_signer(f"{base}/issue-hub", body)
        (startup / f"{base_name}.crt").write_text(checked_certificate(reply["certificate"], key, root, name))
        (startup / "rootCA.pem").write_text(root_pem)
        print(f"✅ {name}: certificate until {reply['expires_at']} in {startup}")


def main(argv: list[str] | None = None) -> int:
    """Run the command line; 0 on success, 1 with a one-line reason otherwise."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--signer-url", required=True, help="the fl-signer's base URL")
    parser.add_argument("--net-number", required=True, type=int)
    parser.add_argument("--project-file", required=True, type=Path, help="the net's project YAML")
    parser.add_argument("--workspace", required=True, type=Path, help="the workspace holding net-<N>/")
    args = parser.parse_args(argv)
    try:
        issue(args.signer_url, args.net_number, args.project_file, args.workspace, read_token())
    except (OSError, KeyError, ValueError, RuntimeError, EOFError) as exc:
        print(f"❌ {exc!r}" if isinstance(exc, KeyError) else f"❌ {exc}", file=sys.stderr)  # KeyError: a short reply
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
