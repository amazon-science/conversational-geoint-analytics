"""SDK workspace namespace — inspect what data is already in the workspace.

Maps to:
  workspace.find()             → xylem-workspace_SearchDatasets
  workspace.datasets()         → xylem-workspace_ListWorkspaceDatasets
  workspace.schema()           → xylem-workspace_GetDatasetSchema
  workspace.save()             → roots-platform-analytics_SaveDataset

This namespace is workspace INTROSPECTION plus one persist verb for a
notebook-built frame (``save``). Authoring documents lives on its own sibling
namespace, ``artifacts.*`` (write/check/get/update/delete), the same way running
code lives on ``scripts.*`` — each author-then-persist lifecycle is its own
namespace rather than bolted here. ``find`` locates any workspace object,
artifacts included, so there is no artifact-specific listing.

(No ``servers()`` — an agent has no reason to browse the MCP server registry;
data discovery is ``catalog.search`` / ``workspace.find``. Removed after a live
battery showed 0/6 realistic tasks ever called it. The underlying
ListRegisteredServers tool remains, now scope-filtered, for infra callers.)
"""

import base64
import io
import json
from typing import Any

import pandas as pd

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.heartwood.enums import SCHEMA_TABLE_NAME_LABEL
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import MAX_SAVE_PARQUET_BYTES

# Max serialized-parquet size workspace.save will transport. Checked here,
# BEFORE base64+transport, so a too-large frame fails instantly in the notebook
# with an actionable message instead of paying the full encode+round-trip only
# to be rejected server-side. The one shared heartwood constant — roots-platform-analytics
# SaveDataset's server-side backstop imports the SAME value so they can't drift.
_MAX_SAVE_PARQUET_BYTES = MAX_SAVE_PARQUET_BYTES


def _index_is_meaningful(df: pd.DataFrame) -> bool:
    """Whether ``df``'s index carries data worth persisting as a column.

    A plain unnamed ``RangeIndex`` (the default 0,1,2,… row counter) is noise;
    dropping it on save is correct. Anything else — a named index, a MultiIndex,
    or a non-range index (timestamps, a groupby/value_counts key) — is real data
    the agent built and must survive the save. Kept deliberately narrow: only
    the unnamed-RangeIndex case is treated as droppable.
    """
    index = df.index
    if isinstance(index, pd.MultiIndex):
        return True
    if index.name is not None or (
        index.names and any(n is not None for n in index.names)
    ):
        return True
    return not isinstance(index, pd.RangeIndex)


def _as_dataset_records(raw: Any) -> list[dict[str, Any]]:
    """Normalize ListWorkspaceDatasets output to a plain list of record dicts.

    The tool returns a structured ``{"datasets": [...], "total", ...}`` dict on
    the happy path, a ``{"text": "No datasets found..."}`` message when the
    workspace is empty, and — for robustness — may historically surface a
    ``{"items": ["<json string>"]}`` wrapping. The agent's natural code iterates
    the result and calls ``ds["id"]``/``ds.get(...)`` on each element, so this
    method returns the record list directly rather than a container dict the
    agent would iterate into keys.
    """
    if isinstance(raw, list):
        # Legacy {"items": [...]} wrapping (list of json strings) or a raw list.
        records: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                records.append(item)
            elif isinstance(item, str):
                try:
                    parsed = json.loads(item)
                except (json.JSONDecodeError, TypeError) as e:
                    # Don't silently drop a record we couldn't parse — a missing
                    # dataset that should have shown up is exactly the kind of
                    # anomaly worth a breadcrumb. Mirrors notes.py's handling of
                    # the same unparseable-entry case. Truncate so one bad blob
                    # can't flood the log.
                    logger.warning(
                        f"workspace.datasets: skipping unparseable record: "
                        f"{item[:120]!r} ({e})"
                    )
                    continue
                if isinstance(parsed, dict) and "datasets" in parsed:
                    records.extend(parsed["datasets"])
                elif isinstance(parsed, dict):
                    records.append(parsed)
                elif isinstance(parsed, list):
                    records.extend(p for p in parsed if isinstance(p, dict))
        return records
    if isinstance(raw, dict):
        if isinstance(raw.get("datasets"), list):
            return raw["datasets"]
        if isinstance(raw.get("items"), list):
            return _as_dataset_records(raw["items"])
        # {"text": "No datasets found..."} (empty workspace) → no records.
        return []
    return []


