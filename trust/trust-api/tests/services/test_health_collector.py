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

import asyncio
import itertools
import re
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

import trust_api.services.health_collector as health_collector
from trust_api.services.health_collector import (
    _probe_dicom,
    _probe_health_endpoint,
    _probe_omop,
    _probe_tcp,
    _probe_xnat,
    _ThrottledProbe,
    collect_once,
    current_snapshot,
    run_health_collector,
)

ROSTER = {"trust-api", "imaging-api", "data-access-api", "xnat", "dicom", "omop"}


@pytest.fixture(autouse=True)
def _reset_snapshot(monkeypatch):
    """The collector keeps the latest snapshot and the PACS throttle in module globals; reset per test."""
    health_collector._snapshot = None
    monkeypatch.setattr(health_collector._pacs_ping, "_attempted_at", None)
    monkeypatch.setattr(health_collector._pacs_ping, "_result", None)
    yield
    health_collector._snapshot = None


def _response(status_code=200, body=None, json_error=False):
    """Build a MagicMock httpx response with the given status and JSON body."""
    response = MagicMock()
    response.status_code = status_code
    response.is_success = 200 <= status_code < 300
    if json_error:
        response.json.side_effect = ValueError("not json")
    else:
        response.json.return_value = body if body is not None else {}
    return response


# ---- _probe_health_endpoint (imaging-api / data-access-api /health) ----


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("account", "expected"),
    [
        ("ready", "healthy"),
        ("pending", "healthy"),  # the seconds after a start, before imaging-api's first check
        (None, "healthy"),  # an imaging-api from before FLIP#2011 reports no such field
        ("unavailable", "degraded"),
    ],
)
async def test_imaging_api_is_degraded_while_its_xnat_data_account_cannot_serve_downloads(account, expected):
    """FLIP#2011: imaging-api stays up when it cannot set its data accounts up (provisioning works), but downloads
    and uploads may be refused, which the hub should see."""
    body = {"status": "ok", "version": "0.3.0"} | ({"xnat_data_account": account} if account else {})
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, body)

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 10.05]):
        result = await _probe_health_endpoint(
            mock_client,
            "http://imaging-api:8000/health",
            degraded_by=health_collector._imaging_data_account_unusable,
        )

    assert result == {"status": expected, "version": "0.3.0", "response_ms": 50}


@pytest.mark.parametrize(
    "response",
    [_response(200, json_error=True), _response(200, ["unavailable"]), _response(200, {"xnat_data_account": None})],
    ids=["not JSON", "not an object", "no value"],
)
def test_a_health_body_that_cannot_be_read_does_not_mark_imaging_api_degraded(response):
    """Only imaging-api saying ``unavailable`` degrades it; a body trust-api cannot read says nothing either way."""
    assert health_collector._imaging_data_account_unusable(response) is False


@pytest.mark.asyncio
async def test_the_collector_checks_imaging_apis_data_account():
    """The roster wires the check to imaging-api, and not to data-access-api."""
    seen = {}

    async def probe(client, url, **kwargs):
        seen[url] = kwargs.get("degraded_by")
        return health_collector._entry("healthy")

    with (
        patch.object(health_collector, "_probe_health_endpoint", side_effect=probe),
        patch.object(health_collector, "_probe_xnat", AsyncMock(return_value=health_collector._entry("healthy"))),
        patch.object(health_collector, "_probe_omop", AsyncMock(return_value=health_collector._entry("healthy"))),
        patch.object(health_collector, "_probe_dicom", AsyncMock(return_value=health_collector._entry("healthy"))),
    ):
        await health_collector.collect_once(AsyncMock())

    assert seen[f"{health_collector.IMAGING_API_URL}/health"] is health_collector._imaging_data_account_unusable
    assert seen[f"{health_collector.DATA_ACCESS_API_URL}/health"] is None


@pytest.mark.asyncio
async def test_probe_health_endpoint_healthy_reports_latency_and_version():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "version": "0.3.0"})

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 10.05]):
        result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result == {"status": "healthy", "version": "0.3.0", "response_ms": 50}
    assert mock_client.get.call_args[0][0] == "http://imaging-api:8000/health"


@pytest.mark.asyncio
async def test_probe_health_endpoint_degraded_when_slower_than_threshold():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "version": "0.3.0"})

    with (
        patch.object(health_collector, "HEALTH_PROBE_DEGRADED_MS", 1000),
        patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 12.5]),
    ):
        result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result["status"] == "degraded"
    assert result["response_ms"] == 2500


