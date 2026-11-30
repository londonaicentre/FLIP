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
"""The runtime proxy lets a ServerApp container reach exactly the Runtime routes it uses.

The same proxy image serves a second allowlist (runtime-routes.map), chosen by
FLEET_PROXY_ROUTES_MAP. These tests read flwr's own Runtime router, so a Flower bump that renames
or drops a route fails here, and a route that schedules automations or creates tasks stays refused.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
from flwr.supercore.routers.runtime.router import create_runtime_router

FLOWER_DIR = Path(__file__).resolve().parents[2]
PROXY_DIR = FLOWER_DIR / "fleet-proxy"
_ENTRY = re.compile(r'^\s*"(?P<method>[A-Z]+) (?P<uri>\S+)"\s+1;\s*$')

RUNTIME = {
    "acquire-task",
    "confirm-message-received",
    "get-nodes",
    "pull-messages",
    "pull-object",
    "pull-task-input",
    "push-logs",
    "push-messages",
    "push-object",
    "push-task-output",
    "send-task-heartbeat",
}


def _read(path: Path) -> str:
    if not path.is_file():
        pytest.fail(f"{path} not found")
    return path.read_text()


@pytest.fixture(scope="module")
def runtime_allowlist() -> set[tuple[str, str]]:
    text = _read(PROXY_DIR / "runtime-routes.map")
    assert 'map "$request_method $request_uri" $fleet_route_allowed {' in text
    assert re.search(r"^\s*default 0;$", text, re.MULTILINE)
    return {(m["method"], m["uri"]) for line in text.splitlines() if (m := _ENTRY.match(line))}


def flwr_runtime_routes() -> set[tuple[str, str]]:
    # create_runtime_router wraps the routes in an included router; the originals hold the paths.
    router = create_runtime_router("SuperLink")
    return {
        (method, route.path)
        for included in router.routes
        for route in included.original_router.routes  # type: ignore[attr-defined]
        for method in route.methods or ()
    }


def test_runtime_allowlist_is_exactly_the_serverapp_set(runtime_allowlist):
    assert runtime_allowlist == {("POST", f"/v1/runtime/{r}") for r in RUNTIME}


def test_every_allowlisted_route_exists_in_flwr(runtime_allowlist):
    assert runtime_allowlist <= flwr_runtime_routes()


def test_scheduling_and_task_creation_are_refused(runtime_allowlist):
    assert not {u for _, u in runtime_allowlist} & {"/v1/runtime/start-automation", "/v1/runtime/create-task"}


def test_the_template_includes_the_chosen_map():
    template = _read(PROXY_DIR / "templates" / "fleet-proxy.conf.template")
    assert "include ${FLEET_PROXY_ROUTES_MAP};" in template
    assert template.index("include ${FLEET_PROXY_ROUTES_MAP};") < template.index("server {")


def test_the_image_defaults_to_the_fleet_map_and_ships_both():
    dockerfile = _read(PROXY_DIR / "Dockerfile")
    assert "FLEET_PROXY_ROUTES_MAP=/etc/nginx/fleet-routes.map" in dockerfile
    assert "COPY runtime-routes.map /etc/nginx/runtime-routes.map" in dockerfile
    assert "include /etc/nginx/fleet-routes.map;" not in _read(PROXY_DIR / "nginx.conf")


@pytest.mark.parametrize(
    ("routes_map", "map_file", "path"),
    [
        (None, "fleet-routes.map", "/v1/fleet/get-run"),
        ("/etc/nginx/fleet-routes.map", "fleet-routes.map", "/v1/fleet/get-run"),
        ("/etc/nginx/runtime-routes.map", "runtime-routes.map", "/v1/runtime/acquire-task"),
    ],
)
def test_the_health_check_probes_a_route_the_active_map_allows(tmp_path, routes_map, map_file, path):
    script = PROXY_DIR / "healthcheck.sh"
    _read(script)
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\necho "$@" > "$CURL_ARGS"\nprintf 401\n')
    curl.chmod(0o755)
    args = tmp_path / "args"
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "CURL_ARGS": str(args)}
    env.pop("FLEET_PROXY_ROUTES_MAP", None)
    if routes_map:
        env["FLEET_PROXY_ROUTES_MAP"] = routes_map
    result = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert args.read_text().strip().endswith(path)
    assert f'"POST {path}" 1;' in _read(PROXY_DIR / map_file)


def test_the_health_check_names_the_proxy_mode_that_failed(tmp_path):
    script = PROXY_DIR / "healthcheck.sh"
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/sh\nprintf 404\n")
    curl.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}
    env["FLEET_PROXY_ROUTES_MAP"] = "/etc/nginx/runtime-routes.map"
    result = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 1
    assert "runtime proxy" in result.stderr
