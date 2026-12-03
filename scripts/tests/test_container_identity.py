#!/usr/bin/env python3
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
"""Guards on container identity in the compose files (FLIP#1171).

Build-time identity and runtime identity are two different things, and conflating them
is what made published FL images unrunnable for any developer whose host uid was not
1000. Each assertion here pins one half of that separation, and each corresponds to a
failure that actually happened rather than a hypothetical:

- A dev service that writes the host-provisioned FLARE kit must run as the host uid,
  or ``fl-client-init``'s write into the bind-mounted ``local/`` fails and the
  client never starts. This was missed once already, in the standalone harness
  (``fl-services/nvflare/compose.dev.yml``), which the deploy composes' fix did not
  reach.
- A service that overrides ``user:`` must also name that user, because the overridden
  uid is absent from the image's ``/etc/passwd``: ``pwd.getpwuid()`` raises, ``HOME``
  falls back to ``/``, and the symptom surfaces three layers away as torch's
  "Artifact of type=precompile already registered in mega-cache artifact factory".
- Host supplementary groups must require ``DOCKER_GID``: guessing 1000 can leave
  provisioned keys unreadable or grant a different host group's access (FLIP#1404).
- A trust service that writes a host bind mount the Makefile owns to ``FLIP_UID`` runs as
  ``${FLIP_UID:-<image uid>}``, in prod and in development alike: a kit's FLIP_UID re-points it
  to the operator's own ids, unset leaves the image's baked user (FLIP#1731). A dev compose that
  ignored it left Orthanc unable to open its own database (FLIP#2149). The defaults are pinned
  here so a compose edit cannot move a default site, and the images those services run must
  tolerate a uid they do not know. In prod, hub composes and services with no host mount still
  set no ``user:``.
- An NVFLARE fl-client mounts its kit's ``local/`` and ``startup/`` read-only and waits for
  ``fl-client-init``, which does every write into them (FLIP#1570).

Deliberately stdlib-only and executable as a plain script — ``test_trust_kit_scripts.yml``
runs these with ``python <file>``, not pytest, and PyYAML is not installed there. The
parsing is therefore line-based rather than a real YAML load; it only needs to find
service boundaries and a handful of keys, and a compose file that defeats it would be
unusual enough to warrant a look anyway.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Services whose runtime uid must match the host user, identified by what they mount
# rather than by name — the point is the host-owned bind mount, not the service label.
PROVISIONED_KIT_MARKERS = ("workspace-dev/", "${FL_PROVISIONED_DIR}")

# ...and specifically by the container path they mount it AT, because only some of the
# kit is written. The entrypoints (fl-client-init for the client) write their generated config into `local/`, and
# FLARE stages job payloads through `transfer/`; `startup/` holds the certs and is
# only read. fl-api in the deploy composes mounts just `admin/local` and
# `admin/startup`, writes neither, and so legitimately runs as the image's own uid —
# whereas the standalone harness also gives it `admin/transfer`, which it does write.
KIT_WRITE_TARGETS = ("/app/local", "/app/transfer", "/app/admin/transfer")
# fl-client-init writes each client's local/ and startup/, mounted at /kit/<net>/ (FLIP#1570).
KIT_INIT_TARGET = re.compile(r"^/kit/[^/]+/(local|startup)$")

# The NVFLARE fl-clients mount local/ and startup/ read-only, written by fl-client-init (FLIP#1570).
NVFLARE_CLIENT_COMPOSE_FILES = (
    "trust/deploy/compose/compose_trust.prod.nvflare.yml",
    "trust/deploy/compose/compose_trust.development.nvflare.yml",
    "fl-services/nvflare/compose.dev.yml",
)

DEV_COMPOSE_FILES = (
    "deploy/compose/compose.development.nvflare.yml",
    "deploy/compose/compose.development.flower.yml",
    "trust/deploy/compose/compose_trust.development.nvflare.yml",
    "fl-services/nvflare/compose.dev.yml",
)

# Dev services that must not run as root, named rather than inferred: each reads
# host-provisioned material and shares host-owned bind mounts with flip-api, so a root
# process in them rewrites the operator's own files as root (FLIP#1320). Each maps to the
# writable-path variables it must point outside /app, and to whether it reads the kit's 0640
# keys and so needs the host gid. The SuperLink writes only its Flower cache under HOME and
# reads the server key. The ServerApp, in its own container since #2162, also writes its output
# dir, but of the kit mounts only the 0644 CA certificate, so it takes no host group.
NON_ROOT_DEV_SERVICES = {
    "deploy/compose/compose.development.flower.yml": {
        "fl-server-net-1": (("HOME",), True),
        "fl-server-net-2": (("HOME",), True),
        "fl-serverapp-net-1": (("HOME", "WORKING_DIR"), False),
        "fl-serverapp-net-2": (("HOME", "WORKING_DIR"), False),
    },
}

# The compose files whose bind-mount writers follow FLIP_UID, and whether any OTHER service in them
# may set `user:`. Prod runs every other service as its image's baked user (GHSA-8465), and so does
# the XNAT stack in either overlay; the dev trust compose runs its API services as the host user.
FLIP_UID_COMPOSE_GLOBS = {
    "deploy/compose/compose.prod*.yml": False,
    "trust/deploy/compose/compose_trust.prod*.yml": False,
    "trust/xnat/docker-compose-stack*.yml": False,
    "trust/deploy/compose/compose_trust.development.yml": True,
}
# The services that write a host bind mount the Makefiles own to FLIP_UID (deploy/portable.mk), and
# each image's own uid:gid — what the service runs as when the kit sets no FLIP_UID (FLIP#1731).
# omop-db's is root: its entrypoint re-owns the data dir, then drops to postgres. xnat-db is absent on
# purpose: every existing site's database is uid 70's, so it keeps the root entrypoint, which re-owns
# it, under FLIP_UID too.
BIND_MOUNT_WRITERS = {
    ("compose_trust.prod.yml", "omop-db"): "0:0",
    ("compose_trust.prod.yml", "orthanc"): "999:999",
    ("compose_trust.prod.yml", "imaging-api"): "1000:1000",
    ("compose_trust.prod.yml", "data-access-api"): "1000:1000",
    ("compose_trust.prod.yml", "trust-api"): "1000:1000",  # the FL enrolment store (FLIP#1851)
    ("compose_trust.prod.nvflare.yml", "fl-governance-init"): "1000:1000",
    ("compose_trust.prod.nvflare.yml", "fl-client-init"): "1000:1000",
    ("compose_trust.prod.nvflare.yml", "fl-client-net-1"): "1000:1000",
    ("compose_trust.prod.flower.yml", "fl-client-net-1"): "49999:49999",
    ("compose_trust.development.yml", "omop-db"): "0:0",
    ("compose_trust.development.yml", "orthanc"): "999:999",
    ("docker-compose-stack.yml", "xnat-web"): "1001:1001",
}
# What each image changes so a uid it does not know can run it (FLIP#1731): the line that does it.
FOREIGN_UID_IMAGE_FIXES = {
    "trust/orthanc/Dockerfile": ("chmod 666 /etc/hostid", "/usr/share/orthanc/plugins/"),
    "trust/xnat/xnat/Dockerfile": ("chmod 1777", "${XNAT_HOME}/config", "${XNAT_ROOT}/prearchive"),
    "fl-services/nvflare/fl-base/Dockerfile": ("chmod 1777 /app",),
    "fl-services/nvflare/fl-client/fl-client/entrypoint.sh": ("id -un", "export HOME=/tmp USER=flip LOGNAME=flip"),
    "fl-services/nvflare/fl-client/fl-client/init.sh": ("id -un", "export HOME=/tmp USER=flip LOGNAME=flip"),
    "fl-services/flower/fl-base/Dockerfile": ("chmod 1777 /app /app/.cache",),
}

IDENTITY_ENV_KEYS = ("HOME", "USER", "LOGNAME")

# Paths the SuperLink and the ServerApp actually write: the Flower cache under HOME, and the
# app templates' output dir under WORKING_DIR (default `/app/runs`). Both default into /app,
# which the image owns as app:app 0755, so a host-uid container has to re-point them or the
# run dies after its last round (FLIP#1320). NON_ROOT_DEV_SERVICES says which each service needs.


class Service:
    """One compose service: its name, the lines in its block, and the file it came from."""

    def __init__(self, name: str, path: Path) -> None:
        self.name = name
        self.path = path
        self.lines: list[str] = []

    @property
    def where(self) -> str:
        return f"{self.path.relative_to(REPO_ROOT)}:{self.name}"

    @property
    def user(self) -> str | None:
        for line in self.lines:
            m = re.match(r"\s{4}user:\s*(.+?)\s*$", line)
            if m:
                return m.group(1).strip("\"'")
        return None

    def writes_provisioned_kit(self) -> bool:
        """True if a host-provisioned kit path is mounted at somewhere this service writes."""
        for line in self.lines:
            stripped = line.lstrip()
            if not stripped.startswith("-"):
                continue
            if not any(marker in stripped for marker in PROVISIONED_KIT_MARKERS):
                continue
            # "- <source>:<target>[:<mode>]". Sources here contain ${VAR} but never a
            # colon, so a plain split is safe; drop a trailing access mode if present.
            parts = stripped[1:].strip().split(":")
            if len(parts) >= 3 and parts[-1] in {"ro", "rw", "z", "Z", "cached", "delegated"}:
                parts = parts[:-1]
            if len(parts) >= 2 and (parts[-1] in KIT_WRITE_TARGETS or KIT_INIT_TARGET.match(parts[-1])):
                return True
        return False

    def mounts(self) -> dict[str, tuple[str, str]]:
        """Each `- <source>:<target>[:<mode>]` volume's container path -> (source, mode), "rw" when none is given."""
        mounts: dict[str, tuple[str, str]] = {}
        for line in self.lines:
            # A target the Makefile may re-point (`${FL_KIT_STARTUP_MOUNT:-/app/startup}`) reads as its default.
            stripped = re.sub(r":\$\{\w+:-(/[^}:]*)\}", r":\1", line.lstrip())
            if not stripped.startswith("- ") or ":/" not in stripped:
                continue
            parts = stripped[2:].strip().strip("\"'").split(":")
            mode = parts.pop() if len(parts) >= 3 and parts[-1] in {"ro", "rw"} else "rw"
            mounts[parts[-1]] = (":".join(parts[:-1]), mode)
        return mounts

    def mount_modes(self) -> dict[str, str]:
        """Each volume's container path and mode ("rw" when none is given)."""
        return {target: mode for target, (_, mode) in self.mounts().items()}

    def group_add_entries(self) -> list[str]:
        """The inline `group_add: ["a", "b"]` entries, or [] when the key is absent.

        Only the inline-list form is parsed: that is what every compose file here uses,
        and a block list would need the real YAML load this module deliberately avoids.
        """
        for line in self.lines:
            m = re.match(r"\s{4}group_add:\s*\[(.*)\]\s*$", line)
            if m:
                return [e.strip().strip("\"'") for e in m.group(1).split(",") if e.strip()]
        return []

    def env_keys(self) -> set[str]:
        return set(self.env_values())

    def env_values(self) -> dict[str, str]:
        """The service's inline `- KEY=value` environment entries."""
        values: dict[str, str] = {}
        for line in self.lines:
            m = re.match(r"\s{6}-\s*([A-Za-z_][A-Za-z0-9_]*)=(.*?)\s*$", line)
            if m:
                values[m.group(1)] = m.group(2).strip("\"'")
        return values


