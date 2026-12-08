"""CEDAR SDK — Python namespaces injected into the sandbox.

Each namespace maps intuitive SDK calls to real MCP tool invocations.
The invoker bridges sync sandbox execution to the async IToolGateway.

Namespaces:
    data.sources.*        — External data sources as introspectable objects
                            (dir(data.sources), help(data.sources.<name>), then
                            data.sources.<name>(where=...)) — the primary
                            discovery surface
    data.query(server)    — Fetch data from an external source by name (the
                            back-compat path; resolves against data.sources)
    capabilities.*        — Registered ML capabilities as introspectable objects
                            (dir(capabilities), help(capabilities.<name>), then
                            capabilities.<name>(field=value, …))
    tools.call(name, **args) — Invoke any authorized MCP tool generically
    geo.*                 — Spatial operations (geocode, buffer, intersect, distance)
    analytics.*           — Data inspection and SQL queries
    ui.*                  — Validated browser actions using workspace handles
    documents.*           — Extract uploaded documents (analyze) and cite their
                            blocks with validated, persisted citations (cite)
    workspace.*           — Inspect workspace datasets, schemas, and servers
"""

from fangorn.entmoot.infrastructure.sandbox.sdk.analytics import AnalyticsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.capabilities import (
    CapabilitiesNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.data import DataNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.documents import (
    CitationRejected,
    DocumentsNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.geo import GeoNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.mlops import MLNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.spatial import SpatialNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.tools import ToolsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import (
    MapSnapshotUnavailable,
    UIActionRejected,
    UINamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import WorkspaceNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import WorkspaceObject

__all__ = [
    "SDKToolInvoker",
    "DataNamespace",
    "DocumentsNamespace",
    "CitationRejected",
    "GeoNamespace",
    "AnalyticsNamespace",
    "WorkspaceNamespace",
    "WorkspaceObject",
    "MLNamespace",
    "SpatialNamespace",
    "ToolsNamespace",
    "MapSnapshotUnavailable",
    "UIActionRejected",
    "UINamespace",
    "CapabilitiesNamespace",
]
