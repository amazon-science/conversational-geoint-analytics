"""Tests for Dockerfile and operator-manifest parsing."""

import pytest
from fangorn_sbom.containers import collect, expand, read_operator_versions


class TestExpand:
    def test_resolves_plain_variable(self):
        assert expand("${FOO}", {"FOO": "1.2.3"}) == "1.2.3"

    def test_uses_default_when_unset(self):
        assert expand("${FOO:-9.9}", {}) == "9.9"

    def test_prefers_value_over_default(self):
        assert expand("${FOO:-9.9}", {"FOO": "1.0"}) == "1.0"

    def test_nested_default_does_not_leak_a_brace(self):
        """Regression guard for the `[^{}]*` character class.

        With `[^}]*` the outer match consumed only one of the two closing braces
        and left a stray `}` in the version string.
        """
        assert expand("${A:-${B}}", {"B": "2.0"}) == "2.0"

    def test_nested_default_with_outer_set(self):
        assert expand("${A:-${B}}", {"A": "1.0", "B": "2.0"}) == "1.0"

    def test_follows_indirection(self):
        assert expand("${A}", {"A": "${B}", "B": "3.0"}) == "3.0"

    def test_unresolvable_is_left_verbatim(self):
        """Callers detect a leading `$` and skip, rather than record a var name."""
        assert expand("${NOPE}", {}) == "${NOPE}"

    def test_recursion_is_bounded(self):
        """A self-referential env must terminate rather than blow the stack."""
        assert expand("${A}", {"A": "${A}"}) == "${A}"


class TestReadOperatorVersions:
    def test_parses_and_skips_comments_and_blanks(self, tmp_path):
        env = tmp_path / "packages/infrastructure"
        env.mkdir(parents=True)
        (env / "operator-versions.env").write_text(
            "# comment\n\nFOO=1.0\n  BAR = 2.0 \nmalformed\n"
        )
        assert read_operator_versions(tmp_path) == {"FOO": "1.0", "BAR": "2.0"}

    def test_missing_file_returns_empty(self, tmp_path):
        assert read_operator_versions(tmp_path) == {}


@pytest.fixture
def repo(tmp_path):
    """A minimal repo with one Dockerfile and both operator manifests."""
    docker = tmp_path / "packages/infrastructure/docker/python"
    docker.mkdir(parents=True)
    (docker / "Dockerfile").write_text(
        "ARG SPARK_VERSION=4.1.3\n"
        "ARG UV_VERSION=0.12.3\n"
        "FROM apache/spark:${SPARK_VERSION}-scala\n"
        "FROM public.ecr.aws/docker/library/python:3.13 AS base\n"
        "FROM base AS final\n"
        "FROM ${BASE_IMAGE}\n"
        "FROM ghcr.io/other/img:${UNRESOLVED_VERSION}\n"
    )
    infra = tmp_path / "packages/infrastructure"
    (infra / "operator-versions.env").write_text(
        "KSERVE_VERSION=v0.18.1\nGATEWAY_API_VERSION=v1.2.0\n"
    )
    (infra / "operator-images.manifest").write_text(
        "# name|source|tag|ecr_repo\n"
        "kserve|docker.io/kserve/controller|${KSERVE_VERSION}|kserve\n"
    )
    (infra / "operator-charts.manifest").write_text(
        "kserve-resources|oci|oci://ghcr.io/kserve/charts|${KSERVE_VERSION}\n"
    )
    return tmp_path


class TestCollect:
    def test_resolves_local_arg_into_image_tag(self, repo):
        """`FROM apache/spark:${SPARK_VERSION}` must record a real version."""
        found = {(c.name, c.version) for c in collect(repo)}
        assert ("apache/spark", "4.1.3-scala") in found

    def test_records_fully_qualified_base_image(self, repo):
        found = {(c.name, c.version) for c in collect(repo)}
        assert ("public.ecr.aws/docker/library/python", "3.13") in found

    def test_skips_stage_and_unresolvable_references(self, repo):
        names = {c.name for c in collect(repo)}
        assert "base" not in names
        assert "ghcr.io/other/img" not in names
        assert not any(name.startswith("$") for name in names)

    def test_records_pinned_version_args_as_libraries(self, repo):
        libraries = {(c.name, c.version) for c in collect(repo) if c.type == "library"}
        assert ("spark", "4.1.3") in libraries
        assert ("uv", "0.12.3") in libraries

    def test_expands_manifest_tags_from_env(self, repo):
        found = {(c.name, c.version) for c in collect(repo)}
        assert ("docker.io/kserve/controller", "v0.18.1") in found
        assert ("kserve-resources", "0.18.1") in found

    def test_gateway_api_extra_resolves_from_env(self, repo):
        found = {(c.name, c.version) for c in collect(repo)}
        assert ("gateway-api", "1.2.0") in found

    def test_output_is_sorted_and_deduplicated(self, repo):
        components = collect(repo)
        keys = [(c.type, c.name, c.version) for c in components]
        assert keys == sorted(keys)
        assert len(keys) == len(set(keys))

    def test_every_component_carries_a_source_property(self, repo):
        for component in collect(repo):
            names = {p.name for p in component.properties or []}
            assert "fangorn:source" in names

    def test_missing_dockerfiles_and_manifests_are_skipped(self, tmp_path):
        """An empty tree must not raise.

        Only the hardcoded extra survives: `gateway-api` needs
        `${GATEWAY_API_VERSION}` from the env, which is absent here.
        """
        assert [(c.name, c.version) for c in collect(tmp_path)] == [
            ("argo-workflows", "1.0.x")
        ]
