"""Tests for DuckDBQueryBuilder."""

import pytest

from fangorn.heartwood.duckdb import DuckDBQueryBuilder


@pytest.fixture
def query_builder() -> DuckDBQueryBuilder:
    """Create a query builder for testing."""
    return DuckDBQueryBuilder("table")


class TestDuckDBQueryBuilder:
    """Tests for DuckDBQueryBuilder SQL generation."""

    def test_equals(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test equals filter generates correct SQL."""
        query_builder.select()
        query_builder.equals("column", 1)

        assert query_builder.query == 'SELECT * FROM table WHERE "column" = $column'
        assert query_builder.params == {"column": 1}

    def test_like(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test like filter generates correct SQL with ILIKE."""
        query_builder.select()
        query_builder.like("column", "value")

        assert query_builder.query == (
            'SELECT * FROM table WHERE CAST("column" as STRING) ILIKE $"column"'
        )
        assert query_builder.params == {"column": "%value%"}

    def test_limit(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test limit clause generates correct SQL."""
        query_builder.select()
        query_builder.limit(10)

        assert query_builder.query == "SELECT * FROM table LIMIT $limit"
        assert query_builder.params == {"limit": 10}

    def test_limit_offset(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test limit with offset generates correct SQL."""
        query_builder.select()
        query_builder.limit(10, 20)

        assert query_builder.query == "SELECT * FROM table LIMIT $limit OFFSET $offset"
        assert query_builder.params == {"limit": 10, "offset": 20}

    def test_order(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test order clause generates correct SQL."""
        query_builder.select()
        query_builder.order("column", "ASC")

        assert query_builder.query == 'SELECT * FROM table ORDER BY "column" ASC'
        assert query_builder.params == {}

    def test_count(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test count query generates correct SQL."""
        query_builder.count()

        assert query_builder.query == "SELECT COUNT(*) as count FROM table"
        assert query_builder.params == {}

    def test_all_clauses_combined(self, query_builder: DuckDBQueryBuilder) -> None:
        """Test combining all query builder methods."""
        query_builder.select(columns=["column1", "column2", "column3"])
        query_builder.equals("column1", 1)
        query_builder.equals("column2", 2)
        query_builder.like("column3", "dog")
        query_builder.order("column1", "ASC")
        query_builder.limit(limit=10, offset=20)

        expected = (
            'SELECT "column1","column2","column3" FROM table '
            'WHERE "column1" = $column1 AND "column2" = $column2 '
            'AND CAST("column3" as STRING) ILIKE $"column3" '
            'ORDER BY "column1" ASC LIMIT $limit OFFSET $offset'
        )
        assert query_builder.query == expected
