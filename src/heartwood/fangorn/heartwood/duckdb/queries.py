"""Query utilities for DuckDB operations.

This module provides utilities for building queries against parquet and
Iceberg datasets, including CTE generation for table-like access.
"""

import re
from typing import Protocol

from fangorn.heartwood.duckdb.pool import AsyncDuckDBPool, ReturnTypes
from fangorn.heartwood.duckdb.sql import sql_quote
from fangorn.heartwood.enums import TableFormat

# Standard aliases that always point to the first dataset
STANDARD_ALIASES = ["data", "source", "input", "result"]

CTE_WITH_RE = re.compile(r"^\s*WITH\s+", re.IGNORECASE)

# Pattern to convert PascalCase/camelCase to snake_case
_SNAKE_RE1 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SNAKE_RE2 = re.compile(r"([a-z0-9])([A-Z])")


_HIVE_GLOB_RE = re.compile(r"/\w+=\*")
_HIVE_KEY_RE = re.compile(r"/(\w+)=\*")

# WHERE clause partition extraction: matches `key = value` or `key = 'value'`
_WHERE_EQ_RE = re.compile(r"\b(\w+)\s*=\s*(?:'([^']*)'|(\d+)\b)")

# Temporal partition keys that use zero-padded values in S3 paths
_ZERO_PAD_KEYS = frozenset({"month", "day", "hour"})

# A WHERE literal is spliced into the S3 path only when it is one plain path
# segment; "/", "*" or ".." would let caller SQL move the read elsewhere.
_PARTITION_VALUE_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _narrow_hive_glob(location: str, sql: str) -> str:
    """Replace wildcard partition segments with concrete values from the query.

    Given a hive-partitioned glob like:
        s3://bucket/ais/year=*/month=*/day=*/hour=*/*.parquet
    and a SQL query containing:
        WHERE year=2026 AND month=3 AND day=26 AND hour=12

    Returns a scoped path:
        s3://bucket/ais/year=2026/month=03/day=26/hour=12/*.parquet

    This avoids DuckDB needing to enumerate all files to discover partition
    values — it only lists the one matching directory.

    Partition keys not found in the WHERE clause are left as wildcards, as
    are keys whose value is not a single plain path segment.
    Zero-pads month/day/hour values to match the S3 path format when the
    source value is an unpadded integer.

    Args:
        location: S3 URI with hive-partitioned glob segments.
        sql: SQL query string that may contain WHERE predicates.

    Returns:
        Location with wildcards replaced where possible.
    """
    partition_keys = _HIVE_KEY_RE.findall(location)
    if not partition_keys:
        return location

    predicates: dict[str, str] = {}
    for match in _WHERE_EQ_RE.finditer(sql):
        key = match.group(1).lower()
        value = match.group(2) if match.group(2) is not None else match.group(3)
        predicates[key] = value

    if not predicates:
        return location

    narrowed = location
    for key in partition_keys:
        if key.lower() in predicates:
            raw_value = predicates[key.lower()]
            if not _PARTITION_VALUE_RE.match(raw_value):
                continue
            if key.lower() in _ZERO_PAD_KEYS and raw_value.isdigit():
                raw_value = raw_value.zfill(2)
            narrowed = narrowed.replace(f"/{key}=*", f"/{key}={raw_value}")

    return narrowed


def get_hive_partition_keys(location: str) -> list[str]:
    """Extract hive partition key names from a glob location.

    Args:
        location: S3 URI with possible ``key=*`` segments.

    Returns:
        List of partition key names, e.g. ``["year", "month", "day", "hour"]``.
    """
    return _HIVE_KEY_RE.findall(location)


