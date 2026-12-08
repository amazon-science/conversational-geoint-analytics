"""Shared connection to the Xylem gateway for Roots servers.

``XylemConnection`` owns a single ``httpx.AsyncClient`` pointed at the gateway and
exposes the reads a roots server (or an in-server sub-agent) actually needs:
tool discovery and dataset metadata/sample resolution. All calls go through the
gateway's REST surface so the gateway stays the execution boundary.
"""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel, Field

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger

# Server that registers the DuckDB-computed analytic tools (RunSQLQuery,
# SummarizeDataset, ProfileDatasetColumn, …). "Which tools are analytic" is
# answered by asking the gateway for this server's tools, never by a hardcoded
# name list — so the set can't drift from what the analytics server registers.
ANALYTICS_SERVER_ID = "roots-platform-analytics"

_TOOLS_SEARCH_PATH = "/api/v1/gateway/tools/search"
_DATASET_META_PATH = "/api/v1/datasets/{dataset_id}"
_DATASET_DATA_PATH = "/api/v1/datasets/{dataset_id}/data"

_DEFAULT_SAMPLE_ROWS = 10


class DatasetContext(BaseModel):
    """Resolved metadata + optional sample rows for a single dataset."""

    dataset_id: str
    title: str
    description: str | None = None
    columns: list[str] = Field(default_factory=list)
    row_count: int | None = None
    sample_rows: list[dict[str, Any]] = Field(default_factory=list)

    def to_prompt_section(self) -> str:
        """Render as a compact markdown block for a generation prompt.

        Structure and a small illustrative sample only — never the basis for a
        stated figure (the LLM must not compute aggregates from these rows).
        """
        section = f"## {self.title}\n"
        if self.description:
            section += f"{self.description}\n"
        if self.columns:
            section += f"Columns: {', '.join(self.columns)}\n"
        if self.row_count is not None:
            section += f"Rows: {self.row_count}\n"
        if self.sample_rows:
            section += f"\nSample data ({len(self.sample_rows)} rows):\n"
            for row in self.sample_rows:
                section += f"  {row}\n"
        return section


