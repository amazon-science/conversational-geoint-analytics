"""Stand in for the browser that reports its maps to the agent (``ui_state``).

A workbench turn carries ``ui_state``: what each open map shows. Entmoot renders
it as a ``<map_state>`` block on the turn and offers ``ui.state()`` when the
client declares the ``map_state`` capability. The eval harness has no browser,
so for a scenario with ``metadata.map_state`` it declares the capability and
sends a made-up ``ui_state`` instead.

The layer's title carries a word and a number drawn per run (the same codeword
as the snapshot frames). It appears nowhere but in that ``ui_state``, so an
answer that names it proves the state reached the agent and it read it.

The harness does not report mid-turn (``PUT /executions/{id}/ui-state``), so
``ui.state()`` returns the turn-start state: current if the agent made no map
actions, otherwise marked not current once the wait runs out.
"""

from __future__ import annotations

import random
from typing import Any

from packages.tests.eval.harness.map_snapshot_responder import draw_codeword

# ── Constants ────────────────────────────────────────────────────────────

MAP_STATE_CAPABILITY = "map_state"

_DEFAULT_STYLE = "heatmap"
_DEFAULT_FEATURE_COUNT = 412
# A small, fixed view so the agent can also be asked about the camera.
_CENTER = (-94.8, 29.4)
_BOUNDS = (-95.4, 29.0, -94.2, 29.8)

# ── Classes ──────────────────────────────────────────────────────────────


class MapStateFixture:
    """The ``ui_state`` one scenario-run sends, and the codeword inside it.

    Attributes:
        codeword: The word and number in the layer's title.
        style: The layer's drawing style.
        feature_count: The layer's feature count.
        ui_state: The ``ui_state`` payload for the submission.
    """

    def __init__(
        self, spec: dict[str, Any] | None = None, rng: random.Random | None = None
    ) -> None:
        """Build the payload.

        Args:
            spec: ``metadata.map_state`` (optional ``style``, ``feature_count``).
            rng: Source for the codeword (seeded in tests).
        """
        spec = spec or {}
        self.codeword = draw_codeword(rng or random.Random())
        self.style = str(spec.get("style") or _DEFAULT_STYLE)
        self.feature_count = int(spec.get("feature_count", _DEFAULT_FEATURE_COUNT))
        self.ui_state: dict[str, Any] = {
            "maps": [
                {
                    "viewport_id": "map-1",
                    "active": True,
                    "visible": True,
                    "width": 1024,
                    "height": 640,
                    "center": list(_CENTER),
                    "zoom": 9.0,
                    "bounds": list(_BOUNDS),
                    "layers": [
                        {
                            "dataset_id": "eval-map-state-layer",
                            "title": f"{self.codeword} survey",
                            "style": self.style,
                            "color": "#e41a1c",
                            "feature_count": self.feature_count,
                        }
                    ],
                }
            ]
        }


# ── Functions ────────────────────────────────────────────────────────────


def map_state_spec(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """The scenario's ``metadata.map_state`` block, or None without one.

    Args:
        metadata: The scenario's metadata.

    Returns:
        The spec (``{}`` when the block is ``true``), or None.
    """
    spec = (metadata or {}).get("map_state")
    if not spec:
        return None
    return spec if isinstance(spec, dict) else {}


__all__ = ["MAP_STATE_CAPABILITY", "MapStateFixture", "map_state_spec"]