@pytest.mark.asyncio
async def test_probe_health_endpoint_down_on_transport_error(caplog):
    mock_client = AsyncMock()
    mock_client.get.side_effect = Exception("connection refused")

    with caplog.at_level("WARNING"):
        result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result == {"status": "down", "version": None, "response_ms": None}
    # A red dot with no logged cause is undiagnosable: the log must name the target
    # and distinguish refused/timeout/TLS, which all collapse to the same status.
    assert any("imaging-api:8000/health" in r.message and "connection refused" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_probe_health_endpoint_down_on_non_2xx():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(500)

    result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "json_error"),
    [
        # Older service images answer {"status": "ok"} with no version — still healthy.
        pytest.param({"status": "ok"}, False, id="missing_version"),
        pytest.param(None, True, id="non_json_body"),
        # A 2xx whose JSON body is not an object (proxy/gateway interposition) must
        # degrade to version-less healthy, not raise out of the probe.
        pytest.param(["not", "an", "object"], False, id="non_object_json_body"),
    ],
)
async def test_probe_health_endpoint_tolerates_unversioned_2xx(body, json_error):
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, body, json_error=json_error)

    result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result["status"] == "healthy"
    assert result["version"] is None


@pytest.mark.asyncio
async def test_probe_health_endpoint_ignores_non_string_version():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "version": 42})

    result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result["version"] is None


@pytest.mark.asyncio
async def test_probe_health_endpoint_truncates_oversized_version():
    """The hub rejects version > 64 chars — a weird sibling reply must not be able
    to 422 the whole heartbeat, so the collector clamps at the source."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "version": "v" * 100})

    result = await _probe_health_endpoint(mock_client, "http://imaging-api:8000/health")

    assert result["version"] == "v" * 64


# ---- _probe_xnat (buildInfo) ----


@pytest.mark.asyncio
async def test_probe_xnat_healthy_parses_build_version():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"version": "1.10.0", "buildNumber": "199"})

    with patch.object(health_collector, "XNAT_URL", "http://xnat-web:8080"):
        result = await _probe_xnat(mock_client)

    assert result["status"] == "healthy"
    assert result["version"] == "1.10.0"
    assert result["response_ms"] is not None
    assert mock_client.get.call_args[0][0] == "http://xnat-web:8080/xapi/siteConfig/buildInfo"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [_response(200, {"version": "1.10.2.1"}), _response(502)])
async def test_probe_xnat_names_the_xnat_this_release_ships(monkeypatch, reply):
    """The entry carries the baked XNAT_VERSION beside what XNAT reports, so Connection Status can flag a site that
    holds XNAT back; a down XNAT still says what it should be running (FLIP#2481)."""
    monkeypatch.setenv("XNAT_VERSION", "1.10.3")
    mock_client = AsyncMock()
    mock_client.get.return_value = reply

    assert (await _probe_xnat(mock_client))["expected_version"] == "1.10.3"


@pytest.mark.asyncio
async def test_probe_xnat_leaves_out_an_unknown_expected_version(monkeypatch):
    monkeypatch.delenv("XNAT_VERSION", raising=False)
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"version": "1.10.3"})

    assert "expected_version" not in await _probe_xnat(mock_client)


@pytest.mark.asyncio
async def test_probe_xnat_unauthorized_is_alive_without_version():
    """A 401/403 proves the servlet answered — treat as alive, just version-less
    (defensive against a future XNAT locking buildInfo behind auth)."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(401)

    result = await _probe_xnat(mock_client)

    assert result["status"] == "healthy"
    assert result["version"] is None
    assert result["response_ms"] is not None


@pytest.mark.asyncio
async def test_probe_xnat_down_on_5xx():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(502)

    result = await _probe_xnat(mock_client)

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_xnat_down_on_transport_error():
    mock_client = AsyncMock()
    mock_client.get.side_effect = Exception("connection refused")

    result = await _probe_xnat(mock_client)

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_xnat_degraded_when_slow():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"version": "1.10.0"})

    with (
        patch.object(health_collector, "HEALTH_PROBE_DEGRADED_MS", 1000),
        patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 11.5]),
    ):
        result = await _probe_xnat(mock_client)

    assert result["status"] == "degraded"


# ---- _probe_dicom (imaging-api ping_pacs deep probe) ----


@pytest.mark.asyncio
async def test_probe_dicom_healthy_measures_own_round_trip_and_sends_internal_key():
    """XNAT's pingTime is an epoch timestamp, not a duration — the probe must
    report its own measured round-trip and reuse the shared header builder."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"successful": True, "pingTime": 1_786_029_453_834})

    with (
        patch(
            "trust_api.services.health_collector.trust_internal_headers",
            return_value={"X-Trust-Internal-Service-Key": "secret"},
        ),
        patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 10.25]),
    ):
        result = await _probe_dicom(mock_client)

    assert result == {"status": "healthy", "version": None, "response_ms": 250}
    call_args = mock_client.get.call_args
    # No trailing id: imaging-api resolves the registered PACS. A pinned id here was a second
    # source of truth for something XNAT assigns at registration (FLIP#993).
    assert call_args[0][0].endswith("/imaging/ping_pacs")
    assert call_args[1]["headers"] == {"X-Trust-Internal-Service-Key": "secret"}


