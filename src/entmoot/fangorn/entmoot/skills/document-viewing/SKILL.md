---
name: document-viewing
description: >-
  Show extracted text on its source page. Activate ONCE per conversation, when
  the user first asks to SEE, show, highlight, locate, or "open" where text,
  tables, or fields extracted from a PDF or scanned image came from, or to
  display the results of a query over extracted text on the document — these
  instructions stay in context for the rest of the session, so do NOT
  re-activate on a follow-up turn. You open the user's original PDF/PNG/JPEG in
  the artifacts viewport with the blocks outlined using `ui.open_document`.
  Never draw the page or the boxes yourself (no SVG, HTML, or image mock-up):
  the viewer renders the real file and reads each box's coordinates from the
  extracted-text table.
license: Apache-2.0
metadata:
  sdk-scopes: ui
---

# Showing results on the document

When a question is answered from text extracted out of a PDF or image
(`AnalyzeDocument` output, or a query over it), the user often wants to see
**where on the page** it came from. The platform already has a viewer for this:
the artifacts viewport renders the **original uploaded file** and outlines the
blocks you name. One call opens it:

```python
ui.open_document(document, blocks=table, block_ids=ids, page=None)
```

That is the whole job. You supply **handles and block ids**; the viewer reads
each block's page and bounding box from the table. You never supply
coordinates.

## Do not draw it yourself

Do **not** build an SVG, HTML, canvas, or markdown mock-up of the page or its
boxes, and do not save one with `artifacts.write`. A drawn page is not the
document: it loses the real layout, scans, stamps, and figures, and the boxes
you place would be your guess at geometry. This is the one case where an
artifact you author is the wrong tool — open the real file instead. (A written
*summary* of findings is still fine as a normal artifact; just don't use it to
stand in for the page.)

## Steps

1. **Find the two objects.**
   - the **extracted-text table** — what `AnalyzeDocument` returned, or found
     with `workspace.find("<document name>")`. Its columns include `block_id`,
     `document_id`, `block_type`, `page`, `text`, `confidence`, and
     `bbox_left/top/width/height`.
   - the **original document** — the uploaded PDF/PNG/JPEG (a file, not a
     table). Its id is the table's `document_id`; get its handle with
     `workspace.find(...)` (the `structure` is `blob`).
2. **Pick the blocks with SQL.** Query the table with `analytics.sql` and
   **always `SELECT block_id`** (plus `page`, `block_type`, and the text you are
   showing). Use `page`, `block_type`, and `ILIKE` on `text` to narrow to what
   answers the question. Read the rows before you use them.

   **Prefer layout elements over lines and words.** The table mixes
   granularities. The layout-level blocks (`LAYOUT_TEXT`, `LAYOUT_TITLE`,
   `LAYOUT_SECTION_HEADER`, `LAYOUT_LIST`, `LAYOUT_TABLE`, ...), plus `TABLE` and
   `KEY_VALUE_SET`, each cover a whole paragraph, table, or form field with its
   text assembled, so one box reads as one unit on the page. `LINE` and `WORD`
   rows are fragments of those: outlining them draws dozens of tiny boxes that
   overlap the layout block and bury the answer. So:
   - filter to layout-level types first, **in parentheses** so a later `AND`
     applies to the whole filter, e.g.
     `WHERE (block_type LIKE 'LAYOUT_%' OR block_type IN ('TABLE', 'KEY_VALUE_SET'))`;
   - **one box per table.** A table is stored twice, as a `TABLE` and as a
     `LAYOUT_TABLE` with the same text and nearly the same box. When both cover
     the same table, pass the `TABLE` only, or the viewer draws two stacked
     boxes. The `LAYOUT` filter below already drops the duplicate;
   - pass `LINE` or `WORD` ids only when no layout-level block holds the text
     (the query above returns nothing), or when the user asks for the exact
     line or word. Say that you fell back and why;
   - never mix a layout block with the lines or words inside it.
   `CELL` rows sit inside a `TABLE`: outline the table, not its cells, unless the
   user asked about one cell. `PAGE` rows have no box and are never useful here.

   Set these up once; the queries below reuse them. Alias the table as `b` in
   every query, which is what lets `LAYOUT` recognise a duplicate:

   ```python
   table = workspace.find("Q3 inspection report text")[0]  # the extracted-text table
   document = workspace.find("Q3 inspection report.pdf")[0]  # the original upload (blob)
   t = table.table_name
   cols = "block_id, page, block_type, text"
   LAYOUT = f"""(
       (b.block_type LIKE 'LAYOUT_%' OR b.block_type IN ('TABLE', 'KEY_VALUE_SET'))
       AND NOT (b.block_type = 'LAYOUT_TABLE' AND EXISTS (
           SELECT 1 FROM {t} AS x
           WHERE x.block_type = 'TABLE' AND x.page = b.page AND x.text = b.text))
   )"""
   ```
