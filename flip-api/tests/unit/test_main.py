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

"""Tests for flip_api.main rate limit handler, CORS, and docs gating."""

import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from flip_api import config, main
from flip_api.main import app, rate_limit_exceeded_handler


class TestRateLimitExceededHandler:
    @pytest.mark.asyncio
    async def test_returns_429_with_detail(self):
        """rate_limit_exceeded_handler should return a 429 JSON response."""
        request = MagicMock()
        exc = MagicMock()

        response = await rate_limit_exceeded_handler(request, exc)

        assert response.status_code == 429
        assert b"Rate limit exceeded" in response.body


class TestCORSConfiguration:
    """Verify CORS is configured with an explicit allowlist (not wildcard) given allow_credentials=True."""

    @pytest.fixture
    def cors_origins(self):
        """Populate the lifespan-managed allowlist for the duration of a test, then reset it."""
        original = list(main._cors_allowed_origins)
        main._cors_allowed_origins.clear()
        main._cors_allowed_origins.append("https://app.flip.aicentre.co.uk")
        yield main._cors_allowed_origins
        main._cors_allowed_origins.clear()
        main._cors_allowed_origins.extend(original)

    def test_cors_middleware_uses_mutable_allowlist_not_wildcard(self):
        """CORSMiddleware must be registered with the lifespan-populated mutable allowlist, never ['*']."""
        cors_entries = [m for m in app.user_middleware if m.cls is CORSMiddleware]
        assert len(cors_entries) == 1, "Expected exactly one CORSMiddleware registration"

        kwargs = cors_entries[0].kwargs
        assert kwargs["allow_credentials"] is True
        # The middleware holds the same list object that lifespan populates — mutations propagate.
        assert kwargs["allow_origins"] is main._cors_allowed_origins
        assert "*" not in kwargs["allow_origins"], "Wildcard origins are unsafe with allow_credentials=True"

    def test_allowed_origin_is_reflected_with_vary_header(self, cors_origins):
        """A request from a configured origin must get ACAO reflected back with Vary: Origin."""
        allowed_origin = cors_origins[0]
        # Bare TestClient (no context manager) skips the lifespan/scheduler — we drive the
        # allowlist directly via the cors_origins fixture.
        client = TestClient(app)
        response = client.get("/api/health", headers={"Origin": allowed_origin})

        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == allowed_origin
        assert response.headers.get("access-control-allow-credentials") == "true"
        # Vary: Origin tells caches the response varies by Origin — required when reflecting per-origin.
        assert "origin" in response.headers.get("vary", "").lower()

    def test_disallowed_origin_does_not_receive_acao(self, cors_origins):
        """A request from an origin outside the allowlist must not be granted CORS access."""
        client = TestClient(app)
        response = client.get("/api/health", headers={"Origin": "https://evil.example.com"})

        # The endpoint itself still answers (CORS is enforced by the browser, not the server),
        # but no Access-Control-Allow-Origin header may be sent for an unlisted origin.
        assert response.status_code == 200
        assert "access-control-allow-origin" not in {k.lower() for k in response.headers.keys()}


class TestHealth:
    """`GET /api/health` names the hub's build so a site can pick the release it should run (FLIP#1204)."""

    def test_health_reports_the_baked_release(self, monkeypatch):
        monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
        body = TestClient(app).get("/api/health").json()
        assert body["status"] == "ok"
        assert body["version"] == "v9.9.9"

    def test_health_falls_back_to_the_pyproject_version(self, monkeypatch):
        monkeypatch.delenv("FLIP_RELEASE", raising=False)
        body = TestClient(app).get("/api/health").json()
        assert body["version"] == importlib.import_module("flip_api.utils.version").service_version()

    def test_health_names_the_xnat_this_release_ships(self, monkeypatch):
        monkeypatch.setenv("XNAT_VERSION", "1.10.3")
        assert TestClient(app).get("/api/health").json()["xnat_version"] == "1.10.3"

    def test_health_leaves_out_an_unknown_xnat_version(self, monkeypatch):
        monkeypatch.delenv("XNAT_VERSION", raising=False)
        assert "xnat_version" not in TestClient(app).get("/api/health").json()

    def test_openapi_names_the_same_build(self, monkeypatch):
        """FastAPI reads the version at app construction, so reload main under the release."""
        monkeypatch.setenv("FLIP_RELEASE", "v9.9.9")
        original_app = main.app
        try:
            importlib.reload(main)
            assert main.app.version == "v9.9.9"
        finally:
            # Other tests in the suite hold references to the unreloaded app object while fixtures such as
            # `fake_idp` resolve `flip_api.main.app` lazily: put the original back (see
            # test_docs_urls_none_in_production below).
            monkeypatch.undo()
            importlib.reload(main)
            main.app = original_app


class TestDocsGating:
    """Swagger UI / OpenAPI / ReDoc must be disabled in production environments."""

    def test_docs_urls_set_in_dev(self):
        """Tests run with ENV=development, so the live app must expose all three URLs."""
        assert app.docs_url == "/api/docs"
        assert app.openapi_url == "/api/openapi.json"
        assert app.redoc_url == "/api/redoc"

    def test_dev_endpoints_serve_200(self):
        """Hitting the dev URLs returns a successful response (Swagger/Redoc HTML, OpenAPI JSON)."""
        client = TestClient(app)
        assert client.get("/api/docs").status_code == 200
        assert client.get("/api/openapi.json").status_code == 200
        assert client.get("/api/redoc").status_code == 200

    def test_docs_urls_none_in_production(self, monkeypatch):
        """With ENV=production, the FastAPI app must build with all three URLs unset."""
        monkeypatch.setattr(config, "_settings", SimpleNamespace(ENV="production"))
        original_app = main.app
        try:
            # FastAPI bakes docs_url/openapi_url/redoc_url into the router at app
            # construction time, so patching the live app object after the fact has
            # no effect on routing — we must reload the module to construct a new
            # app under the production settings.
            importlib.reload(main)
            assert main.app.docs_url is None
            assert main.app.openapi_url is None
            assert main.app.redoc_url is None

            client = TestClient(main.app)
            assert client.get("/api/docs").status_code == 404
            assert client.get("/api/openapi.json").status_code == 404
            assert client.get("/api/redoc").status_code == 404
        finally:
            # Other tests in the suite hold references to the dev-mode app object
            # (module-level `from flip_api.main import app`, module-level
            # TestClients) while fixtures such as `fake_idp` resolve
            # `flip_api.main.app` lazily. Reloading rebuilds the module under
            # dev settings but binds a *new* FastAPI object; put the original
            # back so both kinds of reference keep meeting the same app.
            monkeypatch.undo()
            importlib.reload(main)
            main.app = original_app


def test_a_trailing_slash_is_not_redirected():
    """flip-api does not know the viewer's scheme behind the edge, so a slash redirect would name ``http://``."""
    response = TestClient(app, follow_redirects=False).get("/api/health/")

    assert response.status_code == 404
    assert "location" not in response.headers
