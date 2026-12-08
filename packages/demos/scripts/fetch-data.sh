#!/usr/bin/env bash
# fetch-data.sh — Materialise a demo source dataset as processed parquet.
#
# One script per source, selected with --source. Every source lands in the same
# hive-partitioned shape that build_replay.py reads, so scenarios differ only in
# which source and which slice they name.
#
# Resolution order, cheapest first:
#   1. local processed dir already populated  -> nothing to do
#   2. S3 cache present                       -> sync down, no external fetch
#   3. neither                                -> fetch from source, then seed cache
#
# Preferring the S3 cache keeps the upstream out of the critical path — GitHub
# throttles AWS egress ranges, and the DMA archives are large — so only the first
# person to run this pays the download. The processed parquet is independent of any
# scenario's timing parameters, which is what makes it shareable.
#
# Usage:
#   ./fetch-data.sh [--source omtad|dma] [OPTIONS]
#
# Options:
#   --source NAME      omtad (default) or dma
#   --refresh-cache    Rebuild from source, ignoring local and S3 copies
#   --no-cache-seed    Do not push the result to the S3 cache
#
# DMA-specific. Three routes, cheapest first; the default needs nothing local:
#   (default)          Download the TrAISformer processed pickles from their public
#                      repository (~49 MB), already on the 10-minute grid. These are
#                      the exact files the rendezvous runbook's measurements were
#                      taken on.
#   --pkl-dir DIR      Use ct_dma_*.pkl already on disk. Also honours $DMA_PKL_DIR.
#   --from-archives    Build from the Danish Maritime Authority's own monthly
#                      archives instead. Depends on no third party, but the 2019
#                      months are 16-18 GB each and the DMA publishes no daily
#                      archives for that year.
#   --months "3"       Months to fetch with --from-archives (default: 3)
#   --days "..."       Comma-separated YYYY-MM-DD to process with --from-archives
#
# Environment:
#   S3_BUCKET      Required for cache use; without it the cache is skipped.
#   DMA_PKL_DIR    Default --pkl-dir.
#
# Outputs:
#   $PROJECT_ROOT/data/<source>/raw/        source downloads (only on a cache miss)
#   $PROJECT_ROOT/data/<source>/processed/  hive-partitioned parquet

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

SOURCE="omtad"
REFRESH_CACHE=false
CACHE_SEED=true
PKL_DIR="${DMA_PKL_DIR:-}"
FROM_ARCHIVES=false
MONTHS="3"
DAYS=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --source) SOURCE="$2"; shift 2 ;;
        --refresh-cache) REFRESH_CACHE=true; shift ;;
        --no-cache-seed) CACHE_SEED=false; shift ;;
        --pkl-dir) PKL_DIR="$2"; shift 2 ;;
        --from-archives) FROM_ARCHIVES=true; shift ;;
        --months) MONTHS="$2"; shift 2 ;;
        --days) DAYS="$2"; shift 2 ;;
        *) echo "Unknown arg: $1" >&2; exit 1 ;;
    esac
done

case "$SOURCE" in
    omtad|dma) ;;
    *) echo "Unknown --source '$SOURCE' (expected omtad or dma)" >&2; exit 1 ;;
esac

# Load .env for S3_BUCKET and AWS credentials. .env wins over ambient AWS_* vars:
# the surrounding shell may carry a different identity that cannot write here.
if [[ -f "$PROJECT_ROOT/.env" ]]; then
    if [[ -z "${S3_BUCKET:-}" ]]; then
        S3_BUCKET=$(grep '^S3_BUCKET=' "$PROJECT_ROOT/.env" | cut -d= -f2- || true)
        export S3_BUCKET
    fi
    if grep -q '^AWS_ACCESS_KEY_ID=' "$PROJECT_ROOT/.env"; then
        eval "$(grep '^AWS_' "$PROJECT_ROOT/.env" | sed 's/^/export /')"
    fi
fi

DATA_DIR="$PROJECT_ROOT/data/$SOURCE"
RAW_DIR="$DATA_DIR/raw"
PROCESSED_DIR="$DATA_DIR/processed"
CACHE_URI="s3://${S3_BUCKET:-unset}/replay/cache/${SOURCE}-processed"

OMTAD_REPO="https://github.com/EdithCowan/OMTAD.git"