def _schema_text(raw: Any) -> str:
    """Flatten GetDatasetSchema's payload to its rendered text.

    The tool answers with TextContent, which the invoker surfaces as
    ``{"items": ["<rendered text>"]}`` (a list payload) or ``{"text": ...}``.
    Both collapse to the same human-readable block.
    """
    if isinstance(raw, dict):
        items = raw.get("items")
        if isinstance(items, list):
            return "\n".join(str(i) for i in items)
        text = raw.get("text")
        if text is not None:
            return str(text)
        return ""
    if isinstance(raw, list):
        return "\n".join(str(i) for i in raw)
    return "" if raw is None else str(raw)


def _parse_table_name(text: str) -> str | None:
    """Pull the SQL table name out of a rendered schema block.

    Matches ``SCHEMA_TABLE_NAME_LABEL`` — the SAME constant xylem's presenter
    renders with — so the two sides of this text contract cannot drift apart. The
    name is not derivable from the dataset id (ids are opaque ``cedar-<hex>``;
    table names are title-cased titles), so a silent parse failure here would
    turn the agent's next step into ``SELECT * FROM None``.
    """
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(SCHEMA_TABLE_NAME_LABEL):
            name = stripped[len(SCHEMA_TABLE_NAME_LABEL) :].strip()
            return name or None
    return None