def _build_read_parquet_expr(location: str, sql: str = "") -> str:
    """Build a DuckDB read_parquet() expression with optional glob narrowing.

    For hive-partitioned globs, narrows the glob from WHERE predicates in
    the SQL query. If the glob is fully scoped (no remaining wildcards in
    partition segments), uses a bare read_parquet — DuckDB lists only the
    target directory. If wildcards remain, enables hive_partitioning for
    DuckDB to handle pruning.

    For recursive globs (``**``), always enables ``hive_partitioning=true``
    so DuckDB can perform runtime partition pruning on directories that
    happen to be hive-structured, even without explicit ``key=*`` segments
    in the glob.

    Args:
        location: S3 URI or file path, may contain glob patterns.
        sql: SQL query that may contain WHERE predicates for partition keys.

    Returns:
        SQL expression like ``read_parquet('s3://...', ...)``.
    """
    is_hive_glob = "*" in location and bool(_HIVE_GLOB_RE.search(location))
    if not is_hive_glob:
        safe = sql_quote(location)
        if "**" in location:
            # Recursive glob without explicit hive key segments — enable
            # hive_partitioning so DuckDB can still prune at runtime.
            return f"read_parquet('{safe}', hive_partitioning=true, union_by_name=true)"
        if "*" in location:
            return f"read_parquet('{safe}', union_by_name=true)"
        return f"read_parquet('{safe}')"

    narrowed = _narrow_hive_glob(location, sql)
    safe_narrowed = sql_quote(narrowed)
    still_has_hive_wildcards = bool(_HIVE_GLOB_RE.search(narrowed))

    if still_has_hive_wildcards:
        # Some partition keys unresolved — DuckDB needs hive mode to prune
        return f"read_parquet('{safe_narrowed}', hive_partitioning=true, union_by_name=true)"
    # Fully scoped — bare read on a tight directory listing
    return f"read_parquet('{safe_narrowed}', union_by_name=true)"


def _validate_location(location: str) -> None:
    """Validate that a dataset location is safe for SQL interpolation.

    Only S3 paths are allowed. Rejects local filesystem paths, path
    traversal, and malformed URIs.

    Raises:
        ValueError: If location is not a valid S3 path.
    """
    if not location:
        raise ValueError("Dataset location cannot be empty")

    if not location.startswith(("s3://", "s3a://")):
        raise ValueError(
            f"Invalid dataset location '{location}': only S3 paths are allowed "
            "(must start with s3:// or s3a://)"
        )

    if ".." in location:
        raise ValueError(
            f"Invalid dataset location '{location}': path traversal patterns "
            "(..) are not allowed"
        )

    if location.startswith(("s3:///", "s3a:///")):
        raise ValueError(
            f"Invalid dataset location '{location}': absolute paths with "
            "triple slashes are not allowed"
        )

    path_parts = location.replace("s3://", "").replace("s3a://", "").split("/")
    if len(path_parts) < 2 or not path_parts[0]:
        raise ValueError(
            f"Invalid dataset location '{location}': must include both bucket "
            "name and object key (s3://bucket/key)"
        )


# Valid SQL identifier — geometry column names are internal metadata, but we
# still refuse anything that isn't a plain identifier before interpolating it
# into a CAST expression (defense-in-depth, mirrors the location validators).
_SQL_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _geometry_column(dataset: "str | DatasetLike") -> str | None:
    """Return the geometry column a dataset declares, if any.

    Datasets that carry spatial data expose their geometry column name so the
    query engine can normalize it to a native ``GEOMETRY`` type. The name is
    read via duck-typing so any object with a ``geometry_column`` attribute
    (roots' ``DatasetInfo``, heartwood's ``DatasetMetadata``) opts in, while
    bare location strings and non-spatial datasets do not.

    Returns:
        The geometry column name if it is a valid SQL identifier, else None.
    """
    if isinstance(dataset, str):
        return None
    col = getattr(dataset, "geometry_column", None)
    if not col or not isinstance(col, str):
        return None
    if not _SQL_IDENTIFIER_RE.match(col):
        return None
    return col


def build_cte_body_expr(dataset: "str | DatasetLike", read_expr: str) -> str:
    """Build the SELECT body for a dataset's CTE.

    For datasets that declare a geometry column, the column is normalized to a
    native DuckDB ``GEOMETRY`` via ``CAST(col AS GEOMETRY)`` inside a
    ``SELECT * REPLACE`` so spatial functions (ST_Distance_Spheroid,
    ST_Intersects, …) operate on it directly — no manual ``ST_GeomFromText``
    wrapping by the caller.

    ``CAST(... AS GEOMETRY)`` is deliberately type-agnostic: it parses WKT text
    (how Iceberg stores geometry — see ``roots/common/storage/iceberg.py``) and
    is an identity no-op on columns already read as native ``GEOMETRY`` (how
    GeoParquet is read). This makes the same expression correct for both
    storage formats and safe to apply whenever a geometry column is declared.

    Args:
        dataset: Dataset object (may declare ``geometry_column``) or S3 URI.
        read_expr: The ``read_parquet(...)`` / ``iceberg_scan(...)`` expression.

    Returns:
        A SELECT expression for use as a CTE body, e.g.
        ``SELECT * REPLACE (CAST("geometry" AS GEOMETRY) AS "geometry") FROM <read_expr>``
        when a geometry column is declared, else ``SELECT * FROM <read_expr>``.
    """
    geom_col = _geometry_column(dataset)
    if geom_col is None:
        return f"SELECT * FROM {read_expr}"  # nosec B608 -- read_expr validated
    quoted = f'"{geom_col}"'
    return (
        f"SELECT * REPLACE (CAST({quoted} AS GEOMETRY) AS {quoted}) "  # nosec B608
        f"FROM {read_expr}"
    )


