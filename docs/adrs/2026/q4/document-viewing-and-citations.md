# Document viewing with cited, bounding-boxed answers

> **Status:** Draft
> **Component:** Roots (text-analysis), Xylem, Entmoot, Heartwood, UI
> **Author:** Platform Team
> **Created:** 2026-10-01
> **Builds on:** `roots-text-analysis` (`AnalyzeDocument`), Xylem presigned
> upload / download
> **Constraint:** synchronous Textract only (`AnalyzeDocument`), as a design
> requirement. The asynchronous pair (`StartDocumentAnalysis` /
> `GetDocumentAnalysis`) is out of scope for this feature.
> **Investigation:** [BM25 index file spike](../../../investigations/2026-10-13-fts-bm25-index-spike.md),
> considered and not adopted (§3.3) · POC: `scripts/spikes/fts_bm25/README.md`

## Summary

Usecase: An analyst asks the chat a question that only a document in the workspace can answer. The agent finds the relevant passages, answers, and cites them. Each
citation opens the original document on the right page with the cited region
outlined.

### What we're implementing

| Area | Recommended solution | Details |
|---|---|---|
| **Extraction** | Synchronous Textract only (`AnalyzeDocument`), one call per page. Multi-page PDF/TIFF is split into pages. Large documents are extracted in page ranges to fit the tool-call budget | §2.1 |
| **Storage** | Chunk-level rows (paragraphs, tables, form fields, each with one bbox) in a workspace dataset, linked to the original document by `provenance.parent_ids`. No separate search store | §2.2, §3.1 |
| **Permissions** | Workspace membership plus Warden grants, as for every other dataset. Sync has no job ids, so there is nothing new to bind | §2.3 |
| **Citations** | The agent cites block ids, never coordinates. Xylem's `ResolveCitations` checks access and reads page and bbox from the row. Citations persist with the chat | §1 step 3, §3.2 |
| **Search** | No new search layer. The agent uses the tools it already has: `SearchDatasets` to find a document's chunk dataset, then SQL (`analytics.sql` / `RunSQLQuery`) over the chunk rows. No BM25, vector, or semantic search. A BM25 design was spiked and is kept as a record in case relevance becomes a problem | §3.3 |
| **UI** | The original document in the artifacts viewport, with the cited regions outlined. Upload stays in the existing Document Upload viewport | §2.4, §3.4 |

### Delivery estimate

About **3 sprints end to end**, with one owner per track. The tracks are the
board sections in §5. They overlap, because Track B needs Track A's chunk rows.
This is a planning estimate to confirm with the team.

| Sprint | Track A — extraction (1 sprint) | Track B — citations (2 sprints) | Track C — UI (1 sprint, spread) |
|---|---|---|---|
| **1** | MRs 1–5 (link to source, per-page extraction, page ranges, chunk rows, annotations), plus optional MR 6 | MR 7 (citation fields) | MR 12 (document rendering in artifacts) |
| **2** | — | MRs 8–9 (`ResolveCitations`, `documents.cite`) | MRs 13 and 15 (bbox overlay, open from Documents and explorer) |
| **3** | — | MRs 10–11 (prompt guidance, evals) | MR 14 (chat ↔ artifacts linking), then MR 16 (docs) |

## 1. The user story

An analyst asks the chat a question that only a document in the workspace can
answer. The agent finds the relevant passages, answers, and cites them. Each
citation opens the original document on the right page with the cited region
outlined.

Below is the proposed story, step by step, with what exists today and what this
ADR adds.

```mermaid
graph LR
    S0a["0a. Upload document"]
    S0b["0b. Extract with Textract<br/>(sync, page by page)"]
    S1["1. Ask in chat"]
    S2["2. Agent searches<br/>extracted chunks"]
    S3["3. Answer with citations<br/>+ boxes on the document"]

    S0a --> S0b --> S1 --> S2 --> S3

    style S0a fill:#BBF7D0,color:#000
    style S0b fill:#FED7AA,color:#000
    style S1 fill:#BBF7D0,color:#000
    style S2 fill:#DDD6FE,color:#000
    style S3 fill:#DDD6FE,color:#000
```

| Color | Meaning |
|-------|---------|
| **Green** | Exists today |
| **Orange** | Exists, but has gaps this ADR closes |
| **Violet** | New in this ADR |

### Step 0: Document arrives and is extracted (prerequisite, partly built)

The draft story starts at the query, but two things have to happen first, and
the second one has gaps that affect everything downstream.

1. **Upload.** The analyst uploads a PDF/PNG/JPEG/TIFF in the Document Upload
   viewport (`documents`, merged in `5b6c9aa63`). Xylem's presigned upload
   declares it as a `BLOB` `WorkspaceObject` (`provenance.source =
   user-upload`), the browser PUTs the bytes, and `complete` closes the object.
   The viewport also lists and deletes uploads. It does not start extraction;
   that is left to the agent. *Exists.*
