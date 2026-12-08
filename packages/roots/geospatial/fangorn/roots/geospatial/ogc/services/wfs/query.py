"""WFS query service.

This module provides the WFSQueryService for executing WFS GetFeature
requests, following the ESRI QueryService pattern.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, Literal

from fangorn.heartwood.logging import logger
from fangorn.roots.core.geometry import clamp_to_mercator_latitude, is_web_mercator
from fangorn.roots.core.paging import (
    SLOW_START_PAGE_SIZE,
    PagingStats,
    count_vertices,
    fetch_page_capped,
    next_page_size,
)
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.filters import CQLFilterBuilder, XMLFilterBuilder
from fangorn.roots.geospatial.ogc.models.config import OGCMCPServerConfig
from fangorn.roots.geospatial.ogc.models.exceptions import (
    FilterError,
    PagingNotSupportedError,
)
from fangorn.roots.geospatial.ogc.models.types import SpatialFilterFunction, WFSVersion

if TYPE_CHECKING:
    from fangorn.roots.geospatial.ogc.models.discovery import LayerInfo, ServiceMetadata

PaginationStrategy = Literal["none", "start_index", "link_preferred"]

# A preview, so a long filter expression does not bloat a log line.
_LOGGED_FILTER_PREVIEW_CHARS = 120
_CONFIG_FIELDS = OGCMCPServerConfig.model_fields
# Sort candidates probed per layer before a cursor is marked best-effort.
_MAX_SORT_PROBES = 3
# Leading sorted values a probe reads to judge whether a property is unique.
_SORT_PROBE_FEATURES = 50
# XSD types a server can order by cheaply and unambiguously.
_INTEGER_TYPES = frozenset({"int", "integer", "long", "short", "decimal"})


class WFSQueryService:
    """Executes WFS queries following ESRI QueryService pattern.

    Provides a high-level interface for querying WFS services with
    support for spatial filtering, attribute filtering, and pagination.

    Args:
        wfs_client: WFS client instance (v1.x or v2.0).
        default_max_features: Default maximum features per query.
        default_page_size: Default page size for pagination.

    Example:
        async with OGCHTTPClient() as http:
            client = await WFSClientFactory.create(url, http)
            query_service = WFSQueryService(client)
            async for page in query_service.retrieve_pages(
                typename="ns:layer",
                location="POLYGON((-122 37, -122 38, -121 38, -121 37, -122 37))",
                max_features=100,
            ):
                ...
    """

    def __init__(
        self,
        wfs_client: WFS200Client | WFS110Client | WFS100Client,
        default_max_features: int = OGCMCPServerConfig.model_fields[
            "max_output"
        ].default,
        default_page_size: int = 100,
        spatial_predicate: SpatialFilterFunction = SpatialFilterFunction.BBOX,
        page_vertex_target: int | None = _CONFIG_FIELDS["page_vertex_target"].default,
        max_page_bytes: int | None = _CONFIG_FIELDS["max_page_bytes"].default,
    ):
        """Initialize the query service.

        Args:
            wfs_client: WFS client instance.
            default_max_features: Default maximum features per query.
            default_page_size: Default page size for pagination.
            spatial_predicate: Predicate for a location filter. BBOX is
                index-answered and so stays fast on a large layer, but matches
                the geometry's extent and returns a superset of it; INTERSECTS
                is exact and walks every geometry. See
                ``ROOTS_OGC_WFS_SPATIAL_PREDICATE``.
            page_vertex_target: Target geometry vertices per page; the next
                page's size follows the density just read. None keeps a fixed
                ``page_size``. See ``ROOTS_OGC_PAGE_VERTEX_TARGET``.
            max_page_bytes: Hard cap on one page's response body, enforced
                while streaming; an oversized page is re-requested with half
                the features. None disables it. See ``ROOTS_OGC_MAX_PAGE_BYTES``.
        """
        self._client = wfs_client
        self._default_max_features = default_max_features
        self._default_page_size = default_page_size
        self._spatial_predicate = spatial_predicate
        self._page_vertex_target = page_vertex_target
        self._max_page_bytes = max_page_bytes
        self._sort_property: dict[str, str | None] = {}
        self._sort_locks: dict[str, asyncio.Lock] = {}

        self._cql_builder = CQLFilterBuilder()
        self._xml_builder = XMLFilterBuilder(wfs_version=wfs_client.version)
        # Built only for an endpoint measured to need it — see _axis_aware_builder.
        self._xml_builder_lat_first: XMLFilterBuilder | None = None

    @property
    def version(self) -> WFSVersion:
        """Return the WFS version of the underlying client."""
        return self._client.version

    @property
    def url(self) -> str:
        """Return the WFS service URL."""
        return self._client.url

    async def retrieve_pages(
        self,
        typename: str,
        location: str | None = None,
        filter_expression: str | None = None,
        max_features: int | None = None,
        page_size: int | None = None,
        geometry_property: str = "geometry",
        output_format: str | None = None,
        stats: PagingStats | None = None,
        start_offset: int = 0,
        sort_by: str | None = None,
        anchor_id: str | None = None,
    ) -> AsyncIterator[list[dict]]:
        """Yield pages of raw GeoJSON feature dicts for Iceberg writes.

        Bypasses Pydantic Feature validation entirely.  Each page goes
        straight from HTTP JSON to a ``list[dict]`` that the caller
        converts to Arrow via ``_features_to_arrow()``.

        Pagination metadata (numberMatched, links) is parsed from the
        raw JSON dict — only the per-feature validation is skipped.

        Offset paging only lands on the next unseen feature if nothing ahead of
        the offset was added or removed since the previous page, and a live
        feed breaks that: NOAA hazards deletes and appends rows every two or
        three minutes, whatever the sort. So every page after the first (and
        the first, given ``anchor_id``) is requested one feature early, and
        must start with the feature the previous page ended on. If it does not, paging
        stops with ``stats.source_changed`` set rather than skip or repeat
        features. This needs feature ids; a page of features without one is
        followed unchecked. Next links cannot be requested early, so they are
        followed only when there is no id to check.

        Args:
            typename: Layer typename to query.
            location: Optional WKT geometry for spatial filtering.
            filter_expression: Optional CQL filter expression.
            max_features: Maximum total features to return.
            page_size: Number of features per page.
            geometry_property: Name of the geometry property.
            output_format: Desired output format.
            stats: Filled in as pages are read (pages, features, vertices,
                re-requests); inspect it once the iterator is exhausted.
            start_offset: Features to skip — where a continuation resumes.
            sort_by: Property the pages are ordered by, so a continuation at
                ``start_offset`` neither skips nor repeats features.
            anchor_id: Id of the feature just before ``start_offset`` — the
                last one a previous call read (``stats.last_id``).

        Yields:
            list[dict] — raw GeoJSON feature dicts per page.
        """
        max_features = max_features or self._default_max_features
        page_size = page_size or self._default_page_size

        await self._client.get_capabilities()
        metadata = self._client.get_service_metadata()
        strategy = self._get_pagination_strategy(metadata)

        # WFS 1.0.0 or server without paging: single request
        if strategy == "none":
            if start_offset:
                raise PagingNotSupportedError(
                    f"WFS service at {self.url} cannot resume a query at an "
                    "offset; re-run it with a narrower location or filter"
                )
            if self.version == WFSVersion.VERSION_1_0_0:
                logger.info(
                    "WFS 1.0.0 does not support pagination, yielding single page",
                    typename=typename,
                )
            else:
                raise PagingNotSupportedError(
                    f"WFS service at {self.url} does not support paging"
                )

            json_data = await self._retrieve_json(
                typename=typename,
                location=location,
                filter_expression=filter_expression,
                max_features=max_features,
                start_index=None,
                geometry_property=geometry_property,
            )
            features = json_data.get("features", [])[:max_features]
            if stats is not None:
                stats.pages = 1 if features else 0
                stats.features = len(features)
            if features:
                yield features
            return

        stats = stats if stats is not None else PagingStats()
        request_size = min(page_size, max_features)
        if self._page_vertex_target is not None:
            request_size = min(request_size, SLOW_START_PAGE_SIZE)

        query = {
            "typename": typename,
            "location": location,
            "filter_expression": filter_expression,
            "geometry_property": geometry_property,
            "sort_by": sort_by,
        }
        anchor = anchor_id if start_offset else None
        json_data: dict | None
        json_data, request_size = await self._fetch_page_capped(
            query,
            start_index=start_offset,
            size=request_size,
            stats=stats,
            anchor=anchor,
        )
        while json_data is not None:
            page_features, number_matched, has_next, next_page_url = (
                self._extract_page_meta(json_data)
            )
            if not page_features:
                break
            page_features = page_features[: max_features - stats.features]
            page_vertices = count_vertices(page_features)
            stats.pages += 1
            stats.features += len(page_features)
            stats.vertices += page_vertices
            anchor = stats.last_id = _feature_id(page_features[-1])
            yield page_features

            if not self._should_continue_raw(
                num_features=len(page_features),
                number_matched=number_matched,
                has_next=has_next,
                # Both counted from the query's first feature, which is what
                # ``numberMatched`` counts.
                collected=start_offset + stats.features,
                max_features=start_offset + max_features,
                page_size=request_size,
                strategy=strategy,
            ):
                break

            sized = next_page_size(
                page_size,
                len(page_features),
                page_vertices,
                self._page_vertex_target,
            )
            if anchor is not None and sized > 1:
                # The page is requested one feature early, so leave room for it.
                sized -= 1
            next_size = min(sized, max_features - stats.features)
            json_data = None
            # A server ``next`` link carries the count of the request that
            # produced it, so it is only reusable while the page size holds.
            if (
                strategy == "link_preferred"
                and has_next
                and next_size == request_size
                and anchor is None
            ):
                json_data = await self._fetch_next_page_json(
                    next_page_url, max_bytes=self._max_page_bytes
                )
                if json_data is None:
                    logger.debug(
                        "Link-based pagination failed, falling back to startIndex"
                    )
            request_size = next_size
            if json_data is None:
                json_data, request_size = await self._fetch_page_capped(
                    query,
                    start_index=start_offset + stats.features,
                    size=request_size,
                    stats=stats,
                    anchor=anchor,
                )

        logger.info(
            "WFS paginated query complete (incremental)",
            typename=typename,
            total_features=stats.features,
            pages_fetched=stats.pages,
            vertices=stats.vertices,
            page_refetches=stats.page_refetches,
            source_changed=stats.source_changed,
            strategy=strategy,
        )

    async def _fetch_page_capped(
        self,
        query: dict[str, Any],
        *,
        start_index: int,
        size: int,
        stats: PagingStats,
        anchor: str | None = None,
    ) -> tuple[dict | None, int]:
        """Fetch one page under ``max_page_bytes``, halving its size until it fits.

        See ``fangorn.roots.core.paging.fetch_page_capped``. With ``anchor``, the page
        is requested one feature early, in the same request, so the check and
        the page see one state of the source; the anchor is dropped from it.

        Args:
            query: ``_retrieve_json`` keyword arguments other than paging.
            start_index: Offset of the page's first feature.
            size: Requested feature count.
            stats: Paging stats; ``page_refetches`` counts each retry, and
                ``source_changed`` is set when the anchor is not found.
            anchor: Id the feature at ``start_index - 1`` must have.

        Returns:
            The page JSON (None if the anchor was not where it was expected)
            and the feature count it was fetched with.

        Raises:
            ResponseTooLargeError: If one feature exceeds the relaxed cap.
        """
        early = 1 if anchor is not None and start_index > 0 else 0

        async def fetch(count: int, max_bytes: int | None) -> dict:
            return await self._retrieve_json(
                **query,
                max_features=count + early,
                start_index=start_index - early,
                max_bytes=max_bytes,
            )

        json_data, size = await fetch_page_capped(
            fetch,
            size=size,
            max_bytes=self._max_page_bytes,
            stats=stats,
            source=query["typename"],
        )
        if not early:
            return json_data, size
        features = json_data.get("features") or []
        found = _feature_id(features[0]) if features else None
        if found != anchor:
            stats.source_changed = True
            logger.warning(
                "WFS source changed ahead of the offset; paging stopped",
                typename=query["typename"],
                start_index=start_index,
                expected_id=anchor,
                found_id=found,
            )
            return None, size
        return {**json_data, "features": features[1:]}, size

    def _should_continue_raw(
        self,
        num_features: int,
        number_matched: int | None,
        has_next: bool,
        collected: int,
        max_features: int,
        page_size: int,
        strategy: PaginationStrategy,
    ) -> bool:
        """Pagination continuation check for raw JSON pages."""
        if collected >= max_features:
            return False
        if strategy == "none":
            return False
        if strategy == "start_index":
            if number_matched is not None:
                return collected < number_matched
            return num_features == page_size
        # link_preferred
        if has_next:
            return True
        if number_matched is not None:
            return collected < number_matched
        return num_features == page_size

    def _build_wfs_params(
        self,
        typename: str,
        max_features: int | None,
        start_index: int | None,
        attribute_filter: str | None,
    ) -> dict[str, Any]:
        """Build version-specific WFS GetFeature params.

        Reads the layer parameter's name off the client, which the POSTed
        GetFeature document reads back from the same property — spelling it
        again here would let the two disagree and post a query naming no layer.

        ``start_index`` is sent whenever it is given, 0 included: GeoServer
        orders a request by primary key only when it carries ``startIndex``,
        and returns table (heap) order otherwise, so a first page without it
        is in a different order from every later page. None omits it, for a
        request that is not one of a sequence of pages.
        """
        version = self.version
        effective_format = self._client.output_format

        params: dict[str, Any] = {
            "service": "WFS",
            "version": version.value,
            "request": "GetFeature",
            "outputFormat": effective_format,
            "srsname": self._client.default_srs,
        }

        params[self._client.typename_param] = typename
        if max_features is not None:
            params[self._client.count_param] = str(max_features)

        # startIndex support
        if start_index is not None and version != WFSVersion.VERSION_1_0_0:
            params["startIndex"] = str(start_index)

        # Unconditional: _add_xml_filter moves this into the XML filter where the
        # endpoint ignores CQL. Dropping it would silently return unfiltered rows.
        if attribute_filter:
            params["cql_filter"] = attribute_filter

        return params

    async def _retrieve_json(
        self,
        typename: str,
        location: str | None = None,
        filter_expression: str | None = None,
        max_features: int | None = None,
        start_index: int | None = None,
        geometry_property: str = "geometry",
        max_bytes: int | None = None,
        sort_by: str | None = None,
    ) -> dict:
        """Execute WFS query returning raw JSON — no Pydantic validation.

        Returns the raw ``response.json()`` dict.  The caller extracts
        ``features`` (list of GeoJSON dicts) and pagination metadata
        (``numberMatched``, ``links``) directly.

        Spatial filtering uses CQL only where ``applies_cql`` measures that the
        endpoint honours it; otherwise the standard ``fes:Filter`` XML encoding
        (BBOX by default), POSTed as a GetFeature document.
        """
        params = await self._query_params(
            typename=typename,
            location=location,
            filter_expression=filter_expression,
            max_features=max_features,
            start_index=start_index,
            geometry_property=geometry_property,
            sort_by=sort_by,
        )
        return await self._client.fetch_json(params, max_bytes=max_bytes)

    async def _query_params(
        self,
        *,
        typename: str,
        location: str | None,
        filter_expression: str | None,
        max_features: int | None,
        start_index: int | None,
        geometry_property: str,
        sort_by: str | None = None,
    ) -> dict[str, Any]:
        """Build GetFeature params with the query's filters applied.

        Shared by the page fetch and the count, so a count measures exactly the
        query the pages will read.
        """
        params = self._build_wfs_params(
            typename=typename,
            max_features=max_features,
            start_index=start_index,
            attribute_filter=filter_expression,
        )
        if sort_by:
            params["sortBy"] = sort_by

        if location:
            await self._add_spatial_filter(
                params, location, geometry_property, typename
            )
        elif params.get("cql_filter") and not await self._client.applies_cql(typename):
            await self._add_xml_filter(params, None, geometry_property, typename)
        return params

    async def count_matches(
        self,
        typename: str,
        location: str | None = None,
        filter_expression: str | None = None,
        geometry_property: str = "geometry",
    ) -> int | None:
        """Count the features a query matches, fetching at most one of them.

        Lets a tool report how much of the answer a partial result holds, and
        warn up front when a query matches more than one dataset may hold. Best-effort: a server
        that cannot count, or a count that fails, yields None and the query
        runs uncounted.

        Args:
            typename: Layer typename to query.
            location: Optional WKT geometry for spatial filtering.
            filter_expression: Optional CQL filter expression.
            geometry_property: Name of the geometry property.

        Returns:
            The matched count, or None if it could not be measured.
        """
        params = await self._query_params(
            typename=typename,
            location=location,
            filter_expression=filter_expression,
            max_features=None,
            start_index=None,
            geometry_property=geometry_property,
        )
        try:
            return await self._client.count_features(
                params, max_bytes=self._max_page_bytes
            )
        except Exception as e:
            logger.warning(
                "WFS hits count failed; running the query uncounted",
                typename=typename,
                error=str(e),
            )
            return None

    async def resolve_sort_property(
        self, typename: str, properties: dict[str, str]
    ) -> str | None:
        """Find a property that gives ``typename`` a stable page order, once.

        A continuation resumes at an offset, which only lands on the next unseen
        feature if every page is read in the same order. A sort the server
        accepts is not enough: sorting by a property that repeats or is null
        leaves ties in an arbitrary order — worse than the server's own paging
        order, which GeoServer keys on the primary key (NOAA hazards: ``warnid``
        is always null, ``cap_id`` repeats across zones). So only id-named
        properties from the layer schema are candidates (integers first), each
        is probed by reading ``_SORT_PROBE_FEATURES`` values from both ends of
        its sort, and one is accepted only if both reads are present and
        distinct. Reading the descending end catches nulls that a
        PostgreSQL-backed server sorts last and repeats near the top. This is
        evidence, not proof: a repeat in the middle of a large layer is not
        seen.

        Resolved on first use rather than at discovery, so a server with many
        layers pays only for the layers queried. Concurrent first queries share
        one probe; an answer is cached only when every probe answered, so a
        transient failure is retried on the next query instead of pinning the
        layer to the server's order for the process lifetime. The lock is per
        layer, so a slow probe on one layer never delays another's.

        Args:
            typename: Layer typename.
            properties: The layer's property name → XSD type map.

        Returns:
            A stable sort property, or None to use the server's own order.
        """
        if typename in self._sort_property:
            return self._sort_property[typename]
        async with self._sort_locks.setdefault(typename, asyncio.Lock()):
            if typename in self._sort_property:
                return self._sort_property[typename]
            chosen, definite = None, True
            for candidate in _sort_candidates(properties)[:_MAX_SORT_PROBES]:
                values = await self._client.sorted_values(
                    typename,
                    candidate,
                    _SORT_PROBE_FEATURES,
                    max_bytes=self._max_page_bytes,
                )
                if values is None:
                    definite = False
                    continue
                if not _is_unique(values):
                    continue
                tail = await self._client.sorted_values(
                    typename,
                    candidate,
                    _SORT_PROBE_FEATURES,
                    max_bytes=self._max_page_bytes,
                    descending=True,
                )
                if tail is None:
                    definite = False
                elif _is_unique(tail):
                    chosen, definite = candidate, True
                    break
            if definite:
                self._sort_property[typename] = chosen
            logger.info(
                "Resolved WFS sort property",
                typename=typename,
                sort_by=chosen,
                ordering="stable" if chosen else "best_effort",
                cached=definite,
            )
            return chosen

    async def supports_offset(self) -> bool:
        """Whether this server can resume a query at an offset.

        A WFS 1.0.0 endpoint, or one without paging, answers in one request, so
        a capped result there cannot be continued and must not carry a cursor.

        Returns:
            True if pages can be requested from a ``startIndex``.
        """
        await self._client.get_capabilities()
        metadata = self._client.get_service_metadata()
        return self._get_pagination_strategy(metadata) != "none"

    async def _add_spatial_filter(
        self,
        params: dict[str, Any],
        location: str,
        geometry_property: str,
        typename: str,
    ) -> None:
        """Apply a spatial filter — CQL where it works, else the XML filter.

        An endpoint that accepts ``cql_filter`` but silently discards it returns
        the WHOLE layer while the caller believes it was filtered, so CQL is used
        only where ``applies_cql`` measured that it works. Otherwise the standard
        ``fes:Filter`` encoding is used, which every server advertises in
        Filter_Capabilities.

        The ``bbox`` KVP parameter is not used: some servers reject ``bbox`` and
        ``cql_filter`` together, and an attribute filter still has to go
        somewhere.

        ``spatial_predicate`` governs the XML path only. CQL always uses the
        exact predicate: CQL's own ``BBOX`` takes loose corner arguments rather
        than a geometry, so it is a different encoding.

        This is the single funnel both encoders pass through, so the geometry is
        made projectable here and the encoders stay pure.
        """
        location = await self._projectable_location(location, typename)
        if await self._client.applies_cql(typename):
            spatial_cql = self._cql_builder.build_spatial_filter(
                geometry_wkt=location,
                geometry_property=geometry_property,
            )
            params["cql_filter"] = self._cql_builder.combine_filters(
                spatial_filter=spatial_cql,
                attribute_filter=params.get("cql_filter"),
            )
            return

        await self._add_xml_filter(params, location, geometry_property, typename)

    async def _projectable_location(self, location: str, typename: str) -> str:
        """The filter geometry, clamped to Mercator only where that is needed.

        A layer stored in Web Mercator cannot project a filter reaching +-90
        degrees and rejects the query, which is why the clamp exists. A layer
        stored in a geographic CRS answers up to the pole, and clamping its
        filter would silently drop features above 85 degrees — the same shape of
        wrong answer, in the other direction. So the layer's own CRS decides.

        An unknown CRS clamps: the alternative trades a visible rejection on a
        projected layer for silent loss, and the layers reaching the pole are the
        geographic ones, which do publish a CRS.
        """
        crs = await self._layer_crs(typename)
        if crs is not None and not is_web_mercator(crs):
            return location
        return clamp_to_mercator_latitude(location)

    async def _add_xml_filter(
        self,
        params: dict[str, Any],
        location: str | None,
        geometry_property: str,
        typename: str,
    ) -> None:
        """Encode the filter as ``fes:Filter`` XML, replacing any CQL param.

        A CQL attribute filter cannot ride alongside an XML filter, so when the
        server ignores CQL the attribute predicate must be translated too rather
        than dropped — silently discarding ``where=`` would trade one invisible
        wrong answer for another.

        Raises:
            FilterError: If the attribute predicate has no XML equivalent. There
                is nowhere left to put it on this endpoint, so the only options
                are to return a superset the caller cannot see is unfiltered, or
                to say so. The caller can act on an error — rewrite the
                predicate, or filter the rows in SQL — and cannot act on a
                server-side log line.
        """
        attribute_cql = params.pop("cql_filter", None)
        attribute_xml = (
            self._xml_builder.build_attribute_filter(attribute_cql)
            if attribute_cql
            else None
        )
        if attribute_cql and attribute_xml is None:
            preview = str(attribute_cql)[:_LOGGED_FILTER_PREVIEW_CHARS]
            raise FilterError(
                f"The filter expression {preview!r} cannot be expressed as a WFS "
                f"XML filter, and {self._client.url} accepts CQL_FILTER without "
                "applying it, so there is no way to apply this filter "
                "server-side. Rewrite it as AND-joined comparisons (e.g. "
                "\"mag >= 4 AND state = 'CA'\"), or fetch the rows unfiltered "
                "and filter them in SQL."
            )

        builder = self._xml_builder
        spatial_xml = None
        if location:
            builder = await self._axis_aware_builder(typename, geometry_property)
            spatial_xml = builder.build_spatial_filter(
                geometry_wkt=location,
                geometry_property=geometry_property,
                function=self._spatial_predicate,
            )

        combined = builder.combine_filters(
            spatial_filter=spatial_xml,
            attribute_filter=attribute_xml,
        )
        if combined:
            params["filter"] = builder.wrap_in_filter(combined)

    async def _axis_aware_builder(
        self, typename: str, geometry_property: str
    ) -> XMLFilterBuilder:
        """The XML builder, flipped to lat/lon if this endpoint needs that.

        Axis order is a per-endpoint fact that has to be measured — see
        ``WFSClient.uses_lat_first_filters``. The result is cached on the client,
        so this costs at most two hits requests per service.

        The measured order governs only exact predicates (INTERSECTS/WITHIN/…),
        which encode a geometry whose coordinate order matters: the default BBOX
        envelope states its own order via a urn CRS and is byte-identical
        whichever way this resolves. WFS 1.0.0 has no urn form, but it is also
        the version the probe cannot measure, so its ``gml:Box`` corners are the
        spec-compliant lon/lat.
        """
        bbox = await self._layer_bbox(typename)
        lat_first = await self._client.uses_lat_first_filters(
            typename, geometry_property, bbox
        )
        if not lat_first:
            return self._xml_builder
        if self._xml_builder_lat_first is None:
            self._xml_builder_lat_first = XMLFilterBuilder(
                wfs_version=self._client.version, lat_first=True
            )
        return self._xml_builder_lat_first

    async def _layer_bbox(self, typename: str) -> list[float] | None:
        """The layer's advertised WGS84 extent, used to probe axis order."""
        layer = await self._layer_info(typename)
        return layer.bbox_wgs84 if layer and layer.bbox_wgs84 else None

    async def _layer_crs(self, typename: str) -> str | None:
        """The layer's advertised native CRS, which decides the Mercator clamp."""
        layer = await self._layer_info(typename)
        return layer.crs if layer else None

    async def _layer_info(self, typename: str) -> "LayerInfo | None":
        """The discovered layer, or None if it cannot be read.

        Both callers degrade to a documented default rather than failing the
        query, so a capabilities hiccup costs accuracy, not the answer.
        """
        try:
            layers = await self._client.get_layers()
        except Exception as exc:  # noqa: BLE001 — this is best-effort metadata
            logger.warning(
                "Failed to fetch WFS layer metadata; falling back to the "
                "lon/lat filter axis and clamping the filter geometry",
                url=self._client.url,
                error=str(exc),
            )
            return None
        return next((layer for layer in layers if layer.typename == typename), None)

    async def _fetch_next_page_json(
        self, url: str | None, max_bytes: int | None = None
    ) -> dict | None:
        """Fetch next page via link returning raw JSON dict, or None on failure.

        An oversized link page also returns None: the caller falls back to
        startIndex paging, which re-requests it smaller.
        """
        if not url:
            return None
        try:
            logger.debug("Fetching next page via link", url=url[:100])
            return await self._client.fetch_url_json(url, max_bytes=max_bytes)
        except Exception as e:
            logger.warning(
                "Failed to fetch next page via link",
                url=url[:100],
                error=str(e),
            )
            return None

    @staticmethod
    def _extract_page_meta(
        json_data: dict,
    ) -> tuple[list[dict], int | None, bool, str | None]:
        """Extract pagination metadata from raw WFS JSON.

        Returns:
            (features, number_matched, has_next, next_page_url)
        """
        features = json_data.get("features", [])
        number_matched = json_data.get("numberMatched") or json_data.get(
            "number_matched"
        )
        links = json_data.get("links", [])
        next_url = next(
            (link.get("href") for link in links if link.get("rel") == "next"),
            None,
        )
        return features, number_matched, next_url is not None, next_url

    def _get_pagination_strategy(
        self,
        metadata: "ServiceMetadata | None",
    ) -> PaginationStrategy:
        """Determine pagination strategy based on WFS version and capabilities.

        Args:
            metadata: Service metadata with paging capabilities.

        Returns:
            Pagination strategy: "none", "start_index", or "link_preferred".
        """
        version = self.version

        if version == WFSVersion.VERSION_1_0_0:
            # WFS 1.0.0 has no pagination support
            return "none"

        if version == WFSVersion.VERSION_1_1_0:
            # WFS 1.1.0 only supports startIndex on some servers
            if metadata and metadata.supports_paging_with_start_index:
                return "start_index"
            return "none"

        # WFS 2.0.0 - prefer links, fall back to startIndex
        if metadata and metadata.supports_paging:
            return "link_preferred"
        return "none"