def _build_iceberg_scan_expr(location: str) -> str:
    """Build a DuckDB ``iceberg_scan()`` expression for an Iceberg table.

    Args:
        location: S3 URI of the Iceberg table root directory.

    Returns:
        SQL expression like ``iceberg_scan('s3://...')``.
    """
    return f"iceberg_scan('{sql_quote(location)}')"


def _is_parquet_location(location: str) -> bool:
    """Detect Parquet locations by file extension or glob pattern."""
    return location.endswith(".parquet") or "*" in location


def build_read_expr(
    source: "str | DatasetLike",
    sql: str = "",
    *,
    table_format: TableFormat | None = None,
) -> str:
    """Build the appropriate DuckDB read expression for a dataset.

    Single public entry point for all dataset reads.  Dispatches to
    ``read_parquet()`` or ``iceberg_scan()`` based on ``table_format``.

    For typed objects, ``table_format`` and ``location`` are read via
    ``getattr`` — any object carrying those attributes works.  For bare
    location strings the format is inferred from the path.

    Args:
        source: Dataset object or S3 URI string.
        sql: SQL query with optional WHERE predicates for Hive partition keys.
        table_format: Explicit override (takes precedence over the object).

    Returns:
        SQL expression like ``iceberg_scan('s3://...')`` or
        ``read_parquet('s3://...', ...)``.
    """
    if isinstance(source, str):
        location = source
        fmt = table_format or (
            TableFormat.PARQUET
            if _is_parquet_location(location)
            else TableFormat.ICEBERG
        )
    else:
        location = getattr(source, "location", "")
        fmt = table_format or getattr(source, "table_format", None)
        if fmt is None:
            fmt = (
                TableFormat.PARQUET
                if _is_parquet_location(location)
                else TableFormat.ICEBERG
            )

    _validate_location(location)

    if fmt == TableFormat.PARQUET:
        return _build_read_parquet_expr(location, sql)
    return _build_iceberg_scan_expr(location)


class DatasetLike(Protocol):
    """Minimal protocol for objects usable with CTEQueryService.

    Only ``table_name`` is required.  ``location`` and ``table_format``
    are accessed via duck-typing in ``build_read_expr()`` — both
    :class:`~fangorn.heartwood.models.WorkspaceObject` and
    :class:`~fangorn.heartwood.models.WorkspaceRef` satisfy this naturally.
    """

    @property
    def table_name(self) -> str:
        """SQL-safe table name for CTE generation."""
        ...