2. **Extraction.** The agent calls `AnalyzeDocument` with that object. Xylem
   resolves the `document` argument to the caller's workspace object, the
   connector reads the bytes from S3 and sends them to Textract inline, and
   `persist_blocks` writes **one tabular dataset**, one row per Textract block
   (`TextractBlockRecord`: `block_id`, `block_type`, `page`, `text`,
   `confidence`, `bbox_left/top/width/height`, `child_ids`, ...).
   *Exists for single-page documents.*

   Textract is the first extraction model, not the only one. Everything after
   extraction depends on the chunk dataset's rows (block id, page, text,
   page-relative bbox), not on Textract. Another OCR or document-understanding
   model can plug in if it produces the same rows, for example a multimodal
   model on Bedrock, or a self-hosted OCR model for air-gapped deployments.
   Today the record is Textract-named (`TextractBlockRecord`), so a second model
   would first need a model-neutral record (see the follow-ups in §5).

**Gap: multi-page documents don't work.** Textract's synchronous API accepts a
PDF or TIFF only if it has **one page**, and caps each request at 10 MiB. Most
real documents have many pages, so today they fail. The connector has to split
the document into pages and call `AnalyzeDocument` once per page (§2.1).

**Gap: the extracted dataset is probably not linked to its document.**
`AnalyzeDocument` takes the `document`, and since `d626239d` Xylem resolves
that parameter. But Xylem's `extract_parent_ids` reads only `datasets`,
`dataset_id`, `dataset_ids`, and `*_location` arguments, not a singular
`document`, and the parquet persist path takes no parent ids. So the output most
likely has empty `provenance.parent_ids` and no lineage edge. A citation needs
to go from the cited block back to the original document, so this link has to
exist and be tested.

There are two ways to fix it:

- **In the roots connector (lowest lift).** `AnalyzeDocument` returns
  `provenance.parent_ids = [document id]` on its output. Xylem's result
  persister already prefers parent ids a tool declares, and records the lineage
  edge from them, so nothing changes in Xylem. MR 1 does this.
- **At the gateway (the structural fix).** Review raised a deeper point: today
  lineage depends on each tool's implementation remembering to declare its
  parents, rather than on Xylem harvesting them at tool-call time. Xylem
  already infers parents from some arguments (`RunSQLQuery`'s lineage comes from
  its `datasets` argument this way), but `extract_parent_ids` reads a different,
  shorter list of parameter names than the ones the resolver resolves to
  workspace objects. Deriving parents from every argument the resolver
  resolved would make lineage independent of the tool. This is a separate Xylem
  change, listed in the follow-ups in §5.

**Constraint: results exist only in the response.** A synchronous call returns
the blocks once, with no job to fetch them from again. The persisted dataset is
the system of record, and anything a citation points at must point at it.

**No job-id exposure.** Because there is no job id, the account-scoped job-id
problem the asynchronous path has doesn't arise. Every extraction starts from a
workspace object that Xylem has already resolved for the caller.

### Step 1: User asks a query in chat

No change. This is the normal `CHAT` path through Entmoot.

### Step 2: Agent searches the extracted text

**2a. What a "chunk" is.** Today's rows are raw Textract blocks: PAGE, LINE,
WORD, TABLE, CELL, KEY_VALUE_SET. That granularity is wrong for retrieval. A WORD
is too small to cite, and a PAGE is too large to draw usefully. With the
`LAYOUT` feature type (not in today's default `["TABLES", "FORMS"]`, and
supported by `AnalyzeDocument`), Textract also returns paragraph-level blocks
(`LAYOUT_TEXT`, `LAYOUT_TITLE`, `LAYOUT_SECTION_HEADER`, `LAYOUT_LIST`,
`LAYOUT_TABLE`, ...). Each has its own bounding box, and its `child_ids` point
to the LINEs that make up its text. These are the chunks: a paragraph, a table,
or a form key/value pair, each with assembled text and one bbox. The connector
the story describes is `AnalyzeDocument` changed to split pages and produce
chunk-level rows. It does not need a new server.

**2a(i) vs. 2a(ii).** These are the storage options, compared in §2.2.

**2b. Permissions.** These options are compared in §2.3.

**2c. How the agent searches.** With the tools it already has. We are not
building a search layer (§3.3). It finds the document's chunk dataset with
`SearchDatasets`, then queries the rows with SQL: `ILIKE` or `regexp_matches`
on `text`, filtered by `page`, `block_type`, or `confidence`. The rows carry
`block_id` and `document_id`, which is all it needs to cite.

### Step 3: Agent answers with citations, UI draws the boxes

The agent's answer carries numbered citations. Each one resolves to a document,
a page, and a bounding box. In the UI, the citation chip opens the document in
the artifacts viewport at that page with every cited region on it outlined. The
visualization options are compared in §2.4.

Two pieces are missing here:

- **Something that produces citations.** `CitationEvent` / `CitationPart` exist
  in heartwood/entmoot, and the UI already has a `citation-event-renderer` and
  the `DocumentSidebar` "Sources" tab. Nothing in `src/` emits a `CitationEvent`
  yet, and the event has no bbox, block id, or dataset id.
- **Geometry the model cannot get wrong.** If the model writes coordinates into
  its answer, it will sometimes get them wrong, and a wrong box drawn on a
  document is worse than no box. The model should cite a **block id**, and the
  server should look up the geometry. This is the same arrangement the `ui`
  SDK namespace uses: the model names a handle, and Xylem validates the action
  before any event is emitted.

