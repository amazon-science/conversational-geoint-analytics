"""License normalization and enrichment.

Two problems are solved here:

1. `cyclonedx-py requirements` has only `name==version` to work from, so it emits
   no license data at all. License compliance is half of why the SBOM exists, so
   we backfill from installed `dist-info/METADATA`.
2. Python metadata spells the same license many ways ("MIT", "MIT License",
   "Apache Software License"). Left alone, a license review fragments across
   synonyms, so everything is normalized to SPDX ids where one is recognized.
"""

from __future__ import annotations

from email.parser import Parser
from pathlib import Path

from cyclonedx.spdx import is_supported_id

from .models import License, LicenseChoice

# Tokens that make a value a compound SPDX *expression* rather than a single id.
SPDX_COMPOUND = ("(", " OR ", " AND ", " WITH ")

# Lowercased free-text spelling -> canonical SPDX id.
SPDX_ALIASES = {
    "mit": "MIT",
    "mit license": "MIT",
    "the mit license": "MIT",
    "mit license (mit)": "MIT",
    "mit-0": "MIT-0",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache license version 2.0": "Apache-2.0",
    "asl 2.0": "Apache-2.0",
    "bsd": "BSD-3-Clause",
    "bsd license": "BSD-3-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "modified bsd license": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "simplified bsd": "BSD-2-Clause",
    "isc": "ISC",
    "isc license (iscl)": "ISC",
    "mpl-2.0": "MPL-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "the unlicense (unlicense)": "Unlicense",
    "unlicense": "Unlicense",
    "zlib/libpng license": "Zlib",
    "zlib": "Zlib",
    "gnu general public license v2 (gplv2)": "GPL-2.0",
    "gnu general public license v3 (gplv3)": "GPL-3.0",
    "gnu lesser general public license v2 (lgplv2)": "LGPL-2.1",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0",
    "gnu affero general public license v3": "AGPL-3.0",
    "historical permission notice and disclaimer (hpnd)": "HPND",
}

# A `License:` field longer than this is almost certainly the full license text
# dumped into the metadata rather than an identifier.
_MAX_LEGACY_LICENSE_LEN = 64


def normalize_project_name(name: str) -> str:
    """Normalize a distribution name for cross-source matching (PEP 503-ish)."""
    return name.lower().replace("-", "_").replace(".", "_")


def license_choice(value: str) -> LicenseChoice | None:
    """Classify a free-text license string into a CycloneDX `licenses[]` entry.

    Args:
        value: License string as found in package metadata.

    Returns:
        The matching choice, or None when the value is empty.
    """
    value = " ".join(value.split()).strip().rstrip(".")
    if not value:
        return None
    # Exact aliases are matched BEFORE the compound heuristic below. Nine of them
    # ("ISC License (ISCL)", "MIT License (MIT)", ...) contain a parenthesis, so
    # testing for compound tokens first made them unreachable and emitted them as
    # `{"expression": "ISC License (ISCL)"}` — not a valid SPDX expression, and
    # not something the JSON schema can reject since an expression is just a
    # string. An exact full-string match is unambiguous, so it wins.
    canonical = SPDX_ALIASES.get(value.lower())
    if canonical:
        return LicenseChoice(license=License(id=canonical))
    if any(token in value for token in SPDX_COMPOUND):
        return LicenseChoice(expression=value)
    # `is_supported_id` is the authoritative check, covering the same 811-entry
    # SPDX list the CycloneDX schema validates `license.id` against. Anything it
    # rejects goes out as `license.name`; an unrecognized id fails validation.
    if is_supported_id(value):
        return LicenseChoice(license=License(id=value))
    return LicenseChoice(license=License(name=value))


def _license_from_metadata(path: Path) -> tuple[str, str] | None:
    """Extract (normalized name, license) from one dist-info METADATA file."""
    with path.open(encoding="utf-8", errors="replace") as handle:
        message = Parser().parse(handle, headersonly=True)

    name = message.get("Name")
    if not name:
        return None

    # PEP 639 License-Expression is authoritative; fall back to the legacy
    # License field, then to the OSI classifier.
    value = (message.get("License-Expression") or "").strip()
    if not value:
        legacy = (message.get("License") or "").strip()
        if legacy and "\n" not in legacy and len(legacy) <= _MAX_LEGACY_LICENSE_LEN:
            value = legacy
    if not value:
        for classifier in message.get_all("Classifier") or []:
            if classifier.startswith("License :: OSI Approved :: "):
                value = classifier.rsplit("::", 1)[-1].strip()
                break

    return (normalize_project_name(name), value) if value else None


def read_installed_licenses(venv: Path) -> dict[str, str]:
    """Map normalized distribution name -> license string from a synced venv.

    Args:
        venv: Path to a virtualenv directory (typically `.venv`).

    Returns:
        Mapping of normalized name to license string. Empty when the venv is
        absent or has no site-packages, which callers should warn about — the
        BOMs remain valid, just license-less.
    """
    site_packages = sorted(venv.glob("lib/python*/site-packages"))
    if not site_packages:
        return {}

    licenses: dict[str, str] = {}
    for metadata_path in site_packages[0].glob("*.dist-info/METADATA"):
        found = _license_from_metadata(metadata_path)
        if found:
            licenses[found[0]] = found[1]
    return licenses
