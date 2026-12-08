"""Preprocess Danish Maritime Authority AIS data into the shared parquet layout.

Produces the same hive-partitioned shape `build_replay.py` reads from OMTAD:

    {output}/vessel_type={type}/year={year}/data.parquet

with columns CRAFT_ID, LON, LAT, COURSE, SPEED, TIMESTAMP plus temporal features.

Two input paths, both resampling to a **10-minute** grid:

``--from-pkl``
    The TrAISformer preprocessed pickles (`ct_dma_{train,valid,test}.pkl`), which
    are already resampled to 10 minutes. Fast, and the form every measurement in
    the rendezvous runbook was taken on.

``--from-raw``
    The Danish Maritime Authority's public monthly archives. Reproducible from
    scratch with no dependency on anyone's local files, but a much larger
    download.

The 10-minute grid is not cosmetic. A transition table's step duration is
``step_offset x sampling_interval``, so the observation cadence decides the
shortest usable prediction horizon. Raw DMA reports every few seconds; left at
that cadence, a `step_offset` of 6 spans half a minute instead of an hour, and
every documented horizon and bandwidth becomes wrong.

Usage:
    python process_dma.py --from-pkl /path/to/pkls --output data/dma/processed
    python process_dma.py --from-raw data/dma/raw --months 1 2 3 \\
        --output data/dma/processed
"""

from __future__ import annotations

import argparse
import pickle  # nosec B403
import subprocess  # nosec B404
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

# Region of interest — the Danish Straits, matching the TrAISformer study area so
# the two input paths cover the same water.
LAT_MIN, LAT_MAX = 55.5, 58.0
LON_MIN, LON_MAX = 10.3, 13.0
SOG_MAX = 30.0

SAMPLING_MIN = 10
# Split a vessel's track into voyages at gaps longer than this, so interpolation
# never invents a position across a long silence.
MAX_GAP_HOURS = 2.0
MIN_POINTS = 6

RAW_BASE_URL = "http://aisdata.ais.dk.s3.eu-central-1.amazonaws.com"

# DMA carries no vessel-type classification in the preprocessed pickles, and the
# demo scenarios that use this source do not filter on it. Partitioned as
# "unknown" rather than guessed.
VESSEL_TYPE = "unknown"


def from_pkl(pkl_dir: Path) -> pd.DataFrame:
    """Load and denormalise the TrAISformer pickles.

    Each pickle holds a list of ``{"traj": ndarray, "mmsi": int}``. The first four
    trajectory columns are normalised to [0, 1] over the region of interest; the
    fifth is a Unix timestamp and is not normalised.

    All three splits are read and concatenated. They overlap in time and split a
    vessel's year into voyage chunks, so the same vessel can appear at the same
    instant in more than one record — deduplicated on (mmsi, timestamp).

    Args:
        pkl_dir: Directory holding ct_dma_{train,valid,test}.pkl.

    Returns:
        DataFrame in the target column shape.
    """
    frames = []
    found = []
    for split in ("train", "valid", "test"):
        path = pkl_dir / f"ct_dma_{split}.pkl"
        if not path.exists():
            continue
        found.append(split)
        with open(path, "rb") as fh:
            trajectories = pickle.load(fh)  # nosec B301, nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle
        for traj in trajectories:
            arr = traj["traj"]
            frames.append(
                pd.DataFrame({
                    "CRAFT_ID": str(int(traj["mmsi"])),
                    "LAT": arr[:, 0] * (LAT_MAX - LAT_MIN) + LAT_MIN,
                    "LON": arr[:, 1] * (LON_MAX - LON_MIN) + LON_MIN,
                    "SPEED": arr[:, 2] * SOG_MAX,
                    "COURSE": arr[:, 3] * 360.0,
                    "TIMESTAMP": pd.to_datetime(arr[:, 4], unit="s"),
                })
            )

    if not frames:
        print(
            f"Error: no ct_dma_*.pkl files in {pkl_dir}\n"
            f"  Expected ct_dma_train.pkl, ct_dma_valid.pkl, ct_dma_test.pkl",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"  Read splits: {', '.join(found)} ({len(frames):,} trajectory chunks)")
    df = pd.concat(frames, ignore_index=True)
    before = len(df)
    df = df.drop_duplicates(subset=["CRAFT_ID", "TIMESTAMP"])
    print(f"  {before:,} observations -> {len(df):,} after de-duplicating overlaps")
    return df


