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

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from fl_signer.app import create_app
from fl_signer.backends import FileKey
from fl_signer.config import Settings

AUDIENCE = "flip-api"
SUBJECT = "0b0e6a0c-0000-4000-8000-000000000001"


class Idp:
    """A local OpenID provider: a discovery document and a JWKS over HTTP, and tokens signed to match."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwks = json.dumps({"keys": [jwk | {"kid": "k1", "use": "sig", "alg": "RS256"}]}).encode()
        idp = self
        self.requests: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                idp.requests.append(self.path)
                if self.path == "/realms/flip/.well-known/openid-configuration":
                    body = json.dumps({"jwks_uri": f"{idp.base}/realms/flip/certs"}).encode()
                elif self.path == "/realms/flip/certs":
                    body = jwks
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.issuer = f"{self.base}/realms/flip"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def token(self, key: rsa.RSAPrivateKey | None = None, **claims) -> str:
        """A Keycloak-shaped access token; ``claims`` override, a None value removes."""
        payload = {
            "iss": self.issuer,
            "sub": SUBJECT,
            "exp": int(time.time()) + 300,
            "typ": "Bearer",
            "aud": [AUDIENCE, "account"],
            "azp": "flip-ui",
        } | claims
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, key or self.key, algorithm="RS256", headers={"kid": "k1"})

    def cognito_token(self, **claims) -> str:
        cognito = {"typ": None, "aud": None, "azp": None, "token_use": "access", "client_id": AUDIENCE}
        return self.token(**(cognito | claims))


@pytest.fixture(scope="session")
def idp():
    provider = Idp()
    yield provider
    provider.server.shutdown()


@pytest.fixture(scope="session")
def key_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("keys")


@pytest.fixture(scope="session")
def backend(key_dir):
    # 2048 bits keeps the suite fast; the 4096-bit default has its own test.
    return FileKey(key_dir / "net-1.key", bits=2048)


@pytest.fixture
def settings(idp, key_dir):
    return Settings(
        ENV="development",
        SIGNER_KEY_BACKEND="file",
        SIGNER_KEY_DIR=key_dir,
        SIGNER_OIDC_ISSUER=idp.issuer,
        SIGNER_OIDC_AUDIENCE=AUDIENCE,
    )


@pytest.fixture
def client(settings, backend):
    return TestClient(create_app(settings, {"net-1": backend}))


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def csr_pem(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey, cn: str = "ignored") -> str:
    """A CSR. Its subject is deliberately not the name asked for: the signer must not read it."""
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode()


def sign_csr(key: rsa.RSAPrivateKey, csr: str) -> str:
    """The renewal proof: the current key's signature over the new CSR's PEM bytes."""
    return base64.b64encode(key.sign(csr.encode(), padding.PKCS1v15(), hashes.SHA256())).decode()


def load(certificate_pem: str) -> x509.Certificate:
    return x509.load_pem_x509_certificate(certificate_pem.encode())