def parse_services(path: Path) -> list[Service]:
    """Split a compose file into its top-level services.

    A service header is a two-space-indented ``name:`` after the ``services:`` key. Good
    enough for these files and avoids a PyYAML dependency CI does not have.
    """
    services: list[Service] = []
    current: Service | None = None
    in_services = False
    for line in path.read_text().splitlines():
        if re.match(r"^services:\s*$", line):
            in_services = True
            continue
        if not in_services:
            continue
        if re.match(r"^\S", line):  # back to top level: services block is over
            in_services = False
            current = None
            continue
        header = re.match(r"^  ([A-Za-z0-9_.-]+):\s*$", line)
        if header:
            current = Service(header.group(1), path)
            services.append(current)
            continue
        if current is not None:
            current.lines.append(line)
    if not services:
        raise ValueError(
            f"{path}: parsed zero services. The line-based parser expects `services:` at column 0 "
            f"and two-space-indented service keys; if the file's shape changed, these guards would "
            f"otherwise pass by asserting over nothing."
        )
    return services


def check_kit_mounters_run_as_host_uid(failures: list[str]) -> None:
    """A dev service mounting the provisioned kit must run as the host uid."""
    for rel in DEV_COMPOSE_FILES:
        path = REPO_ROOT / rel
        if not path.exists():
            failures.append(f"{rel}: expected compose file is missing")
            continue
        for svc in parse_services(path):
            if not svc.writes_provisioned_kit():
                continue
            if svc.user is None:
                failures.append(
                    f"{svc.where}: mounts a written part of the provisioned FLARE kit but sets no `user:`. "
                    f"The kit is written by `make provision` as the host user, so a container "
                    f"running as the image's baked uid cannot write it and the entrypoint "
                    f'crash-loops on `local/`. Add: user: "${{UID:-1000}}:1000" (FLIP#1171).'
                )
            elif not svc.user.startswith("${UID"):
                failures.append(
                    f"{svc.where}: `user: {svc.user}` does not follow the host uid. "
                    f"Expected ${{UID:-1000}}:1000 so the container matches the owner of the "
                    f"provisioned kit (FLIP#1171)."
                )


