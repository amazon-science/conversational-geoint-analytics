---
name: document-qa
description: >-
  Answer a question from an uploaded PDF, TIFF, PNG or JPEG (a scanned report,
  inspection, form, invoice) and cite where the answer came from. Find the
  document's extracted chunk dataset with workspace.find (extract the page text
  with documents.analyze only if there is none), search it with analytics.sql,
  and cite the blocks you used with documents.cite so the user gets numbered
  sources that open the page with the region outlined. Activate when the answer
  lives inside a document in the workspace rather than in a dataset, or the user
  asks you to extract, read, search, quote, or cite a PDF or image. Activate ONCE
  per conversation; these instructions stay in context for the rest of the
  session, so do NOT re-activate on a follow-up turn. To show the user the page
  itself, use the document-viewing skill.
license: Apache-2.0
metadata:
  sdk-scopes: documents
  lead-only: "true"
---

# Answering from a document, with citations

A document's text is not in any dataset until it is extracted. The path is
always the same four steps: **find the document's chunk dataset (extract only if
there is none), query it with SQL, cite what you used.** Only the rows a query
returns enter your context, so never print a whole extraction.

## 1. Find the document's chunk dataset

Look before you extract: extraction is the billed step. A document extracted
earlier, in this conversation or another, already has a chunk dataset in the
workspace. Chunk datasets are titled after their document
(`"<document title> blocks"`).

```python
hits = workspace.find("Q3 inspection report blocks")
for h in hits:
    print(h["id"], h["title"], h["structure"], h["description"])
# only after reading the titles and picking the right one:
chunks = workspace.schema(hits[0]["id"])  # has "id" and "table_name"
```

Several hits can mean several documents, or the same document extracted more
than once. Read the titles and descriptions and choose; do not take `[0]`
blindly. Reuse a match unless the user says the document changed. If nothing
matches, extract it (step 2).

## 2. Extract the page text (only if step 1 found nothing)

`documents.analyze(document)` extracts an uploaded PDF, TIFF, PNG or JPEG and
saves a **chunk dataset**: one row per text block, with `block_id`,
`document_id`, `block_type`, `page`, `text`, `confidence` and `bbox_*`. `page` is
the page number in the original document.

```python
document = workspace.find("Q3 inspection report.pdf")[0]  # the uploaded file (blob)
chunks = documents.analyze(document)  # the chunk dataset handle
```

- **One call per document covers every page.** The verb splits a multi-page PDF
  or TIFF into pages itself and extracts them concurrently within its own limit.
  Do **not** split the file, loop over pages, or launch several
  `documents.analyze` calls to go faster; extra calls only repeat billed work and
  can trip the account's request throttling.
- **Billed per page, so extract once.** You are here only because step 1 found
  nothing. Never re-extract a document you already have a chunk dataset for.
- **Pass the document, not a path or a typed id.** Use the handle from
  `workspace.find(...)`. A table of extracted text is not the document.
- **It fails whole.** If any page fails, the call raises and names the page;
  nothing partial is saved. Tell the user which page failed. Do not retry in a
  loop, and do not answer from a document you could not extract.
- A document over the size limit raises with the limit. Tell the user; do not try
  to work around it.

## 3. Query it with SQL

Search with `analytics.sql` over the chunk dataset: `ILIKE` or
`regexp_matches` on `text`, narrowed by `page`, `block_type`, `confidence`.
**Always select `block_id`**, plus `page` and the text you will answer from.
Alias the table as `b` in every query, which is what lets `LAYOUT` recognise a
duplicate table.

```python
t = chunks["table_name"]
cols = "block_id, page, block_type, text"
LAYOUT = f"""(
    (b.block_type LIKE 'LAYOUT_%' OR b.block_type IN ('TABLE', 'KEY_VALUE_SET'))
    AND NOT (b.block_type = 'LAYOUT_TABLE' AND EXISTS (
        SELECT 1 FROM {t} AS x
        WHERE x.block_type = 'TABLE' AND x.page = b.page AND x.text = b.text))
)"""
```

```python
rows = analytics.sql(
    [chunks],
    f"SELECT {cols} FROM {t} AS b WHERE {LAYOUT} AND b.text ILIKE '%corrosion%' "
    "ORDER BY b.page LIMIT 20",
)
print(rows[["block_id", "page", "text"]])
```

- **Prefer layout-level blocks** (`LAYOUT_*`, `TABLE`, `KEY_VALUE_SET`). Each is
  a whole paragraph, table or form field with its text assembled and one box.
  `LINE` and `WORD` rows are fragments of those; fall back to
  `b.block_type = 'LINE'` only when no layout block holds the text, and say so.
  Never cite a layout block together with the lines inside it. A table is stored
  as both `TABLE` and `LAYOUT_TABLE` with the same text; `LAYOUT` keeps the
  `TABLE`, so you cite it once, not twice.
- **Iterate.** Try a synonym or a looser pattern before concluding something is
  absent. Use several small queries, not one `SELECT *`.
- **Read the rows before you answer.** The answer comes from the `text` you
  saw, not from the document's title or your expectations.
- **Page questions.** "Which page is X on" is the `page` column of the row that
  holds X.
- **Several documents** in one query: chunk datasets of different documents
  `UNION ALL` on the same columns; `document_id` on each row says which one.
  A `block_id` is only valid with the dataset it came from, so query and cite
  one dataset at a time.

## 4. Cite what you used

```python
result = documents.cite(chunks, rows["block_id"].tolist())
```

Pass the **chunk dataset handle** and the `block_id` values exactly as the query
returned them. Never write page numbers or coordinates yourself: Xylem checks
the ids against the dataset and your workspace and supplies the document, page
and box.

- Cite the blocks your answer actually rests on, not every row you looked at.
- Write each claim with the `reference_number` of its source, e.g. "Berth 7
  shows corrosion [1]". Use only numbers under `result["cited"]`.
- Ids under `result["rejected"]` were not recorded: do not give them a marker
  and do not retry them with guessed ids. If `documents.cite` raises, nothing
  was cited; do not tell the user the answer is cited.
- If the query found nothing, say the document does not contain it. Do not
  cite, and do not answer from memory.
- Cite from the dataset you queried. If the text came from `LINE` fallback rows,
  cite those ids.

The user can open a numbered source to see the original page with the region
outlined. If they ask to see the page, or where something is, use the
**document-viewing** skill; citing does not replace it.
