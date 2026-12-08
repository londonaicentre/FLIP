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
"""The ``docker_build_*.yml`` image workflows build and push ``:v<X.Y.Z>`` at a release tag (FLIP#1204).

A release is one tag across the whole stack, so every image is rebuilt at the release commit,
changed or not. Read as text, so a workflow that drops the trigger fails here rather than at the
next release. ``docker_build_flip_ui.yml`` publishes nothing and is not on the roster.

Usage:
    python3 .github/tests/workflows/test_docker_build.py
"""

from __future__ import annotations

import posixpath
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from image_workflows import (  # noqa: E402
    DOCKER_BUILD_WORKFLOWS,
    GITHUB_DIR,
    WORKFLOWS,
    ReleaseTagContract,
    code_text,
    covered,
    jobs,
    push_block,
    push_paths,
    step_block,
)
from pr_paths_changed import glob_to_regex  # noqa: E402


class DockerBuildReleaseTags(ReleaseTagContract, unittest.TestCase):
    workflows = DOCKER_BUILD_WORKFLOWS

    def test_roster_is_not_empty(self) -> None:
        assert len(self.workflows) >= 10, [p.name for p in self.workflows]

    def test_a_gated_build_runs_once_per_commit(self) -> None:
        """The test suite also runs for the develop→main PR, with head branch develop: without the event
        clause that run builds the commit again and replaces its immutable sha tag (FLIP#2020)."""
        gated = [p for p in self.workflows if "\n  workflow_run:\n" in code_text(p)]
        assert len(gated) >= 5, [p.name for p in gated]
        for path in gated:
            with self.subTest(workflow=path.name):
                conditions = re.findall(r"^    if: >-\n((?:      .*\n)+)", code_text(path), re.MULTILINE)
                assert conditions, path.name
                for condition in conditions:
                    assert "github.event.workflow_run.event == 'push'" in condition, condition

    def test_a_release_tag_run_publishes_only_the_release_tag(self) -> None:
        """The sha tags belong to the branch build of the same commit: a tag run pushing them too would
        swap the image under a sha-pinned hub, with another FLIP_RELEASE baked in."""
        release_branch = re.compile(
            r'if \[\[ "\$GH_REF" == refs/tags/v\* \]\]; then\n(?P<body>(?:[^\n]*\n)*?)\s*else\n'
        )
        for wf in self.workflows:
            text = code_text(wf)
            with self.subTest(workflow=wf.name):
                branch = release_branch.search(text)
                assert branch, f"{wf.name}: no refs/tags/v* branch in the tag step"
                assigns = [line.strip() for line in branch["body"].splitlines() if line.strip().startswith("TAGS=")]
                assert len(assigns) == 1, f"{wf.name}: {assigns}"
                assert not assigns[0].startswith('TAGS="${TAGS}'), (
                    f"{wf.name}: the release branch appends to {assigns[0]}"
                )
                assert assigns[0].endswith(':${GH_REF_NAME}"'), f"{wf.name}: {assigns[0]}"


# The four service images whose /health reports FLIP_RELEASE; the rest publish at the tag without it.
API_WORKFLOWS = {
    "docker_build_flip_api.yml": "flip-api/Dockerfile",
    "docker_build_trust_trust_api.yml": "trust/trust-api/Dockerfile",
    "docker_build_trust_imaging_api.yml": "trust/imaging-api/Dockerfile",
    "docker_build_trust_data_access_api.yml": "trust/data-access-api/Dockerfile",
}


class FlipReleaseBuildArg(unittest.TestCase):
    """If a service image loses FLIP_RELEASE, its /health falls back to the pyproject number and the
    Connection Status drift pill stops flagging it — nothing else would notice."""

    def test_the_api_workflows_pass_the_computed_release_to_the_build(self) -> None:
        for name in API_WORKFLOWS:
            text = code_text(WORKFLOWS / name)
            with self.subTest(workflow=name):
                assert "FLIP_RELEASE: ${{ steps.tags.outputs.release }}" in text, name
                assert '--build-arg FLIP_RELEASE="$FLIP_RELEASE"' in text, name
                assert 'echo "release=${RELEASE}" >> $GITHUB_OUTPUT' in text, name

    def test_the_api_dockerfiles_bake_it(self) -> None:
        for dockerfile in API_WORKFLOWS.values():
            text = (GITHUB_DIR.parent / dockerfile).read_text()
            with self.subTest(dockerfile=dockerfile):
                assert 'ARG FLIP_RELEASE=""' in text, dockerfile
                assert "ENV FLIP_RELEASE=${FLIP_RELEASE}" in text, dockerfile