PUBLIC_PKL_BASE = (
    "https://raw.githubusercontent.com/CIA-Oceanix/TrAISformer/main/data/ct_dma"
)

# Rows that are not vessels. The DMA feed also carries base stations,
# aids-to-navigation and SAR aircraft, which would otherwise be resampled into
# "tracks" that never move.
VESSEL_MOBILE_TYPES = {"class a", "class b"}

# Chunk size for reading a daily CSV. Each uncompressed day is ~2 GB, so it is
# read in pieces and filtered down before anything is retained.
CSV_CHUNK_ROWS = 500_000


def download_pkl(dest: Path) -> Path:
    """Fetch the TrAISformer processed pickles from their public repository.

    ~49 MB for all three splits, already on the 10-minute grid, and the exact
    files every measurement in the rendezvous runbook was taken on. This is the
    route for anyone without the raw archives or a warm cache.
    """
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("ct_dma_train.pkl", "ct_dma_valid.pkl", "ct_dma_test.pkl"):
        target = dest / name
        if target.exists() and target.stat().st_size > 0:
            print(f"    {name} already present ({target.stat().st_size / 1e6:.1f} MB)")
            continue
        url = f"{PUBLIC_PKL_BASE}/{name}"
        print(f"    downloading {name} ...")
        subprocess.run(["curl", "-fsSL", "-o", str(target), url], check=True)  # nosec B607
        print(f"      {target.stat().st_size / 1e6:.1f} MB")
    return dest


def download_month(month: int, year: int, raw_dir: Path) -> Path:
    """Fetch one monthly archive from the DMA's public bucket.

    These are large — the 2019 months are 16-18 GB each, and the DMA publishes no
    daily archives for that year, so the whole month has to come down even when
    only a few days are wanted. ``--days`` then limits which days are *processed*,
    which is where the time goes.
    """
    name = f"aisdk-{year}-{month:02d}.zip"
    local = raw_dir / name
    if local.exists():
        print(f"    {name} already present ({local.stat().st_size / 1e9:.1f} GB)")
        return local
    url = f"{RAW_BASE_URL}/{year}/{name}"
    print(f"    downloading {name} — expect 16-18 GB ...")
    raw_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["curl", "-fL", "--progress-bar", "-o", str(local), url], check=True)  # nosec B607
    return local


