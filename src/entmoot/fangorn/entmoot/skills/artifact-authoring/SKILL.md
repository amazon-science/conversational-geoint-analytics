---
name: artifact-authoring
description: >-
  Author document artifacts yourself — reports and dashboards (HTML), diagrams
  (SVG), notes (markdown), or source (code) — then persist them with
  artifacts.write. Activate ONCE per conversation, when the user first
  asks for a report, visualization, dashboard, chart, write-up, diagram, or
  downloadable document — these instructions stay in context for the rest of
  the session, so do NOT re-activate on a follow-up turn about the same
  artifact. YOU write the content grounded in figures you already computed;
  artifacts.write only validates and stores it (it does NOT generate).
license: Apache-2.0
metadata:
  sdk-scopes: artifacts
---

# Authoring document artifacts

You write the artifact content yourself, then persist it with
`artifacts.write(title, content, ...)`. That call does **not** generate
anything — it validates the structure and stores your finished bytes as a
workspace object the UI renders. This is deliberate: the content is grounded in
*your* context (the conversation and the figures you computed), so there are no
second-hand hallucinated numbers.

The `artifacts.*` verbs are the document sibling of `scripts.*`: you author, and
these thin verbs check / persist / read / manage — they never generate.

## When NOT to create an artifact

An artifact is for substantial, self-contained work the user will keep, reuse,
or iterate on (a report, dashboard, diagram, document). Do NOT create one for:

- Short or simple answers — a few figures, a small table, a brief explanation
  belong in chat, not a report window.
- One-off answers to a question — if the user asked a question, answer it;
  don't wrap the answer in a document unless they asked for one.
- Explanatory/instructional content that only makes sense inside the
  conversation.
- Bulk data — rows belong in a workspace dataset, not inside an artifact.

When in doubt, answer in chat. One artifact per response unless the user
explicitly asks for more. Unnecessary artifacts are worse than none.

## Always write the COMPLETE document

Every save must contain the full, final content. Never write placeholders or
ellipses like "<!-- remaining sections unchanged -->" or "// rest of the code
stays the same" — the saved bytes ARE the document; anything you elide is gone.
If you are revising, re-author the entire document with the revision applied.

## Not for showing a source document

If the user wants to see where text extracted from a PDF or scanned image came
from, do **not** draw the page or its boxes as an svg/html artifact. Activate the
**document-viewing** skill instead: `ui.open_document(...)` opens the real file
with the blocks outlined.

## When to use which artifact_type

- **html** (default) — reports, dashboards, anything with charts/tables/styling.
  Self-contained: inline CSS and vanilla JS only, **no CDN/external references**
  (it renders in a sandboxed iframe). Use inline SVG or `<canvas>` for charts.
  Images must be inline too — a `data:` URI or inline `<svg>`, never an external
  URL: the sandbox blocks all outbound network, so a remote `<img>`/script/font
  silently fails to load.
- **markdown** — only if the user explicitly asks for markdown/notes. Don't put
  data in a markdown table that should be a workspace dataset.
- **svg** — a standalone diagram or vector chart. Must be well-formed XML.
- **code** — source code; pass `language=` (e.g. "python", "sql").

## The rule that matters: ground every figure

Do NOT state a number you have not computed. Before writing the artifact,
compute every total / average / count / rate with `analytics.sql(...)` or
`.summarize()` during the conversation, read the result, and write those exact
figures into the content. If a figure you need isn't computed yet, compute it
first — never estimate from a sample or invent one. If a value genuinely can't
be computed, say so in the artifact rather than guessing.

For geometry/coordinates in maps or SVG, only draw shapes from real data you
hold — do not fabricate plausible-looking coordinates. This applies to country
and region outlines too: your parametric memory of a coastline is wrong, and a
map artifact drawn from it is wrong in a way the user can see.

So for a map with country/region boundaries:

1. Get authoritative boundary geometry into the workspace. Try
   `workspace.find("boundaries")` (or "countries", "regions") first; if nothing
   suitable is there, acquire it from a boundary source available in this
   workspace — `SearchTools("country boundaries")` finds what is registered.
   Do not proceed without real geometry.
2. `svg = geo.render_svg(boundaries, bbox=[minLon, minLat, maxLon, maxLat])` —
   converts that geometry to SVG paths. Returns `svg["features"]` (each with a
   path `d`), `svg["view_box"]`, `svg["projection_hint"]`, and `svg["object"]`
   (the render persisted as an SVG workspace object). Pass
   `projection="mercator"` if you need it; otherwise take the default.
