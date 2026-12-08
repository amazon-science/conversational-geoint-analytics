"""The entity column must be supplied, never guessed (#715).

``density.py`` previously carried ``_guess_entity_col``, which tried a list of
candidate names (``entity_id``, ``craft_id``, ``mmsi``, ``vessel_id``,
``track_id``, ``id``, ``object_id``) and — when none matched — fell back to the
first ``object``-dtype column, then to ``df.columns[0]``. It had no error path,
so it always returned something.

That is the worst available failure mode for this particular column. It decides
which observations belong to the same moving thing, so a wrong choice does not
raise: grouping by a port name, flag state or cargo description yields plausible
"distinct entities per cell" counts that mean nothing. Every other column role
in the package fails loudly on a mismatch; this one returned confident garbage.

Three call sites used it — the ``trend`` and ``periodicity`` dimensions of
AnalyzeSignal, and the ``cyclic`` kernel of BuildKDE — and none were covered by
a test, which is how it survived.
"""

from __future__ import annotations

import inspect
import os

import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://localhost:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.roots.geospatial.spatial_analytics.tools import density  # noqa: E402


def _frame() -> pd.DataFrame:
    """Observations with no column a candidate list would recognise."""
    return pd.DataFrame({
        "hull": ["A", "A", "B"],
        "ts": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"]),
        "y": [55.0, 55.1, 56.0],
        "x": [11.0, 11.1, 12.0],
        "port_name": ["Dampier", "Dampier", "Hedland"],
    })


class TestNoImplicitColumnSelection:
    """The module must offer no way to select an entity column implicitly."""

    def test_module_provides_no_implicit_entity_column_selector(self):
        assert not hasattr(density, "_guess_entity_col"), (
            "an implicit entity-column selector must not exist here"
        )

    def test_module_never_selects_a_column_by_position(self):
        """Positional selection is what made a wrong grouping silent."""
        source = inspect.getsource(density)
        assert "columns[0]" not in source
        assert "first string column" not in source

    def test_module_maps_no_column_name_synonyms(self):
        """Mapping a name to a meaning is the approach this package rejects.

        ``resolve_col`` bridges case only, deliberately: inferring that ``sog``
        means speed is "the kind of hidden magic that silently analyzes the
        wrong data". A synonym table here would reintroduce exactly that.
        """
        source = inspect.getsource(density)
        assert '"vessel_id"' not in source
        assert '"object_id"' not in source


class TestRequireEntityCol:
    def test_missing_entity_column_raises_naming_the_parameter(self):
        with pytest.raises(McpError) as exc:
            density._require_entity_col(
                _frame(), None, needed_for="The 'trend' dimension"
            )
        msg = str(exc.value)
        assert "trend" in msg, "the error should name what needed the column"
        assert "entity_id_col" in msg, "the error should name the parameter to pass"

    def test_error_lists_available_columns(self):
        with pytest.raises(McpError) as exc:
            density._require_entity_col(
                _frame(), None, needed_for="The 'cyclic' kernel"
            )
        msg = str(exc.value)
        for col in ("hull", "ts", "y", "x", "port_name"):
            assert col in msg

    def test_empty_string_is_treated_as_missing(self):
        """An empty override must not resolve to a column named ''."""
        with pytest.raises(McpError):
            density._require_entity_col(_frame(), "", needed_for="x")

    def test_supplied_column_resolves(self):
        resolved = density._require_entity_col(_frame(), "hull", needed_for="x")
        assert resolved == "hull"

    def test_supplied_column_resolves_case_insensitively(self):
        """Case differences are bridged; meanings are not inferred."""
        resolved = density._require_entity_col(_frame(), "HULL", needed_for="x")
        assert resolved == "hull"

    def test_unknown_entity_column_raises(self):
        with pytest.raises(KeyError):
            density._require_entity_col(_frame(), "mmsi", needed_for="x")

    def test_object_column_is_not_substituted_for_a_missing_entity_column(self):
        """A frame led by an unrelated string column must still raise.

        ``port_name`` is the kind of column a positional fallback would reach
        for: string-typed, plausible-looking, and completely wrong. Grouping
        vessel activity by port and reporting the result as an entity count
        produces numbers that survive review. The frame is ordered to put it
        first so the test would catch such a fallback.
        """
        reordered = _frame()[["port_name", "hull", "ts", "y", "x"]]
        with pytest.raises(McpError):
            density._require_entity_col(reordered, None, needed_for="x")


class TestToolsExposeEntityColumn:
    @pytest.mark.parametrize("tool_name", ["analyze_signal", "build_kde"])
    def test_entity_id_col_is_exposed_and_optional(self, tool_name):
        """Optional at the signature level, required at the point of use.

        Only some dimensions/kernels group by entity, so an unconditionally
        required parameter would force callers to supply an irrelevant value for
        a plain spatial KDE.
        """
        params = inspect.signature(getattr(density, tool_name)).parameters
        assert "entity_id_col" in params, f"{tool_name} must expose entity_id_col"
        field = params["entity_id_col"].default
        assert not field.is_required()
        assert field.default is None
        assert "REQUIRED" in field.description, (
            "the description must tell the agent when it becomes mandatory"
        )


class TestProfileEntityTracksColumnIsOptional:
    """ProfileEntity must not claim a default entity column for tracks.

    SegmentTracks output is one row per input observation with ``track_id``
    appended — every other column keeps the source data's own name. So the
    entity column in a tracks frame is whatever the original observations
    called it (``mmsi``, ``hull``, ``vessel``…), and no fixed default can be
    right. Only TagVisits normalises to ``entity_id``, and that frame is
    grouped by the literal ``"entity_id"`` rather than by this parameter.

    The parameter is genuinely optional because ``profile_entity`` falls back
    to matching an entity's tracks through ``track_id``, which is equally
    correct. What matters is that the declared default does not assert a column
    name the data is unlikely to have.

    Only the declaration is asserted here. That the fallback and the named
    column agree is a property of ``profile_entity`` itself, so it is tested in
    ``packages/roots/geospatial/science/tests/test_signal_and_extras.py``
    (``TestProfileEntityTracksColumn``); the same invariant through the MCP
    handler is in ``test_tool_invocation.py``. Until #742 this file carried a
    third copy, with fixtures byte-identical to the tool-layer one.
    """

    def test_declares_no_default_entity_column(self):
        from fangorn.roots.geospatial.spatial_analytics.tools import anomaly

        field = (
            inspect
            .signature(anomaly.profile_entity_tool)
            .parameters["entity_id_col"]
            .default
        )
        assert field.default is None, (
            "a tracks frame carries the source data's own entity column name, "
            "so no default value can be correct"
        )
