"""Chainable, typed workspace-object handle for the sandbox SDK.

Every SDK call that produces or references a workspace object returns a
:class:`WorkspaceObject` instead of a raw dict. This is a deliberate improvement
over the raw-dict pattern: the agent no longer indexes ``result["id"]`` or
guesses at ``result["columns"][0]["name"]`` (a top source of hallucination).
Instead it holds a typed handle whose ``repr`` shows the title, row count, and
column names, and whose methods chain the next operation:

    hot = data.query("esri-...").summarize()          # inspect
    corridors = (
        data.query("ais-feed")
        .segment_tracks(entity_id_col="MMSI")
        .extract_corridors(hot)
    )

Naming: this reuses the domain's vocabulary rather than inventing one. The
workspace holds *objects* (SPATIAL / TABULAR / DOCUMENT) — that is the word the
system prompt and UI already use — so the agent-facing handle is a
``WorkspaceObject``. It subclasses heartwood's :class:`WorkspaceRef` (the
consumer projection every SDK read-path already returns), inheriting its typed
fields (``id``, ``title``, ``columns``, ``table_name``, ``dimensions``) and
computed capabilities (``is_spatial``, ``is_temporal``). It adds only the
behaviour the sandbox needs: a bound invoker and chaining methods.

(Distinct from heartwood's storage-side ``WorkspaceObject`` canonical model,
which the agent never sees — the SDK operates on the projection.)

Design notes:
* ``extra="allow"`` so the handle keeps fields the projection omits (notably
  ``location``, which ``WorkspaceRef`` deliberately drops) and tolerates fields
  added later without a code change.
* The invoker is a ``PrivateAttr`` — it never appears in serialisation, so
  passing a handle back as a tool argument sends only data, never machinery.
* ``SDKToolInvoker.coerce_ref`` already serialises any ``BaseModel`` via
  ``model_dump``, so a handle flows into every downstream tool argument with no
  special-casing.
"""

from __future__ import annotations

import copy
import difflib
import re
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, PrivateAttr

from fangorn.entmoot.infrastructure.sandbox.sdk.analytics import AnalyticsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.geo import GeoNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.notices import notice_suffix
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import WorkspaceNamespace
from fangorn.heartwood.models import WorkspaceRef, cap_note

if TYPE_CHECKING:
    from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


class GuardedLocation(str):
    """The dataset's S3 URI — a real string, but not openable as a local file.

    ``ds.location`` stays a fully familiar attribute (it *is* the URI: it
    prints, compares, and concatenates like any string), so the agent isn't
    tripped by a missing field or an unfamiliar accessor. But a workspace
    dataset can be many GB, and ``pd.read_parquet(ds.location)`` /
    ``pd.read_csv(...)`` would stream the whole object into the sandbox pod and
    OOM-kill the process — a fatal, uncatchable death mid-turn, the worst
    failure mode for an agent.

    pandas/pyarrow (and ``open()``) call ``__fspath__`` on a path-like before
    doing any I/O, so raising there stops the load before a single byte is read
    and hands back a clear, catchable error that names the right tool. The agent
    gets an actionable message instead of a dead kernel.
    """

    def __fspath__(self) -> str:
        raise ValueError(
            "Reading a workspace dataset directly (e.g. pd.read_parquet on "
            f"'{str.__str__(self)}') would load the entire dataset into the "
            "sandbox and can OOM-kill it. Query it server-side instead: "
            "obj.sql('SELECT ...') runs on DuckDB over the full dataset and "
            "returns the result as a DataFrame; obj.head() gives a small sample "
            "to orient. Use the raw URI only for data you know is small."
        )


