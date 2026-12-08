"""SDK spatial namespace — roots-geospatial-spatial-analytics pipeline tools.

Maps intuitive SDK calls to the roots-geospatial-spatial-analytics MCP tools that do
statistically rigorous spatial-temporal analysis (KDE, track reconstruction,
corridor geometry, FFT cycle detection, distributional anomaly scoring) —
work that SQL fundamentally cannot do.

Typical pipeline:
  analyze_signal → build_kde → find_hotspots        (density model)
  segment_tracks → tag_visits → extract_corridors    (movement model)
  score_pattern / find_anomalous_entities / score_anomaly  (scoring)
  profile_region / profile_entity / analyze_dwell / detect_cycles  (deep dive)

Dataset references flow as IDs or WorkspaceRef dicts; the Xylem gateway
resolves them into full WorkspaceObjects before the Roots workers see them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)

if TYPE_CHECKING:
    from fangorn.heartwood.models import WorkspaceRef

_SERVER = "roots-geospatial-spatial-analytics"


def _with_columns(
    arguments: dict[str, Any], columns: dict[str, str | None]
) -> dict[str, Any]:
    """Fold caller-supplied column overrides into a tool argument dict.

    The roots tools' own column defaults are inconsistent and ``resolve_col``
    bridges only *case*, not semantics (``LAT`` ≠ ``latitude``), so a mismatched
    dataset raises a hard ``KeyError``. Only non-None overrides are added, so an
    omitted column still falls back to the tool's server-side default.
    """
    for key, value in columns.items():
        if value is not None:
            arguments[key] = value
    return arguments


class SpatialNamespace(SandboxNamespace):
    """SDK spatial.* namespace for the roots-geospatial-spatial-analytics pipeline."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def analyze_signal(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        dimension: str,
        *,
        lat_col: str | None = None,
        lon_col: str | None = None,
        time_col: str | None = None,
        speed_col: str | None = None,
        bearing_col: str | None = None,
        entity_id_col: str | None = None,
    ) -> dict[str, Any]:
        """Characterize a data dimension (run before build_kde to pick kernels/bandwidth).

        Args:
            dataset: Observation dataset to analyze.
            dimension: One of periodicity, spatial, distribution, circular, trend.
            lat_col, lon_col, time_col, speed_col, bearing_col: Column-name
                overrides. Defaults match lowercase ``latitude``/``longitude``/
                ``timestamp``/``speed``/``bearing``; pass the actual names (e.g.
                ``lat_col="LAT"``) for uppercase data or the call fails with a
                KeyError on the missing column.
            entity_id_col: Column identifying each distinct entity. Required for
                the ``trend`` and ``periodicity`` dimensions, which count
                distinct entities per cell over time; ignored by the others.
                There is no default — no name pattern reliably identifies which
                column carries entity identity, and grouping by the wrong one
                returns a confident wrong answer rather than an error.
        """
        arguments = _with_columns(
            {
                "dataset": self._invoker.coerce_ref(dataset),
                "dimension": dimension,
            },
            {
                "lat_col": lat_col,
                "lon_col": lon_col,
                "time_col": time_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
                "entity_id_col": entity_id_col,
            },
        )
        return self._invoker.invoke(f"{_SERVER}_AnalyzeSignal", arguments)

    def build_kde(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        kernels: str = "spatial",
        bandwidth_km: float = 80.0,
        *,
        lat_col: str | None = None,
        lon_col: str | None = None,
        time_col: str | None = None,
        speed_col: str | None = None,
        bearing_col: str | None = None,
        entity_id_col: str | None = None,
    ) -> dict[str, Any]:
        """Build a kernel density estimate — the foundation for hotspots and presence scoring.

        Args:
            dataset: Observation dataset to fit.
            title: Title for the output KDE dataset.
            kernels: Comma-separated kernel specs (spatial, cyclic, decay,
                speed, bearing).
            bandwidth_km: Spatial bandwidth in km.
            lat_col, lon_col, time_col, speed_col, bearing_col: Column-name
                overrides, defaulting to lowercase ``latitude``/``longitude``/
                ``timestamp``/``speed``/``bearing``. Pass the real names for
                data using another convention.
            entity_id_col: Column identifying each distinct entity. Required when
                ``cyclic`` is among the kernels, which counts distinct entities
                per cell over time; ignored otherwise. There is no default — no
                name pattern reliably identifies which column carries entity
                identity, and grouping by the wrong one returns a confident
                wrong answer rather than an error.
        """
        arguments = _with_columns(
            {
                "dataset": self._invoker.coerce_ref(dataset),
                "kernels": kernels,
                "bandwidth_km": bandwidth_km,
                "output_title": title,
            },
            {
                "lat_col": lat_col,
                "lon_col": lon_col,
                "time_col": time_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
                "entity_id_col": entity_id_col,
            },
        )
        return self._invoker.invoke(f"{_SERVER}_BuildKDE", arguments)

    def find_hotspots(
        self,
        kde_dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        query_time: str | None = None,
        min_distance_km: float | None = None,
    ) -> dict[str, Any]:
        """Identify distinct areas of concentrated activity from a fitted KDE.

        Args:
            kde_dataset: A BuildKDE output dataset.
            title: Title for the output hotspots dataset.
            query_time: Evaluate the density at this timestamp, for a KDE with a
                temporal kernel.
            min_distance_km: Minimum separation between peaks. Omit it and the
                separation is derived from the analysis extent (5% of the grid
                width), which is usually right — "distinct clusters" means
                something different across a harbour and across a coastline. Set
                it only to override; it does not affect which parts of the map are
                searched, so peaks at the edge of your data are found either way.
        """
        arguments: dict[str, Any] = {
            "kde_dataset": self._invoker.coerce_ref(kde_dataset),
            "output_title": title,
        }
        if query_time is not None:
            arguments["query_time"] = query_time
        if min_distance_km is not None:
            arguments["min_distance_km"] = min_distance_km
        return self._invoker.invoke(f"{_SERVER}_FindHotspots", arguments)

    def segment_tracks(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        entity_id_col: str,
        title: str,
        gap_minutes: float = 360.0,
        *,
        time_col: str | None = None,
    ) -> dict[str, Any]:
        """Reconstruct individual entity tracks from raw point observations by time gaps.

        Args:
            dataset: Raw observation dataset (e.g. AIS pings).
            entity_id_col: Column identifying each entity (e.g. ``"CRAFT_ID"``,
                ``"MMSI"``). Inspect the dataset first — ``workspace.schema(id)``
                or the handle's repr — to use the real column name.
            title: Name for the output tracks dataset.
            gap_minutes: New track when the gap between pings exceeds this.
            time_col: Timestamp column override. Defaults to lowercase
                ``timestamp``; pass the real name (e.g. ``time_col="TIMESTAMP"``)
                for uppercase AIS-style data or the call fails on the column.
        """
        return self._invoker.invoke(
            f"{_SERVER}_SegmentTracks",
            _with_columns(
                {
                    "dataset": self._invoker.coerce_ref(dataset),
                    "entity_id_col": entity_id_col,
                    "gap_minutes": gap_minutes,
                    "output_title": title,
                },
                {"time_col": time_col},
            ),
        )

    def tag_visits(
        self,
        tracks_dataset: "str | WorkspaceRef | dict[str, Any]",
        hotspots_dataset: "str | WorkspaceRef | dict[str, Any]",
        entity_id_col: str,
        title: str,
        *,
        lat_col: str | None = None,
        lon_col: str | None = None,
        time_col: str | None = None,
    ) -> dict[str, Any]:
        """Tag track observations with hotspot membership (bridges tracks to movement analysis).

        Args:
            tracks_dataset: segment_tracks output.
            hotspots_dataset: find_hotspots output.
            entity_id_col: Entity identifier column (e.g. ``"CRAFT_ID"``).
            title: Name for the output visits dataset.
            lat_col, lon_col, time_col: Column-name overrides. Default to
                lowercase ``latitude``/``longitude``/``timestamp``; pass the real
                names (e.g. ``lat_col="LAT"``) for uppercase AIS-style data or
                the call fails with a "column not found" error.
        """
        return self._invoker.invoke(
            f"{_SERVER}_TagVisits",
            _with_columns(
                {
                    "tracks_dataset": self._invoker.coerce_ref(tracks_dataset),
                    "hotspots_dataset": self._invoker.coerce_ref(hotspots_dataset),
                    "entity_id_col": entity_id_col,
                    "output_title": title,
                },
                {"lat_col": lat_col, "lon_col": lon_col, "time_col": time_col},
            ),
        )

    def extract_corridors(
        self,
        tracks_dataset: "str | WorkspaceRef | dict[str, Any]",
        visits_dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        *,
        lat_col: str | None = None,
        lon_col: str | None = None,
        time_col: str | None = None,
        speed_col: str | None = None,
        bearing_col: str | None = None,
    ) -> dict[str, Any]:
        """Extract dominant traffic corridors (routes) between hotspot pairs.

        Args:
            tracks_dataset: segment_tracks output.
            visits_dataset: tag_visits output.
            title: Name for the output corridors dataset.
            lat_col, lon_col, time_col, speed_col, bearing_col: Column-name
                overrides. Default to lowercase
                ``latitude``/``longitude``/``timestamp``/``speed``/``bearing``;
                pass the real names (e.g. ``lat_col="LAT"``) for uppercase
                AIS-style data or the call fails with a "column not found" error.
        """
        return self._invoker.invoke(
            f"{_SERVER}_ExtractCorridors",
            _with_columns(
                {
                    "tracks_dataset": self._invoker.coerce_ref(tracks_dataset),
                    "visits_dataset": self._invoker.coerce_ref(visits_dataset),
                    "output_title": title,
                },
                {
                    "lat_col": lat_col,
                    "lon_col": lon_col,
                    "time_col": time_col,
                    "speed_col": speed_col,
                    "bearing_col": bearing_col,
                },
            ),
        )

    def analyze_dwell(
        self, visits_dataset: "str | WorkspaceRef | dict[str, Any]"
    ) -> dict[str, Any]:
        """Analyze how long entities remain in each hotspot (dwell-time statistics)."""
        return self._invoker.invoke(
            f"{_SERVER}_AnalyzeDwell",
            {"visits_dataset": self._invoker.coerce_ref(visits_dataset)},
        )

    def build_od_matrix(
        self,
        visits_dataset: "str | WorkspaceRef | dict[str, Any]",
        hotspots_dataset: "str | WorkspaceRef | dict[str, Any]",
    ) -> dict[str, Any]:
        """Build an origin-destination flow matrix and network metrics between hotspots."""
        return self._invoker.invoke(
            f"{_SERVER}_BuildODMatrix",
            {
                "visits_dataset": self._invoker.coerce_ref(visits_dataset),
                "hotspots_dataset": self._invoker.coerce_ref(hotspots_dataset),
            },
        )

    def score_pattern(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        window_start: str,
        window_end: str,
        entity_id_col: str,
        measure: str = "activity",
    ) -> dict[str, Any]:
        """Score whether aggregate traffic in a time window is unusual vs the historical norm.

        Args:
            dataset: Observation dataset (baseline built from ALL of it).
            window_start: Start of the query window (ISO timestamp).
            window_end: End of the query window (ISO timestamp).
            entity_id_col: Entity identifier column.
            measure: One of activity, speed_median, speed_spread,
                bearing_concentration, bearing_bidirectional.
        """
        return self._invoker.invoke(
            f"{_SERVER}_ScorePattern",
            {
                "dataset": self._invoker.coerce_ref(dataset),
                "window_start": window_start,
                "window_end": window_end,
                "entity_id_col": entity_id_col,
                "measure": measure,
            },
        )

    def find_anomalous_entities(
        self,
        visits_dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        tracks_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        top_n: int = 15,
    ) -> dict[str, Any]:
        """Rank entities by behavioral anomaly across the population (primary entity anomaly tool)."""
        arguments: dict[str, Any] = {
            "visits_dataset": self._invoker.coerce_ref(visits_dataset),
            "top_n": top_n,
            "output_title": title,
        }
        if tracks_dataset is not None:
            arguments["tracks_dataset"] = self._invoker.coerce_ref(tracks_dataset)
        return self._invoker.invoke(f"{_SERVER}_FindAnomalousEntities", arguments)

    def score_anomaly(
        self,
        scoring_type: str,
        kde_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        visits_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        hotspots_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        corridors_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        latitudes: str = "",
        longitudes: str = "",
        timestamps: str = "",
        origin: int = 0,
        destination: int = 0,
        observed_hours: float = 0.0,
    ) -> dict[str, Any]:
        """Score presence, destination, or transit-time anomalies at observation/entity level.

        Args:
            scoring_type: One of presence, destination, transit_time.
            kde_dataset: build_kde output (for presence scoring).
            visits_dataset: tag_visits output (for destination scoring).
            hotspots_dataset: find_hotspots output (for destination scoring).
            corridors_dataset: extract_corridors output (for transit_time scoring).
            latitudes: Comma-separated latitudes (presence scoring).
            longitudes: Comma-separated longitudes (presence scoring).
            timestamps: Comma-separated ISO timestamps (presence scoring).
            origin: Origin hotspot index (destination/transit_time scoring).
            destination: Destination hotspot index (destination/transit_time scoring).
            observed_hours: Observed transit hours (transit_time scoring).
        """
        arguments: dict[str, Any] = {
            "scoring_type": scoring_type,
            "latitudes": latitudes,
            "longitudes": longitudes,
            "timestamps": timestamps,
            "origin": origin,
            "destination": destination,
            "observed_hours": observed_hours,
        }
        if kde_dataset is not None:
            arguments["kde_dataset"] = self._invoker.coerce_ref(kde_dataset)
        if visits_dataset is not None:
            arguments["visits_dataset"] = self._invoker.coerce_ref(visits_dataset)
        if hotspots_dataset is not None:
            arguments["hotspots_dataset"] = self._invoker.coerce_ref(hotspots_dataset)
        if corridors_dataset is not None:
            arguments["corridors_dataset"] = self._invoker.coerce_ref(corridors_dataset)
        return self._invoker.invoke(f"{_SERVER}_ScoreAnomaly", arguments)

    def profile_region(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        hotspots_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
        hotspot_index: int = -1,
    ) -> dict[str, Any]:
        """Analyze speed and bearing distributions within a region or a specific hotspot."""
        arguments: dict[str, Any] = {
            "dataset": self._invoker.coerce_ref(dataset),
            "hotspot_index": hotspot_index,
        }
        if hotspots_dataset is not None:
            arguments["hotspots_dataset"] = self._invoker.coerce_ref(hotspots_dataset)
        return self._invoker.invoke(f"{_SERVER}_ProfileRegion", arguments)

    def profile_entity(
        self,
        visits_dataset: "str | WorkspaceRef | dict[str, Any]",
        entity_id: str,
        tracks_dataset: "str | WorkspaceRef | dict[str, Any] | None" = None,
    ) -> dict[str, Any]:
        """Build a comprehensive behavioral profile for one entity (deep dive after ranking)."""
        arguments: dict[str, Any] = {
            "visits_dataset": self._invoker.coerce_ref(visits_dataset),
            "entity_id": entity_id,
        }
        if tracks_dataset is not None:
            arguments["tracks_dataset"] = self._invoker.coerce_ref(tracks_dataset)
        return self._invoker.invoke(f"{_SERVER}_ProfileEntity", arguments)

    def detect_cycles(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        entity_id_col: str,
        signal: str = "activity",
    ) -> dict[str, Any]:
        """Detect repeating temporal patterns in a region via per-cell FFT.

        Args:
            dataset: Observation dataset.
            entity_id_col: Entity identifier column.
            signal: One of activity, speed, bearing, bearing_bidir,
                bearing_reversal.

                ``bearing_reversal`` answers "does traffic periodically turn
                round?" — the tidal-strait pattern. Reach for it rather than
                ``bearing`` or ``bearing_bidir`` for that question: those measure
                how *organised* traffic is (R1 concentration and R2 axial
                alignment) and are blind to which way it is going, so a clean
                reversal leaves both flat. It adds ``cells_undirected``,
                ``cells_without_reversal`` and ``median_reversal_amplitude``;
                read the amplitude for how complete the turn is, because
                ``mean_power_fraction`` saturates near 1.00 for any clean square
                wave however small its swing.
        """
        return self._invoker.invoke(
            f"{_SERVER}_DetectCycles",
            {
                "dataset": self._invoker.coerce_ref(dataset),
                "entity_id_col": entity_id_col,
                "signal": signal,
            },
        )

    # The trajectory-prediction methods below read raw movement observations.
    # Unlike the density/tracks methods above, the six column roles are REQUIRED
    # — there is no default naming convention to fall back on, because no single
    # convention fits the data these tools accept (OMTAD uses CRAFT_ID/LAT/LON,
    # AIS uses mmsi/sog/cog, and arbitrary sources use anything at all). Inspect
    # the dataset schema and pass each role explicitly.

    def detect_route_deviations(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        n_anomalies: int = 5,
        n_steps: int = 3,
        step_offset: int = 6,
        bandwidth_km: float = 5.0,
        eval_interval_hours: float | None = None,
        entity_ids: list[str] | None = None,
        *,
        transition_table: "str | WorkspaceRef | dict[str, Any] | None" = None,
        entity_id_col: str,
        time_col: str,
        lat_col: str,
        lon_col: str,
        speed_col: str,
        bearing_col: str,
    ) -> dict[str, Any]:
        """Find entities whose actual routes deviate from expected behavior.

        The primary tool for "which vessels are deviating from the route others
        take?" — it rolls short-horizon trajectory predictions along each track
        and aggregates the predicted-vs-actual gap into a per-entity deviation
        score, so no pre-built corridors are needed.

        Train/test workflow: call build_transition_table() on historical data
        first, then pass the result as transition_table here to score new data
        against learned patterns. If omitted, learns from the input dataset.

        Args:
            dataset: Movement observations to score (e.g. AIS pings).
            title: Title for the output dataset of top deviating entities.
            n_anomalies: Number of most-anomalous entities to return.
            n_steps: Prediction horizon in steps.
            step_offset: Steps between transitions (6 ≈ 1h at 10-min sampling).
            bandwidth_km: Spatial kernel bandwidth in km.
            eval_interval_hours: Time between evaluation points in hours. Controls
                how frequently along each track the model tests predictions. Use
                shorter intervals (1-2h) for tactical analysis, longer (12-24h)
                for multi-year datasets. If None, uses index-based spacing.
            entity_ids: Score only these entities. The baseline is still learned
                from every entity in the dataset — only scoring is narrowed. Use
                this whenever the question names entities ("has vessel X
                deviated?"): without it the result is a ranking cut to
                n_anomalies, and an entity that does not appear cannot be told
                apart from one that did not deviate.
            transition_table: Optional pre-built transition table from
                build_transition_table(). Enables train/test separation:
                learn patterns from one dataset, detect deviations in another.
            entity_id_col, time_col, lat_col, lon_col, speed_col, bearing_col:
                Required column roles. Inspect the dataset schema first and pass
                the actual name for each — there is no default convention. Any
                naming works (mmsi/sog/cog, vessel/spd/brg, …) as long as each
                role is mapped to the column that holds it.
        """
        arguments = _with_columns(
            {
                "dataset": self._invoker.coerce_ref(dataset),
                "n_anomalies": n_anomalies,
                "n_steps": n_steps,
                "step_offset": step_offset,
                "bandwidth_km": bandwidth_km,
                **(
                    {"eval_interval_hours": eval_interval_hours}
                    if eval_interval_hours is not None
                    else {}
                ),
                **({"entity_ids": entity_ids} if entity_ids else {}),
                **(
                    {
                        "transition_table_dataset": self._invoker.coerce_ref(
                            transition_table
                        )
                    }
                    if transition_table is not None
                    else {}
                ),
                "output_title": title,
            },
            {
                "entity_id_col": entity_id_col,
                "time_col": time_col,
                "lat_col": lat_col,
                "lon_col": lon_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
            },
        )
        return self._invoker.invoke(f"{_SERVER}_DetectRouteDeviations", arguments)

    def build_transition_table(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any]",
        title: str,
        sampling_interval_min: float | None = None,
        step_offset: int = 6,
        bandwidth_km: float = 5.0,
        *,
        entity_id_col: str,
        time_col: str,
        lat_col: str,
        lon_col: str,
        speed_col: str,
        bearing_col: str,
    ) -> dict[str, Any]:
        """Learn typical movement patterns for trajectory prediction.

        The setup step: build once, then call predict_trajectory (or use
        detect_route_deviations, which does this internally). The six column
        roles are required — inspect the dataset schema and pass each one.

        Args:
            dataset: Raw movement observations.
            title: Title for the output transition-table summary dataset.
            sampling_interval_min: Resample interval; auto-detected when None.
            step_offset: Steps between paired positions.
            bandwidth_km: Spatial kernel bandwidth in km.
            entity_id_col, time_col, lat_col, lon_col, speed_col, bearing_col:
                Required column roles. Inspect the dataset schema first and pass
                the actual name for each — there is no default convention. Any
                naming works (mmsi/sog/cog, vessel/spd/brg, …) as long as each
                role is mapped to the column that holds it.
        """
        arguments: dict[str, Any] = {
            "dataset": self._invoker.coerce_ref(dataset),
            "step_offset": step_offset,
            "bandwidth_km": bandwidth_km,
            "output_title": title,
        }
        if sampling_interval_min is not None:
            arguments["sampling_interval_min"] = sampling_interval_min
        _with_columns(
            arguments,
            {
                "entity_id_col": entity_id_col,
                "time_col": time_col,
                "lat_col": lat_col,
                "lon_col": lon_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
            },
        )
        return self._invoker.invoke(f"{_SERVER}_BuildTransitionTable", arguments)

    def predict_trajectory(
        self,
        transition_table_dataset: "str | WorkspaceRef | dict[str, Any]",
        lat: float,
        lon: float,
        speed: float,
        bearing: float,
        title: str,
        n_steps: int = 3,
        n_branches: int = 8,
        mode: str = "diverse",
    ) -> dict[str, Any]:
        """Predict future trajectory branches from a current state.

        Requires a build_transition_table output. Returns predicted paths as
        LineStrings ranked by log-density (confidence).

        Args:
            transition_table_dataset: build_transition_table output.
            lat, lon, speed, bearing: Starting state.
            title: Title for the output dataset.
            n_steps: Number of prediction steps (reliable for ~3-15).
            n_branches: Number of trajectory branches to generate.
            mode: 'diverse' (multi-modal coverage) or 'beam' (most likely path).
        """
        return self._invoker.invoke(
            f"{_SERVER}_PredictTrajectory",
            {
                "transition_table_dataset": self._invoker.coerce_ref(
                    transition_table_dataset
                ),
                "lat": lat,
                "lon": lon,
                "speed": speed,
                "bearing": bearing,
                "n_steps": n_steps,
                "n_branches": n_branches,
                "mode": mode,
                "output_title": title,
            },
        )
