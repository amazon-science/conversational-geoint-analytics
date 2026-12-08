"""Tests for fangorn.roots.geospatial.science.schema — the column vocabulary.

``TrackSchema`` resolution and the batched ``resolve_cols`` failure report. The
*public path* to these helpers is asserted separately in
``test_public_column_api.py``; this module covers their behaviour.
"""

import pandas as pd
import pytest


class TestResolveCols:
    """Batched column-role resolution (#715).

    ``resolve_col`` raises on the first miss, so resolving six roles could take
    six round trips to learn six names. For an agent caller that serial cost is
    what made rewriting the data look cheaper than passing the parameters.
    """

    @staticmethod
    def _odd_frame() -> pd.DataFrame:
        """A frame no default set or synonym table would match."""
        return pd.DataFrame({
            "vessel": ["A"],
            "ts": ["2024-01-01"],
            "y": [55.0],
            "x": [11.0],
            "spd": [12.0],
            "brg": [90.0],
        })

    def test_all_roles_resolve_when_named_correctly(self):
        from fangorn.roots.geospatial.science.schema import resolve_cols

        resolved = resolve_cols(
            self._odd_frame(),
            {
                "entity_id_col": "vessel",
                "time_col": "ts",
                "lat_col": "y",
                "lon_col": "x",
                "speed_col": "spd",
                "bearing_col": "brg",
            },
        )
        assert resolved["speed_col"] == "spd"
        assert resolved["bearing_col"] == "brg"
        assert resolved["entity_id_col"] == "vessel"

    def test_every_unresolved_role_reported_in_one_error(self):
        """One error names all four misses — not just the first."""
        from fangorn.roots.geospatial.science.schema import resolve_cols

        with pytest.raises(KeyError) as exc:
            resolve_cols(
                self._odd_frame(),
                {
                    "entity_id_col": "CRAFT_ID",
                    "time_col": "ts",
                    "lat_col": "LAT",
                    "lon_col": "LON",
                    "speed_col": "SPEED",
                    "bearing_col": "brg",
                },
            )
        msg = str(exc.value)
        for param in ("entity_id_col", "lat_col", "lon_col", "speed_col"):
            assert param in msg, f"{param} missing from batched error"
        # Roles that DID resolve are not reported as failures.
        assert "time_col" not in msg
        assert "bearing_col" not in msg

    def test_error_lists_available_columns_and_the_count(self):
        from fangorn.roots.geospatial.science.schema import resolve_cols

        with pytest.raises(KeyError) as exc:
            resolve_cols(self._odd_frame(), {"lat_col": "LAT", "lon_col": "LON"})
        msg = str(exc.value)
        assert "2 column role(s)" in msg
        for col in ("vessel", "ts", "y", "x", "spd", "brg"):
            assert col in msg

    def test_error_discourages_rewriting_the_data(self):
        """The observed failure in #715 was the agent copying the dataset to
        match the parameter names; the message must steer away from that."""
        from fangorn.roots.geospatial.science.schema import resolve_cols

        with pytest.raises(KeyError) as exc:
            resolve_cols(self._odd_frame(), {"lat_col": "LAT"})
        msg = str(exc.value).lower()
        assert "inspect the dataset schema" in msg
        assert "do not" in msg and "rename" in msg

    def test_case_insensitive_but_never_semantic(self):
        """`LAT` finds `lat`; `LAT` must never find `latitude`.

        Guards the deliberate `resolve_col` position that guessing a column's
        meaning from its name silently analyses the wrong data.
        """
        from fangorn.roots.geospatial.science.schema import resolve_cols

        case_only = pd.DataFrame({"lat": [1.0], "lon": [2.0]})
        assert resolve_cols(case_only, {"lat_col": "LAT"})["lat_col"] == "lat"

        semantic = pd.DataFrame({"latitude": [1.0], "longitude": [2.0]})
        with pytest.raises(KeyError):
            resolve_cols(semantic, {"lat_col": "LAT"})

    def test_optional_roles_pass_through_when_absent(self):
        from fangorn.roots.geospatial.science.schema import resolve_cols

        resolved = resolve_cols(
            self._odd_frame(),
            {"lat_col": "y", "speed_col": "NOPE"},
            optional={"speed_col"},
        )
        assert resolved["lat_col"] == "y"
        assert resolved["speed_col"] == "NOPE"


class TestTrackSchema:
    """Tests for TrackSchema resolution and validation."""

    def test_default_schema_resolves_standard_columns(self):
        from fangorn.roots.geospatial.science.schema import TrackSchema

        df = pd.DataFrame({
            "CRAFT_ID": ["A"],
            "TIMESTAMP": ["2024-01-01"],
            "LAT": [55.0],
            "LON": [11.0],
            "SPEED": [12.0],
            "COURSE": [90.0],
        })
        schema = TrackSchema()
        resolved = schema.resolve(df)
        assert resolved.entity_id == "CRAFT_ID"
        assert resolved.bearing == "COURSE"

    def test_case_insensitive_resolution(self):
        from fangorn.roots.geospatial.science.schema import TrackSchema

        df = pd.DataFrame({
            "craft_id": ["A"],
            "timestamp": ["2024-01-01"],
            "lat": [55.0],
            "lon": [11.0],
            "speed": [12.0],
            "course": [90.0],
        })
        schema = TrackSchema()
        resolved = schema.resolve(df)
        assert resolved.entity_id == "craft_id"
        assert resolved.lat == "lat"

    def test_missing_required_field_raises_keyerror(self):
        from fangorn.roots.geospatial.science.schema import TrackSchema

        df = pd.DataFrame({"ID": ["A"], "TIME": ["2024-01-01"]})
        schema = TrackSchema()
        with pytest.raises(KeyError, match="CRAFT_ID"):
            schema.resolve(df)

    def test_custom_required_fields(self):
        """Only fields in required_fields raise on miss."""
        from fangorn.roots.geospatial.science.schema import TrackSchema

        df = pd.DataFrame({
            "CRAFT_ID": ["A"],
            "TIMESTAMP": ["2024-01-01"],
        })
        # Only require entity_id and time — lat/lon/speed/bearing are optional
        schema = TrackSchema()
        resolved = schema.resolve(df, required_fields={"entity_id", "time"})
        assert resolved.entity_id == "CRAFT_ID"
        assert resolved.time == "TIMESTAMP"
        # Non-required fields get passed through unchanged
        assert resolved.lat == "LAT"

    def test_empty_required_fields(self):
        """Empty required_fields means nothing raises."""
        from fangorn.roots.geospatial.science.schema import TrackSchema

        df = pd.DataFrame({"x": [1]})
        schema = TrackSchema()
        resolved = schema.resolve(df, required_fields=set())
        # All fields pass through unchanged (no column matched)
        assert resolved.entity_id == "CRAFT_ID"