# The composes development pulls with the API images each one names.
DEV_COMPOSES = {
    "deploy/compose/compose.development.yml": ("flip-api",),
    "trust/deploy/compose/compose_trust.development.yml": ("imaging-api", "data-access-api", "trust-api"),
}
# Everything that deploys an API image: the prod composes, the chart, the hub's ECS task, the Snowflake specs.
DEPLOYED = (
    "deploy/compose/compose.prod.yml",
    "trust/deploy/compose/compose_trust.prod.yml",
    "trust/deploy/helm/values.yaml",
    "deploy/aws/ecs_tasks.tf",
    "trust/deploy/snowflake/spec_templates.py",
)
# The production job's own steps; every other step of it prepares the build, so the development job has it too.
PRODUCTION_ONLY_STEPS = {"Release tag guard", "Determine tags", "Build Docker image", "Push Docker image"}


def job_if(job: str) -> str:
    """A job's folded ``if: >-`` condition."""
    condition = re.search(r"^    if: >-\n((?:      .*\n)+)", job, re.M)
    assert condition, job[:200]
    return condition[1]


def steps_named(job: str) -> set[str]:
    return set(re.findall(r"^      - name: (.+)$", job, re.M))


class DevelopmentImages(unittest.TestCase):
    """Each API image is published twice (FLIP#2276): `<image>`, the Dockerfile's production target, which
    every deployment runs and which holds no dev-group package, and `<image>-dev`, the development target,
    which the dev composes pull because `make test` and `make debug` run inside it."""

    def test_the_production_job_builds_the_production_image_alone(self) -> None:
        """A failed job is rerun whole ("Re-run failed jobs"), so a development step that failed in this job
        would build the production image again and push it under the same sha tag, which deploys pin."""
        for name in API_WORKFLOWS:
            production = jobs(code_text(WORKFLOWS / name))["build-and-push"]
            image = re.search(r"^      IMAGE_NAME: (\S+)$", production, re.M)
            assert image, name
            steps = production.split("    steps:\n", 1)[1]
            with self.subTest(workflow=name):
                assert f"      DEV_IMAGE_NAME: {image[1]}-dev\n" in production, name
                assert 'echo "dev_tags=${DEV_TAGS}" >> $GITHUB_OUTPUT' in steps, name
                build = step_block(production, "Build Docker image")
                assert "DOCKER_TAGS: ${{ steps.tags.outputs.tags }}" in build, name
                assert "docker build --target production " in build, name
                push = step_block(production, "Push Docker image")
                assert "DOCKER_TAGS: ${{ steps.tags.outputs.tags }}" in push, name
                assert steps.count("docker build ") == 1, name
                assert "--target development" not in steps, name
                assert "outputs.dev_tags" not in steps, name

    def test_the_development_image_is_built_in_a_job_that_needs_the_production_job(self) -> None:
        """A failure in that job is rerun alone, on the tags the production job computed, and on a release tag
        it leaves the run green: release.yml and staging_candidate.yml wait for the run's conclusion."""
        for name in API_WORKFLOWS:
            all_jobs = jobs(code_text(WORKFLOWS / name))
            with self.subTest(workflow=name):
                assert sorted(all_jobs) == ["build-and-push", "build-and-push-dev"], sorted(all_jobs)
                production, development = all_jobs["build-and-push"], all_jobs["build-and-push-dev"]
                assert re.search(r"^    needs: build-and-push$", development, re.M), name
                # It checks out the same code, so it carries the same guards (FLIP#882, FLIP#2020).
                assert job_if(development) == job_if(production), name
                assert "\n    continue-on-error: ${{ startsWith(github.ref, 'refs/tags/v') }}\n" in development, name
                for output in ("tags", "dev_tags", "release"):
                    assert f"\n      {output}: ${{{{ steps.tags.outputs.{output} }}}}\n" in production, output
                build = step_block(development, "Build and push the development image")
                assert "DOCKER_TAGS: ${{ needs.build-and-push.outputs.dev_tags }}" in build, name
                assert "FLIP_RELEASE: ${{ needs.build-and-push.outputs.release }}" in build, name
                assert "docker build --target development " in build, name
                assert steps_named(development) == steps_named(production) - PRODUCTION_ONLY_STEPS | {
                    "Build and push the development image",
                    "Verify the development image is anonymously pullable",
                }, name

    def test_the_development_build_reuses_the_production_build(self) -> None:
        """The same context and build args, and the production image's inline cache for the shared stage."""
        for name in API_WORKFLOWS:
            all_jobs = jobs(code_text(WORKFLOWS / name))
            production, development = all_jobs["build-and-push"], all_jobs["build-and-push-dev"]
            production_build = step_block(production, "Build Docker image")
            build = step_block(development, "Build and push the development image")
            with self.subTest(workflow=name):
                for setting in (r"working-directory: \S+", r"^      BUILD_ARGS: .*\n(?:        .*\n)*"):
                    assert re.findall(setting, development, re.M) == re.findall(setting, production, re.M), setting
                assert re.findall(r"--build-context \S+", build) == re.findall(r"--build-context \S+", production_build)
                assert "--build-arg BUILDKIT_INLINE_CACHE=1 " in production_build, name
                assert "PRODUCTION_TAGS: ${{ needs.build-and-push.outputs.tags }}" in build, name
                assert '--cache-from "${PRODUCTION_TAGS%%,*}" ' in build, name

    def test_the_development_job_checks_the_package_is_public(self) -> None:
        """GHCR creates a package private and development pulls it; the check carries no credentials."""
        for name in API_WORKFLOWS:
            development = jobs(code_text(WORKFLOWS / name))["build-and-push-dev"]
            probe = step_block(development, "Verify the development image is anonymously pullable")
            with self.subTest(workflow=name):
                assert "DOCKER_TAGS: ${{ needs.build-and-push.outputs.dev_tags }}" in probe, name
                assert '[[ "$code" != 200 ]]' in probe, name
                for credential in ("secrets.", "GH_TOKEN", "docker "):
                    assert credential not in probe, credential

    def test_only_the_development_stage_adds_the_dev_group(self) -> None:
        for dockerfile in API_WORKFLOWS.values():
            text = code_text(GITHUB_DIR.parent / dockerfile)
            with self.subTest(dockerfile=dockerfile):
                stages = re.findall(r"^FROM \S+ AS (\w+)$", text, re.M)
                # Production last, so a build without --target still produces it.
                assert stages == ["base", "development", "production"], stages
                base, development, production = re.split(r"^FROM \S+ AS \w+$", text, flags=re.M)[1:]
                assert "RUN uv sync --locked --no-dev\n" in base, dockerfile
                assert "RUN uv sync --locked\n" in development, dockerfile
                assert "uv sync" not in production, dockerfile
                # Otherwise `uv run` at start would sync the dev group into the production image.
                assert re.search(r"^ENV .*\bUV_NO_SYNC=1\b", base, re.M), dockerfile

    def test_development_pulls_the_dev_images_and_nothing_deployed_does(self) -> None:
        repo = GITHUB_DIR.parent
        for path, images in DEV_COMPOSES.items():
            text = code_text(repo / path)
            for image in images:
                with self.subTest(compose=path, image=image):
                    assert re.search(rf"^    image: \S*[/}}]{image}-dev:\$\{{DOCKER_TAG\}}$", text, re.M), image
        for path in DEPLOYED:
            text = code_text(repo / path)
            with self.subTest(deployed=path):
                assert not re.search(r"\b(flip|trust|imaging|data-access)-api-dev\b", text), path


