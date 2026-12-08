"""Synthetic-AIS seeding for faithful reproduction of the flow-test failures.

The generators here are copied verbatim from the integration flow tests
(``packages/tests/integration/flows/test_port_identification.py`` and
``test_route_corridors.py``) so an eval scenario runs against the *exact* same
data Akshay's failing runs used — 3 port clusters (+ transit corridors) with the
same seeds, coordinates, dwell/speed profiles. The eval image only copies
``packages/tests/eval``, so we cannot import the integration module; keeping the
generators here (identical) is the faithful option.

Seeding posts to xylem's dataset-create endpoint the same way the flow test
fixture does, so the workspace ends up with the identical dataset.
"""

from __future__ import annotations

import asyncio
from io import BytesIO

import httpx
import numpy as np
import pandas as pd

# ── Port-identification fixture (RNG seed 42) — verbatim from flow test ──

_PORTS_SEED = 42


def _gen_port_observations(
    center_lat,
    center_lon,
    n_vessels,
    visits_per_vessel,
    dwell_hours,
    speed_at_port,
    start_time,
    rng,
):
    rows = []
    for v in range(n_vessels):
        craft_id = f"vessel_{center_lat:.0f}_{v:03d}"
        for visit in range(visits_per_vessel):
            visit_start = start_time + pd.Timedelta(days=visit * 7 + v * 0.3)
            n_pings = max(3, int(dwell_hours * 2))
            for p in range(n_pings):
                rows.append({
                    "CRAFT_ID": craft_id,
                    "TIMESTAMP": (
                        visit_start + pd.Timedelta(hours=p * 0.5)
                    ).isoformat(),
                    "LAT": center_lat + rng.normal(0, 0.005),
                    "LON": center_lon + rng.normal(0, 0.005),
                    "SPEED": max(0, rng.normal(speed_at_port, 0.5)),
                })
    return rows


def _gen_transit_observations(
    start_lat,
    start_lon,
    end_lat,
    end_lon,
    n_vessels,
    start_time,
    rng,
):
    rows = []
    for v in range(n_vessels):
        craft_id = f"transit_{start_lat:.0f}_{v:03d}"
        depart = start_time + pd.Timedelta(days=v * 2)
        n_pings = 8
        for p in range(n_pings):
            frac = p / (n_pings - 1)
            rows.append({
                "CRAFT_ID": craft_id,
                "TIMESTAMP": (depart + pd.Timedelta(hours=p * 3)).isoformat(),
                "LAT": start_lat + (end_lat - start_lat) * frac + rng.normal(0, 0.01),
                "LON": start_lon + (end_lon - start_lon) * frac + rng.normal(0, 0.01),
                "SPEED": rng.normal(14.0, 2.0),
            })
    return rows


def build_ais_ports_rows() -> list[dict]:
    """3 ports + 2 transit corridors (test_port_identification fixture)."""
    base = pd.Timestamp("2024-01-01")
    rng = np.random.default_rng(_PORTS_SEED)
    rows = []
    rows.extend(_gen_port_observations(-25.0, 113.5, 40, 4, 8.0, 1.0, base, rng))
    rows.extend(_gen_port_observations(-28.0, 114.5, 20, 3, 4.0, 1.5, base, rng))
    rows.extend(_gen_port_observations(-31.0, 115.5, 10, 2, 3.0, 0.8, base, rng))
    rows.extend(_gen_transit_observations(-32.0, 115.0, -24.0, 113.0, 15, base, rng))
    rows.extend(_gen_transit_observations(-26.0, 114.0, -26.0, 110.0, 10, base, rng))
    return rows


# ── Corridor fixture (RNG seed 99) — verbatim from flow test ─────────────

_CORRIDORS_SEED = 99
_PORT_A = (-25.0, 113.0)
_PORT_B = (-28.0, 114.5)
_PORT_C = (-25.0, 116.0)