@pytest.mark.asyncio
async def test_probe_dicom_degraded_when_the_echo_chain_is_slow():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"successful": True, "pingTime": 1_786_029_453_834})

    with (
        patch.object(health_collector, "HEALTH_PROBE_DEGRADED_MS", 1000),
        patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 12.0]),
    ):
        result = await _probe_dicom(mock_client)

    assert result["status"] == "degraded"
    assert result["response_ms"] == 2000


@pytest.mark.asyncio
async def test_probe_dicom_unknown_on_non_object_json_body(caplog):
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, "ok")

    with caplog.at_level("WARNING"):
        result = await _probe_dicom(mock_client)

    assert result == {"status": "unknown", "version": None, "response_ms": None}
    assert any("expected a JSON object" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_probe_dicom_never_surfaces_ping_time_as_latency():
    """Regression: an early build forwarded pingTime as response_ms and rendered
    epoch milliseconds as a latency. Whatever XNAT puts there must not surface."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"successful": True, "pingTime": float("nan")})

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=[10.0, 10.5]):
        result = await _probe_dicom(mock_client)

    assert result["status"] == "healthy"
    assert result["response_ms"] == 500


@pytest.mark.asyncio
async def test_probe_dicom_down_when_ping_unsuccessful():
    """A 200 with successful=false means XNAT reached out and the PACS did not answer."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"successful": False, "pingTime": None})

    result = await _probe_dicom(mock_client)

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_dicom_unknown_on_transport_error():
    """imaging-api unreachable — the prober chain is broken, not the PACS."""
    mock_client = AsyncMock()
    mock_client.get.side_effect = Exception("connection refused")

    result = await _probe_dicom(mock_client)

    assert result == {"status": "unknown", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_dicom_unknown_on_http_error(caplog):
    """A 5xx from imaging-api/XNAT proves nothing about the PACS itself."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(502)

    with caplog.at_level("WARNING"):
        result = await _probe_dicom(mock_client)

    assert result == {"status": "unknown", "version": None, "response_ms": None}
    # 401/403 here means a trust-internal key misconfiguration rather than PACS
    # weather, so the status code must reach the log or the grey dot is a dead end.
    assert any("502" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_probe_dicom_unknown_on_non_json_body():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, json_error=True)

    result = await _probe_dicom(mock_client)

    assert result == {"status": "unknown", "version": None, "response_ms": None}


# ---- _probe_tcp (omop-db) ----


@pytest.mark.asyncio
async def test_probe_tcp_healthy_on_connect():
    writer = MagicMock()
    writer.wait_closed = AsyncMock()

    async def fake_open_connection(host, port):
        return MagicMock(), writer

    with patch("trust_api.services.health_collector.asyncio.open_connection", side_effect=fake_open_connection):
        result = await _probe_tcp("omop-db", 5432)

    assert result["status"] == "healthy"
    assert result["version"] is None
    assert result["response_ms"] is not None
    writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_probe_tcp_down_on_connection_error():
    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        result = await _probe_tcp("omop-db", 5432)

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_tcp_down_on_timeout():
    async def never_connects(host, port):
        await asyncio.sleep(3600)

    with (
        patch("trust_api.services.health_collector.asyncio.open_connection", side_effect=never_connects),
        patch.object(health_collector, "_PROBE_TIMEOUT_SECONDS", 0.01),
    ):
        result = await _probe_tcp("omop-db", 5432)

    assert result == {"status": "down", "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_probe_tcp_stays_healthy_when_teardown_fails():
    """The connect already proved liveness — an RST on close must not flip the verdict
    (or, worse, escape and kill the whole collection cycle)."""
    writer = MagicMock()
    writer.close.side_effect = ConnectionResetError("RST")
    writer.wait_closed = AsyncMock()

    async def fake_open_connection(host, port):
        return MagicMock(), writer

    with patch("trust_api.services.health_collector.asyncio.open_connection", side_effect=fake_open_connection):
        result = await _probe_tcp("omop-db", 5432)

    assert result["status"] == "healthy"


# ---- collect_once ----


@pytest.mark.asyncio
async def test_collect_once_returns_exactly_the_roster_services():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "version": "0.3.0", "successful": True})

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        snapshot = await collect_once(mock_client)

    assert set(snapshot["services"].keys()) == ROSTER
    assert snapshot["collected_at"]  # ISO timestamp present


@pytest.mark.asyncio
async def test_collect_once_trust_api_entry_is_static_with_own_version():
    """trust-api is not probed — if this code runs, the service is up. Its status on the
    Connection Status page is derived hub-side from heartbeat age instead."""
    expected_version = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())["project"][
        "version"
    ]

    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "successful": True, "pingTime": 5})

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        snapshot = await collect_once(mock_client)

    assert snapshot["services"]["trust-api"] == {
        "status": "healthy",
        "version": expected_version,
        "response_ms": None,
    }


@pytest.mark.asyncio
async def test_collect_once_names_the_fl_client_image_when_the_deploy_says_which(monkeypatch):
    """The fl-client has no health endpoint, so its roster entry is the image tag the deploy
    configured (compose: DOCKER_FL_TAG; chart: flClient.image.tag) with status `unknown` —
    an identity, not a liveness probe. It is what lets #803/#973 audit which FL build every
    site runs without a kit-by-kit inspection (FLIP#1204)."""
    monkeypatch.setattr(health_collector, "FL_CLIENT_IMAGE_TAG", "sha-abc1234")
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "successful": True, "pingTime": 5})

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        snapshot = await collect_once(mock_client)

    assert snapshot["services"]["fl-client"] == {
        "status": "unknown",
        "version": "sha-abc1234",
        "response_ms": None,
        "job_mode": "process",
    }
    assert set(snapshot["services"].keys()) == ROSTER | {"fl-client"}


@pytest.mark.asyncio
async def test_collect_once_says_when_each_fl_job_runs_in_a_pod_of_its_own(monkeypatch):
    """The chart with NVFLARE job pods sets the mode; the hub needs it before two jobs share a net (FLIP#1739)."""
    monkeypatch.setattr(health_collector, "FL_CLIENT_IMAGE_TAG", "sha-abc1234")
    monkeypatch.setattr(health_collector, "FL_CLIENT_JOB_MODE", "pods")
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "successful": True, "pingTime": 5})

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        snapshot = await collect_once(mock_client)

    assert snapshot["services"]["fl-client"]["job_mode"] == "pods"


