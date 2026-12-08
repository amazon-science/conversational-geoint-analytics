"""Tests for SPDX license classification and dist-info enrichment."""

import pytest
from fangorn_sbom.licenses import (
    license_choice,
    normalize_project_name,
    read_installed_licenses,
)


class TestLicenseChoice:
    @pytest.mark.parametrize(
        ("raw", "expected_id"),
        [
            ("MIT", "MIT"),
            ("MIT License", "MIT"),
            ("The MIT License", "MIT"),
            ("Apache Software License", "Apache-2.0"),
            ("Apache License, Version 2.0", "Apache-2.0"),
            ("BSD License", "BSD-3-Clause"),
            ("Python Software Foundation License", "PSF-2.0"),
        ],
    )
    def test_synonyms_normalize_to_spdx_id(self, raw, expected_id):
        """Free-text spellings collapse to one canonical id per license."""
        choice = license_choice(raw)
        assert choice.license.id == expected_id
        assert choice.license.name is None

    @pytest.mark.parametrize(
        "raw",
        ["Apache-2.0 OR MIT", "GPL-3.0-only WITH Classpath-exception-2.0"],
    )
    def test_compound_becomes_expression(self, raw):
        """Compound SPDX syntax must be carried as an expression, not an id."""
        choice = license_choice(raw)
        assert choice.expression == raw
        assert choice.license is None

    @pytest.mark.parametrize(
        ("raw", "expected_id"),
        [
            ("ISC License (ISCL)", "ISC"),
            ("MIT License (MIT)", "MIT"),
            ("GNU General Public License v3 (GPLv3)", "GPL-3.0"),
            ("The Unlicense (Unlicense)", "Unlicense"),
        ],
    )
    def test_parenthesized_alias_beats_the_compound_heuristic(self, raw, expected_id):
        """Regression guard: these aliases were unreachable.

        Nine alias entries contain a parenthesis. Testing for compound tokens
        first classified them as SPDX *expressions* — which they are not, and
        which the JSON schema cannot reject because an expression is just a
        string. An exact alias match must win.
        """
        choice = license_choice(raw)
        assert choice.license.id == expected_id
        assert choice.expression is None

    def test_unrecognized_value_becomes_name_not_id(self):
        """An unrecognized value must never be emitted as an SPDX id.

        Regression guard: the shell implementation this replaced emitted
        `{"license": {"id": "SEE LICENSE IN LICENSE"}}`, which fails strict
        CycloneDX validation because the id is not on the SPDX list.
        """
        choice = license_choice("SEE LICENSE IN LICENSE")
        assert choice.license.name == "SEE LICENSE IN LICENSE"
        assert choice.license.id is None

    def test_whitespace_and_trailing_period_are_stripped(self):
        choice = license_choice("  MIT  License. ")
        assert choice.license.id == "MIT"

    @pytest.mark.parametrize("raw", ["", "   "])
    def test_empty_returns_none(self, raw):
        assert license_choice(raw) is None


class TestNormalizeProjectName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Foo-Bar", "foo_bar"),
            ("foo.bar", "foo_bar"),
            ("ruamel.yaml", "ruamel_yaml"),
        ],
    )
    def test_normalizes_separators_and_case(self, raw, expected):
        assert normalize_project_name(raw) == expected


class TestReadInstalledLicenses:
    def _write_dist(self, site_packages, name, body):
        dist = site_packages / f"{name}-1.0.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text(body)

    @pytest.fixture
    def site_packages(self, tmp_path):
        path = tmp_path / "lib" / "python3.13" / "site-packages"
        path.mkdir(parents=True)
        return path

    def test_prefers_pep639_expression(self, tmp_path, site_packages):
        self._write_dist(
            site_packages,
            "alpha",
            "Name: alpha\nLicense-Expression: Apache-2.0\nLicense: whatever\n",
        )
        assert read_installed_licenses(tmp_path) == {"alpha": "Apache-2.0"}

    def test_falls_back_to_legacy_license_field(self, tmp_path, site_packages):
        self._write_dist(site_packages, "beta", "Name: beta\nLicense: MIT\n")
        assert read_installed_licenses(tmp_path) == {"beta": "MIT"}

    def test_ignores_license_field_holding_full_text(self, tmp_path, site_packages):
        """Some packages dump the entire license body into `License:`."""
        self._write_dist(
            site_packages,
            "gamma",
            "Name: gamma\nLicense: " + "x" * 200 + "\n",
        )
        assert read_installed_licenses(tmp_path) == {}

    def test_falls_back_to_osi_classifier(self, tmp_path, site_packages):
        self._write_dist(
            site_packages,
            "delta",
            "Name: delta\nClassifier: License :: OSI Approved :: ISC License (ISCL)\n",
        )
        assert read_installed_licenses(tmp_path) == {"delta": "ISC License (ISCL)"}

    def test_missing_venv_returns_empty(self, tmp_path):
        """Callers warn rather than fail — BOMs stay valid, just license-less."""
        assert read_installed_licenses(tmp_path / "nope") == {}