def check_user_override_names_the_user(failures: list[str]) -> None:
    """Any service overriding `user:` must also set HOME/USER/LOGNAME.

    Exempt: `user: "0:0"`. Root has a real /etc/passwd entry, so getpwuid() resolves and
    HOME is supplied by the image. No dev service should be taking that exemption now
    (check_dev_fl_services_are_non_root), but the carve-out stays so this guard reports
    the missing identity env rather than silently passing a root service.

    Scoped to the FL composes rather than every compose in the repo: the trust service
    images are still built with the developer's UNAME, so naming a fixed /home/flip for
    them would point at a directory their locally-built images do not have. That is a
    real latent hazard but a separate change from FLIP#1171.
    """
    for rel in DEV_COMPOSE_FILES:
        path = REPO_ROOT / rel
        if not path.exists():
            continue
        for svc in parse_services(path):
            user = svc.user
            if user is None or user.startswith("0:"):
                continue
            missing = [k for k in IDENTITY_ENV_KEYS if k not in svc.env_keys()]
            if missing:
                failures.append(
                    f"{svc.where}: overrides `user:` but does not set {', '.join(missing)}. "
                    f"The overridden uid has no /etc/passwd entry, so pwd.getpwuid() raises: "
                    f"HOME falls back to '/' and getpass.getuser() fails partway through "
                    f"`import torch._dynamo`, surfacing as a torch mega-cache assertion "
                    f"nowhere near the cause (FLIP#1171)."
                )


