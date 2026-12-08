"""Tests for the CI gate's own logic.

`validate()` is what stands between a silently-broken collector and a
valid-but-empty BOM reaching a customer, so it gets the same scrutiny as the
collectors it guards.
"""

import json

import pytest
from fangorn_sbom.cli import MINIMUM_COMPONENTS, validate
from fangorn_sbom.models import Bom, Component, metadata


def write_bom(out_dir, filename, components):
    """Write a schema-valid BOM carrying the given components."""
    bom = Bom(
        metadata=metadata("fangorn-test", "1.0.0", "abc123", "2026-01-01T00:00:00Z"),
        components=components,
    )
    (out_dir / filename).write_text(bom.to_json())


def libraries(count, prefix="pkg"):
    """Build `count` distinct components."""
    return [
        Component(
            type="library",
            name=f"{prefix}-{i}",
            version="1.0.0",
            bom_ref=f"pkg:pypi/{prefix}-{i}@1.0.0",
            purl=f"pkg:pypi/{prefix}-{i}@1.0.0",
        )
        for i in range(count)
    ]


class TestFloors:
    def test_passes_when_every_floor_is_met(self, tmp_path):
        for filename, floor in MINIMUM_COMPONENTS.items():
            write_bom(tmp_path, filename, libraries(floor))
        assert validate(tmp_path) == []

    def test_fails_when_a_collector_returns_almost_nothing(self, tmp_path):
        """The regression this gate exists for: a gutted collector."""
        write_bom(tmp_path, "containers.cdx.json", libraries(2))
        failures = validate(tmp_path)
        assert len(failures) == 1
        assert "containers.cdx.json" in failures[0]
        assert "expected at least 20" in failures[0]

    def test_fails_when_a_collector_returns_nothing_at_all(self, tmp_path):
        write_bom(tmp_path, "ui-runtime.cdx.json", [])
        failures = validate(tmp_path)
        assert len(failures) == 1
        assert "0 components" in failures[0]

    def test_reports_every_breach_not_just_the_first(self, tmp_path):
        write_bom(tmp_path, "containers.cdx.json", libraries(1))
        write_bom(tmp_path, "cdk.cdx.json", libraries(1, "npm"))
        assert len(validate(tmp_path)) == 2

    def test_one_over_the_floor_passes(self, tmp_path):
        floor = MINIMUM_COMPONENTS["containers.cdx.json"]
        write_bom(tmp_path, "containers.cdx.json", libraries(floor + 1))
        assert validate(tmp_path) == []

    def test_files_without_a_floor_are_only_schema_checked(self, tmp_path):
        """`--with-dev` and `--images` emit BOMs with no configured floor."""
        write_bom(tmp_path, "python-all.cdx.json", libraries(1))
        assert "python-all.cdx.json" not in MINIMUM_COMPONENTS
        assert validate(tmp_path) == []


class TestSchema:
    def test_rejects_an_invalid_spdx_id(self, tmp_path):
        """Regression guard: the shell generator shipped exactly this.

        An id outside the SPDX list fails strict validation, and it is the defect
        that made the previous `ui-runtime.cdx.json` invalid.
        """
        floor = MINIMUM_COMPONENTS["ui-runtime.cdx.json"]
        write_bom(tmp_path, "ui-runtime.cdx.json", libraries(floor))

        path = tmp_path / "ui-runtime.cdx.json"
        payload = json.loads(path.read_text())
        payload["components"][0]["licenses"] = [
            {"license": {"id": "NOT A REAL SPDX ID"}}
        ]
        path.write_text(json.dumps(payload, indent=2) + "\n")

        failures = validate(tmp_path)
        assert len(failures) == 1
        assert "schema invalid" in failures[0]

    def test_rejects_a_structurally_broken_bom(self, tmp_path):
        path = tmp_path / "containers.cdx.json"
        path.write_text(json.dumps({"bomFormat": "CycloneDX"}) + "\n")
        failures = validate(tmp_path)
        assert len(failures) == 1
        assert "schema invalid" in failures[0]

    def test_schema_failure_short_circuits_the_floor_check(self, tmp_path):
        """One finding per file — a malformed BOM's count is meaningless."""
        path = tmp_path / "containers.cdx.json"
        path.write_text(json.dumps({"bomFormat": "CycloneDX"}) + "\n")
        failures = validate(tmp_path)
        assert len(failures) == 1
        assert "expected at least" not in failures[0]


class TestScope:
    def test_empty_directory_passes(self, tmp_path):
        """Nothing to validate is not a failure; the CLI reports what it wrote."""
        assert validate(tmp_path) == []

    def test_ignores_non_bom_files(self, tmp_path):
        (tmp_path / "notes.txt").write_text("not a bom")
        (tmp_path / "requirements.txt").write_text("boto3==1.0.0\n")
        assert validate(tmp_path) == []

    @pytest.mark.parametrize("filename", sorted(MINIMUM_COMPONENTS))
    def test_every_configured_floor_is_enforced(self, tmp_path, filename):
        """No floor is dead configuration."""
        write_bom(tmp_path, filename, libraries(0))
        failures = validate(tmp_path)
        assert len(failures) == 1
        assert filename in failures[0]