class CTEQueryService:
    """Service for running SQL queries against parquet files using CTEs.

    This service wraps an AsyncDuckDBPool and provides CTE-based query
    construction for datasets stored as parquet files. It allows you to
    reference parquet files by table names in your SQL.

    Standard aliases (data, source, input, result) are automatically created
    pointing to the first dataset, allowing queries like "SELECT * FROM data"
    to work without knowing the actual table name.

    Example:
        service = CTEQueryService(pool)

        # Query using standard alias
        result = await service.query(
            dataset,
            "SELECT * FROM data WHERE status = 'active'"
        )

        # Query using explicit table name
        result = await service.query(
            dataset,
            "SELECT * FROM MyTable WHERE status = 'active'"
        )

        # Query multiple datasets with joins
        result = await service.query(
            [dataset1, dataset2],
            "SELECT a.*, b.value FROM Table1 a JOIN Table2 b ON a.id = b.id"
        )
    """

    def __init__(self, pool: AsyncDuckDBPool):
        """Initialize the query service.

        Args:
            pool: AsyncDuckDBPool instance for query execution
        """
        self.pool = pool

    def _safe_table_name(self, dataset: DatasetLike, index: int) -> str:
        """Get table name, generating fallback from ID if None."""
        if dataset.table_name:
            return dataset.table_name
        if hasattr(dataset, "id") and dataset.id:
            # Sanitize ID to valid SQL identifier
            safe = "".join(c if c.isalnum() else "_" for c in dataset.id)
            if safe[:1].isdigit():
                safe = f"t_{safe}"  # unquoted identifiers can't lead with a digit
            return safe[:64] or f"dataset_{index}"
        return f"dataset_{index}"

    @staticmethod
    def _to_snake_case(name: str) -> str:
        """Convert PascalCase/camelCase to snake_case.

        Examples: CoastalZone50km -> coastal_zone50km
                  AllCounties -> all_counties
        """
        s = _SNAKE_RE1.sub(r"\1_\2", name)
        return _SNAKE_RE2.sub(r"\1_\2", s).lower()

    def _validate_dataset_location(self, location: str) -> str:
        """Validate that dataset location is safe for use in SQL queries.

        Only S3 paths are allowed for security. Local paths could enable
        arbitrary file access or path traversal attacks.

        Args:
            location: Dataset location path to validate

        Returns:
            The validated location

        Raises:
            ValueError: If location is not a valid S3 path
        """
        if not location:
            raise ValueError("Dataset location cannot be empty")

        if not location.startswith(("s3://", "s3a://")):
            raise ValueError(
                f"Invalid dataset location '{location}': only S3 paths are allowed "
                "(must start with s3:// or s3a://)"
            )

        if ".." in location:
            raise ValueError(
                f"Invalid dataset location '{location}': path traversal patterns "
                "(..) are not allowed"
            )

        if location.startswith(("s3:///", "s3a:///")):
            raise ValueError(
                f"Invalid dataset location '{location}': absolute paths with "
                "triple slashes are not allowed"
            )

        path_parts = location.replace("s3://", "").replace("s3a://", "").split("/")
        if len(path_parts) < 2 or not path_parts[0]:
            raise ValueError(
                f"Invalid dataset location '{location}': must include both bucket "
                "name and object key (s3://bucket/key)"
            )

        return location

    def build_query(
        self,
        query: str,
        datasets: list[DatasetLike],
    ) -> str:
        """Build a query with CTEs for all datasets plus standard aliases.

        Creates CTEs for each dataset using its table_name, plus standard
        aliases (data, source, input) pointing to the first dataset.
        This allows queries to use either explicit table names or generic
        aliases like "FROM data".

        If the query already has a WITH clause, the CTEs are merged.

        Args:
            query: SQL query string
            datasets: List of dataset-like objects with table_name and location

        Returns:
            Query with CTEs prepended
        """
        if not datasets:
            return query.strip()

        cte_parts: list[str] = []

        for i, dataset in enumerate(datasets):
            table_name = self._safe_table_name(dataset, i)
            # Location validation happens inside build_read_expr
            read_expr = build_read_expr(dataset, query)
            # Geometry columns are cast to native GEOMETRY here so spatial
            # SQL works without manual ST_GeomFromText wrapping.
            body = build_cte_body_expr(dataset, read_expr)
            cte_parts.append(f"{table_name} AS ({body})")  # nosec B608

        defined_lower: set[str] = set()
        for i, dataset in enumerate(datasets):
            defined_lower.add(self._safe_table_name(dataset, i).lower())

        def add_alias(alias: str, target: str) -> None:
            """Add a CTE alias if it doesn't conflict with existing names."""
            if alias.lower() not in defined_lower:
                cte_parts.append(f"{alias} AS (SELECT * FROM {target})")  # nosec B608
                defined_lower.add(alias.lower())

        # Add snake_case and numbered aliases for each dataset so LLMs
        # don't need to guess the exact casing/format of table names.
        for i, dataset in enumerate(datasets):
            table_name = self._safe_table_name(dataset, i)
            snake = self._to_snake_case(table_name)
            if snake != table_name.lower():
                add_alias(snake, table_name)
            add_alias(f"dataset_{i + 1}", table_name)

        first_table = self._safe_table_name(datasets[0], 0)
        for alias in STANDARD_ALIASES:
            add_alias(alias, first_table)

        query = query.strip()

        if CTE_WITH_RE.match(query):
            query_without_with = CTE_WITH_RE.sub("", query, count=1)
            cte_block = "WITH " + ",\n     ".join(cte_parts) + ",\n     "
            return f"{cte_block}{query_without_with}"

        cte_block = "WITH " + ",\n     ".join(cte_parts)
        return f"{cte_block}\n{query}"

    async def query(
        self,
        datasets: DatasetLike | list[DatasetLike],
        sql: str,
        params: dict | list | None = None,
        **kwargs,
    ) -> ReturnTypes:
        """Execute a query against one or more datasets.

        Args:
            datasets: Dataset or list of datasets to query
            sql: SQL query string referencing dataset table names
            params: Query parameters for substitution
            **kwargs: Additional arguments passed to pool.query()

        Returns:
            Query results (DataFrame by default)
        """
        if not isinstance(datasets, list):
            datasets = [datasets]

        query_with_cte = self.build_query(sql, datasets)
        return await self.pool.query(query_with_cte, params=params, **kwargs)
