"""Tests for heartwood storage exceptions."""

from fangorn.heartwood.exceptions.base import FangornError, NotFoundError
from fangorn.heartwood.exceptions.storage import (
    DatasetFormatError,
    DatasetNotFoundError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    QueryError,
    QueryTimeoutError,
    ReferenceResolutionError,
    StorageError,
)


class TestStorageExceptions:
    def test_storage_error(self):
        error = StorageError("Storage failure")
        assert isinstance(error, FangornError)
        assert str(error) == "Storage failure"

    def test_object_not_found_error(self):
        error = ObjectNotFoundError("Object missing")
        assert isinstance(error, NotFoundError)
        assert isinstance(error, FangornError)

    def test_object_already_exists_error(self):
        error = ObjectAlreadyExistsError("Already exists")
        assert isinstance(error, FangornError)

    def test_dataset_not_found_error(self):
        error = DatasetNotFoundError("Dataset missing")
        assert isinstance(error, NotFoundError)

    def test_dataset_format_error(self):
        error = DatasetFormatError("Bad format")
        assert isinstance(error, FangornError)

    def test_query_error(self):
        error = QueryError("Query failed")
        assert isinstance(error, FangornError)

    def test_query_timeout_error(self):
        error = QueryTimeoutError("Query timeout")
        assert isinstance(error, FangornError)

    def test_reference_resolution_error(self):
        error = ReferenceResolutionError("Cannot resolve")
        assert isinstance(error, FangornError)