class WorkspaceObject(WorkspaceRef):
    """A typed, chainable handle to a workspace object.

    Subclasses the domain projection :class:`fangorn.heartwood.models.WorkspaceRef` and
    binds an :class:`SDKToolInvoker` so results can be piped:
    ``data.query(...).summarize()``. Construct via :meth:`from_result`.
    """

    model_config = ConfigDict(extra="allow")

    _invoker: "SDKToolInvoker | None" = PrivateAttr(default=None)

    @classmethod
    def from_result(
        cls,
        result: dict[str, Any],
        invoker: "SDKToolInvoker",
    ) -> "WorkspaceObject":
        """Build a handle from a gateway result dict, binding the invoker.

        Args:
            result: The dict a tool returned (a WorkspaceRef projection). Must
                carry an ``id``.
            invoker: The SDK invoker, stored privately for chaining.

        Returns:
            A validated handle bound to the invoker.
        """
        # Backfill workspace_id from the session when the tool result omits it.
        # A handle belongs to a workspace, but the WorkspaceRef projection tools
        # return doesn't include workspace_id — so a handle passed back to a tool
        # whose arg is a full WorkspaceObject would fail validation with
        # "workspace_id Field required". The invoker knows the session workspace;
        # stamping it here makes the handle a complete, round-trippable object.
        # getattr-guarded because the cross-turn persistence path rebinds
        # with a detached/sentinel invoker (str or None) that has no workspace_id.
        invoker_ws = getattr(invoker, "workspace_id", None)
        if not result.get("workspace_id") and invoker_ws:
            result = {**result, "workspace_id": invoker_ws}
        obj = cls.model_validate(result)
        obj._invoker = invoker
        # Keep ``location`` familiar and accessible, but guard it against being
        # opened as a local file (which would OOM the sandbox on a big dataset).
        extra = obj.model_extra
        if extra and isinstance(extra.get("location"), str):
            extra["location"] = GuardedLocation(extra["location"])
        return obj

    # -- Copy-safety --------------------------------------------------------
    # A handle rides on a ``sql()`` result frame's ``.attrs['dataset']``. pandas
    # deep-copies ``.attrs`` inside ``__finalize__`` on ordinary ops
    # (``df.to_string()``, ``.iterrows()``, a column slice), which would try to
    # deepcopy the bound ``_invoker`` — and the invoker holds the event loop / an
    # ``RLock`` that CANNOT be pickled/deepcopied (``TypeError: cannot pickle
    # '_thread.RLock'``). That turned every post-``sql()`` cell into a crash.
    # Copying a handle must clone its DATA but SHARE the one live invoker by
    # reference (a copied handle should chain against the same gateway, never
    # clone the loop), so both copy hooks rebind ``_invoker`` without copying it.

    def __copy__(self) -> "WorkspaceObject":
        clone = type(self).model_validate(self.model_dump())
        clone._invoker = self._invoker
        return clone

    def __deepcopy__(self, memo: dict[int, Any]) -> "WorkspaceObject":
        clone = type(self).model_validate(copy.deepcopy(self.model_dump(), memo))
        clone._invoker = self._invoker  # shared by reference, never deep-copied
        return clone

    @staticmethod
    def looks_like_object(result: Any) -> bool:
        """Heuristic: does a tool result describe a persisted workspace object?

        A workspace-object receipt always carries an ``id`` plus at least one
        locator (``location`` or ``table_name``). Read-only results (SQL rows,
        summary stats, ML job status) lack those, so they stay plain dicts.
        """
        return (
            isinstance(result, dict)
            and isinstance(result.get("id"), str)
            and bool(result.get("id"))
            and ("location" in result or "table_name" in result)
        )

    @property
    def columns(self) -> list[dict[str, str]] | None:
        """Column schema from the tabular dimension, or None when unknown."""
        if self.dimensions is None or self.dimensions.tabular is None:
            return None
        return self.dimensions.tabular.columns

    @property
    def identity_column(self) -> str | None:
        """The declared per-row identity column, or None."""
        if self.dimensions is None or self.dimensions.tabular is None:
            return None
        return self.dimensions.tabular.identity_column

    @property
    def column_names(self) -> list[str]:
        """Column names, or an empty list when the schema is unknown."""
        if not self.columns:
            return []
        return [c.get("name", "") for c in self.columns]

    # -- Forgiving attribute access -------------------------------------
    # A code-native agent reaches for fields the handle doesn't literally have
    # — ``.rows``/``.row_count`` for the row count (stored as ``size``),
    # ``.name`` for ``.title``, and so on (observed on live traces). Rather
    # than grow a hand-written alias per miss — which balloons the class
    # surface and bakes in one model's
    # reflexes — a wrong guess self-heals through ONE general handler: it names
    # the real fields and, when the guess is close, the field it likely meant.
    # This mirrors the misses the sandbox already heals generically
    # (SandboxNamespace.__getattr__ for method names; the invoker's schema/
    # signature hints for arguments), so a dead-ended turn becomes a one-turn
    # recovery for any field — present or future — with no per-guess code.

    def __getattr__(self, name: str) -> Any:
        # __getattr__ only runs when normal lookup already failed, so real
        # fields, properties, and methods never reach here. Delegate to Pydantic
        # first — it serves private attrs (``_invoker``) and ``extra="allow"``
        # fields (``location``); only a genuine miss falls through.
        try:
            return super().__getattr__(name)
        except AttributeError:
            pass
        # Never dress up dunder/private misses — those are internal protocol
        # lookups (copy, pickle, IPython), not agent field guesses, and a hint
        # (or the model_extra access below) could corrupt or recurse them.
        if name.startswith("_"):
            raise AttributeError(name)
        raise AttributeError(self._attribute_hint(name))

    def _attribute_hint(self, name: str) -> str:
        """Build a self-healing message naming the real fields for a bad guess.

        Lists the handle's actual fields and, when the guess is a close match
        to one, suggests it — turning ``obj.<wrong>`` from a dead end into a
        one-turn fix. General over every field, so no accessor has to be
        hand-added for each hallucinated name.
        """
        fields = self._public_field_names()
        # Bias the fuzzy match toward the row-count field: ``size`` reads
        # nothing like ``rows``/``row_count``/``n_rows`` (the reflexes live
        # traces showed most), so difflib alone would never suggest it. Seeding
        # those spellings lets the general matcher name the right field without
        # hard-coding a property for each.
        candidates = fields + ["rows", "row_count", "n_rows"]
        close = difflib.get_close_matches(name, candidates, n=3, cutoff=0.6)
        suggestions = [
            "size" if c in {"rows", "row_count", "n_rows"} else c for c in close
        ]
        # De-dupe while preserving order (a match on both 'rows' and 'row_count'
        # would otherwise suggest 'size' twice).
        seen: set[str] = set()
        suggestions = [s for s in suggestions if not (s in seen or seen.add(s))]
        msg = f"'WorkspaceObject' has no attribute '{name}'."
        if suggestions:
            msg += f" Did you mean: {', '.join(suggestions)}?"
        what = (
            "row count is 'size'"
            if self.is_queryable
            else "'size' is the byte size; this object has no rows"
        )
        msg += f" Available fields: {', '.join(fields)} ({what})."
        return msg

    def _public_field_names(self) -> list[str]:
        """Real attribute names on this handle — model fields plus any extras."""
        names = set(type(self).model_fields)
        # Schema accessors are properties (they read dimensions.tabular),
        # not model fields — name them so the self-heal hint still offers them.
        names.update({
            "columns",
            "identity_column",
            "column_names",
        })
        if self.model_extra:
            names.update(self.model_extra)
        return sorted(names)

    # -- Forgiving mapping access ---------------------------------------
    # The agent may reach for ``obj["id"]`` out of dict habit (SDK results used
    # to be dicts). Support it so that habit self-heals into the typed field
    # instead of raising — one less way to waste a turn.

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-style accessor over the handle's fields."""
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key)

    def _bound_invoker(self) -> "SDKToolInvoker":
        """Return the bound invoker or raise a clear error if unbound."""
        if self._invoker is None:
            raise RuntimeError(
                "This WorkspaceObject is not bound to an SDK invoker, so it "
                "cannot chain operations. Handles returned by SDK calls are "
                "bound automatically; one built by hand is not."
            )
        return self._invoker

    # ------------------------------------------------------------------
    # Chaining — fluent entry points that delegate to the SDK namespaces
    #
    # Each method just calls the matching namespace with ``self`` as the
    # dataset argument. The namespaces own the tool names and argument shapes
    # (single source of truth); the invoker wraps dataset-shaped results back
    # into a ``WorkspaceObject`` automatically, so a pipeline stays fluent:
    # ``data.query(...).summarize()`` or ``.buffer(500).sql(...)``.
    # ------------------------------------------------------------------

    def schema(self) -> dict[str, Any]:
        """Fetch the full column schema for this object.

        Returns the same ref-shaped dict as ``workspace.schema`` — ``id``,
        ``table_name``, ``text`` — so the result can be passed straight into a
        query instead of only being read by eye.
        """
        return WorkspaceNamespace(self._bound_invoker()).schema(self.id)

    def head(self, limit: int = 10) -> Any:
        """Peek at the first ``limit`` rows of this dataset as a pandas DataFrame.

        Convenience for ``self.sql("SELECT * FROM <this> LIMIT n")`` — a peek is
        just a query, so it comes back the same way every result does: a real
        DataFrame you compute on (``.columns``, ``df[['a','b']]``, ``.describe()``
        all work). Default 10 rows. Write the SQL yourself for anything more —
        specific columns, a WHERE, an ORDER BY — and push heavy work (filters,
        aggregations, joins) into that SQL so you get back a small result rather
        than a big raw table.
        """
        # Sanitize the table identifier to [a-z0-9_] before interpolating it.
        # ``table_name`` is a plain ``str`` field with no charset validator here
        # (heartwood's canonical WorkspaceObject derives its own via
        # ``_title_to_table_name``; this SDK class extends WorkspaceRef, which
        # does not), so re-derive the same guarantee at the call site regardless
        # of how the field was populated.
        raw = self.table_name or self.title or "data"
        table = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_") or "data"
        # nosec B608 -- table sanitized to [a-z0-9_] above; limit is int()-coerced
        return self.sql(f"SELECT * FROM {table} LIMIT {int(limit)}")  # nosec B608

    def preview(self, limit: int = 10) -> Any:
        """Alias for :meth:`head` — peek at a few rows of this dataset."""
        return self.head(limit)

    def summarize(self) -> dict[str, Any]:
        """Get column-level summary statistics for this object."""
        return AnalyticsNamespace(self._bound_invoker()).summarize(self)

    def sql(self, query: str, title: str | None = None) -> Any:
        """Run SQL with this object in scope; returns the RESULT ROWS as a frame.

        Returns a **pandas DataFrame** of the result in one call — compute on it
        directly (``df['n'].sum()``, ``df.groupby(...)``). The full result is
        also persisted, with its handle on ``df.attrs['dataset']`` for
        chaining/training. Use ``self.table_name`` in the FROM clause. For
        multi-object joins use ``analytics.sql([...], query)``. See
        :meth:`AnalyticsNamespace.sql` for the full contract.
        """
        return AnalyticsNamespace(self._bound_invoker()).sql([self], query, title)

    def buffer(
        self, distance_m: float, title: str | None = None
    ) -> "WorkspaceObject | dict[str, Any]":
        """Create a buffer zone around these features."""
        return self._geo().buffer(self, distance_m, title)

    def distance_to(
        self,
        other: "WorkspaceObject | str | dict[str, Any]",
        title: str | None = None,
    ) -> "WorkspaceObject | dict[str, Any]":
        """Compute distances from these features to ``other``."""
        return self._geo().distance(self, other, title)

    def intersect(
        self,
        filter: "WorkspaceObject | str | dict[str, Any]",
        title: str | None = None,
    ) -> "WorkspaceObject | dict[str, Any]":
        """Keep features that intersect the ``filter`` geometry."""
        return self._geo().intersect(self, filter, title)

    def _geo(self) -> Any:
        return GeoNamespace(self._bound_invoker())

    def __repr__(self) -> str:
        """A compact, information-dense handle line.

        This is the whole point of the pointer model: the agent sees the id,
        title, row count, table name, and the real column NAMES (bare, not the
        verbose ``[{'name':..,'type':..}]`` dicts) — enough to write correct SQL
        without guessing — in ~1 line instead of a multi-KB field dump. Because
        the notebook persists variables across calls, the agent prints a handle
        once to learn its schema and thereafter just references the variable;
        the small repr keeps context flat even when a handle is printed again.

        ``__str__`` is aliased to this, so ``print(obj)`` is compact too —
        Pydantic's default ``__str__`` would otherwise dump every field.
        """
        parts = [f"WorkspaceObject id={self.id!r}"]
        if self.title:
            parts.append(f"title={self.title!r}")
        if self.size is not None:
            # Label with the REAL accessor name (``size``), not a friendlier but
            # fictional ``rows=``/``bytes=``: the agent calls what it reads, and
            # ``.rows`` is an AttributeError. ``size`` is a row count for
            # STRUCTURED data but BYTES for BLOB/UNSTRUCTURED, so the unit goes
            # beside it.
            unit = "rows" if self.is_queryable else "bytes"
            if self.truncated and self.is_queryable:
                unit = f"{unit}, CAPPED slice: the source likely has more"
            parts.append(f"size={self.size} ({unit})")
        if self.table_name:
            parts.append(f"table={self.table_name!r}")
        cols = self.column_names
        if cols:
            # Column NAMES only (no type dicts) — the agent needs them all for
            # SQL, and names-only is ~10x smaller than the field-dict dump.
            # Cap generously; note the total when trimmed.
            shown = ", ".join(cols[:40])
            suffix = f", … (+{len(cols) - 40} more)" if len(cols) > 40 else ""
            parts.append(f"cols({len(cols)})=[{shown}{suffix}]")
        line = f"<{' '.join(parts)}>"
        # A capped result is a slice of a larger answer: say so beside the
        # handle, so a count read off it is not reported as the total.
        if self.truncated:
            line += f"\n{cap_note(self.row_cap)}"
        return line + notice_suffix(self)

    __str__ = __repr__


__all__ = ["GuardedLocation", "WorkspaceObject"]
