"""Tests for dimension validators on SpatialInfo, TemporalInfo, ImageryInfo,
ModelInfo, and CapabilityInfo."""

from typing import Annotated

import pytest

from fangorn.heartwood.models.dimensions import (
    CapabilityInfo,
    ColumnBound,
    DimensionInfo,
    Dimensions,
    Hint,
    ImageryInfo,
    ImageryRepresentation,
    ModelInfo,
    Mutable,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
    propagate_dimensions,
)


def _minimal_capability(**overrides) -> CapabilityInfo:
    """Build a ``CapabilityInfo`` with sensible test defaults."""
    defaults = dict(
        name="predict_trajectory",
        endpoint_name="mlops-serve-predict-trajectory",
        model_name="predict_trajectory",
        description="Predicts next 60 minutes of vessel positions.",
        instructions="Use ais_positions_hourly; standardize features.",
        input_schema={
            "type": "object",
            "properties": {"mmsi": {"type": "string"}},
            "required": ["mmsi"],
        },
        output_schema={
            "type": "object",
            "properties": {"predicted_positions": {"type": "array"}},
        },
    )
    defaults.update(overrides)
    return CapabilityInfo(**defaults)


class TestSpatialInfoValidation:
    def test_valid_extent(self):
        info = SpatialInfo(extent=[-122.5, 37.5, -121.5, 38.5])
        assert info.extent == [-122.5, 37.5, -121.5, 38.5]

    def test_extent_none_passes(self):
        info = SpatialInfo(extent=None)
        assert info.extent is None

    def test_extent_wrong_length_fails(self):
        with pytest.raises(ValueError, match="exactly 4 values"):
            SpatialInfo(extent=[-122.5, 37.5, -121.5])

    def test_extent_five_elements_fails(self):
        with pytest.raises(ValueError, match="exactly 4 values"):
            SpatialInfo(extent=[-122.5, 37.5, -121.5, 38.5, 0.0])

    def test_extent_inverted_lon_fails(self):
        with pytest.raises(ValueError, match="minLon.*maxLon"):
            SpatialInfo(extent=[10.0, 37.5, -10.0, 38.5])

    def test_extent_inverted_lat_fails(self):
        with pytest.raises(ValueError, match="minLat.*maxLat"):
            SpatialInfo(extent=[-122.5, 50.0, -121.5, 30.0])

    def test_extent_equal_bounds_passes(self):
        info = SpatialInfo(extent=[0.0, 0.0, 0.0, 0.0])
        assert info.extent == [0.0, 0.0, 0.0, 0.0]

    def test_valid_crs_epsg(self):
        info = SpatialInfo(crs="EPSG:4326")
        assert info.crs == "EPSG:4326"

    def test_valid_crs_urn(self):
        info = SpatialInfo(crs="urn:ogc:def:crs:EPSG::4326")
        assert info.crs == "urn:ogc:def:crs:EPSG::4326"

    def test_invalid_crs_fails(self):
        with pytest.raises(ValueError, match="CRS must be"):
            SpatialInfo(crs="WGS84")

    def test_default_crs_valid(self):
        info = SpatialInfo()
        assert info.crs == "EPSG:4326"

    def test_lat_lon_columns_paired(self):
        info = SpatialInfo(latitude_column="lat", longitude_column="lon")
        assert info.latitude_column == "lat"
        assert info.longitude_column == "lon"

    def test_lat_without_lon_fails(self):
        with pytest.raises(ValueError, match="both be set or both be None"):
            SpatialInfo(latitude_column="lat")

    def test_lon_without_lat_fails(self):
        with pytest.raises(ValueError, match="both be set or both be None"):
            SpatialInfo(longitude_column="lon")

    def test_both_none_passes(self):
        info = SpatialInfo()
        assert info.latitude_column is None
        assert info.longitude_column is None


class TestTemporalInfoValidation:
    def test_valid_time_range(self):
        info = TemporalInfo(time_range=["2024-01-01T00:00:00Z", "2024-12-31T23:59:59Z"])
        assert info.time_range == ["2024-01-01T00:00:00Z", "2024-12-31T23:59:59Z"]

    def test_time_range_none_passes(self):
        info = TemporalInfo(time_range=None)
        assert info.time_range is None

    def test_time_range_wrong_length_fails(self):
        with pytest.raises(ValueError, match="exactly 2 values"):
            TemporalInfo(time_range=["2024-01-01T00:00:00Z"])

    def test_time_range_three_elements_fails(self):
        with pytest.raises(ValueError, match="exactly 2 values"):
            TemporalInfo(
                time_range=[
                    "2024-01-01T00:00:00Z",
                    "2024-06-01T00:00:00Z",
                    "2024-12-31T23:59:59Z",
                ]
            )

    def test_time_range_inverted_fails(self):
        with pytest.raises(ValueError, match="start.*end"):
            TemporalInfo(time_range=["2024-12-31T23:59:59Z", "2024-01-01T00:00:00Z"])

    def test_time_range_equal_bounds_passes(self):
        info = TemporalInfo(time_range=["2024-06-15T12:00:00Z", "2024-06-15T12:00:00Z"])
        assert info.time_range[0] == info.time_range[1]

    def test_query_time_window_valid(self):
        info = TemporalInfo(
            query_time_window=["2024-01-01T00:00:00Z", "2024-03-31T23:59:59Z"]
        )
        assert len(info.query_time_window) == 2

    def test_query_time_window_wrong_length_fails(self):
        with pytest.raises(ValueError, match="exactly 2 values"):
            TemporalInfo(query_time_window=["2024-01-01T00:00:00Z"])

    def test_query_time_window_inverted_fails(self):
        with pytest.raises(ValueError, match="start.*end"):
            TemporalInfo(
                query_time_window=["2024-12-31T23:59:59Z", "2024-01-01T00:00:00Z"]
            )


