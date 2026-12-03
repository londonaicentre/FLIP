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

"""The signer's HTTP API (FLIP#1851). Run with ``uvicorn --factory fl_signer.app:create_app``."""

import base64
import binascii
import json
import logging
import os
import sys
import tomllib
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from cryptography import x509
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from fl_signer.backends import KeyBackend, build_backends
from fl_signer.certificates import Authority, Refusal, fingerprint, load_csr_key, pem
from fl_signer.config import Settings
from fl_signer.schemas import IssuedCertificate, IssueHubRequest, IssueRequest, RenewRequest
from fl_signer.tokens import ApproverTokens

logger = logging.getLogger("fl_signer")


def _version() -> str | None:
    """The CI-baked image tag, else the pyproject version."""
    if release := os.environ.get("FLIP_RELEASE"):
        return release
    try:
        with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as f:
            return tomllib.load(f)["project"]["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None


def create_app(settings: Settings | None = None, backends: dict[str, KeyBackend] | None = None) -> FastAPI:
    """Build the app.

    Args:
        settings: Defaults to the environment's.
        backends: Per-net key backends; defaults to what ``settings`` names (tests pass their own).
    """
    settings = settings or Settings()  # type: ignore[call-arg]
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler(sys.stdout))
    logger.setLevel(settings.LOG_LEVEL)

    authorities = {net: Authority(net, backend) for net, backend in (backends or build_backends(settings)).items()}
    tokens = ApproverTokens(settings)
    if settings.ENV != "development":
        for name, route in (("SIGNER_APPROVER_SUBJECTS", "/issue"), ("SIGNER_HUB_APPROVER_SUBJECTS", "/issue-hub")):
            if not getattr(settings, name):
                logger.warning(json.dumps({"event": "no_approver", "setting": name, "refusing": route}))
    docs = settings.ENV == "development"
    app = FastAPI(
        title="FLIP FL signer",
        version=_version() or "unknown",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.exception_handler(Refusal)
    def _refused(_: Request, refusal: Refusal) -> JSONResponse:
        return JSONResponse(status_code=refusal.status_code, content={"detail": refusal.detail})

    @app.exception_handler(BotoCoreError)
    @app.exception_handler(ClientError)
    def _backend_failed(_: Request, error: Exception) -> JSONResponse:
        logger.error(json.dumps({"event": "backend_error", "error": type(error).__name__}))
        return JSONResponse(status_code=503, content={"detail": "the signing backend is unavailable"})

    def authority(net: str) -> Authority:
        if net not in authorities:
            raise Refusal(404, "unknown FL network")
        return authorities[net]

    def issued(net: str, role: str, approver: str, certificate: x509.Certificate) -> IssuedCertificate:
        expires_at = certificate.not_valid_after_utc.isoformat()
        # The one record of an issuance. Never the CSR, the token or a key.
        logger.info(
            json.dumps(
                {
                    "event": "issued",
                    "net": net,
                    "name": certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value,
                    "role": role,
                    "serial": format(certificate.serial_number, "x"),
                    "fingerprint": fingerprint(certificate.public_key()),  # type: ignore[arg-type]
                    "expires_at": expires_at,
                    "approver": approver,
                }
            )
        )
        return IssuedCertificate(certificate=pem(certificate), expires_at=expires_at)

    @app.get("/health")
    def health() -> dict[str, str | None]:
        return {"status": "ok", "version": _version()}

    @app.get("/roots")
    def roots() -> dict[str, str]:
        return {net: pem(ca.root()) for net, ca in authorities.items()}

    @app.post("/issue")
    def issue(body: IssueRequest) -> IssuedCertificate:
        ca = authority(body.net)
        approver = tokens.subject(body.approver_token)
        key = load_csr_key(body.csr)
        return issued(body.net, body.role, approver, ca.issue(key, body.name, body.org, body.role, body.days))

    @app.post("/issue-hub")
    def issue_hub(body: IssueHubRequest) -> IssuedCertificate:
        ca = authority(body.net)
        approver = tokens.subject(body.approver_token, hub=True)
        key = load_csr_key(body.csr)
        certificate = ca.issue(key, body.name, body.org, body.role, body.days, tuple(body.dns_names))
        return issued(body.net, body.role, approver, certificate)

    @app.post("/renew")
    def renew(body: RenewRequest) -> IssuedCertificate:
        ca = authority(body.net)
        try:
            signature = base64.b64decode(body.signature, validate=True)
        except binascii.Error:
            raise Refusal(400, "signature is not base64") from None
        return issued(body.net, "client", "renewal", ca.renew(body.csr, body.current_certificate, signature))

    return app
