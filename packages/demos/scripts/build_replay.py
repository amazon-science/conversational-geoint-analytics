"""Build replay parquet for a demo scenario from processed AIS parquet.

One builder for every user story. Scenarios differ only in the arguments passed —
there is deliberately no story name anywhere in this file.

What it does
------------
1. Selects a slice of the source data (vessel types, years, bounding box, dates).
2. Maps source time onto wall-clock time, so the data reads as recent traffic.
3. Splits the slice at ``--split-at`` into a *head* and a *tail*.
4. Optionally applies a known modification to the tail.
5. Writes both segments plus a manifest.

The head is everything up to the demo start: settled history, published during
preparation. The tail is everything after it, published progressively by the feed
script as its timestamps pass.

Append-only, always
-------------------
Nothing is ever rewritten. The tail covers a period *after* the head, so
publishing it adds new observations rather than restating old ones — which is the
only thing a real feed does. An earlier version of this toolchain swapped one
version of a past window for another; that changed the historical record, so a
query run before the swap and after it would disagree about the same period.

This is why a scenario whose alert depends on an aggregate over a long window
must express that window as *the most recent N days present in the data* rather
than as wall-clock now minus N days. Real-time drip adds a few minutes of
observations to a 28-day window, which cannot move an aggregate; but it does move
the newest end of the data, so a window anchored to ``max(timestamp)`` turns over
as the tail arrives. Set the delivery rate on the feed script to control how fast
that happens.

Timestamps are shifted, not scaled, unless ``--speed`` is given. Scaling breaks
anything expressed in real-world units: a four-hour gap stops being four hours,
and hour-of-day structure stops being hour-of-day. Prefer accelerating *delivery*
on the feed script over compressing the timestamps here.

Usage:
    python build_replay.py --input data/omtad/processed --output data/replay \\
        --identities packages/demos/identities/pilbara-tankers.json \\
        --vessel-types tanker --years 2018 \\
        --source-start 2018-11-01 --source-end 2018-12-01 \\
        --split-at 2018-11-29T09:54:54Z
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

EARTH_RADIUS_KM = 6371.0088

# OMTAD vessel_type partition -> AIS ship_type label.
SHIP_TYPES = {
    "cargo": "Cargo",
    "unknown": "Unknown",
    "tanker": "Tanker",
    "passenger": "Passenger",
    "fishing": "Fishing",
}

# Which summary statistic each modification is expected to move. A count metric
# cannot see a bearing rotation or a speed rescale, and comparing one against the
# other reports a real change as "did not apply".
METRIC_FOR_MODIFY: dict[str, tuple[str, str, bool]] = {
    "none": ("zone_per_day", "zone observations/day", False),
    "local_suppression": ("zone_per_day", "zone observations/day", False),
    "volume": ("rows_per_day", "area observations/day", False),
    "bearing": ("mean_bearing_moving", "mean bearing of moving vessels (deg)", True),
    "speed": ("median_sog_moving", "median speed of moving vessels (kn)", False),
}


def _hash(value: str) -> int:
    return int(hashlib.sha256(value.encode()).hexdigest()[:8], 16)


class Identities:
    """Vessel identity assignment.

    With a pool, identifiers are synthesised: the mapping is a pure function of
    the source id and the pool, so it is stable across runs and machines. Changing
    a pool changes every MMSI and name it produces, which will invalidate any
    runbook that names a specific vessel.

    Without a pool (``--identities`` omitted) the source identifiers pass through
    unchanged. Use that when the source already carries real public identifiers
    worth keeping — a documented fixture that names a vessel is easier to trust
    when the identifier is the real one.
    """

    def __init__(self, path: Path | None) -> None:
        if path is None:
            self.names = None
            self.destinations = None
            self.mmsi_prefix = ""
            return
        data = json.loads(path.read_text())
        self.names: list[str] = data["names"]
        self.destinations: list[str] = data["destinations"]
        self.mmsi_prefix: str = data.get("mmsi_prefix", "503")
        if not self.names or not self.destinations:
            raise ValueError(f"{path} must define non-empty names and destinations")

    @property
    def passthrough(self) -> bool:
        return self.names is None

    def mmsi(self, craft_id: str) -> str:
        if self.passthrough:
            return str(craft_id)
        return f"{self.mmsi_prefix}{_hash(craft_id) % 1_000_000:06d}"

    def name(self, craft_id: str) -> str:
        if self.passthrough:
            return f"MMSI {craft_id}"
        return self.names[_hash(craft_id) % len(self.names)]

    def destination(self, craft_id: str) -> str:
        if self.passthrough:
            return "UNKNOWN"
        return self.destinations[_hash(craft_id + "dest") % len(self.destinations)]


def speed_to_nav_status(speed: float) -> str:
    """Derive an AIS navigational status from speed over ground."""
    if speed < 0.5:
        return "at anchor"
    if speed < 2.0:
        return "moored"
    return "under way using engine"


def haversine_km(
    lat1: np.ndarray, lon1: np.ndarray, lat2: float, lon2: float
) -> np.ndarray:
    """Great-circle distance from each (lat1, lon1) to a single (lat2, lon2)."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    a = (
        np.sin((p2 - p1) / 2) ** 2
        + np.cos(p1)
        * np.cos(p2)
        * np.sin((np.radians(lon2) - np.radians(lon1)) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(a))