echo "=== Source: $SOURCE ==="
echo "  Processed dir: $PROCESSED_DIR"
if [[ -n "${S3_BUCKET:-}" ]]; then
    echo "  Cache:         $CACHE_URI"
else
    echo "  Cache:         disabled (S3_BUCKET not set)"
fi
echo

have_processed() {
    [[ -d "$PROCESSED_DIR" ]] \
        && [[ "$(find "$PROCESSED_DIR" -name '*.parquet' 2>/dev/null | wc -l)" -gt 0 ]]
}

cache_available() {
    [[ -n "${S3_BUCKET:-}" ]] \
        && aws s3 ls "$CACHE_URI/" > /dev/null 2>&1 \
        && [[ -n "$(aws s3 ls "$CACHE_URI/" --recursive 2>/dev/null | head -1)" ]]
}

if [[ "$REFRESH_CACHE" == "true" ]]; then
    echo "→ --refresh-cache: rebuilding from source"
    rm -rf "$PROCESSED_DIR"
fi

if have_processed; then
    echo "→ Processed parquet already present"
    exit 0
fi

if [[ "$REFRESH_CACHE" != "true" ]] && cache_available; then
    echo "→ Restoring from S3 cache..."
    if aws s3 sync "$CACHE_URI/" "$PROCESSED_DIR/" --only-show-errors; then
        echo "  Done. Skipped the source fetch entirely."
        exit 0
    fi
    echo "  Cache restore failed; falling back to source." >&2
    rm -rf "$PROCESSED_DIR"
fi

cd "$PROJECT_ROOT"

if [[ "$SOURCE" == "omtad" ]]; then
    if [[ ! -d "$RAW_DIR/West Grid" ]]; then
        echo "→ Cloning OMTAD (~136MB)..."
        mkdir -p "$RAW_DIR"
        git clone --depth 1 "$OMTAD_REPO" "$RAW_DIR"
        echo "  $(find "$RAW_DIR/West Grid" -name '*.csv' | wc -l) CSV files."
    else
        echo "→ OMTAD already cloned at $RAW_DIR"
    fi
    echo "→ Preprocessing to parquet..."
    uv run python3 "$SCRIPT_DIR/process_omtad.py" \
        --input "$RAW_DIR/West Grid" --output "$PROCESSED_DIR"
else
    # Three routes. The pickles are preferred because they are already on the
    # 10-minute grid the documented settings assume, and are ~49 MB against 16-18 GB
    # for a month of archives. --from-archives is for anyone who would rather not
    # depend on a third-party mirror, or who wants ship types and names, which the
    # pickles do not carry.
    if [[ "$FROM_ARCHIVES" == "true" ]]; then
        echo "→ Preprocessing from the DMA monthly archives (months: $MONTHS)."
        echo "  The 2019 archives are 16-18 GB each. Only the requested days are"
        echo "  parsed, but the whole month still downloads — the DMA publishes no"
        echo "  daily archives for 2019."
        # shellcheck disable=SC2086
        uv run python3 "$SCRIPT_DIR/process_dma.py" \
            --from-raw "$RAW_DIR" --months $MONTHS \
            ${DAYS:+--days "$DAYS"} --output "$PROCESSED_DIR"
    elif [[ -n "$PKL_DIR" ]] && compgen -G "$PKL_DIR/ct_dma_*.pkl" > /dev/null; then
        echo "→ Preprocessing from TrAISformer pickles already on disk ($PKL_DIR)..."
        uv run python3 "$SCRIPT_DIR/process_dma.py" \
            --from-pkl "$PKL_DIR" --output "$PROCESSED_DIR"
    else
        if [[ -n "$PKL_DIR" ]]; then
            echo "  No ct_dma_*.pkl in '$PKL_DIR' — downloading them instead." >&2
        fi
        echo "→ Downloading the TrAISformer pickles (~49 MB)..."
        uv run python3 "$SCRIPT_DIR/process_dma.py" \
            --download-pkl "$RAW_DIR/pkl" --output "$PROCESSED_DIR"
    fi
fi

if [[ -n "${S3_BUCKET:-}" ]] && [[ "$CACHE_SEED" == "true" ]]; then
    echo "→ Seeding the S3 cache..."
    if aws s3 sync "$PROCESSED_DIR/" "$CACHE_URI/" --only-show-errors; then
        echo "  Done. Others will restore from S3 rather than refetching."
    else
        echo "  Warning: cache seed failed (non-fatal)." >&2
    fi
fi
