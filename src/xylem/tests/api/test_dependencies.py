"""Tests for the FastAPI dependency getters in ``fangorn.xylem.api.rest.dependencies``."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from fangorn.xylem.api.rest.dependencies import (
    get_datastore,
    get_duckdb_pool,
    get_metadata_store,
)

GETTERS = [
    (get_datastore, "datastore"),
    (get_duckdb_pool, "duckdb_pool"),
    (get_metadata_store, "metadata_store"),
]


def _request(**state: Any) -> SimpleNamespace:
    """Build a stand-in request whose ``app.state`` holds ``state``."""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(**state)))


class TestAppStateGetters:
    @pytest.mark.parametrize(("getter", "attr"), GETTERS)
    def test_missing_resource_is_503(
        self, getter: Callable[[Any], Any], attr: str
    ) -> None:
        """Before startup the attribute is absent: 503, not AttributeError."""
        with pytest.raises(HTTPException) as exc_info:
            getter(_request())

        assert exc_info.value.status_code == 503

    @pytest.mark.parametrize(("getter", "attr"), GETTERS)
    def test_none_resource_is_503(
        self, getter: Callable[[Any], Any], attr: str
    ) -> None:
        with pytest.raises(HTTPException) as exc_info:
            getter(_request(**{attr: None}))

        assert exc_info.value.status_code == 503

    @pytest.mark.parametrize(("getter", "attr"), GETTERS)
    def test_present_resource_is_returned(
        self, getter: Callable[[Any], Any], attr: str
    ) -> None:
        resource = object()

        assert getter(_request(**{attr: resource})) is resource