3. Build the base layer in code from the paths — never retype them:

   ```python
   paths = "".join(
       f'<path d="{f["d"]}" fill="none" stroke="#888"/>' for f in svg["features"]
   )
   doc = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{svg["view_box"]}">{paths}'
   ```

   The paths live in a Python variable, not in your context, so string-build
   them; do not paste path data into your reply or copy it by hand.
4. Place your own points/shapes using `svg["projection_hint"]["formula"]` with
   that hint's `bbox`, `width`, and `height`, so your data lands in the same
   coordinate space as the boundaries. Then close the `</svg>`.
5. Show `svg["attribution"]` if the render returned one.

Never hand-write boundary coordinates, and never mix a hand-picked projection
with the returned paths — the hint IS the transform those paths used.

## Flow

1. Compute the figures (`analytics.sql`, `.summarize()`), read them back.
2. Write the full content as a Python string — real numbers inline, self-contained.
3. `artifacts.write(title, content, artifact_type=..., language=...)`.
   You do NOT pass dataset ids — lineage (which datasets the artifact drew
   from) is recorded automatically by the platform from the data your analysis
   actually read anywhere in this conversation, so dataset provenance can never
   depend on you typing an id.
4. `write` validates as it saves and returns an error to fix if the content is
   invalid — fix and re-save (there is no separate check step; validation is
   inline). Then give a 1–3 sentence summary in chat; the artifact IS the
   response, so don't also paste its content.

## Revising and managing artifacts (CRUD)

`artifacts.write` mints a NEW artifact. To work with one you already saved, use
its handle (or id) with these verbs — never author a near-duplicate:

- **artifacts.update(artifact, content, title=...)** — replace an existing
  artifact's content in place, keeping its id. This is how you refine, extend,
  or correct a report you already saved. Re-author the FULL document with the
  change applied (the saved bytes ARE the document — see "Always write the
  COMPLETE document") and pass the handle from `artifacts.write`. Lineage is
  re-recorded automatically.
- **artifacts.get(artifact)** — read a saved artifact's content back by handle
  or id (e.g. before a targeted revision).
- **artifacts.delete(artifact)** — remove a saved artifact by handle or id.

To FIND an artifact you saved earlier (by name), use `workspace.find("q3
report")` — an artifact is a workspace object, so it turns up in the same search
as any dataset; there is no separate artifact listing.

Prefer `artifacts.update` over a fresh `artifacts.write` whenever the user asks
to change "the report" — it keeps one stable artifact the UI re-renders in place.

## Validation

`artifacts.write` validates as it saves (it strips a single enclosing fence
first, then checks structure) and returns an error you must fix if the content
is malformed:
- **HTML** is lenient — recoverable issues (an unclosed tag) come back as
  *warnings* and still save; a stray leading ` ``` ` code fence is a blocking
  *error* (persist raw HTML, never a fenced block).
- **SVG** is strict — malformed XML is a blocking error (a browser won't render
  it), and a `<!DOCTYPE>`/`<!ENTITY>` declaration is rejected (not needed for
  inline SVG; blocked for safety). Draw shapes with plain elements only.
- **markdown/code** — only checked for being non-empty.
- **size** — content over ~10 MiB is rejected for any type; put bulk data in a
  workspace dataset, not inline in the artifact.

## Example

```python
# 1. compute — real figures, over the full dataset
stats = analytics.sql(
    "SELECT region, COUNT(*) n, AVG(magnitude) avg_mag "
    "FROM quakes GROUP BY region ORDER BY n DESC",
    tables={"quakes": quakes},
)
rows = stats.head()   # read the actual computed values

# 2. author self-contained HTML with those exact numbers (inline SVG bars)
html = f\"\"\"<!DOCTYPE html><html><head><style>
  body{{font-family:system-ui;margin:2rem}} .bar{{fill:#4f7cff}}
</style></head><body>
  <h1>Earthquakes by region</h1>
  <!-- build bars/rows from `rows` — no invented figures -->
</body></html>\"\"\"

# 3. persist — no dataset ids; lineage is recorded automatically
art = artifacts.write("Earthquakes by region", html, artifact_type="html")
print(art)   # handle for the saved artifact

# 4. later, to revise: re-author the FULL document and update in place
#    (same id, not a new artifact)
# art = artifacts.update(art, revised_html)
```
