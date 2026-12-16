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

"""The web-proxy image, built and run: one HTTPS listener per trust web UI (FLIP#2549).

Each listener is switched on by its WEB_PROXY_<NAME>_UPSTREAM and fronts one app from its own port, so
plain HTTP redirects to https, and XNAT's session cookie never reaches Orthanc or MONAI Label. A stub
nginx stands in for the three apps and answers with the Cookie header it was sent. A renewed certificate is
served without a restart (FLIP#2613).

Needs a Docker daemon, so it runs only with WEB_PROXY_IMAGE_TESTS=1: the CI job sets it, and a laptop
whose Docker runs other work is left alone.
"""

import os
import re
import ssl
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

NGINX_DIR = Path(__file__).resolve().parents[1] / "nginx"
NGINX_VERSION = re.search(r"^NGINX_VERSION=(\S+)$", (NGINX_DIR.parent / ".env").read_text(), re.M)[1]  # type: ignore[index]
LISTENERS = {"xnat": 8443, "orthanc": 8444, "monailabel": 8445}
STUB_PORTS = {"xnat": 8080, "orthanc": 8042, "monailabel": 8030}
STUB_CONF = (
    "events {} http { server { listen 8080; listen 8042; listen 8030;"
    ' location / { add_header Set-Cookie "app$server_port=1";'
    ' return 200 "app=$server_port cookie=$http_cookie\\n"; } } }'
)

pytestmark = pytest.mark.skipif(os.environ.get("WEB_PROXY_IMAGE_TESTS") != "1", reason="needs WEB_PROXY_IMAGE_TESTS=1")


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=300)


@pytest.fixture(scope="module")
def image() -> Iterator[str]:
    tag = f"web-proxy-test:{uuid.uuid4().hex[:8]}"
    _docker("build", "-q", "--build-arg", f"NGINX_VERSION={NGINX_VERSION}", "-t", tag, str(NGINX_DIR))
    yield tag
    _docker("rmi", "-f", tag, check=False)


@pytest.fixture(scope="module")
def network() -> Iterator[str]:
    """A network with the stub answering as xnat-web, orthanc and monailabel."""
    name = f"web-proxy-test-{uuid.uuid4().hex[:8]}"
    _docker("network", "create", name)
    stub = f"{name}-stub"
    _docker(
        "run", "-d", "--name", stub, "--network", name,
        "--network-alias", "xnat-web", "--network-alias", "orthanc", "--network-alias", "monailabel",
        f"nginx:{NGINX_VERSION}",
        "sh", "-c", f"printf '%s' '{STUB_CONF}' > /etc/nginx/nginx.conf && exec nginx -g 'daemon off;'",
    )  # fmt: skip
    yield name
    _docker("rm", "-f", stub, check=False)
    _docker("network", "rm", name, check=False)


class Proxy:
    def __init__(self, container: str, tls: Path) -> None:
        self.container = container
        self.tls = tls

    def port(self, listener: str) -> str:
        out = _docker("port", self.container, f"{LISTENERS[listener]}/tcp", check=False).stdout
        return out.splitlines()[0].rsplit(":", 1)[1] if out else ""

    def curl(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["curl", "-sS", "--max-time", "10", *args], capture_output=True, text=True, timeout=30, check=False
        )

    def https(self, listener: str, path: str = "/", *args: str) -> subprocess.CompletedProcess[str]:
        url = f"https://127.0.0.1:{self.port(listener)}{path}"
        return self.curl("--cacert", str(self.tls / "ca.crt"), *args, url)


def _start(image: str, network: str, tmp_path: Path, env: dict[str, str], tls: Path | None = None) -> tuple[str, Path]:
    if tls is None:
        tls = tmp_path / f"tls-{uuid.uuid4().hex[:6]}"
        tls.mkdir(mode=0o777)
        tls.chmod(0o777)
    name = f"{network}-proxy-{uuid.uuid4().hex[:6]}"
    args = ["run", "-d", "--name", name, "--network", network, "-v", f"{tls}:/etc/nginx/tls"]
    for port in LISTENERS.values():
        args += ["-p", f"127.0.0.1::{port}"]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    _docker(*args, image)
    return name, tls


def _wait_ready(proxy: Proxy, listener: str) -> None:
    for _ in range(60):
        if proxy.port(listener) and proxy.https(listener).returncode == 0:
            return
        time.sleep(0.5)
    logs = _docker("logs", proxy.container, check=False)
    pytest.fail(f"{listener} never answered over https:\n{logs.stdout}{logs.stderr}")