## 2. Options and trade-offs

### 2.1 Extraction: synchronous, page by page (design constraint)

Sync is a requirement, not a choice made on cost. The table shows what it
changes compared with the asynchronous path, so reviewers can see where the
work comes from.

| | **Sync `AnalyzeDocument` (required)** | Async `StartDocumentAnalysis` / `GetDocumentAnalysis` (out of scope) |
|---|---|---|
| Multi-page | One page per call. The connector splits PDF/TIFF and calls once per page | The whole document in one job |
| Size limit | 10 MiB **per request** (per page after splitting). The source document needs its own, separate cap | Large documents in one job |
| Where the bytes go | This connector reads them from S3 and sends them inline. Textract does not read the bucket | Textract reads the object from S3 |
| Results | Returned in the response only | Kept by Textract for 7 days and fetched by job id |
| Workspace binding | Built in: the input is a workspace object Xylem resolved for the caller | Job ids are account-scoped and need a binding layer |
| Time | One call per page. N pages are limited by the account's sync TPS quota and must fit the tool-call budget | One job, polled across several calls |

What sync requires the connector to do:

1. **Split pages.** Split a PDF into single-page PDFs (new `pypdf` dependency)
   and a TIFF into single-frame images (Pillow, already in the lockfile). Keep
   each page's geometry (MediaBox, CropBox, rotation). Textract bboxes are
   relative to the page it was sent, so if the split page matches the original,
   the boxes land correctly on the original page in the UI.
2. **Remap page numbers.** Every single-page response reports `Page = 1`, so the
   connector writes the original page number on every block.
3. **Fit the time budget.** All calls for one extraction must finish inside the
   agent's per-tool budget (`FANGORN_TIMEOUT_AGENT_TOOL_CALL`, 120 s by default)
   and the gateway's (300 s). Calls run with bounded concurrency and retry
   `ThrottlingException` with backoff. A per-call **page cap**, sized to the
   deployment's TPS quota, keeps one call inside the budget.
4. **Extract large documents in page ranges.** A `pages` parameter lets the
   agent extract a document above the cap over several calls. Each call writes
   a chunk dataset for its page range, and every row carries the same
   `document_id`. Search filters by `document_id`, so it doesn't matter to
   retrieval whether a document has one dataset or several.
5. **Fail the whole call if a page fails.** If a page still fails after retries,
   the call fails and names the page. It does not persist a partial extraction
   that looks complete. This follows the existing rule in `GetDocumentAnalysis`
   that a truncated result fails rather than persists.
6. **Bound memory.** The source document is read whole so it can be split, so
   it needs its own byte cap, separate from the 10 MiB per-request cap and sized
   against the pod's 512 Mi limit.

The async tools stay in the server but are not part of this feature. If the
requirement is that async must not be callable at all, not just unused, a
setting stops the server from registering them (MR 6).

**If async comes back into scope,** its account-scoped job ids are a
workspace-isolation gap: `GetDocumentAnalysis` accepts any `job_id` and
persists the results into the caller's workspace. One alternative raised in
review is to make `GetDocumentAnalysis` take the `WorkspaceObject` as well as
the job id. Xylem would then resolve it against the caller's readable
workspaces, which gives a control point to check that the job belongs to that
document. It would also give the output its parent link the same way as
`AnalyzeDocument`.

### 2.2 Where the extracted chunks live

The draft wording "pulling all the workspace objects into context" doesn't match
how the platform works. A chunk is not its own `WorkspaceObject`. A document's
chunks are **rows in a STRUCTURED dataset**, and the agent queries them with SQL
(`analytics.sql`, `RunSQLQuery`) through Xylem's DuckDB engine. Only the rows
that match a query enter the context. One object per chunk would put thousands
of entries in the catalogue, the explorer, and the lineage graph for every
document, so it is not considered.

| | **(i) Workspace dataset (chunks as rows) (recommended)** | **(ii) Elasticsearch / OpenSearch index** |
|---|---|---|
| Search | The agent's existing tools: SQL over the rows (`ILIKE`, `regexp_matches`, filters on `page` / `block_type` / `confidence`), with documents found first through `SearchDatasets` (Postgres full-text over title/description/annotations). No ranked or semantic search is planned (§3.3) | BM25 full-text, fuzzy matching, highlighting, kNN vector search |
| Enrichment | Dataset-level: `system:` annotations (summary, entity list, page count), which `SearchDatasets` already indexes. Row-level: extra columns (entities per chunk) | Extra index fields |
| Isolation | Inherited. Every query is `workspace_id`-filtered by Xylem, and S3 paths are workspace-prefixed | Must be rebuilt: workspace/permission fields on every doc plus a query-time filter that every caller must apply. This is a second source of truth that can drift from Warden |
| Lifecycle | Inherited. Deleting the dataset deletes the chunks. Lineage, status, and extraction notes all come from the catalogue | Separate. Indexing, re-indexing, and deletion must be kept in step with the catalogue. Xylem's atomic invoke → persist guarantee does not cover the index |
| Infra | None | A new managed service per environment, including air-gapped and restricted-region (see `docs/deployment/`). `roots-opensearch` exists but is example-only |
| Scale ceiling | Fine for tens to low thousands of documents per workspace. Cross-document search is a `UNION` over chunk datasets | Built for millions of chunks |
| Agent ergonomics | The same SQL/handle surface the agent already uses for every other dataset | A new query dialect and tool |

