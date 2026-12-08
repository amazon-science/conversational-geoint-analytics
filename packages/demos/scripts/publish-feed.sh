#!/usr/bin/env bash
# publish-feed.sh — Drip new observations into a dataset as a live feed.
#
# One script for every user story. Reads the manifest written by
# prepare-dataset.sh and publishes each segment marked publish=drip, in batches,
# as the observations become due.
#
# Append-only. Every batch is a new object covering a period after the history, so
# the feed only ever adds observations. It never rewrites a period the dataset has
# already reported, which is the one thing a real feed cannot do.
#
# Delivery rate vs timestamps
# ---------------------------
# The timestamps in the data are NOT compressed — an hour in the data is an hour.
# What this script controls is how fast those observations are *delivered*:
#
#   --rate 1          real time. An observation timestamped 10 minutes from now is
#                     published in 10 minutes. Required when the thing being
#                     demonstrated is elapsed time (e.g. "no report for 4 hours"):
#                     the wait has to be real or the threshold is not real.
#   --rate N          warp speed. Delivery advances N seconds of data per second of
#                     wall clock. Use when the thing being demonstrated is an
#                     aggregate over a window: a window anchored to the newest
#                     observation then turns over in minutes instead of days.
#   --duration MINS   convenience — computes the rate needed to deliver everything
#                     pending in that many minutes.
#
# At any rate above 1 the newest delivered observations carry timestamps ahead of
# the wall clock, because the data's clock outruns it. Queries must therefore be
# anchored to the newest observation present ("the most recent N days of data")
# rather than to wall-clock now. Each story's markdown says which to use.
#
# Usage:
#   ./publish-feed.sh --replay-dir data/replay/<dataset-id> [OPTIONS]
#
# Options:
#   --replay-dir DIR   Directory holding manifest.json (required)
#   --rate N           Data-seconds delivered per wall-second (default: 1)
#   --duration MINS    Deliver everything pending over this many minutes
#   --interval SECS    Seconds between batches (default: 5)
#   --dry-run          Print the delivery schedule and exit
#
# Prerequisites: aws CLI, jq, uv, and S3_BUCKET reachable via .env or environment.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

REPLAY_DIR=""
RATE=""
DURATION=""
INTERVAL=5
DRY_RUN=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --replay-dir) REPLAY_DIR="$2"; shift 2 ;;
        --rate) RATE="$2"; shift 2 ;;
        --duration) DURATION="$2"; shift 2 ;;
        --interval) INTERVAL="$2"; shift 2 ;;
        --dry-run) DRY_RUN=true; shift ;;
        *) echo "Unknown arg: $1" >&2; exit 1 ;;
    esac
done

if [[ -z "$REPLAY_DIR" ]]; then
    echo "Error: --replay-dir is required." >&2
    exit 1
fi
MANIFEST="$REPLAY_DIR/manifest.json"
if [[ ! -f "$MANIFEST" ]]; then
    echo "Error: $MANIFEST not found. Run prepare-dataset.sh first." >&2
    exit 1
fi

if [[ -f "$PROJECT_ROOT/.env" ]] \
        && grep -q '^AWS_ACCESS_KEY_ID=' "$PROJECT_ROOT/.env"; then
    eval "$(grep '^AWS_' "$PROJECT_ROOT/.env" | sed 's/^/export /')"
fi

S3_PREFIX=$(jq -r '.s3_prefix // empty' "$MANIFEST")
# A dry run only prints the schedule, so it does not need an upload target.
if [[ -z "$S3_PREFIX" && "$DRY_RUN" != "true" ]]; then
    echo "Error: no s3_prefix in the manifest — prepare-dataset.sh was run with" >&2
    echo "       --skip-upload, so there is nowhere to publish to." >&2
    exit 1
fi

PENDING=$(jq -r '[.segments[] | select(.publish=="drip")] | length' "$MANIFEST")
if [[ "$PENDING" -eq 0 ]]; then
    echo "Nothing to publish: no segments are marked publish=drip."
    exit 0
fi

echo "=== Feed ==="
echo "  Replay dir: $REPLAY_DIR"
echo "  Publishing to: ${S3_PREFIX:-<dry run>}"
jq -r '.segments[] | select(.publish=="drip")
    | "  segment \(.name): \(.rows) rows, \(.wall_start) .. \(.wall_end)"' "$MANIFEST"

# The heavy lifting is in Python: reading parquet, slicing by timestamp and
# writing batches is not something to do in bash.
cd "$PROJECT_ROOT"
exec uv run python3 - "$REPLAY_DIR" "$S3_PREFIX" "$INTERVAL" \
    "${RATE:-}" "${DURATION:-}" "$DRY_RUN" <<'PYTHON'
