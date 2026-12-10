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
"""``deploy-centralhub`` moves Flower's proxy sidecars and ServerApp to the deployed tag with the SuperLink.

Each proxy's allowlist must match the SuperLink's flwr (the fleet proxy, FLIP#1517; the runtime proxy, #2162), and
only Terraform sets a sidecar's image otherwise, so a ``TAG=`` deploy that swapped the SuperLink alone would leave a
proxy 404ing a newer flwr's routes. The ServerApp (``fl-serverapp-net-1``, #2162) runs the SuperLink's image, its
supervisor and flip-utils, so on a Flower estate it is one of the services deployed and rolled back.

These tests run the real target with ``aws`` and ``curl`` stubbed on PATH (no credentials, no network) and read
back the task definitions it registers. The stub fails ``aws ecs wait`` so the run stops there, before the UI
deploy that follows a successful one.
"""

import json
from pathlib import Path

from stub_make import StubRun, run_make_with_stubs

REGISTRY = "ghcr.io/londonaicentre/"
TAG = "sha-abc1234"
DIGEST = "sha256:" + "a" * 64

STUB_AWS = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$CALLS"
prev="" service="" td="" input=""
for arg in "$@"; do
    case "$prev" in
        --services|--service) service="$arg" ;;
        --task-definition) td="$arg" ;;
        --cli-input-json) input="${arg#file://}" ;;
    esac
    prev="$arg"
done
arn="arn:aws:ecs:eu-west-2:000000000000:task-definition"
case "$2" in
    describe-services) echo "$arn/$service:7" ;;
    describe-task-definition) family="${td##*/}"; cat "$FIXTURES/${family%:*}.json" ;;
    register-task-definition)
        family="$(jq -r .family "$input")"
        cp "$input" "$OUT/$family.json"
        echo "$arn/$family:8" ;;
    update-service) echo "$service" ;;
    wait) exit 1 ;;
    *) echo "unexpected aws call: $*" >&2; exit 1 ;;