**Recommendation: (i), because it is the lowest lift.** `AnalyzeDocument`
already writes this dataset. Isolation, lifecycle, lineage, and the SQL query
path all come with the catalogue, and no new infrastructure is needed. (ii)
would mean a new service in every environment plus a second copy of the
permission model, for search quality we don't yet know we need.

**Revisit (ii) when:** a workspace's corpus is too large for scanning chunk
datasets to meet a latency budget, or the document-QA eval (MR 11) shows
relevance, not missing infrastructure, is the cause of poor answers. The
cheaper step before a separate store is the BM25 index-file design recorded in
§3.3.

### 2.3 How permissions are enforced

| | **(i) Permission metadata on the workspace object** | **(ii) Permission fields in the search index** | **(iii) Workspace membership + Warden grants (recommended)** |
|---|---|---|---|
| Mechanism | Annotations (e.g. `user:acl=...`) checked by the connector | ACL fields on every indexed chunk, filtered at query time | Workspace is the data boundary ([PDR-001](../../../pdrs/2026/q2/pdr-001-workspace-isolation-boundary.md)). Cross-workspace reads use Warden `dataset` resource grants (`check_dataset_grant`, fail-closed) |
| Who decides | The connector reading a label | The index's query filter | Warden. It is already the authority every service asks |
| Problems | Annotations are mutable, user-editable labels, not an authorization primitive. `tag`/`user` namespaces can be edited by any member. Every reader must remember to check | Duplicates Warden's decisions, goes stale when membership changes, and doesn't fail closed | Granularity is the workspace. A document only some members may see goes in a different workspace |

Option (iii) adds no new authorization mechanism. What it does need:

- **Nothing for extraction.** Sync reads the bytes of a workspace object Xylem
  resolved against the caller's readable workspaces. There is no job id to bind.
- **Derived data inherits its source's boundary.** The chunk dataset is created
  in the document's workspace. If the document is ever shared across workspaces
  through a grant, the chunk dataset needs the same grant. Document this rule
  now and enforce it if cross-workspace sharing of documents becomes a feature.
- **Citation resolution checks access.** It must refuse a block id whose dataset
  is not in the caller's workspace or covered by a grant, so a forged citation
  cannot draw a box on a document the caller can't open.

Per-document ACLs inside a workspace are a non-goal. If a deployment needs them,
that is a PDR-001 amendment, not a feature request.

### 2.4 How cited regions are shown

| | **(a) Side by side: original + extracted text laid out in place** | **(b) Original document + bbox overlay (recommended)** | **(c) Re-rendered document from extracted text** |
|---|---|---|---|
| Fidelity | Original is exact, overlay is noisy | Exact, because it is the original | Loses figures, logos, signatures, stamps, handwriting |
| Trust | Good | **Best.** The analyst sees the actual source | Weakest. The analyst sees our interpretation |
| Scanned / dirty docs | Extracted text helps legibility, but clutter (logos, watermarks) makes in-place layout hard | The scan may be hard to read. Mitigated by showing the cited chunk's clean text in the citation card | Clean text, but OCR errors are presented as fact |
| Build cost | High: text layout engine plus collision handling | Low: render the page and draw rectangles from page-relative ratios | Medium-high: layout reconstruction for tables and forms |
| Coordinates | Same ratios | Textract bboxes are 0–1 page-relative, so they scale to any render size with no transform. This holds after page splitting as long as the split page keeps its geometry (§2.1) | N/A |

(b) also covers the main advantage of (a). The cited text is already in the
chat's citation card, so the analyst gets the clean extracted text next to the
real page without us laying text out on the page.

## 3. Recommendation

**Extract synchronously, one `AnalyzeDocument` call per page. Store chunks as
rows in workspace datasets linked to their document. Authorize through
workspace membership and Warden. Visualize on the original document with a
bounding-box overlay.** These are §2.1, plus options 2.2(i), 2.3(iii), and
2.4(b).

Sync is a design constraint. For the rest, lowest lift is the main
reason:

- **Storage:** `AnalyzeDocument` already writes the chunk dataset. The work is
  to reshape its rows and link it to its document, not to stand up a store.
- **Permissions:** workspace isolation and Warden grants already apply to
  datasets, and sync has no job id to bind. Nothing new to build.
- **Visualization:** render the original and draw rectangles. Textract's
  page-relative bboxes need no transform.

The cost of sync falls on extraction: page splitting, the time budget, and
page-range extraction for large documents (§2.1).

### 3.1 Storage model

