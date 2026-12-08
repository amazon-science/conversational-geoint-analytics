"""Every Entmoot route group has a row in the "Who May Do What" table.

``src/entmoot/AGENTS.md`` records who may call each group of routes. A router
added without a row would leave its authorization undecided on paper, so this
fails until the table names it.
"""

import re
from pathlib import Path

from fangorn.entmoot.api.main import create_app
from fangorn.heartwood.testing import iter_api_routes

AGENTS_MD = Path(__file__).resolve().parents[2] / "AGENTS.md"
API_PREFIX = "/api/v1/"


def _table_routes() -> str:
    """The first column of every row of the "Who May Do What" table."""
    text = AGENTS_MD.read_text()
    section = text.split("### Who May Do What", 1)[1].split("\n### ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| ")]
    return "\n".join(row.split("|")[1] for row in rows)


def _route_groups() -> set[str]:
    """The first path segment of every API route, e.g. ``chat``, ``admin``."""
    return {
        path.removeprefix(API_PREFIX).split("/")[0]
        for _, path, _ in iter_api_routes(create_app())
        if path.startswith(API_PREFIX)
    }


def test_every_route_group_has_a_row():
    groups = _route_groups()
    assert "chat" in groups
    listed = _table_routes()
    missing = {
        group
        for group in groups
        if not re.search(rf"`[A-Z]* ?/{re.escape(group)}\b", listed)
    }
    assert missing == set()