class XnatBuildTriggers(unittest.TestCase):
    """The XNAT images publish only after "Trust - XNAT CI" passes (FLIP#880), so its push filter is
    their path filter: an input it misses would never be rebuilt."""

    workflows = [p for p in DOCKER_BUILD_WORKFLOWS if p.name.startswith("docker_build_xnat_")]
    suite = WORKFLOWS / "test_trust_xnat.yml"

    def test_builds_are_gated_on_the_xnat_suite(self) -> None:
        name = re.search(r"^name: (.+)$", code_text(self.suite), re.M)
        assert name, self.suite.name
        assert len(self.workflows) >= 5, [wf.name for wf in self.workflows]
        for wf in self.workflows:
            text = code_text(wf)
            with self.subTest(workflow=wf.name):
                assert f'workflows: ["{name[1]}"]' in text, wf.name
                assert "github.event.workflow_run.conclusion == 'success'" in text, wf.name
                assert "branches:" not in push_block(text), f"{wf.name}: a branch push still publishes ungated"

    def test_every_image_input_triggers_the_suite(self) -> None:
        """Inputs are read off each build: its own file, its context, and every ``../`` path it reaches."""
        patterns = [glob_to_regex(p) for p in push_paths(code_text(self.suite))]
        for wf in self.workflows:
            text = code_text(wf)
            context = re.search(r"working-directory: \./(\S+)", text)
            assert context, wf.name
            inputs = {f".github/workflows/{wf.name}", f"{context[1]}/Dockerfile"}
            inputs |= {posixpath.normpath(f"{context[1]}/{ref}") for ref in re.findall(r"\.\./[\w./-]+", text)}
            for changed_path in sorted(inputs):
                with self.subTest(workflow=wf.name, changed_path=changed_path):
                    assert (GITHUB_DIR.parent / changed_path).is_file(), changed_path
                    assert any(p.match(changed_path) for p in patterns), changed_path

    def test_every_build_context_is_covered_whole(self) -> None:
        """Naming only each Dockerfile would keep the test above green while the rest of the context went unbuilt."""
        paths = push_paths(code_text(self.suite))
        for wf in self.workflows:
            context = re.search(r"working-directory: \./(\S+)", code_text(wf))
            assert context, wf.name
            with self.subTest(workflow=wf.name):
                assert covered(context[1], [p for p in paths if p.endswith("/**")]), context[1]

    def test_published_base_images_match_the_local_build(self) -> None:
        """CI builds from the workflow's build args, a local build and the upgrade verbs read .env.

        The xnat-db major upgrade (FLIP#1812) decides from .env whether to dump the old cluster, so
        a workflow publishing another PostgreSQL major would skip the dump the image then needs.
        """
        env = (GITHUB_DIR.parent / "trust/xnat/.env").read_text()
        for image, arg in (("db", "PG_VERSION"), ("nginx", "NGINX_VERSION")):
            local = re.search(rf"^{arg}=(\S+)$", env, re.M)
            published = re.search(rf"--build-arg {arg}=(\S+)", code_text(WORKFLOWS / f"docker_build_xnat_{image}.yml"))
            with self.subTest(image=image):
                assert local, arg
                assert published, image
                assert local[1] == published[1], (local[1], published[1])

    def test_nginx_images_share_one_release(self) -> None:
        """A security bump of xnat-nginx alone once left the Flower fleet proxy on an older nginx."""
        env = (GITHUB_DIR.parent / "trust/xnat/.env").read_text()
        proxy = (GITHUB_DIR.parent / "fl-services/flower/fleet-proxy/Dockerfile").read_text()
        xnat = re.search(r"^NGINX_VERSION=([\d.]+)-", env, re.M)
        fleet = re.search(r"^ARG NGINX_VERSION=([\d.]+)-", proxy, re.M)
        assert xnat
        assert fleet
        assert xnat[1] == fleet[1], (xnat[1], fleet[1])

    def test_tags_name_the_tested_commit(self) -> None:
        """Under workflow_run, github.sha is the default branch's head, not the commit built."""
        for wf in self.workflows:
            tags = step_block(code_text(wf), "Determine tags")
            with self.subTest(workflow=wf.name):
                assert 'SHA="$GH_WR_SHA"' in tags, wf.name
                assert 'REF_NAME="$GH_WR_BRANCH"' in tags, wf.name
                assert "${{ github.sha }}" not in tags.split("run: |", 1)[1], wf.name

    def test_tool_version_tags_move_only_with_their_own_source(self) -> None:
        """Every green suite run publishes these images; the tag the sites pin must not follow each one.

        A dispatch still republishes it (a base-image rebuild changes no source), and a failed registry
        lookup must fail the step: read as an absent tag, it would republish the pinned tag.
        """
        for image in ("dcm2niix", "export_mask", "nifti_to_seg"):
            push = step_block(code_text(WORKFLOWS / f"docker_build_xnat_{image}.yml"), "Push Docker image")
            with self.subTest(image=image):
                assert "context-$(git rev-parse HEAD:./)" in push, image
                assert '"$PUBLISHED" == "$CURRENT"' in push, image
                assert 'CURRENT="$(digest "$VERSION_TAG")"' in push, image
                assert '[[ "$GH_EVENT_NAME" != "workflow_dispatch" ]]' in push, image
                assert "GH_EVENT_NAME: ${{ github.event_name }}" in push, image
                assert "2>/dev/null" not in push, image
                assert "return 1" in push, image

    def test_xnat_web_pulls_its_moving_base(self) -> None:
        """The Tomcat base tag moves: without --pull a runner holding an old copy would build on it."""
        build = step_block(code_text(WORKFLOWS / "docker_build_xnat_web.yml"), "Build Docker image")
        assert "docker build --pull " in build, build


if __name__ == "__main__":
    unittest.main()
