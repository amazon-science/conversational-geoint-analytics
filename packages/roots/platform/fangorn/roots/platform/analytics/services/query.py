"""Query service for SQL operations against datasets.

This module provides the QueryService for executing SQL queries against
tabular datasets stored as parquet files in S3.

The QueryService extends heartwood's CTEQueryService with analytics-specific
validation and result handling.
"""

from typing import TYPE_CHECKING

from fangorn.heartwood.duckdb import CTEQueryService, DuckDBResultTypes, build_read_expr
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    import pandas as pd

    from fangorn.roots.platform.analytics.models import DatasetInfo


class QueryService(CTEQueryService):
    """Service for running SQL queries against tabular datasets.

    Extends heartwood's CTEQueryService with analytics-specific validation.
    Standard aliases (data, source, input) are automatically available,
    allowing queries like "SELECT * FROM data" to work without knowing
    the actual table name.
    """

    async def query(
        self,
        datasets: list["DatasetInfo"],
        sql: str,
        params: dict | list | None = None,
        *,
        workspace_id: str | None,
    ) -> "pd.DataFrame":
        """Execute a SQL query against datasets.

        Args:
            datasets: List of datasets to query
            sql: SQL query string
            params: Query parameters
            workspace_id: The caller's workspace, which owns the datasets.
                With scoped storage credentials on, the query reads S3 with
                its read-only credentials.

        Returns:
            Query results as pandas DataFrame

        Raises:
            ValueError: If no tabular datasets provided
            ScopedStorageUnavailableError: If scoped credentials are on
                and cannot be issued for ``workspace_id``.
        """
        if not datasets:
            raise ValueError("At least one dataset is required")

        if not all(d.is_tabular for d in datasets):
            raise ValueError("All datasets must be tabular to query them")

        query_with_cte = self.build_query(sql, datasets)
        logger.debug(f"Executing query: {query_with_cte[:200]}...")

        return await self.pool.query(
            query_with_cte,
            params=params,
            result_type=DuckDBResultTypes.PANDAS,
            workspace_id=workspace_id,
        )

    async def describe(
        self, dataset: "DatasetInfo", *, workspace_id: str | None
    ) -> "pd.DataFrame":
        """Get the schema of a dataset.

        Args:
            dataset: Dataset to describe
            workspace_id: The caller's workspace, which owns the dataset.

        Returns:
            DataFrame with column names and types
        """
        read_expr = build_read_expr(dataset)
        sql = f"DESCRIBE SELECT * FROM {read_expr}"  # nosec B608 -- read_expr from build_read_expr (validated S3 path)
        return await self.pool.query(
            sql, result_type=DuckDBResultTypes.PANDAS, workspace_id=workspace_id
        )
