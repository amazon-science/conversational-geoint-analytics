"""Tool invocation endpoints (invoke + invoke_stream)."""

import asyncio
import contextlib
import json
import traceback

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from fangorn.heartwood import ToolInvocationResult, encode_qualified_name
from fangorn.heartwood.exceptions import (
    ConfigurationError,
    ErrorBody,
    ErrorCode,
    ToolTimeoutError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ToolCallMeta
from fangorn.warden.client.fastapi import require_scope
from fangorn.xylem.api.rest.dependencies import (
    GatewayServiceDep,
    RequestContextDep,
    WardenClientDep,
)
from fangorn.xylem.domain.exceptions import (
    DataUnavailableError,
    InvocationError,
    ServerNotFoundError,
    ServerUnreachableError,
    ToolNotFoundError,
)

router = APIRouter()

# Grace period before cancelling in-flight MCP calls on client disconnect
_DISCONNECT_POLL_INTERVAL = 1.0
_DISCONNECT_GRACE_PERIOD = 5.0


def _coded_error_response(
    status_code: int, detail: str, error_code: ErrorCode
) -> JSONResponse:
    """Build an error response whose body names the structured ``ErrorCode``.

    Same ``{"detail", "error_code"}`` shape as ``warden_error_response``, so a
    client reads one body format whichever layer refused the call. ``detail``
    stays a plain string.
    """
    return JSONResponse(
        status_code=status_code,
        content=ErrorBody(detail=detail, error_code=error_code).to_content(),
    )


class ClientDisconnectedError(Exception):
    """Raised when the client disconnects during an in-flight operation."""


async def _run_with_disconnect_guard(
    request: Request,
    coro,
    *,
    server_id: str,
    tool_name: str,
    workspace_id: str | None,
):
    """Run a coroutine and cancel it if the HTTP client disconnects."""
    task = asyncio.create_task(coro)
    disconnect_detected = False

    async def _watch_disconnect():
        nonlocal disconnect_detected
        while not task.done():
            if await request.is_disconnected():
                disconnect_detected = True
                logger.warning(
                    "Client disconnected, cancelling in-flight MCP call "
                    f"after {_DISCONNECT_GRACE_PERIOD}s grace period",
                    server_id=server_id,
                    tool_name=tool_name,
                    workspace_id=workspace_id,
                )
                await asyncio.sleep(_DISCONNECT_GRACE_PERIOD)
                if not task.done():
                    task.cancel()
                return
            await asyncio.sleep(_DISCONNECT_POLL_INTERVAL)

    watcher = asyncio.create_task(_watch_disconnect())
    try:
        return await task
    except asyncio.CancelledError:
        if disconnect_detected:
            raise ClientDisconnectedError("Client disconnected")
        raise
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher


class InvokeToolRequest(BaseModel):
    """Request model for tool invocation."""

    arguments: dict = Field(
        default_factory=dict, description="Tool arguments as JSON object"
    )
    tool_call_meta: dict | None = Field(
        default=None,
        description="Optional tool call metadata for lineage tracking",
    )


@router.post(
    "/tools/{server_id}/{tool_name}/invoke",
    response_model=ToolInvocationResult,
    dependencies=[Depends(require_scope("execute"))],
)
async def invoke_tool(
    http_request: Request,
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    warden: WardenClientDep,
    server_id: str = Path(..., description="Server identifier"),
    tool_name: str = Path(..., description="Tool name"),
    request: InvokeToolRequest | None = None,
) -> ToolInvocationResult:
    """Invoke a tool through the gateway."""
    tool_resource_id = f"{server_id}.{tool_name}"
    result = await warden.check_resource_permission(
        token=context.auth_token,
        action="execute",
        resource_type="tool",
        resource_id=tool_resource_id,
        workspace_id=context.workspace_id,
    )
    if not result.authorized:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )

    try:
        if request is None:
            request = InvokeToolRequest()

        tool_call_meta: ToolCallMeta | None = None
        if request.tool_call_meta:
            try:
                tool_call_meta = ToolCallMeta.model_validate(request.tool_call_meta)
            except Exception as e:
                logger.warning(f"Invalid tool_call_meta, ignoring: {e}")

        # Synthesize tool_call_meta from request context for UI callers
        if tool_call_meta is None:
            tool_call_meta = ToolCallMeta(
                execution_id=context.execution_id or f"exec-ui-{id(http_request)}",
                workspace_id=context.workspace_id,
                tool_call_id=f"ui-{id(http_request)}",
                tool_name=encode_qualified_name(server_id, tool_name),
            )

        result = await _run_with_disconnect_guard(
            http_request,
            gateway.invoke_tool(
                qualified_name=encode_qualified_name(server_id, tool_name),
                arguments=request.arguments,
                context=context,
                tool_call_meta=tool_call_meta,
            ),
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
        )

        return result

    except ClientDisconnectedError:
        logger.info(
            "Tool invocation cancelled due to client disconnect",
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
        )
        raise HTTPException(
            status_code=499,
            detail="Client disconnected",
        )
    except ServerNotFoundError:
        return _coded_error_response(
            status.HTTP_404_NOT_FOUND,
            f"Server {server_id} not found",
            ErrorCode.SERVER_NOT_FOUND,
        )
    except ToolNotFoundError:
        return _coded_error_response(
            status.HTTP_404_NOT_FOUND,
            f"Tool {tool_name} not found on server {server_id}",
            ErrorCode.TOOL_NOT_FOUND,
        )
    except ServerUnreachableError as e:
        return _coded_error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Server unreachable: {str(e)}",
            ErrorCode.SERVER_UNREACHABLE,
        )
    except ToolTimeoutError as e:
        return _coded_error_response(
            status.HTTP_504_GATEWAY_TIMEOUT,
            str(e),
            e.error_code or ErrorCode.TIMEOUT,
        )
    except ConfigurationError as e:
        # The server's auth setup can't serve this caller (e.g. a delegated run
        # calling a user-forwarding server): the request is at fault, not us.
        logger.warning(
            "Tool invocation refused by server configuration",
            server_id=server_id,
            tool_name=tool_name,
            workspace_id=context.workspace_id,
            error=str(e),
        )
        return _coded_error_response(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            str(e),
            ErrorCode.VALIDATION_ERROR,
        )
    except DataUnavailableError as e:
        return _coded_error_response(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            str(e),
            e.error_code,
        )
    except InvocationError as e:
        return _coded_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"Tool invocation failed: {str(e)}",
            e.error_code,
        )
    except Exception as e:
        # Use traceback.format_exc() directly because loguru's logger.exception
        # is configured with a single-line stdout sink in this project — the
        # traceback would never reach the log otherwise, leaving errors as an
        # opaque exception repr with no call site.
        tb = traceback.format_exc()
        logger.error(
            f"Error invoking tool {server_id}/{tool_name}: "
            f"{type(e).__name__}: {e}\n{tb}"
        )
        return _coded_error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"Failed to invoke tool: {type(e).__name__}: {e}",
            ErrorCode.UNKNOWN,
        )