def read_raw_day(zf: zipfile.ZipFile, entry: str) -> pd.DataFrame:
    """Read one daily CSV out of an archive, filtering as it streams.

    The entry is ~2 GB uncompressed, so it is read in chunks and reduced to the
    region of interest before anything is kept. Reading it whole would need tens of
    gigabytes of memory for a single day, and a month holds 31 of them.
    """
    keep = []
    with zf.open(entry) as raw:
        reader = pd.read_csv(
            raw, low_memory=False, on_bad_lines="skip", chunksize=CSV_CHUNK_ROWS
        )
        for chunk in reader:
            chunk.columns = [
                c.strip().lower().replace(" ", "_").replace("#_", "")
                for c in chunk.columns
            ]

            def find(*needles: str) -> str | None:
                return next(
                    (c for c in chunk.columns if all(n in c for n in needles)), None
                )

            roles = {
                "LAT": find("lat"),
                "LON": find("lon"),
                "SPEED": find("sog"),
                "COURSE": find("cog"),
                "TIMESTAMP": find("timestamp"),
                "CRAFT_ID": find("mmsi"),
            }
            if any(v is None for v in roles.values()):
                return pd.DataFrame()

            mobile = find("type_of_mobile")
            ship_type = find("ship_type")
            wanted = {v: k for k, v in roles.items()}
            extra = [c for c in (mobile, ship_type) if c]
            df = chunk[list(roles.values()) + extra].rename(columns=wanted)

            if mobile:
                df = df[
                    df[mobile]
                    .astype(str)
                    .str.strip()
                    .str.lower()
                    .isin(VESSEL_MOBILE_TYPES)
                ]
            for col in ("LAT", "LON", "SPEED", "COURSE"):
                if df[col].dtype == object:
                    df[col] = df[col].astype(str).str.replace(",", ".")
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df = df[
                df.LAT.between(LAT_MIN, LAT_MAX)
                & df.LON.between(LON_MIN, LON_MAX)
                & df.SPEED.between(0, SOG_MAX)
                & df.COURSE.notna()
            ]
            if ship_type:
                df = df.rename(columns={ship_type: "SHIP_TYPE"})
            if mobile:
                df = df.drop(columns=[mobile])
            if len(df):
                keep.append(df)

    if not keep:
        return pd.DataFrame()
    out = pd.concat(keep, ignore_index=True)
    # DD/MM/YYYY in this feed.
    out["TIMESTAMP"] = pd.to_datetime(
        out.TIMESTAMP, format="%d/%m/%Y %H:%M:%S", errors="coerce"
    )
    out["CRAFT_ID"] = out.CRAFT_ID.astype(str)
    return out.dropna(subset=["TIMESTAMP", "LAT", "LON", "SPEED", "COURSE"])


def read_raw_archive(zip_path: Path, days: set[str] | None) -> pd.DataFrame:
    """Read the wanted daily entries from a monthly archive, one at a time."""
    frames = []
    with zipfile.ZipFile(zip_path) as zf:
        entries = sorted(n for n in zf.namelist() if n.endswith(".csv"))
        if days is not None:
            entries = [e for e in entries if any(d in e for d in days)]
            if not entries:
                print(
                    f"    no entries matched the requested days; archive holds "
                    f"{len(zf.namelist())} files",
                    file=sys.stderr,
                )
        for entry in entries:
            day = read_raw_day(zf, entry)
            print(f"    {entry}: {len(day):,} observations in region")
            if len(day):
                frames.append(day)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def resample_to_grid(df: pd.DataFrame) -> pd.DataFrame:
    """Resample every vessel's track onto a uniform 10-minute grid.

    Tracks are split at gaps longer than ``MAX_GAP_HOURS`` first, so a silence is
    preserved as a silence rather than interpolated across. Course is interpolated
    on the unit circle, because averaging 350 and 10 degrees linearly gives 180.

    Args:
        df: Raw observations, one row per report.

    Returns:
        Resampled observations on the 10-minute grid.
    """
    df = df.sort_values(["CRAFT_ID", "TIMESTAMP"])
    gap = df.groupby("CRAFT_ID")["TIMESTAMP"].diff()
    df = df.assign(
        _voyage=((gap > pd.Timedelta(hours=MAX_GAP_HOURS)) | gap.isna()).cumsum()
    )

    out = []
    freq = f"{SAMPLING_MIN}min"
    for _, leg in df.groupby("_voyage", sort=False):
        leg = leg.drop_duplicates("TIMESTAMP").set_index("TIMESTAMP")
        if len(leg) < 2:
            continue
        start = leg.index.min().ceil(freq)
        end = leg.index.max().floor(freq)
        if start >= end:
            continue
        grid = pd.date_range(start, end, freq=freq)
        if len(grid) < MIN_POINTS:
            continue

        union = leg.index.union(grid)
        linear = (
            leg[["LAT", "LON", "SPEED"]]
            .reindex(union)
            .interpolate(method="time")
            .loc[grid]
        )

        rad = np.radians(leg["COURSE"].to_numpy())
        sin_i = (
            pd
            .Series(np.sin(rad), index=leg.index)
            .reindex(union)
            .interpolate(method="time")
            .loc[grid]
        )
        cos_i = (
            pd
            .Series(np.cos(rad), index=leg.index)
            .reindex(union)
            .interpolate(method="time")
            .loc[grid]
        )
        linear["COURSE"] = (
            np.degrees(np.arctan2(sin_i.to_numpy(), cos_i.to_numpy())) % 360
        )
        linear["CRAFT_ID"] = leg["CRAFT_ID"].iloc[0]
        out.append(linear.reset_index(names="TIMESTAMP"))

    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True)