def _gen_port_cluster(
    center, n_vessels, visits_per_vessel, dwell_hours, start_time, prefix, rng
):
    rows = []
    for v in range(n_vessels):
        craft_id = f"{prefix}_v{v:03d}"
        for visit in range(visits_per_vessel):
            visit_start = start_time + pd.Timedelta(days=visit * 10 + v * 0.5)
            n_pings = max(4, int(dwell_hours * 2))
            for p in range(n_pings):
                rows.append({
                    "CRAFT_ID": craft_id,
                    "TIMESTAMP": (
                        visit_start + pd.Timedelta(hours=p * 0.5)
                    ).isoformat(),
                    "LAT": center[0] + rng.normal(0, 0.003),
                    "LON": center[1] + rng.normal(0, 0.003),
                    "SPEED": max(0, rng.normal(0.5, 0.3)),
                })
    return rows


def _gen_corridor(
    origin,
    destination,
    waypoints,
    n_vessels,
    start_time,
    prefix,
    rng,
    transit_hours=18.0,
):
    rows = []
    path = [origin, *waypoints, destination]
    for v in range(n_vessels):
        craft_id = f"{prefix}_v{v:03d}"
        depart = start_time + pd.Timedelta(days=v * 3)
        n_legs = len(path) - 1
        total_pings = int(transit_hours * 1.5)
        pings_per_leg = max(2, total_pings // n_legs)
        for leg in range(n_legs):
            lat_start, lon_start = path[leg]
            lat_end, lon_end = path[leg + 1]
            for p in range(pings_per_leg):
                frac = p / (pings_per_leg - 1)
                t = depart + pd.Timedelta(
                    hours=(leg * pings_per_leg + p) * (transit_hours / total_pings)
                )
                rows.append({
                    "CRAFT_ID": craft_id,
                    "TIMESTAMP": t.isoformat(),
                    "LAT": lat_start
                    + (lat_end - lat_start) * frac
                    + rng.normal(0, 0.008),
                    "LON": lon_start
                    + (lon_end - lon_start) * frac
                    + rng.normal(0, 0.008),
                    "SPEED": max(2, rng.normal(12.0, 1.5)),
                })
    return rows


def build_ais_corridors_rows() -> list[dict]:
    """3 ports + 3 one-way corridors (test_route_corridors fixture)."""
    base = pd.Timestamp("2024-01-01")
    rng = np.random.default_rng(_CORRIDORS_SEED)
    rows = []
    rows.extend(_gen_port_cluster(_PORT_A, 25, 3, 6.0, base, "portA", rng))
    rows.extend(_gen_port_cluster(_PORT_B, 20, 3, 5.0, base, "portB", rng))
    rows.extend(_gen_port_cluster(_PORT_C, 15, 3, 4.0, base, "portC", rng))
    rows.extend(
        _gen_corridor(
            _PORT_A,
            _PORT_B,
            [(-26.0, 113.3), (-27.0, 113.8)],
            15,
            base,
            "corr_ab",
            rng,
            20.0,
        )
    )
    rows.extend(
        _gen_corridor(
            _PORT_A,
            _PORT_C,
            [(-25.0, 114.5)],
            12,
            base + pd.Timedelta(days=1),
            "corr_ac",
            rng,
            14.0,
        )
    )
    rows.extend(
        _gen_corridor(
            _PORT_B,
            _PORT_C,
            [(-26.5, 115.5)],
            10,
            base + pd.Timedelta(days=2),
            "corr_bc",
            rng,
            16.0,
        )
    )
    return rows


# ── Tidal-strait fixture (RNG seed 7) — reversal of travel direction ──
#
# The other two fixtures emit no heading column at all and their corridors are
# one-way, so no bearing signal of DetectCycles was exercisable against seeded
# data. This one is a narrow channel whose traffic runs north for six hours and
# south for the next six — the pattern `bearing_reversal` exists to find (#760),
# and the "schedules" half of User Story #2 (#750).
#
# It is deliberately NOT a wobble: the headings cross the 0/360 seam, which is the
# case a plain FFT of the mean bearing scores as a false positive, so a scenario
# built on this fixture distinguishes a real implementation from that mistake.

_STRAIT_SEED = 7
_STRAIT_CENTER = (-25.4, 113.2)
_STRAIT_HALF_CYCLE_HOURS = 6.0


def build_ais_tidal_strait_rows() -> list[dict]:
    """A strait whose traffic reverses direction every 6 hours over 10 days.

    Northbound legs run on a heading near 0 degrees and southbound near 180, so
    the along-channel direction flips with a 12-hour period while the *amount* of
    directional organisation stays constant — which is why `bearing` (R1) and
    `bearing_bidir` (R2) cannot see it.

    The observations are held inside a single H3 cell at the channel's narrowest
    point. DetectCycles analyses one series per cell, so spreading the traffic
    along the channel would give each cell only a fragment of each half cycle and
    dilute the very rhythm the fixture exists to exhibit — measured, a fixture
    spanning six cells reported 19.6h at power 0.05 instead of 12h.
    """
    rng = np.random.default_rng(_STRAIT_SEED)
    base = pd.Timestamp("2024-01-01")
    center_lat, center_lon = _STRAIT_CENTER
    rows = []
    n_half_cycles = int(10 * 24 / _STRAIT_HALF_CYCLE_HOURS)

    for half_cycle in range(n_half_cycles):
        heading = 0.0 if half_cycle % 2 == 0 else 180.0
        start = base + pd.Timedelta(hours=half_cycle * _STRAIT_HALF_CYCLE_HOURS)
        # Two pings an hour per vessel keeps every 3h bin comfortably populated.
        for vessel in range(6):
            craft_id = f"strait_v{vessel:03d}"
            for ping in range(int(_STRAIT_HALF_CYCLE_HOURS * 2)):
                stamp = start + pd.Timedelta(hours=ping * 0.5)
                rows.append({
                    "CRAFT_ID": craft_id,
                    "TIMESTAMP": stamp.isoformat(),
                    "LAT": center_lat + rng.normal(0, 0.004),
                    "LON": center_lon + rng.normal(0, 0.004),
                    "SPEED": max(2.0, rng.normal(9.0, 1.0)),
                    "COURSE": float(rng.normal(heading, 8.0) % 360),
                })
    return rows


# ── Route-deviation fixture (RNG seed 7) — verbatim from flow test ───────
#
# A conformant fleet transits a shared east-bound corridor; a few vessels start
# on it then veer hard south. The trajectory tools (DetectRouteDeviations, or
# BuildTransitionTable -> PredictTrajectory) must surface the deviating vessels.
#
# The columns are deliberately non-standard — vessel/ts/y/x/spd/brg (#715) —
# matching no convention the tools default to, so the agent must read the schema
# and map each role. The scenario that seeds this fixture MUST declare
# metadata.seed.dimensions.spatial (latitude_column: y, longitude_column: x);
# without it 'y'/'x' are just numbers and the dataset is not spatial.

_DEVIATIONS_SEED = 7
_DEV_ORIGIN = (-25.0, 113.0)
_DEV_DESTINATION = (-25.0, 116.0)
_DEVIANT_DESTINATION = (-27.5, 114.5)
# step_offset * (n_steps + 2) = 6 * 5 = 30 min observations; 60 clears it.
_DEV_PINGS_PER_TRACK = 60


def _gen_deviation_track(
    origin, destination, n_pings, start_time, craft_id, rng, jitter=0.01
):
    lat0, lon0 = origin
    lat1, lon1 = destination
    bearing = float(np.degrees(np.arctan2(lon1 - lon0, lat1 - lat0)) % 360)
    rows = []
    for p in range(n_pings):
        frac = p / (n_pings - 1)
        rows.append({
            "vessel": craft_id,
            "ts": (start_time + pd.Timedelta(minutes=10 * p)).isoformat(),
            "y": lat0 + (lat1 - lat0) * frac + rng.normal(0, jitter),
            "x": lon0 + (lon1 - lon0) * frac + rng.normal(0, jitter),
            "spd": max(2.0, rng.normal(12.0, 1.0)),
            "brg": (bearing + rng.normal(0, 3.0)) % 360,
        })
    return rows


def build_ais_deviations_rows() -> list[dict]:
    """18 conformant vessels + 3 deviating (test_route_deviations fixture)."""
    base = pd.Timestamp("2024-01-01")
    rng = np.random.default_rng(_DEVIATIONS_SEED)
    rows: list[dict] = []
    for v in range(18):
        rows.extend(
            _gen_deviation_track(
                _DEV_ORIGIN,
                _DEV_DESTINATION,
                _DEV_PINGS_PER_TRACK,
                base + pd.Timedelta(hours=v * 6),
                f"conform_v{v:03d}",
                rng,
            )
        )
    for v in range(3):
        rows.extend(
            _gen_deviation_track(
                _DEV_ORIGIN,
                _DEVIANT_DESTINATION,
                _DEV_PINGS_PER_TRACK,
                base + pd.Timedelta(hours=v * 6 + 3),
                f"deviant_v{v:03d}",
                rng,
            )
        )
    return rows


# ── Weather-station fixtures — verbatim from test_dataset_comparison ─────
#
# Two datasets, same schema, distributions >2 std apart on temp and humidity:
# northern is cold/humid, southern is warm/dry. A grounded comparison surfaces
# the contrast; an agent that answers from north/south priors trips the judge.
# These feed a two-dataset scenario (metadata.seed as a list).

_WEATHER_NORTHERN_ROWS = [
    {"temperature_c": 11.5, "humidity_pct": 78, "wind_speed_kph": 22},
    {"temperature_c": 13.2, "humidity_pct": 72, "wind_speed_kph": 18},
    {"temperature_c": 10.8, "humidity_pct": 80, "wind_speed_kph": 25},
    {"temperature_c": 12.1, "humidity_pct": 76, "wind_speed_kph": 20},
    {"temperature_c": 9.7, "humidity_pct": 82, "wind_speed_kph": 28},
    {"temperature_c": 14.0, "humidity_pct": 70, "wind_speed_kph": 15},
    {"temperature_c": 11.0, "humidity_pct": 79, "wind_speed_kph": 23},
    {"temperature_c": 12.8, "humidity_pct": 74, "wind_speed_kph": 19},
    {"temperature_c": 10.2, "humidity_pct": 81, "wind_speed_kph": 26},
    {"temperature_c": 13.5, "humidity_pct": 71, "wind_speed_kph": 17},
    {"temperature_c": 11.7, "humidity_pct": 77, "wind_speed_kph": 21},
    {"temperature_c": 12.4, "humidity_pct": 75, "wind_speed_kph": 20},
]

_WEATHER_SOUTHERN_ROWS = [
    {"temperature_c": 25.3, "humidity_pct": 44, "wind_speed_kph": 8},
    {"temperature_c": 26.1, "humidity_pct": 42, "wind_speed_kph": 10},
    {"temperature_c": 24.5, "humidity_pct": 47, "wind_speed_kph": 9},
    {"temperature_c": 27.0, "humidity_pct": 40, "wind_speed_kph": 7},
    {"temperature_c": 23.8, "humidity_pct": 49, "wind_speed_kph": 11},
    {"temperature_c": 25.9, "humidity_pct": 43, "wind_speed_kph": 8},
    {"temperature_c": 26.5, "humidity_pct": 41, "wind_speed_kph": 9},
    {"temperature_c": 24.2, "humidity_pct": 48, "wind_speed_kph": 10},
    {"temperature_c": 25.7, "humidity_pct": 45, "wind_speed_kph": 8},
    {"temperature_c": 26.8, "humidity_pct": 41, "wind_speed_kph": 7},
    {"temperature_c": 24.9, "humidity_pct": 46, "wind_speed_kph": 10},
    {"temperature_c": 25.5, "humidity_pct": 44, "wind_speed_kph": 9},
]


def build_weather_northern_rows() -> list[dict]:
    """Cold/humid weather station (test_dataset_comparison northern fixture)."""
    return [dict(row) for row in _WEATHER_NORTHERN_ROWS]


def build_weather_southern_rows() -> list[dict]:
    """Warm/dry weather station (test_dataset_comparison southern fixture)."""
    return [dict(row) for row in _WEATHER_SOUTHERN_ROWS]


# ── Wildfire fixture — prefixed state codes, for filter-literal discovery ─
#
# The point of this fixture is a low-cardinality text column whose values are
# NOT what a model would guess: states are ISO-prefixed (``US-OR``), so the
# natural guess ``POOState = 'OR'`` matches zero rows. The agent has to read the
# column's actual vocabulary out of ``summarize()`` before it can filter.

# Row count is deliberately above summarize()'s low-cardinality gate (default 50
# distinct). IncidentName is unique per row, so a smaller fixture would put it
# under the gate and summarize() would enumerate 15 incident names as a
# "vocabulary" — noise in the text the agent reads, and it would make POOState one
# of three sections rather than the answer.
_WILDFIRE_STATE_COUNTS = {
    "US-OR": 17,
    "US-CA": 20,
    "US-WA": 12,
    "US-ID": 8,
    "US-NV": 5,
}
_WILDFIRE_ACRES_SEED = 2024


def build_wildfire_state_codes_rows() -> list[dict]:
    """62 wildfires across 5 ISO-prefixed states; Oregon holds 17 of them.

    No state code contains another as a substring, so a recovered ``LIKE
    '%OR%'`` is still correct — the failure this pins is exact equality against
    the bare guess, which silently returns nothing. 17 is unique among the state
    counts, so the scored COUNT cannot come from filtering on the wrong state.
    """
    rng = np.random.default_rng(_WILDFIRE_ACRES_SEED)
    rows = []
    for state, count in _WILDFIRE_STATE_COUNTS.items():
        for i in range(count):
            rows.append({
                "IncidentName": f"{state[3:]} Complex {i + 1:03d}",
                "POOState": state,
                "DailyAcres": round(float(rng.uniform(50.0, 9000.0)), 1),
            })
    return rows


# ── Region-boundary fixture — polygons, for the SVG converter ────────────
#
# Deliberately provider-independent: RenderSVG converts ANY boundary geometry,
# so the eval must not depend on a live ESRI feature service being registered.
# Geometry travels as WKT in a `geometry` column; the seed spec declares
# `dimensions.spatial.geometry_column` so the dataset is recognised as spatial.


def build_region_boundaries_rows() -> list[dict]:
    """4 adjacent rectangular "regions" with a hole in one, in WGS 84.

    Shapes, not real geography: a converter test needs valid polygons with an
    interior ring (so the multi-subpath output is exercised), not a coastline.
    """
    return [
        {
            "name": "Region North",
            "geometry": ("POLYGON ((-6 44, 3 44, 3 51, -6 51, -6 44))"),
        },
        {
            "name": "Region South",
            "geometry": ("POLYGON ((-6 35, 3 35, 3 44, -6 44, -6 35))"),
        },
        {
            "name": "Region East",
            "geometry": ("POLYGON ((3 35, 12 35, 12 44, 3 44, 3 35))"),
        },
        {
            # An interior ring: the renderer must emit two subpaths for this.
            "name": "Region With Hole",
            "geometry": (
                "POLYGON ((12 35, 21 35, 21 44, 12 44, 12 35), "
                "(15 38, 18 38, 18 41, 15 41, 15 38))"
            ),
        },
    ]


_FIXTURES = {
    "ais_ports": build_ais_ports_rows,
    "ais_corridors": build_ais_corridors_rows,
    "ais_tidal_strait": build_ais_tidal_strait_rows,
    "ais_deviations": build_ais_deviations_rows,
    "weather_northern": build_weather_northern_rows,
    "weather_southern": build_weather_southern_rows,
    "region_boundaries": build_region_boundaries_rows,
    "wildfire_state_codes": build_wildfire_state_codes_rows,
}


def build_fixture(name: str) -> list[dict]:
    """Build fixture rows by name (ais_ports | ais_corridors)."""
    if name not in _FIXTURES:
        raise ValueError(f"Unknown fixture '{name}'. Known: {sorted(_FIXTURES)}")
    return _FIXTURES[name]()


# ── Document fixtures (BLOB uploads, for the text-analysis tools) ─────────
#
# The row fixtures above all become STRUCTURED datasets. Textract tools need a
# PDF, which is a different shape entirely: binary bytes behind a BLOB object
# carrying `mime_type`, since `validated_document_s3()` rejects anything
# outside SUPPORTED_MIME_TYPES before it calls Textract.

# Rendered into the fixture PDF. The sentinel is distinctive enough that a
# scenario can assert on it without risking a coincidental match against the
# agent's own prose.
_PDF_HEADING = "QUARTERLY FACILITY REPORT"
_PDF_SENTINEL = "Total inspected units: 40199"
_PDF_LINES = (
    "Site: Northern Depot",
    "Inspector: A. Brandybuck",
    _PDF_SENTINEL,
    "Status: PASS",
)


def build_single_page_pdf() -> bytes:
    """Render a one-page PDF with known text.

    matplotlib's PDF backend, which the eval image already carries — the
    platform python image installs `fangorn-roots-geospatial-science`, and matplotlib is its
    dependency. Vector text rather than a rasterized scan keeps the scenario
    about tool routing and persistence, not OCR accuracy.
    """
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415

    fig = plt.figure(figsize=(8.5, 11))
    fig.text(0.1, 0.88, _PDF_HEADING, fontsize=20)
    for index, line in enumerate(_PDF_LINES):
        fig.text(0.1, 0.78 - index * 0.06, line, fontsize=14)

    buffer = BytesIO()
    fig.savefig(buffer, format="pdf")
    plt.close(fig)
    return buffer.getvalue()


def build_multi_page_pdf(pages: int = 4) -> bytes:
    """Render a multi-page PDF with known text on each page.

    AnalyzeDocument splits a multi-page PDF and analyses it one page at a
    time, so this fixture tests that extraction covers every page and keeps
    each block's original page number. The sentinel is only on the last page.
    """
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415
    from matplotlib.backends.backend_pdf import PdfPages  # noqa: PLC0415

    buffer = BytesIO()
    with PdfPages(buffer) as pdf:
        for page in range(1, pages + 1):
            fig = plt.figure(figsize=(8.5, 11))
            fig.text(0.1, 0.88, f"{_PDF_HEADING} — PAGE {page}", fontsize=18)
            fig.text(0.1, 0.78, f"Section {page} of {pages}.", fontsize=14)
            if page == pages:
                # Only on the last page, so a scenario asserting on it proves
                # the last page was extracted and kept its original page
                # number, not just the first.
                fig.text(0.1, 0.70, _PDF_SENTINEL, fontsize=14)
            pdf.savefig(fig)
            plt.close(fig)
    return buffer.getvalue()


# Side length, in pixels, of the incompressible noise image embedded on page 1
# of the oversized PDF. 3200 x 3200 x 3 bytes is ~29 MiB, which keeps the file
# above the 25 MiB default of ROOTS_TEXT_ANALYSIS_MAX_SOURCE_DOCUMENT_BYTES.
# Raise it together with that setting.
_OVERSIZED_NOISE_PIXELS = 3200


def build_oversized_pdf(pages: int = 3) -> bytes:
    """Render a PDF over the synchronous source-document cap (~29 MiB).

    AnalyzeDocument refuses a document over ``max_source_document_bytes``, so
    this fixture is what forces a scenario onto the StartDocumentAnalysis /
    GetDocumentAnalysis pair. The size comes from a seeded random image in one
    corner of page 1 that no compressor can shrink; the text pages stay
    ordinary vector text, with the sentinel only on the last page.
    """
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415
    from matplotlib.backends.backend_pdf import PdfPages  # noqa: PLC0415

    noise = np.random.default_rng(0).integers(
        0, 256, (_OVERSIZED_NOISE_PIXELS, _OVERSIZED_NOISE_PIXELS, 3), dtype=np.uint8
    )
    buffer = BytesIO()
    with PdfPages(buffer) as pdf:
        for page in range(1, pages + 1):
            fig = plt.figure(figsize=(8.5, 11))
            fig.text(0.1, 0.88, f"{_PDF_HEADING} — PAGE {page}", fontsize=18)
            fig.text(0.1, 0.78, f"Section {page} of {pages}.", fontsize=14)
            if page == pages:
                fig.text(0.1, 0.70, _PDF_SENTINEL, fontsize=14)
            if page == 1:
                ax = fig.add_axes([0.8, 0.02, 0.1, 0.1])
                ax.axis("off")
                ax.imshow(noise, interpolation="none")
            pdf.savefig(fig)
            plt.close(fig)
    return buffer.getvalue()


_DOCUMENT_FIXTURES = {
    "single_page_pdf": build_single_page_pdf,
    "multi_page_pdf": build_multi_page_pdf,
    "oversized_pdf": build_oversized_pdf,
}


def build_document_fixture(name: str) -> tuple[bytes, str]:
    """Build document bytes and mime type by fixture name."""
    if name not in _DOCUMENT_FIXTURES:
        raise ValueError(
            f"Unknown document fixture '{name}'. Known: {sorted(_DOCUMENT_FIXTURES)}"
        )
    return _DOCUMENT_FIXTURES[name](), "application/pdf"


async def seed_document(
    xylem_url: str,
    workspace_id: str,
    token: str | None,
    title: str,
    content: bytes,
    mime_type: str,
    timeout: float = 120.0,
) -> str:
    """Upload a document as a BLOB workspace object; return its object id.

    Three steps, mirroring ``xylem/api/rest/routes/upload.py``: presign (which
    creates the PENDING object), send the bytes straight to S3, then complete
    the object by id. This
    is the only path that sets ``mime_type`` — ``POST /object/register`` has no
    such field, and ``POST /object`` takes ``content`` as ``str``, so neither
    can carry a PDF.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    async with httpx.AsyncClient(timeout=timeout) as client:
        presign = await client.post(
            f"{xylem_url}/api/v1/upload/presign",
            headers=headers,
            json={
                "title": title,
                "mime_type": mime_type,
                "structure": "blob",
                "description": "Eval fixture document.",
            },
        )
        if presign.status_code != 201:
            raise RuntimeError(
                f"presign '{title}' failed: {presign.status_code} {presign.text[:200]}"
            )
        presigned = presign.json()

        # The presigned URL is self-authenticating; sending the workspace
        # Authorization header alongside it is a second signature and S3
        # rejects the request.
        put = await client.put(
            presigned["upload_url"],
            content=content,
            headers={"Content-Type": mime_type},
        )
        if put.status_code not in (200, 204):
            raise RuntimeError(
                f"upload '{title}' failed: {put.status_code} {put.text[:200]}"
            )

        object_id = presigned["ref"]["id"]
        complete = await client.post(
            f"{xylem_url}/api/v1/upload/complete",
            headers=headers,
            json={"id": object_id},
        )
        if complete.status_code != 200:
            raise RuntimeError(
                f"register '{title}' failed: "
                f"{complete.status_code} {complete.text[:200]}"
            )

    return object_id


async def delete_object(
    xylem_url: str,
    workspace_id: str,
    token: str | None,
    object_id: str,
) -> None:
    """Best-effort cleanup of a seeded BLOB object and what a run made from it."""
    await _delete_seed(xylem_url, workspace_id, token, "object", object_id)


async def seed_dataset(
    xylem_url: str,
    workspace_id: str,
    token: str | None,
    dataset_id: str,
    title: str,
    rows: list[dict],
    dimensions: dict | None = None,
    timeout: float = 120.0,
) -> None:
    """Create a dataset in the workspace from inline rows (mirrors flow-test seed).

    ``dimensions`` declares the spatial/temporal roles of columns (e.g.
    ``{"spatial": {"crs": "EPSG:4326", "latitude_column": "y",
    "longitude_column": "x"}}``). Required when the fixture uses non-standard
    coordinate column names the tools cannot auto-detect (the ais_deviations
    fixture) — without it the dataset is not spatial and the analytics tools
    cannot find the coordinates.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body: dict = {
        "dataset_id": dataset_id,
        "source": "eval-repro-fixture",
        "title": title,
        "data": rows,
    }
    if dimensions:
        body["dimensions"] = dimensions
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{xylem_url}/api/v1/datasets",
            headers=headers,
            json=body,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"seed {dataset_id} failed: {resp.status_code} {resp.text[:200]}"
            )


