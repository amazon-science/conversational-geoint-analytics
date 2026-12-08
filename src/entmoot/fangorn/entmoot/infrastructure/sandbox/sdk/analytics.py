"""SDK analytics namespace — data inspection and SQL queries.

Maps to:
  analytics.summarize() → roots-platform-analytics_SummarizeDataset
  analytics.sql()       → roots-platform-analytics_RunSQLQuery (returns the RESULT ROWS
                          as a DataFrame directly — see ``sql``)

Dataset references flow as IDs or WorkspaceRef dicts; the Xylem gateway
resolves them to full WorkspaceObjects before the Roots workers see them.

There is ONE way data enters the notebook: a query result. ``analytics.sql``
runs server-side and hands back a real ``pd.DataFrame`` (rows inline, no
read-back); ``WorkspaceObject.head``/``.sql`` are convenience over the same
path. ``PreviewDataset`` remains only as the server-side row-fetch primitive —
it is not an agent-facing verb here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fangorn.entmoot.infrastructure.sandbox.sdk.inline_rows import frame_inline_result
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)

if TYPE_CHECKING:
    from fangorn.heartwood.models import WorkspaceRef


class AnalyticsNamespace(SandboxNamespace):
    """SDK analytics.* namespace for data inspection and SQL."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def summarize(
        self, dataset: "str | WorkspaceRef | dict[str, Any]"
    ) -> dict[str, Any]:
        """Get summary statistics for a dataset (column types, counts, distributions)."""
        return self._invoker.invoke(
            "roots-platform-analytics_SummarizeDataset",
            {"dataset": self._invoker.coerce_ref(dataset)},
        )

    def sql(
        self,
        tables: "list[str | WorkspaceRef | dict[str, Any]]",
        query: str,
        title: str | None = None,
    ) -> Any:
        """Run SQL across datasets and get the RESULT ROWS back as a DataFrame.

        Executes server-side on DuckDB over the FULL dataset(s), then hands you
        the result the way a warehouse client would: a **pandas DataFrame** you
        compute on directly — ``df['n'].sum()``, ``df.groupby(...)``,
        ``df.nlargest(...)``. ONE call — the rows come back with the query; there
        is no separate step to read your own result.

        Your SQL sizes the result: ``... LIMIT 20`` returns 20 rows, a
        ``GROUP BY`` returns one row per group, ``SELECT count(*)`` returns one.
        Do the heavy lifting in SQL (filter, aggregate, join) — the same way an
        analyst works against a warehouse — and get back a result small enough to
        reason over locally. A query whose result is too large to hold in memory
        raises a clear error asking you to aggregate or add a LIMIT (it is not
        silently truncated, and it never pulls a whole raw table into the
        notebook).

        Each element of ``tables`` is a dataset ID, a WorkspaceObject handle, or
        a WorkspaceRef dict. In the SQL ``FROM`` clause, refer to each dataset by
        its ``table_name`` — the WorkspaceObject repr shows it, or read
        ``obj.table_name``. Do NOT guess an alias like ``t0``. If unsure of the
        names, ``print(obj)`` or ``obj.schema()`` first.

        The full result is ALSO persisted as a new dataset — the handle is on
        ``df.attrs['dataset']``. Use it to chain
        (``df.attrs['dataset'].buffer(500)``), to train (pass the frame anywhere
        a dataset is expected — its handle is read automatically), or to
        reference the result later. Rows to reason over AND a durable dataset,
        from one call.
        """
        arguments: dict[str, Any] = {
            "datasets": [self._invoker.coerce_ref(t) for t in tables],
            "sql_query": query,
        }
        if title:
            arguments["result_name"] = title
        handle = self._invoker.invoke("roots-platform-analytics_RunSQLQuery", arguments)
        return self._frame_sql_result(handle)

    def _frame_sql_result(self, handle: Any) -> Any:
        """Turn a RunSQLQuery result into a computable DataFrame — no read-back.

        RunSQLQuery persists the full result AND hands its rows back inline (the
        gateway lifts them onto ``handle['data']``). The framing is shared with
        the other inline-rows producers; only the too-large recovery text is
        specific to SQL.
        """
        return frame_inline_result(
            handle,
            too_large_hint=(
                "Aggregate it in SQL (GROUP BY / COUNT / summary stats) or add a LIMIT."
            ),
        )