```mermaid
graph TB
    doc["<b>BLOB WorkspaceObject</b> — the original<br/><i>PDF / PNG / JPEG / TIFF</i><br/>structure: BLOB, mime_type: application/pdf<br/>provenance.source: user-upload<br/>location: s3://…/&lt;workspace&gt;/…"]

    chunks["<b>STRUCTURED WorkspaceObject</b> — the chunks<br/><i>one per AnalyzeDocument call (page range)</i><br/>table_format: PARQUET, fill_pattern: SNAPSHOT<br/>tabular.identity_column: block_id"]

    annotations["<b>Annotations</b><br/>system:document_id = &lt;document id&gt;<br/>system:pages = 1-20<br/>system:page_count = 40<br/>system:extraction_status = COMPLETE<br/><i>later: system:summary, system:entities</i>"]

    rows["<b>Rows — one per block</b><br/>block_id, document_id, block_type, page, text,<br/>confidence, bbox_left, bbox_top, bbox_width,<br/>bbox_height, child_ids, …<br/><i>page = the original page number, not the split page's<br/>LAYOUT_* / TABLE / KEY_VALUE_SET rows carry assembled text (the chunks)<br/>LINE / WORD rows remain for fine-grained lookup</i>"]

    browser["Browser"]

    doc -->|"provenance.parent_ids = [document id]<br/>transformation = textract_analysis"| chunks
    chunks --- annotations
    chunks --- rows
    doc -->|"presigned GET"| browser

    style doc fill:#DDD6FE,color:#000
    style chunks fill:#DDD6FE,color:#000
    style annotations fill:#f5f5f5,color:#000
    style rows fill:#f5f5f5,color:#000
    style browser fill:#BBF7D0,color:#000
```

- The original is unchanged. Upload already produces it, and download already
  serves it.
- A document under the page cap has one chunk dataset. A larger one has one per
  page range, all with the same `system:document_id`.
- The `document_id` **column** duplicates the provenance link on purpose: a
  cross-document or cross-range `UNION` query needs it on every row.
- The bbox is not a geometry column and has no spatial dimension. It is
  page-relative, not geographic, and `TextractBlockRecord` already keeps it out
  of the spatial axis.

### 3.2 Retrieval and citation flow

```mermaid
sequenceDiagram
    participant UI as Web UI
    participant E as Entmoot (CHAT agent, sandbox)
    participant X as Xylem
    participant S3 as S3

    UI->>E: "what were the Q3 inspection findings?"
    E->>X: analytics.sql over the chunk dataset(s)<br/>(ILIKE / filters on text, page, block_type)
    X-->>E: rows: document_id, page, block_id, block_type, text
    Note over E: Answers from the rows
    E->>X: documents.cite(chunk dataset, block ids)<br/>→ ResolveCitations(block ids, not coordinates)
    X->>X: block ids ∈ chunk dataset ∈ caller's workspace?
    X-->>E: document_id, document_title, page, bbox, text<br/>(geometry read from the row)
    E->>E: Persist CitationPart (survives reload)
    E-->>UI: CitationEvent (SSE)
    Note over UI: Numbered markers, Sources sidebar
    UI->>X: GET /datasets/{document_id}/download
    X-->>UI: Presigned URL
    UI->>S3: Fetch original document
    Note over UI: Artifacts viewport + bbox overlay
```

The agent writes its own SQL to search (§3.3). `documents.cite` takes the chunk
dataset and the block ids it used, so `ResolveCitations` can check them against
that dataset and the caller's workspace, and read page and bbox from the rows.

### 3.3 Search: the agent's existing tools

The agent finds passages with the tools it already has. We are not building
BM25, vector, or semantic search for this feature.

1. **Find the dataset.** `SearchDatasets` matches a document's chunk dataset by
   its title, description, and `system:` annotations (`system:document_id`,
   added in MR 5).
2. **Query the rows.** `analytics.sql` / `RunSQLQuery` over one or several chunk
   datasets: `ILIKE` or `regexp_matches` on `text`, filters on `page`,
   `block_type`, and `confidence`. The agent can run several queries in a turn,
   refine its terms, and drop candidates that don't fit. That iteration does the
   work a ranking layer would do.
3. **Cite.** The result rows carry `block_id` and `document_id`. The agent
   passes the chunk dataset and the block ids it used to `documents.cite`
   (§3.2).

The prompt guidance (MR 10) teaches this sequence, and the document-QA eval
(MR 11) measures whether it is enough.

**What we looked at, and why we stopped.** An earlier draft staged search as
keyword, then BM25 from one read-only DuckDB `fts` index file per chunk
dataset, then semantic search over an embedding column. We spiked the BM25
stage ([investigation](../../../investigations/2026-10-13-fts-bm25-index-spike.md),
POC in `scripts/spikes/fts_bm25/`). It works, but it is a build of its own for
a gain we haven't shown we need:

- DuckDB's `match_bm25` can't rank across files, so Xylem would need its own
  BM25 SQL over the index tables. That SQL matched `match_bm25` on a merged
  index exactly.
- A remote index file is read almost whole. Attaching from S3 took about 18 s
  for 50 documents, against 0.54 s with a parallel download to a local disk
  cache, so Xylem would also need that cache.
- On top of that: the index build in `roots-text-analysis`, deleting the file
  with its dataset, and the `fts` extension in the image. About six MRs,
  roughly one sprint.

**Revisit when** the document-QA eval (MR 11) shows relevance is the cause of
poor answers, or SQL scans over chunk datasets get too slow at a deployment's
corpus size. The investigation has the measured design to start from.

### 3.4 UI

