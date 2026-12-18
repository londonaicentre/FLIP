#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# ///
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
"""Pick the release a trust site upgrades to, confirm it, and pin the kit to it (FLIP#1204).

The operator-side half of ``make upgrade-onprem-trust`` / ``make -C trust upgrade-trust``.
Everything that decides *what* to move to happens here, before any container is touched:

1. **Target.** ``--tag`` when given, otherwise the build the hub runs — read from
   ``GET <CENTRAL_HUB_API_URL>/health`` ``version``, the URL trust-api already polls, so the
   target never depends on GitHub egress from the trust host. Defaulting to the hub, not to
   the newest GitHub release, is deliberate: hub↔site coupling (the FL framework pin, cipher
   flag-days) means the hub's release is by construction the latest a site *can* run. A hub that does
   not report a pullable image tag (built before FLIP#1204, or unreachable) makes this
   script stop and ask for ``TAG=`` rather than guess.
   A hub deployed by the CI Terraform apply runs the ``sha-<short7>`` build of its commit; when
   this checkout sits on that commit and carries its release tag, the release tag is targeted
   instead — it names the same code, and every image is published at it.
   For a release target, GitHub's release list is read too (5 s, advisory only: an unreachable
   GitHub prints one line and changes nothing). A newer stable platform release is reported
   with both release dates. When the hub already runs it (its tag, or the ``sha-`` build of its
   commit) the operator may stop and move the checkout to it instead (exit 4, nothing
   changed); otherwise it is a warning, since a site cannot run ahead of the Central Hub.
   ``--yes`` and ``--dry-run`` never ask.
2. **Guards**, in this order. The tag must look like an image tag (``v<X.Y.Z>`` or
   ``sha-<short7>`` — never ``prod``/``stag``, which move under a site); a move to an older
   release (a release's own pre-releases included) needs ``--force``; for a release target the
   **checkout must be at that tag** — the compose files, Makefiles and XNAT stack that run the
   images come from this git checkout, not from the images, so a site on the v0.6.0 tree
   pulling v1.0.0 images is an untested pairing (and the verb itself may differ);
   ``--allow-checkout-drift`` overrides for a deliberate mismatch such as testing a branch, and
   ``sha-`` targets are never checked (there is no tag to check out for one); every image the
   site pulls must exist at that tag in the registry (``docker manifest inspect``, so a tag
   that was only ever built for *some* images — every ``sha-`` tag, since each image's CI
   build is path-filtered — is refused before the kit is rewritten, rather than failing
   half-way through ``compose pull`` or, worse, after XNAT's ``compose up`` stopped a running
   container for an image that cannot be pulled); and last, the operator confirms the printed
   ``site vA → target vB`` unless ``--yes``.
3. **Pin.** ``DOCKER_TAG`` and ``DOCKER_FL_TAG`` in the kit's Hub-shared block are rewritten
   in place, so the kit always records what is installed. The Makefile then re-includes the
   kit in a sub-make and does the pull / recreate. ``--fl-tag`` pins ``DOCKER_FL_TAG`` apart
   from the rest (the FL images' CI builds are path-filtered like orthanc's, so a ``sha-``
   move usually needs it); a release moves everything to one tag and never does.

``resolve`` prints only the release the hub runs, for a caller that must move its checkout to the
target before ``plan`` will take it: the Azure VM node's ``flip-node upgrade`` (FLIP#2503).

Usage:
    uv run --no-config trust/deploy/scripts/site_upgrade.py plan --kit-file trust/.env.<CODE>.<env> \\
        [--tag vX.Y.Z] [--fl-tag vX.Y.Z] [--force] [--yes] [--hub-url URL] [--dry-run] \\
        [--allow-checkout-drift] [--auto-upgrade]
    uv run --no-config trust/deploy/scripts/site_upgrade.py resolve --kit-file trust/.env.<CODE>.<env> \\
        [--hub-url URL]

Exit codes (the Makefile's contract): 0 pinned (or, with ``--dry-run``, resolved and checked
without pinning; for ``resolve``, the release printed); 2 no usable target — pass ``--tag`` (also a
malformed ``--fl-tag``, or no hub URL to ask); 3 refused downgrade (pass ``--force``); 4 not
confirmed (pass ``--yes`` for a scripted run), or stopped to move to a newer release the hub
already runs; 5 an image is missing at the target tag, or the registry could not be asked (the
message says which); 6 the checkout is not at the target release (``git fetch --tags origin && git
checkout <tag>``, then re-run from the new checkout), or git could not say which commit it is at.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import trust_kit_lib as tkl  # noqa: E402

#: A pullable, immutable image tag: a platform release (`v0.6.0`, pre-releases like
#: `v0.6.1-rc.1` included) or the CI short-sha tag. Deliberately NOT the floating
#: `prod` / `stag` / `latest`, and not a bare pyproject version (`0.6.0`). The Helm chart's
#: flip-trust.seedSourceRef (templates/_helpers.tpl) matches the same two shapes.
_RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:[-.]([0-9A-Za-z.-]+))?$")
_SHA_TAG = re.compile(r"^sha-[0-9a-f]{7}$")

EXIT_NEEDS_TAG = 2
EXIT_DOWNGRADE = 3
EXIT_NOT_CONFIRMED = 4
EXIT_MISSING_IMAGES = 5
EXIT_CHECKOUT_MISMATCH = 6

#: The FLIP checkout this script runs from — what the compose files, Makefiles and XNAT stack
#: come from. Not configurable: the verb is `make …` in that checkout.
_REPO_ROOT = Path(__file__).resolve().parents[3]
_GIT_TIMEOUT_SECONDS = 10.0

_HUB_TIMEOUT_SECONDS = 10.0
_MANIFEST_TIMEOUT_SECONDS = 60.0

#: Where platform releases are published. Asked only to tell the operator about a release newer
#: than the target — the target never comes from here — so it gets a short timeout, and an
#: unreachable GitHub (a trust host behind an NHS firewall) changes nothing.
_GITHUB_REPO_API = "https://api.github.com/repos/londonaicentre/FLIP"
_GITHUB_TIMEOUT_SECONDS = 5.0
#: A stable platform release. Not `v0.7.0-rc.1`, and not a component release (`flip-utils-v0.10.0`).
_STABLE_RELEASE = re.compile(r"^v\d+\.\d+\.\d+$")

#: Where a deployed site pulls every image from, whatever its kit says: the prod compose
#: files hardcode it and trust/xnat/Makefile pins it (FLIP#1480).
_SITE_REGISTRY = "ghcr.io/londonaicentre/"

#: Every repo-built image a compose site pulls (`trust/deploy/compose/compose_trust.prod.yml`,
#: `trust/xnat/docker-compose-stack.yml`, `trust/deploy/compose/compose_trust.prod.<backend>.yml`)
#: with the kit key that pins it away from ``DOCKER_TAG`` when set — the compose files'
#: ``${OMOP_DB_TAG:-${DOCKER_TAG}}`` / ``${ORTHANC_TAG:-…}`` opt-outs and the XNAT Makefile's
#: ``XNAT_TAG ?= ${DOCKER_TAG}``. A pinned image is checked at its pin, not at the target.
_SITE_IMAGE_PINS = {
    "trust-api": None,
    "imaging-api": None,
    "data-access-api": None,
    "omop-db": "OMOP_DB_TAG",
    "orthanc": "ORTHANC_TAG",
    "xnat-web": "XNAT_TAG",
    "xnat-db": "XNAT_TAG",
    "web-proxy": "XNAT_TAG",
}
_FL_CLIENT_IMAGE = {"nvflare": "flare-fl-client", "flower": "flower-supernode"}


class NeedsTag(Exception):
    """The target release cannot be resolved without an explicit ``--tag``."""


def is_image_tag(tag: str | None) -> bool:
    """True for ``v<X.Y.Z>[-pre]`` and ``sha-<short7>``; False for anything else."""
    return bool(tag) and (bool(_RELEASE_TAG.match(tag)) or bool(_SHA_TAG.match(tag)))  # type: ignore[arg-type]


def _release_order(tag: str) -> tuple | None:
    """A sort key for a release tag, semver precedence: ``v0.7.0-rc.1 < v0.7.0-rc.2 < v0.7.0``.

    A release sorts above its own pre-releases, and pre-release identifiers compare numerically
    when both are numbers (``rc.10`` > ``rc.2``). None for anything that is not a release tag.
    """
    m = _RELEASE_TAG.match(tag)
    if not m:
        return None
    pre = m.group(4)
    if pre is None:
        pre_key: tuple = (1,)
    else:
        pre_key = (0, *((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split(".")))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), pre_key)


def is_downgrade(current: str, target: str) -> bool:
    """Whether ``current → target`` moves a site to an older release.

    Only a release→release move is decidable; shas carry no order, so any move involving one
    is not called a downgrade (the operator chose it explicitly, or the hub runs it). Moving a
    release back to one of its own pre-releases is a downgrade.
    """
    cur, tgt = _release_order(current), _release_order(target)
    if cur is None or tgt is None:
        return False
    return tgt < cur


def read_kit(kit_file: Path) -> dict[str, str]:
    """The kit file as every Python reader reads it (``trust_kit_lib.read_kit``); a missing one raises."""
    return tkl.read_kit(kit_file)


def fetch_hub_version(hub_url: str, timeout: float = _HUB_TIMEOUT_SECONDS) -> str | None:
    """``version`` from the hub's ``GET /health``, or None when the body carries none.

    Raises:
        urllib.error.URLError: The hub is unreachable (the caller turns this into NeedsTag).
    """
    request = urllib.request.Request(f"{hub_url.rstrip('/')}/health", headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 — the kit's own hub URL
        body = json.loads(response.read().decode() or "{}")
    version = body.get("version") if isinstance(body, dict) else None
    return version if isinstance(version, str) else None


def resolve_target(cli_tag: str | None, hub_url: str) -> tuple[str, str]:
    """The tag to move to and where it came from (``"cli"`` or ``"hub"``).

    Raises:
        NeedsTag: No usable tag — the CLI value is not an image tag, the hub is unreachable,
            or the hub reports something that is not a pullable tag.
    """
    if cli_tag is not None:
        if not is_image_tag(cli_tag):
            raise NeedsTag(
                f"TAG={cli_tag!r} is not an image tag. Use a release (vX.Y.Z) or a CI sha tag "
                "(sha-<short7>) — floating tags such as prod/stag move under a site."
            )
        return cli_tag, "cli"
    try:
        reported = fetch_hub_version(hub_url)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise NeedsTag(
            f"Could not read the hub's version from {hub_url}/health ({type(e).__name__}: {e}). "
            "Pass the release explicitly: TAG=vX.Y.Z"
        ) from e
    if not is_image_tag(reported):
        raise NeedsTag(
            f"The hub at {hub_url} reports version {reported!r}, which is not a pullable image tag "
            "(a hub built before FLIP#1204 reports its pyproject version, or nothing). "
            "Pass the release explicitly: TAG=vX.Y.Z"
        )
    assert reported is not None
    return reported, "hub"


class Release(NamedTuple):
    """A published stable platform release."""

    tag: str
    published: datetime


class ReleasesUnavailable(Exception):
    """GitHub could not list the releases: unreachable, rate-limited, or an unexpected answer."""


def _github_get(path: str, accept: str) -> bytes:
    request = urllib.request.Request(
        f"{_GITHUB_REPO_API}/{path}", headers={"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    )
    with urllib.request.urlopen(request, timeout=_GITHUB_TIMEOUT_SECONDS) as response:  # noqa: S310 — fixed https URL
        return response.read()


def fetch_releases() -> list[Release]:
    """Every published stable platform release on GitHub, newest first.

    Drafts, pre-releases and component releases are left out: GitHub marks ``flip-utils-v0.10.0``
    "Latest" as readily as the platform's ``v0.10.0``.

    Raises:
        ReleasesUnavailable: GitHub could not be asked, or did not answer with a release list.
    """
    try:
        body = json.loads(_github_get("releases?per_page=100", "application/vnd.github+json").decode())
        if not isinstance(body, list):
            raise ValueError(f"expected a list of releases, got {type(body).__name__}")
        releases = [
            Release(r["tag_name"], datetime.fromisoformat(r["published_at"].replace("Z", "+00:00")))
            for r in body
            if not r.get("draft")
            and not r.get("prerelease")
            and r.get("published_at")
            and _STABLE_RELEASE.match(r.get("tag_name") or "")
        ]
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ReleasesUnavailable(f"{type(e).__name__}: {e}") from e
    return sorted(releases, key=lambda r: r.published, reverse=True)


def release_commit(tag: str) -> str | None:
    """The commit a release tag points at, from GitHub; None when GitHub cannot say."""
    try:
        sha = _github_get(f"commits/{tag}", "application/vnd.github.sha").decode().strip()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None


def newer_release(target: str, releases: list[Release]) -> Release | None:
    """The newest (latest published) release when it is ahead of ``target``; None otherwise.

    "Ahead" is release order. FLIP releases are cut from main in version order, so it agrees with
    the dates, and it keeps a pre-release of the NEXT release, which is ahead of the newest, from
    being told to go back. A ``sha-`` target has no place in either order.
    """
    target_order = _release_order(target)
    if target_order is None or not releases:
        return None
    newest = max(releases, key=lambda r: r.published)
    newest_order = _release_order(newest.tag)
    return newest if newest_order is not None and newest_order > target_order else None


def _day(moment: datetime) -> str:
    return f"{moment.day} {moment:%b %Y}"


def _runs_release(hub_version: str | None, release: Release) -> bool | None:
    """Whether a hub reporting ``hub_version`` runs ``release``: its tag, or the ``sha-`` build of its commit.

    None when that cannot be told — no version, or a sha GitHub could not match to the release.
    """
    if hub_version is None:
        return None
    if hub_version == release.tag:
        return True
    if not _SHA_TAG.match(hub_version):
        return False
    commit = release_commit(release.tag)
    return None if commit is None else hub_version == f"sha-{commit[:7]}"


def _offer_newer_release(target: str, source: str, hub_url: str, can_ask: bool) -> int | None:
    """Tell the operator about a release newer than ``target``: the exit code to stop with, or None to go on.

    It is a choice only when the hub already runs the newer release; otherwise a warning, since a
    site ahead of the Central Hub is the untested pairing the hub default exists to avoid. Moving to it is
    always a re-run from a new checkout, never done here: the compose files and this very verb
    come from the checkout, which is still at the older release.
    """
    if not _RELEASE_TAG.match(target):
        return None
    try:
        releases = fetch_releases()
    except ReleasesUnavailable as e:
        print(f"   ℹ️  could not check GitHub for a newer release ({e}) — carrying on")
        return None
    newer = newer_release(target, releases)
    if newer is None:
        return None
    published = {r.tag: r.published for r in releases}
    was = f" ({target} was released {_day(published[target])})" if target in published else ""
    print(f"⚠️  A more recent release exists: {newer.tag}, released {_day(newer.published)}{was}.")
    behind = f"and a site cannot run ahead of the Central Hub — move to {newer.tag} once it has."

    if source == "hub":
        # The target is the hub's own release: had the hub run the newer one, that would be the target.
        print(f"   The Central Hub runs {target}, {behind}")
        return None
    try:
        hub_version = fetch_hub_version(hub_url) if hub_url else None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        hub_version = None
    runs = _runs_release(hub_version, newer)
    if runs is None:
        why = f"it reports {hub_version}" if hub_version else "its version could not be read"
        print(f"   Move to it only once the Central Hub runs it — a site cannot run ahead of the Central Hub ({why}).")
        return None
    if not runs:
        print(f"   The Central Hub runs {hub_version}, {behind}")
        return None

    print("   The Central Hub already runs it.")
    move = f"git -C {_REPO_ROOT} fetch --tags origin && git -C {_REPO_ROOT} checkout {newer.tag}"
    if not can_ask or not getattr(sys.stdin, "isatty", lambda: False)():
        print(f"   Continuing to {target}, as specified. To move to {newer.tag} instead: {move}, then re-run")
        print(f"   with TAG={newer.tag}.")
        return None
    if _ask(f"   Continue to {target}, or stop here to move to {newer.tag}? [C/l] ") not in {"l", "latest"}:
        return None
    print(f"❌ Stopped. Nothing changed. To move to {newer.tag}, bring the checkout to it, then re-run")
    print(f"   with TAG={newer.tag}:")
    print(f"     {move}")
    print("   (your kit, FL kit and data directories are untracked and stay in place).")
    return EXIT_NOT_CONFIRMED


def _runs_upgrade_agent(kit: dict[str, str], auto_upgrade: bool = False) -> bool:
    """Whether this site runs the in-cluster Helm auto-upgrade agent (FLIP#1644, #2632)."""
    return auto_upgrade or kit.get("K8S_AUTO_UPGRADE", "").strip().lower() in {"1", "true", "yes"}


def site_images(kit: dict[str, str], tag: str, fl_tag: str | None = None, *, auto_upgrade: bool = False) -> list[str]:
    """Every image reference the site would pull once the kit pins ``tag`` (FL client at ``fl_tag``)."""
    refs = [f"{_SITE_REGISTRY}{name}:{(pin and kit.get(pin)) or tag}" for name, pin in _SITE_IMAGE_PINS.items()]
    # The optional MONAI Label overlay (compose_trust.prod.monailabel.yml) pulls at DOCKER_TAG
    # too, but only on a kit that turns it on — the same exact-"true" test as trust/Makefile.
    if kit.get("MONAI_LABEL", "").strip() == "true":
        refs.append(f"{_SITE_REGISTRY}monailabel:{tag}")
    # Helm sites with auto-upgrade on run trust-upgrade-agent as a CronJob (trust/deploy/helm/values.yaml).
    if _runs_upgrade_agent(kit, auto_upgrade):
        refs.append(f"{_SITE_REGISTRY}trust-upgrade-agent:{tag}")
    fl_client = _FL_CLIENT_IMAGE.get(kit.get("FL_BACKEND") or "nvflare", _FL_CLIENT_IMAGE["nvflare"])
    return [*refs, f"{_SITE_REGISTRY}{fl_client}:{fl_tag or tag}"]


class RegistryUnavailable(Exception):
    """The registry could not be asked whether an image exists (auth, network, rate limit)."""


#: What ``docker manifest inspect`` prints when the registry says the image or tag is absent —
#: the same list deploy/aws/scripts/resolve-image-tags.sh treats as "not published".
_ABSENT_MARKERS = (
    "manifest unknown",
    "manifest_unknown",
    "no such manifest",
    "not found",
    "name unknown",
    "name_unknown",
)


def manifest_exists(ref: str, timeout: float = _MANIFEST_TIMEOUT_SECONDS) -> bool:
    """``docker manifest inspect`` as an existence probe: the registry's answer, nothing pulled.

    Raises:
        RegistryUnavailable: The probe failed without the registry saying the image is absent —
            reporting that as "not published" would send the operator after a different tag
            when the fault is a login, the network or a rate limit.
    """
    try:
        result = subprocess.run(
            ["docker", "manifest", "inspect", ref], capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as e:
        raise RegistryUnavailable(f"{ref}: no answer within {timeout:.0f}s") from e
    except OSError as e:
        raise RegistryUnavailable(f"{ref}: could not run docker ({e})") from e
    if result.returncode == 0:
        return True
    output = f"{result.stdout}\n{result.stderr}"
    if any(marker in output.lower() for marker in _ABSENT_MARKERS):
        return False
    detail = output.strip() or "(no output)"
    raise RegistryUnavailable(f"{ref}: docker manifest inspect exited {result.returncode}: {detail}")


def missing_images(
    kit: dict[str, str], tag: str, fl_tag: str | None = None, *, auto_upgrade: bool = False
) -> list[str]:
    """The site's image references that the registry does not serve at ``tag`` / ``fl_tag``.

    Raises:
        RegistryUnavailable: Propagated from :func:`manifest_exists`.
    """
    return [ref for ref in site_images(kit, tag, fl_tag, auto_upgrade=auto_upgrade) if not manifest_exists(ref)]


class CheckoutUnknown(Exception):
    """This is a git checkout, but git could not say which commit or tags it is at."""


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """``git -C repo_root <args>``.

    Raises:
        CheckoutUnknown: git is not installed, timed out, or refused (e.g. "dubious ownership"
            when a checkout owned by another user is run under sudo) — with git's own message.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CheckoutUnknown(f"git {' '.join(args)}: {e}") from e
    if result.returncode != 0:
        raise CheckoutUnknown(f"git {' '.join(args)}: {(result.stderr or result.stdout).strip() or 'failed'}")
    return result


def checkout_tags(repo_root: Path = _REPO_ROOT) -> list[str] | None:
    """Every git tag on the checkout's HEAD (``[]`` when untagged), or None outside a git checkout.

    Reads the tags the checkout has *fetched*: a release that was cut after the last
    ``git fetch --tags`` is not on HEAD however the tree got there, which is the right answer —
    the fix the caller prints starts with the fetch.

    Raises:
        CheckoutUnknown: ``repo_root`` is a git checkout but git failed to answer. Only a tree
            with no ``.git`` at all (an unpacked archive) is "not a checkout".
    """
    if not (repo_root / ".git").exists():
        return None
    out = _run_git(repo_root, "tag", "--points-at", "HEAD").stdout
    return [line.strip() for line in out.splitlines() if line.strip()]


def release_for_sha(target: str, repo_root: Path = _REPO_ROOT) -> str | None:
    """The release tag this checkout carries when ``target`` is the ``sha-`` build of its HEAD.

    A hub deployed by the CI Terraform apply runs the ``sha-<short7>`` build of the release
    commit rather than ``:v<X.Y.Z>``. From a checkout at that commit's release tag the two name
    the same code, and only the release tag is published for every site image. None when the
    target is not a sha tag, the checkout is elsewhere, or git cannot say.
    """
    if not _SHA_TAG.match(target):
        return None
    try:
        tags = checkout_tags(repo_root)
        if not tags or f"sha-{_run_git(repo_root, 'rev-parse', 'HEAD').stdout.strip()[:7]}" != target:
            return None
    except CheckoutUnknown:
        return None
    return max((t for t in tags if _RELEASE_TAG.match(t)), key=_release_order, default=None)


def release_of_build(target: str, repo_root: Path = _REPO_ROOT) -> str | None:
    """The newest stable release tag on the commit a ``sha-<short7>`` build was made from.

    Unlike :func:`release_for_sha`, the commit need not be HEAD: it is looked up among the commits
    and tags this checkout has fetched, so the caller fetches first. None when the target is not a
    sha tag, no fetched commit (or more than one) abbreviates to it, or that commit carries no
    stable release tag.
    """
    if not _SHA_TAG.match(target):
        return None
    try:
        commit = _run_git(repo_root, "rev-parse", "--verify", "--quiet", f"{target[4:]}^{{commit}}").stdout.strip()
        tags = _run_git(repo_root, "tag", "--points-at", commit).stdout.split()
    except CheckoutUnknown:
        return None
    return max((t for t in tags if _STABLE_RELEASE.match(t)), key=_release_order, default=None)


def describe_checkout(repo_root: Path = _REPO_ROOT) -> str:
    """Where the checkout sits, for the message — a tag, ``v0.6.0-12-gabc1234``, or a bare sha.

    Matched against ``v[0-9]*`` so only PLATFORM releases are named. The repo also carries
    component tags (``flip-utils-v0.5.0``) and one-off ones, and an unmatched ``git describe``
    picks whichever is nearest — telling an operator their tree is at "flip-utils-v0.5.0"
    when the release it is being compared against is a platform v0.6.0.
    """
    try:
        described = _run_git(repo_root, "describe", "--tags", "--always", "--match", "v[0-9]*").stdout.strip()
    except CheckoutUnknown:
        described = ""
    return described or "<unknown>"


def write_tags(kit_file: Path, tag: str, fl_tag: str | None = None) -> None:
    """Pin ``DOCKER_TAG`` (and ``DOCKER_FL_TAG``, to ``fl_tag`` or the same) in the kit, kit kept 0600."""
    lines = kit_file.read_text().split("\n")
    trailing_newline = lines and lines[-1] == ""
    if trailing_newline:
        lines = lines[:-1]
    lines = tkl.upsert(lines, "DOCKER_TAG", tag)
    lines = tkl.upsert(lines, "DOCKER_FL_TAG", fl_tag or tag)
    tkl.write_secure(kit_file, lines)


def _ask(prompt: str) -> str:
    """The operator's answer, lower-cased; an answer the terminal's encoding cannot decode counts as none.

    A non-Latin keyboard layout on a terminal that is not UTF-8 sends `y` as a byte Python cannot
    decode, which would otherwise end the upgrade in a traceback.
    """
    try:
        return input(prompt).strip().lower()
    except UnicodeDecodeError:
        print("   (could not read that answer: switch the keyboard to a Latin layout and re-run)")
        return ""


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not getattr(sys.stdin, "isatty", lambda: False)():
        print(f"{prompt}\n  (no terminal to confirm on — pass YES=1 for a scripted run)")
        return False
    return _ask(f"{prompt} Proceed? [y/N] ") in {"y", "yes"}


def plan(args: argparse.Namespace) -> int:
    kit_file = Path(args.kit_file)
    kit = read_kit(kit_file)
    current = kit.get("DOCKER_TAG", "") or "<unset>"
    hub_url = args.hub_url or kit.get("CENTRAL_HUB_API_URL", "")
    if not args.tag and not hub_url:
        print("❌ No CENTRAL_HUB_API_URL in the kit and no --hub-url — cannot ask the hub. Pass TAG=vX.Y.Z")
        return EXIT_NEEDS_TAG

    try:
        target, source = resolve_target(args.tag, hub_url)
    except NeedsTag as e:
        print(f"❌ {e}")
        return EXIT_NEEDS_TAG

    fl_tag = args.fl_tag
    if fl_tag is not None and not is_image_tag(fl_tag):
        print(f"❌ FL_TAG={fl_tag!r} is not an image tag (vX.Y.Z or sha-<short7>).")
        return EXIT_NEEDS_TAG

    origin = "from the hub" if source == "hub" else "from TAG="
    if source == "hub":
        release = release_for_sha(target)
        if release:
            origin = f"the hub runs {target}, the build of this checkout's {release}"
            target = release
    fl_note = f", FL client {kit.get('DOCKER_FL_TAG', '') or '<unset>'} → {fl_tag}" if fl_tag else ""
    print(f"⬆️  site {current} → target {target} ({origin}{fl_note})")
    if target == current:
        print("   The kit already pins this tag — re-applying (the pull + recreate only touches what changed).")
    elif is_downgrade(current, target):
        if not args.force:
            print(f"❌ {current} → {target} is a downgrade. Re-run with FORCE=1 if that is intended.")
            return EXIT_DOWNGRADE
        print("   ⚠️  downgrade forced (FORCE=1) — XNAT database migrations are forward-only; restore from a dump")

    stop = _offer_newer_release(target, source, hub_url, can_ask=not (args.yes or args.dry_run))
    if stop is not None:
        return stop

    # The compose files, Makefiles and XNAT stack that run the target's images come from this
    # checkout, so a release target must be run from the tree tagged with it. Checked before the
    # registry: a stale tree is the cheaper thing to fix, and the verb itself may differ there.
    if _RELEASE_TAG.match(target):
        try:
            tags = checkout_tags()
        except CheckoutUnknown as e:
            if not args.allow_checkout_drift:
                print(
                    f"❌ git could not say which commit {_REPO_ROOT} is at, so it cannot be checked against {target}:"
                )
                print(f"     {e}")
                print("   'dubious ownership' means the checkout belongs to another user than the one running this")
                print("   (typically under sudo) — mark it safe as that user, then re-run:")
                print(f"     git config --global --add safe.directory {_REPO_ROOT}")
                print("   Nothing changed. ALLOW_CHECKOUT_DRIFT=1 overrides.")
                return EXIT_CHECKOUT_MISMATCH
            print(f"   ⚠️  git could not say where this checkout is ({e}) — drift allowed (ALLOW_CHECKOUT_DRIFT=1)")
        else:
            if tags is None:
                print(f"   ⚠️  {_REPO_ROOT} is not a git checkout — cannot confirm its files match {target}; continuing")
            elif target in tags:
                print(f"   ✓ checkout is at {target}")
            elif args.allow_checkout_drift:
                print(f"   ⚠️  checkout is {describe_checkout()}, not {target} — drift allowed (ALLOW_CHECKOUT_DRIFT=1)")
            else:
                print(f"❌ This checkout is {describe_checkout()}, but the target is {target}.")
                print("   The compose files, Makefiles and XNAT stack that run the images come from the checkout,")
                print("   not from the images — move it to the release first, then re-run from the new checkout:")
                print(f"     git -C {_REPO_ROOT} fetch --tags origin && git -C {_REPO_ROOT} checkout {target}")
                print("   (your kit, FL kit and data directories are untracked and stay in place). Nothing changed.")
                print("   ALLOW_CHECKOUT_DRIFT=1 overrides, for a deliberate mismatch such as testing a branch.")
                return EXIT_CHECKOUT_MISMATCH

    if shutil.which("docker") is None:
        print("   ⚠️  docker CLI not found — skipping the registry check; the pull will report a missing image")
    else:
        try:
            missing = missing_images(kit, target, fl_tag, auto_upgrade=args.auto_upgrade)
        except RegistryUnavailable as e:
            print(f"❌ Could not ask the registry whether {target} is published:")
            print(f"     {e}")
            print("   That is a login, network or rate-limit fault, not a missing image: check `docker login`")
            print("   for the registry and this host's route to it, then re-run. Nothing changed.")
            if "denied" in str(e):
                # The site images are public: ghcr.io refuses them only to a client presenting a bad login.
                print("   ghcr.io answers 'denied' to a stale or expired login even for public images:")
                print("   `docker logout ghcr.io` (with sudo too, if the upgrade runs under sudo), then re-run.")
            return EXIT_MISSING_IMAGES
        if missing:
            print(f"❌ {target} is not published for every image this site runs:")
            for ref in missing:
                print(f"     {ref}")
            print("   A release tag (vX.Y.Z) builds every image; a sha- tag only carries the images that")
            print("   commit changed. Nothing changed — pick a tag that exists for all of them, or hold")
            print("   the odd one at its own build (FL_TAG=, or OMOP_DB_TAG / ORTHANC_TAG in the kit).")
            print("   XNAT_TAG pins all three XNAT images, whose builds no longer share sha- tags;")
            print("   set XNAT_TAG=vX.Y.Z (or stag/prod), published for all three, on a sha- move.")
            return EXIT_MISSING_IMAGES
        print(f"   ✓ all {len(site_images(kit, target, fl_tag, auto_upgrade=args.auto_upgrade))} images are published")

    if args.dry_run:
        print("   (dry run — kit not modified)")
        return 0
    pins = f"DOCKER_TAG={target}, DOCKER_FL_TAG={fl_tag or target}"
    if not _confirm(f"   This pins {pins} in {kit_file}.", args.yes):
        print("❌ Not confirmed — nothing changed.")
        return EXIT_NOT_CONFIRMED

    write_tags(kit_file, target, fl_tag)
    print(f"✅ {kit_file.name}: {pins}")
    return 0


def resolve(args: argparse.Namespace) -> int:
    """Print the stable release the hub runs, and nothing else on stdout; why not, on stderr.

    A hub on the ``sha-`` build of a release commit (the CI apply) names that release. A release
    candidate, or a build of an untagged commit, names none: the caller passes a tag instead.
    """
    hub_url = args.hub_url or read_kit(Path(args.kit_file)).get("CENTRAL_HUB_API_URL", "")
    if not hub_url:
        print(
            "❌ No CENTRAL_HUB_API_URL in the kit and no --hub-url — cannot ask the hub. Pass TAG=vX.Y.Z",
            file=sys.stderr,
        )
        return EXIT_NEEDS_TAG
    try:
        target, _ = resolve_target(None, hub_url)
    except NeedsTag as e:
        print(f"❌ {e}", file=sys.stderr)
        return EXIT_NEEDS_TAG
    release = target if _STABLE_RELEASE.match(target) else release_of_build(target)
    if release is None:
        print(
            f"❌ The hub at {hub_url} runs {target}, which names no stable release this checkout has fetched "
            "(a release candidate, or a build of an untagged commit). Pass the release explicitly: TAG=vX.Y.Z",
            file=sys.stderr,
        )
        return EXIT_NEEDS_TAG
    print(release)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("plan", help="resolve the target release, confirm, and pin the kit to it")
    p.add_argument("--kit-file", required=True, help="trust/.env.<CODE>.<env>")
    p.add_argument("--tag", default=None, help="release to move to (default: the build the hub runs)")
    p.add_argument("--fl-tag", default=None, help="pin the FL client apart from the rest (default: same as --tag)")
    p.add_argument("--hub-url", default=None, help="override the kit's CENTRAL_HUB_API_URL")
    p.add_argument("--force", action="store_true", help="allow a release downgrade")
    p.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    p.add_argument("--dry-run", action="store_true", help="resolve and report only; never write the kit")
    p.add_argument(
        "--allow-checkout-drift",
        action="store_true",
        help="proceed when this checkout is not at the target release tag (testing a branch)",
    )
    p.add_argument(
        "--auto-upgrade",
        action="store_true",
        help="check trust-upgrade-agent too (Helm AUTO_UPGRADE=1)",
    )
    r = sub.add_parser("resolve", help="print the release the hub runs, for a checkout to move to before plan")
    r.add_argument("--kit-file", required=True, help="trust/.env.<CODE>.<env>")
    r.add_argument("--hub-url", default=None, help="override the kit's CENTRAL_HUB_API_URL")
    args = parser.parse_args()
    sys.exit(resolve(args) if args.command == "resolve" else plan(args))


if __name__ == "__main__":
    main()