@pytest.mark.asyncio
async def test_collect_once_reports_down_omop_via_tcp():
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "successful": True, "pingTime": 5})

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        snapshot = await collect_once(mock_client)

    assert snapshot["services"]["omop"]["status"] == "down"


def _fixed_entry(status):
    """A probe stub returning one known status, for binding assertions."""
    return {"status": status, "version": None, "response_ms": None}


@pytest.mark.asyncio
async def test_collect_once_binds_each_probe_to_the_right_service_key():
    """Every probe's result must land under its own key. The gather results are
    zipped against a positional name tuple, so a reordered probe would mislabel two
    services and send an operator to the wrong container — while every other test
    stays green, since they stub one response for all probes."""
    with (
        patch(
            "trust_api.services.health_collector._probe_health_endpoint",
            new_callable=AsyncMock,
            # imaging-api is probed first, data-access-api second.
            side_effect=[_fixed_entry("healthy"), _fixed_entry("degraded")],
        ),
        patch(
            "trust_api.services.health_collector._probe_xnat",
            new_callable=AsyncMock,
            return_value=_fixed_entry("down"),
        ),
        patch(
            "trust_api.services.health_collector._probe_dicom",
            new_callable=AsyncMock,
            return_value=_fixed_entry("unknown"),
        ),
        patch(
            "trust_api.services.health_collector._probe_tcp",
            new_callable=AsyncMock,
            return_value=_fixed_entry("degraded"),
        ),
    ):
        snapshot = await collect_once(AsyncMock())

    assert {key: entry["status"] for key, entry in snapshot["services"].items()} == {
        "trust-api": "healthy",
        "imaging-api": "healthy",
        "data-access-api": "degraded",
        "xnat": "down",
        "dicom": "unknown",
        "omop": "degraded",
    }


@pytest.mark.asyncio
async def test_collect_once_isolates_a_probe_that_raises(caplog):
    """A bug escaping one probe must cost that entry (unknown), never the cycle —
    the other five services still report."""
    mock_client = AsyncMock()
    mock_client.get.return_value = _response(200, {"status": "ok", "successful": True, "pingTime": 5})

    with (
        caplog.at_level("ERROR"),
        patch(
            "trust_api.services.health_collector._probe_xnat",
            new_callable=AsyncMock,
            side_effect=TypeError("refactor bug"),
        ),
        patch(
            "trust_api.services.health_collector.asyncio.open_connection",
            side_effect=ConnectionRefusedError("refused"),
        ),
    ):
        snapshot = await collect_once(mock_client)

    assert set(snapshot["services"].keys()) == ROSTER
    assert snapshot["services"]["xnat"] == {"status": "unknown", "version": None, "response_ms": None}
    assert snapshot["services"]["imaging-api"]["status"] == "healthy"
    # The swallowed bug must still be attributable to a service.
    assert any("xnat" in r.message and "TypeError" in r.message for r in caplog.records)


# ---- PACS ping cadence (_ThrottledProbe) ----


class _FakeClock:
    """A monotonic clock the test moves by hand."""

    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


def _pacs_entry(status, response_ms=None):
    return {"status": status, "version": None, "response_ms": response_ms}