class XylemConnection:
    """A shared, gateway-routed connection used by roots servers and sub-agents.

    Construct once per server (via :meth:`from_config` in the server lifespan, or
    :meth:`wrap` around an existing client) and pass it into the tool context.
    Every method takes the caller's ``auth_headers`` so workspace/identity
    propagation is explicit at the call site.
    """

    def __init__(self, client: httpx.AsyncClient, *, owns_client: bool = False) -> None:
        self._client = client
        self._owns_client = owns_client

    @classmethod
    def from_config(cls, config: Any) -> XylemConnection:
        """Build a connection from a server config exposing ``xylem_url``.

        The connection owns the client it creates and closes it on
        :meth:`aclose` — register that in the server lifespan's exit stack.
        """
        client = httpx.AsyncClient(
            base_url=config.xylem_url,
            timeout=TIMEOUTS.internal_standard,
            transport=httpx.AsyncHTTPTransport(retries=1),
        )
        return cls(client, owns_client=True)

    @classmethod
    def wrap(cls, client: httpx.AsyncClient) -> XylemConnection:
        """Wrap an already-constructed client (caller retains ownership)."""
        return cls(client, owns_client=False)

    @property
    def client(self) -> httpx.AsyncClient:
        """The underlying httpx client, for call sites not yet migrated."""
        return self._client

    async def aclose(self) -> None:
        """Close the underlying client if this connection owns it."""
        if self._owns_client:
            await self._client.aclose()

    async def discover_tool_names(
        self,
        server_id: str,
        auth_headers: dict[str, str],
        *,
        limit: int = 100,
    ) -> set[str]:
        """Return the tool names registered by ``server_id``, via the gateway.

        Returns an empty set on any failure — callers treat "couldn't discover"
        as "no known tools of this kind" and degrade gracefully rather than
        raising into the tool handler.
        """
        try:
            response = await self._client.get(
                _TOOLS_SEARCH_PATH,
                params={"server_id": server_id, "limit": limit},
                headers=auth_headers,
            )
            response.raise_for_status()
        except httpx.HTTPError as e:
            logger.warning(f"Tool discovery for '{server_id}' failed: {e}")
            return set()

        data = response.json()
        items = data.get("items", [])
        names = {
            (item.get("tool") or {}).get("name")
            for item in items
            if isinstance(item, dict)
        }
        names.discard(None)
        logger.debug(f"Discovered {len(names)} tools for server '{server_id}'")
        return names  # type: ignore[return-value]

    async def discover_analytic_tool_names(
        self, auth_headers: dict[str, str]
    ) -> set[str]:
        """Names of the analytic (DuckDB-compute) tools, discovered via xylem."""
        return await self.discover_tool_names(ANALYTICS_SERVER_ID, auth_headers)

    async def get_dataset_metadata(
        self, dataset_id: str, auth_headers: dict[str, str]
    ) -> dict[str, Any] | None:
        """Fetch a dataset's metadata document, or ``None`` if unavailable."""
        try:
            response = await self._client.get(
                _DATASET_META_PATH.format(dataset_id=dataset_id),
                headers=auth_headers,
                timeout=TIMEOUTS.internal_fast,
            )
        except httpx.HTTPError as e:
            logger.warning(f"Could not resolve dataset {dataset_id}: {e}")
            return None
        if response.status_code != 200:
            logger.warning(
                f"Could not resolve dataset {dataset_id}: {response.status_code}"
            )
            return None
        return response.json()

    async def get_dataset_sample(
        self,
        dataset_id: str,
        auth_headers: dict[str, str],
        *,
        limit: int = _DEFAULT_SAMPLE_ROWS,
    ) -> list[dict[str, Any]]:
        """Fetch up to ``limit`` sample rows for a dataset (empty on failure).

        Normalises the two response shapes the data endpoint returns: a plain
        ``rows``/``data`` array, or a GeoJSON ``FeatureCollection`` (whose
        ``features[].properties`` carry the tabular values).
        """
        try:
            response = await self._client.get(
                _DATASET_DATA_PATH.format(dataset_id=dataset_id),
                headers=auth_headers,
                params={"limit": limit, "format": "json"},
                timeout=TIMEOUTS.internal_standard,
            )
        except httpx.HTTPError as e:
            logger.warning(f"Could not read sample for dataset {dataset_id}: {e}")
            return []
        if response.status_code != 200:
            return []

        data = response.json()
        raw = data.get("rows") or data.get("data") or []
        if isinstance(raw, dict) and raw.get("type") == "FeatureCollection":
            rows = raw.get("features", [])
        elif isinstance(raw, list):
            rows = raw
        else:
            rows = []

        normalised: list[dict[str, Any]] = []
        for row in rows[:limit]:
            if isinstance(row, dict):
                normalised.append(row.get("properties", row))
            else:
                normalised.append({"value": row})
        return normalised

    async def resolve_dataset_context(
        self,
        dataset_ids: list[str],
        auth_headers: dict[str, str],
        *,
        sample_rows: int = _DEFAULT_SAMPLE_ROWS,
    ) -> list[DatasetContext]:
        """Resolve metadata + a small sample for each dataset.

        Datasets that can't be resolved are skipped (logged), matching the
        prior best-effort behaviour — a partial context is better than failing
        the whole artifact.
        """
        contexts: list[DatasetContext] = []
        for ds_id in dataset_ids:
            meta = await self.get_dataset_metadata(ds_id, auth_headers)
            if meta is None:
                continue

            tabular = (meta.get("dimensions") or {}).get("tabular") or {}
            columns = [
                c.get("name", str(c)) if isinstance(c, dict) else str(c)
                for c in (tabular.get("columns") or [])
            ]
            row_count = meta.get("size")
            sample = await self.get_dataset_sample(
                ds_id, auth_headers, limit=sample_rows
            )
            contexts.append(
                DatasetContext(
                    dataset_id=ds_id,
                    title=meta.get("title", ds_id),
                    description=meta.get("description"),
                    columns=columns,
                    row_count=row_count if isinstance(row_count, int) else None,
                    sample_rows=sample,
                )
            )
        return contexts