class TestDimensionsContainer:
    def test_spatial_only(self):
        dims = Dimensions(spatial=SpatialInfo(crs="EPSG:4326"))
        assert dims.axes == ["spatial"]

    def test_temporal_only(self):
        dims = Dimensions(temporal=TemporalInfo(timezone="UTC"))
        assert dims.axes == ["temporal"]

    def test_both(self):
        dims = Dimensions(
            spatial=SpatialInfo(),
            temporal=TemporalInfo(),
        )
        assert set(dims.axes) == {"spatial", "temporal"}

    def test_empty(self):
        dims = Dimensions()
        assert dims.axes == []


class TestDimensionsToHints:
    def test_spatial_keeps_column_bindings(self):
        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:3857",
                extent=[-122.5, 37.7, -122.3, 37.8],
                resolution="10m",
                geometry_column="geometry",
                latitude_column="lat",
                longitude_column="lon",
                query_extent="POLYGON((-123 37,-122 37,-122 38,-123 38,-123 37))",
            ),
        )
        hints = dims.to_hints()
        assert hints.spatial is not None
        assert hints.spatial.geometry_column == "geometry"
        assert hints.spatial.latitude_column == "lat"
        assert hints.spatial.longitude_column == "lon"
        # Dense fields stripped
        assert hints.spatial.extent is None
        assert hints.spatial.resolution is None
        assert hints.spatial.query_extent is None
        # CRS defaults (not carried from source)
        assert hints.spatial.crs == "EPSG:4326"

    def test_temporal_keeps_column_bindings(self):
        dims = Dimensions(
            temporal=TemporalInfo(
                timezone="US/Eastern",
                time_range=["2026-01-01", "2026-04-01"],
                resolution="1h",
                timestamp_column="event_ts",
                event_time_column="observed_at",
                query_time_window=["2026-01-01", "2026-03-01"],
            ),
        )
        hints = dims.to_hints()
        assert hints.temporal is not None
        assert hints.temporal.timestamp_column == "event_ts"
        assert hints.temporal.event_time_column == "observed_at"
        # Dense fields stripped
        assert hints.temporal.time_range is None
        assert hints.temporal.resolution is None
        assert hints.temporal.query_time_window is None
        assert hints.temporal.timezone == "UTC"

    def test_both_axes(self):
        dims = Dimensions(
            spatial=SpatialInfo(geometry_column="geom"),
            temporal=TemporalInfo(timestamp_column="ts"),
        )
        hints = dims.to_hints()
        assert set(hints.axes) == {"spatial", "temporal"}
        assert hints.spatial.geometry_column == "geom"
        assert hints.temporal.timestamp_column == "ts"

    def test_empty_dimensions(self):
        dims = Dimensions()
        hints = dims.to_hints()
        assert hints.spatial is None
        assert hints.temporal is None

    def test_spatial_none_columns_preserved(self):
        dims = Dimensions(
            spatial=SpatialInfo(crs="EPSG:3857", extent=[0, 0, 1, 1]),
        )
        hints = dims.to_hints()
        assert hints.spatial is not None
        assert hints.spatial.geometry_column is None
        assert hints.spatial.latitude_column is None
        assert hints.spatial.longitude_column is None


class TestModelInfo:
    """Tests for ModelInfo dimension."""

    def test_default_values(self):
        info = ModelInfo()
        assert info.framework == "sklearn"
        assert info.runtime_image is None
        assert info.registered_model_name is None
        assert info.experiment_id is None
        assert info.run_id is None
        assert info.input_schema is None
        assert info.output_schema is None
        assert info.metrics is None

    def test_summary_basic(self):
        info = ModelInfo(framework="sklearn")
        assert info.summary == "model(sklearn)"

    def test_summary_with_lineage(self):
        info = ModelInfo(
            framework="sklearn",
            registered_model_name="ship_type_classifier",
        )
        assert "sklearn" in info.summary
        assert "ship_type_classifier" in info.summary

    def test_summary_with_metrics(self):
        info = ModelInfo(
            framework="sklearn",
            metrics={"accuracy": 0.92, "f1": 0.88},
        )
        assert "sklearn" in info.summary
        assert "accuracy=0.920" in info.summary
        assert "f1=0.880" in info.summary

    def test_overlaps_shared_registered_model(self):
        """Two runs of the same registered model correlate (lineage)."""
        v1 = ModelInfo(
            framework="sklearn",
            registered_model_name="ship_type_classifier",
            run_id="run-1",
        )
        v2 = ModelInfo(
            framework="sklearn",
            registered_model_name="ship_type_classifier",
            run_id="run-2",
        )
        assert v1.overlaps(v2) is True

    def test_overlaps_different_registered_models(self):
        ship = ModelInfo(registered_model_name="ship_type_classifier")
        weather = ModelInfo(registered_model_name="weather_rf")
        assert ship.overlaps(weather) is False

    def test_overlaps_same_registered_across_different_experiments(self):
        """Registered model lineage holds even when experiment buckets differ."""
        a = ModelInfo(
            registered_model_name="ship_type_classifier",
            experiment_id="exp-1",
        )
        b = ModelInfo(
            registered_model_name="ship_type_classifier",
            experiment_id="exp-2",
        )
        assert a.overlaps(b) is True

    def test_overlaps_unregistered_runs_do_not_correlate(self):
        """Without a registered_model_name, runs have no lineage anchor."""
        a = ModelInfo(framework="sklearn", experiment_id="exp-42", run_id="run-1")
        b = ModelInfo(framework="sklearn", experiment_id="exp-42", run_id="run-2")
        assert a.overlaps(b) is False

    def test_overlaps_one_side_unregistered(self):
        registered = ModelInfo(registered_model_name="ship_type_classifier")
        unregistered = ModelInfo(framework="sklearn")
        assert registered.overlaps(unregistered) is False
        assert unregistered.overlaps(registered) is False

    def test_overlaps_against_non_model(self):
        info = ModelInfo(registered_model_name="ship_type_classifier")
        assert info.overlaps(SpatialInfo(extent=[0, 0, 1, 1])) is False

    def test_to_hint_keeps_structural_identifiers(self):
        """framework, runtime_image, registered_model_name, experiment_id, run_id
        are Hint fields. schemas and metrics are dense — stripped by to_hint()."""
        info = ModelInfo(
            framework="pytorch",
            runtime_image="myco/serve:1.0",
            registered_model_name="ship_type_classifier",
            experiment_id="exp-42",
            run_id="run-abc",
            input_schema={"type": "object", "properties": {"x": {"type": "number"}}},
            output_schema={"type": "number"},
            metrics={"accuracy": 0.95},
        )
        hint = info.to_hint()
        assert hint.framework == "pytorch"
        assert hint.runtime_image == "myco/serve:1.0"
        assert hint.registered_model_name == "ship_type_classifier"
        assert hint.experiment_id == "exp-42"
        assert hint.run_id == "run-abc"
        # Dense fields stripped
        assert hint.input_schema is None
        assert hint.output_schema is None
        assert hint.metrics is None