@pytest.mark.asyncio
async def test_collector_ticking_every_30s_pings_the_pacs_once_per_interval(monkeypatch):
    """Ten minutes of the real loop at 30 s: the PACS is pinged live at 0, 300 and 600 s only,
    every cycle still reports it, and the other probes run every cycle."""
    clock = _FakeClock()
    start = clock.now
    monkeypatch.setattr(health_collector._pacs_ping, "_clock", clock)
    monkeypatch.setattr(health_collector, "HEALTH_COLLECT_INTERVAL_SECONDS", 30)
    live_pings_at: list[float] = []
    calls_per_url: dict[str, int] = {}
    dicom_per_cycle: list[str] = []

    async def fake_get(url, **kwargs):
        calls_per_url[url] = calls_per_url.get(url, 0) + 1
        if url.endswith("/imaging/ping_pacs"):
            live_pings_at.append(clock.now - start)
            return _response(200, {"successful": True})
        return _response(200, {"status": "ok"})

    mock_client = AsyncMock()
    mock_client.get.side_effect = fake_get
    client_cm = MagicMock()
    client_cm.__aenter__.return_value = mock_client

    async def fake_sleep(seconds):
        dicom_per_cycle.append(current_snapshot()["services"]["dicom"]["status"])
        if len(dicom_per_cycle) == 21:  # cycles at t = 0, 30, ..., 600
            raise asyncio.CancelledError()
        clock.now += seconds

    with (
        patch("trust_api.services.health_collector.httpx.AsyncClient", return_value=client_cm),
        patch("trust_api.services.health_collector.asyncio.open_connection", side_effect=ConnectionRefusedError()),
        patch("trust_api.services.health_collector.asyncio.sleep", side_effect=fake_sleep),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_health_collector()

    assert live_pings_at == [0, 300, 600]
    assert dicom_per_cycle == ["healthy"] * 21
    assert calls_per_url[f"{health_collector.IMAGING_API_URL}/health"] == 21
    assert calls_per_url[f"{health_collector.XNAT_URL}/xapi/siteConfig/buildInfo"] == 21


@pytest.mark.asyncio
async def test_between_live_pings_the_last_result_is_reported_unchanged():
    clock = _FakeClock()
    throttle = _ThrottledProbe(300, clock=clock)
    probe = AsyncMock(return_value=_pacs_entry("degraded", 1500))

    reported = []
    for _ in range(10):  # t = 0, 30, ..., 270
        reported.append(await throttle.run(probe))
        clock.now += 30

    assert reported == [_pacs_entry("degraded", 1500)] * 10
    assert probe.await_count == 1


@pytest.mark.asyncio
async def test_a_failed_ping_is_held_until_the_next_interval_then_retried():
    """Through the real probe: an unreachable imaging-api (unknown) and a failed echo (down)
    are each reported at once, held for the interval, and retried after it."""
    clock = _FakeClock()
    throttle = _ThrottledProbe(300, clock=clock)
    mock_client = AsyncMock()
    mock_client.get.side_effect = [
        Exception("connection refused"),
        _response(200, {"successful": False}),
        _response(200, {"successful": True}),
    ]

    reported = []
    for _ in range(5):  # t = 0, 150, 300, 450, 600
        reported.append((await throttle.run(lambda: _probe_dicom(mock_client)))["status"])
        clock.now += 150

    assert reported == ["unknown", "unknown", "down", "down", "healthy"]
    assert mock_client.get.await_count == 3


@pytest.mark.asyncio
async def test_an_attempt_without_a_result_reports_unknown_until_the_next_interval():
    """An attempt that hangs until the cycle deadline cancels it, or raises, still uses up its
    interval, and reports unknown rather than the previous interval's healthy."""
    clock = _FakeClock()
    throttle = _ThrottledProbe(300, clock=clock)
    never_answers = asyncio.Event()  # deliberately never set
    calls = 0

    async def probe():
        nonlocal calls
        calls += 1
        if calls == 2:
            await never_answers.wait()
        if calls == 3:
            raise RuntimeError("bug")
        return _pacs_entry("healthy", 40)

    assert await throttle.run(probe) == _pacs_entry("healthy", 40)
    clock.now += 300
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(throttle.run(probe), 0.01)
    clock.now += 30
    assert await throttle.run(probe) == _pacs_entry("unknown")
    clock.now += 270
    with pytest.raises(RuntimeError):
        await throttle.run(probe)
    clock.now += 30
    assert await throttle.run(probe) == _pacs_entry("unknown")
    assert calls == 3
    clock.now += 270
    assert await throttle.run(probe) == _pacs_entry("healthy", 40)


# ---- current_snapshot / run_health_collector ----


def test_current_snapshot_is_none_before_first_collection():
    assert current_snapshot() is None


@pytest.mark.asyncio
async def test_run_health_collector_caches_snapshot_while_alive_and_clears_on_exit():
    seen_during_loop: list[dict | None] = []

    async def fake_sleep(seconds):
        # Observe the cache from inside the live loop (between cycles), then stop.
        seen_during_loop.append(current_snapshot())
        raise asyncio.CancelledError()

    with (
        patch(
            "trust_api.services.health_collector.collect_once",
            new_callable=AsyncMock,
            return_value={"services": {}, "collected_at": "now"},
        ) as mock_collect,
        patch("trust_api.services.health_collector.asyncio.sleep", side_effect=fake_sleep),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_health_collector()

    mock_collect.assert_called_once()
    assert seen_during_loop == [{"services": {}, "collected_at": "now"}]
    # Exit (shutdown or death) clears the cache so the poller can't ride stale data.
    assert current_snapshot() is None


@pytest.mark.asyncio
async def test_run_health_collector_continues_on_collection_error():
    seen_during_loop: list[dict | None] = []

    async def fake_sleep(seconds):
        seen_during_loop.append(current_snapshot())
        if len(seen_during_loop) >= 2:
            raise asyncio.CancelledError()

    with (
        patch(
            "trust_api.services.health_collector.collect_once",
            new_callable=AsyncMock,
            side_effect=[Exception("probe explosion"), {"services": {}, "collected_at": "recovered"}],
        ) as mock_collect,
        patch("trust_api.services.health_collector.asyncio.sleep", side_effect=fake_sleep),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_health_collector()

    # The loop survived the failure and ran a second cycle, which recovered.
    assert mock_collect.call_count == 2
    assert seen_during_loop == [None, {"services": {}, "collected_at": "recovered"}]


@pytest.mark.asyncio
async def test_run_health_collector_abandons_a_hung_cycle_and_drops_the_snapshot(caplog):
    """A probe that HANGS (rather than raising) must not wedge the loop.

    Without a cycle deadline the loop never reaches its sleep, the cached snapshot
    is never refreshed or dropped, and the poller keeps attaching it every 5s while
    the hub re-stamps it fresh — rendering frozen data as live indefinitely, the
    exact failure the drop-on-failure logic exists to prevent (and which raises no
    exception, so none of the other guards fire).
    """
    seen_during_loop: list[dict | None] = []
    never_completes = asyncio.Event()  # deliberately never set

    async def hang(client):
        await never_completes.wait()

    async def fake_sleep(seconds):
        seen_during_loop.append(current_snapshot())
        raise asyncio.CancelledError()

    health_collector._snapshot = {"services": {}, "collected_at": "stale"}

    with (
        patch("trust_api.services.health_collector.collect_once", side_effect=hang),
        patch.object(health_collector, "_CYCLE_TIMEOUT_SECONDS", 0.01),
        patch("trust_api.services.health_collector.asyncio.sleep", side_effect=fake_sleep),
        caplog.at_level("ERROR"),
    ):
        # Bound the test itself: without the fix this never returns, and a hung
        # test is a worse failure signal than an assertion.
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run_health_collector(), 5)

    # The stale snapshot was dropped before the loop slept, so the next heartbeat
    # goes bodyless rather than re-publishing frozen data.
    assert seen_during_loop == [None]
    assert any("exceeded" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_probe_tcp_survives_a_hanging_teardown():
    """writer.wait_closed() can block on a half-open connection; the except clause
    catches raises, not hangs, so the teardown needs its own deadline or it wedges
    the whole collection cycle."""
    writer = MagicMock()
    stuck = asyncio.Event()  # deliberately never set

    async def never_closes():
        await stuck.wait()

    writer.wait_closed = never_closes

    async def fake_open_connection(host, port):
        return MagicMock(), writer

    with (
        patch("trust_api.services.health_collector.asyncio.open_connection", side_effect=fake_open_connection),
        patch.object(health_collector, "_TEARDOWN_TIMEOUT_SECONDS", 0.01),
    ):
        result = await asyncio.wait_for(_probe_tcp("omop-db", 5432), 5)

    # The connect already proved liveness — a stuck close must not change the verdict.
    assert result["status"] == "healthy"


@pytest.mark.asyncio
async def test_run_health_collector_clears_snapshot_when_the_loop_dies():
    """If the loop itself dies (scaffolding failure, cancellation), the cached
    snapshot must not survive it — a still-alive poller would otherwise keep
    attaching frozen data that the hub re-stamps as fresh."""
    with (
        patch(
            "trust_api.services.health_collector.collect_once",
            new_callable=AsyncMock,
            return_value={"services": {}, "collected_at": "t0"},
        ),
        patch(
            "trust_api.services.health_collector.asyncio.sleep",
            side_effect=RuntimeError("event loop scaffolding failure"),
        ),
    ):
        with pytest.raises(RuntimeError):
            await run_health_collector()

    assert current_snapshot() is None


@pytest.mark.asyncio
async def test_run_health_collector_drops_snapshot_when_a_later_cycle_fails():
    """A failing collector must NOT keep riding its last good snapshot: the hub
    re-stamps freshness on every heartbeat, so retaining stale data would render
    week-old statuses as current forever. Dropping to None makes the heartbeat go
    bodyless and the UI honestly report No data via its staleness window.

    Observed from INSIDE the loop: the loop's ``finally`` clears the snapshot on any
    exit, so asserting after it returns would pass even with the drop reverted.
    """
    seen_during_loop: list[dict | None] = []

    async def fake_sleep(seconds):
        seen_during_loop.append(current_snapshot())
        if len(seen_during_loop) >= 2:
            raise asyncio.CancelledError()

    with (
        patch(
            "trust_api.services.health_collector.collect_once",
            new_callable=AsyncMock,
            side_effect=[{"services": {}, "collected_at": "t0"}, Exception("probe explosion")],
        ),
        patch("trust_api.services.health_collector.asyncio.sleep", side_effect=fake_sleep),
    ):
        with pytest.raises(asyncio.CancelledError):
            await run_health_collector()

    # Good cycle publishes; the failed cycle drops it rather than re-publishing.
    assert seen_during_loop == [{"services": {}, "collected_at": "t0"}, None]


# ---- _probe_omop: the backend decides how OMOP is reachable (FLIP#13) ----


@pytest.mark.asyncio
async def test_probe_omop_uses_the_tcp_connect_on_the_postgres_backend(monkeypatch):
    """Unchanged default: a local Postgres is a port on the trust network, and trust-api
    deliberately carries no database driver."""
    monkeypatch.setattr(health_collector, "OMOP_BACKEND", "postgres")
    with patch(
        "trust_api.services.health_collector._probe_tcp",
        new_callable=AsyncMock,
        return_value=_fixed_entry("healthy"),
    ) as probe_tcp:
        result = await _probe_omop(AsyncMock())

    probe_tcp.assert_awaited_once()
    assert result["status"] == "healthy"


@pytest.mark.asyncio
async def test_probe_omop_asks_data_access_api_on_the_snowflake_backend(monkeypatch):
    """A Snowflake account is not a TCP port on the trust network, so a port probe could only
    ever answer "down". The service that holds the driver reports instead."""
    monkeypatch.setattr(health_collector, "OMOP_BACKEND", "snowflake")
    client = AsyncMock()
    client.get.return_value = _response(body={"status": "ok", "backend": "snowflake"})

    result = await _probe_omop(client)

    assert client.get.await_args.args[0].endswith("/health/omop")
    assert result["status"] in {"healthy", "degraded"}


@pytest.mark.asyncio
async def test_probe_omop_is_down_when_the_warehouse_is_unreachable(monkeypatch):
    monkeypatch.setattr(health_collector, "OMOP_BACKEND", "snowflake")
    client = AsyncMock()
    client.get.return_value = _response(body={"status": "down", "backend": "snowflake"})

    assert (await _probe_omop(client))["status"] == "down"


@pytest.mark.asyncio
async def test_probe_omop_is_down_when_the_probe_endpoint_errors(monkeypatch):
    monkeypatch.setattr(health_collector, "OMOP_BACKEND", "snowflake")
    client = AsyncMock()
    client.get.side_effect = RuntimeError("connection refused")

    assert (await _probe_omop(client))["status"] == "down"


@pytest.mark.asyncio
async def test_probe_omop_is_unknown_when_the_body_cannot_be_read(monkeypatch):
    """A 2xx this probe cannot parse proves nothing about the warehouse either way."""
    monkeypatch.setattr(health_collector, "OMOP_BACKEND", "snowflake")
    client = AsyncMock()
    client.get.return_value = _response(json_error=True)

    assert (await _probe_omop(client))["status"] == "unknown"


# ---- more than one PACS registered (FLIP#2015) ----

# imaging-api's id-less ping: the default PACS's status, and every queryable PACS listed, not pinged.
_TWO_MORE_PACS = {
    "successful": True,
    "registered": [
        {"pacsId": 7, "aeTitle": "ORTHANC", "default": False},
        {"pacsId": 9, "aeTitle": "HOSPITAL_PACS", "default": True},
        {"pacsId": 11, "aeTitle": "ARCHIVE", "default": False},
    ],
}


def _clock(*readings):
    """time.monotonic readings, the last repeated: patching it reaches the event loop too, which reads it."""
    return itertools.chain(readings, itertools.repeat(readings[-1]))


def _pacs_client(default_body=_TWO_MORE_PACS, **by_id):
    """A client whose id-less ping answers ``default_body`` and whose ping of PACS <id> answers ``by_id["p<id>"]``:
    a dict is the JSON body, an exception is raised, and a missing id answers successful."""
    seen = []

    async def get(url, **kwargs):
        seen.append(url)
        if url.endswith("/imaging/ping_pacs"):
            return _response(200, default_body)
        outcome = by_id.get(f"p{url.rsplit('/', 1)[1]}", {"successful": True})
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome if isinstance(outcome, MagicMock) else _response(200, outcome)

    client = AsyncMock()
    client.get.side_effect = get
    return client, seen


@pytest.mark.asyncio
async def test_probe_dicom_pings_each_pacs_beside_the_default_by_id():
    client, seen = _pacs_client(p7={"successful": True}, p11={"successful": False})

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=_clock(10.0, 10.25)):
        result = await _probe_dicom(client)

    assert result == {
        "status": "healthy",
        "version": None,
        "response_ms": 250,
        "others": {"dicom-7": _pacs_entry("healthy"), "dicom-11": _pacs_entry("down")},
    }
    assert sorted(url.rsplit("/imaging/", 1)[1] for url in seen) == ["ping_pacs", "ping_pacs/11", "ping_pacs/7"]


@pytest.mark.asyncio
async def test_a_pacs_beside_the_default_that_does_not_answer_is_down_and_leaves_the_default_alone():
    """XNAT's echo of a PACS it cannot reach outlasts the probe by minutes (FLIP#2015, measured ~135 s).

    It costs that PACS's own entry: the default PACS keeps its status and the latency of its own ping."""
    client, _ = _pacs_client(p7=httpx.ReadTimeout("timed out"))

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=_clock(10.0, 10.25)):
        result = await _probe_dicom(client)

    assert result == {
        "status": "healthy",
        "version": None,
        "response_ms": 250,
        "others": {"dicom-7": _pacs_entry("down"), "dicom-11": _pacs_entry("healthy")},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [httpx.ConnectError("refused"), _response(500), _response(json_error=True), ["not", "an", "object"]],
    ids=["imaging-api unreachable", "HTTP error", "unparseable body", "not an object"],
)
async def test_a_pacs_beside_the_default_whose_ping_proves_nothing_is_unknown(outcome):
    client, _ = _pacs_client(p7=outcome)

    result = await _probe_dicom(client)

    assert result["status"] == "healthy"
    assert result["others"] == {"dicom-7": _pacs_entry("unknown"), "dicom-11": _pacs_entry("healthy")}


@pytest.mark.asyncio
async def test_the_pacs_beside_the_default_are_pinged_concurrently():
    """Each other PACS can take the whole probe timeout, so one after another they would outlast the cycle."""
    both_started = asyncio.Event()
    started = []

    async def get(url, **kwargs):
        if url.endswith("/imaging/ping_pacs"):
            return _response(200, _TWO_MORE_PACS)
        started.append(url)
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), 1)
        return _response(200, {"successful": True})

    client = AsyncMock()
    client.get.side_effect = get

    result = await _probe_dicom(client)

    assert result["others"] == {"dicom-7": _pacs_entry("healthy"), "dicom-11": _pacs_entry("healthy")}