def write_partitions(df: pd.DataFrame, output_dir: Path) -> None:
    """Add temporal features and write one parquet per year partition."""
    df = df.dropna(subset=["LAT", "LON", "SPEED", "COURSE", "TIMESTAMP"]).copy()
    df["month"] = df.TIMESTAMP.dt.month
    df["day_of_week"] = df.TIMESTAMP.dt.dayofweek
    df["hour"] = df.TIMESTAMP.dt.hour
    df["year"] = df.TIMESTAMP.dt.year

    total = 0
    for year, part in df.groupby("year"):
        target = output_dir / f"vessel_type={VESSEL_TYPE}" / f"year={int(year)}"
        target.mkdir(parents=True, exist_ok=True)
        out = part.drop(columns=["year"]).sort_values("TIMESTAMP")
        out.to_parquet(target / "data.parquet", index=False)
        total += len(out)
        print(
            f"  {int(year)}: {len(out):,} observations, "
            f"{out.CRAFT_ID.nunique():,} vessels -> {target}/data.parquet"
        )
    print(f"\nDone. {total:,} observations written to {output_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Preprocess DMA AIS data into the shared parquet layout"
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--from-pkl",
        help="Directory holding TrAISformer ct_dma_*.pkl files (already 10-minute)",
    )
    src.add_argument(
        "--download-pkl",
        help="Download the TrAISformer pickles into this directory and use them "
        "(~49 MB from a public repository)",
    )
    src.add_argument(
        "--from-raw",
        help="Directory for the DMA monthly archives (downloaded if absent). "
        "The 2019 archives are 16-18 GB per month.",
    )
    parser.add_argument("--output", required=True, help="Output parquet root")
    parser.add_argument(
        "--months",
        nargs="+",
        type=int,
        default=[3],
        help="Months to fetch with --from-raw (default: 3, which holds the "
        "rendezvous fixture)",
    )
    parser.add_argument(
        "--days",
        help="Restrict processing to these dates, comma-separated YYYY-MM-DD. The "
        "whole month still downloads — the DMA publishes no daily archives for "
        "2019 — but only these days are decompressed and parsed, which is where "
        "the time goes.",
    )
    parser.add_argument("--year", type=int, default=2019)
    args = parser.parse_args()

    output_dir = Path(args.output)

    if args.download_pkl:
        print("Fetching the TrAISformer pickles (~49 MB)")
        pkl_dir = download_pkl(Path(args.download_pkl))
        df = from_pkl(pkl_dir)
    elif args.from_pkl:
        print(f"Reading TrAISformer pickles from {args.from_pkl}")
        df = from_pkl(Path(args.from_pkl))
        # Already on the 10-minute grid; resampling again would be a no-op that
        # discards short legs, so it is skipped.
    else:
        raw_dir = Path(args.from_raw)
        print(f"Processing DMA archives for {args.year}, months {args.months}")
        days = (
            {d.strip() for d in args.days.split(",") if d.strip()}
            if args.days
            else None
        )
        parts = []
        for month in args.months:
            zip_path = download_month(month, args.year, raw_dir)
            month_df = read_raw_archive(zip_path, days)
            if len(month_df):
                parts.append(month_df)
        if not parts:
            print("Error: no observations found in the region", file=sys.stderr)
            sys.exit(1)
        combined = pd.concat(parts, ignore_index=True)
        print(
            f"  resampling {len(combined):,} observations to {SAMPLING_MIN}-minute grid..."
        )
        df = resample_to_grid(combined)
        print(f"  {len(df):,} observations on the grid")

    if df.empty:
        print("Error: nothing to write", file=sys.stderr)
        sys.exit(1)
    write_partitions(df, output_dir)


if __name__ == "__main__":
    main()