3. **Open it, if the query found anything.**
   ```python
   rows = analytics.sql(
       [table],
       f"SELECT {cols} FROM {t} AS b WHERE {LAYOUT} AND b.text ILIKE '%inspection%' LIMIT 20",
   )
   if rows.empty:
       # tell the user the text wasn't found; do NOT open the document
       print("no matching block")
   else:
       ui.open_document(document, blocks=table, block_ids=rows["block_id"].tolist())
   ```
   - Never call `ui.open_document` with no rows: an empty `block_ids` opens the
     document with nothing outlined, and you would then describe boxes that are
     not there. Say the text wasn't found instead.
   - Pass the live handles, never ids you typed. `block_ids` are `block_id`
     values you got back from a query, never invented.
   - The viewer opens on the first block's page. Pass `page=` only to override.
   - Omit `block_ids` to outline every block of the document (rarely what the
     user wants — prefer naming the ones that answer the question).
4. **Tell the user what they are looking at**: the document, the page(s), and
   what the outlined blocks are. If the blocks span several pages, say which
   pages — the viewer lists them under the page and lets the user jump.

## Worked examples

The setup from step 2 is assumed; the query changes with the question. Every one
that opens the document checks `rows.empty` first.

**Where does the text say X?** Match on `text`, layout blocks only:

```python
rows = analytics.sql(
    [table],
    f"SELECT {cols} FROM {t} AS b WHERE {LAYOUT} AND b.text ILIKE '%corrosion%' LIMIT 20",
)
print(rows[["page", "block_type", "text"]])  # read them before opening
if rows.empty:
    print("not found: tell the user; do NOT open the document")
else:
    ui.open_document(document, blocks=table, block_ids=rows["block_id"].tolist())
```

**Show me the tables.** Select the `TABLE` rows, not `LAYOUT_TABLE`, which repeats them:

```python
rows = analytics.sql(
    [table], f"SELECT {cols} FROM {t} AS b WHERE b.block_type = 'TABLE' ORDER BY b.page"
)
if rows.empty:
    print("no tables: tell the user; do NOT open the document")
else:
    ui.open_document(document, blocks=table, block_ids=rows["block_id"].tolist())
```

**Show me the form fields.** A different block type, selected by its own query:

```python
rows = analytics.sql(
    [table],
    f"SELECT {cols} FROM {t} AS b WHERE b.block_type = 'KEY_VALUE_SET' ORDER BY b.page",
)
if rows.empty:
    print("no form fields: tell the user; do NOT open the document")
else:
    ui.open_document(document, blocks=table, block_ids=rows["block_id"].tolist())
```

**Show me what is on page 4.** Every layout block of that page, in reading order:

```python
rows = analytics.sql(
    [table],
    f"SELECT {cols}, b.bbox_top FROM {t} AS b WHERE {LAYOUT} AND b.page = 4 ORDER BY b.bbox_top",
)
if rows.empty:
    print("nothing on that page: tell the user; do NOT open the document")
else:
    ui.open_document(
        document, page=4, blocks=table, block_ids=rows["block_id"].tolist()
    )
```

**Headings only** (an outline of the document):

```python
rows = analytics.sql(
    [table],
    f"SELECT {cols} FROM {t} AS b WHERE b.block_type IN ('LAYOUT_TITLE', 'LAYOUT_SECTION_HEADER') ORDER BY b.page",
)
```

**Nothing matched at layout level.** Fall back to lines, say you did, and if that
finds nothing either, say the text wasn't found instead of opening the document:

```python
rows = analytics.sql(
    [table],
    f"SELECT {cols} FROM {t} AS b WHERE {LAYOUT} AND b.text ILIKE '%FS-221%' LIMIT 20",
)
level = "layout"
if rows.empty:
    rows = analytics.sql(
        [table],
        f"SELECT {cols} FROM {t} AS b WHERE b.block_type = 'LINE' AND b.text ILIKE '%FS-221%' LIMIT 20",
    )
    level = "line"
if rows.empty:
    print("not found: tell the user the text wasn't found; do NOT open the document")
else:
    ui.open_document(document, blocks=table, block_ids=rows["block_id"].tolist())
    # if level == "line", tell the user no paragraph or table held it, so these are line-level boxes
```

Do not union the layout query with the line query: pick one level per call.

## When it fails

`ui.open_document` raises if Xylem rejects it. Read the reason and act on it;
**do not tell the user the document is open when it raised.**

- *not an uploaded file* — you passed the extracted-text table as `document`.
  Pass the original file instead.
- *cannot render* — TIFF and other types cannot be shown in the browser. Say so
  and give the page and text in chat instead.
- *not found* — search again with `workspace.find`.
- A query that **drops `block_id`** (an aggregate, `GROUP BY`) has nothing to
  outline. Re-run it keeping `block_id`, or select the underlying blocks.

## Cite, or open?

`documents.cite(table, block_ids)` takes the same table handle and block ids as
`ui.open_document`, so pick by what the user is doing:

- **Answering from a document: cite.** Use `documents.cite` for the blocks you
  actually used. They appear as numbered sources on your answer, open the page with
  the region outlined, and are kept when the chat is reloaded.
- **The user asks to look at the page: open.** Use `ui.open_document` when they
  want to see where something is. It opens the viewer now and nothing is kept.

Often it is both: cite what you answered from, and open the document only if they
asked to see it. Only cite ids that come back under `cited`.

## Two things to get right

- **Only outline what you queried.** If you did not read a block's row, do not
  pass its id. A box should always be backed by text you saw.
- **Several documents** in one table: open one `document` at a time, filtering
  the SQL to that `document_id`.