class TestDimensionsWithModel:
    """Tests for Dimensions container with model axis."""

    def test_axes_includes_model(self):
        dims = Dimensions(model=ModelInfo(framework="sklearn"))
        assert "model" in dims.axes

    def test_axes_multi_dimensional(self):
        dims = Dimensions(
            spatial=SpatialInfo(extent=[-74, 40, -73, 41]),
            model=ModelInfo(framework="sklearn"),
        )
        assert "spatial" in dims.axes
        assert "model" in dims.axes

    def test_summary_includes_model(self):
        dims = Dimensions(model=ModelInfo(framework="sklearn"))
        assert "sklearn" in dims.summary

    def test_to_hints_includes_model(self):
        """ModelInfo has Hint fields — survives to_hints(), dense fields stripped."""
        dims = Dimensions(
            model=ModelInfo(
                framework="sklearn",
                registered_model_name="ship_type_classifier",
                run_id="run-xyz",
                metrics={"f1": 0.9},
            ),
        )
        hints = dims.to_hints()
        assert hints.model is not None
        assert hints.model.framework == "sklearn"
        assert hints.model.registered_model_name == "ship_type_classifier"
        assert hints.model.run_id == "run-xyz"
        assert hints.model.metrics is None

    def test_is_model_property_on_workspace_object(self):
        from fangorn.heartwood.enums import DataStructure
        from fangorn.heartwood.models import WorkspaceObject

        obj = WorkspaceObject(
            id="model-1",
            workspace_id="ws-1",
            title="My Model",
            structure=DataStructure.BLOB,
            mime_type="application/octet-stream",
            location="s3://bucket/model.pkl",
            dimensions=Dimensions(model=ModelInfo(framework="sklearn")),
        )
        assert obj.is_model is True
        assert obj.is_spatial is False


class TestModelLineageAcrossRuns:
    """Successive runs of the same model correlate via ``ModelInfo``.

    A ``WorkspaceObject`` for a trained model represents one *run*.
    Retraining produces a new ``WorkspaceObject`` with a new
    ``ModelInfo`` (new ``run_id``, same lineage). The model axis is
    how the catalogue answers questions like "show me every run of
    the ship-type classifier."
    """

    def test_successive_runs_of_same_registered_model_overlap(self):
        v1 = Dimensions(
            model=ModelInfo(
                registered_model_name="ship_type_classifier",
                run_id="run-2026-04-01",
                metrics={"accuracy": 0.91},
            ),
        )
        v2 = Dimensions(
            model=ModelInfo(
                registered_model_name="ship_type_classifier",
                run_id="run-2026-04-29",
                metrics={"accuracy": 0.94},
            ),
        )
        assert v1.overlaps(v2) == {"model": True}

    def test_unrelated_models_do_not_overlap(self):
        ship = Dimensions(model=ModelInfo(registered_model_name="ship_type_classifier"))
        weather = Dimensions(model=ModelInfo(registered_model_name="weather_rf"))
        assert ship.overlaps(weather) == {"model": False}


class TestModelCompanionDimensions:
    """Cross-axis correlation travels through companion dimensions.

    Lineage (same-axis) lives on ``ModelInfo`` itself — see
    ``TestModelLineageAcrossRuns``. Spatial / temporal reach is a
    different question, answered by attaching ``SpatialInfo`` /
    ``TemporalInfo`` to the same ``WorkspaceObject`` and letting their
    existing ``overlaps`` carry the correlation.
    """

    def test_geospatial_model_overlaps_via_spatial_dimension(self):
        model_ws = Dimensions(
            model=ModelInfo(framework="pytorch", run_id="geo-model"),
            spatial=SpatialInfo(extent=[-125.0, 32.0, -114.0, 42.0]),  # California
        )
        query = Dimensions(
            spatial=SpatialInfo(extent=[-122.5, 37.5, -121.5, 38.5]),  # Bay Area
        )
        overlaps = model_ws.overlaps(query)
        assert overlaps == {"spatial": True}

    def test_geospatial_model_no_overlap_outside_training_extent(self):
        model_ws = Dimensions(
            model=ModelInfo(framework="pytorch", run_id="geo-model"),
            spatial=SpatialInfo(extent=[-125.0, 32.0, -114.0, 42.0]),  # California
        )
        query = Dimensions(
            spatial=SpatialInfo(extent=[2.0, 48.0, 3.0, 49.0]),  # Paris
        )
        overlaps = model_ws.overlaps(query)
        assert overlaps == {"spatial": False}

    def test_non_spatial_model_does_not_overlap_spatial_query(self):
        """A model without a spatial companion dimension has nothing to overlap."""
        model_ws = Dimensions(
            model=ModelInfo(framework="sklearn", run_id="tabular-model"),
        )
        query = Dimensions(
            spatial=SpatialInfo(extent=[-125.0, 32.0, -114.0, 42.0]),
        )
        # No shared axis — overlaps() reports only axes present on self
        overlaps = model_ws.overlaps(query)
        assert overlaps == {}


