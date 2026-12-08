"""OpenAPI spec loader and operation model."""

from fangorn.roots.connectors.openapi.spec.loader import load_spec
from fangorn.roots.connectors.openapi.spec.operation import (
    Operation,
    extract_operations,
)

__all__ = ["Operation", "extract_operations", "load_spec"]