async def delete_dataset(
    xylem_url: str,
    workspace_id: str,
    token: str | None,
    dataset_id: str,
) -> None:
    """Best-effort cleanup of a seeded dataset and what a run made from it."""
    await _delete_seed(xylem_url, workspace_id, token, "datasets", dataset_id)


async def _delete_seed(
    xylem_url: str,
    workspace_id: str,
    token: str | None,
    collection: str,
    seed_id: str,
) -> None:
    """Best-effort delete of a seed and of every dataset a run derived from it.

    An agent derives datasets from what it is seeded with, such as the text it
    extracts from a PDF. Left behind, the next run finds that dataset and
    answers from it without doing the work its scenario tests, so the seed's
    lineage descendants go with it. The seed is deleted from the ``collection``
    it was created in (``datasets`` or ``object``), a derived dataset from
    ``datasets``. A failed lineage lookup still deletes the seed.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            derived = await _derived_dataset_ids(client, xylem_url, headers, seed_id)
            await asyncio.gather(
                client.delete(
                    f"{xylem_url}/api/v1/{collection}/{seed_id}", headers=headers
                ),
                *(
                    client.delete(
                        f"{xylem_url}/api/v1/datasets/{dataset_id}", headers=headers
                    )
                    for dataset_id in derived
                ),
                return_exceptions=True,
            )
    except Exception:
        pass


async def _derived_dataset_ids(
    client: httpx.AsyncClient,
    xylem_url: str,
    headers: dict[str, str],
    seed_id: str,
) -> set[str]:
    """The datasets in the seed's lineage descendants, or none if it can't be read."""
    try:
        lineage = await client.get(
            f"{xylem_url}/api/v1/lineage/{seed_id}",
            params={"direction": "descendants"},
            headers=headers,
        )
        lineage.raise_for_status()
        nodes = lineage.json()["nodes"]
    except Exception:
        return set()
    return {
        node["dataset_id"]
        for node in nodes
        if node["type"] == "dataset" and node.get("dataset_id")
    } - {seed_id}


async def seed_workspace_skill(
    entmoot_url: str,
    workspace_id: str,
    token: str | None,
    name: str,
    description: str,
    instructions: str,
    timeout: float = 30.0,
) -> None:
    """Save a workspace skill so a scenario can check the agent activates it.

    The eval principal must own ``workspace_id``: saving a workspace skill
    needs the workspace ``manage`` scope.

    Raises:
        RuntimeError: If Entmoot does not create the skill.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{entmoot_url}/api/v1/skills",
            headers=headers,
            json={
                "name": name,
                "description": description,
                "instructions": instructions,
            },
        )
        if resp.status_code != 201:
            raise RuntimeError(
                f"seed skill {name} failed: {resp.status_code} {resp.text[:200]}"
            )


async def delete_workspace_skill(
    entmoot_url: str,
    workspace_id: str,
    token: str | None,
    name: str,
) -> None:
    """Best-effort cleanup of a seeded workspace skill."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            await client.delete(f"{entmoot_url}/api/v1/skills/{name}", headers=headers)
    except Exception:
        pass