class TestCapabilityInfo:
    """Tests for CapabilityInfo dimension."""

    def test_default_optional_fields(self):
        info = _minimal_capability()
        assert info.model_ref is None
        assert info.dataset_ids == []

    def test_summary(self):
        info = _minimal_capability(name="classify_ship_type")
        assert info.summary == "capability(classify_ship_type)"

    def test_name_validator_rejects_empty(self):
        with pytest.raises(ValueError, match="must not be empty"):
            _minimal_capability(name="")

    def test_name_validator_rejects_dots(self):
        with pytest.raises(ValueError, match="letters, digits, underscores"):
            _minimal_capability(name="predict.trajectory")

    def test_name_validator_rejects_spaces(self):
        with pytest.raises(ValueError, match="letters, digits, underscores"):
            _minimal_capability(name="predict trajectory")

    def test_name_validator_allows_hyphens_and_underscores(self):
        a = _minimal_capability(name="predict-trajectory")
        assert a.name == "predict-trajectory"
        b = _minimal_capability(name="predict_trajectory_v2")
        assert b.name == "predict_trajectory_v2"

    def test_overlaps_shared_name(self):
        """Two registrations of the same capability name correlate (lineage)."""
        v1 = _minimal_capability(name="classify_ship_type", endpoint_name="ep-v1")
        v2 = _minimal_capability(name="classify_ship_type", endpoint_name="ep-v2")
        assert v1.overlaps(v2) is True

    def test_overlaps_different_names(self):
        ship = _minimal_capability(name="classify_ship_type")
        weather = _minimal_capability(name="classify_weather")
        assert ship.overlaps(weather) is False

    def test_overlaps_against_non_capability(self):
        info = _minimal_capability()
        assert info.overlaps(SpatialInfo(extent=[0, 0, 1, 1])) is False
        assert info.overlaps(ModelInfo(registered_model_name="whatever")) is False

    def test_to_hint_keeps_structural_identifiers(self):
        """name, endpoint_name, model_name, model_ref are Hint fields.
        description, instructions, schemas, dataset_ids are dense —
        stripped by to_hint()."""
        info = _minimal_capability(
            model_ref="ws-obj-model-123",
            dataset_ids=["ws-obj-ds-1", "ws-obj-ds-2"],
        )
        hint = info.to_hint()
        assert hint.name == "predict_trajectory"
        assert hint.endpoint_name == "mlops-serve-predict-trajectory"
        assert hint.model_name == "predict_trajectory"
        assert hint.model_ref == "ws-obj-model-123"
        # Dense fields defaulted / stripped
        assert hint.description == ""
        assert hint.instructions == ""
        assert hint.input_schema == {}
        assert hint.output_schema == {}
        assert hint.dataset_ids == []
        assert hint.eval_metrics is None

    def test_eval_metrics_defaults_to_none(self):
        info = _minimal_capability()
        assert info.eval_metrics is None

    def test_eval_metrics_is_dense_not_hint(self):
        """eval_metrics is post-deploy holdout data — stripped by to_hint()
        like other dense fields, not persisted to the JSONB shape layer."""
        info = _minimal_capability(
            eval_metrics={"accuracy": 0.91, "f1": 0.88},
        )
        assert info.eval_metrics == {"accuracy": 0.91, "f1": 0.88}
        assert info.to_hint().eval_metrics is None


class TestDimensionsWithCapability:
    """Tests for Dimensions container with capability axis."""

    def test_axes_includes_capability(self):
        dims = Dimensions(capability=_minimal_capability())
        assert "capability" in dims.axes

    def test_axes_multi_dimensional_with_model_lineage(self):
        """A capability-bearing WorkspaceObject typically also carries
        ModelInfo — the training artifact it wraps."""
        dims = Dimensions(
            capability=_minimal_capability(
                name="classify_ship_type",
                model_ref="ws-obj-model-ship-v3",
            ),
            model=ModelInfo(
                registered_model_name="ship_type_classifier",
                run_id="run-2026-04-29",
            ),
        )
        assert set(dims.axes) == {"capability", "model"}

    def test_summary_includes_capability(self):
        dims = Dimensions(capability=_minimal_capability(name="classify_ship_type"))
        assert "classify_ship_type" in dims.summary

    def test_to_hints_includes_capability(self):
        """CapabilityInfo has Hint fields — survives to_hints(), dense stripped."""
        dims = Dimensions(
            capability=_minimal_capability(
                name="classify_ship_type",
                model_ref="ws-obj-model-123",
                dataset_ids=["ds-1"],
            ),
        )
        hints = dims.to_hints()
        assert hints.capability is not None
        assert hints.capability.name == "classify_ship_type"
        assert hints.capability.model_ref == "ws-obj-model-123"
        # Dense fields stripped
        assert hints.capability.dataset_ids == []
        assert hints.capability.description == ""

    def test_is_capability_property_on_workspace_object(self):
        from fangorn.heartwood.enums import DataStructure
        from fangorn.heartwood.models import WorkspaceObject

        obj = WorkspaceObject(
            id="cap-1",
            workspace_id="ws-1",
            title="Predict Trajectory",
            structure=DataStructure.BLOB,
            mime_type="application/octet-stream",
            location="",
            dimensions=Dimensions(capability=_minimal_capability()),
        )
        assert obj.is_capability is True
        assert obj.is_model is False
        assert obj.is_spatial is False


