# Spike: BM25 index file per chunk dataset

POC for the BM25 spike behind
`docs/adrs/2026/q4/document-viewing-and-citations.md` (§3.3). The design tested
is one read-only DuckDB `fts` index file per chunk dataset, stored in S3 beside
its Parquet. The ADR did not adopt it (the agent's existing SQL tools are
enough), so this is kept as a record.

**Results and decisions:**
`docs/investigations/2026-10-13-fts-bm25-index-spike.md`. In short: rank with
our own global BM25 SQL across files rather than `match_bm25`, and download
index files in parallel to a local cache instead of attaching them from S3.

## What it does

- `verify` checks that `global_bm25_sql()`, one query over the index tables of
  N attached files, gives the same top 10 and scores as `match_bm25` on one
  merged index of the same rows. It also shows that calling `match_bm25`
  through an attached file fails, and how far a naive per-file merge is off.
- `bench` builds 1, 10, and 50 synthetic 300-page documents and times attach,
  first query, and later queries in three ways:
  - **local:** files on local disk;
  - **http:** a local range-capable HTTP server that counts bytes per stage.
    Trust its byte counts, not its latency;
  - **s3** (with `--s3-prefix`): uploads the files, attaches them from S3, and
    also times a parallel download followed by a local attach.

## Run it

From the repo root:

```bash
uv run python scripts/spikes/fts_bm25/bm25_poc.py verify
uv run python scripts/spikes/fts_bm25/bm25_poc.py bench --docs 1 10 50

# Real S3. Needs AWS credentials and a dev bucket in the host's region.
AWS_REGION=us-east-1 uv run python scripts/spikes/fts_bm25/bm25_poc.py \
    bench --docs 1 10 50 --s3-prefix s3://<dev-bucket>/fts-spike
```

Add `--workdir <dir>` to keep the generated files. Otherwise they go to a new
temporary directory. The S3 mode resolves credentials with boto3 and passes
them to DuckDB as an explicit secret. The statement holds live credentials and
is never printed.
