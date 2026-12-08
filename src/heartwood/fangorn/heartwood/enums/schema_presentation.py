"""Shared vocabulary for the rendered dataset-schema block.

The dataset schema is rendered to text by xylem's MCP presenter and parsed back
by the entmoot sandbox SDK, so the labels inside that block are a **cross-package
wire contract**, not presentation detail. They live here so producer and consumer
key off ONE token instead of a matched pair of hardcoded literals that nothing
binds together — the same reason ``ContentLabels.DATA`` is shared rather than
duplicated.

The specific failure this prevents: ``workspace.schema()`` parses the SQL table
name out of the rendered block, because that name is NOT derivable from the
dataset id (ids are opaque ``cedar-<hex>``; table names are title-cased titles).
If the presenter's wording drifted while a private copy of the label did not, the
parse would silently yield ``None`` and the agent's next step would become
``SELECT * FROM None`` — a break in the exact path the inline-rows work exists to
make one call.
"""

# Rendered as ``{SCHEMA_TABLE_NAME_LABEL} {table_name}`` by xylem's presenter and
# matched as a line prefix by the SDK's parser. Includes the colon so both sides
# agree on the full prefix rather than re-adding punctuation independently.
SCHEMA_TABLE_NAME_LABEL = "Table Name (for SQL):"

__all__ = ["SCHEMA_TABLE_NAME_LABEL"]