class TestInstructionsStructure:
    """The ``instructions`` field follows a canonical H2-section convention
    so Fangorn-aware consumers can parse semantics out of plain text."""

    def test_parse_recovers_all_canonical_sections(self):
        from fangorn.heartwood.models.dimensions.capability import (
            INSTRUCTION_SECTIONS,
            parse_instruction_sections,
        )

        text = """
        ## Data sources
        mmsi, lat, lon from ais_positions_hourly.

        ## Preprocessing
        fillna(0); no scaling (tree model).

        ## Invocation
        Realtime-first; batch via Spark UDF.

        ## Caveats
        Trained 2024H2; post-2025 AIS encoding untested.
        """.strip()
        sections = parse_instruction_sections(text)
        assert set(sections.keys()) == set(INSTRUCTION_SECTIONS)
        assert "ais_positions_hourly" in sections["Data sources"]
        assert "tree model" in sections["Preprocessing"]
        assert "Spark UDF" in sections["Invocation"]
        assert "2024H2" in sections["Caveats"]

    def test_empty_instructions_return_empty_sections(self):
        from fangorn.heartwood.models.dimensions.capability import (
            parse_instruction_sections,
        )

        assert parse_instruction_sections("") == {}
        assert parse_instruction_sections("just a paragraph") == {}

    def test_missing_sections_returned_in_order(self):
        from fangorn.heartwood.models.dimensions.capability import (
            missing_instruction_sections,
        )

        partial = "## Data sources\nsee above"
        missing = missing_instruction_sections(partial)
        assert missing == ["Preprocessing", "Invocation", "Caveats"]

    def test_parse_preserves_extra_sections(self):
        """Agents can add their own sections; parser should keep them."""
        from fangorn.heartwood.models.dimensions.capability import (
            parse_instruction_sections,
        )

        text = "## Data sources\nfoo\n\n## Extra notes\nbar"
        sections = parse_instruction_sections(text)
        assert sections["Data sources"] == "foo"
        assert sections["Extra notes"] == "bar"

    def test_capability_info_instructions_sections_property(self):
        info = _minimal_capability(
            instructions=(
                "## Data sources\nais_positions_hourly\n## Preprocessing\nfillna(0)"
            ),
        )
        assert set(info.instructions_sections) == {"Data sources", "Preprocessing"}

    def test_full_capability_with_structured_instructions_round_trips(self):
        """Registering with all four canonical sections produces zero
        missing-section warnings."""
        from fangorn.heartwood.models.dimensions.capability import (
            missing_instruction_sections,
        )

        text = (
            "## Data sources\nX\n## Preprocessing\nY\n## Invocation\nZ\n## Caveats\nW"
        )
        assert missing_instruction_sections(text) == []


class TestCapabilityLineageAcrossRegistrations:
    """Successive registrations of the same capability correlate via name.

    When an analyst retrains a model and re-registers the capability
    with the same ``name``, a new ``WorkspaceObject`` is written with a
    new ``CapabilityInfo`` (new ``endpoint_name``, same lineage). The
    capability axis is how the catalogue answers "show me every version
    of classify_ship_type."
    """

    def test_successive_registrations_overlap(self):
        v1 = Dimensions(
            capability=_minimal_capability(
                name="classify_ship_type",
                endpoint_name="mlops-serve-classify-ship-type-v1",
                model_ref="ws-obj-model-ship-v1",
            ),
        )
        v2 = Dimensions(
            capability=_minimal_capability(
                name="classify_ship_type",
                endpoint_name="mlops-serve-classify-ship-type-v2",
                model_ref="ws-obj-model-ship-v3",
            ),
        )
        assert v1.overlaps(v2) == {"capability": True}

    def test_unrelated_capabilities_do_not_overlap(self):
        ship = Dimensions(capability=_minimal_capability(name="classify_ship_type"))
        weather = Dimensions(capability=_minimal_capability(name="classify_weather"))
        assert ship.overlaps(weather) == {"capability": False}


class _PatchableInfo(DimensionInfo):
    """Test-only dimension exercising the generic mutable-patch mechanism.

    ``apply_mutable_patch`` / ``mutable_fields`` are dimension-agnostic base
    infrastructure (wired to the dataset dimension PATCH endpoint). This local
    double carries both immutable (``count``) and ``Mutable`` (schedule) fields
    so the mechanism can be tested independently of any concrete dimension.
    """

    count: int = 0
    label: str = ""
    cron_schedule: Annotated[str | None, Mutable] = None
    schedule_timezone: Annotated[str, Mutable] = "UTC"
    schedule_enabled: Annotated[bool, Mutable] = False

    def overlaps(self, other: DimensionInfo) -> bool:
        return isinstance(other, _PatchableInfo)

    @property
    def summary(self) -> str:
        return f"patchable({self.count})"