"""Publish drip segments to S3 in batches as their observations become due."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

replay_dir = Path(sys.argv[1])
s3_prefix = sys.argv[2].rstrip("/")
interval = float(sys.argv[3])
rate_arg = sys.argv[4]
duration_arg = sys.argv[5]
dry_run = sys.argv[6] == "true"

manifest = json.loads((replay_dir / "manifest.json").read_text())
segments = [s for s in manifest["segments"] if s["publish"] == "drip"]

frames = []
for seg in segments:
    df = pd.read_parquet(replay_dir / seg["file"])
    df["_segment"] = seg["name"]
    frames.append(df)
pending = pd.concat(frames, ignore_index=True).sort_values("timestamp")
pending = pending.reset_index(drop=True)

if pending.empty:
    print("  Nothing pending.")
    sys.exit(0)

first_due = pending["timestamp"].min()
last_due = pending["timestamp"].max()
span_seconds = max((last_due - first_due).total_seconds(), 1.0)

# --duration is expressed in wall-clock minutes; convert it to a rate so both
# knobs meet in the same place.
if duration_arg:
    rate = span_seconds / (float(duration_arg) * 60.0)
elif rate_arg:
    rate = float(rate_arg)
else:
    rate = 1.0

print(f"  Data span:  {pd.Timedelta(seconds=span_seconds)}")
print(f"  Rate:       {rate:g}x  ({'real time' if rate == 1 else 'warp'})")
print(f"  Delivers in: {pd.Timedelta(seconds=span_seconds / rate)}")
if rate > 1:
    print(
        "  NOTE: at this rate the newest observations are timestamped ahead of "
        "the wall clock.\n        Anchor queries to the newest observation "
        "present, not to wall-clock now."
    )

started_wall = datetime.now(timezone.utc).replace(tzinfo=None)


def data_clock() -> pd.Timestamp:
    """Where the feed has reached in data time."""
    elapsed = (datetime.now(timezone.utc).replace(tzinfo=None) - started_wall)
    return first_due + pd.Timedelta(seconds=elapsed.total_seconds() * rate)


if dry_run:
    print("\n  Delivery schedule (dry run):")
    cursor, batch = first_due, 0
    while cursor <= last_due:
        nxt = cursor + pd.Timedelta(seconds=interval * rate)
        n = int(((pending["timestamp"] > cursor) & (pending["timestamp"] <= nxt)).sum())
        if n:
            batch += 1
            wall_offset = pd.Timedelta(
                seconds=(cursor - first_due).total_seconds() / rate
            )
            print(f"    +{str(wall_offset):<16} batch {batch:>3}  {n:>5} rows")
        cursor = nxt
    print(f"\n  {batch} batches total.")
    sys.exit(0)


def upload(frame: pd.DataFrame, index: int) -> None:
    """Write a batch to a new object. Keys never collide, so this only appends."""
    key = f"{index:03d}_batch.parquet"
    with tempfile.NamedTemporaryFile(suffix=".parquet") as tmp:
        frame.drop(columns=["_segment"]).to_parquet(tmp.name, index=False)
        subprocess.run(
            ["aws", "s3", "cp", tmp.name, f"{s3_prefix}/{key}", "--only-show-errors"],
            check=True,
        )
    print(
        f"  [{datetime.now().strftime('%H:%M:%S')}] {key}: {len(frame)} rows "
        f"(through {frame['timestamp'].max()})"
    )


# Batch numbering starts at 100 so it can never collide with the history objects
# written by prepare-dataset.sh (000_, 001_).
published = 0
batch_index = 100
print("\n  Publishing. Ctrl+C to stop.\n")
try:
    while published < len(pending):
        due_through = data_clock()
        due = pending.iloc[published:]
        due = due[due["timestamp"] <= due_through]
        if len(due):
            upload(due, batch_index)
            batch_index += 1
            published += len(due)
        else:
            remaining = pending.iloc[published]["timestamp"]
            wait = (remaining - due_through).total_seconds() / rate
            if wait > interval:
                print(
                    f"  [{datetime.now().strftime('%H:%M:%S')}] idle — next "
                    f"observation in {pd.Timedelta(seconds=wait)}"
                )
        if published < len(pending):
            time.sleep(interval)
except KeyboardInterrupt:
    print(f"\n  Stopped. {published}/{len(pending)} observations published.")
    sys.exit(0)

print(f"\n  Complete. {published} observations published in {batch_index - 100} batches.")
PYTHON
