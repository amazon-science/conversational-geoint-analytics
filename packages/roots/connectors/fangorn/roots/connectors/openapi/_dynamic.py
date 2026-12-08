"""Dynamic MCP tool construction from OpenAPI operations.

Each :class:`fangorn.roots.connectors.openapi.spec.Operation` becomes one FastMCP
:class:`Tool` object installed at startup into ``app._tool_manager._tools``
— the same private-registry pattern used by ``fangorn.roots.mlops.capabilities`` for
its dynamically-registered capabilities. See that package for the full
rationale on why we can't use ``@app.tool`` here: the arg schema is
per-operation, not derivable from a static Python signature.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.tools import Tool
from mcp.server.fastmcp.utilities.func_metadata import ArgModelBase, FuncMetadata
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import create_model

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, raise_tool_error, require_request_context
from fangorn.roots.connectors.openapi.clients.openapi_client import OpenAPIClient
from fangorn.roots.connectors.openapi.models.exceptions import (
    OpenAPIAuthError,
    OpenAPINetworkError,
)
from fangorn.roots.connectors.openapi.spec.operation import Operation

# Reuse the JSON-Schema → Pydantic field mapper the capabilities
# package already ships. Duplicating it here would drift the two
# implementations; the schema shape is identical.
from fangorn.roots.core.schema_fields import jsonschema_to_pydantic_fields

# HTTP methods that are safe to advertise as read-only / idempotent to
# the MCP client. Everything else gets ``readOnlyHint=False``.
_READ_ONLY_METHODS = {"get", "head", "options"}
_IDEMPOTENT_METHODS = {"get", "head", "options", "put", "delete"}


def build_operation_tool(operation: Operation, client: OpenAPIClient) -> Tool:
    """Build the FastMCP :class:`Tool` object for one OpenAPI operation."""
    schema = operation.tool_input_schema or {"type": "object", "properties": {}}
    model_fields = jsonschema_to_pydantic_fields(schema)
    arg_model = create_model(
        f"{operation.tool_name}Args",
        __base__=ArgModelBase,
        **(model_fields or {}),
    )
    fn_metadata = FuncMetadata(arg_model=arg_model)

    description = _compose_description(operation)
    param_index = _index_parameters(operation)
    body_property_names = operation.inlined_body_property_names

    async def handler(ctx: Context, **kwargs: Any) -> list[TextContent]:
        # Auth is required — every operation is a real outbound HTTP
        # call and the gateway needs to know who's asking so we can
        # log it. We only need the request context (workspace id from
        # JWT); no ToolCallMeta needed for a passthrough call.
        try:
            request_context = require_request_context()
        except Exception:
            raise_tool_error(
                "Authentication required to invoke OpenAPI operation",
                ErrorCode.AUTH_REQUIRED,
            )

        # Split the flat kwargs back into (path, query, header, body).
        path_params: dict[str, Any] = {}
        query_params: dict[str, Any] = {}
        header_params: dict[str, Any] = {}
        for name, value in kwargs.items():
            if value is None:
                continue
            location = param_index.get(name)
            if location == "path":
                path_params[name] = value
            elif location == "query":
                query_params[name] = value
            elif location == "header":
                header_params[name] = value

        json_body: Any | None = None
        raw_body: Any | None = None
        content_type = operation.request_body_content_type
        if operation.request_body_schema is not None:
            if body_property_names:
                # Inlined object body — rebuild the payload from top-level kwargs.
                body_dict = {
                    n: kwargs[n]
                    for n in body_property_names
                    if kwargs.get(n) is not None
                }
                if body_dict or operation.request_body_required:
                    if content_type == "application/json":
                        json_body = body_dict
                    else:
                        raw_body = body_dict
            elif kwargs.get("body") is not None:
                if content_type == "application/json":
                    json_body = kwargs["body"]
                else:
                    raw_body = kwargs["body"]

        # NOTE: path is passed as a kwarg, NEVER embedded in the message.
        # Loguru re-runs ``.format(**kwargs)`` on the message when kwargs are
        # supplied, so an OpenAPI path like ``/board/{row}/{column}`` in the
        # message string would raise ``KeyError: 'row'``.
        logger.info(
            "OpenAPI call",
            tool=operation.tool_name,
            method=operation.method.upper(),
            path=operation.path,
            workspace_id=request_context.workspace_id,
            execution_id=request_context.execution_id,
        )
        try:
            status, headers, body = await client.request(
                method=operation.method,
                path=operation.path,
                path_params=path_params,
                query_params=query_params,
                header_params=header_params,
                json_body=json_body,
                raw_body=raw_body,
                content_type=content_type,
            )
        except OpenAPIAuthError as e:
            raise_tool_error(str(e), ErrorCode.AUTH_REQUIRED)
        except OpenAPINetworkError as e:
            # The exception classifies itself from whether the upstream answered:
            # 429 → RATE_LIMITED, other received status → SERVICE_UNAVAILABLE,
            # timeout → TIMEOUT (all transient/skip-worthy), and a status-less
            # transport failure → INVOCATION_ERROR (hard — as likely our own
            # misconfigured base URL as upstream flakiness). See
            # OpenAPINetworkError.
            raise_tool_error(str(e), e.error_code)

        payload = {
            "status": status,
            "content_type": headers.get("content-type", ""),
            "body": body,
        }
        return [TextContent(type="text", text=json.dumps(payload, default=str))]

    annotations = MCPToolAnnotations(
        readOnlyHint=operation.method in _READ_ONLY_METHODS,
        destructiveHint=operation.method == "delete",
        idempotentHint=operation.method in _IDEMPOTENT_METHODS,
        openWorldHint=True,
    )

    return Tool(
        fn=handler,
        name=operation.tool_name,
        title=operation.tool_name,
        description=description,
        parameters=schema,
        annotations=annotations.model_dump(by_alias=True),
        fn_metadata=fn_metadata,
        is_async=True,
        context_kwarg="ctx",
    )


def register_operations(
    app: FangornMCP,
    operations: list[Operation],
    client: OpenAPIClient,
) -> int:
    """Install one tool per operation into FastMCP's runtime registry."""
    tools = _fastmcp_tools_dict(app)
    registered = 0
    for op in operations:
        try:
            tools[op.tool_name] = build_operation_tool(op, client)
            registered += 1
        except Exception as e:
            # Never fail startup because one operation had a broken
            # schema — log loudly and keep going.
            logger.exception(
                f"Skipping OpenAPI operation {op.tool_name} at "
                f"{op.method.upper()} {op.path}: {e}"
            )
    logger.info(f"Registered {registered} OpenAPI tool(s)", total=len(operations))
    return registered


def _fastmcp_tools_dict(app: FangornMCP) -> dict[str, Tool]:
    """Reach into FastMCP's private runtime registry.

    FastMCP doesn't publish a mutable API for the tool dict; the
    ``fangorn.roots.mlops.capabilities`` package already documents the rationale in
    detail. Wrapping the double-underscore access in one helper keeps
    the pattern searchable across the codebase.
    """
    return app._tool_manager._tools


def _index_parameters(operation: Operation) -> dict[str, str]:
    """Map ``param name → location`` for splitting flat kwargs."""
    return {p["name"]: p["in"] for p in operation.parameters}


def _compose_description(operation: Operation) -> str:
    """Build the tool description shown to the LLM."""
    parts: list[str] = []
    header = f"{operation.method.upper()} {operation.path}"
    parts.append(header)
    if operation.summary:
        parts.append(operation.summary)
    if operation.description and operation.description != operation.summary:
        parts.append(operation.description)
    if operation.tags:
        parts.append(f"Tags: {', '.join(operation.tags)}")
    return "\n\n".join(parts)


__all__ = ["build_operation_tool", "register_operations"]