ALL_UPSTREAMS = {f"WEB_PROXY_{n.upper()}_UPSTREAM": f"{h}:{STUB_PORTS[n]}" for n, h in
                 (("xnat", "xnat-web"), ("orthanc", "orthanc"), ("monailabel", "monailabel"))}  # fmt: skip


@pytest.fixture
def proxy_factory(image: str, network: str, tmp_path: Path) -> Iterator:
    started: list[str] = []

    def start(env: dict[str, str], tls: Path | None = None) -> Proxy:
        name, tls = _start(image, network, tmp_path, env, tls)
        started.append(name)
        return Proxy(name, tls)

    yield start
    for name in started:
        _docker("rm", "-f", name, check=False)


@pytest.fixture
def proxy(proxy_factory) -> Proxy:
    started = proxy_factory(ALL_UPSTREAMS)
    for listener in LISTENERS:
        _wait_ready(started, listener)
    return started


@pytest.mark.parametrize("listener", LISTENERS)
def test_plain_http_redirects_keeping_path_and_query(proxy: Proxy, listener: str):
    port = proxy.port(listener)
    result = proxy.curl("-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", f"http://127.0.0.1:{port}/a/b?c=1")

    assert result.stdout == f"301 https://127.0.0.1:{port}/a/b?c=1", result.stderr


@pytest.mark.parametrize("listener", LISTENERS)
def test_https_proxies_to_its_own_app(proxy: Proxy, listener: str):
    result = proxy.https(listener)

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"app={STUB_PORTS[listener]} "), result.stdout


@pytest.mark.parametrize(("listener", "cookie"), [("xnat", "JSESSIONID=x"), ("orthanc", ""), ("monailabel", "")])
def test_cookie_stripped_outside_xnat(proxy: Proxy, listener: str, cookie: str):
    result = proxy.https(listener, "/", "-H", "Cookie: JSESSIONID=x")

    assert result.stdout.strip().endswith(f"cookie={cookie}"), result.stdout


@pytest.mark.parametrize(("listener", "sets_cookie"), [("xnat", True), ("orthanc", False), ("monailabel", False)])
def test_only_xnat_sets_cookies(proxy: Proxy, listener: str, sets_cookie: bool):
    """Cookies are per host, not per port: one set by Orthanc or MONAI Label would also go to XNAT."""
    headers = proxy.https(listener, "/", "-D", "-", "-o", "/dev/null").stdout.lower()

    assert ("set-cookie:" in headers) is sets_cookie, headers
    if sets_cookie:
        assert "; secure" in headers, "the app sees plain http behind the proxy, so the proxy marks it Secure"


def test_the_ca_survives_a_restart(proxy_factory):
    """Clinicians install ca.crt once: a new proxy on the same folder keeps it, until the names change."""
    first = proxy_factory({"WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080", "WEB_TLS_HOSTNAMES": "xnat.example"})
    _wait_ready(first, "xnat")
    ca = (first.tls / "ca.crt").read_bytes()
    _docker("rm", "-f", first.container)

    again = proxy_factory({"WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080", "WEB_TLS_HOSTNAMES": "xnat.example"}, first.tls)
    _wait_ready(again, "xnat")
    assert (again.tls / "ca.crt").read_bytes() == ca
    _docker("rm", "-f", again.container)

    renamed = proxy_factory({"WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080", "WEB_TLS_HOSTNAMES": "web.example"}, first.tls)
    _wait_ready(renamed, "xnat")
    assert (renamed.tls / "ca.crt").read_bytes() != ca


def _site_pair(folder: Path, name: str) -> tuple[bytes, bytes]:
    """A site's certificate and key, as their PEM."""
    crt, key = folder / f"{name}.crt", folder / f"{name}.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}",
         "-keyout", key, "-out", crt],
        capture_output=True, check=True, timeout=60,
    )  # fmt: skip
    return crt.read_bytes(), key.read_bytes()


def _install(tls: Path, crt: bytes, key: bytes) -> None:
    """Put a pair in the folder as `make web-tls` does: each file written beside its place, then moved there."""
    for name, pem in (("tls.crt", crt), ("tls.key", key)):
        new = tls / f"{name}.new"
        new.write_bytes(pem)
        new.chmod(0o644)  # the image's uid is not the test's
        new.replace(tls / name)


