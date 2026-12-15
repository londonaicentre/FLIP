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
"""Tests for the layers that carry configuration *to* configure-xnat.sh (FLIP#993).

test_configure_pacs.py proves the script does the right thing with the environment it is given.
Nothing proved it is given that environment, and every bug found while deploying this change lived
in the gap: the Makefile defaulted the web port to a literal that collided with a second trust, it
exported an empty AE title, and the compose file's ``${VAR:-default}`` cancelled the script's own
fail-loud guard. None of those are visible from inside the script.

The AE title also has consumers the script never sees — Orthanc's mocked-modality entry and
imaging-api, wired in ``trust/deploy/compose/compose_trust.{development,prod}.yml`` — and they take
the opposite form (``${VAR:-default}``) on purpose, because they default the value in code and have
no empty-value check of their own. The tests at the end cover that layer: the two forms are
reconciled by ``trust/Makefile`` refusing an explicitly-empty value before either stack runs.

These run make and read the deployment files; they never invoke docker.
"""

import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

XNAT_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = XNAT_DIR.parents[1]
SCRIPT = XNAT_DIR / "xnat" / "config" / "configure-xnat.sh"
COMPOSE = XNAT_DIR / "docker-compose-stack.yml"
REAL_PACS_OVERLAY = XNAT_DIR / "docker-compose-stack.real-pacs.yml"
TRUST_DIR = XNAT_DIR.parent
INIT_JOB = TRUST_DIR / "deploy" / "helm" / "templates" / "xnat-init-job.yaml"
# The trust-core compose files: the AE title's consumers outside the XNAT stack.
TRUST_COMPOSES = [TRUST_DIR / "deploy" / "compose" / f"compose_trust.{env}.yml" for env in ("development", "prod")]


