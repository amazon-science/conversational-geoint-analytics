"""Tests for pagination models."""

import pytest

from fangorn.heartwood.models import PaginatedResponse, PaginationParams


class TestPaginationParams:
    """Tests for PaginationParams model."""

    def test_default_values(self):
        """Test default values."""
        params = PaginationParams()
        assert params.cursor is None
        assert params.limit == 50

    def test_custom_values(self):
        """Test custom values."""
        params = PaginationParams(cursor="abc123", limit=25)
        assert params.cursor == "abc123"
        assert params.limit == 25

    def test_limit_validation_min(self):
        """Test limit minimum validation."""
        with pytest.raises(ValueError):
            PaginationParams(limit=0)

    def test_limit_validation_max(self):
        """Test limit maximum validation."""
        with pytest.raises(ValueError):
            PaginationParams(limit=101)

    def test_limit_boundary_values(self):
        """Test limit boundary values."""
        PaginationParams(limit=1)  # Min valid
        PaginationParams(limit=100)  # Max valid


class TestPaginatedResponse:
    """Tests for PaginatedResponse model."""

    def test_empty_response(self):
        """Test empty paginated response."""
        response = PaginatedResponse[str](items=[], has_more=False)
        assert response.items == []
        assert response.next_cursor is None
        assert response.has_more is False

    def test_response_with_items(self):
        """Test paginated response with items."""
        response = PaginatedResponse[str](
            items=["a", "b", "c"],
            next_cursor="cursor123",
            has_more=True,
        )
        assert response.items == ["a", "b", "c"]
        assert response.next_cursor == "cursor123"
        assert response.has_more is True

    def test_response_with_dict_items(self):
        """Test paginated response with dict items."""
        items = [{"id": 1, "name": "test"}]
        response = PaginatedResponse[dict](
            items=items,
            has_more=False,
        )
        assert response.items == items
        assert response.next_cursor is None

    def test_last_page(self):
        """Test last page of results."""
        response = PaginatedResponse[int](
            items=[1, 2, 3],
            next_cursor=None,
            has_more=False,
        )
        assert response.has_more is False
        assert response.next_cursor is None