The document view **reuses the artifacts viewport** rather than adding a new
one, plus changes to the existing chat citation surfaces. The artifacts viewport
already lists workspace documents, opens a specific object
(`useOpenArtifact`), and detects binary content. Today binary content only gets
a download button. This adds a PDF/image renderer with the citation overlay to
its detail view.

```
┌─ Chat ───────────────────────────────┐┌─ Document: Q3 Inspection Report.pdf ─────────┐
│ You: what were the Q3 inspection     ││ ◀ Page 4 / 12 ▶          [ fit ] [ − ] [ + ] │
│      findings?                       ││ ┌──────────────────────────────────────────┐ │
│                                      ││ │  ACME PORT AUTHORITY          [logo]     │ │
│ Agent: Three findings were recorded: ││ │                                          │ │
│ corrosion on berth 7 [1], a lapsed   ││ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓[1]│ │
│ fire-suppression cert [2], and …     ││ │ ┃ 3.1 Berth 7 shows surface corrosion ┃  │ │
│                                      ││ │ ┃ along the eastern fender line …     ┃  │ │
│ ┌ Sources ─────────────────────────┐ ││ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛   │ │
│ │ [1] Q3 Inspection Report · p.4   │ ││ │                                          │ │
│ │     "3.1 Berth 7 shows surface…" │ ││ │ ┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓[2]│ │
│ │ [2] Q3 Inspection Report · p.4   │ ││ │ ┃ Cert. FS-221 expired 2026-06-30     ┃  │ │
│ │     "Cert. FS-221 expired…"      │ ││ │ ┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛   │ │
│ │ [3] Berth Survey.pdf · p.2       │ ││ └──────────────────────────────────────────┘ │
│ └──────────────────────────────────┘ ││ Citations on this page: [1] [2]    ⚠ partial │
└──────────────────────────────────────┘└──────────────────────────────────────────────┘
```

- **Open:** clicking a citation marker or Sources entry opens the artifacts
  viewport on that document at the cited page, scrolls the box into view, and
  highlights it. A BLOB document in the explorer can also open there directly,
  with no overlay.
- **Overlay:** draws every citation from the current answer that falls on the
  current page, labelled with its reference number. Hovering a marker in chat
  highlights its box, and hovering a box highlights its marker (selection sync).
- **Rendering:** the presigned URL from `/datasets/{id}/download` feeds `pdf.js`
  (PDF) or `<img>` (PNG/JPEG). Box = `bbox_* × rendered page size`. `pdf.js` and
  its worker are bundled, not loaded from a CDN (air-gapped deployments). The
  content bucket's CORS rule already allows `GET` from the UI origin (added
  with the Document Upload viewport), so `pdf.js` can fetch the bytes.
- **Degraded states:** if some pages of a document haven't been extracted yet
  (a large document extracted in page ranges), the artifacts viewport shows a
  "partial" banner naming the missing pages. A citation whose document was deleted
  renders as text only, marked "source unavailable".
- **TIFF** is a Textract input browsers can't render natively. v1 shows TIFF
  citations as text only, and a follow-up adds rendering.

### 3.5 How we will measure it

| Signal | Measurement |
|---|---|
| Answers are grounded | New golden eval scenario: document Q&A where the expected citation block ids are ground truth, scored by the LLM judge |
| Boxes can't be invented | Adversarial eval: the agent is pushed to cite a block that doesn't exist. `ResolveCitations` refuses and no `CitationEvent` is emitted |
| Boundary holds | Integration test: `AnalyzeDocument` on a document outside the caller's workspace is refused. `ResolveCitations` on another workspace's dataset is refused |
| Multi-page fits the budget | Integration test: a fixture document at the page cap extracts within `FANGORN_TIMEOUT_AGENT_TOOL_CALL` under the deployment's TPS quota, and every block carries its original page number |
| Citations are durable | Reloading a chat restores markers and boxes from the persisted `CitationPart` |
| Overlay is correct | Playwright `@visual` test: a fixture multi-page PDF (including a rotated page) with known block bboxes renders boxes at the expected pixel rectangles |

## 4. Most seriously impacted parts of the codebase

| Area | Impact |
|---|---|
| `roots-text-analysis` | Page splitting (new `pypdf` dependency, Pillow for TIFF). One `AnalyzeDocument` call per page with bounded concurrency and throttling retry. Original page numbers. Page cap and `pages` parameter. Separate source-document byte cap. `LAYOUT` in default features. Chunk text assembly. New `document_id` column. Provenance and annotations on the output |
| Xylem `DatasetReferenceResolver` | `extract_parent_ids` may need to read `document` arguments so the lineage edge to the source document is recorded (MR 1) |
| `TextractBlockRecord` / `docs/architecture/components/roots.md` | Schema grows. `TextractBlockRecord` is the documented schema, so the doc changes in the same MR |
| Xylem `xylem-workspace` MCP server | New `ResolveCitations` tool next to `UIAction` |
| Entmoot sandbox SDK | New `documents` namespace (`cite`) registered in `NAMESPACE_REGISTRY`. "Documents" here are *source* documents, not the agent-authored DOCUMENT objects that `artifacts` manages |
| heartwood streaming | `CitationEvent` / `CitationPart` gain `dataset_id`, `block_id`, `bbox`. `make codegen-types` regenerates `@fangorn/core` |
| UI | Artifacts viewport gains a PDF/image renderer with the citation overlay (no new viewport). Citation renderer and `DocumentSidebar` open it. `pdfjs-dist` dependency |
| Evals | New golden and adversarial document-QA scenarios (AGENTS.md: a new capability ships with its golden scenario) |

