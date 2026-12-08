"""Tests for the pure helpers around the Python dependency closure."""

import json
import re
from pathlib import Path

import pytest
from fangorn_sbom.python_deps import (
    SERVICE_PACKAGES,
    _pinned_lines,
    count_components,
    count_pinned,
    enrich_licenses,
)


class TestPinnedLines:
    def test_keeps_only_pinned_requirements(self):
        raw = "boto3==1.40.61\nsomething\n-e .\n"
        assert _pinned_lines(raw) == ["boto3==1.40.61"]

    def test_strips_environment_markers(self):
        """Markers would otherwise split one package across several lines."""
        raw = 'tomli==2.0.1 ; python_version < "3.11"\n'
        assert _pinned_lines(raw) == ["tomli==2.0.1"]

    def test_deduplicates_across_concatenated_exports(self):
        """Six per-package exports overlap heavily; the union is what we want."""
        raw = "boto3==1.40.61\nboto3==1.40.61\npydantic==2.13.4\n"
        assert _pinned_lines(raw) == ["boto3==1.40.61", "pydantic==2.13.4"]

    def test_collapses_the_same_package_under_different_markers(self):
        raw = (
            'urllib3==2.5.0 ; python_version >= "3.10"\n'
            'urllib3==2.5.0 ; python_version < "3.10"\n'
        )
        assert _pinned_lines(raw) == ["urllib3==2.5.0"]

    def test_output_is_sorted_for_reproducibility(self):
        raw = "zope-event==6.2\nboto3==1.40.61\nmako==1.3.12\n"
        assert _pinned_lines(raw) == sorted(_pinned_lines(raw))

    @pytest.mark.parametrize("raw", ["", "\n\n", "# just a comment\n"])
    def test_empty_input_yields_nothing(self, raw):
        assert _pinned_lines(raw) == []

    def test_ignores_surrounding_whitespace(self):
        assert _pinned_lines("  boto3==1.40.61  \n") == ["boto3==1.40.61"]


@pytest.fixture
def bom_path(tmp_path):
    """A cyclonedx-py-shaped BOM: components present, licenses absent."""
    path = tmp_path / "python-runtime.cdx.json"
    path.write_text(
        json.dumps({
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "version": 1,
            "components": [
                {"type": "library", "name": "boto3", "version": "1.40.61"},
                {"type": "library", "name": "ruamel.yaml", "version": "0.18.6"},
                {
                    "type": "library",
                    "name": "already-known",
                    "version": "1.0",
                    "licenses": [{"license": {"id": "MIT"}}],
                },
            ],
        })
    )
    return path


class TestEnrichLicenses:
    def test_backfills_missing_licenses(self, bom_path):
        enriched, total = enrich_licenses(bom_path, {"boto3": "Apache-2.0"})
        assert (enriched, total) == (1, 3)
        components = json.loads(bom_path.read_text())["components"]
        assert components[0]["licenses"] == [{"license": {"id": "Apache-2.0"}}]

    def test_does_not_overwrite_an_existing_license(self, bom_path):
        enrich_licenses(bom_path, {"already_known": "Apache-2.0"})
        components = json.loads(bom_path.read_text())["components"]
        assert components[2]["licenses"] == [{"license": {"id": "MIT"}}]

    def test_matches_on_the_normalized_name(self, bom_path):
        """`ruamel.yaml` in the BOM must match `ruamel_yaml` in the venv map."""
        enriched, _ = enrich_licenses(bom_path, {"ruamel_yaml": "MIT"})
        assert enriched == 1

    def test_normalizes_free_text_to_an_spdx_id(self, bom_path):
        enrich_licenses(bom_path, {"boto3": "Apache Software License"})
        components = json.loads(bom_path.read_text())["components"]
        assert components[0]["licenses"] == [{"license": {"id": "Apache-2.0"}}]

    def test_unrecognized_license_is_carried_as_a_name(self, bom_path):
        enrich_licenses(bom_path, {"boto3": "Weird Corp EULA v3"})
        components = json.loads(bom_path.read_text())["components"]
        assert components[0]["licenses"] == [
            {"license": {"name": "Weird Corp EULA v3"}}
        ]

    def test_emits_no_nulls(self, bom_path):
        """CycloneDX rejects explicit nulls inside a license block."""
        enrich_licenses(bom_path, {"boto3": "MIT"})
        block = json.loads(bom_path.read_text())["components"][0]["licenses"][0]
        assert block == {"license": {"id": "MIT"}}

    def test_empty_map_is_a_no_op(self, bom_path):
        before = bom_path.read_text()
        enriched, total = enrich_licenses(bom_path, {})
        assert (enriched, total) == (0, 3)
        assert json.loads(bom_path.read_text()) == json.loads(before)

    def test_is_idempotent(self, bom_path):
        enrich_licenses(bom_path, {"boto3": "MIT"})
        first = bom_path.read_text()
        enriched, _ = enrich_licenses(bom_path, {"boto3": "MIT"})
        assert enriched == 0
        assert bom_path.read_text() == first

    def test_preserves_unrelated_bom_fields(self, bom_path):
        enrich_licenses(bom_path, {"boto3": "MIT"})
        bom = json.loads(bom_path.read_text())
        assert bom["specVersion"] == "1.6"
        assert len(bom["components"]) == 3


class TestCounts:
    def test_count_components(self, bom_path):
        assert count_components(bom_path) == 3

    def test_count_components_on_a_bom_without_components(self, tmp_path):
        path = tmp_path / "empty.cdx.json"
        path.write_text(json.dumps({"bomFormat": "CycloneDX"}))
        assert count_components(path) == 0

    def test_count_pinned_ignores_unpinned_and_comment_lines(self, tmp_path):
        path = tmp_path / "requirements.txt"
        path.write_text("# comment\nscikit-learn==1.7.0\nnumpy\n\npandas==2.3.3\n")
        assert count_pinned(path) == 2


class TestServicePackages:
    def test_they_are_the_packages_the_prod_image_installs(self):
        """The runtime BOM covers exactly what the prod image's builder stage
        syncs; a package added to or renamed in one but not the other leaves
        the BOM describing a different image."""
        dockerfile = (
            Path(__file__).resolve().parents[3]
            / "packages/infrastructure/docker/python/Dockerfile"
        ).read_text()
        builder = dockerfile.split("FROM base AS builder", 1)[1].split("\nFROM ", 1)[0]
        synced = re.findall(r"--package ([\w-]+)", builder)
        assert synced
        assert sorted(SERVICE_PACKAGES) == sorted(synced)