def make_vars(*names: str, **overrides: str) -> dict[str, str]:
    """Resolves Make variables by evaluating them in a throwaway target.

    The probe is read as a second ``-f`` after the Makefile (``--eval`` needs make 3.82), so the
    values are the ones a real deploy would use. Only variables are expanded — no recipe from the
    Makefile itself runs, so this needs neither docker nor a swarm.

    Args:
        *names: Make variable names to resolve.
        **overrides: Command-line variable assignments (``KIT=GSTT``), as an operator would pass.

    Returns:
        dict[str, str]: Resolved value per requested name.
    """
    # One recipe line per variable: make splits a recipe on newlines, so a single multi-line echo
    # reaches the shell as several unterminated commands.
    probe = "__probe:\n" + "".join(f"\t@echo '{n}=$({n})'\n" for n in names)
    with tempfile.NamedTemporaryFile("w", suffix=".mk") as probe_mk:
        probe_mk.write(probe)
        probe_mk.flush()
        result = subprocess.run(
            ["make", "-f", "Makefile", "-f", probe_mk.name, "__probe", *(f"{k}={v}" for k, v in overrides.items())],
            cwd=XNAT_DIR,
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert result.returncode == 0, result.stdout + result.stderr
    resolved = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        if key in names:
            resolved[key] = value
    assert set(resolved) == set(names), f"unresolved: {set(names) - set(resolved)}"
    return resolved


def configurable_variables() -> set[str]:
    """Names the script reads with a bare-dash default — its operator-configurable knobs.

    ``${VAR-default}`` rather than ``${VAR:-default}`` is the script's marker for a value an
    operator may set and which must never silently fall back when set empty.
    """
    return set(re.findall(r'^([A-Z0-9_]+)="\$\{\1-', SCRIPT.read_text(), flags=re.MULTILINE))


def compose_environment() -> dict[str, str]:
    """The xnat-web service's ``environment:`` list, as {name: raw value}."""
    entries = {}
    for line in COMPOSE.read_text().splitlines():
        match = re.match(r"\s*-\s+([A-Z0-9_]+)=(.*)$", line)
        if match:
            entries[match.group(1)] = match.group(2)
    return entries


def test_every_script_knob_is_wired_through_compose():
    """A knob the compose file does not pass is one a kit file can set with no effect."""
    missing = configurable_variables() - set(compose_environment())
    assert not missing, f"configure-xnat.sh reads {sorted(missing)}, but docker-compose-stack.yml never passes them"


def test_every_script_knob_is_wired_through_the_helm_init_job():
    """Same contract on the Kubernetes path, which runs the same script from the same image.

    The two deployments drifted apart once already: imaging-api was given the DICOM port but not
    the AE title, so k8s trusts ran with a receiver XNAT would not answer to.
    """
    declared = set(re.findall(r"- name: ([A-Z0-9_]+)", INIT_JOB.read_text()))
    missing = configurable_variables() - declared
    assert not missing, f"configure-xnat.sh reads {sorted(missing)}, but xnat-init-job.yaml never sets them"


def test_compose_defaults_do_not_cancel_the_scripts_empty_check():
    """``${VAR:-default}`` substitutes for a set-but-empty variable; ``${VAR-default}`` does not.

    With the colon form an operator who writes ``PACS_HOST=`` in a kit file gets the mocked Orthanc
    silently, which is precisely the fail-loud behaviour the script's guards exist to provide.
    """
    offenders = {
        name: value
        for name, value in compose_environment().items()
        if name in configurable_variables() and ":-" in value
    }
    assert not offenders, f"these cancel the script's guard by defaulting an empty value: {sorted(offenders)}"


def published_ports(compose: Path = COMPOSE) -> list[str]:
    """A compose file's ``ports:`` entries, comments and blanks skipped."""
    entries = []
    in_ports = False
    for line in compose.read_text().splitlines():
        if re.match(r"\s*ports:\s*$", line):
            in_ports = True
            continue
        if not in_ports:
            continue
        # Comments and blank lines sit between `ports:` and its entries; only a key at the same
        # or lower indent ends the block.
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not re.match(r"\s*-\s", line):
            in_ports = False
            continue
        entries.append(line.strip().lstrip("- ").strip())
    return entries


def test_published_ports_are_flat_references():
    """``docker stack deploy`` rejects a nested default in a ports entry.

    ``${XNAT_WEB_PORT:-${XNAT_PORT}}:8080`` fails the whole deploy with "Does not match format
    'ports'" — the fallback has to be resolved by the Makefile, not by compose.
    """
    for compose in (COMPOSE, REAL_PACS_OVERLAY):
        for line in compose.read_text().splitlines():
            entry = line.strip().lstrip("- ").strip()
            if re.match(r"(target|published):", entry) or entry in published_ports(compose):
                assert not re.search(r"\$\{[^}]*\$\{", line), f"nested substitution in {compose.name}: {line}"


def test_base_stack_publishes_only_the_web_ui():
    """The DICOM receiver accepts C-STORE from anyone who reaches it, so the base stack keeps it unpublished.

    The mocked Orthanc reaches xnat-web over the container network; only a real PACS needs the host
    port (FLIP#1142). The web UIs are web-proxy's, over TLS: XNAT's, and Orthanc's on the host's loopback
    unless the kit sets PACS_UI_BIND_HOST (FLIP#2549). xnat-web's own plain-HTTP port is bound to the
    host's loopback, for the Container Service's jobs alone (FLIP#2524).
    """
    assert published_ports() == [
        "127.0.0.1:${XNAT_LOOPBACK_PORT}:8080",
        "${XNAT_WEB_PORT}:8443",
        "${PACS_UI_BIND_HOST:-127.0.0.1}:${PACS_UI_PORT}:8444",
    ]


def service_block(name: str, compose: Path = COMPOSE) -> str:
    """One service's YAML in a compose file, as text."""
    match = re.search(rf"^  {name}:\n((?:    .*\n|\n)*)", compose.read_text(), re.M)
    assert match, f"{compose.name} has no service {name}"
    return match.group(1)


def service_ports(name: str, compose: Path) -> list[str]:
    """One service's ``ports:`` entries in a compose file."""
    block = service_block(name, compose)
    ports = re.search(r"^    ports:\n((?:      .*\n)+)", block, re.M)
    if not ports:
        return []
    lines = [line.strip() for line in ports.group(1).splitlines() if line.strip().startswith("-")]
    return [re.sub(r'^-\s*"?(.*?)"?$', r"\1", line) for line in lines]


@pytest.mark.parametrize("compose", TRUST_COMPOSES, ids=lambda path: path.name)
def test_orthanc_http_is_loopback_only(compose):
    """Orthanc's own HTTP is for seeding and the host's tools; browsers get its UI from web-proxy (FLIP#2549).

    Never TRUST_BIND_ADDRESS: that also puts Grafana, OMOP and the trust APIs on the network.
    """
    assert service_ports("orthanc", compose) == ["127.0.0.1:${PACS_LOOPBACK_PORT}:8042"]


@pytest.mark.parametrize("env", ["development", "prod"])
def test_monailabel_publishes_nothing_itself(env):
    """Its browser port is web-proxy's (docker-compose-stack.monailabel.yml), over https (FLIP#2549)."""
    overlay = TRUST_DIR / "deploy" / "compose" / f"compose_trust.{env}.monailabel.yml"
    assert service_ports("monailabel", overlay) == []
    url = re.search(r"- MONAI_LABEL_PUBLIC_URL=(\S+)", service_block("monailabel", overlay))
    assert url, overlay.name
    if env == "development":
        assert url.group(1) == "${MONAI_LABEL_PUBLIC_URL:-https://localhost:${MONAI_LABEL_PORT:-8030}}"


def test_web_proxy_fronts_xnat_and_orthanc():
    """web-proxy reaches the apps over the trust network by name, looked up per request (FLIP#2549).

    Orthanc is the trust project's, started separately, so Docker's resolver is named: nginx then starts
    while Orthanc is down and answers 502 for it, rather than refusing to start.
    """
    block = service_block("web-proxy")
    assert "image: ${DOCKER_REGISTRY}web-proxy:${XNAT_TAG}" in block
    for entry in (
        "WEB_PROXY_RESOLVER=127.0.0.11",
        "WEB_PROXY_XNAT_UPSTREAM=xnat-web:8080",
        "WEB_PROXY_ORTHANC_UPSTREAM=orthanc:8042",
        "WEB_TLS_HOSTNAMES=${WEB_TLS_HOSTNAMES:-}",
    ):
        assert f"- {entry}\n" in block, entry


def test_monailabel_overlay_adds_its_listener():
    """MONAI Label's browser port is web-proxy's 8445, on the host's loopback unless MONAI_LABEL_BIND_HOST says."""
    overlay = XNAT_DIR / "docker-compose-stack.monailabel.yml"
    assert published_ports(overlay) == ["${MONAI_LABEL_BIND_HOST:-127.0.0.1}:${MONAI_LABEL_PORT:-8030}:8445"]
    upstream = "- WEB_PROXY_MONAILABEL_UPSTREAM=monailabel:${MONAI_LABEL_PORT:-8030}\n"
    assert upstream in service_block("web-proxy", overlay)


@pytest.mark.parametrize(("monai", "applied"), [("true", True), ("false", False), ("", False)])
def test_monailabel_listener_only_when_monailabel_is_on(tmp_path, monai, applied):
    kit_file = tmp_path / "kit.env"
    kit_file.write_text(f"MONAI_LABEL={monai}\n")
    stack_files = make_vars("STACK_FILES", KIT_FILE=str(kit_file))["STACK_FILES"]
    assert ("docker-compose-stack.monailabel.yml" in stack_files) is applied, stack_files


def test_xnat_stack_up_removes_orphans():
    """An upgrade from xnat-nginx would otherwise leave that container holding XNAT_WEB_PORT (FLIP#2549)."""
    assert " up -d --remove-orphans" in make_vars("XNAT_COMPOSE_UP")["XNAT_COMPOSE_UP"]


@pytest.mark.parametrize("key", ["XNAT_TLS_CERT_FILE", "XNAT_TLS_KEY_FILE", "XNAT_TLS_HOSTNAMES"])
def test_the_old_tls_kit_keys_are_refused(tmp_path, key):
    """Ignored, a renamed XNAT_TLS_HOSTNAMES would change the certificate's names and so its CA (FLIP#2549)."""
    kit_file = tmp_path / "kit.env"
    kit_file.write_text(f"{key}=x\n")
    result = subprocess.run(
        ["make", "-n", "xnat-check-ports", f"KIT_FILE={kit_file}", "KIT=X"],
        cwd=XNAT_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert key.replace("XNAT_", "WEB_") in result.stdout + result.stderr


def test_web_uis_are_https_only_and_their_cookies_are_secure():
    """web-proxy's listeners serve only TLS, redirect plain HTTP on their port, and mark the apps' cookies Secure.

    The apps see plain HTTP behind the proxy, so they set no Secure flag themselves; without one, a browser
    sends the session cookie in the clear with a plain-http request, before the redirect (FLIP#2524). The
    listeners are generated (FLIP#2549); test_web_proxy_image.py runs them.
    """
    conf = re.sub(r"#.*", "", (XNAT_DIR / "nginx" / "custom-nginx.conf").read_text())
    listeners = (XNAT_DIR / "nginx" / "40-web-proxy-listeners.sh").read_text()
    assert not re.search(r"^\s*listen\s", conf, re.MULTILINE), "nginx.conf listens outside the generated listeners"
    assert re.findall(r"^\s*listen\s+([^;]+);", listeners, re.MULTILINE) == ["$2 ssl"]
    assert re.search(r"error_page\s+497\s+=301\s+https://", listeners)
    assert re.search(r"proxy_cookie_flags\s+~\s+secure\s*;", listeners)


def test_real_pacs_overlay_publishes_the_receiver_on_the_port_xnat_binds():
    """Same number both sides of the mapping, published straight from the host.

    FLIP retrieves by DQR: after the C-MOVE the PACS opens a new association back to XNAT to
    C-STORE the studies, and DQR matches that destination against a registered receiver by exact
    AE title and port, so no host:container translation is possible on this leg. Published by
    Docker on the host (not Swarm's routing mesh, since FLIP#2356), XNAT sees the PACS's own
    address, which the sender whitelist's AE@IP entries match (FLIP#1143).
    """
    entry = re.search(r"^    ports:\n((?:      .*\n)+)", REAL_PACS_OVERLAY.read_text(), re.M)
    assert entry, "the overlay has no ports block"
    assert entry.group(1).strip() == '- "${XNAT_PORT}:${XNAT_PORT}"'


@pytest.mark.parametrize(
    ("overrides", "published"),
    [
        ({}, False),
        ({"PACS_HOST": "orthanc"}, False),
        ({"PACS_HOST": ""}, False),
        ({"PACS_HOST": "pacs.trust.nhs.uk"}, True),
        ({"PACS_HOST": "10.20.30.40"}, True),
        ({"PACS_HOST": "pacs.trust.nhs.uk", "HUB": "prod"}, True),
        ({"HUB": "prod"}, False),
    ],
)
def test_receiver_is_published_only_for_a_real_pacs(overrides, published):
    """PACS_HOST other than the mocked ``orthanc`` is a real PACS, the Helm chart's test too.

    An empty value publishes nothing: configure-xnat.sh refuses it, and the safe failure is closed.
    """
    stack_files = make_vars("STACK_FILES", **overrides)["STACK_FILES"]
    assert ("docker-compose-stack.real-pacs.yml" in stack_files) is published, stack_files


def test_receiver_publication_reads_the_kit_file(tmp_path):
    """PACS_HOST comes from the kit on a site, not the command line."""
    kit_file = tmp_path / "kit.env"
    kit_file.write_text("PACS_HOST=pacs.trust.nhs.uk\n")
    stack_files = make_vars("STACK_FILES", KIT_FILE=str(kit_file))["STACK_FILES"]
    assert "docker-compose-stack.real-pacs.yml" in stack_files


def test_a_kit_files_additional_pacs_reach_the_deploy_unchanged(tmp_path):
    """PACS_ADDITIONAL is JSON on a kit line; make must export it to ``docker stack deploy`` as written."""
    value = '[{"name":"hospital","aeTitle":"HOSPITAL_PACS","host":"pacs.example.org","qrPort":104,"label":"A PACS"}]'
    kit_file = tmp_path / "kit.env"
    kit_file.write_text(f"PACS_ADDITIONAL={value}\n")
    probe = tmp_path / "probe.mk"
    probe.write_text("__probe:\n\t@printf '%s' \"$$PACS_ADDITIONAL\"\n")
    result = subprocess.run(
        ["make", "-f", "Makefile", "-f", str(probe), "__probe", f"KIT_FILE={kit_file}"],
        cwd=XNAT_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == value
    assert compose_environment()["PACS_ADDITIONAL"] == "${PACS_ADDITIONAL-}"


def test_web_port_defaults_to_the_dicom_port():
    """They were one variable until this change, so a kit that predates it sets only XNAT_PORT.

    Deriving the web port from it routes such a kit into the collision guard — a loud instruction
    to allocate a second port. Defaulting to a literal instead would silently move that kit's web
    UI to a number nothing else expects (and broke the second trust on a host: KCH publishing on
    the literal rather than its own port collides with a running GSTT).
    """
    resolved = make_vars("XNAT_PORT_EFFECTIVE", "XNAT_WEB_PORT_EFFECTIVE", XNAT_PORT="8106")
    assert resolved["XNAT_WEB_PORT_EFFECTIVE"] == "8106"


def test_web_port_can_be_separated_from_the_dicom_port():
    """Publishing the receiver on the host needs the two on different ports."""
    resolved = make_vars("XNAT_PORT_EFFECTIVE", "XNAT_WEB_PORT_EFFECTIVE", XNAT_PORT="8104", XNAT_WEB_PORT="8080")
    assert (resolved["XNAT_PORT_EFFECTIVE"], resolved["XNAT_WEB_PORT_EFFECTIVE"]) == ("8104", "8080")


def test_ae_title_defaults_when_unset():
    """An unset AE title must reach the script as FLIP_XNAT, not as an empty string."""
    assert make_vars("XNAT_AETITLE_EFFECTIVE")["XNAT_AETITLE_EFFECTIVE"] == "FLIP_XNAT"


def test_ae_title_set_empty_stays_empty():
    """The empty value has to survive make so the script's guard is the thing that reports it.

    Substituting the default here would hand the script a configured-looking value and move the
    failure to whenever the PACS first tries to C-STORE back — a wrong AE title is not detectable
    by any earlier step.
    """
    assert make_vars("XNAT_AETITLE_EFFECTIVE", XNAT_AETITLE="")["XNAT_AETITLE_EFFECTIVE"] == ""


# ── The trust compose layer: Orthanc and imaging-api ─────────────────────────────────────────────
#
# The XNAT stack passes an empty AE title through (bare-dash, tested above) because
# configure-xnat.sh guards it. The trust compose does the opposite: imaging_api/config.py defaults
# XNAT_AETITLE and Orthanc accepts any modality AET, so neither would report an empty value — a
# bare-dash there would register an empty AE title rather than fail. What makes an explicit empty
# fail loud for BOTH is trust/Makefile refusing it before either stack runs.


def trust_compose_ae_title_references() -> dict[str, list[str]]:
    """Every ``${XNAT_AETITLE…}`` substitution in each trust compose file, verbatim."""
    return {compose.name: re.findall(r"\$\{XNAT_AETITLE[^}]*\}", compose.read_text()) for compose in TRUST_COMPOSES}


def dry_run_trust_up(tmp_path, kit_lines: str, *overrides: str) -> subprocess.CompletedProcess:
    """Dry-runs ``make up-trust`` from trust/ against a throwaway kit file.

    ``-n`` prints recipes instead of running them, which is enough here: the guard is a make-level
    ``$(error)`` evaluated while the recipe is expanded, so it decides under ``-n`` exactly as it
    does for real, and nothing docker-shaped runs. The kit file is handed in as ``KIT_FILE`` so the
    value arrives the way an operator's does — ``-include``d, origin ``file`` — rather than on the
    command line.

    Hermetic on purpose: ``MAIN_ENV_FILE`` is pointed at nothing, so a developer's gitignored hub
    ``.env.development`` cannot supply values CI does not have. ``FL_BACKEND`` is the one such value
    the Makefile cannot even parse without (``deploy/fl_backend.mk`` validates it at include time),
    and a real kit carries it in its Hub-shared block, so the throwaway kit does too.
    """
    kit = tmp_path / ".env.Probe.development"
    kit.write_text("FL_BACKEND=nvflare\n" + kit_lines)
    return subprocess.run(
        [
            "make",
            "-n",
            "up-trust",
            "KIT=Probe",
            f"KIT_FILE={kit}",
            "HUB=",
            "MAIN_ENV_FILE=.env.absent-for-deploy-wiring-test",
            *overrides,
        ],
        cwd=TRUST_DIR,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_trust_compose_defaults_the_ae_title_for_its_code_defaulting_consumers():
    """The two consumers outside the XNAT stack take ``${XNAT_AETITLE:-FLIP_XNAT}`` — colon-dash — by design.

    The reverse of test_compose_defaults_do_not_cancel_the_scripts_empty_check, and for the reverse
    reason: nothing downstream of these lines checks for an empty AE title, so passing one through
    would not fail loud, it would hand Orthanc an ``"AET": ""`` modality and imaging-api an empty
    C-MOVE destination. The default must also be the one the XNAT stack substitutes for an unset
    value, or the two sides disagree on the title DQR matches the return leg against.
    """
    for name, found in trust_compose_ae_title_references().items():
        assert len(found) == 2, f"{name} should wire XNAT_AETITLE to Orthanc's modality entry and imaging-api: {found}"
        assert set(found) == {"${XNAT_AETITLE:-FLIP_XNAT}"}, f"{name} changed the AE title's form: {found}"
    assert make_vars("XNAT_AETITLE_EFFECTIVE")["XNAT_AETITLE_EFFECTIVE"] == "FLIP_XNAT"


@pytest.mark.parametrize(
    ("kit_lines", "overrides"),
    [
        ("XNAT_AETITLE=\n", ()),
        ("XNAT_AETITLE=   \n", ()),
        ("XNAT_AETITLE=FLIPXNAT\n", ("XNAT_AETITLE=",)),
    ],
    ids=["kit-empty", "kit-blank", "command-line-empty"],
)
def test_explicitly_empty_ae_title_is_refused_before_anything_runs(tmp_path, kit_lines, overrides):
    """An operator who clears the value gets told so, once, before either stack is touched.

    This is the guard that reconciles the two forms: the XNAT stack would report the empty value
    from inside configure-xnat.sh after its own deploy, and the trust compose would never report it
    at all. Refusing at the entrypoint keeps both from running with a title the other did not get.
    """
    result = dry_run_trust_up(tmp_path, kit_lines, *overrides)
    assert result.returncode != 0, "an empty XNAT_AETITLE was accepted:\n" + result.stdout
    output = result.stdout + result.stderr
    assert "XNAT_AETITLE" in output
    assert "take the default 'FLIP_XNAT'" in output, f"the refusal names another default than the stack's:\n{output}"
    source = str(tmp_path / ".env.Probe.development") if not overrides else "command line"
    assert source in output, f"the refusal does not say where the empty value came from:\n{output}"
    assert "docker" not in result.stdout, "something was run (or would have been) before the guard:\n" + result.stdout


@pytest.mark.parametrize(
    "kit_lines",
    ["", "# XNAT_AETITLE=FLIP_XNAT\n", "XNAT_AETITLE=FLIPXNAT\n"],
    ids=["absent", "commented-out", "configured"],
)
def test_unset_or_configured_ae_title_passes_the_guard(tmp_path, kit_lines):
    """The guard distinguishes unset from empty: an absent line still takes the FLIP_XNAT default silently."""
    result = dry_run_trust_up(tmp_path, kit_lines)
    assert result.returncode == 0, result.stdout + result.stderr


def run_xnat_reset(tmp_path, **overrides: str) -> subprocess.CompletedProcess:
    """Runs the real xnat-reset recipe with its destructive half neutered.

    ``make -n`` is no use here: the port guards are shell ``if``s inside the recipe, so a dry run
    prints them without ever deciding anything. So the recipe runs for real, but against a data
    directory under tmp_path — a guard that stops working then creates a directory in a temp dir
    instead of deleting a trust's XNAT archive.

    ``sudo`` is shimmed to ``exec "$@"`` rather than to a no-op, matching
    test_data_dir_ownership.py: since FLIP#1096 the development branch provisions with
    ``sudo mkdir``/``sudo chown`` and then *verifies* the ownership it asked for, so a no-op
    ``sudo`` leaves the tree uncreated and the recipe fails in the ownership guard rather than
    on the ports these tests are about. Running unprivileged is also what a developer does, so the
    container uid is the caller's own (as in test_data_dir_ownership.py): a chown to 1001 needs
    root unless the host user happens to be 1001.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_sudo = bin_dir / "sudo"
    fake_sudo.write_text('#!/bin/sh\nexec "$@"\n')
    fake_sudo.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    # The ports are the kit's: the guard refuses to judge them when it read no kit file.
    kit_file = tmp_path / "kit.env"
    kit_file.write_text("".join(f"{k}={v}\n" for k, v in overrides.items()))
    return subprocess.run(
        [
            "make",
            "xnat-reset",
            "KIT=GSTT",
            f"KIT_FILE={kit_file}",
            f"XNAT_DATA_DIR={tmp_path / 'data'}",
            f"XNAT_CONTAINER_UID={os.getuid()}",
            f"XNAT_CONTAINER_GID={os.getgid()}",
        ],
        cwd=XNAT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("port_var", ["XNAT_PORT", "XNAT_WEB_PORT"])
def test_non_numeric_ports_are_refused_before_deploy(tmp_path, port_var):
    """A non-numeric port reaches docker as an unparseable ports entry, after the data wipe."""
    result = run_xnat_reset(tmp_path, **{port_var: "80a4"})
    assert result.returncode != 0, f"a non-numeric {port_var} was accepted"
    assert port_var in result.stdout + result.stderr


def test_valid_ports_are_accepted(tmp_path):
    """The negative cases above are only meaningful if the guard lets a good configuration through."""
    result = run_xnat_reset(tmp_path, XNAT_PORT="8104", XNAT_WEB_PORT="8080")
    assert result.returncode == 0, result.stdout + result.stderr


def test_refuses_to_publish_both_services_on_one_port(tmp_path):
    """For a real PACS the DICOM receiver is published alongside the web UI; one host port cannot serve both.

    Refused for a mocked-PACS kit too, so the kit can later name a real PACS without reallocating.

    This is also the fate of a kit that predates the FLIP#993 split and sets only XNAT_PORT: the
    web port derives from it (see test_web_port_defaults_to_the_dicom_port), so the deploy stops
    here with instructions instead of silently moving one of the services.
    """
    result = run_xnat_reset(tmp_path, XNAT_PORT="8104", XNAT_WEB_PORT="8104")
    assert result.returncode != 0, "the collision was accepted"
    assert "must differ" in result.stdout + result.stderr


def run_check_ports(
    tmp_path, kit: str, *, held: str = "", ours: str = "", remote: str = ""
) -> subprocess.CompletedProcess:
    """Runs xnat-check-ports against a kit, with ``ss`` answering ``held`` and this stack publishing ``ours``.

    ``remote`` puts the docker context on ssh: ``reach`` runs the one command string ssh is handed (as the
    node's shell would), ``fail`` exits as an unreachable or prompting ssh does.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ss").write_text(f"#!/bin/sh\nprintf '%s\\n' '{held}' | grep -v '^$'\nexit 0\n")
    endpoint = "ssh://node" if remote else "unix:///var/run/docker.sock"
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        f"  'service inspect') echo ' {ours}';;\n"
        "  'context show') echo node;;\n"
        f"  'context inspect') echo {endpoint};;\n"
        "esac\n"
    )
    # ssh hands the remote shell one string; a stub that ran its arguments separately would hide the bug.
    ssh = 'while [ "$1" = -o ]; do shift 2; done; shift; exec sh -c "$*"' if remote == "reach" else "exit 255"
    (bin_dir / "ssh").write_text(f"#!/bin/sh\n{ssh}\n")
    for tool in ("ss", "docker", "ssh"):
        (bin_dir / tool).chmod(0o755)
    kit_file = tmp_path / "kit.env"
    kit_file.write_text(f"XNAT_PORT=8104\nXNAT_WEB_PORT=8105\n{kit}")
    return subprocess.run(
        ["make", "xnat-check-ports", "KIT=GSTT", f"KIT_FILE={kit_file}"],
        cwd=XNAT_DIR,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=60,
    )


HELD = "LISTEN 0 4096 0.0.0.0:8104 0.0.0.0:*"


def test_a_real_pacs_deploy_refuses_a_dicom_port_another_process_holds(tmp_path):
    """In host mode xnat-web cannot bind a held port, and Swarm would retry it forever (FLIP#1143)."""
    result = run_check_ports(tmp_path, "PACS_HOST=pacs.trust.nhs.uk\n", held=HELD)
    assert result.returncode != 0, result.stdout
    assert "XNAT_PORT 8104 is already in use" in result.stdout + result.stderr
    assert HELD in result.stdout


def test_the_dicom_port_check_reaches_a_remote_node_over_ssh(tmp_path):
    """An EC2 node's upgrade runs from the admin workstation: the probe must run on the node, as one command."""
    result = run_check_ports(tmp_path, "PACS_HOST=pacs.trust.nhs.uk\n", held=HELD, remote="reach")
    assert result.returncode != 0, result.stdout
    assert "XNAT_PORT 8104 is already in use" in result.stdout


def test_a_dicom_port_probe_that_cannot_run_warns_rather_than_passing_silently(tmp_path):
    result = run_check_ports(tmp_path, "PACS_HOST=pacs.trust.nhs.uk\n", held=HELD, remote="fail")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "the probe did not run on the node: not checking that XNAT_PORT 8104 is free" in result.stdout


@pytest.mark.parametrize(
    ("kit", "held", "ours"),
    [
        ("PACS_HOST=pacs.trust.nhs.uk\n", "", ""),
        ("PACS_HOST=pacs.trust.nhs.uk\n", HELD, "8105 8104"),
        ("", HELD, ""),
        ("PACS_HOST=orthanc\n", HELD, ""),
    ],
    ids=["port-free", "held-by-this-stack", "mock-unset", "mock"],
)
def test_the_dicom_port_check_passes_what_it_should(tmp_path, kit, held, ours):
    """A free port; this stack's own publication, which the update stops first; and the mock, which publishes none."""
    result = run_check_ports(tmp_path, kit, held=held, ours=ours)
    assert result.returncode == 0, result.stdout + result.stderr


def test_xnat_dir_owner_follows_the_kits_flip_uid():
    """xnat-web runs as the kit's FLIP_UID:FLIP_GID when set (the stack file's `user:`, both environments), so
    that is who must own its bind-mount sources; unset keeps the image's xnat user, and FLIP_GID alone unset
    follows FLIP_UID (FLIP#1731)."""
    assert make_vars("XNAT_DIR_OWNER")["XNAT_DIR_OWNER"] == "1001:1001"
    assert make_vars("XNAT_DIR_OWNER", FLIP_UID="4242", FLIP_GID="4243")["XNAT_DIR_OWNER"] == "4242:4243"
    assert make_vars("XNAT_DIR_OWNER", FLIP_UID="4242")["XNAT_DIR_OWNER"] == "4242:4242"


def test_every_xnat_service_restarts_with_docker():
    """XNAT's services come back after a reboot or a Docker restart without anyone (FLIP#2356).

    They are Compose services now, so the swarm restart policy they had is gone: ``restart:
    unless-stopped`` is what brings them back, and what kept retrying the proxy while xnat-web,
    its upstream, is not yet resolvable (FLIP#1204). Nothing may keep a swarm-only ``deploy`` key,
    which Compose ignores.
    """
    text = COMPOSE.read_text()
    services = re.findall(r"^  ([a-z-]+):\n((?:    .*\n|\n)*)", text.split("\nnetworks:", 1)[0], re.M)
    assert {name for name, _ in services} == {"xnat-web", "xnat-db", "web-proxy", "xnat-socket-proxy"}
    for name, body in services:
        assert re.search(r"^    restart: unless-stopped$", body, re.M), f"{name} has no restart policy"
        assert not re.search(r"^      (replicas|restart_policy|placement|update_config):", body, re.M), name


def test_the_trust_network_is_external_and_the_proxy_network_internal():
    """XNAT joins the trust's own bridge network, made by the Makefile, and keeps its proxy to itself."""
    networks = COMPOSE.read_text().split("\nnetworks:\n", 1)[1]
    default = r"^  default:\n(?:    #.*\n)*    name: \$\{TRUST_NETWORK_NAME\}\n    external: true$"
    assert re.search(default, networks, re.M)
    assert re.search(r"^  socket-proxy:\n    internal: true$", networks, re.M)
    assert "overlay" not in re.sub(r"#.*", "", networks)


def test_xnat_runs_in_uk_local_time():
    """DQR reads the PACS availability window with LocalTime.now(), the JVM's zone (FLIP#1880).

    Without TZ, xnat-web runs in UTC and a UK trust's agreed window is an hour off during BST.
    """
    assert compose_environment()["TZ"] == "${XNAT_TZ}"
    assert make_vars("XNAT_TZ")["XNAT_TZ"] == "Europe/London"


@pytest.mark.parametrize(("hub", "heap"), [("", "6144m"), ("stag", "8192m"), ("prod", "8192m")])
def test_dev_heap_leaves_room_under_the_dev_container_limit(hub, heap):
    """Development caps xnat-web at 8G; a heap that size gets the container OOM-killed (FLIP#1880).

    Deployed trusts have no limit and keep .env's heap.
    """
    overrides = {"HUB": hub} if hub else {}
    assert make_vars("XNAT_MAX_HEAP", **overrides)["XNAT_MAX_HEAP"] == heap
