"""SDK data namespace — fetch data from external sources.

The external data sources (ESRI/OGC/STAC feature tools) are exposed as live,
introspectable objects under ``data.sources``: ``dir(data.sources)`` lists them,
``help(data.sources.usgs_seismic_data)`` documents one, and
``data.sources.usgs_seismic_data(where="mag >= 4")`` fetches it. The agent discovers
sources by reading the real set of names — no keyword search, no opaque
qualified-name string to carry between turns.

``data.query(name, ...)`` is kept as a thin back-compat entry point that resolves
``name`` against the same live source set.
"""

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.sources import (
    _WORLD_WKT,  # noqa: F401 — re-exported: the whole-world default's canonical home
    SourcesNamespace,
    _build_fetch_arguments,
)


class DataNamespace(SandboxNamespace):
    """SDK data namespace — reach external data sources.

    Prefer ``data.sources`` (introspectable, discoverable). ``data.query`` is a
    back-compat shim that resolves a source by name against the same set.
    """

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker
        # The introspectable source surface. Instantiated eagerly (cheap — the
        # actual catalogue enumeration is lazy inside it), so ``data.sources``
        # is always present for dir()/help().
        self.sources = SourcesNamespace(invoker)

    def query(
        self,
        server: str,
        title: str = "data",
        *,
        layer: int | None = None,
        location: str | None = None,
        where: str | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """Fetch data from an external source into the workspace.

        Prefer ``data.sources.<name>(...)`` — discover names with
        ``dir(data.sources)``. This method is the back-compat path: ``server``
        may be a source name/slug (resolved against ``data.sources``) or a fully
        qualified MCP tool name. Returns a WorkspaceObject handle you can chain.

        The common case just works with no extra args — ``data.query(name)``
        fetches the whole source (its default layer, global extent). Narrow it only when
        you want to: pass ``layer=`` to pick a non-default layer, ``location=``
        (a WKT polygon) to bound the region, or ``where=`` to filter server-side
        (e.g. ``where="mag >= 5"``). Prefer fetching then filtering with
        ``.sql(...)``; use ``where=`` only to avoid pulling a huge source.

        Args:
            server: Source name/slug (e.g. "usgs_seismic_data") or a qualified
                tool name. Discover names via ``dir(data.sources)``.
            title: Name for the output dataset.
            layer: Layer id for multi-layer feature sources (default: the
                source's own).
            location: WKT polygon to bound the query (default: whole world).
            where: SQL-style row filter applied server-side.
            **params: Source-specific parameters. For a discovered source, a
                keyword it does not declare raises ValueError; a raw qualified
                tool name receives them unchecked.

        Returns:
            A WorkspaceObject handle for the fetched dataset.
        """
        # If ``server`` resolves to a discovered source, delegate to its handle
        # so the two paths share one implementation. This also means a bare
        # source name/slug or a word from the source's own description
        # ("earthquakes") works here, not just a fully qualified tool name — the
        # same forgiving resolution ``data.sources`` offers. Fall through to a
        # raw invoke only for an unresolved string (already a qualified tool
        # name the agent supplied directly).
        slug = self.sources._resolve(server)
        if slug is not None:
            handle = getattr(self.sources, slug)
            return handle(
                title=None if title == "data" else title,
                layer=layer,
                location=location,
                where=where,
                **params,
            )

        arguments = _build_fetch_arguments(
            result_name=title,
            layer=layer,
            location=location,
            where=where,
            params=params,
        )
        return self._invoker.invoke(server, arguments)
