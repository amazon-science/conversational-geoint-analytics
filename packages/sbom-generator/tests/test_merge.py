"""Tests for the merged top-level BOM."""

import json

import pytest
from fangorn_sbom import merge
from fangorn_sbom.models import Bom


def write_sub_bom(out_dir, filename, components):
    """Write a minimal sub-BOM containing the given components."""
    (out_dir / filename).write_text(
        json.dumps({
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "version": 1,
            "components": components,
        })
    )


def library(name, version, purl=None, bom_ref=None):
    """Build a raw component dict as a sub-BOM would carry it."""
    component = {"type": "library", "name": name, "version": version}
    if purl:
        component["purl"] = purl
    if bom_ref:
        component["bom-ref"] = bom_ref
    return component


@pytest.fixture
def out_dir(tmp_path):
    return tmp_path


class TestBuildBom:
    def test_absent_parts_are_skipped(self, out_dir):
        write_sub_bom(out_dir, "containers.cdx.json", [library("img", "1.0")])
        bom, total = merge.build_bom(out_dir, "1.0.0", "abc123", "2026-01-01T00:00:00Z")
        refs = {c.name for c in bom.components if c.type == "application"}
        assert refs == {"fangorn-containers"}
        assert total == 1

    def test_shared_component_is_emitted_once(self, out_dir):
        """The UI and CDK closures legitimately share npm packages."""
        shared = library("react", "19.0.0", purl="pkg:npm/react@19.0.0")
        write_sub_bom(out_dir, "ui-runtime.cdx.json", [shared])
        write_sub_bom(out_dir, "cdk.cdx.json", [shared])

        bom, total = merge.build_bom(out_dir, "1.0.0", "abc123", "2026-01-01T00:00:00Z")

        libraries = [c for c in bom.components if c.type == "library"]
        assert len(libraries) == 1
        # Both artifacts still depend on the survivor.
        assert total == 2
        for dependency in bom.dependencies:
            if dependency.ref in ("fangorn-ui-runtime", "fangorn-cdk"):
                assert dependency.depends_on == ["pkg:npm/react@19.0.0"]

    def test_positional_bom_refs_are_replaced_by_purls(self, out_dir):
        """cyclonedx-py emits refs like `requirements-L1`, which cannot resolve."""
        write_sub_bom(
            out_dir,
            "python-runtime.cdx.json",
            [
                library(
                    "boto3",
                    "1.40.61",
                    purl="pkg:pypi/boto3@1.40.61",
                    bom_ref="requirements-L1",
                )
            ],
        )
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc123", "2026-01-01T00:00:00Z")
        library_refs = [c.bom_ref for c in bom.components if c.type == "library"]
        assert library_refs == ["pkg:pypi/boto3@1.40.61"]

    def test_component_without_purl_falls_back_to_name_version(self, out_dir):
        write_sub_bom(out_dir, "containers.cdx.json", [library("argo", "1.0.x")])
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc123", "2026-01-01T00:00:00Z")
        refs = [c.bom_ref for c in bom.components if c.type == "library"]
        assert refs == ["argo@1.0.x"]

    def test_root_dependency_lists_every_artifact(self, out_dir):
        write_sub_bom(out_dir, "ui-runtime.cdx.json", [library("react", "19.0.0")])
        write_sub_bom(out_dir, "containers.cdx.json", [library("img", "1.0")])
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc123", "2026-01-01T00:00:00Z")
        root = bom.dependencies[0]
        assert root.ref == merge.ROOT_NAME
        assert root.depends_on == sorted(["fangorn-ui-runtime", "fangorn-containers"])

    def test_metadata_records_commit_and_distinct_count(self, out_dir):
        write_sub_bom(
            out_dir,
            "ui-runtime.cdx.json",
            [library("react", "19.0.0", purl="pkg:npm/react@19.0.0")],
        )
        bom, _ = merge.build_bom(out_dir, "1.2.3", "deadbeef", "2026-01-01T00:00:00Z")
        properties = {p.name: p.value for p in bom.metadata.properties}
        assert properties["fangorn:commit"] == "deadbeef"
        assert properties["fangorn:total-components"] == "1"
        assert bom.metadata.timestamp == "2026-01-01T00:00:00Z"
        assert bom.metadata.component.version == "1.2.3"

    def test_artifact_summary_carries_its_source_file_and_count(self, out_dir):
        write_sub_bom(
            out_dir,
            "containers.cdx.json",
            [library("a", "1"), library("b", "2")],
        )
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc", "2026-01-01T00:00:00Z")
        summary = next(c for c in bom.components if c.name == "fangorn-containers")
        properties = {p.name: p.value for p in summary.properties}
        assert properties["fangorn:sbom-file"] == "containers.cdx.json"
        assert properties["fangorn:component-count"] == "2"


class TestSerialization:
    def test_json_omits_nulls_and_uses_aliases(self, out_dir):
        write_sub_bom(out_dir, "containers.cdx.json", [library("img", "1.0")])
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc", "2026-01-01T00:00:00Z")
        payload = json.loads(bom.to_json())

        assert payload["bomFormat"] == "CycloneDX"
        assert payload["specVersion"] == "1.6"
        assert "bom-ref" in payload["components"][0]
        # CycloneDX rejects explicit nulls in most positions.
        assert "licenses" not in payload["components"][0]
        assert "dependsOn" in payload["dependencies"][0]

    def test_round_trips_through_the_model(self, out_dir):
        write_sub_bom(out_dir, "containers.cdx.json", [library("img", "1.0")])
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc", "2026-01-01T00:00:00Z")
        assert Bom.model_validate_json(bom.to_json()).to_json() == bom.to_json()

    def test_ends_with_a_trailing_newline(self, out_dir):
        write_sub_bom(out_dir, "containers.cdx.json", [library("img", "1.0")])
        bom, _ = merge.build_bom(out_dir, "1.0.0", "abc", "2026-01-01T00:00:00Z")
        assert bom.to_json().endswith("}\n")