def check_dev_fl_services_are_non_root(failures: list[str]) -> None:
    """Named dev FL services must run as the host user, with the host gid available.

    The Flower dev SuperLink ran as root so it could read the provisioned 0640 TLS keys
    (and, before FLIP#1291, refresh the operator's AWS SSO token). Root reads those, but
    it also rewrites every host-owned file it touches as root:root: the SSO token it
    refreshed became unreadable to the operator's own `aws` CLI, and the bundle dir it
    shares with flip-api is open to the same thing. The host uid reads the keys as their
    owner; `group_add` with the host gid is the second route, for a kit provisioned under
    a different uid from the one running the stack (FLIP#1320).

    The same services must also point the paths they write outside /app (HOME, and on the
    ServerApp WORKING_DIR). Both default into the image tree, which is app:app 0755: left
    alone, the SuperLink cannot write its ~/.flwr cache and the ServerApp finishes every
    round and then dies at `output_dir.mkdir()` with PermissionError, having uploaded
    nothing while the hub model still reads RUNNING.
    """
    for rel, names in NON_ROOT_DEV_SERVICES.items():
        path = REPO_ROOT / rel
        if not path.exists():
            failures.append(f"{rel}: expected compose file is missing")
            continue
        services = {svc.name: svc for svc in parse_services(path)}
        for name, (writable_keys, reads_private_keys) in names.items():
            svc = services.get(name)
            if svc is None:
                failures.append(
                    f"{rel}:{name}: expected service is missing, so its non-root guard "
                    f"asserts over nothing. Update NON_ROOT_DEV_SERVICES if it was renamed."
                )
                continue
            if svc.user is None or svc.user.startswith("0:"):
                failures.append(
                    f"{svc.where}: runs as root (`user: {svc.user}`). A root container "
                    f"rewrites host-owned bind mounts as root:root and locks the operator "
                    f"out of their own files. Use the host uid with the image gid: "
                    f'user: "${{UID:-1000}}:49999" (FLIP#1320).'
                )
            elif not svc.user.startswith("${UID"):
                failures.append(
                    f"{svc.where}: `user: {svc.user}` does not follow the host uid, so it "
                    f"cannot read the host-provisioned 0640 TLS keys as their owner "
                    f"(FLIP#1320)."
                )
            if not reads_private_keys:
                if svc.group_add_entries():
                    failures.append(
                        f"{svc.where}: `group_add: {svc.group_add_entries()}` on a service that reads no 0640 "
                        f"kit file. The host group opens the operator's provisioned keys to it (#2162)."
                    )
            elif not svc.group_add_entries():
                failures.append(
                    f"{svc.where}: no `group_add:`. The provisioned TLS keys are 0640 and "
                    f"owner plus group only, so the host gid is the second route to them "
                    f"when the kit was provisioned under another uid (FLIP#1320)."
                )
            elif not any("DOCKER_GID" in entry for entry in svc.group_add_entries()):
                failures.append(
                    f"{svc.where}: `group_add: {svc.group_add_entries()}` does not use "
                    f"${{DOCKER_GID}}. A hard-coded gid is either the wrong group for the "
                    f"provisioned keys or someone else's group (FLIP#1320)."
                )
            env = svc.env_values()
            for key in writable_keys:
                value = env.get(key)
                if value is None:
                    failures.append(
                        f"{svc.where}: does not set {key}. The image writes it under /app, "
                        f"which is app:app 0755, so the host uid cannot create it: the "
                        f"SuperLink's caches and the ServerApp's output dir fail far from "
                        f"the cause. Point it at /tmp (FLIP#1320)."
                    )
                elif value == "/app" or value.startswith("/app/"):
                    failures.append(
                        f"{svc.where}: `{key}={value}` is under /app, which the image owns as "
                        f"app:app 0755. The host uid cannot write there, so setting the "
                        f"variable is not enough: it has to point somewhere this uid can "
                        f"create, such as /tmp (FLIP#1320)."
                    )