class TestMutableFields:
    """Tests for the Mutable field marker and apply_mutable_patch."""

    def test_mutable_fields_reports_marked_fields(self):
        info = _PatchableInfo()
        assert info.mutable_fields() == {
            "cron_schedule",
            "schedule_timezone",
            "schedule_enabled",
        }

    def test_spatial_has_no_mutable_fields(self):
        info = SpatialInfo()
        assert info.mutable_fields() == set()

    def test_temporal_timestamp_column_is_mutable(self):
        assert TemporalInfo().mutable_fields() == {"timestamp_column"}

    def test_apply_mutable_patch_changes_timestamp_column(self):
        current = TemporalInfo(timestamp_column="ts", timezone="UTC")
        result = current.apply_mutable_patch(TemporalInfo(timestamp_column="seen_at"))

        assert result.timestamp_column == "seen_at"
        assert result.timezone == "UTC"

    def test_apply_mutable_patch_updates_schedule(self):
        current = _PatchableInfo(
            count=3,
            label="Final",
            cron_schedule=None,
            schedule_enabled=False,
        )
        patch = _PatchableInfo(cron_schedule="0 8 * * *", schedule_enabled=True)
        result = current.apply_mutable_patch(patch)

        assert result.cron_schedule == "0 8 * * *"
        assert result.schedule_enabled is True
        assert result.schedule_timezone == "UTC"
        # Immutable fields preserved from current
        assert result.count == 3
        assert result.label == "Final"

    def test_apply_mutable_patch_rejects_immutable_change(self):
        current = _PatchableInfo(count=3, label="a")
        patch = _PatchableInfo(count=5, label="b")

        try:
            current.apply_mutable_patch(patch)
            assert False, "Expected ValueError"
        except ValueError as e:
            msg = str(e)
            assert "count" in msg
            assert "label" in msg
            assert "_PatchableInfo" in msg

    def test_apply_mutable_patch_allows_same_immutable_values(self):
        """Immutable fields that match current values are fine."""
        current = _PatchableInfo(count=3, label="a")
        patch = _PatchableInfo(
            count=3,
            label="a",
            cron_schedule="*/5 * * * *",
        )
        result = current.apply_mutable_patch(patch)
        assert result.cron_schedule == "*/5 * * * *"
        assert result.count == 3

    def test_apply_mutable_patch_can_reset_to_default(self):
        """Mutable fields can be explicitly set back to their default value."""
        current = _PatchableInfo(
            count=3,
            cron_schedule="0 8 * * *",
            schedule_timezone="America/New_York",
            schedule_enabled=True,
        )
        patch = _PatchableInfo(schedule_enabled=False, cron_schedule=None)
        result = current.apply_mutable_patch(patch)
        assert result.schedule_enabled is False
        assert result.cron_schedule is None
        # Unmentioned mutable fields are preserved
        assert result.schedule_timezone == "America/New_York"
        assert result.count == 3

    def test_apply_mutable_patch_ignores_unmentioned_fields(self):
        """Mutable fields not in model_fields_set are left unchanged."""
        current = _PatchableInfo(
            cron_schedule="0 8 * * *",
            schedule_timezone="America/New_York",
            schedule_enabled=True,
        )
        patch = _PatchableInfo(cron_schedule="0 9 * * *")
        result = current.apply_mutable_patch(patch)
        assert result.cron_schedule == "0 9 * * *"
        assert result.schedule_timezone == "America/New_York"
        assert result.schedule_enabled is True


# ---------------------------------------------------------------------------
# TabularInfo
# ---------------------------------------------------------------------------


_COLS = [
    {"name": "OBJECTID", "type": "int64"},
    {"name": "name", "type": "object"},
    {"name": "value", "type": "float64"},
]


class TestTabularInfo:
    def test_summary(self):
        info = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        assert info.summary == "tabular(3 cols, id=OBJECTID)"

    def test_columns_mandatory_identity_optional(self):
        """Tabular requires schema; identity is optional."""
        tab = TabularInfo(columns=_COLS)
        assert tab.identity_column is None
        assert len(tab.columns) > 0
        with pytest.raises(ValueError):
            TabularInfo(identity_column="OBJECTID")

    def test_identity_must_exist_in_declared_columns(self):
        with pytest.raises(ValueError, match="not in columns"):
            TabularInfo(columns=_COLS, identity_column="missing")

    def test_empty_columns_rejected(self):
        """An empty schema is not a tabular claim — whole or absent."""
        with pytest.raises(ValueError):
            TabularInfo(columns=[], identity_column="OBJECTID")

    def test_identity_not_in_single_column_list_rejected(self):
        """The identity-in-columns check runs even for minimal schemas."""
        with pytest.raises(ValueError, match="not in columns"):
            TabularInfo(
                columns=[{"name": "other", "type": "int64"}],
                identity_column="OBJECTID",
            )

    def test_to_hint_round_trips_whole(self):
        """Both fields are hints — the persisted form is never partial."""
        info = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        hint = info.to_hint()
        assert hint.identity_column == "OBJECTID"
        assert hint.columns == _COLS

    def test_identity_is_mutable_columns_are_not(self):
        current = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        patched = current.apply_mutable_patch(
            TabularInfo(columns=_COLS, identity_column="name")
        )
        assert patched.identity_column == "name"
        with pytest.raises(ValueError, match="immutable"):
            current.apply_mutable_patch(
                TabularInfo(
                    columns=[{"name": "other", "type": "int64"}],
                    identity_column="other",
                )
            )

    def test_overlaps_shared_columns(self):
        a = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        b = TabularInfo(
            columns=[{"name": "name", "type": "object"}], identity_column="name"
        )
        assert a.overlaps(b) is True

    def test_overlaps_disjoint_columns(self):
        a = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        b = TabularInfo(
            columns=[{"name": "zzz", "type": "object"}], identity_column="zzz"
        )
        assert a.overlaps(b) is False

    def test_overlaps_other_dimension_type(self):
        info = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        assert info.overlaps(SpatialInfo()) is False

    def test_included_whole_in_dimensions_to_hints(self):
        dims = Dimensions(
            tabular=TabularInfo(columns=_COLS, identity_column="OBJECTID")
        )
        hints = dims.to_hints()
        assert hints.tabular is not None
        assert hints.tabular.identity_column == "OBJECTID"
        assert hints.tabular.columns == _COLS

    def test_surviving_identity(self):
        info = TabularInfo(columns=_COLS, identity_column="OBJECTID")
        assert info.surviving_identity({"OBJECTID", "name"}) == "OBJECTID"
        assert info.surviving_identity({"name"}) is None

    def test_axes_include_tabular(self):
        dims = Dimensions(
            tabular=TabularInfo(columns=_COLS, identity_column="OBJECTID")
        )
        assert "tabular" in dims.axes


