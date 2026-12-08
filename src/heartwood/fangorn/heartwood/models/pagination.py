"""Pagination models for list endpoints.

Provides cursor-based pagination for all list operations across Fangorn services.
"""

from typing import Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginationParams(BaseModel):
    """Parameters for paginated list requests."""

    cursor: str | None = Field(
        default=None,
        description="Opaque cursor for fetching the next page",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=100,
        description="Maximum number of items to return (1-100)",
    )


class PaginatedResponse(BaseModel, Generic[T]):
    """Generic paginated response wrapper.

    Usage:
        PaginatedResponse[MyModel](items=[...], next_cursor="...", has_more=True)
    """

    items: list[T] = Field(description="List of items in this page")
    next_cursor: str | None = Field(
        default=None,
        description="Cursor for fetching the next page, None if no more pages",
    )
    has_more: bool = Field(
        default=False,
        description="Whether there are more items after this page",
    )