def check_bind_mount_writers_follow_flip_uid(failures: list[str]) -> None:
    """A bind-mount writer runs as `${FLIP_UID:-<uid>}:${FLIP_GID:-<gid>}`, in prod and development alike.

    The Makefiles own each writer's data dir to the same ids in both environments, so a compose that
    ran the service as anyone else would hand it a dir it cannot write (FLIP#2149). The defaults are
    the images' own users, so a kit without FLIP_UID is unchanged.
    """
    seen: set[tuple[str, str]] = set()
    for glob, others_may_set_user in FLIP_UID_COMPOSE_GLOBS.items():
        parent = REPO_ROOT / Path(glob).parent
        for path in sorted(parent.glob(Path(glob).name)):
            for svc in parse_services(path):
                key = (path.name, svc.name)
                expected = BIND_MOUNT_WRITERS.get(key)
                if expected is None:
                    if svc.user is not None and not others_may_set_user:
                        failures.append(
                            f"{svc.where}: sets `user: {svc.user}`, but this service writes no host bind mount the "
                            f"Makefiles own to FLIP_UID. It runs as the image's baked user (GHSA-8465); only the "
                            f"services in BIND_MOUNT_WRITERS follow the kit's FLIP_UID (FLIP#1731)."
                        )
                    continue
                seen.add(key)
                uid, gid = expected.split(":")
                want = f"${{FLIP_UID:-{uid}}}:${{FLIP_GID:-{gid}}}"
                if svc.user != want:
                    failures.append(
                        f"{svc.where}: `user: {svc.user}` — expected `{want}`: the kit's FLIP_UID/FLIP_GID when "
                        f"set, else the image's own user, so an unset kit changes nothing (FLIP#1731)."
                    )
    for key in BIND_MOUNT_WRITERS.keys() - seen:
        failures.append(f"{key[0]}:{key[1]}: listed in BIND_MOUNT_WRITERS but not found; update the table.")