@router.post(
    "/tools/{server_id}/{tool_name}/invoke/stream",
    dependencies=[Depends(require_scope("execute"))],
)
async def invoke_tool_stream(
    http_request: Request,
    context: RequestContextDep,
    gateway: GatewayServiceDep,
    warden: WardenClientDep,
    server_id: str = Path(..., description="Server identifier"),
    tool_name: str = Path(..., description="Tool name"),
    request: InvokeToolRequest | None = None,
) -> StreamingResponse:
    """Invoke a tool and stream progress events via SSE."""
    from collections.abc import AsyncGenerator  # noqa: PLC0415

    from fangorn.heartwood.models import (  # noqa: PLC0415
        ToolInvocationResult,
        ToolProgressEvent,
    )

    tool_resource_id = f"{server_id}.{tool_name}"
    grant_result = await warden.check_resource_permission(
        token=context.auth_token,
        action="execute",
        resource_type="tool",
        resource_id=tool_resource_id,
        workspace_id=context.workspace_id,
    )
    if not grant_result.authorized:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tool {tool_name} not found on server {server_id}",
        )

    if request is None:
        request = InvokeToolRequest()

    tool_call_meta: ToolCallMeta | None = None
    if request.tool_call_meta:
        try:
            tool_call_meta = ToolCallMeta.model_validate(request.tool_call_meta)
        except Exception as e:
            logger.warning(f"Invalid tool_call_meta, ignoring: {e}")

    async def event_generator() -> AsyncGenerator[str, None]:
        try:
            async for event in gateway.invoke_tool_stream(
                qualified_name=encode_qualified_name(server_id, tool_name),
                arguments=request.arguments,
                context=context,
                tool_call_meta=tool_call_meta,
            ):
                if await http_request.is_disconnected():
                    logger.info(
                        "Streaming client disconnected, stopping",
                        server_id=server_id,
                        tool_name=tool_name,
                        workspace_id=context.workspace_id,
                    )
                    return
                if isinstance(event, ToolProgressEvent):
                    yield f"event: progress\ndata: {event.model_dump_json()}\n\n"
                elif isinstance(event, ToolInvocationResult):
                    yield f"event: result\ndata: {event.model_dump_json()}\n\n"
        except ServerNotFoundError:
            error = {"error": f"Server {server_id} not found"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except ToolNotFoundError:
            error = {"error": f"Tool {tool_name} not found on server {server_id}"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except ServerUnreachableError as e:
            error = {"error": f"Server unreachable: {e}"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except (ToolTimeoutError, ConfigurationError) as e:
            logger.warning(
                "Tool invocation timed out or was refused by configuration",
                server_id=server_id,
                tool_name=tool_name,
                workspace_id=context.workspace_id,
                error_type=type(e).__name__,
                error=str(e),
            )
            error = {"error": str(e)}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except DataUnavailableError as e:
            # A dataset argument couldn't be resolved (missing / no location).
            # Surface it as a labeled error with the resolver's actionable
            # message (parity with the non-streaming route's 422), not the
            # generic catch-all below.
            error = {"error": str(e)}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except InvocationError as e:
            # The connector failed the call; expected, so no traceback (parity
            # with the non-streaming route's message). The response is already
            # 200, so this log line is the only server-side record.
            logger.warning(
                "Tool invocation failed",
                server_id=server_id,
                tool_name=tool_name,
                workspace_id=context.workspace_id,
                error=str(e),
            )
            error = {"error": f"Tool invocation failed: {e}"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"
        except Exception as e:
            logger.exception(f"Error streaming tool {server_id}/{tool_name}")
            error = {"error": f"Failed to invoke tool: {e}"}
            yield f"event: error\ndata: {json.dumps(error)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