class TestStripDegenerateTabular:
    """Dimensions._strip_degenerate_tabular strips tabular when columns are absent."""

    def test_columns_none_strips_tabular(self):
        dims = Dimensions.model_validate({
            "tabular": {"columns": None, "identity_column": "x"}
        })
        assert dims.tabular is None

    def test_empty_columns_strips_tabular(self):
        dims = Dimensions.model_validate({
            "tabular": {"columns": [], "identity_column": "x"}
        })
        assert dims.tabular is None

    def test_no_columns_key_strips_tabular(self):
        dims = Dimensions.model_validate({"tabular": {"identity_column": "x"}})
        assert dims.tabular is None

    def test_valid_columns_without_identity_survives(self):
        dims = Dimensions.model_validate({
            "tabular": {"columns": [{"name": "a", "type": "int"}]}
        })
        assert dims.tabular is not None
        assert dims.tabular.identity_column is None

    def test_valid_columns_with_identity_survives(self):
        dims = Dimensions.model_validate({
            "tabular": {
                "columns": [{"name": "a", "type": "int"}],
                "identity_column": "a",
            }
        })
        assert dims.tabular is not None
        assert dims.tabular.identity_column == "a"


# ---------------------------------------------------------------------------
# propagate_dimensions
# ---------------------------------------------------------------------------


class TestPropagateDimensions:
    def _dims(self) -> Dimensions:
        return Dimensions(
            tabular=TabularInfo(columns=_COLS, identity_column="OBJECTID"),
            spatial=SpatialInfo(
                geometry_column="geometry",
                extent=[0.0, 0.0, 1.0, 1.0],
            ),
            temporal=TemporalInfo(timestamp_column="ts"),
        )

    def test_bindings_survive_when_columns_survive(self):
        out = propagate_dimensions(self._dims(), ["OBJECTID", "name", "geometry", "ts"])
        assert out.spatial.geometry_column == "geometry"
        assert out.temporal.timestamp_column == "ts"

    def test_tabular_never_propagates_as_an_instance(self):
        """The axis re-forms whole at the persist boundary — mid-transform
        there is no complete schema to construct from."""
        out = propagate_dimensions(self._dims(), ["OBJECTID", "geometry", "ts"])
        assert out.tabular is None
        assert out.spatial.geometry_column == "geometry"

    def test_dense_fields_are_dropped(self):
        """Extent is recomputed by storage — never carried."""
        out = propagate_dimensions(self._dims(), ["OBJECTID", "geometry", "ts"])
        assert out.spatial.extent is None

    def test_axis_dropped_when_no_binding_survives(self):
        out = propagate_dimensions(self._dims(), ["OBJECTID", "name"])
        assert out is None

    def test_broken_latlon_pair_drops_spatial_axis(self):
        dims = Dimensions(
            spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
        )
        out = propagate_dimensions(dims, ["lat", "other"])
        assert out is None

    def test_geometry_survives_a_broken_latlon_pair(self):
        """The pair drops atomically but an intact geometry binding stays."""
        dims = Dimensions(
            spatial=SpatialInfo(
                geometry_column="geometry",
                latitude_column="lat",
                longitude_column="lon",
            )
        )
        out = propagate_dimensions(dims, ["geometry", "lat"])
        assert out.spatial.geometry_column == "geometry"
        assert out.spatial.latitude_column is None
        assert out.spatial.longitude_column is None

    def test_a_surviving_coordinate_pair_keeps_its_own_reference_frame(self):
        """Two plain numeric columns carry no declaration of their own.

        Defaulting the frame here would reread a projected easting/northing as
        WGS 84 degrees — the pair survives, so what its numbers mean has to
        survive with it.
        """
        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:3857", latitude_column="lat", longitude_column="lon"
            )
        )
        out = propagate_dimensions(dims, ["lat", "lon"])
        assert out.spatial.crs == "EPSG:3857"

    def test_model_and_capability_never_propagate(self):
        """A transform output is a table — not the trained artifact or
        the registered endpoint."""
        dims = Dimensions(
            spatial=SpatialInfo(geometry_column="geometry"),
            model=ModelInfo(registered_model_name="m", run_id="r-1"),
            capability=_minimal_capability(),
        )
        out = propagate_dimensions(dims, ["geometry", "r-1", "m"])
        assert out.spatial.geometry_column == "geometry"
        assert out.model is None
        assert out.capability is None

    def test_intact_latlon_pair_survives(self):
        dims = Dimensions(
            spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
        )
        out = propagate_dimensions(dims, ["lat", "lon"])
        assert out.spatial.latitude_column == "lat"
        assert out.spatial.longitude_column == "lon"

    def test_none_input_passes_through(self):
        assert propagate_dimensions(None, ["a"]) is None

    def test_nothing_survives_returns_none(self):
        dims = Dimensions(temporal=TemporalInfo(timestamp_column="gone"))
        assert propagate_dimensions(dims, ["other"]) is None


# ---------------------------------------------------------------------------
# Hint vs. ColumnBound marker split
# ---------------------------------------------------------------------------


class _IdentifierOnlyInfo(DimensionInfo):
    """Hypothetical dimension whose string Hint is an identifier, not a column."""

    label: Annotated[str | None, Hint] = None


class _BoundInfo(DimensionInfo):
    """Hypothetical dimension whose Hint field is also column-bound."""

    key_column: Annotated[str | None, Hint, ColumnBound] = None


class TestMarkerSplit:
    def test_string_hint_is_not_a_column_binding(self):
        """A persisted identifier must never survive propagation by
        colliding with an output column of the same name — only
        ColumnBound fields participate in the base propagate()."""
        info = _IdentifierOnlyInfo(label="sklearn")
        assert info.column_bindings() == {}
        assert info.propagate({"sklearn", "other"}) is None

    def test_hint_still_persists_without_column_binding(self):
        """The marker split leaves the hint round-trip untouched."""
        info = _IdentifierOnlyInfo(label="sklearn")
        assert info.has_hint_fields() is True
        assert info.to_hint().label == "sklearn"

    def test_column_bound_hint_participates_in_propagation(self):
        info = _BoundInfo(key_column="k")
        assert info.column_bindings() == {"key_column": "k"}
        assert info.propagate({"k"}).key_column == "k"
        assert info.propagate({"other"}) is None

    def test_model_and_capability_have_no_column_bindings(self):
        """Their base propagate() returns None without an override."""
        model = ModelInfo(framework="sklearn", run_id="r-1")
        capability = _minimal_capability()
        assert model.column_bindings() == {}
        assert capability.column_bindings() == {}
        assert model.propagate({"sklearn", "r-1"}) is None
        assert capability.propagate({"predict_trajectory"}) is None


