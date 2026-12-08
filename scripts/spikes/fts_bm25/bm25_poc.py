"""POC for the BM25 spike in the document-viewing ADR (§3.3).

The ADR's design is one read-only DuckDB ``fts`` index file per chunk dataset,
stored in S3 beside its Parquet and attached by Xylem at search time. This POC
answers the spike's open questions:

1. **Ranking across files.** ``match_bm25`` can't be called through an attached
   database: its body names its index tables without a catalog, so it only
   resolves after ``USE``. Per-file scores also aren't comparable, because each
   file computes term rarity (IDF) from its own documents. ``verify`` checks
   that one SQL query over the index tables of N attached files gives *global*
   BM25: the same scores as ``match_bm25`` on one merged index of all the rows.
2. **Read pattern and cost.** ``bench`` times attach and query for N documents,
   locally and over HTTP. Over HTTP it serves the files from a local
   range-capable server and counts bytes and requests, which shows whether
   DuckDB reads a remote database file in parts or downloads it whole. With
   ``--s3-prefix`` it also uploads the files and times the same over S3.

Usage, from the repo root:

    uv run python scripts/spikes/fts_bm25/bm25_poc.py verify
    uv run python scripts/spikes/fts_bm25/bm25_poc.py bench --docs 1 10 50
    uv run python scripts/spikes/fts_bm25/bm25_poc.py bench --docs 10 \\
        --s3-prefix s3://<dev-bucket>/fts-spike

The corpus is synthetic and deterministic (seeded). Planted topic words occur
at different rates in different documents, so per-file IDF really differs.
"""

from __future__ import annotations

import argparse
import email.utils
import random
import re
import statistics
import tempfile
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb

K1 = 1.2
B = 0.75
TOP_K = 10
SEED = 7
TOPIC_WORDS = [
    "corrosion",
    "fender",
    "berth",
    "certificate",
    "expired",
    "inspection",
    "mooring",
    "ballast",
    "hull",
    "crane",
]
QUERIES = [
    "corrosion on the fender",
    "expired certificate",
    "mooring crane inspection",
    "ballast hull",
]
SYLLABLES = "ka lo mi ra te zu po ne sa vi do fe gu hi jo be ri ta no ex".split()


# --- synthetic corpus ---------------------------------------------------------


def make_vocabulary(rng: random.Random, size: int) -> list[str]:
    """Return ``size`` distinct pseudo-words built from syllables."""
    words: set[str] = set()
    while len(words) < size:
        words.add("".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 4))))
    return sorted(words)


def make_document_rows(
    doc_index: int,
    n_docs: int,
    pages: int,
    chunks_per_page: int,
    words_per_chunk: int,
    vocabulary: list[str],
    cum_weights: list[float],
) -> list[tuple[str, str, int, str, str]]:
    """Build one document's chunk rows: (block_id, document_id, page, type, text).

    Topic words are planted with a per-document rate, so documents differ in
    how often each one occurs, which makes per-file IDF differ.
    """
    rng = random.Random(SEED * 1000 + doc_index)
    document_id = f"doc{doc_index:03d}"
    topic_rate = 0.02 + 0.3 * (doc_index + 1) / n_docs
    doc_topics = rng.sample(TOPIC_WORDS, k=4)
    rows = []
    for page in range(1, pages + 1):
        for chunk in range(chunks_per_page):
            words = rng.choices(vocabulary, cum_weights=cum_weights, k=words_per_chunk)
            if rng.random() < topic_rate:
                for _ in range(rng.randint(1, 3)):
                    words[rng.randrange(len(words))] = rng.choice(doc_topics)
            block_id = f"{document_id}-p{page:04d}-c{chunk:02d}"
            rows.append((block_id, document_id, page, "LAYOUT_TEXT", " ".join(words)))
    return rows


def make_corpus(
    n_docs: int, pages: int, chunks_per_page: int, words_per_chunk: int
) -> list[list[tuple[str, str, int, str, str]]]:
    """Build ``n_docs`` documents' chunk rows with a Zipf-like vocabulary."""
    rng = random.Random(SEED)
    vocabulary = make_vocabulary(rng, 20_000)
    cum_weights: list[float] = []
    total = 0.0
    for rank in range(len(vocabulary)):
        total += 1.0 / (rank + 1)
        cum_weights.append(total)
    return [
        make_document_rows(
            i, n_docs, pages, chunks_per_page, words_per_chunk, vocabulary, cum_weights
        )
        for i in range(n_docs)
    ]


