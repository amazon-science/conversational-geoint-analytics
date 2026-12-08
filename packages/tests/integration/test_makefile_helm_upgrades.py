"""An in-place Makefile upgrade renders the chart's current values.

``--reuse-values`` replays the values the release was installed with and ignores
the chart's ``values.yaml``, so after a pull any template that reads a key added
since the install dereferences nil and the upgrade fails to render before a hook
runs. ``make db-migrate`` is the post-pull action for a schema change, which is
exactly when the chart has moved on. ``--reset-then-reuse-values`` takes the
chart's current values and layers the release's overrides on top.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.static

_MAKEFILE = Path(__file__).resolve().parents[3] / "Makefile"
_TARGET = re.compile(
    r"^(?P<target>[\w.%-]+):[^=\n]*\n(?P<recipe>(?:\t.*\n?)*)", re.MULTILINE
)
_FANGORN_UPGRADE = re.compile(r"helm upgrade .*packages/infrastructure/helm/fangorn\s")


def _fangorn_upgrades() -> dict[str, list[str]]:
    """Each Makefile target that upgrades the fangorn release, to its recipe tokens.

    Returns:
        The recipe of every target whose ``helm upgrade`` names the fangorn
        chart, with line continuations joined, split on whitespace.
    """
    makefile = _MAKEFILE.read_text().replace("\\\n", " ")
    return {
        match["target"]: match["recipe"].split()
        for match in _TARGET.finditer(makefile)
        if _FANGORN_UPGRADE.search(match["recipe"])
    }


class TestInPlaceUpgradesRenderTheChartsValues:
    def test_every_upgrade_layers_the_release_over_the_current_chart(self) -> None:
        upgrades = _fangorn_upgrades()

        assert {"db-migrate", "deploy-ui-prod", "dev-ui-dev"} <= set(upgrades)
        assert [
            target
            for target, tokens in upgrades.items()
            if "--reset-then-reuse-values" not in tokens
        ] == []

    def test_no_upgrade_replays_the_installed_values(self) -> None:
        assert [
            target
            for target, tokens in _fangorn_upgrades().items()
            if "--reuse-values" in tokens
        ] == []