## 5. Merge requests

Three tracks. Within a track, order matters. Across tracks, only the marked
dependencies matter. Each MR is independently shippable.

```mermaid
graph LR
    subgraph trackA ["Track A — extraction (sync)"]
        A1["1. Link output to<br/>source document"]
        A2["2. Per-page sync<br/>extraction"]
        A3["3. Page cap +<br/>page ranges"]
        A4["4. Chunk-level rows"]
        A5["5. Chunk dataset<br/>annotations"]
        A6["6. Disable async tools<br/>(optional)"]
    end

    subgraph trackB ["Track B — citations"]
        B7["7. CitationEvent<br/>bbox fields"]
        B8["8. ResolveCitations"]
        B9["9. documents.cite"]
        B10["10. Prompt guidance"]
        B11["11. Evals"]
    end

    subgraph trackC ["Track C — UI"]
        C12["12. PDF/image view<br/>in artifacts viewport"]
        C13["13. bbox overlay"]
        C14["14. Chat ↔ artifacts<br/>linking"]
        C15["15. Open from Documents<br/>+ explorer"]
    end

    D16["16. Docs + accept ADR"]

    A1 --> A2
    A2 --> A3
    A2 --> A4
    A1 --> A5
    A3 --> A5
    A4 --> B8
    B7 --> B8
    B8 --> B9
    B9 --> B10
    A5 --> B10
    B10 --> B11
    C12 --> C13
    B7 --> C13
    C13 --> C14
    B9 --> C14
    C12 --> C15
    B11 --> D16
    C14 --> D16
    C15 --> D16

    style A1 fill:#FED7AA,color:#000,stroke:#000,stroke-dasharray:5 5
    style A2 fill:#FED7AA,color:#000
    style A3 fill:#FED7AA,color:#000
    style A4 fill:#FED7AA,color:#000,stroke:#000,stroke-dasharray:5 5
    style A5 fill:#FED7AA,color:#000
    style A6 fill:#f5f5f5,color:#000
    style B7 fill:#DDD6FE,color:#000,stroke:#000,stroke-dasharray:5 5
    style B8 fill:#DDD6FE,color:#000
    style B9 fill:#DDD6FE,color:#000
    style B10 fill:#DDD6FE,color:#000
    style B11 fill:#DDD6FE,color:#000
    style C12 fill:#BFDBFE,color:#000
    style C13 fill:#BFDBFE,color:#000
    style C14 fill:#BFDBFE,color:#000,stroke:#000,stroke-dasharray:5 5
    style C15 fill:#BFDBFE,color:#000,stroke:#000,stroke-dasharray:5 5
    style D16 fill:#f5f5f5,color:#000
```

A dashed border marks an MR that is **In progress**: parts of it already exist
on `mainline` or on an unmerged branch. Each one notes what exists and what is
left. MR 6 (grey) is only needed if a deployment requires the async tools to be
unavailable, not just unused.

**Track A — extraction (sync, roots-text-analysis)**

1. **feat(roots-text-analysis): link AnalyzeDocument output to its source
   document.** The output's `provenance.parent_ids` names the document, and the
   lineage graph shows the edge.
   **In progress.** `d626239d` (the merged textract-roots MR) makes Xylem
   resolve `document` / `document_*` parameters to workspace objects. What's
   left:
   - return `provenance.parent_ids = [document id]` on the output. Xylem's
     result persister prefers declared parents and records the lineage edge
     from them, so no Xylem change is needed;
   - add a test that the lineage edge exists;
   - describe the output by the document's title.

   The gateway-side fix (harvest parents from every resolved argument) is a
   follow-up, not a blocker.
2. **feat(roots-text-analysis): extract multi-page PDF/TIFF synchronously, one
   AnalyzeDocument call per page.** Split pages, keeping their geometry. Use
   bounded concurrency with throttling retry. Write the original page number on
   every block. Fail the call if a page fails. Add a separate source-document
   byte cap. *(after A1)*
3. **feat(roots-text-analysis): page cap and `pages` range parameter for
   documents too large for one call.** *(after A2)*
4. **feat(roots-text-analysis): persist chunk-level rows.** Add `LAYOUT` to the
   default features, assemble text for layout/table/key-value blocks, and add a
   `document_id` column. *(after A2)*
   **In progress.** On `mainline`, `LAYOUT` is already an accepted feature type,
   and every block's bbox and `child_ids` are already persisted. What's left:
   make `LAYOUT` a default, assemble the text, and add the `document_id`
   column.
5. **feat(roots-text-analysis): annotate chunk datasets with document id, page
   range, page count, and extraction status.** *(after A1, A3)*
6. **feat(roots-text-analysis): setting to not register the async tools.**
   *(optional, independent)*

**Track B — citations (heartwood, Xylem, Entmoot)**