class TestImageryInfo:
    """The imagery axis describes a picture without duplicating other axes.

    Division of responsibility under test: ``mime_type`` on the WorkspaceObject
    owns encoding, ``SpatialInfo`` owns CRS/coverage, and this axis owns the
    image frame plus the transform that ties the two together.
    """

    def test_vector_imagery_declares_a_pixel_frame_and_view_box(self):
        info = ImageryInfo(
            representation=ImageryRepresentation.VECTOR,
            width_px=800,
            height_px=500,
            view_box=[0.0, 0.0, 800.0, 500.0],
            color_space="sRGB",
        )
        assert info.representation is ImageryRepresentation.VECTOR
        assert info.summary == "imagery(vector, 800x500px)"

    def test_raster_imagery_declares_bands_and_ground_sample_distance(self):
        info = ImageryInfo(
            representation=ImageryRepresentation.RASTER,
            width_px=10980,
            height_px=10980,
            band_count=4,
            resolution_m=10.0,
            color_space="multispectral",
        )
        assert "4band" in info.summary
        assert "10.0m/px" in info.summary

    def test_georeferenced_raster_carries_an_affine_transform(self):
        """The transform is what makes a raster georeferenced, not the extent.

        A bbox says where the image roughly is; the six-coefficient transform
        says which CRS coordinate each pixel maps to.
        """
        info = ImageryInfo(
            representation=ImageryRepresentation.RASTER,
            width_px=100,
            height_px=100,
            image_to_spatial=[500000.0, 10.0, 0.0, 4500000.0, 0.0, -10.0],
        )
        assert "georeferenced" in info.summary

    def test_rejects_raster_only_fields_on_vector_imagery(self):
        """Bands and GSD describe a pixel grid — meaningless for vector.

        Allowing them would let a consumer branch on a value that cannot mean
        anything for the object it is inspecting.
        """
        with pytest.raises(ValueError, match="raster-only fields"):
            ImageryInfo(representation=ImageryRepresentation.VECTOR, band_count=3)
        with pytest.raises(ValueError, match="raster-only fields"):
            ImageryInfo(representation=ImageryRepresentation.VECTOR, resolution_m=10.0)

    @pytest.mark.parametrize(
        ("field", "value"),
        [("width_px", 0), ("height_px", -1), ("band_count", 0)],
    )
    def test_rejects_non_positive_dimensions(self, field: str, value: int):
        with pytest.raises(ValueError, match="must be > 0"):
            ImageryInfo(**{field: value})

    def test_rejects_malformed_view_box_and_transform(self):
        with pytest.raises(ValueError, match="view_box must be"):
            ImageryInfo(view_box=[0.0, 0.0, 800.0])
        with pytest.raises(ValueError, match="width and height must be > 0"):
            ImageryInfo(view_box=[0.0, 0.0, 0.0, 500.0])
        with pytest.raises(ValueError, match="6-coefficient"):
            ImageryInfo(image_to_spatial=[1.0, 2.0, 3.0])

    def test_every_field_survives_to_hint(self):
        """Image geometry is not derivable from the bytes by the catalogue.

        Unlike a spatial extent or tabular statistics, nothing recomputes an
        SVG's view box at the persist boundary — so if these fields did not
        survive ``to_hint()`` into JSONB they would simply be lost.
        """
        info = ImageryInfo(
            representation=ImageryRepresentation.RASTER,
            width_px=256,
            height_px=256,
            view_box=[0.0, 0.0, 256.0, 256.0],
            color_space="sRGB",
            band_count=3,
            resolution_m=30.0,
            image_to_spatial=[0.0, 1.0, 0.0, 0.0, 0.0, -1.0],
        )
        assert info.has_hint_fields() is True
        assert info.to_hint() == info

    def test_never_propagates_through_a_tabular_transform(self):
        """The axis describes rendered bytes, so no column can preserve it."""
        info = ImageryInfo(representation=ImageryRepresentation.VECTOR, width_px=10)
        assert info.propagate({"geometry", "name"}) is None

    def test_overlaps_compares_representation_only(self):
        """Not a geographic/time correlation axis — those live on their own.

        What it answers is "same kind of picture?", so a consumer does not try
        to resample vector geometry or diff an SVG against a GeoTIFF.
        """
        vector = ImageryInfo(representation=ImageryRepresentation.VECTOR)
        raster = ImageryInfo(representation=ImageryRepresentation.RASTER)
        assert vector.overlaps(vector) is True
        assert vector.overlaps(raster) is False
        # Undeclared stays permissive, matching SpatialInfo's unknown extent.
        assert ImageryInfo().overlaps(raster) is True
        assert vector.overlaps(SpatialInfo(crs="EPSG:4326")) is False


class TestDimensionsWithImagery:
    def test_imagery_composes_with_spatial_on_one_object(self):
        """Duncan's target shape: the render carries both axes."""
        dims = Dimensions(
            imagery=ImageryInfo(
                representation=ImageryRepresentation.VECTOR,
                width_px=800,
                height_px=500,
                view_box=[0.0, 0.0, 800.0, 500.0],
                color_space="sRGB",
            ),
            spatial=SpatialInfo(crs="EPSG:4326", extent=[-6.0, 36.0, 3.0, 44.0]),
        )
        assert set(dims.axes) == {"imagery", "spatial"}
        assert "imagery(vector, 800x500px)" in dims.summary
        assert dims.to_hints().imagery == dims.imagery

    def test_object_without_imagery_still_validates(self):
        """The axis is optional — pre-existing rows have no imagery."""
        dims = Dimensions(spatial=SpatialInfo(crs="EPSG:4326"))
        assert dims.imagery is None
        assert "imagery" not in dims.axes