esac
"""

# The GHCR token, then the manifest probe's status code: 404 for a repository named in
# $MISSING_REPO, else published. Each manifest probe is logged to $CALLS. A manifest read without
# -I is the architecture check: both architectures, or amd64 alone for a repository in $AMD64_ONLY_REPO.
STUB_CURL = """#!/usr/bin/env bash
case "$*" in
    *ghcr.io/token*) echo '{"token":"probe"}' ;;
    -fsSL*/manifests/*)
        arches='{"platform":{"architecture":"amd64"}}'
        if [ -z "${AMD64_ONLY_REPO:-}" ] || [[ "$*" != *"/v2/londonaicentre/${AMD64_ONLY_REPO}/manifests/"* ]]; then
            arches="$arches,"'{"platform":{"architecture":"arm64"}}'
        fi
        echo "{\\"manifests\\":[$arches]}" ;;
    *)
        printf 'curl %s\\n' "$*" >>"$CALLS"
        if [ -n "${MISSING_REPO:-}" ] && [[ "$*" == *"/v2/londonaicentre/${MISSING_REPO}/manifests/"* ]]; then
            printf 404
        else
            printf 200
        fi ;;
esac
"""


def _task_definition(family: str, containers: list[tuple[str, str]], arch: str = "") -> dict:
    platform = {"runtimePlatform": {"cpuArchitecture": arch, "operatingSystemFamily": "LINUX"}} if arch else {}
    return {
        "taskDefinition": {
            "taskDefinitionArn": f"arn:aws:ecs:eu-west-2:000000000000:task-definition/{family}:7",
            "revision": 7,
            "status": "ACTIVE",
            "family": family,
            "containerDefinitions": [{"name": name, "image": image, "essential": True} for name, image in containers],
            **platform,
        },
        "tags": [],
    }


SERVERAPP = ("fl-serverapp-net-1", f"{REGISTRY}flower-superlink:sha-0000000")


def _run(
    tmp_path: Path,
    fl_server_containers: list[tuple[str, str]],
    fl_api_image: str,
    backend: str = "flower",
    arch: str = "",
    **env: str,
) -> StubRun:
    """Run ``make deploy-centralhub TAG=…`` against the stubs; ``registered/`` gets each new task definition."""
    fixtures, out = tmp_path / "fixtures", tmp_path / "registered"
    fixtures.mkdir()
    out.mkdir()
    families = {
        "flip-api": [("flip-api", f"{REGISTRY}flip-api:sha-0000000")],
        "fl-api-net-1": [("fl-api-net-1", fl_api_image)],
        "fl-server-net-1": fl_server_containers,
        "fl-serverapp-net-1": [SERVERAPP],
    }
    for family, containers in families.items():
        (fixtures / f"{family}.json").write_text(json.dumps(_task_definition(family, containers, arch)))
    return run_make_with_stubs(
        tmp_path,
        "deploy-centralhub",
        {"aws": STUB_AWS, "curl": STUB_CURL},
        {"FIXTURES": str(fixtures), "OUT": str(out), **env},
        TAG=TAG,
        FL_BACKEND=backend,
    )


def _deploy(
    tmp_path: Path,
    fl_server_containers: list[tuple[str, str]],
    fl_api_image: str,
    backend: str = "flower",
    arch: str = "",
) -> dict[str, dict]:
    """A deploy that registers and repoints every service; returns the registered task definitions by family."""
    run = _run(tmp_path, fl_server_containers, fl_api_image, backend, arch)
    # Every service is registered and repointed before the stubbed wait fails the run.
    assert run.returncode != 0, run.output
    assert "did not stabilise" in run.output, run.output
    registered = {path.stem: json.loads(path.read_text()) for path in (tmp_path / "registered").glob("*.json")}
    services = ["fl-api-net-1", "fl-server-net-1", "flip-api"]
    assert sorted(registered) == sorted(services + (["fl-serverapp-net-1"] if backend == "flower" else [])), run.output
    return registered


def _images(task_definition: dict) -> dict[str, str]:
    return {c["name"]: c["image"] for c in task_definition["containerDefinitions"]}


def test_a_flower_deploy_moves_both_proxies_and_the_serverapp_to_the_deployed_tag(tmp_path: Path) -> None:
    registered = _deploy(
        tmp_path,
        [
            ("fl-server-net-1", f"{REGISTRY}flower-superlink:v1.2.3@{DIGEST}"),
            ("fleet-proxy", f"{REGISTRY}flower-fleet-proxy:v1.2.3"),
            ("runtime-proxy", f"{REGISTRY}flower-fleet-proxy:v1.2.0"),
        ],
        f"{REGISTRY}flower-fl-api:v1.2.3@{DIGEST}",
    )
    assert _images(registered["fl-server-net-1"]) == {
        "fl-server-net-1": f"{REGISTRY}flower-superlink:{TAG}",
        "fleet-proxy": f"{REGISTRY}flower-fleet-proxy:{TAG}",
        "runtime-proxy": f"{REGISTRY}flower-fleet-proxy:{TAG}",
    }
    assert _images(registered["fl-serverapp-net-1"]) == {"fl-serverapp-net-1": f"{REGISTRY}flower-superlink:{TAG}"}


def test_the_proxy_keeps_its_own_repository_and_a_registry_port(tmp_path: Path) -> None:
    registered = _deploy(
        tmp_path,
        [
            ("fleet-proxy", f"registry.example:5000/flip/flower-fleet-proxy:sha-0000000@{DIGEST}"),
            ("fl-server-net-1", f"{REGISTRY}flower-superlink:sha-0000000"),
        ],
        f"{REGISTRY}flower-fl-api:sha-0000000",
    )
    proxy_image = _images(registered["fl-server-net-1"])["fleet-proxy"]
    assert proxy_image == f"registry.example:5000/flip/flower-fleet-proxy:{TAG}"


def test_an_nvflare_deploy_swaps_the_server_alone(tmp_path: Path) -> None:
    registered = _deploy(
        tmp_path,
        [("fl-server-net-1", f"{REGISTRY}flare-fl-server:sha-0000000")],
        f"{REGISTRY}flare-fl-api:sha-0000000",
        backend="nvflare",
    )
    assert _images(registered["fl-server-net-1"]) == {"fl-server-net-1": f"{REGISTRY}flare-fl-server:{TAG}"}
    assert _images(registered["fl-api-net-1"]) == {"fl-api-net-1": f"{REGISTRY}flare-fl-api:{TAG}"}
    assert _images(registered["flip-api"]) == {"flip-api": f"{REGISTRY}flip-api:{TAG}"}


def test_a_missing_proxy_image_stops_the_deploy_before_anything_moves(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            ("fl-server-net-1", f"{REGISTRY}flower-superlink:sha-0000000"),
            ("fleet-proxy", f"{REGISTRY}flower-fleet-proxy:sha-0000000"),
        ],
        f"{REGISTRY}flower-fl-api:sha-0000000",
        MISSING_REPO="flower-fleet-proxy",
    )
    assert run.returncode != 0, run.output
    assert f"{REGISTRY}flower-fleet-proxy:{TAG} not found in GHCR" in run.output, run.output
    assert not any("register-task-definition" in call for call in run.calls), run.calls
    # The proxy is checked as an image of its own, not vouched for by the SuperLink's check.
    assert any(f"/v2/londonaicentre/flower-fleet-proxy/manifests/{TAG}" in call for call in run.calls), run.calls


def test_a_digest_only_runtime_proxy_reference_is_refused_before_anything_moves(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            ("fl-server-net-1", f"{REGISTRY}flower-superlink:sha-0000000"),
            ("fleet-proxy", f"{REGISTRY}flower-fleet-proxy:sha-0000000"),
            ("runtime-proxy", f"{REGISTRY}flower-fleet-proxy@{DIGEST}"),
        ],
        f"{REGISTRY}flower-fl-api:sha-0000000",
    )
    assert run.returncode != 0, run.output
    assert "fl-server-net-1 runtime-proxy: digest-only image" in run.output, run.output
    assert not any("register-task-definition" in call for call in run.calls), run.calls


def test_a_digest_only_proxy_reference_is_refused_before_anything_moves(tmp_path: Path) -> None:
    run = _run(
        tmp_path,
        [
            ("fl-server-net-1", f"{REGISTRY}flower-superlink:sha-0000000"),
            ("fleet-proxy", f"{REGISTRY}flower-fleet-proxy@{DIGEST}"),
        ],
        f"{REGISTRY}flower-fl-api:sha-0000000",
    )
    assert run.returncode != 0, run.output
    assert "digest-only image" in run.output, run.output
    assert not any("register-task-definition" in call for call in run.calls), run.calls


NVFLARE_SERVER = [("fl-server-net-1", f"{REGISTRY}flare-fl-server:sha-0000000")]


def test_an_arm64_deploy_keeps_the_architecture(tmp_path: Path) -> None:
    """The hub's tasks run on ARM64 Fargate (FLIP#2199): a deploy must not register an x86 revision."""
    registered = _deploy(tmp_path, NVFLARE_SERVER, f"{REGISTRY}flare-fl-api:sha-0000000", "nvflare", "ARM64")
    for family, task_definition in registered.items():
        assert task_definition["runtimePlatform"]["cpuArchitecture"] == "ARM64", family


def test_an_arm64_service_refuses_an_image_with_no_arm64_build(tmp_path: Path) -> None:
    """ECS registers the task definition either way, then never starts the task."""
    run = _run(
        tmp_path,
        NVFLARE_SERVER,
        f"{REGISTRY}flare-fl-api:sha-0000000",
        "nvflare",
        "ARM64",
        AMD64_ONLY_REPO="flare-fl-api",
    )
    assert run.returncode != 0, run.output
    assert f"{REGISTRY}flare-fl-api:{TAG} has no arm64 build" in run.output, run.output
    assert not any("register-task-definition" in call for call in run.calls), run.calls


def test_an_x86_service_still_takes_an_amd64_only_image(tmp_path: Path) -> None:
    fl_api = f"{REGISTRY}flare-fl-api:sha-0000000"
    run = _run(tmp_path, NVFLARE_SERVER, fl_api, "nvflare", AMD64_ONLY_REPO="flare-fl-api")
    assert "did not stabilise" in run.output, run.output
    assert sum("register-task-definition" in call for call in run.calls) == 3, run.calls