class WorkspaceNamespace(SandboxNamespace):
    """SDK workspace.* namespace for workspace inspection.

    Provides visibility into what data and servers are already available,
    so the model can reuse existing datasets and understand the environment.
    """

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def find(self, query: str = "", limit: int = 10) -> list[dict[str, Any]]:
        """Find datasets by name/keyword across the workspace (full-text search).

        THIS is how you locate a dataset the user named (e.g. "the
        'ab20-ais-westcoast' dataset", "the population baseline"). It searches
        ALL datasets by relevance, so it finds a match no matter how old it is —
        unlike ``datasets()``, which only shows the most recent page and will
        miss an older dataset entirely. Prefer ``find`` whenever you know what
        you're looking for; fall back to ``datasets()`` only to browse.

        Note: this searches DATASETS already in your workspace. To fetch NEW
        data from an external source (earthquakes, weather, …), use
        ``data.sources`` instead (``dir(data.sources)`` lists them).

        If you already have the exact dataset id, skip search and go straight to
        ``schema(id)`` or a SQL query — both resolve a known id directly.

        Args:
            query: Keywords to match against dataset id/title/description.
                Empty lists recent datasets.
            limit: Max results to return (1-50, default 10).

        Returns:
            A **list of matching dataset records** (best match first), each a
            dict with ``id``, ``title``, ``structure``, ``description``,
            ``relevance``. Index it directly — the top hit is
            ``workspace.find("ais")[0]`` and its id ``workspace.find("ais")[0]["id"]``.
            Empty list when nothing matches (so ``for ds in workspace.find(...)``
            is always safe). Same record shape as ``datasets()``.
        """
        raw = self._invoker.invoke(
            "xylem-workspace_SearchDatasets",
            {"query": query, "limit": limit},
        )
        # Return a plain record list — not the ``{"datasets": [...]}`` wrapper —
        # so the agent's reflexive ``find(...)[0]`` / iteration works first try.
        # Same normalizer, and so the same shape, as datasets().
        return _as_dataset_records(raw)

    def datasets(self, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
        """Browse recent datasets in the workspace (most recent first).

        Returns datasets from prior tool calls or prior conversations, so you
        can reuse data instead of re-fetching it. Returns a **list of dataset
        records** you can iterate directly — each is a dict with ``id``,
        ``title``, ``structure``, ``table_format``, ``size``, ``is_spatial``,
        ``is_temporal``, ``created_at``::

            for ds in workspace.datasets():
                print(ds["id"], ds["title"])

        This is PAGINATED and newest-first — it returns at most ``limit``
        datasets (default 20, max 100), NOT the whole workspace. A specific
        dataset the user named may be older than this page and won't appear
        here at all, so DO NOT conclude a dataset is missing just because it's
        absent from this list. To locate a dataset by name, use
        ``workspace.find(name)`` (searches all datasets by relevance); to open a
        known id, use ``schema(id)`` directly. Use ``datasets()`` only to browse
        what's recent.

        Args:
            limit: Max datasets to return (1-100, default 20).
            offset: Number to skip for pagination (datasets are newest-first).

        Returns:
            List of dataset record dicts (empty when the workspace has none).
        """
        raw = self._invoker.invoke(
            "xylem-workspace_ListWorkspaceDatasets",
            {"limit": limit, "offset": offset},
        )
        return _as_dataset_records(raw)

    def schema(self, dataset_id: str) -> dict[str, Any]:
        """Get column names and types for a dataset (returns a usable handle).

        The result carries ``id`` and ``table_name`` as DATA, so it can be
        passed straight back into a query — the reflex this method invites::

            s = workspace.schema(ds_id)
            analytics.sql([s], f"SELECT * FROM {s['table_name']} LIMIT 5")

        Without ``id`` on the result that first line raised
        ``ValueError: Dataset dict is missing required 'id' key``, and the
        agent's fallback — deriving a table name from the id — is a guaranteed
        DuckDB ``Table with name ... does not exist`` error, because SQL table
        names are title-cased titles, not the opaque ``cedar-<hex>`` id. Both
        dead-ends are why this returns a ref-shaped dict rather than the raw
        rendered text.

        Args:
            dataset_id: Dataset ID from workspace.datasets()/find() or from
                a prior data.query()/geo.* result's 'id' field.

        Returns:
            Dict with ``id`` (the dataset ref), ``table_name`` (use this in
            your SQL FROM clause; None if the tool didn't report one), and
            ``text`` (the full rendered schema — columns, types, status).
        """
        raw = self._invoker.invoke(
            "xylem-workspace_GetDatasetSchema",
            {"dataset_id": dataset_id},
        )
        text = _schema_text(raw)
        return {
            "id": dataset_id,
            "table_name": _parse_table_name(text),
            "text": text,
        }

    def save(
        self,
        df: pd.DataFrame,
        name: str,
        *,
        latitude_column: str | None = None,
        longitude_column: str | None = None,
        crs: str | None = None,
    ) -> dict[str, Any]:
        """Persist an in-memory DataFrame as a workspace dataset (returns a handle).

        THIS is how you turn a DataFrame you built in the notebook — synthesized
        rows, a feature matrix, scored predictions — into a real workspace
        dataset with an ``s3://`` location, returning a handle you can pass
        straight to another tool. To put it on the MAP, name its coordinate
        columns: ``latitude_column=``, ``longitude_column=``.

        Use this before training: a training Job runs in a SEPARATE pod that can
        only read ``s3://`` locations, so writing a DataFrame to a local path
        (``df.to_parquet("/mnt/x.parquet")``) leaves the Job unable to find it —
        a FileNotFoundError. ``workspace.save`` is the correct bridge: save the
        DataFrame, then pass the returned handle as the training dataset.

        Prefer fetching a real source (``catalog.search`` → ``data.query``) or a
        server-side ``analytics.sql`` result when one exists — those are already
        persisted. Reach for ``save`` only when the data genuinely originates
        in your notebook.

        Without a coordinate declaration the dataset is TABULAR (the
        training-data case) and cannot be shown on the map, even when the frame
        has columns named ``lat``/``lon`` — nothing is inferred from names.

        To put a frame you built on the MAP (scored rows, a joined result, model
        predictions), name its coordinate columns::

            saved = workspace.save(preds, name="Vessel predictions",
                                   latitude_column="latitude",
                                   longitude_column="longitude")
            ui.show(saved, style="points", color_field="predicted_type")

        The rows get point geometry and the dataset a spatial dimension; the
        coordinate columns stay as ordinary columns. Pass ``crs=`` when the
        columns are not lon/lat degrees (e.g. ``crs="EPSG:32631"`` for UTM
        metres); the stored geometry is reprojected to EPSG:4326. A declared
        column that is missing, not numeric, or out of range fails here, naming
        the column. A row with a null coordinate is kept with no geometry.

        A GeoDataFrame keeps its own geometry and CRS (pass ``crs=`` only if it
        has none). Results of ``geo.*``/``spatial.*`` methods are already
        persisted with geometry intact — no need to save them again.

        A default row-number index is dropped; a meaningful index (a named
        index, a MultiIndex, or a non-range one — e.g. the category labels of a
        ``value_counts`` / ``groupby`` result) is preserved as a column, so you
        don't silently lose it. ``reset_index()`` yourself first if you want to
        control the column names.

        Args:
            df: The pandas DataFrame (or GeoDataFrame) to persist — numbers,
                strings, timestamps, booleans.
            name: Human-readable name for the saved dataset.
            latitude_column: Column holding latitude (Y). Pass together with
                ``longitude_column`` to make the dataset mappable.
            longitude_column: Column holding longitude (X).
            crs: CRS of the declared coordinate columns, or of a GeoDataFrame
                that has none. Defaults to EPSG:4326.

        Returns:
            A dict/handle for the saved dataset — ``id``, ``title``, ``columns``,
            and an ``s3://`` ``location``. Pass it (or its ``id``) to
            ``ml.train``, ``analytics.sql``, etc.
        """
        # Serialize to parquet (dtype-faithful, unlike JSON records) and hand
        # the bytes to the analytics SaveDataset tool, which writes S3 Iceberg
        # via the same persistence path analytics.sql results use. base64 so the
        # binary payload survives the JSON tool-argument transport.
        #
        # Preserve a MEANINGFUL index. A default RangeIndex (0,1,2,…) is row-
        # number noise and is dropped (index=False). But a named index, a non-
        # range index (timestamps, a groupby/value_counts key), or a MultiIndex
        # carries data the agent built — dropping it silently would save a
        # dataset missing a column they expect (a value_counts frame would lose
        # its category labels). Reset such an index into real columns first.
        to_write = df.reset_index() if _index_is_meaningful(df) else df
        # Drop DataFrame.attrs before serializing. pandas writes ``.attrs`` into
        # the parquet metadata as JSON, and a ``sql()`` result frame carries its
        # persisted-dataset handle on ``attrs['dataset']`` (a WorkspaceObject,
        # not JSON-serializable) — so ``to_parquet`` would raise
        # "Object of type WorkspaceObject is not JSON serializable" and break the
        # natural ``workspace.save(analytics.sql(...))`` chain. The attrs are SDK
        # metadata, never dataset content, so they must not be persisted anyway.
        # Copy only when attrs are present so the common path stays zero-cost.
        if to_write.attrs:
            to_write = to_write.copy()
            to_write.attrs = {}
        buffer = io.BytesIO()
        to_write.to_parquet(buffer, index=False)
        payload = buffer.getvalue()
        # Fail fast in the notebook if the frame is too big to transport, before
        # paying the base64 + round-trip cost. workspace.save is for
        # notebook-scale tables; bulk data belongs in a source fetch
        # (data.query) or a server-side materialization (analytics.sql).
        if len(payload) > _MAX_SAVE_PARQUET_BYTES:
            raise ValueError(
                f"workspace.save: this DataFrame serializes to "
                f"{len(payload) // (1024 * 1024)} MiB of parquet, over the "
                f"{_MAX_SAVE_PARQUET_BYTES // (1024 * 1024)} MiB limit. Save is "
                "for notebook-built tables, not bulk data — fetch large data "
                "from a source (data.query) or materialize it server-side with "
                "analytics.sql() instead of building it in the notebook."
            )
        encoded = base64.b64encode(payload).decode("ascii")
        arguments: dict[str, Any] = {"data": encoded, "result_name": name}
        # Sent only when given, so an undeclared save sends exactly what it
        # always has. The server validates the declaration against the frame.
        declared = {
            "latitude_column": latitude_column,
            "longitude_column": longitude_column,
            "crs": crs,
        }
        arguments.update({k: v for k, v in declared.items() if v is not None})
        return self._invoker.invoke("roots-platform-analytics_SaveDataset", arguments)
