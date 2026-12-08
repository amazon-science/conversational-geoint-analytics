"""Tests for the npm lockfile closure walk."""

import base64
import json

import pytest
from fangorn_sbom.npm_deps import LockfileGraph, purl


class TestPurl:
    def test_plain_package(self):
        assert purl("react", "19.0.0") == "pkg:npm/react@19.0.0"

    def test_scoped_package_encodes_the_scope(self):
        assert purl("@aws-cdk/core", "2.1.0") == "pkg:npm/%40aws-cdk/core@2.1.0"


@pytest.fixture
def graph():
    """A lockfile exercising hoisting, nesting, workspace links and optionals."""
    return LockfileGraph({
        "packages/ui/app": {
            "dependencies": {"react": "^19", "left-pad": "^1"},
            "devDependencies": {"jest": "^30"},
            "optionalDependencies": {"fsevents": "^2"},
        },
        "packages/ui/app/node_modules/left-pad": {
            "version": "1.9.9",
            "license": "WTFPL",
        },
        "node_modules/react": {
            "version": "19.0.0",
            "license": "MIT",
            "dependencies": {"loose-envify": "^1"},
            "integrity": "sha512-" + base64.b64encode(b"\x01\x02").decode(),
            "resolved": "https://registry.npmjs.org/react/-/react-19.0.0.tgz",
        },
        "node_modules/left-pad": {"version": "1.0.0"},
        "node_modules/loose-envify": {"version": "1.4.0", "license": "MIT"},
        "node_modules/jest": {"version": "30.0.0", "license": "MIT"},
        # Optional dep that is not installed in this tree.
        "node_modules/@ui/shared": {
            "link": True,
            "resolved": "packages/ui/core",
        },
        "packages/ui/core": {"dependencies": {"zod": "^3"}},
        "node_modules/zod": {"version": "3.0.0", "license": "MIT"},
    })


class TestResolve:
    def test_prefers_the_nested_copy_over_the_hoisted_one(self, graph):
        """npm resolution walks up from the importer, so nesting wins."""
        path, node = graph.resolve("packages/ui/app", "left-pad")
        assert path == "packages/ui/app/node_modules/left-pad"
        assert node["version"] == "1.9.9"

    def test_falls_back_to_the_hoisted_copy(self, graph):
        path, _ = graph.resolve("packages/ui/app", "react")
        assert path == "node_modules/react"

    def test_unresolvable_returns_none(self, graph):
        assert graph.resolve("packages/ui/app", "nope") == (None, None)


class TestClosure:
    def test_excludes_dev_dependencies_by_default(self, graph):
        paths = graph.closure(["packages/ui/app"], include_dev=False)
        assert "node_modules/jest" not in paths

    def test_includes_dev_dependencies_when_asked(self, graph):
        paths = graph.closure(["packages/ui/app"], include_dev=True)
        assert "node_modules/jest" in paths

    def test_follows_transitive_dependencies(self, graph):
        paths = graph.closure(["packages/ui/app"], include_dev=False)
        assert "node_modules/loose-envify" in paths

    def test_missing_optional_dependency_is_not_required(self, graph):
        """`fsevents` is declared optional and absent — this must not raise."""
        paths = graph.closure(["packages/ui/app"], include_dev=False)
        assert not any("fsevents" in path for path in paths)

    def test_workspace_link_is_skipped_but_its_deps_are_followed(self, graph):
        """A link is first-party source, not a third-party component."""
        paths = graph.closure(["packages/ui/core"], include_dev=False)
        assert "node_modules/zod" in paths
        assert "node_modules/@ui/shared" not in paths

    def test_unknown_root_yields_nothing(self, graph):
        assert graph.closure(["packages/does-not-exist"], include_dev=False) == set()


class TestComponents:
    def test_decodes_sha512_integrity_to_hex(self, graph):
        components = graph.components({"node_modules/react"})
        assert components[0].hashes[0].alg == "SHA-512"
        assert components[0].hashes[0].content == "0102"

    def test_records_the_distribution_url(self, graph):
        component = graph.components({"node_modules/react"})[0]
        assert component.external_references[0].type == "distribution"

    def test_omits_licenses_when_absent(self, graph):
        component = graph.components({"node_modules/left-pad"})[0]
        assert component.licenses is None

    def test_classifies_licenses_through_the_shared_classifier(self):
        """npm mixes ids, compound expressions and free text in one field."""
        graph = LockfileGraph({
            "node_modules/a": {"version": "1.0.0", "license": "MIT"},
            "node_modules/b": {"version": "1.0.0", "license": "(MIT OR Apache-2.0)"},
            "node_modules/c": {
                "version": "1.0.0",
                "license": "SEE LICENSE IN LICENSE",
            },
        })
        by_name = {
            c.name: c.licenses[0]
            for c in graph.components({
                "node_modules/a",
                "node_modules/b",
                "node_modules/c",
            })
        }
        assert by_name["a"].license.id == "MIT"
        assert by_name["b"].expression == "(MIT OR Apache-2.0)"
        # Not a valid SPDX id, so it must go out as a free-text name.
        assert by_name["c"].license.name == "SEE LICENSE IN LICENSE"
        assert by_name["c"].license.id is None

    def test_accepts_a_license_list(self, graph):
        """npm allows an array of license strings."""
        graph = LockfileGraph({
            "node_modules/multi": {
                "version": "1.0.0",
                "license": ["MIT", "Apache-2.0"],
            }
        })
        component = graph.components({"node_modules/multi"})[0]
        assert [c.license.id for c in component.licenses] == ["MIT", "Apache-2.0"]

    def test_skips_entries_without_a_version(self):
        graph = LockfileGraph({"node_modules/ghost": {"license": "MIT"}})
        assert graph.components({"node_modules/ghost"}) == []

    def test_deduplicates_the_same_purl_at_different_depths(self):
        """npm nests one artifact at several depths; CycloneDX needs it once."""
        graph = LockfileGraph({
            "node_modules/a": {"version": "1.0.0"},
            "node_modules/b/node_modules/a": {"version": "1.0.0"},
        })
        components = graph.components({
            "node_modules/a",
            "node_modules/b/node_modules/a",
        })
        assert len(components) == 1

    def test_output_is_deterministic(self, graph):
        paths = graph.closure(["packages/ui/app"], include_dev=True)
        first = [c.purl for c in graph.components(paths)]
        second = [c.purl for c in graph.components(paths)]
        assert first == second


class TestFromPath:
    def test_loads_the_packages_map(self, tmp_path):
        lock = tmp_path / "package-lock.json"
        lock.write_text(json.dumps({"packages": {"node_modules/x": {"version": "1"}}}))
        assert LockfileGraph.from_path(lock).resolve("", "x")[1]["version"] == "1"
