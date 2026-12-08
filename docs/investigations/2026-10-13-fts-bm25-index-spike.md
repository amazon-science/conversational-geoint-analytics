# BM25 index files per chunk dataset: what the spike measured

**Date:** 2026-10-13
**Status:** Spike complete. **Not adopted:** the
[document-viewing ADR, §3.3](../adrs/2026/q4/document-viewing-and-citations.md#33-search-the-agents-existing-tools)
relies on the agent's existing tools (SQL over the chunk rows) instead of a
search layer. Kept as a record, and as the measured design to start from if
relevance becomes a problem.
**Affected:** Xylem document search (`documents.search`), `roots-text-analysis`
(index build), DuckDB `fts` extension
**Trigger:** the ADR's BM25 stage. Its spike asked whether `match_bm25` works
through an attached database, and whether a remote index file is read in parts
or downloaded whole.

## TL;DR

The ADR proposed one read-only DuckDB `fts` index file per chunk dataset,
stored in S3 beside its Parquet and attached by Xylem at search time. The
format works. The access pattern needs to change:

1. **`match_bm25` can't rank across files.** It fails when called through an
   attached database. Even used one file at a time, each file's scores use its
   own term rarity, so merging them by score drops up to half of the right
   results. **Our own BM25 SQL over the index tables of all attached files
   reproduces `match_bm25` on a single merged index exactly.**
2. **A remote index file is effectively downloaded whole.** About half is read
   on `ATTACH` and the rest on the first query. After that, nothing more is
   read.
3. **Attaching straight from S3 is slow:** about 300–350 ms per file, one file
   after another, so 18 s for 50 documents. **Downloading the same files in
   parallel and attaching them locally takes 0.54 s** for 50 documents,
   20–35× faster. Warm searches take 25 ms.

Design if this is built: Xylem keeps index files in a local disk cache,
fetches missing files in parallel, attaches them locally, and ranks with its own
global BM25 SQL. The ADR chose not to build it (see Status).

## Setup

- **Code:** `scripts/spikes/fts_bm25/bm25_poc.py` (`verify` and `bench`
  subcommands), with run instructions in the README beside it.
- **DuckDB:** 1.5.5 from the repo environment, with the `fts` and `httpfs`
  extensions.
- **Corpus:** synthetic and seeded. Each document is 300 pages × 12 chunks ×
  50 words (3,600 chunks), drawn from a Zipf-like vocabulary of 20,000
  pseudo-words. Ten topic words (`corrosion`, `fender`, `certificate`, ...) are
  planted at a different rate in each document, so per-file term rarity
  genuinely differs.
- **Index file:** a `chunks` table (`block_id`, `document_id`, `page`,
  `block_type`, `text`) plus `PRAGMA create_fts_index('chunks', 'block_id',
  'text')`, as the ADR described.
- **Queries:** `corrosion on the fender`, `expired certificate`,
  `mooring crane inspection`, `ballast hull`. Top 10.
- **S3:** `s3://fangorn-dev-local-<user>/fts-spike/` in `us-east-1`, run from an
  EC2 host in `us-east-1`. The test files are kept there, and locally in
  `/tmp/fts-bm25-poc`, for further runs.

## Experiments

### 1. Calling `match_bm25` through an attached file

Build one index file, attach it read-only to a fresh in-memory connection (as
Xylem would), and call the macro.

| Call | Result |
|---|---|
| `d0.fts_main_chunks.match_bm25(block_id, 'corrosion berth')` | **Fails:** `Table with name "fts_main_chunks.terms" does not exist because schema "fts_main_chunks" does not exist` |
| `USE d0`, then `fts_main_chunks.match_bm25(...)` | Works |
| `SET search_path = 'd0.main,d0.fts_main_chunks'`, then the call | Works |

**Why:** the macro's body names its tables as `fts_main_chunks.terms` with no
database, so it only resolves when the file is the default database. Every
index file has a schema called `fts_main_chunks`, so `USE` and `search_path`
only ever reach one file at a time. A search over N documents would need N
separate queries.

### 2. What the index is made of

`duckdb_functions()` shows the two macros the `fts` extension generates:

- **`tokenize`:** `lower(strip_accents(s))`, punctuation and digits replaced
  with spaces, split on whitespace. It references no tables.
- **`match_bm25`:** stems each query token (Porter), looks it up in `dict`,
  counts term frequency from `terms`, and scores with
  `log(((N − df) + 0.5) / (df + 0.5) + 1) × tf·(k + 1) / (tf + k·(1 − b + b·len/avgdl))`,
  using `N` and `avgdl` from `stats`. `log` is base 10. Defaults are
  `k = 1.2`, `b = 0.75`.

The index is four plain tables:

| Table | Columns | Rows in one 300-page document |
|---|---|---|
| `docs` | `docid, name, len` (`name` = `block_id`) | 3,600 |
| `dict` | `termid, term, df` | ~16,000 |
| `terms` | `docid, fieldid, termid`, one row per token | ~180,000 |
| `stats` | `num_docs, avgdl` | 1 |

So BM25 can be computed with ordinary SQL over these tables, without the
macro.

### 3. Global BM25 with our own SQL

`global_bm25_sql()` unions the four tables across every attached file. It sums
corpus size, total length, and document frequency across files. Files are
joined on the term string, because term ids are numbered per file. It applies
the macro's formula, and tokenizes the query with the first file's `tokenize`
macro, which works through `ATTACH` because it has no table references.

`verify` compares it against DuckDB's own macro:

| Comparison | Result (4 queries) |
|---|---|
| Our SQL on one file vs `match_bm25` on that file | Same top 10, scores within 1e-9 |
| Our SQL across 5 files vs `match_bm25` on **one merged index** of the same rows | Same top 10, scores within 1e-9 |
| Naive merge: `match_bm25` per file, sorted by raw score, vs the global ranking | Overlap 8, 10, 5, and 10 of 10 |

The second row is the important one. Ranking across N files with our SQL gives
exactly the result a single index over all the documents would. The naive merge
loses up to half the right results, because a term that is rare in one file
scores high there even if it is common across the corpus.

### 4. Read pattern of a remote index file

The files were served from a local HTTP server that supports range requests
and counts bytes. Bytes were recorded at each stage:

| Documents | Index files | Requests | Read on `ATTACH` | First query | Later queries |
|---|---|---|---|---|---|
| 1 | 2.6 MB | 13 | 1.3 MB | 1.3 MB | 0 |
| 10 | ~27 MB | 130 | 13.2 MB | 13.1 MB | 0 |
| 50 | ~137 MB | 650 | 66.2 MB | 65.5 MB | 0 |

DuckDB reads in 256 KB blocks, about 13 requests per file, and ends up reading
91–100% of every file. Attaching reads the catalog and metadata, about half the
file. The first query scans the whole `terms` table, which isn't ordered by
term, so no range of it can be skipped. Later queries read nothing, because the
bytes stay in the DuckDB instance's in-memory cache.

Where the space goes in one file (ten 256 KB blocks): `terms` takes 3 blocks
and the `chunks` text copy takes 2. The query never reads `chunks`, but it is
downloaded anyway.

### 5. Real S3: attach directly vs. download in parallel

| Documents | Attach from S3 | First query | Later queries | Parallel download (16 threads) | Then local attach + first query |
|---|---|---|---|---|---|
| 1 | 296–373 ms | 153–222 ms | 8 ms | 82 ms | 1 + 10 ms |
| 10 | 3.1–3.3 s | 189–198 ms | 11–12 ms | 157 ms | 9 + 13 ms |
| 50 | 17.3–17.7 s | 505–507 ms | 25 ms | 457 ms | 42 + 37 ms |

Ranges are across two runs. Attaching from S3 costs about 300–350 ms per file,
and `ATTACH` statements run one after another. That fits about 6–7 sequential
256 KB range reads per file at S3 first-byte latency. Since the files are read
almost whole anyway, fetching each one in a single parallel download moves the
same bytes about 20–35× faster.

### 6. Build cost and size

| Documents | Chunks | Index files | Build time |
|---|---|---|---|
| 1 | 3,600 | 2.6 MB | 1.3 s |
| 10 | 36,000 | ~27 MB | 10 s |
| 50 | 180,000 | ~137 MB | 52 s |

About 1 s and 2.7 MB per 300-page document. Building happens once, when the
chunk dataset is written, so it fits inside the extraction call.

## Decisions

These apply only if the BM25 stage is built later.

1. **Rank with our own global BM25 SQL, not `match_bm25`.** One query over all
   candidate files. Keep the ADR's settings-version annotation, and refuse to
   mix files built with different tokenizer settings, since the query uses one
   file's tokenizer for all of them.
2. **Xylem keeps index files in a local disk cache, and never attaches from S3
   directly.**
   - **Cache:** least-recently-used eviction, a size cap, on an ephemeral
     volume, keyed by dataset id plus settings version.
   - **On a search:** missing files are downloaded in parallel, then attached
     read-only from local disk.
   - **Staleness:** files never change, so cached entries never go stale. They
     only need evicting, or removing when their dataset is deleted.
3. **Leave the `chunks` text table out of the index file.** Text, page, and
   bbox come from the Parquet, and the index tables already carry `block_id`
   (`docs.name`). That saves about 20% per file.
4. **No merged per-workspace index for now.** With parallel download, 50
   separate files are searchable in about 0.5 s cold and 25 ms warm.

## Honest limits

- **Synthetic text.** Pseudo-words under Porter stemming don't behave like
  English. Sizes, timings, and parity hold, but relevance has to be measured on
  real Textract output (the ADR's keyword-vs-BM25 eval).
- **Local HTTP server artifacts.** The Python test server caused its own stalls:
  a fixed ~2 s first query with HTTP/1.0, and ~200 ms per file with keep-alive
  and Nagle's algorithm on. Even after fixing both, its first-query times
  varied from 231 to 1,026 ms for 10 documents between runs. Its byte and
  request counts are reliable; its latencies aren't. The S3 numbers are the
  real ones.
- **One host, one region, two runs.** No pod resource limits, no concurrent
  searches, no cache eviction were exercised.
- **Dropping `chunks` is untested.** DuckDB may not shrink a file after
  `DROP TABLE`, so the plan is to build in a scratch file and copy only the
  `fts_main_chunks` schema into the shipped file. That needs a check.

## Follow-ups

- Real-document run: a few real PDFs through `AnalyzeDocument`, then the same
  `verify` and `bench`.
- Build the index file without the `chunks` table, and confirm the size drop.
- Exercise the Xylem disk cache: eviction, size cap, concurrent searches
  sharing one directory, and a cold pod after a restart.
- Language settings: Porter stemming and English stopwords are the defaults
  (ADR §6 open question).
