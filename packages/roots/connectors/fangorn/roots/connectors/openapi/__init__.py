"""Generic OpenAPI MCP connector.

Takes an OpenAPI 3.x specification URL at startup and materializes one
MCP tool per operation (path × method) declared in the spec. The same
dynamic-tool machinery used by ``fangorn.roots.mlops.capabilities`` — the FastMCP
:class:`Tool` object is built by hand and installed directly into the
tool manager's runtime registry — because the arg schema differs per
operation and cannot be derived from a static Python signature.
"""
