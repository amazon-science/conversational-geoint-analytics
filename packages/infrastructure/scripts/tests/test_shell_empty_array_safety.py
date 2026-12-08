"""A function-local array must expand safely when it is empty.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Every deploy script runs `set -euo pipefail`, and on bash 3.2 — which macOS ships
and `install_operator`'s own header advertises support for — expanding an empty
array as `"${arr[@]}"` is an unbound-variable error, not an empty list. The script
aborts at a line that looks unrelated to the caller that passed nothing.

The scope is arrays declared `local name=()`, because those are built from a
function's own arguments: a caller that passes none makes the array empty, so
reachability is a property of the call sites rather than of this file. That is
exactly how `install_operator kserve-crd … "$KSERVE_CRD_VERSION"` — zero helm
args — aborted the CRD install while CI's bash 5 expanded it without complaint.

File-level arrays are deliberately out of scope: in these scripts they are built
from non-empty literals, and flagging them would make this guard noise.
"""

from __future__ import annotations

import re

from packages.infrastructure.scripts.tests._script_scan import SCRIPTS, candidates

_LOCAL_ARRAY = re.compile(
    r"^[ \t]*local[ \t]+([A-Za-z_][A-Za-z0-9_]*)=\(\)[ \t]*$", re.M
)


def _unguarded_expansions(text: str, name: str) -> list[int]:
    """Line numbers where `name` expands without the `${name[@]+…}` guard."""
    bare = f'"${{{name}[@]}}"'
    guarded = f"${{{name}[@]+"
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if bare in line and guarded not in line:
            hits.append(number)
    return hits


def test_no_function_local_array_expands_unguarded() -> None:
    offenders: list[str] = []
    for path in candidates():
        if path.suffix != ".sh":
            continue
        text = path.read_text()
        for name in sorted(set(_LOCAL_ARRAY.findall(text))):
            for number in _unguarded_expansions(text, name):
                offenders.append(f"{path.relative_to(SCRIPTS)}:{number}: {name}")
    assert not offenders, (
        "these function-local arrays abort on bash 3.2 when a caller passes "
        f'nothing: {offenders}. Expand them as ${{name[@]+"${{name[@]}}"}}.'
    )


def test_the_scan_sees_the_arrays_it_claims_to_cover() -> None:
    """Non-vacuous: a declaration pattern that matched nothing would stay green."""
    declared = {
        name
        for path in candidates()
        if path.suffix == ".sh"
        for name in _LOCAL_ARRAY.findall(path.read_text())
    }
    assert "helm_args" in declared, declared