def parse_iso(value: str) -> datetime:
    """Parse an ISO 8601 timestamp, defaulting to UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def load_source(
    input_dir: Path,
    *,
    vessel_types: list[str] | None,
    years: list[int] | None,
    bbox: tuple[float, float, float, float] | None,
    source_start: datetime | None,
    source_end: datetime | None,
) -> pd.DataFrame:
    """Read the hive-partitioned source parquet and apply every filter.

    Args:
        input_dir: Root of the processed parquet tree.
        vessel_types: Partition values to include, or None for all.
        years: Partition years to include, or None for all.
        bbox: (min_lat, min_lon, max_lat, max_lon) filter, or None.
        source_start: Inclusive lower bound on source time, or None.
        source_end: Exclusive upper bound on source time, or None.

    Returns:
        DataFrame with CRAFT_ID, LON, LAT, COURSE, SPEED, TIMESTAMP, vessel_type.
    """
    selects = []
    for path in sorted(input_dir.glob("vessel_type=*/year=*/*.parquet")):
        vtype = path.parent.parent.name.split("=", 1)[1]
        year = int(path.parent.name.split("=", 1)[1])
        if vessel_types and vtype not in vessel_types:
            continue
        if years and year not in years:
            continue
        selects.append(
            f"SELECT CRAFT_ID, LON, LAT, COURSE, SPEED, TIMESTAMP, "  # nosec B608
            f"'{vtype}' AS vessel_type FROM read_parquet('{path}')"
        )

    if not selects:
        print(
            f"Error: no partitions in {input_dir} matched "
            f"vessel_types={vessel_types} years={years}",
            file=sys.stderr,
        )
        sys.exit(1)

    where = ["SPEED IS NOT NULL", "COURSE IS NOT NULL", "TIMESTAMP IS NOT NULL"]
    if bbox:
        where.append(f"LAT BETWEEN {bbox[0]} AND {bbox[2]}")
        where.append(f"LON BETWEEN {bbox[1]} AND {bbox[3]}")
    if source_start:
        where.append(f"TIMESTAMP >= TIMESTAMP '{source_start.replace(tzinfo=None)}'")
    if source_end:
        where.append(f"TIMESTAMP < TIMESTAMP '{source_end.replace(tzinfo=None)}'")

    con = duckdb.connect()
    df = con.execute(
        f"SELECT * FROM ({' UNION ALL '.join(selects)}) "  # nosec B608
        f"WHERE {' AND '.join(where)} ORDER BY TIMESTAMP"
    ).fetchdf()
    con.close()
    return df


def suggest_windows(
    df: pd.DataFrame, head_days: int, tail_days: int, top: int = 5
) -> None:
    """Print the best-covered placements for a head+tail span, then return.

    A demo that lands on a sparse stretch of the source data produces windows too
    thin to compare. This finds where the observations actually are so the dates
    can be chosen from evidence and then written down as fixed parameters.
    """
    total = timedelta(days=head_days + tail_days)
    first, last = df["TIMESTAMP"].min(), df["TIMESTAMP"].max()
    if last - first < total:
        print(
            f"Error: source spans {last - first}, shorter than the requested {total}.",
            file=sys.stderr,
        )
        sys.exit(1)

    rows = []
    cursor = first
    while cursor + total <= last:
        split = cursor + timedelta(days=head_days)
        end = split + timedelta(days=tail_days)
        head_n = int(((df["TIMESTAMP"] >= cursor) & (df["TIMESTAMP"] < split)).sum())
        tail_n = int(((df["TIMESTAMP"] >= split) & (df["TIMESTAMP"] < end)).sum())
        rows.append((cursor, split, end, head_n, tail_n))
        cursor += timedelta(days=7)

    rows.sort(key=lambda r: r[3] + r[4], reverse=True)
    print(
        f"\nBest placements for a {head_days}d head + {tail_days}d tail "
        f"(source {first.date()}..{last.date()}):\n"
    )
    print(
        f"  {'--source-start':<22}{'--split-at':<22}{'--source-end':<22}"
        f"{'head':>8}{'tail':>8}"
    )
    for start, split, end, head_n, tail_n in rows[:top]:
        print(
            f"  {start.isoformat():<22}{split.isoformat():<22}"
            f"{end.isoformat():<22}{head_n:>8}{tail_n:>8}"
        )
    print("\nPass the chosen values as fixed arguments; do not re-derive at runtime.")


def apply_modification(
    tail: pd.DataFrame, mode: str, args: argparse.Namespace
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Apply a known, reproducible change to the tail.

    The change is manufactured, not searched for: real data does not contain a
    legible regime change on demand at a chosen place and time, and a demo needs
    the expected movement to be derivable rather than hoped for.

    Args:
        tail: Tail observations, in source schema.
        mode: One of METRIC_FOR_MODIFY's keys.
        args: Parsed arguments carrying the mode's parameters.

    Returns:
        (modified tail, description of what was done).
    """
    rng = np.random.default_rng(args.seed)
    out = tail.copy()
    info: dict[str, Any] = {"mode": mode, "rows_before": len(tail)}

    if mode == "none":
        info["rows_after"] = len(out)
        return out, info

    if mode == "local_suppression":
        zone = tuple(float(v) for v in args.modify_zone.split(","))
        dist = haversine_km(out["LAT"].to_numpy(), out["LON"].to_numpy(), *zone)
        in_zone = dist <= args.modify_radius_km
        out = out[~(in_zone & (rng.random(len(out)) < args.modify_fraction))]
        info.update({
            "zone": list(zone),
            "radius_km": args.modify_radius_km,
            "fraction": args.modify_fraction,
            "rows_in_zone_before": int(in_zone.sum()),
            "effect": (
                f"activity within {args.modify_radius_km} km of {zone} collapses; "
                f"the rest of the area is unchanged"
            ),
        })

    elif mode == "volume":
        out = out[rng.random(len(out)) >= args.modify_fraction]
        info.update({
            "fraction": args.modify_fraction,
            "effect": f"area-wide observation count falls by ~{args.modify_fraction:.0%}",
        })

    elif mode == "bearing":
        moving = out["SPEED"] > 3.0
        out.loc[moving, "COURSE"] = (
            out.loc[moving, "COURSE"] + args.modify_bearing_deg
        ) % 360.0
        info.update({
            "bearing_deg": args.modify_bearing_deg,
            "rows_rotated": int(moving.sum()),
            "effect": (
                f"courses rotate by {args.modify_bearing_deg} deg; course no longer "
                f"agrees with track"
            ),
        })

    elif mode == "speed":
        moving = out["SPEED"] > 3.0
        out.loc[moving, "SPEED"] = out.loc[moving, "SPEED"] * args.modify_speed_factor
        info.update({
            "speed_factor": args.modify_speed_factor,
            "rows_scaled": int(moving.sum()),
            "effect": (
                f"speeds scale by {args.modify_speed_factor}x; speed no longer "
                f"agrees with displacement"
            ),
        })

    else:
        print(f"Error: unknown --modify mode {mode!r}", file=sys.stderr)
        sys.exit(1)

    info["rows_after"] = len(out)
    return out, info