def check_nvflare_enrolment_overlay(failures: list[str]) -> None:
    """With FL_ENROLMENT=true the NVFLARE client builds startup/ in memory from a read-only kit and store.

    The overlay must cover every client of its base file, as that client's uid: one left out would
    keep the kit's startup/ at /app/kit-startup and find no /app/startup at all (FLIP#1851).
    """
    for rel in (f for f in NVFLARE_CLIENT_COMPOSE_FILES if f.startswith("trust/")):
        base = {
            svc.name: svc for svc in parse_services(REPO_ROOT / rel) if re.fullmatch(r"fl-client-net-\d+", svc.name)
        }
        overlay_rel = rel.replace(".nvflare.yml", ".nvflare.enrolment.yml")
        overlay = {svc.name: svc for svc in parse_services(REPO_ROOT / overlay_rel)}
        if overlay.keys() != base.keys():
            failures.append(f"{overlay_rel}: covers {sorted(overlay)}, but {rel} has {sorted(base)}.")
        for name, svc in overlay.items():
            block = "\n".join(svc.lines)
            if name not in base:
                continue
            if "${FL_KIT_STARTUP_MOUNT:-/app/startup}:ro" not in "\n".join(base[name].lines):
                failures.append(f"{rel}:{name}: the kit's startup/ mount no longer follows FL_KIT_STARTUP_MOUNT.")
            if svc.mount_modes().get("/fl-enrolment") != "ro":
                failures.append(f"{svc.where}: must mount the enrolment store read-only at /fl-enrolment.")
            uid, _, gid = (base[name].user or "").partition("}:")
            uid += "}"
            if f"- /app/startup:exec,mode=0700,uid={uid},gid={gid}" not in block:
                failures.append(
                    f"{svc.where}: /app/startup must be a tmpfs owned by the client's `user:` ({uid}:{gid})."
                )
            net = name.removeprefix("fl-client-")
            if "- FL_ENROLMENT=true" not in block or f"- FL_NET={net}" not in block:
                failures.append(f"{svc.where}: must set FL_ENROLMENT=true and FL_NET={net}.")


def check_images_tolerate_a_foreign_uid(failures: list[str]) -> None:
    """Each image a prod compose may re-point still carries the change that lets an unknown uid run it."""
    for rel, needles in FOREIGN_UID_IMAGE_FIXES.items():
        path = REPO_ROOT / rel
        if not path.exists():
            failures.append(f"{rel}: expected file is missing")
            continue
        text = path.read_text()
        for needle in needles:
            if needle not in text:
                failures.append(
                    f"{rel}: no longer contains `{needle}`. The prod compose runs this image as the kit's "
                    f"FLIP_UID, which owns nothing in it; this is what let that uid write what the service "
                    f"writes at run time (FLIP#1731)."
                )


# Images that take a `USER root` step to apply those changes must hand back to their own user.
IMAGES_ENDING_NON_ROOT = ("trust/orthanc/Dockerfile", "trust/xnat/xnat/Dockerfile")

# XNAT's Container Service jobs run as the uid the backend's `container-user` names; under FLIP_UID
# that must be xnat-web's uid, or dcm2niix cannot read the 640 files it archives (FLIP#1731).
CS_CONTAINER_USER_PLUMBING = {
    "trust/xnat/Makefile": "export XNAT_CS_CONTAINER_USER := $(if $(FLIP_UID),$(FLIP_UID):$(FLIP_GID))",
    "trust/xnat/docker-compose-stack.yml": "XNAT_CS_CONTAINER_USER=${XNAT_CS_CONTAINER_USER:-}",
    "trust/xnat/xnat/config/configure-dcm2niix.sh": '.["container-user"] = $user',
}


def check_images_hand_back_to_their_user(failures: list[str]) -> None:
    """A Dockerfile that steps to root for a mode change ends on a non-root USER."""
    for rel in IMAGES_ENDING_NON_ROOT:
        users = re.findall(r"^USER\s+(\S+)", (REPO_ROOT / rel).read_text(), re.M)
        if not users or users[-1] in ("root", "0", "0:0"):
            last = users[-1] if users else "missing"
            failures.append(f"{rel}: the last USER directive is {last}; it must not be root.")


def check_container_service_jobs_follow_flip_uid(failures: list[str]) -> None:
    for rel, needle in CS_CONTAINER_USER_PLUMBING.items():
        if needle not in (REPO_ROOT / rel).read_text():
            failures.append(
                f"{rel}: no longer contains `{needle}`: under FLIP_UID the Container Service jobs would run "
                f"as 1001 and could not read the archive xnat-web writes (FLIP#1731)."
            )


