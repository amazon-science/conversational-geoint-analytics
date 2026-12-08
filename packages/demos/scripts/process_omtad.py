"""Preprocess OMTAD raw CSVs into hive-partitioned parquet.

Reads the "West Grid" directory structure:
    {year}/{vessel_type}/{month}/MPF_{Mon}_{year}_Grid_{Type}.csv

Produces hive-partitioned parquet:
    {output}/vessel_type={type}/year={year}/{hash}.parquet

Transformations:
    - Parse TIMESTAMP string → datetime
    - Cast CRAFT_ID to string (some have leading zeros)
    - Cast LON, LAT, COURSE, SPEED to float64
    - Extract temporal features: month, day_of_week, hour
    - Compute H3 indices at resolution 4 and 5
    - Add vessel_type and year as partition columns
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb
import h3
import pandas as pd


def find_csv_files(input_dir: Path) -> list[tuple[Path, str, int]]:
    """Find all CSV files and extract vessel_type and year from path.

    Returns list of (path, vessel_type, year).
    """
    files = []
    for csv_path in sorted(input_dir.rglob("*.csv")):
        # Path structure: {input_dir}/{year}/{vessel_type}/{month}/file.csv
        parts = csv_path.relative_to(input_dir).parts
        if len(parts) < 4:
            continue
        year = int(parts[0])
        vessel_type = parts[1].lower()
        files.append((csv_path, vessel_type, year))
    return files


def process_csv(csv_path: Path, vessel_type: str, year: int) -> pd.DataFrame:
    """Process a single CSV file into the target schema."""
    con = duckdb.connect()

    df = con.execute(  # nosec B608, nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query
        f"""
        SELECT
            CAST(CRAFT_ID AS VARCHAR) AS CRAFT_ID,
            TRY_CAST(LON AS DOUBLE) AS LON,
            TRY_CAST(LAT AS DOUBLE) AS LAT,
            TRY_CAST(COURSE AS DOUBLE) AS COURSE,
            TRY_CAST(SPEED AS DOUBLE) AS SPEED,
            TRY_CAST(TIMESTAMP AS TIMESTAMP) AS TIMESTAMP,
            CAST(Track_ID AS VARCHAR) AS Track_ID
        FROM read_csv_auto('{csv_path}')
        WHERE TRY_CAST(LON AS DOUBLE) IS NOT NULL
          AND TRY_CAST(LAT AS DOUBLE) IS NOT NULL
          AND TRY_CAST(TIMESTAMP AS TIMESTAMP) IS NOT NULL
        """
    ).fetchdf()

    if df.empty:
        return df

    # Temporal features
    df["month"] = df["TIMESTAMP"].dt.month
    df["day_of_week"] = df["TIMESTAMP"].dt.dayofweek
    df["hour"] = df["TIMESTAMP"].dt.hour

    # H3 indices
    df["h3_res4"] = [
        h3.latlng_to_cell(lat, lng, 4) for lat, lng in zip(df["LAT"], df["LON"])
    ]
    df["h3_res5"] = [
        h3.latlng_to_cell(lat, lng, 5) for lat, lng in zip(df["LAT"], df["LON"])
    ]

    # Partition columns
    df["vessel_type"] = vessel_type
    df["year"] = year

    con.close()
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description="Preprocess OMTAD CSVs to parquet")
    parser.add_argument(
        "--input", required=True, help="Path to OMTAD 'West Grid' directory"
    )
    parser.add_argument(
        "--output", required=True, help="Output directory for hive-partitioned parquet"
    )
    args = parser.parse_args()

    input_dir = Path(args.input)
    output_dir = Path(args.output)

    if not input_dir.exists():
        print(f"Error: input directory not found: {input_dir}", file=sys.stderr)
        sys.exit(1)

    csv_files = find_csv_files(input_dir)
    if not csv_files:
        print(f"Error: no CSV files found in {input_dir}", file=sys.stderr)
        sys.exit(1)

    print(f"Found {len(csv_files)} CSV files to process")

    # Group by (vessel_type, year) for partitioned output
    groups: dict[tuple[str, int], list[Path]] = {}
    for path, vtype, year in csv_files:
        groups.setdefault((vtype, year), []).append(path)

    total_rows = 0
    for (vessel_type, year), paths in sorted(groups.items()):
        print(f"  Processing {vessel_type}/{year} ({len(paths)} files)...", end="")

        dfs = []
        for csv_path in paths:
            df = process_csv(csv_path, vessel_type, year)
            if not df.empty:
                dfs.append(df)

        if not dfs:
            print(" empty, skipping")
            continue

        combined = pd.concat(dfs, ignore_index=True)
        combined.sort_values("TIMESTAMP", inplace=True)
        combined.reset_index(drop=False, inplace=True)
        combined.rename(columns={"index": "__index_level_0__"}, inplace=True)

        # Write to hive partition
        partition_dir = output_dir / f"vessel_type={vessel_type}" / f"year={year}"
        partition_dir.mkdir(parents=True, exist_ok=True)
        out_path = partition_dir / "data.parquet"

        # Drop partition columns from the data (they're encoded in the path)
        write_df = combined.drop(columns=["vessel_type", "year"])
        write_df.to_parquet(out_path, index=False)

        total_rows += len(combined)
        print(f" {len(combined)} rows")

    print(f"\nDone. Total: {total_rows} rows written to {output_dir}")


if __name__ == "__main__":
    main()