def to_ais_schema(
    df: pd.DataFrame, shifted: pd.Series, identities: Identities
) -> pd.DataFrame:
    """Project source columns onto the AIS-like schema the catalogue registers.

    The original source timestamp is deliberately not emitted. A plainly-named
    column full of historical dates gets reported as the real observation time,
    and the agent then caveats that live data is unavailable. The shift is
    recorded in the manifest instead, so traceability is preserved exactly.
    """
    crafts = df["CRAFT_ID"]
    return (
        pd
        .DataFrame({
            "timestamp": shifted,
            "mmsi": crafts.map(identities.mmsi),
            "name": crafts.map(identities.name),
            "latitude": df["LAT"],
            "longitude": df["LON"],
            "sog": df["SPEED"],
            "cog": df["COURSE"],
            "heading": df["COURSE"],
            "ship_type": df["vessel_type"].map(SHIP_TYPES).fillna("Other"),
            "navigational_status": df["SPEED"].apply(speed_to_nav_status),
            "destination": crafts.map(identities.destination),
        })
        .sort_values("timestamp")
        .reset_index(drop=True)
    )


def summarise(frame: pd.DataFrame, zone: tuple[float, float], radius_km: float) -> dict:
    """Compute the summary statistics used to judge a modification's size."""
    if frame.empty:
        return dict.fromkeys(
            [
                "rows",
                "vessels",
                "rows_per_day",
                "pct_stopped",
                "median_sog_moving",
                "mean_bearing_moving",
                "rows_in_zone",
                "zone_per_day",
            ],
            0.0,
        )
    moving = frame[frame["sog"] > 3.0]
    days = max((frame["timestamp"].max() - frame["timestamp"].min()).days, 1)
    if len(moving):
        rad = np.radians(moving["cog"].to_numpy())
        mean_bearing = float(
            np.degrees(np.arctan2(np.sin(rad).mean(), np.cos(rad).mean())) % 360.0
        )
    else:
        mean_bearing = 0.0
    in_zone = (
        haversine_km(frame["latitude"].to_numpy(), frame["longitude"].to_numpy(), *zone)
        <= radius_km
    )
    return {
        "rows": float(len(frame)),
        "vessels": float(frame["mmsi"].nunique()),
        "rows_per_day": len(frame) / days,
        "pct_stopped": 100.0 * (frame["sog"] < 0.5).sum() / len(frame),
        "median_sog_moving": float(moving["sog"].median()) if len(moving) else 0.0,
        "mean_bearing_moving": mean_bearing,
        "rows_in_zone": float(in_zone.sum()),
        "zone_per_day": float(in_zone.sum()) / days,
    }


