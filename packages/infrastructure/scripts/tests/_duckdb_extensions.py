"""The DuckDB extensions fetch-build-inputs.sh fetches, read from the script.

The suites that stage or check build inputs share this one list, so adding an
extension to the script reaches all of them. test_version_lockstep asserts it
equals the set heartwood's pool loads.
"""

from __future__ import annotations

import re
from pathlib import Path

FETCH_SCRIPT = Path(__file__).resolve().parents[1] / "fetch-build-inputs.sh"
_LISTS = re.compile(r'^(CORE|COMMUNITY)_EXTENSIONS="([^"]*)"$', re.MULTILINE)


def _lists() -> dict[str, list[str]]:
    return {
        group: names.split()
        for group, names in _LISTS.findall(FETCH_SCRIPT.read_text())
    }


CORE_EXTENSIONS = _lists()["CORE"]
COMMUNITY_EXTENSIONS = _lists()["COMMUNITY"]
EXTENSIONS = CORE_EXTENSIONS + COMMUNITY_EXTENSIONS