def _sort_candidates(properties: dict[str, str]) -> list[str]:
    """Order a layer's properties by how likely they are to sort uniquely.

    Only properties whose name ends in ``id`` are candidates: an arbitrary
    integer (a count, a code) is rarely unique. Integer-typed ids come first;
    schema order breaks ties.

    Args:
        properties: Property name → XSD type, e.g. ``{"objectid": "xsd:int"}``.

    Returns:
        Candidate property names, best first.
    """

    def rank(name: str) -> int:
        xsd_type = properties[name].rsplit(":", 1)[-1].lower()
        is_int = xsd_type in _INTEGER_TYPES
        is_id = name.lower().endswith("id")
        if is_int and is_id:
            return 0
        if is_id:
            return 1
        return 2

    ranked = sorted(properties, key=rank)
    return [name for name in ranked if rank(name) < 2]


def _feature_id(feature: dict) -> str | None:
    """A GeoJSON feature's ``id`` as a string, or None if it has none.

    Args:
        feature: A raw GeoJSON feature dict.

    Returns:
        The id, stringified (some servers send integers).
    """
    feature_id = feature.get("id")
    return None if feature_id is None else str(feature_id)


def _is_unique(values: list) -> bool:
    """Whether probed sort values are all present and distinct.

    Args:
        values: A property's leading values, in sorted order.

    Returns:
        True if none is null and none repeats (unhashable values never count).
    """
    try:
        return None not in values and len(set(values)) == len(values)
    except TypeError:
        return False