def report_modification(
    head: pd.DataFrame,
    tail: pd.DataFrame,
    tail_mod: pd.DataFrame,
    mode: str,
    zone: tuple[float, float],
    radius_km: float,
) -> dict[str, Any]:
    """Report the induced change against the noise floor it has to clear.

    Two numbers, and neither means anything alone. Natural drift is head vs
    unmodified tail: real period-to-period variation with nothing induced, which
    is the false-positive floor. Induced change is unmodified vs modified tail —
    like-for-like on period and length.
    """
    metric_key, label, circular = METRIC_FOR_MODIFY[mode]
    h, t, m = (
        summarise(head, zone, radius_km),
        summarise(tail, zone, radius_km),
        summarise(tail_mod, zone, radius_km),
    )

    if circular:
        delta = lambda a, b: abs((a - b + 180.0) % 360.0 - 180.0)  # noqa: E731
        drift, change = (
            delta(t[metric_key], h[metric_key]),
            delta(m[metric_key], t[metric_key]),
        )
        fmt_drift, fmt_change = f"{drift:.0f}deg", f"{change:.0f}deg"
    else:
        ratio = lambda n, d: n / d if d else float("nan")  # noqa: E731
        dr, cr = (
            ratio(t[metric_key], h[metric_key]),
            ratio(m[metric_key], t[metric_key]),
        )
        drift, change = abs(1 - dr), abs(1 - cr)
        fmt_drift, fmt_change = f"{dr:.2f}x [{drift:.0%}]", f"{cr:.2f}x [{change:.0%}]"

    print(f"\n  Metric: {label}")
    print(
        f"    head {h[metric_key]:.2f}   tail {t[metric_key]:.2f}   "
        f"tail+modified {m[metric_key]:.2f}"
    )
    print(
        f"    natural drift (head -> tail):     {fmt_drift}   <- false-positive floor"
    )
    print(f"    induced change (tail -> modified): {fmt_change}")

    if mode != "none":
        if m[metric_key] == t[metric_key]:
            print(f"  WARNING: {label} is unchanged — the modification did not apply.")
        elif change <= drift:
            print(
                f"  WARNING: the induced change ({fmt_change}) does not clear natural "
                f"drift ({fmt_drift}) on {label}. No threshold separates them — "
                f"raise the magnitude or choose a different modification."
            )
    return {
        "metric": metric_key,
        "metric_label": label,
        "circular": circular,
        "head": h[metric_key],
        "tail": t[metric_key],
        "tail_modified": m[metric_key],
        "natural_drift": fmt_drift,
        "induced_change": fmt_change,
    }