@pytest.mark.asyncio
async def test_probe_dicom_reports_the_other_pacs_when_the_default_is_down():
    client, _ = _pacs_client({**_TWO_MORE_PACS, "successful": False})

    result = await _probe_dicom(client)

    assert result["status"] == "down"
    assert set(result["others"]) == {"dicom-7", "dicom-11"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "registered",
    [
        None,
        "two",
        [{"pacsId": 9, "default": True}],
        [{"pacsId": True, "default": False}, {"pacsId": "8", "default": False}, {"pacsId": 8}, "x"],
    ],
    ids=["an older imaging-api", "not a list", "the default alone", "items with no usable id"],
)
async def test_probe_dicom_with_no_other_pacs_reports_the_entry_alone(registered):
    client, seen = _pacs_client({"successful": True, "registered": registered})

    with patch("trust_api.services.health_collector.time.monotonic", side_effect=_clock(10.0, 10.25)):
        result = await _probe_dicom(client)

    assert result == _pacs_entry("healthy", 250)
    assert len(seen) == 1, "no PACS pinged beside the default"


@pytest.mark.asyncio
async def test_collect_once_reports_each_other_pacs_as_a_roster_entry_the_hub_accepts():
    """``dicom`` stays the default PACS, shaped as before; the others are entries of their own."""
    pacs_client, _ = _pacs_client(p11={"successful": False})

    async def fake_get(url, **kwargs):
        if "/imaging/ping_pacs" in url:
            return await pacs_client.get(url, **kwargs)
        return _response(200, {"status": "ok"})

    mock_client = AsyncMock()
    mock_client.get.side_effect = fake_get

    with patch(
        "trust_api.services.health_collector.asyncio.open_connection",
        side_effect=ConnectionRefusedError("refused"),
    ):
        first = await collect_once(mock_client)
        # The next cycle reports the throttled ping's last result, the other PACS included.
        second = await collect_once(mock_client)

    for services in (first["services"], second["services"]):
        assert set(services) == ROSTER | {"dicom-7", "dicom-11"}
        assert set(services["dicom"]) == {"status", "version", "response_ms"}
        assert services["dicom-7"] == _pacs_entry("healthy")
        assert services["dicom-11"] == _pacs_entry("down")
        # flip-api's _ServiceKey, and its cap of 16 entries.
        assert all(re.fullmatch(r"[a-z0-9-]{1,32}", key) for key in services)


@pytest.mark.asyncio
async def test_the_other_pacs_reported_fit_the_hubs_snapshot():
    registered = [{"pacsId": n, "default": False} for n in range(40)] + [{"pacsId": 3, "default": False}]
    client, seen = _pacs_client({"successful": True, "registered": registered})

    result = await _probe_dicom(client)

    assert list(result["others"]) == [f"dicom-{n}" for n in range(8)]
    assert len(seen) == 1 + 8, "only the PACS reported are pinged"
