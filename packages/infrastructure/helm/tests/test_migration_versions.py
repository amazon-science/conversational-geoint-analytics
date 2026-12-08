"""Every dbmate migration must own a distinct version.

dbmate keys applied migrations by the leading digits of the filename, stored in
``public.schema_migrations.version`` (PRIMARY KEY). Two files sharing a version
are therefore one row: the deploy either aborts on the duplicate insert or
records the first and silently skips the second, leaving a migration that no
environment will ever run and no error anywhere.

Collisions are a *merge* hazard rather than an authoring mistake — two branches
each add ``<today>000001`` against the same mainline, both pass CI alone, and
the pair only becomes invalid once both land. Nothing else in the chart checks
it, so this is the gate.
"""

from __future__ import annotations

import re
from collections import defaultdict

from helm_test_helpers import CHART_PATH

_VERSION = re.compile(r"^(?P<version>\d+)_.+\.sql$")


def test_every_migration_version_is_unique() -> None:
    by_version: dict[str, list[str]] = defaultdict(list)
    for path in sorted((CHART_PATH / "db/migrations").glob("*.sql")):
        match = _VERSION.match(path.name)
        assert match is not None, (
            f"{path.name} does not start with a dbmate version "
            "(<digits>_<name>.sql), so dbmate will never run it"
        )
        by_version[match.group("version")].append(path.name)

    collisions = {v: names for v, names in by_version.items() if len(names) > 1}
    assert not collisions, (
        "migrations share a dbmate version; rename the later one to a unique "
        f"timestamp: {collisions}"
    )