def report_gaps(
    source: pd.DataFrame,
    shifted: pd.Series,
    split_wall: pd.Timestamp,
    speed: float,
    min_hours: float,
    min_speed: float,
) -> dict[str, Any] | None:
    """Locate the first transmission gap near the split and time its threshold.

    For scenarios whose alert fires on elapsed silence rather than on a window
    comparison. Derived from the data so the reported timing stays correct when
    the split or the speed factor changes.
    """
    work = source.copy()
    work["_shifted"] = shifted
    work = work.sort_values(["CRAFT_ID", "TIMESTAMP"])
    next_ts = work.groupby("CRAFT_ID")["TIMESTAMP"].shift(-1)
    gap_hours = (next_ts - work["TIMESTAMP"]).dt.total_seconds() / 3600

    candidates = work[
        (gap_hours > min_hours)
        & (work["SPEED"] > min_speed)
        & (work["_shifted"] >= split_wall - pd.Timedelta(hours=min_hours))
    ].sort_values("_shifted")

    if candidates.empty:
        print(
            f"\n  WARNING: no gap longer than {min_hours}h while moving above "
            f"{min_speed}kn near the split. Nothing will fire — choose a "
            f"different --split-at."
        )
        return None

    first = candidates.iloc[0]
    crossing = first["_shifted"] + pd.Timedelta(hours=min_hours) / speed
    lead = crossing - split_wall
    print(f"\n  First qualifying gap: CRAFT_ID {first['CRAFT_ID']}")
    print(f"    last observation (wall clock): {first['_shifted'].isoformat()}")
    print(f"    {min_hours}h threshold crossed: {crossing.isoformat()}")
    print(f"    lead time from demo start:     {lead}")
    if lead < pd.Timedelta(0):
        print(
            "  WARNING: the threshold is already crossed at demo start. Move "
            "--split-at earlier, or lower --speed."
        )
    elif lead > pd.Timedelta(minutes=15):
        print(f"  WARNING: {lead} is a long wait. Move --split-at closer to the gap.")
    return {
        "craft_id": str(first["CRAFT_ID"]),
        "last_observation_wall": first["_shifted"].isoformat(),
        "threshold_hours": min_hours,
        "threshold_crossed_wall": crossing.isoformat(),
        "lead_seconds": lead.total_seconds(),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Build replay parquet for a demo scenario",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--input", required=True, help="Processed source parquet root")
    p.add_argument("--output", help="Output directory (not needed with --suggest)")
    p.add_argument(
        "--identities",
        help="JSON pool of synthetic vessel names and destinations. Changing the "
        "pool changes every MMSI and name it produces. Omit to pass the source "
        "identifiers through unchanged.",
    )

    src = p.add_argument_group("source selection")
    src.add_argument("--vessel-types", help="Comma-separated, e.g. cargo,tanker")
    src.add_argument("--years", help="Comma-separated, e.g. 2018,2019")
    src.add_argument("--bbox", help="min_lat,min_lon,max_lat,max_lon")
    src.add_argument("--source-start", help="Inclusive lower bound on source time")
    src.add_argument("--source-end", help="Exclusive upper bound on source time")

    tm = p.add_argument_group("time mapping")
    tm.add_argument("--split-at", help="Source time separating head from tail")
    tm.add_argument(
        "--demo-start",
        help="Wall clock the split point lands on (default: now + 2 min)",
    )
    tm.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Timestamp compression factor. Leave at 1 (shift only) — compressing "
        "timestamps breaks anything in real-world units. To make the tail arrive "
        "faster, set the delivery rate on the feed script instead.",
    )

    mod = p.add_argument_group("tail modification")
    mod.add_argument(
        "--modify",
        choices=list(METRIC_FOR_MODIFY),
        default="none",
    )
    mod.add_argument(
        "--modify-zone", default="0,0", help="lat,lon for local_suppression"
    )
    mod.add_argument("--modify-radius-km", type=float, default=5.0)
    mod.add_argument("--modify-fraction", type=float, default=0.9)
    mod.add_argument("--modify-bearing-deg", type=float, default=40.0)
    mod.add_argument("--modify-speed-factor", type=float, default=0.5)
    mod.add_argument("--seed", type=int, default=20260806)

    rep = p.add_argument_group("reporting")
    rep.add_argument(
        "--report-gap-hours",
        type=float,
        help="Report the first transmission gap longer than this near the split.",
    )
    rep.add_argument("--report-gap-min-speed", type=float, default=3.0)
    rep.add_argument(
        "--suggest",
        action="store_true",
        help="Print the best-covered window placements and exit.",
    )
    rep.add_argument("--suggest-head-days", type=int, default=180)
    rep.add_argument("--suggest-tail-days", type=int, default=28)
    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    input_dir = Path(args.input)
    if not input_dir.exists():
        print(f"Error: input not found: {input_dir}", file=sys.stderr)
        sys.exit(1)

    bbox = None
    if args.bbox:
        parts = [float(v) for v in args.bbox.split(",")]
        if len(parts) != 4:
            parser.error("--bbox needs 4 comma-separated values")
        bbox = (parts[0], parts[1], parts[2], parts[3])

    df = load_source(
        input_dir,
        vessel_types=args.vessel_types.split(",") if args.vessel_types else None,
        years=[int(y) for y in args.years.split(",")] if args.years else None,
        bbox=bbox,
        source_start=parse_iso(args.source_start) if args.source_start else None,
        source_end=parse_iso(args.source_end) if args.source_end else None,
    )
    if df.empty:
        print("Error: no observations matched the selection", file=sys.stderr)
        sys.exit(1)

    print(
        f"  Selected {len(df):,} observations, {df['CRAFT_ID'].nunique():,} vessels, "
        f"{df['TIMESTAMP'].min()} .. {df['TIMESTAMP'].max()}"
    )

    if args.suggest:
        suggest_windows(df, args.suggest_head_days, args.suggest_tail_days)
        return

    for required in ("output", "split_at"):
        if not getattr(args, required):
            parser.error(f"--{required.replace('_', '-')} is required")

    identities = Identities(Path(args.identities) if args.identities else None)
    split_at = pd.Timestamp(parse_iso(args.split_at).replace(tzinfo=None))
    demo_start = (
        parse_iso(args.demo_start)
        if args.demo_start
        else datetime.now(timezone.utc) + timedelta(minutes=2)
    )
    demo_naive = pd.Timestamp(demo_start.replace(tzinfo=None))

    if not df["TIMESTAMP"].min() <= split_at <= df["TIMESTAMP"].max():
        print(
            f"Error: --split-at {split_at} lies outside the selected data "
            f"({df['TIMESTAMP'].min()} .. {df['TIMESTAMP'].max()}).",
            file=sys.stderr,
        )
        sys.exit(1)

    # Map source time onto the wall clock: the split point lands on the demo start.
    # Everything before it is settled history; everything after is what the feed
    # delivers. The tail is therefore a period that comes *after* the head, so
    # publishing it appends rather than restates.
    source_min = df["TIMESTAMP"].min()
    anchor = demo_naive - (split_at - source_min) / args.speed
    shifted = anchor + (df["TIMESTAMP"] - source_min) / args.speed
    split_wall = demo_naive

    print(f"  Split (src): {split_at}  ->  demo start {split_wall}")
    if args.speed != 1.0:
        print(f"  Speed:       {args.speed}x (timestamps compressed)")

    head_mask = shifted <= split_wall
    head_src, tail_src = df[head_mask], df[~head_mask]
    head = to_ais_schema(head_src, shifted[head_mask], identities)
    tail = to_ais_schema(tail_src, shifted[~head_mask], identities)

    # The modification is applied to the tail itself. There is no second variant:
    # the tail is a future period, so what gets published is simply what happened
    # in that period. The unmodified tail is kept only to measure against.
    tail_mod_src, mod_info = apply_modification(tail_src, args.modify, args)
    tail_mod = to_ais_schema(
        tail_mod_src, shifted[~head_mask].loc[tail_mod_src.index], identities
    )

    print(f"\n  Head: {len(head):,} rows   Tail: {len(tail_mod):,} rows", end="")
    print(f" ({args.modify})" if args.modify != "none" else "")

    # Only meaningful when something was modified: with no modification the
    # "induced change" is zero by construction and the zone defaults to 0,0.
    zone = tuple(float(v) for v in args.modify_zone.split(","))
    metrics = None
    if args.modify != "none":
        metrics = report_modification(
            head, tail, tail_mod, args.modify, zone, args.modify_radius_km
        )

    gap_info = None
    if args.report_gap_hours:
        gap_info = report_gaps(
            df,
            shifted,
            split_wall,
            args.speed,
            args.report_gap_hours,
            args.report_gap_min_speed,
        )

    # ── Write segments ───────────────────────────────────────────────────────
    # A segment's key is its object name in the dataset prefix. Keys never collide,
    # so publishing only ever adds observations.
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    segments = []

    def emit(name: str, frame: pd.DataFrame, file: str, key: str, publish: str) -> None:
        path = output_dir / file
        frame.to_parquet(path, index=False)
        segments.append({
            "name": name,
            "file": file,
            "key": key,
            "publish": publish,
            "rows": len(frame),
            "wall_start": frame["timestamp"].min().isoformat() if len(frame) else None,
            "wall_end": frame["timestamp"].max().isoformat() if len(frame) else None,
        })

    emit("head", head, "000_head.parquet", "000_head.parquet", "immediate")
    if len(tail_mod):
        emit("tail", tail_mod, "001_tail.parquet", "001_tail.parquet", "drip")

    manifest = {
        "demo_start": demo_start.isoformat(),
        "speed": args.speed,
        "shift_seconds": int((anchor - source_min).total_seconds()),
        "source": {
            "input": str(input_dir),
            "vessel_types": args.vessel_types,
            "years": args.years,
            "bbox": args.bbox,
            "start": df["TIMESTAMP"].min().isoformat(),
            "end": df["TIMESTAMP"].max().isoformat(),
            "split_at": split_at.isoformat(),
            "rows": len(df),
        },
        "identities": str(args.identities),
        "split_wall": split_wall.isoformat(),
        "modification": mod_info,
        "metrics": metrics,
        "gap_report": gap_info,
        "segments": segments,
    }
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    print("\n  Written:")
    for seg in segments:
        size = (output_dir / seg["file"]).stat().st_size / (1024 * 1024)
        print(
            f"    {seg['file']:<30} {seg['rows']:>7,} rows  {size:>6.2f} MB  "
            f"publish={seg['publish']}"
        )
    print(f"    {'manifest.json':<30}")


if __name__ == "__main__":
    main()