# --- index files --------------------------------------------------------------


def build_index_file(path: Path, rows: list[tuple[str, str, int, str, str]]) -> None:
    """Write a DuckDB file with a ``chunks`` table and its fts index (ADR §3.3)."""
    path.unlink(missing_ok=True)
    con = duckdb.connect(str(path))
    try:
        con.execute("LOAD fts")
        con.execute(
            "CREATE TABLE chunks (block_id VARCHAR, document_id VARCHAR, "
            "page INTEGER, block_type VARCHAR, text VARCHAR)"
        )
        con.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
        con.execute("PRAGMA create_fts_index('chunks', 'block_id', 'text')")
        con.execute("CHECKPOINT")
    finally:
        con.close()


def build_files(
    directory: Path, corpus: list[list[tuple[str, str, int, str, str]]]
) -> list[Path]:
    """Build one index file per document; returns their paths in order."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for rows in corpus:
        path = directory / f"{rows[0][1]}.fts.duckdb"
        build_index_file(path, rows)
        paths.append(path)
    return paths


# --- queries ------------------------------------------------------------------


def global_bm25_sql(aliases: list[str], top_k: int = TOP_K) -> str:
    """SQL ranking chunks across attached index files with global BM25.

    Reads the four index tables (``docs``, ``dict``, ``terms``, ``stats``) of
    every attached file. Corpus size, average length, and document frequency
    are summed across files, so IDF reflects the whole corpus. Per-file term
    ids differ, so files are joined on the term string. The query is tokenized
    with the first file's own ``tokenize`` macro, which has no table
    references and so works through an attached database. That only holds if
    every file was built with the same settings (the ADR's settings version).

    The formula mirrors the ``match_bm25`` macro, including its base-10
    ``log``. Aliases are generated by this script, never user input.
    """

    def union(table: str, columns: str) -> str:
        return " UNION ALL ".join(
            f"SELECT '{a}' AS src, {columns} FROM {a}.fts_main_chunks.{table}"
            for a in aliases
        )

    return f"""
WITH tokens AS (
    SELECT DISTINCT stem(unnest({aliases[0]}.fts_main_chunks.tokenize($q)),
                         'porter') AS t
),
stats_all AS ({union("stats", "num_docs, avgdl")}),
corpus AS (
    SELECT sum(num_docs) AS n, sum(num_docs * avgdl) / sum(num_docs) AS avgdl
    FROM stats_all
),
dict_all AS ({union("dict", "termid, term, df")}),
qdict AS (SELECT src, termid, term, df FROM dict_all JOIN tokens ON term = t),
gdf AS (SELECT term, sum(df) AS df FROM qdict GROUP BY term),
terms_all AS ({union("terms", "docid, termid")}),
tf AS (
    SELECT terms_all.src, terms_all.docid, qdict.term, count(*) AS tf
    FROM terms_all JOIN qdict USING (src, termid)
    GROUP BY ALL
),
docs_all AS ({union("docs", "docid, name, len")}),
scored AS (
    SELECT tf.src, tf.docid,
           sum(log(((corpus.n - gdf.df) + 0.5) / (gdf.df + 0.5) + 1)
               * (tf.tf * ($k + 1))
               / (tf.tf + $k * ((1 - $b) + $b * (docs_all.len / corpus.avgdl))))
               AS score
    FROM tf
    JOIN gdf USING (term)
    JOIN docs_all USING (src, docid)
    CROSS JOIN corpus
    GROUP BY tf.src, tf.docid
)
SELECT docs_all.name AS block_id, scored.score
FROM scored JOIN docs_all USING (src, docid)
ORDER BY scored.score DESC, block_id
LIMIT {int(top_k)}
"""


def run_global(
    con: duckdb.DuckDBPyConnection, aliases: list[str], query: str
) -> list[tuple[str, float]]:
    """Run the global BM25 query over the attached ``aliases``."""
    return con.execute(
        global_bm25_sql(aliases), {"q": query, "k": K1, "b": B}
    ).fetchall()


def run_match_bm25(
    con: duckdb.DuckDBPyConnection, alias: str, query: str, top_k: int = TOP_K
) -> list[tuple[str, float]]:
    """Run DuckDB's own ``match_bm25`` on one attached file (needs ``USE``)."""
    con.execute(f"USE {alias}")
    try:
        return con.execute(
            "SELECT block_id, fts_main_chunks.match_bm25(block_id, $q) AS score "
            "FROM chunks WHERE score IS NOT NULL "
            f"ORDER BY score DESC, block_id LIMIT {int(top_k)}",
            {"q": query},
        ).fetchall()
    finally:
        con.execute("USE memory")


def connect(*extensions: str) -> duckdb.DuckDBPyConnection:
    """A fresh in-memory connection (stands in for a Xylem query connection)."""
    con = duckdb.connect()
    for name in ("fts", *extensions):
        con.execute(f"LOAD {name}")
    return con


def attach_all(con: duckdb.DuckDBPyConnection, locations: list[str]) -> list[str]:
    """Attach each location read-only; returns the aliases."""
    aliases = []
    for i, location in enumerate(locations):
        alias = f"d{i}"
        con.execute(f"ATTACH '{location}' AS {alias} (READ_ONLY)")
        aliases.append(alias)
    return aliases


def same_ranking(
    a: list[tuple[str, float]], b: list[tuple[str, float]], rel_tol: float = 1e-9
) -> bool:
    """True if both rankings name the same blocks with the same scores."""
    if [r[0] for r in a] != [r[0] for r in b]:
        return False
    return all(abs(x[1] - y[1]) <= rel_tol * max(1.0, abs(y[1])) for x, y in zip(a, b))


# --- verify -------------------------------------------------------------------


def verify(workdir: Path) -> bool:
    """Check global BM25 across files against match_bm25 on a merged index."""
    corpus = make_corpus(n_docs=5, pages=20, chunks_per_page=10, words_per_chunk=40)
    paths = build_files(workdir / "verify", corpus)
    merged = workdir / "verify" / "merged.fts.duckdb"
    build_index_file(merged, [row for rows in corpus for row in rows])

    con = connect()
    aliases = attach_all(con, [str(p) for p in paths])
    con.execute(f"ATTACH '{merged}' AS merged (READ_ONLY)")

    ok = True
    print("1. Qualified match_bm25 through an attached file (no USE):")
    try:
        con.execute(
            "SELECT d0.fts_main_chunks.match_bm25(block_id, 'hull') FROM d0.chunks"
        ).fetchall()
        print("   works")
    except duckdb.Error as e:
        print(f"   fails, as expected: {str(e).splitlines()[0][:110]}")

    print("2. Our SQL on ONE file vs match_bm25 on that file:")
    for query in QUERIES:
        match = same_ranking(
            run_global(con, ["d0"], query), run_match_bm25(con, "d0", query)
        )
        ok &= match
        print(f"   {query!r:28} {'same' if match else 'DIFFERENT'}")

    print(f"3. Our SQL across {len(aliases)} files vs match_bm25 on one merged index:")
    for query in QUERIES:
        ours = run_global(con, aliases, query)
        match = same_ranking(ours, run_match_bm25(con, "merged", query))
        ok &= match
        print(f"   {query!r:28} {'same' if match else 'DIFFERENT'}")

    print(
        "4. Naive merge (match_bm25 per file, sort by raw score) vs global, "
        f"overlap of top {TOP_K}:"
    )
    for query in QUERIES:
        naive = sorted(
            (row for alias in aliases for row in run_match_bm25(con, alias, query)),
            key=lambda r: (-r[1], r[0]),
        )[:TOP_K]
        overlap = len(
            {r[0] for r in naive} & {r[0] for r in run_global(con, aliases, query)}
        )
        print(f"   {query!r:28} {overlap}/{TOP_K}")

    con.close()
    print("PASS" if ok else "FAIL")
    return ok


# --- bench --------------------------------------------------------------------


class _Counters:
    """Request and byte counts, shared by the HTTP handler threads."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: dict[str, int] = {}
        self.bytes_sent = 0

    def add(self, method: str, nbytes: int) -> None:
        with self.lock:
            self.requests[method] = self.requests.get(method, 0) + 1
            self.bytes_sent += nbytes

    def snapshot(self) -> tuple[int, int]:
        """Return (total requests, bytes sent) so far."""
        with self.lock:
            return sum(self.requests.values()), self.bytes_sent


class _RangeHandler(BaseHTTPRequestHandler):
    """Serves files from ``root`` with single-range support, counting traffic.

    HTTP/1.1 keep-alive with Nagle off, closer to how S3 behaves. Python's
    default HTTP/1.0 server showed a fixed ~2 s stall on the first query, and
    keep-alive with Nagle on stalled ~200 ms per file. Both are artifacts of
    this test server. Trust its byte and request counts, and take latency
    numbers from the S3 mode.
    """

    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def __init__(self, *args, root: Path, counters: _Counters, **kwargs) -> None:
        self.root = root
        self.counters = counters
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args) -> None:
        """Silence per-request logging."""

    def do_HEAD(self) -> None:
        """Serve headers only."""
        self._serve(head=True)

    def do_GET(self) -> None:
        """Serve the whole file or one byte range."""
        self._serve(head=False)

    def _serve(self, head: bool) -> None:
        path = (self.root / self.path.lstrip("/").split("?")[0]).resolve()
        if self.root.resolve() not in path.parents or not path.is_file():
            self.send_error(404)
            return
        stat = path.stat()
        start, end, status = 0, stat.st_size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2) or end), end)
            else:
                start = max(0, stat.st_size - int(match.group(2)))
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header(
            "Last-Modified", email.utils.formatdate(stat.st_mtime, usegmt=True)
        )
        self.send_header("ETag", f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"')
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{stat.st_size}")
        self.end_headers()
        self.counters.add(self.command, 0 if head else length)
        if not head:
            with path.open("rb") as f:
                f.seek(start)
                self.wfile.write(f.read(length))


def serve_directory(root: Path) -> tuple[ThreadingHTTPServer, _Counters]:
    """Start a range-capable HTTP server for ``root`` on a free local port."""
    counters = _Counters()
    handler = partial(_RangeHandler, root=root, counters=counters)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, counters


def upload_to_s3(paths: list[Path], s3_prefix: str) -> list[str]:
    """Upload index files under ``s3_prefix``; returns their s3:// locations."""
    import boto3  # noqa: PLC0415 - only needed for the optional S3 mode

    bucket, _, prefix = s3_prefix.removeprefix("s3://").partition("/")
    client = boto3.client("s3")
    locations = []
    for path in paths:
        key = f"{prefix.rstrip('/')}/{path.name}".lstrip("/")
        client.upload_file(str(path), bucket, key)
        locations.append(f"s3://{bucket}/{key}")
    return locations


def time_download_then_attach(
    locations: list[str], directory: Path, threads: int = 16
) -> dict[str, float]:
    """Download index files from S3 in parallel, then attach them locally.

    The alternative to attaching straight from S3: the same bytes, fetched
    concurrently instead of a few sequential range reads per file. Returns
    the download time plus the local attach and query times.
    """
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    import boto3  # noqa: PLC0415 - only needed for the optional S3 mode

    client = boto3.client("s3")
    directory.mkdir(parents=True, exist_ok=True)

    def fetch(location: str) -> str:
        bucket, _, key = location.removeprefix("s3://").partition("/")
        target = directory / Path(key).name
        client.download_file(bucket, key, str(target))
        return str(target)

    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        local_paths = list(pool.map(fetch, locations))
    download_s = time.perf_counter() - t
    result = time_search(local_paths, (), [])
    result["download_s"] = download_s
    return result


def s3_secret_statement() -> str:
    """A ``CREATE SECRET`` with credentials resolved by boto3.

    DuckDB's ``credential_chain`` provider uses the AWS C++ SDK, which is
    stricter than boto3 about the shared credentials file (it rejects
    upper-case key names, for example). Resolving with boto3 and passing the
    result explicitly makes the S3 mode work wherever the upload did. The
    statement holds live credentials: run it, never print or log it.
    """
    import boto3  # noqa: PLC0415 - only needed for the optional S3 mode

    session = boto3.Session()
    creds = session.get_credentials().get_frozen_credentials()

    def quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    parts = [
        "TYPE s3",
        f"KEY_ID {quote(creds.access_key)}",
        f"SECRET {quote(creds.secret_key)}",
        f"REGION {quote(session.region_name or 'us-east-1')}",
    ]
    if creds.token:
        parts.append(f"SESSION_TOKEN {quote(creds.token)}")
    return f"CREATE SECRET ({', '.join(parts)})"


def time_search(
    locations: list[str],
    extensions: tuple[str, ...],
    setup: list[str],
    counters: _Counters | None = None,
) -> dict[str, float]:
    """Attach ``locations`` on a fresh connection; time attach, cold, and warm.

    With ``counters`` (HTTP mode), also records the bytes read by the attach,
    by the first (cold) query, and by the warm queries after it.
    """

    def sent() -> int:
        return counters.snapshot()[1] if counters else 0

    con = connect(*extensions)
    for statement in setup:
        con.execute(statement)
    b0 = sent()
    t0 = time.perf_counter()
    aliases = attach_all(con, locations)
    t1 = time.perf_counter()
    b1 = sent()
    run_global(con, aliases, QUERIES[0])
    t2 = time.perf_counter()
    b2 = sent()
    warm = []
    for query in QUERIES[1:] * 2:
        t = time.perf_counter()
        run_global(con, aliases, query)
        warm.append(time.perf_counter() - t)
    b3 = sent()
    con.close()
    return {
        "attach_s": t1 - t0,
        "cold_query_s": t2 - t1,
        "warm_query_s": statistics.median(warm),
        "attach_bytes": b1 - b0,
        "cold_bytes": b2 - b1,
        "warm_bytes": b3 - b2,
    }


def bench(
    workdir: Path, doc_counts: list[int], pages: int, s3_prefix: str | None
) -> None:
    """Time attach and search over N documents, locally, over HTTP, and S3."""
    for n_docs in doc_counts:
        t = time.perf_counter()
        corpus = make_corpus(n_docs, pages, chunks_per_page=12, words_per_chunk=50)
        paths = build_files(workdir / f"bench-{n_docs}", corpus)
        build_s = time.perf_counter() - t
        total_bytes = sum(p.stat().st_size for p in paths)
        chunks = sum(len(rows) for rows in corpus)
        print(
            f"\n== {n_docs} document(s) x {pages} pages: {chunks:,} chunks, "
            f"{total_bytes / 1e6:.1f} MB of index files, built in {build_s:.1f}s"
        )

        local = time_search([str(p) for p in paths], (), [])
        print(f"   local  {_fmt(local)}")

        server, counters = serve_directory(paths[0].parent)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        http_result = time_search(
            [f"{base}/{p.name}" for p in paths], ("httpfs",), [], counters
        )
        requests, sent = counters.snapshot()
        server.shutdown()
        print(f"   http   {_fmt(http_result)}")
        print(
            f"          {requests:,} requests, {sent / 1e6:.1f} MB read "
            f"({100 * sent / total_bytes:.0f}% of the files): "
            f"attach {http_result['attach_bytes'] / 1e6:.1f} MB, "
            f"cold query {http_result['cold_bytes'] / 1e6:.1f} MB, "
            f"warm queries {http_result['warm_bytes'] / 1e6:.1f} MB"
        )

        if s3_prefix:
            locations = upload_to_s3(paths, f"{s3_prefix.rstrip('/')}/bench-{n_docs}")
            s3_result = time_search(locations, ("httpfs",), [s3_secret_statement()])
            print(f"   s3     {_fmt(s3_result)}")
            fetched = time_download_then_attach(
                locations, workdir / f"downloaded-{n_docs}"
            )
            print(
                f"   s3 download in parallel {fetched['download_s'] * 1000:.0f} ms, "
                f"then local {_fmt(fetched)}"
            )


def _fmt(result: dict[str, float]) -> str:
    return (
        f"attach {result['attach_s'] * 1000:7.0f} ms   "
        f"cold query {result['cold_query_s'] * 1000:7.0f} ms   "
        f"warm query {result['warm_query_s'] * 1000:7.0f} ms"
    )


# --- main ---------------------------------------------------------------------


def main() -> None:
    """Parse arguments and run ``verify`` or ``bench``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workdir", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("verify", help="check global BM25 against match_bm25")
    bench_parser = sub.add_parser("bench", help="time attach and search")
    bench_parser.add_argument("--docs", type=int, nargs="+", default=[1, 10, 50])
    bench_parser.add_argument("--pages", type=int, default=300)
    bench_parser.add_argument("--s3-prefix", default=None)
    args = parser.parse_args()

    for name in ("fts", "httpfs", "aws"):
        duckdb.execute(f"INSTALL {name}")
    print(f"duckdb {duckdb.__version__}")

    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="fts-bm25-poc-"))
    print(f"workdir {workdir}")
    if args.command == "verify":
        raise SystemExit(0 if verify(workdir) else 1)
    bench(workdir, args.docs, args.pages, args.s3_prefix)


if __name__ == "__main__":
    main()