def check_nvflare_client_kit_is_read_only(failures: list[str]) -> None:
    """Every NVFLARE fl-client mounts the kit's local/ and startup/ read-only and waits for fl-client-init.

    fl-client-init does every write into them before the client starts (FLIP#1570): the kit and the
    rendered site config are read-only to the running client.
    """
    for rel in NVFLARE_CLIENT_COMPOSE_FILES:
        services = {svc.name: svc for svc in parse_services(REPO_ROOT / rel)}
        init = services.get("fl-client-init")
        if init is None:
            failures.append(f"{rel}: no fl-client-init service to write the fl-clients' kits (FLIP#1570).")
            continue
        clients = [svc for name, svc in services.items() if name.startswith("fl-client-") and svc is not init]
        if not clients:
            failures.append(f"{rel}: no fl-client service found, so the read-only guard asserts over nothing.")
        for svc in clients:
            modes = svc.mount_modes()
            for target in ("/app/local", "/app/startup"):
                if modes.get(target) != "ro":
                    failures.append(
                        f"{svc.where}: mounts {target} as {modes.get(target, 'nothing')}; it must be `:ro`, "
                        f"with fl-client-init doing every write (FLIP#1570)."
                    )
            block = "\n".join(svc.lines)
            waits = r"depends_on:\s*\n\s+fl-client-init:\s*\n\s+condition: service_completed_successfully"
            if not re.search(waits, block):
                failures.append(
                    f"{svc.where}: does not wait for fl-client-init (service_completed_successfully), so it "
                    f"could start on a kit nothing rendered (FLIP#1570)."
                )
        # Each client's own kit, by host source: the union of every kit's subdirs is not enough.
        init_written = {
            (src, t.rsplit("/", 1)[-1])
            for t, (src, mode) in init.mounts().items()
            if KIT_INIT_TARGET.match(t) and mode == "rw"
        }
        for svc in clients:
            client_mounts = svc.mounts()
            for sub in ("local", "startup"):
                src = client_mounts.get(f"/app/{sub}", ("", ""))[0]
                if (src, sub) not in init_written:
                    failures.append(
                        f"{init.where}: does not mount {svc.name}'s {sub}/ ({src or 'none'}) writable at "
                        f"/kit/<net>/{sub}, so nothing renders that client's kit (FLIP#1570)."
                    )


def check_no_uname_runtime_paths(failures: list[str]) -> None:
    """`/home/${UNAME}` as a runtime path is the build/runtime conflation itself.

    UNAME is a *build* arg. Using it to name a runtime path means the compose only works
    for images built by the same person who runs them, which is the whole of FLIP#1171.
    """
    for path in sorted((REPO_ROOT / "deploy").rglob("compose*.yml")) + sorted(
        (REPO_ROOT / "trust" / "deploy").rglob("compose*.yml")
    ):
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if "/home/${UNAME}" in line:
                failures.append(
                    f"{path.relative_to(REPO_ROOT)}:{n}: uses /home/${{UNAME}} as a runtime path. "
                    f"UNAME is a build arg; naming a runtime path with it means the compose only "
                    f"works for images built by whoever runs them (FLIP#1171). Use /home/flip."
                )


def check_host_gid_is_required(failures: list[str]) -> None:
    """Never guess the host group that reads provisioned keys and writes shared dev directories."""
    for glob in ("deploy/**/compose*.yml", "trust/deploy/**/compose*.yml", "fl-services/*/compose*.yml"):
        paths = sorted(REPO_ROOT.glob(glob))
        if not paths:
            failures.append(f"{glob}: matched no compose files")
        for path in paths:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                # Any DOCKER_GID left once the required form is removed is a default, a bare or an unbraced use.
                if "DOCKER_GID" in re.sub(r"\$\{DOCKER_GID:\?[^}]*\}", "", line):
                    failures.append(
                        f"{path.relative_to(REPO_ROOT)}:{number}: `{line.strip()}` must require a non-empty "
                        "DOCKER_GID with ${DOCKER_GID:?...}; the Makefile exports the host gid (FLIP#1404)."
                    )


def main() -> int:
    failures: list[str] = []
    try:
        check_kit_mounters_run_as_host_uid(failures)
        check_user_override_names_the_user(failures)
        check_dev_fl_services_are_non_root(failures)
        check_bind_mount_writers_follow_flip_uid(failures)
        check_images_tolerate_a_foreign_uid(failures)
        check_images_hand_back_to_their_user(failures)
        check_container_service_jobs_follow_flip_uid(failures)
        check_nvflare_client_kit_is_read_only(failures)
        check_nvflare_enrolment_overlay(failures)
        check_no_uname_runtime_paths(failures)
        check_host_gid_is_required(failures)
    except ValueError as exc:
        failures.append(str(exc))

    if failures:
        print("❌ container identity guards failed:\n")
        for f in failures:
            print(f"  - {f}\n")
        return 1
    print("✅ container identity guards passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