def _wait_for(condition, what: str, proxy: Proxy) -> None:
    for _ in range(60):
        if condition():
            return
        time.sleep(0.5)
    pytest.fail(f"{what}:\n{_logs(proxy)}")


def _logs(proxy: Proxy) -> str:
    logs = _docker("logs", proxy.container, check=False)
    return logs.stdout + logs.stderr


def _serves(proxy: Proxy, crt: bytes) -> bool:
    try:
        served = ssl.get_server_certificate(("127.0.0.1", int(proxy.port("xnat"))), timeout=5)
    except (OSError, ValueError):  # not listening yet
        return False
    return served.strip() == crt.decode().strip()


def test_a_renewed_certificate_is_served_without_a_restart(proxy_factory, tmp_path: Path):
    """Nothing restarts web-proxy when a site renews its certificate, on Compose or on Kubernetes."""
    old, new, newer = (_site_pair(tmp_path, name) for name in ("old", "new", "newer"))
    tls = tmp_path / "site"
    tls.mkdir()
    tls.chmod(0o755)
    _install(tls, *old)
    proxy = proxy_factory({"WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080", "WEB_TLS_RELOAD_SECONDS": "1"}, tls)
    started_at = ("inspect", "-f", "{{.State.StartedAt}}", proxy.container)
    _wait_for(lambda: _serves(proxy, old[0]), "the first certificate was never served", proxy)
    started = _docker(*started_at).stdout

    _install(tls, *new)
    _wait_for(lambda: _serves(proxy, new[0]), "the renewed certificate was never served", proxy)

    # A pair nginx cannot use changes nothing, however often it is tried, and is logged once.
    for bad in ((newer[0], new[1]), (b"not a certificate\n", newer[1])):
        refusals = _logs(proxy).count("ERROR: the certificate changed")
        _install(tls, *bad)
        _wait_for(lambda seen=refusals: _logs(proxy).count("ERROR: the certificate changed") > seen, "no error", proxy)
        time.sleep(4)
        assert _logs(proxy).count("ERROR: the certificate changed") == refusals + 1
        assert _serves(proxy, new[0]), _logs(proxy)

    _install(tls, *newer)
    _wait_for(lambda: _serves(proxy, newer[0]), "the pair after a refused one was never served", proxy)
    assert _docker(*started_at).stdout == started


def test_a_read_only_folder_without_a_certificate_names_the_files(image: str, network: str, tmp_path: Path):
    """A Secret (webProxy.tls.existingSecret) is mounted read-only: one missing its keys must say so."""
    tls = tmp_path / "secret"
    tls.mkdir()
    (tls / "cert.pem").write_text("not the expected key name\n")
    name = f"{network}-proxy-{uuid.uuid4().hex[:6]}"
    result = _docker(
        "run", "--rm", "--name", name, "-v", f"{tls}:/etc/nginx/tls:ro", "-e", "WEB_PROXY_XNAT_UPSTREAM=x:8080", image,
        check=False,
    )  # fmt: skip

    assert result.returncode != 0
    assert "tls.crt" in result.stdout + result.stderr
    assert "tls.key" in result.stdout + result.stderr


def test_starts_with_an_absent_upstream(proxy_factory):
    started = proxy_factory({
        "WEB_PROXY_RESOLVER": "127.0.0.11",
        "WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080",
        "WEB_PROXY_MONAILABEL_UPSTREAM": "no-such-app:8030",
    })  # fmt: skip
    _wait_ready(started, "xnat")

    assert started.https("xnat").stdout.startswith("app=8080 ")
    assert started.https("monailabel", "/", "-o", "/dev/null", "-w", "%{http_code}").stdout == "502"


def test_only_enabled_listeners_listen(proxy_factory):
    started = proxy_factory({"WEB_PROXY_XNAT_UPSTREAM": "xnat-web:8080"})
    _wait_ready(started, "xnat")

    assert started.https("orthanc").returncode != 0


def test_no_listener_fails(proxy_factory):
    started = proxy_factory({})
    for _ in range(40):
        state = _docker("inspect", "-f", "{{.State.Running}} {{.State.ExitCode}}", started.container).stdout.split()
        if state[0] == "false":
            break
        time.sleep(0.5)
    logs = _docker("logs", started.container, check=False)

    assert state == ["false", "1"], state
    assert "WEB_PROXY_XNAT_UPSTREAM" in logs.stdout + logs.stderr