7. **feat(heartwood): add dataset_id, block_id, and bbox to CitationEvent and
   CitationPart; regenerate @fangorn/core types.**
   **In progress.** Both models are on `mainline` with `document_id`, `page`,
   `text`, and `document_title`. What's left: add the three new fields.
8. **feat(xylem): ResolveCitations tool that validates block ids against
   workspace chunk datasets and returns page and bbox.** *(after B7, A4)*
9. **feat(entmoot): `documents.cite` in the sandbox SDK takes a chunk dataset
   and block ids, and emits validated, persisted CitationEvents.** *(after B8)*
10. **feat(entmoot): chat system-prompt guidance for extracting
    (AnalyzeDocument, in page ranges for large documents), finding a document's
    chunk dataset with SearchDatasets, querying it with SQL, and citing.**
    *(after B9, A5)*
11. **test(eval): golden and adversarial document-QA scenarios with expected
    citations.** *(after B10)* These also show whether the agent's SQL is enough
    for search (§3.3).
    **In progress.** The golden scenarios (`documents_cited_answer`,
    `documents_cited_followup_reuses_extraction`) are on `mainline`. The
    adversarial set is `document_qa_adversarial`: unanswerable and near-miss
    questions, made-up block ids, a rejected citation under follow-up pressure,
    a non-extraction dataset as source, and a wrong page asserted by the user.
    Not yet covered: a cross-workspace dataset, which needs two workspaces and
    stays with the integration test in §3.5.

**Track C — UI**

12. **feat(ui): render PDF/PNG/JPEG documents in the artifacts viewport via
    presigned download.** *(no backend dependency, can start immediately)*
13. **feat(ui): citation bounding-box overlay with page navigation to the cited
    region.** *(after C12, B7)*
14. **feat(ui): citation markers and Sources sidebar open the cited document in
    the artifacts viewport; hover sync between chat and overlay.** *(after C13,
    B9 for end-to-end)*
    **In progress.** `citation-event-renderer` and the `DocumentSidebar`
    Sources tab are on `mainline` and render citation text and page. What's
    left: numbered inline markers, opening the artifacts viewport at the cited
    page, and hover sync.
15. **feat(ui): open uploaded documents in the artifacts viewport from the
    Document Upload list and the explorer.** *(after C12)*
    **In progress.** `5b6c9aa63` merged the Document Upload viewport
    (`documents`): upload, list, and delete through Xylem's presigned upload.
    That replaces the upload work on the unmerged `feat/textract` branch.
    What's left: an "Open" action from that list and from the explorer into the
    artifacts viewport. A per-file "Extract" button is optional. The merged pane
    deliberately leaves extraction to the agent, so adding one is a product
    decision, and it would call `AnalyzeDocument`.
16. **docs: document the document-citation flow in roots.md, ui.md, and
    workspace-object.md; mark this ADR Accepted.** *(last)*

**Follow-ups (not in scope; each is its own ticket)**

- Extract automatically on upload, so the agent doesn't have to call
  `AnalyzeDocument`
- Platform-side background extraction (still sync, page by page) for documents
  above the per-call page cap, so they don't take several agent calls
- **Support extraction models other than Textract.** Replace
  `TextractBlockRecord` with a model-neutral chunk record (block id, page, text,
  page-relative bbox, block type), and let a second backend produce it. Examples
  are a multimodal model on Bedrock, or a self-hosted OCR model for air-gapped
  deployments. Retrieval, citations, and the UI need no change if the rows match
- **fix(xylem): harvest lineage at the gateway.** Derive parent ids from every
  argument the resolver resolved to a workspace object, so lineage no longer
  depends on each tool declaring its parents (see Step 0)
- Enrichment: `system:summary` and `system:entities` annotations on chunk
  datasets
- TIFF rendering in the artifacts viewport
- Polygon (not just bbox) overlays for rotated or skewed scans (Textract
  `Geometry.Polygon`, dropped by the record today)
- Revisit a ranked or semantic search layer under the trigger in §3.3. The
  measured BM25 design is in the spike investigation

## 6. Open questions

- **Largest documents a deployment expects (pages, MB).** This sets the page cap
  and whether background extraction is needed in v1 rather than as a follow-up.
- **`AnalyzeDocument` TPS quota** in the deployment's account and region. This
  sets the concurrency and the page cap.
- **Must the async tools be unavailable, or just unused?** This decides whether
  MR 6 is needed.
- **A page that fails after retries:** fail the whole call (recommended here),
  or persist the other pages and record the failed ones?
- **Keep WORD rows?** They roughly triple row count. Chunks plus LINEs may be
  enough for both search and fine-grained citation.
- **Re-extracting a page range:** keep each run as its own dataset, or replace
  the earlier one? Keeping them keeps lineage honest. Replacing keeps the
  catalogue clean.
- **Guard on agent SQL.** The agent's SQL is now the search path. Confirm that
  `RunSQLQuery` can't `ATTACH` or read arbitrary S3 paths. No statement guard
  on it turned up while writing this ADR.
- **`LAYOUT` cost.** It is a billed Textract feature, charged per page. Confirm
  it is acceptable as a default, or make it opt-in per call.
